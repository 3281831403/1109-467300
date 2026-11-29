"""
Dispatch ("wide") forms for nested quality-control details, and backfill of
returned forms.

A dispatch turns a two-level :class:`.TableSet` of long-form details (for
example, site and then review round) into one wide :class:`.Table` per group:
one row per work order and one column per check. :class:`FormVersion` records
the exact headers, the header-to-check mapping and the value of every
dispatched detail, so returned forms can be matched to the details they came
from.

A version can be saved to JSON and loaded again. :meth:`FormVersion.backfill`
and :meth:`FormBook.backfill` then merge returned tables into the *current*
details. Only details that existed when the form was dispatched can be
backfilled: blank cells that merely fill out a rectangular table are not
details, and a value returned in such a cell is reported instead.
"""

import json
import os
from collections import OrderedDict
from decimal import Decimal

from agate.data_types import DataType, Number, Text
from agate.exceptions import CastError, FormConflictError, FormError, FormPlacementError
from agate.mapped_sequence import MappedSequence
from agate.rows import Row
from agate.table import Table
from agate.tableset import TableSet
from agate.utils import deduplicate

WORK_ORDER = 'work_order'
PROJECT = '项目'
CHECK = 'check'
NUMBER = 'number'
TEXT = 'text'

#: The header used when a dispatched form includes an explicit work-order column.
DEFAULT_WORK_ORDER_HEADER = '工单号'

#: Default names of the detail columns.
DEFAULT_COLUMNS = {
    WORK_ORDER: 'work_order',
    PROJECT: PROJECT,
    CHECK: 'check',
    NUMBER: 'number',
    TEXT: 'text',
}

#: Names accepted for each detail column when the defaults aren't used.
COLUMN_ALIASES = {
    WORK_ORDER: (
        'work_order', 'work_order_id', 'work_order_no', 'work_order_number', 'workorder',
        'order', 'order_id', 'ticket', 'ticket_id', 'work order',
        '工单号', '工单编号', '工单', '订单号', '单号',
    ),
    PROJECT: (
        PROJECT, 'project', 'item', 'item_name', 'order_project', 'project_name',
        '工单项目', '项目名称', '工程项目',
    ),
    CHECK: (
        'check', 'check_id', 'check_code', 'check_name', 'item_code', 'code',
        '检查项', '检查项编号', '检查项号', '检查项名称', '检查编号', '检查代码', '检查项目',
    ),
    NUMBER: (
        'number', 'number_value', 'numeric', 'numeric_value', 'num_value', 'value_number',
        '数字值', '数字', '数值', '读数',
    ),
    TEXT: (
        'text', 'text_value', 'string_value', 'str_value', 'value_text',
        '文字值', '文字', '文本值', '文本', '批号',
    ),
}

#: The most recent version created or loaded for each version id. This lets a
#: single version's :meth:`FormVersion.backfill` reconcile submissions that
#: belong to several versions that were loaded together.
_VERSION_REGISTRY = OrderedDict()


def _type_name(value):
    data_type = _data_type(value)

    if isinstance(data_type, Number):
        return NUMBER

    return TEXT


def _data_type(value):
    if isinstance(value, DataType):
        return value

    if isinstance(value, type) and issubclass(value, DataType):
        if issubclass(value, Number):
            return Number()
        if issubclass(value, Text):
            return Text(cast_nulls=False)

    if isinstance(value, str):
        normalized = value.strip().lower()

        if normalized in (NUMBER, 'numeric', 'decimal', 'float', 'int', 'integer', 'number_value',
                          '数字', '数字值', '数值'):
            return Number()
        if normalized in (TEXT, 'string', 'str', 'unicode', 'text_value', '文字', '文字值', '文本', '文本值'):
            return Text(cast_nulls=False)

        try:
            return _data_type(int(value))
        except (TypeError, ValueError):
            pass

    raise ValueError('Check types must be Number or Text, not %r.' % (value,))


def _is_type(value):
    if isinstance(value, DataType):
        return True

    if isinstance(value, type) and issubclass(value, DataType):
        return True

    if isinstance(value, str):
        return value.strip().lower() in (
            NUMBER, 'numeric', 'decimal', 'float', 'int', 'integer', 'number_value',
            '数字', '数字值', '数值',
            TEXT, 'string', 'str', 'unicode', 'text_value', '文字', '文字值', '文本', '文本值',
        )

    return False


def _is_blank(value):
    if value is None:
        return True

    return isinstance(value, str) and value.strip() == ''


def _values_equal(left, right, check):
    """Compare two values the way the check's type sees them."""
    if left is None or right is None:
        return left is None and right is None

    if isinstance(check.data_type, Number):
        try:
            return check.data_type.cast(left) == check.data_type.cast(right)
        except CastError:
            return False

    if isinstance(left, str) and isinstance(right, str):
        return left == right

    return str(left) == str(right)


def _value_for(check, raw):
    """Cast a detail value without losing blank text or numeric zero."""
    if raw is None:
        return None

    if _is_blank(raw):
        return None

    return check.data_type.cast(raw)


def _detail_value(entry, check):
    raw = entry['number'] if isinstance(check.data_type, Number) else entry['text']

    if raw is None:
        raw = entry['text'] if isinstance(check.data_type, Number) else entry['number']

    try:
        return _value_for(check, raw)
    except CastError:
        return raw


def _key(value):
    """Normalize a group, work-order or check identifier for matching."""
    return None if value is None else str(value)


def _group_key(site, round_key):
    return (_key(site), _key(round_key))


def _json_value(value):
    if isinstance(value, Decimal):
        return str(value)
    return value


class FormCheck:
    """
    One dispatched check: its identifier, display name and type.

    :param check: The check identifier found in the detail table.
    :param label: The display name requested for the check. Defaults to the
        check identifier.
    :param type: :class:`.Number`, :class:`.Text`, an instance of either, or
        the strings ``"Number"`` or ``"Text"``. Defaults to ``Number``.
    """
    def __init__(self, check, label=None, type=NUMBER, name=None, data_type=None):
        if name is not None and label is None:
            label = name

        if data_type is not None:
            type = data_type

        self.check = str(check)
        self.label = str(label) if label is not None else self.check
        self.data_type = _data_type(type)

        if isinstance(self.data_type, Number):
            self.type = NUMBER
        else:
            self.type = TEXT

    @property
    def name(self):
        return self.check

    @property
    def check_id(self):
        return self.check

    @property
    def display_name(self):
        return self.label

    def to_dict(self):
        return {'check': self.check, 'label': self.label, 'type': self.type}

    def __repr__(self):
        return 'FormCheck(%r, %r, %r)' % (self.check, self.label, self.type)


def _parse_check(item):
    if isinstance(item, FormCheck):
        return item

    if isinstance(item, str):
        return FormCheck(item)

    if isinstance(item, dict):
        check = None
        for key in ('check', 'id', 'check_id', 'code', 'key'):
            if key in item and item[key] is not None:
                check = item[key]
                break

        if check is None:
            raise ValueError('Check dictionaries must have a check identifier.')

        label = None
        for key in ('label', 'name', 'display_name', 'header', 'title'):
            if key in item and item[key] is not None:
                label = item[key]
                break

        data_type = item.get('type', item.get('data_type', NUMBER))

        return FormCheck(check, label, data_type)

    if isinstance(item, (tuple, list)):
        values = list(item)

        if not values:
            raise ValueError('Check tuples must not be empty.')

        if len(values) == 1:
            return FormCheck(values[0])

        if len(values) == 2:
            if _is_type(values[1]):
                return FormCheck(values[0], type=values[1])
            return FormCheck(values[0], values[1])

        return FormCheck(values[0], values[1], values[2])

    return FormCheck(item)


def _parse_checks(checks):
    if checks is None:
        return None

    if isinstance(checks, dict):
        output = []

        for check, value in checks.items():
            if isinstance(value, dict):
                item = dict(value)
                item.setdefault('check', check)
                output.append(_parse_check(item))
            elif isinstance(value, (tuple, list)):
                output.append(_parse_check((check,) + tuple(value)))
            else:
                output.append(_parse_check((check, value)))

        return output

    return [_parse_check(check) for check in checks]


def _resolve_columns(details, columns):
    mapping = dict(DEFAULT_COLUMNS)

    if columns:
        mapping.update(columns)

    resolved = {}

    for key in (WORK_ORDER, PROJECT, CHECK, NUMBER, TEXT):
        name = mapping.get(key)
        candidates = []

        if name:
            candidates.append(name)
        candidates.extend(COLUMN_ALIASES[key])

        resolved[key] = None
        for candidate in candidates:
            if candidate in details.column_names:
                resolved[key] = candidate
                break

        if resolved[key] is None and key in (WORK_ORDER, CHECK):
            raise ValueError('The details table has no %r column.' % mapping[key])

    if resolved[NUMBER] is None and resolved[TEXT] is None:
        raise ValueError('The details table has neither a number nor a text value column.')

    return resolved


def _infer_checks(details, columns):
    resolved = _resolve_columns(details, columns)
    checks = OrderedDict()

    for row in details.rows:
        check = _key(row[resolved[CHECK]])
        if check in checks:
            continue

        number = row[resolved[NUMBER]] if resolved[NUMBER] else None
        text = row[resolved[TEXT]] if resolved[TEXT] else None

        if number is not None and not _is_blank(number):
            checks[check] = FormCheck(check, type=NUMBER)
        elif text is not None and not _is_blank(text):
            checks[check] = FormCheck(check, type=TEXT)
        else:
            checks[check] = FormCheck(check, type=NUMBER)

    return list(checks.values())


class FormVersion(TableSet):
    """
    A saved dispatch record for one version of wide forms.

    A version is also the wide :class:`.TableSet` it describes: indexing and
    iterating it returns the dispatched tables. The original detail values are
    kept alongside the tables, which is what makes a returned form
    distinguishable from a cell that only fills out a blank column.

    :param version:
        An identifier for this dispatch version. Returned forms must refer to
        it using the same value.
    :param checks:
        The ordered checks. Each item may be a :class:`FormCheck`, a
        ``(check, label, type)`` tuple, a ``(check, type)`` tuple, a dictionary
        with ``check``, ``label`` and ``type`` keys, or just a check id. If
        omitted, checks are inferred from the details.
    :param tables:
        The detail data: a two-level :class:`.TableSet` or a single
        :class:`.Table`.
    :param work_order:
        The name of the work-order column in the detail tables.
    :param project:
        The name of the read-only work-order project column in the detail
        tables. The dispatched header is always ``项目``.
    :param check:
        The name of the check-id column in the detail tables.
    :param number:
        The name of the numeric value column in the detail tables.
    :param text:
        The name of the text value column in the detail tables.
    :param site:
        The name of the site level. Defaults to the TableSet's ``key_name``.
    :param round:
        The name of the round level. Defaults to the nested TableSet's
        ``key_name``.
    """
    def __init__(self, version, checks=None, tables=None, work_order=None, project=None, check=None, number=None,
                 text=None, site=None, round=None, columns=None, key_name=None, work_order_name=None,
                 work_order_header=None, project_name=None, include_work_order=False):
        if version is None:
            raise ValueError('A dispatch version is required.')

        self.version = version
        self.columns = dict(DEFAULT_COLUMNS)
        self.columns.update(columns or {})

        for name, value in ((WORK_ORDER, work_order), (PROJECT, project), (CHECK, check),
                            (NUMBER, number), (TEXT, text)):
            if value is not None:
                self.columns[name] = value

        self.site_name = site
        self.round_name = round
        self.include_work_order = include_work_order
        self.work_order_header = work_order_header or work_order_name or DEFAULT_WORK_ORDER_HEADER
        self.project_header = project_name or PROJECT
        self._checks = _parse_checks(checks) or []
        self._headers = ()
        self._work_order_header = None
        self._project_header = None
        self._check_headers = []
        self._groups = OrderedDict()
        self._snapshots = OrderedDict()
        self._lookup = OrderedDict()
        self._types = ()

        if tables is not None:
            self._read_tables(tables, self._checks)

        if not self._checks:
            self._checks = []

        if not self._headers:
            self._build_headers([check.label for check in self._checks])

        if not self._types:
            fixed = [Text()] if self.include_work_order else []
            self._types = tuple(fixed + [Text()] + [check.data_type for check in self._checks])

        wide = self.build()

        if len(wide):
            TableSet.__init__(
                self,
                list(wide.values()),
                list(wide.keys()),
                key_name=self.site_name or 'site',
                key_type=Text(),
                _is_fork=True,
            )
        else:
            self._key_name = self.site_name or 'site'
            self._key_type = Text()
            self._sample_table = None
            self._column_names = self._headers
            self._column_types = self._types
            MappedSequence.__init__(self, [], [])

        _VERSION_REGISTRY[self.version] = self

    @property
    def headers(self):
        """The actual header for every column, including the fixed columns."""
        return self._headers

    @property
    def check_columns(self):
        """A mapping of actual check header to :class:`FormCheck`."""
        return OrderedDict(zip(self._check_headers, self._checks))

    #: Alias for :attr:`check_columns`.
    header_checks = check_columns
    header_map = check_columns

    @property
    def records(self):
        """The dispatched value of every work order and check, by group."""
        return self._snapshots

    #: Alias for :attr:`records`.
    dispatched = records
    sent = records

    @property
    def forms(self):
        """The dispatched wide TableSet (this object)."""
        return self

    #: Aliases for :attr:`forms`.
    wide = forms
    table_set = forms

    @property
    def value_map(self):
        """The dispatched value of every check, by group and work order."""
        return OrderedDict(
            (key, OrderedDict((work_order, value['values']) for work_order, value in snapshot.items()))
            for key, snapshot in self._snapshots.items()
        )

    @property
    def work_order_header(self):
        """The actual header of the work-order column."""
        return self._work_order_header

    @work_order_header.setter
    def work_order_header(self, value):
        self._work_order_header_name = value

    @property
    def project_header(self):
        """The actual header of the project column."""
        return self._project_header

    @project_header.setter
    def project_header(self, value):
        self._project_header_name = value

    @property
    def checks(self):
        return tuple(self._checks)

    def _fixed_headers(self):
        if self.include_work_order:
            return [self._work_order_header_name, self._project_header_name]
        return [self._project_header_name]

    def _build_headers(self, labels):
        labels = list(labels)
        values = list(deduplicate(self._fixed_headers() + labels, column_names=True))
        self._headers = tuple(values)
        offset = 1 if self.include_work_order else 0
        self._work_order_header = values[0] if self.include_work_order else None
        self._project_header = values[offset]
        self._check_headers = values[offset + 1:]

    def _map_headers(self):
        values = list(self._headers)
        offset = 1 if self.include_work_order else 0
        self._work_order_header = values[0] if self.include_work_order and values else None
        self._project_header = values[offset] if len(values) > offset else self._project_header_name
        self._check_headers = values[offset + 1:offset + 1 + len(self._checks)]

    def _read_tables(self, tables, checks):
        if isinstance(tables, TableSet):
            if not len(tables):
                raise ValueError('The detail TableSet is empty.')

            if self.site_name is None:
                self.site_name = tables.key_name

            if len(tables):
                first = tables[0]
                if self.round_name is None:
                    self.round_name = first.key_name if isinstance(first, TableSet) else 'round'

            if not checks:
                first_value = tables[0]
                while isinstance(first_value, TableSet):
                    first_value = first_value[0]
                checks = _infer_checks(first_value, self.columns)
                self._checks = checks

            for site, value in tables.items():
                if isinstance(value, TableSet):
                    for round_key, table in value.items():
                        self._read_table(site, round_key, table, checks)
                else:
                    self._read_table(site, None, value, checks)
        elif isinstance(tables, Table):
            self._read_table(None, None, tables, checks)
        else:
            raise ValueError('tables must be an agate.Table or agate.TableSet.')

        if not checks:
            self._checks = []

    def _read_table(self, site, round_key, table, checks):
        resolved = _resolve_columns(table, self.columns)

        if not checks:
            checks = _infer_checks(table, self.columns)
            self._checks = checks

        snapshots = OrderedDict()
        work_orders = []

        for row in table.rows:
            work_order = row[resolved[WORK_ORDER]]
            work_order_key = _key(work_order)

            if work_order_key not in snapshots:
                snapshots[work_order_key] = {'project': None, 'values': OrderedDict(), 'work_order': work_order}
                work_orders.append(work_order)

            snapshot = snapshots[work_order_key]

            row_project = row[resolved[PROJECT]] if resolved[PROJECT] else None
            if snapshot['project'] is None and row_project is not None:
                snapshot['project'] = row_project

            check_id = _key(row[resolved[CHECK]])

            for check in checks:
                if check.check != check_id:
                    continue

                raw = row[resolved[NUMBER]] if resolved[NUMBER] else None

                if isinstance(check.data_type, Text):
                    text = row[resolved[TEXT]] if resolved[TEXT] else None
                    raw = text if text is not None else raw
                elif raw is None and resolved[TEXT]:
                    raw = row[resolved[TEXT]]

                try:
                    value = _value_for(check, raw)
                except CastError:
                    value = raw

                snapshot['values'][check.check] = value
                break

        key = _group_key(site, round_key)
        self._groups[key] = {
            'site': site,
            'round': round_key,
            'work_orders': work_orders,
        }
        self._snapshots[key] = snapshots
        self._lookup[key] = resolved

    def _build_table(self, key):
        group = self._groups[key]
        rows = []

        for work_order in group['work_orders']:
            snapshot = self._snapshots[key][_key(work_order)]
            row = []

            if self.include_work_order:
                row.append(snapshot.get('work_order', work_order))

            row.append(snapshot['project'])

            for check in self._checks:
                row.append(snapshot['values'].get(check.check))

            rows.append(row)

        return Table(
            rows,
            self._headers,
            self._types,
            row_names=group['work_orders'],
        )

    def build(self):
        """
        Build the wide forms described by this record.

        The result is a two-level :class:`.TableSet` with the same shape as the
        detail TableSet. All tables in a version have identical column names,
        order and types, whether or not a group contains a given check.
        """
        if not self._groups:
            return TableSet([], [])

        output = OrderedDict()

        for key in self._groups:
            group = self._groups[key]
            site = group['site']

            if site not in output:
                output[site] = OrderedDict()

            output[site][group['round']] = self._build_table(key)

        tablesets = []

        for site, groups in output.items():
            tablesets.append(TableSet(
                list(groups.values()),
                list(groups.keys()),
                key_name=self.round_name or 'round',
                key_type=Text(),
            ))

        return TableSet(
            tablesets,
            list(output.keys()),
            key_name=self.site_name or 'site',
            key_type=Text(),
        )

    #: Alias for :meth:`build`.
    build_tables = build

    @property
    def tables(self):
        """The dispatched wide :class:`.TableSet`."""
        return self

    def to_dict(self):
        """
        Return a JSON-serializable dispatch record.
        """
        groups = []

        for key, group in self._groups.items():
            groups.append({
                'site': group['site'],
                'round': group['round'],
                'work_orders': [_json_value(work_order) for work_order in group['work_orders']],
            })

        snapshots = []

        for key, snapshot in self._snapshots.items():
            work_orders = []

            for work_order, value in snapshot.items():
                values = []

                for check in self._checks:
                    if check.check not in value['values']:
                        continue

                    values.append({
                        'check': check.check,
                        'value': _json_value(value['values'][check.check]),
                    })

                work_orders.append({
                    'work_order': _json_value(work_order),
                    'project': _json_value(value['project']),
                    'values': values,
                })

            snapshots.append({
                'site': self._groups[key]['site'],
                'round': self._groups[key]['round'],
                'work_orders': work_orders,
            })

        return {
            'format': 'agate-form-version',
            'version': self.version,
            'checks': [check.to_dict() for check in self._checks],
            'headers': list(self._headers),
            'include_work_order': self.include_work_order,
            'work_order_header': self._work_order_header,
            'project_header': self._project_header,
            'columns': self.columns,
            'site_name': self.site_name,
            'round_name': self.round_name,
            'groups': groups,
            'snapshots': snapshots,
        }

    def save(self, path):
        """
        Write this dispatch record to a JSON file or file-like object.

        :param path: A file path or a file-like object.
        """
        data = self.to_dict()

        if hasattr(path, 'write'):
            json.dump(data, path, ensure_ascii=False)
            return

        dirname = os.path.dirname(path)

        if dirname and not os.path.exists(dirname):
            os.makedirs(dirname)

        with open(path, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False)

    @classmethod
    def from_dict(cls, data):
        """
        Create a dispatch record from a dictionary produced by
        :meth:`to_dict`.
        """
        checks = [_parse_check(item) for item in data.get('checks', [])]

        version = cls.__new__(cls)
        version.version = data['version']
        version.columns = dict(DEFAULT_COLUMNS)
        version.columns.update(data.get('columns') or {})
        version.site_name = data.get('site_name')
        version.round_name = data.get('round_name')
        version._checks = checks
        version.include_work_order = data.get('include_work_order', False)
        version._work_order_header_name = data.get('work_order_header') or DEFAULT_WORK_ORDER_HEADER
        version._project_header_name = data.get('project_header') or PROJECT
        version._headers = tuple(data.get('headers') or deduplicate(
            version._fixed_headers() + [check.label for check in checks],
            column_names=True
        ))
        version._work_order_header = None
        version._project_header = None
        version._check_headers = []
        version._groups = OrderedDict()
        version._snapshots = OrderedDict()
        version._lookup = OrderedDict()
        fixed = [Text()] if version.include_work_order else []
        version._types = tuple(fixed + [Text()] + [check.data_type for check in checks])
        version._map_headers()

        for group in data.get('groups', []):
            key = _group_key(group.get('site'), group.get('round'))
            version._groups[key] = {
                'site': group.get('site'),
                'round': group.get('round'),
                'work_orders': list(group.get('work_orders', [])),
            }

        for snapshot_data in data.get('snapshots', []):
            key = _group_key(snapshot_data.get('site'), snapshot_data.get('round'))
            snapshots = OrderedDict()

            for item in snapshot_data.get('work_orders', []):
                values = OrderedDict()

                for value in item.get('values', []):
                    check = None
                    for candidate in checks:
                        if candidate.check == value['check']:
                            check = candidate
                            break

                    if check is None:
                        continue

                    raw = value.get('value')

                    if raw is None:
                        values[check.check] = None
                    elif isinstance(check.data_type, Number):
                        try:
                            values[check.check] = Decimal(str(raw))
                        except Exception:
                            values[check.check] = raw
                    else:
                        values[check.check] = raw

                snapshots[_key(item['work_order'])] = {
                    'project': item.get('project'),
                    'values': values,
                    'work_order': item['work_order'],
                }

            version._snapshots[key] = snapshots
            version._lookup[key] = OrderedDict()

        wide = version.build()

        if len(wide):
            TableSet.__init__(
                version,
                list(wide.values()),
                list(wide.keys()),
                key_name=version.site_name or 'site',
                key_type=Text(),
                _is_fork=True,
            )
        else:
            version._key_name = version.site_name or 'site'
            version._key_type = Text()
            version._sample_table = None
            version._column_names = version._headers
            version._column_types = version._types
            MappedSequence.__init__(version, [], [])

        _VERSION_REGISTRY[version.version] = version

        return version

    @classmethod
    def load(cls, path):
        """
        Load a dispatch record saved by :meth:`save`.

        :param path: A file path or file-like object.
        """
        if hasattr(path, 'read'):
            data = json.load(path)
        else:
            with open(path, encoding='utf-8') as f:
                data = json.load(f)

        return cls.from_dict(data)

    #: Alias for :meth:`save`.
    to_json = save
    #: Alias for :meth:`load`.
    from_json = load

    def backfill(self, details, submissions, site=None, round=None, columns=None):
        """
        Merge returned forms into the current details.

        This is the same as :meth:`FormBook.backfill`, using this version and
        any other versions that have been created or loaded. Submissions from
        several saved versions may be collected in a single call.

        :param details:
            The current detail tables, with the same grouping as the
            dispatched version.
        :param submissions:
            A sequence of :class:`FormSubmission` objects (or bare tables with
            explicit ``site`` and ``round`` arguments). Rows and columns may be
            reordered or omitted.
        :param site:
            Default site for submissions that don't specify one.
        :param round:
            Default round for submissions that don't specify one.
        :returns:
            A new detail TableSet with the same grouping, row order and column
            types as ``details``. It is not changed if any problem is found.
        """
        versions = list(_VERSION_REGISTRY.values())

        if self not in versions:
            versions.append(self)

        book = FormBook(versions)
        book.default_version = self.version
        return book.backfill(details, submissions, site=site, round=round, columns=columns)

    #: Aliases for :meth:`backfill`.
    apply = backfill
    collect = backfill

    def merge(self, details, submissions, site=None, round=None, columns=None):
        """Alias for :meth:`backfill`."""
        return self.backfill(details, submissions, site=site, round=round, columns=columns)

    def update(self, details, submissions, site=None, round=None, columns=None):
        """Alias for :meth:`backfill`."""
        return self.backfill(details, submissions, site=site, round=round, columns=columns)

    def __repr__(self):
        return '<FormVersion %r: %i groups, %i checks>' % (self.version, len(self._groups), len(self._checks))


def form_version(tables, checks=None, version=None, **kwargs):
    """Create a :class:`FormVersion` from detail tables."""
    return dispatch(tables, checks, version=version, **kwargs)


def dispatch_version(tables, checks=None, version=None, **kwargs):
    """Create a :class:`FormVersion` from detail tables."""
    return dispatch(tables, checks, version=version, **kwargs)


def load_form_version(path):
    """Load a saved :class:`FormVersion`."""
    return FormVersion.load(path)


def load_form_book(path):
    """Load a saved :class:`FormBook`."""
    return FormBook.load(path)


def submit(table, version, site=None, round=None, submission_id=None):
    """Create a :class:`FormSubmission`."""
    return FormSubmission(table, version, site, round, submission_id)


def submission(table, version=None, site=None, round=None, submission_id=None):
    """Create a :class:`FormSubmission`."""
    return FormSubmission(table, version, site, round, submission_id)


class FormBook:
    """
    A collection of dispatch versions.

    A book is useful when returned forms from several versions are collected
    together: each submission is matched to its own version's dispatch record,
    and all of them are merged into the details in one atomic operation.

    :param versions: A sequence of :class:`FormVersion` objects.
    """
    def __init__(self, versions=None):
        self._versions = OrderedDict()
        self.default_version = None

        for version in versions or []:
            self.add(version)

    def add(self, version):
        if not isinstance(version, FormVersion):
            raise ValueError('FormBook versions must be FormVersion objects.')

        self._versions[version.version] = version
        return version

    def __getitem__(self, key):
        return self._versions[key]

    def __contains__(self, key):
        return key in self._versions

    def __iter__(self):
        return iter(self._versions.values())

    def __len__(self):
        return len(self._versions)

    def keys(self):
        return self._versions.keys()

    def values(self):
        return self._versions.values()

    def items(self):
        return self._versions.items()

    @property
    def versions(self):
        return self._versions

    def save(self, path):
        """
        Write every dispatch record in this book to a JSON file or file-like
        object.
        """
        data = {
            'format': 'agate-form-book',
            'versions': [version.to_dict() for version in self._versions.values()],
        }

        if hasattr(path, 'write'):
            json.dump(data, path, ensure_ascii=False)
            return

        dirname = os.path.dirname(path)

        if dirname and not os.path.exists(dirname):
            os.makedirs(dirname)

        with open(path, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False)

    @classmethod
    def load(cls, path):
        """
        Load a book saved by :meth:`save`.
        """
        if hasattr(path, 'read'):
            data = json.load(path)
        else:
            with open(path, encoding='utf-8') as f:
                data = json.load(f)

        return cls([FormVersion.from_dict(item) for item in data.get('versions', [])])

    #: Alias for :meth:`save`.
    to_json = save
    #: Alias for :meth:`load`.
    from_json = load

    def _resolve_version(self, submission_version):
        if submission_version is None:
            if self.default_version is not None:
                return self._versions.get(self.default_version)
            if len(self._versions) == 1:
                return next(iter(self._versions.values()))
            return None

        return self._versions.get(submission_version)

    def backfill(self, details, submissions, site=None, round=None, columns=None):
        """
        Merge returned forms into the current details.

        Returned values are compared with the value dispatched for the same
        check and work order, using the check's type. Rows and columns that a
        submission omits keep their current values; an included blank cell
        clears an existing check. A value in a cell that only fills out a
        blank column is reported rather than creating a detail.

        Every conflict and misplaced value is reported at once, with ``site``,
        ``round``, ``work_order``, ``check`` and ``header`` fields, and no
        detail is changed if any problem is found.

        :param details:
            The current detail tables: a two-level :class:`.TableSet`.
        :param submissions:
            A sequence of :class:`FormSubmission`, :class:`.Table`, dictionary
            or tuple submissions.
        :param site:
            Default site for submissions that don't specify one.
        :param round:
            Default round for submissions that don't specify one.
        :param columns:
            A dictionary overriding the detail column names. Defaults to the
            names used by the dispatch versions.
        :returns:
            A new detail TableSet with the same grouping, row order and column
            types as ``details``.
        """
        if not isinstance(details, TableSet):
            raise ValueError('details must be a two-level agate.TableSet.')

        submissions = self._normalize_submissions(submissions)

        error_list = []
        current = self._index_details(details, error_list, columns)
        proposals = OrderedDict()

        for index, submission in enumerate(submissions):
            version_id = None
            submission_id = index

            if isinstance(submission, FormSubmission):
                version_id = submission.version
                submission_id = submission.submission_id if submission.submission_id is not None else index
            elif isinstance(submission, dict):
                version_id = submission.get('version')
                submission_id = submission.get('submission_id', index)
            elif isinstance(submission, (tuple, list)):
                version_id = submission[1] if len(submission) > 1 else None
                submission_id = submission[4] if len(submission) > 4 and submission[4] is not None else index

            version = self._resolve_version(version_id)

            if version is None:
                table, sub_version, sub_site, sub_round, sub_id = self._parts(submission, site, round, index)
                error_list.append({
                    'kind': 'version',
                    'site': sub_site,
                    'round': sub_round,
                    'work_order': None,
                    'check': None,
                    'header': None,
                    'submission': sub_id,
                    'version': sub_version,
                    'message': 'No dispatch record for version %r.' % (sub_version,),
                })
                continue

            table, sub_version, sub_site, sub_round, sub_id = self._parts(
                submission, site, round, submission_id
            )

            if sub_site is None or (sub_round is None and any(group['round'] is not None
                                                              for group in version._groups.values())):
                if len(version._groups) == 1:
                    group = next(iter(version._groups.values()))
                    if sub_site is None:
                        sub_site = group['site']
                    if sub_round is None:
                        sub_round = group['round']

            key = _group_key(sub_site, sub_round)

            if key not in version._snapshots:
                error_list.append({
                    'kind': 'group',
                    'site': sub_site,
                    'round': sub_round,
                    'work_order': None,
                    'check': None,
                    'header': None,
                    'submission': sub_id,
                    'version': version.version,
                    'message': 'No dispatched form for site %r round %r.' % (sub_site, sub_round),
                })
                continue

            self._collect_submission(version, key, table, sub_site, sub_round, sub_id, current, proposals,
                                     error_list)

        self._combine(proposals, current, error_list)

        if error_list:
            kinds = {error['kind'] for error in error_list}

            if kinds == {'placement'}:
                raise FormPlacementError('The submission contains misplaced values.', errors=error_list)
            if kinds <= {'conflict', 'stale'}:
                raise FormConflictError('The submissions conflict with each other or the current details.',
                                        errors=error_list)
            raise FormError('The submissions could not be applied.', errors=error_list)

        updates = OrderedDict()

        for key, proposal in proposals.items():
            updates[key] = {'value': proposal['value'], 'check': proposal['check']}

        return self._apply(details, current, updates)

    #: Aliases for :meth:`backfill`.
    apply = backfill
    collect = backfill

    def merge(self, details, submissions, site=None, round=None, columns=None):
        """Alias for :meth:`backfill`."""
        return self.backfill(details, submissions, site=site, round=round, columns=columns)

    def update(self, details, submissions, site=None, round=None, columns=None):
        """Alias for :meth:`backfill`."""
        return self.backfill(details, submissions, site=site, round=round, columns=columns)

    def _normalize_submissions(self, submissions):
        if isinstance(submissions, FormSubmission):
            return [submissions]

        if isinstance(submissions, Table):
            return [FormSubmission(submissions, self.default_version)]

        if isinstance(submissions, TableSet):
            output = []

            for site, value in submissions.items():
                if isinstance(value, TableSet):
                    for round_key, table in value.items():
                        output.append(FormSubmission(table, self.default_version, site, round_key))
                else:
                    output.append(FormSubmission(value, self.default_version, site, None))

            return output

        if isinstance(submissions, dict):
            if 'table' in submissions or 'form' in submissions or 'data' in submissions:
                return [submissions]

            output = []

            for key, value in submissions.items():
                if isinstance(key, tuple) and len(key) == 2:
                    if isinstance(value, TableSet):
                        for round_key, table in value.items():
                            output.append(FormSubmission(table, self.default_version, key[0], round_key))
                    elif isinstance(value, (list, tuple)) and not isinstance(value, Table):
                        for table in value:
                            output.append(FormSubmission(table, self.default_version, key[0], key[1]))
                    else:
                        output.append(FormSubmission(value, self.default_version, key[0], key[1]))
                elif isinstance(value, TableSet):
                    for site, inner in value.items():
                        if isinstance(inner, TableSet):
                            for round_key, table in inner.items():
                                output.append(FormSubmission(table, key, site, round_key))
                        else:
                            output.append(FormSubmission(inner, key, site, None))
                elif isinstance(value, (list, tuple)) and not isinstance(value, Table):
                    for table in value:
                        output.append(FormSubmission(table, key))
                elif isinstance(value, FormSubmission):
                    if value.version is None:
                        value.version = key
                    output.append(value)
                elif isinstance(value, Table):
                    output.append(FormSubmission(value, key))

            return output

        output = []

        for submission in submissions:
            if isinstance(submission, (FormSubmission, tuple, list)):
                output.append(submission)
            else:
                output.extend(self._normalize_submissions(submission))

        return output

    def _parts(self, submission, site, round_key, index):
        if isinstance(submission, FormSubmission):
            return (submission.table, submission.version, submission.site, submission.round,
                    submission.submission_id if submission.submission_id is not None else index)

        if isinstance(submission, dict):
            return (submission.get('table', submission.get('form', submission.get('data'))),
                    submission.get('version'), submission.get('site', site), submission.get('round', round_key),
                    submission.get('submission_id', index))

        if isinstance(submission, (tuple, list)):
            values = list(submission) + [None, None, None, None]
            return (values[0], values[1], values[2] if values[2] is not None else site,
                    values[3] if values[3] is not None else round_key,
                    values[4] if values[4] is not None else index)

        if isinstance(submission, Table):
            return submission, None, site, round_key, index

        raise ValueError('Submissions must be FormSubmission, Table, dict or tuple objects.')

    def _index_details(self, details, error_list, columns=None):
        index = OrderedDict()
        column_choices = []

        if columns:
            column_choices.append(columns)

        for version in self._versions.values():
            column_choices.append(version.columns)

        column_choices.append({})

        resolved = None
        first_table = None

        for value in details.values():
            if isinstance(value, TableSet):
                if len(value):
                    first_table = value[0]
                    break
            else:
                first_table = value
                break

        if first_table is None:
            return index

        for candidate in column_choices:
            try:
                resolved = _resolve_columns(first_table, candidate)
                break
            except ValueError:
                continue

        if resolved is None:
            raise ValueError('The details table has no work-order or check columns.')

        for site, value in details.items():
            if isinstance(value, TableSet):
                for round_key, table in value.items():
                    index[_group_key(site, round_key)] = {
                        'site': site,
                        'round': round_key,
                        'table': table,
                        'columns': None,
                        'rows': OrderedDict(),
                    }
            else:
                index[_group_key(site, None)] = {
                    'site': site,
                    'round': None,
                    'table': value,
                    'columns': None,
                    'rows': OrderedDict(),
                }

        for key, group in index.items():
            table = group['table']
            columns = _resolve_columns(table, resolved)
            group['columns'] = columns

            for row_index, row in enumerate(table.rows):
                work_order = row[columns[WORK_ORDER]]
                check = row[columns[CHECK]]

                work_order = _key(work_order)
                check = _key(check)

                if work_order not in group['rows']:
                    group['rows'][work_order] = {}

                group['rows'][work_order][check] = {
                    'row_index': row_index,
                    'number': row[columns[NUMBER]] if columns[NUMBER] else None,
                    'text': row[columns[TEXT]] if columns[TEXT] else None,
                }

        return index

    def _collect_submission(self, version, key, table, site, round_key, submission_id, current, proposals,
                            error_list):
        snapshot = version._snapshots[key]
        headers = list(version._headers)
        header_checks = OrderedDict(zip(version._check_headers, version._checks))
        table_columns = list(table.column_names)
        project_column = None
        work_order_column = None

        for candidate in (version.project_header, version.columns[PROJECT], PROJECT, 'project'):
            if candidate in table_columns:
                project_column = candidate
                break

        if version.work_order_header is not None:
            for candidate in (version.work_order_header,) + COLUMN_ALIASES[WORK_ORDER]:
                if candidate in table_columns:
                    work_order_column = candidate
                    break

        if work_order_column is None:
            for candidate in (version.columns[WORK_ORDER],) + COLUMN_ALIASES[WORK_ORDER]:
                if candidate in table_columns:
                    work_order_column = candidate
                    break

        if work_order_column is None:
            unknown = [name for name in table_columns
                       if name not in header_checks and name not in headers and name != project_column]

            if len(unknown) == 1 and table.row_names is None:
                work_order_column = unknown[0]
            elif table.row_names is not None:
                work_order_column = None
            elif len(unknown) == 1:
                work_order_column = unknown[0]
            else:
                error_list.append({
                    'kind': 'submission',
                    'site': site,
                    'round': round_key,
                    'work_order': None,
                    'check': None,
                    'header': None,
                    'submission': submission_id,
                    'version': version.version,
                    'message': 'The submission has no work-order column.',
                })
                return

        check_headers = OrderedDict()

        for header in table_columns:
            if header == work_order_column or header == project_column:
                continue

            if header not in header_checks:
                error_list.append({
                    'kind': 'header',
                    'site': site,
                    'round': round_key,
                    'work_order': None,
                    'check': None,
                    'header': header,
                    'submission': submission_id,
                    'version': version.version,
                    'message': 'Header %r is not part of version %r.' % (header, version.version),
                })
                continue

            check_headers[header] = header_checks[header]

        for row_index, row in enumerate(table.rows):
            if work_order_column is not None:
                work_order = row[work_order_column]
            else:
                work_order = table.row_names[row_index]

            work_order_key = _key(work_order)

            if work_order_key not in snapshot:
                error_list.append({
                    'kind': 'work_order',
                    'site': site,
                    'round': round_key,
                    'work_order': work_order,
                    'check': None,
                    'header': None,
                    'submission': submission_id,
                    'version': version.version,
                    'message': 'Work order %r was not dispatched for site %r round %r.' % (
                        work_order, site, round_key
                    ),
                })
                continue

            snapshot_row = snapshot[work_order_key]

            if project_column is not None and snapshot_row['project'] is not None:
                returned_project = row[project_column]

                if not _values_equal(returned_project, snapshot_row['project'], FormCheck('project', type=TEXT)):
                    error_list.append({
                        'kind': 'project',
                        'site': site,
                        'round': round_key,
                        'work_order': work_order,
                        'check': None,
                        'header': PROJECT,
                        'submission': submission_id,
                        'version': version.version,
                        'message': 'Project for work order %r does not match the dispatched value.' % (work_order,),
                    })
                    continue

            group = current.get(key)

            if group is None:
                error_list.append({
                    'kind': 'group',
                    'site': site,
                    'round': round_key,
                    'work_order': work_order,
                    'check': None,
                    'header': None,
                    'submission': submission_id,
                    'version': version.version,
                    'message': 'The current details have no group for site %r round %r.' % (site, round_key),
                })
                continue

            detail_row = group['rows'].get(work_order_key, {})

            for header, check in check_headers.items():
                check_id = _key(check.check)
                exists = check_id in snapshot_row['values']
                raw = row[header]
                blank = _is_blank(raw)

                if not exists:
                    if blank:
                        continue

                    error_list.append({
                        'kind': 'placement',
                        'site': site,
                        'round': round_key,
                        'work_order': work_order,
                        'check': check.check,
                        'header': header,
                        'submission': submission_id,
                        'version': version.version,
                        'value': raw,
                        'message': 'A value was returned for header %r of work order %r, but that check '
                                   'was not dispatched.' % (header, work_order),
                    })
                    continue

                dispatched = snapshot_row['values'][check_id]

                if blank:
                    value = None
                else:
                    try:
                        value = check.data_type.cast(raw)
                    except CastError:
                        error_list.append({
                            'kind': 'cast',
                            'site': site,
                            'round': round_key,
                            'work_order': work_order,
                            'check': check.check,
                            'header': header,
                            'submission': submission_id,
                            'version': version.version,
                            'value': raw,
                            'message': 'Value %r for header %r is not a valid %s value.' % (
                                raw, header, check.type
                            ),
                        })
                        continue

                if _values_equal(value, dispatched, check):
                    continue

                if check_id not in detail_row:
                    error_list.append({
                        'kind': 'stale',
                        'site': site,
                        'round': round_key,
                        'work_order': work_order,
                        'check': check.check,
                        'header': header,
                        'submission': submission_id,
                        'version': version.version,
                        'value': value,
                        'message': 'Check %r of work order %r no longer exists in the current details.' % (
                            check.check, work_order
                        ),
                    })
                    continue

                current_value = _detail_value(detail_row[check_id], check)

                if not _values_equal(current_value, dispatched, check):
                    if _values_equal(value, current_value, check):
                        continue

                    error_list.append({
                        'kind': 'stale',
                        'site': site,
                        'round': round_key,
                        'work_order': work_order,
                        'check': check.check,
                        'header': header,
                        'submission': submission_id,
                        'version': version.version,
                        'value': value,
                        'current': current_value,
                        'message': 'Check %r of work order %r changed after version %r was dispatched; '
                                   'the returned value %r conflicts with the current value %r.' % (
                                       check.check, work_order, version.version, value, current_value
                                   ),
                    })
                    continue

                proposal_key = (key, work_order_key, check_id)
                proposal = proposals.get(proposal_key)

                if proposal is None:
                    proposals[proposal_key] = {
                        'value': value,
                        'check': check,
                        'proposals': [{
                            'value': value,
                            'submission': submission_id,
                            'header': header,
                            'version': version.version,
                            'site': site,
                            'round': round_key,
                            'work_order': work_order,
                            'check': check.check,
                        }],
                    }
                else:
                    proposal['proposals'].append({
                        'value': value,
                        'submission': submission_id,
                        'header': header,
                        'version': version.version,
                        'site': site,
                        'round': round_key,
                        'work_order': work_order,
                        'check': check.check,
                    })

    def _combine(self, proposals, current, error_list):
        for key, proposal in list(proposals.items()):
            check = proposal['check']
            first = proposal['proposals'][0]['value']
            differing = [item for item in proposal['proposals'] if not _values_equal(item['value'], first, check)]

            if not differing:
                proposal['value'] = first
                continue

            for item in proposal['proposals']:
                error_list.append({
                    'kind': 'conflict',
                    'site': item['site'],
                    'round': item['round'],
                    'work_order': item['work_order'],
                    'check': item['check'],
                    'header': item['header'],
                    'submission': item['submission'],
                    'version': item['version'],
                    'value': item['value'],
                    'values': [other['value'] for other in proposal['proposals']],
                    'submissions': [other['submission'] for other in proposal['proposals']],
                    'headers': [other['header'] for other in proposal['proposals']],
                    'message': 'Submissions %r (%r) disagree on a new value for check %r of work order %r.' % (
                        [other['submission'] for other in proposal['proposals']],
                        [other['header'] for other in proposal['proposals']],
                        item['check'],
                        item['work_order'],
                    ),
                })

            del proposals[key]

    def _apply(self, details, current, updates):
        new_rows = OrderedDict()

        for key, update in updates.items():
            group_key, work_order, check_id = key
            group = current[group_key]
            table = group['table']
            columns = group['columns']
            entry = group['rows'][work_order][check_id]
            row_index = entry['row_index']

            if group_key not in new_rows:
                new_rows[group_key] = list(table.rows)

            row = new_rows[group_key][row_index]
            values = list(row.values())
            column = columns[NUMBER] if isinstance(update['check'].data_type, Number) else columns[TEXT]
            values[table.column_names.index(column)] = update['value']
            new_rows[group_key][row_index] = Row(values, table.column_names)

        output_tables = OrderedDict()
        output_sets = OrderedDict()

        for site, value in details.items():
            if isinstance(value, TableSet):
                groups = OrderedDict()

                for round_key, table in value.items():
                    key = _group_key(site, round_key)
                    rows = new_rows.get(key)
                    groups[round_key] = table._fork(rows) if rows is not None else table

                output_sets[site] = TableSet(
                    list(groups.values()),
                    list(groups.keys()),
                    key_name=value.key_name,
                    key_type=value.key_type,
                    _is_fork=True,
                )
            else:
                key = _group_key(site, None)
                rows = new_rows.get(key)
                output_tables[site] = value._fork(rows) if rows is not None else value

        if output_sets and not output_tables:
            return details._fork(list(output_sets.values()), list(output_sets.keys()))

        return output_tables


class FormSubmission:
    """
    A returned wide form together with the metadata that identifies its
    dispatch.

    :param table: The returned :class:`.Table`.
    :param version: The dispatch version the form belongs to.
    :param site: The site the form was dispatched for.
    :param round: The review round the form was dispatched for.
    :param submission_id: An optional identifier used when reporting problems.
    """
    def __init__(self, table, version=None, site=None, round=None, submission_id=None):
        if not isinstance(table, Table):
            raise ValueError('A FormSubmission table must be an agate.Table.')

        self.table = table
        self.version = version
        self.site = site
        self.round = round
        self.submission_id = submission_id

    @property
    def form(self):
        return self.table

    def __repr__(self):
        return '<FormSubmission version=%r site=%r round=%r>' % (self.version, self.site, self.round)


def dispatch(tables, checks=None, version=None, **kwargs):
    """
    Dispatch wide forms from a TableSet (site then round) or from a Table.

    When called on a :class:`.TableSet`, the result is a :class:`FormVersion`,
    which is also the two-level TableSet of wide forms and can be saved with
    :meth:`FormVersion.save`.

    :param checks: The ordered checks, as for :class:`FormVersion`.
    :param version: An identifier for the dispatch version.
    """
    if version is None and 'version' in kwargs:
        version = kwargs.pop('version')

    if version is None:
        raise ValueError('A dispatch version is required.')

    return FormVersion(version, checks, tables=tables, **kwargs)


def dispatch_forms(tables, checks=None, version=None, **kwargs):
    """Alias for :func:`dispatch`."""
    return dispatch(tables, checks, version=version, **kwargs)


def backfill_forms(details, submissions, versions=None, site=None, round=None, columns=None):
    """
    Merge returned forms into the current details.

    :param details: The current detail :class:`.TableSet`.
    :param submissions: A sequence of :class:`FormSubmission` objects (or
        tables, dictionaries or tuples with metadata).
    :param versions: The dispatch versions to use. If omitted, versions that
        have been created or loaded are used.
    """
    if versions is None:
        versions = list(_VERSION_REGISTRY.values())
    else:
        versions = list(versions)

    return FormBook(versions).backfill(details, submissions, site=site, round=round, columns=columns)


def collect_forms(details, submissions, versions=None, site=None, round=None, columns=None):
    """Alias for :func:`backfill_forms`."""
    return backfill_forms(details, submissions, versions=versions, site=site, round=round, columns=columns)

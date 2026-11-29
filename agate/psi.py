"""
Daily population stability index (PSI) reports for buyer channel
distributions.

The :class:`PsiReporter` consumes batches of order revisions, keeps the
current order state, and publishes immutable snapshots of daily reports.
Orders are versioned: a revision is applied only when it is not older than
the revision already known for that order. Batches are atomic, so a
conflicting revision leaves both the order state and the published reports
untouched.

A daily report compares two buyer populations:

* the buyers with an order on the report date, and
* the buyers with an order in the fixed reference period, excluding those
  buyers which are present on the report date.

Each buyer contributes one channel, taken from the last order (by business
date and then by text order id). Channels are grouped into ``A``, ``B``,
``other`` and ``missing``.
"""

import json
from collections import Counter
from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal, localcontext
from os import PathLike

BUCKETS = ('A', 'B', 'other', 'missing')

_ADD_OPERATIONS = frozenset(('add', 'new', 'create', 'insert', 'upsert', '新增', '添加', '补录'))
_CORRECT_OPERATIONS = frozenset(('correct', 'update', 'amend', 'change', '更正', '修改', '纠正'))
_CANCEL_OPERATIONS = frozenset(('cancel', 'delete', 'void', 'remove', '撤单', '撤销', '删除'))

DEFAULT_COLUMN_NAMES = {
    'order_id': 'order_id',
    'revision': 'revision',
    'operation': 'operation',
    'buyer_id': 'buyer_id',
    'business_date': 'business_date',
    'channel': 'channel',
}

_COLUMN_ALIASES = {
    'order_id': ('order_id', 'orderid', 'order', 'order_no', 'order_number', '订单号', '订单编号'),
    'revision': ('revision', 'rev', 'version', '修订号', '版本号'),
    'operation': ('operation', 'op', 'action', '操作', '操作类型'),
    'buyer_id': ('buyer_id', 'buyerid', 'buyer', 'customer_id', 'customer', '买家号', '买家编号', '买家'),
    'business_date': ('business_date', 'businessdate', 'date', 'order_date', 'day', '业务日期', '日期'),
    'channel': ('channel', '渠道'),
}

_ZERO = Decimal(0)


class PsiError(ValueError):
    """
    Base class for errors raised by :mod:`agate.psi`.
    """


class PsiBatchError(PsiError):
    """
    An invalid batch. The batch has not been applied.
    """


class PsiRowError(PsiBatchError):
    """
    A row could not be interpreted. The batch has not been applied.
    """

    def __init__(self, message, row_index=None):
        self.row_index = row_index

        if row_index is not None:
            message = 'Row %i: %s' % (row_index, message)

        super().__init__(message)


class RevisionConflictError(PsiBatchError):
    """
    Two rows disagree about the content of the same order revision, or a row
    disagrees with the revision already stored. The batch has not been
    applied.
    """

    def __init__(self, conflicts):
        self.conflicts = tuple(sorted(set(conflicts)))

        details = ', '.join(
            'order %r revision %i' % (order_id, revision)
            for order_id, revision in self.conflicts
        )

        super().__init__('Conflicting content for %s. The batch was not applied.' % details)

        if len(self.conflicts) == 1:
            self.order_id, self.revision = self.conflicts[0]
        else:
            self.order_id = None
            self.revision = None


@dataclass(frozen=True)
class OrderState:
    """
    The current state of an order after applying its latest revision.

    ``operation`` is either ``"upsert"`` (an add or correction) or
    ``"cancel"``. Cancelled orders keep their revision as a tombstone so
    that older revisions can still be rejected.
    """

    order_id: str
    revision: int
    operation: str
    buyer_id: str = None
    business_date: date = None
    channel: str = None

    @property
    def canceled(self):
        return self.operation == 'cancel'

    def content(self):
        """
        Return the part of the state that must agree for two rows carrying
        the same order and revision to be considered identical.
        """
        if self.canceled:
            return ('cancel',)

        return ('upsert', self.buyer_id, self.business_date, self.channel)


@dataclass(frozen=True)
class PsiReport:
    """
    An immutable daily PSI report snapshot.

    Counts always contain the four buckets in :data:`BUCKETS` order. When
    either side is empty, ``status`` is ``"no_data"``, ``status_label`` is
    ``"无数据"`` and the proportions, contributions and ``psi`` are `None`.
    """

    report_id: int
    report_date: date
    reference_start: date
    reference_end: date
    daily_counts: dict
    reference_counts: dict
    status: str
    daily_proportions: dict = None
    reference_proportions: dict = None
    contributions: dict = None
    psi: Decimal = None

    @property
    def buckets(self):
        return BUCKETS

    @property
    def daily_total(self):
        return sum(self.daily_counts[bucket] for bucket in BUCKETS)

    @property
    def reference_total(self):
        return sum(self.reference_counts[bucket] for bucket in BUCKETS)

    @property
    def status_label(self):
        return '无数据' if self.status == 'no_data' else '正常'

    @property
    def has_data(self):
        return self.status != 'no_data'

    @property
    def date(self):
        return self.report_date

    @property
    def daily(self):
        return {
            'counts': dict(self.daily_counts),
            'total': self.daily_total,
            'proportions': None if self.daily_proportions is None else dict(self.daily_proportions),
        }

    @property
    def reference(self):
        return {
            'counts': dict(self.reference_counts),
            'total': self.reference_total,
            'proportions': None if self.reference_proportions is None else dict(self.reference_proportions),
        }

    @property
    def psi_value(self):
        return self.psi

    @property
    def psi_total(self):
        return self.psi

    @property
    def bucket_names(self):
        return BUCKETS

    @property
    def daily_count(self):
        return dict(self.daily_counts)

    @property
    def reference_count(self):
        return dict(self.reference_counts)

    @property
    def daily_share(self):
        return None if self.daily_proportions is None else dict(self.daily_proportions)

    @property
    def reference_share(self):
        return None if self.reference_proportions is None else dict(self.reference_proportions)

    def contribution(self, bucket):
        if self.contributions is None:
            return None

        return self.contributions[bucket]

    def bucket_report(self, bucket):
        """
        Return the counts, proportions and contribution for a single bucket.
        """
        if bucket not in BUCKETS:
            raise KeyError(bucket)

        return {
            'bucket': bucket,
            'daily_count': self.daily_counts[bucket],
            'reference_count': self.reference_counts[bucket],
            'daily_proportion': (
                None if self.daily_proportions is None else self.daily_proportions[bucket]
            ),
            'reference_proportion': (
                None if self.reference_proportions is None else self.reference_proportions[bucket]
            ),
            'contribution': None if self.contributions is None else self.contributions[bucket],
        }

    def as_dict(self):
        """
        Return a JSON-friendly representation of the report.
        """

        def _counts(values):
            return {bucket: values[bucket] for bucket in BUCKETS}

        def _decimals(values):
            if values is None:
                return None

            return {bucket: str(values[bucket]) for bucket in BUCKETS}

        return {
            'report_id': self.report_id,
            'report_date': self.report_date.isoformat(),
            'reference_start': self.reference_start.isoformat(),
            'reference_end': self.reference_end.isoformat(),
            'status': self.status,
            'status_label': self.status_label,
            'daily_counts': _counts(self.daily_counts),
            'reference_counts': _counts(self.reference_counts),
            'daily_total': self.daily_total,
            'reference_total': self.reference_total,
            'daily_proportions': _decimals(self.daily_proportions),
            'reference_proportions': _decimals(self.reference_proportions),
            'contributions': _decimals(self.contributions),
            'psi': None if self.psi is None else str(self.psi),
        }

    def __getitem__(self, key):
        aliases = {
            'id': 'report_id',
            'date': 'report_date',
            'business_date': 'report_date',
            'daily_counts': 'daily_counts',
            'reference_counts': 'reference_counts',
            'daily_proportions': 'daily_proportions',
            'reference_proportions': 'reference_proportions',
            'contributions': 'contributions',
            'psi': 'psi',
            'status': 'status',
        }

        if key not in aliases:
            raise KeyError(key)

        return getattr(self, aliases[key])


@dataclass(frozen=True)
class PsiBatchResult:
    """
    Summary of a successfully applied batch.
    """

    changed_order_ids: tuple = ()
    published_reports: tuple = ()
    stale_rows: int = 0
    duplicate_rows: int = 0
    unchanged_rows: int = 0

    @property
    def changed_orders(self):
        return self.changed_order_ids

    @property
    def reports(self):
        return self.published_reports


def _coerce_date(value, field='business_date'):
    if isinstance(value, datetime):
        return value.date()

    if isinstance(value, date):
        return value

    if isinstance(value, str):
        text = value.strip()

        if text:
            try:
                return date.fromisoformat(text)
            except ValueError:
                pass

            for date_format in ('%Y/%m/%d', '%Y%m%d'):
                try:
                    return datetime.strptime(text, date_format).date()
                except ValueError:
                    pass

    raise PsiError('Can not parse %s value %r as a date.' % (field, value))


def _coerce_revision(value, row_index=None):
    invalid = PsiRowError('revision must be a positive integer, not %r.' % (value,), row_index)

    if isinstance(value, bool) or value is None:
        raise invalid

    if isinstance(value, str):
        text = value.strip()

        if not text.isdigit():
            raise invalid

        revision = int(text)

        if str(revision) != text:
            raise invalid
    else:
        try:
            revision = int(value)
        except (TypeError, ValueError):
            raise invalid

        if revision != value:
            raise invalid

    if revision <= 0:
        raise invalid

    return revision


def _coerce_order_id(value, row_index=None):
    if value is None:
        raise PsiRowError('order_id is required.', row_index)

    order_id = str(value)

    if not order_id.strip():
        raise PsiRowError('order_id is required.', row_index)

    return order_id


def _coerce_buyer_id(value, row_index=None):
    if value is None:
        raise PsiRowError('buyer_id is required for an add or correction.', row_index)

    buyer_id = str(value)

    if not buyer_id.strip():
        raise PsiRowError('buyer_id is required for an add or correction.', row_index)

    return buyer_id


def _coerce_channel(value):
    if value is None:
        return None

    channel = str(value).strip()

    return channel or None


def _operation(value, row_index=None):
    if value is None:
        raise PsiRowError('operation is required.', row_index)

    operation = str(value).strip().lower()

    if operation in _ADD_OPERATIONS or operation in _CORRECT_OPERATIONS:
        return 'upsert'

    if operation in _CANCEL_OPERATIONS:
        return 'cancel'

    raise PsiRowError('unknown operation %r.' % (value,), row_index)


def _bucket(channel):
    if channel is None:
        return 'missing'

    channel = str(channel).strip()

    if not channel:
        return 'missing'

    if channel in ('A', 'B'):
        return channel

    return 'other'


class PsiReporter:
    """
    Build daily PSI reports from versioned order batches.

    :param reference_start:
        First business date of the fixed reference period.
    :param reference_end:
        Last business date of the fixed reference period.
    :param column_names:
        Optional mapping from the logical names ``order_id``, ``revision``,
        ``operation``, ``buyer_id``, ``business_date`` and ``channel`` to the
        actual column names in the input tables. A sequence of six names in
        that order is also accepted. Without an explicit mapping, common
        English and Chinese column names are detected automatically.
    :param reference_period:
        A ``(start, end)`` pair accepted as an alternative to passing both
        reference dates separately.
    """

    def __init__(
        self,
        reference_start=None,
        reference_end=None,
        column_names=None,
        reference_period=None,
    ):
        if reference_period is not None:
            if reference_start is not None or reference_end is not None:
                raise ValueError('Pass either reference_period or reference_start/reference_end, not both.')

            reference_start, reference_end = reference_period

        if reference_start is None or reference_end is None:
            raise ValueError('reference_start and reference_end are required.')

        self.reference_start = _coerce_date(reference_start, 'reference_start')
        self.reference_end = _coerce_date(reference_end, 'reference_end')

        if self.reference_start > self.reference_end:
            raise ValueError('reference_start must not be after reference_end.')

        self._column_names = self._normalize_column_names(column_names)

        self._orders = {}
        self._daily_index = {}
        self._reference_orders = {}
        self._reference_bucket_by_buyer = {}
        self._reference_counts = Counter()

        self._reports_by_id = {}
        self._reports_by_date = {}
        self._latest_by_date = {}
        self._next_report_id = 1

    @property
    def column_names(self):
        return dict(self._column_names)

    @property
    def orders(self):
        return dict(self._orders)

    @property
    def reference_counts(self):
        return {bucket: self._reference_counts.get(bucket, 0) for bucket in BUCKETS}

    def _normalize_column_names(self, column_names):
        if column_names is None:
            return dict(DEFAULT_COLUMN_NAMES)

        if isinstance(column_names, dict):
            unknown = set(column_names) - set(DEFAULT_COLUMN_NAMES)

            if unknown:
                raise ValueError('Unknown logical column names: %s' % ', '.join(sorted(unknown)))

            normalized = dict(DEFAULT_COLUMN_NAMES)
            normalized.update(column_names)

            return normalized

        if isinstance(column_names, (list, tuple)) and len(column_names) == 6:
            return dict(zip(DEFAULT_COLUMN_NAMES, column_names))

        raise ValueError('column_names must be a mapping or a sequence of six names.')

    def _resolve_columns(self, table, rows=None):
        if hasattr(table, 'column_names'):
            available = {str(name).strip().lower(): str(name) for name in table.column_names}
        else:
            if rows is None:
                rows = self._rows(table)

            if not rows:
                return self._column_names

            first = rows[0]

            if not hasattr(first, 'keys'):
                return {logical: index for index, logical in enumerate(DEFAULT_COLUMN_NAMES)}

            available = {str(name).strip().lower(): str(name) for name in first.keys()}

        resolved = dict(self._column_names)

        for logical, configured in self._column_names.items():
            if str(configured).strip().lower() in available:
                resolved[logical] = available[str(configured).strip().lower()]
                continue

            for alias in _COLUMN_ALIASES[logical]:
                if alias in available:
                    resolved[logical] = available[alias]
                    break

        return resolved

    def _rows(self, table):
        if hasattr(table, 'rows'):
            return table.rows

        return table

    @staticmethod
    def _value(row, column, row_index):
        if isinstance(column, int):
            try:
                return row[column]
            except (KeyError, IndexError, TypeError):
                raise PsiRowError('missing column %i.' % (column,), row_index)

        if hasattr(row, 'keys'):
            try:
                return row[column]
            except (KeyError, TypeError):
                pass

        try:
            return row[column]
        except (KeyError, IndexError, TypeError):
            raise PsiRowError('missing column %r.' % (column,), row_index)

    def _read_identity(self, row, columns, row_index):
        order_id = _coerce_order_id(
            self._value(row, self._column_for(row, columns, 'order_id'), row_index),
            row_index,
        )
        revision = _coerce_revision(
            self._value(row, self._column_for(row, columns, 'revision'), row_index),
            row_index,
        )

        return order_id, revision

    @staticmethod
    def _column_for(row, columns, logical):
        if isinstance(row, dict):
            column = columns[logical]

            if not isinstance(column, int) and column in row:
                return column

            for candidate in (logical, DEFAULT_COLUMN_NAMES[logical], *_COLUMN_ALIASES[logical]):
                if candidate in row:
                    return candidate

        return columns[logical]

    def _read_state(self, row, columns, row_index, order_id, revision):
        operation = _operation(
            self._value(row, self._column_for(row, columns, 'operation'), row_index),
            row_index,
        )

        if operation == 'cancel':
            return OrderState(order_id, revision, 'cancel')

        buyer_id = _coerce_buyer_id(
            self._value(row, self._column_for(row, columns, 'buyer_id'), row_index),
            row_index,
        )
        business_date = self._value(
            row,
            self._column_for(row, columns, 'business_date'),
            row_index,
        )

        try:
            business_date = _coerce_date(business_date, 'business_date')
        except PsiError as error:
            raise PsiRowError(str(error), row_index)

        channel = _coerce_channel(
            self._value(row, self._column_for(row, columns, 'channel'), row_index)
        )

        return OrderState(order_id, revision, 'upsert', buyer_id, business_date, channel)

    def ingest(self, table):
        """
        Apply one batch of order rows and publish any reports that changed.

        The whole batch is validated before anything is modified. Conflicting
        order revisions and malformed rows raise :class:`PsiBatchError`
        subclasses and leave the reporter unchanged.

        :returns: A :class:`PsiBatchResult`.
        """
        rows = list(self._rows(table))

        if not rows:
            return PsiBatchResult()

        columns = self._resolve_columns(table, rows)

        candidates = []
        stale_rows = 0

        for row_index, row in enumerate(rows):
            order_id, revision = self._read_identity(row, columns, row_index)
            existing = self._orders.get(order_id)

            # Revisions older than the state known before this batch are
            # stale, even if the rest of the row is incomplete.
            if existing is not None and revision < existing.revision:
                stale_rows += 1
                continue

            state = self._read_state(row, columns, row_index, order_id, revision)
            candidates.append(state)

        grouped = {}
        duplicate_rows = 0

        for state in candidates:
            key = (state.order_id, state.revision)
            group = grouped.setdefault(key, [])

            if group:
                if any(item.content() != state.content() for item in group):
                    group.append(state)
                else:
                    duplicate_rows += 1
            else:
                group.append(state)

        conflicts = set()
        revisions = {}

        for key, group in grouped.items():
            first = group[0]

            if any(item.content() != first.content() for item in group[1:]):
                conflicts.add(key)
                continue

            revisions[key] = first

        unchanged_rows = 0

        for key, state in list(revisions.items()):
            order_id, revision = key
            existing = self._orders.get(order_id)

            if existing is not None and existing.revision == revision:
                if existing.content() != state.content():
                    conflicts.add(key)
                else:
                    del revisions[key]
                    unchanged_rows += 1

        if conflicts:
            raise RevisionConflictError(conflicts)

        by_order = {}

        for (order_id, revision), state in revisions.items():
            by_order.setdefault(order_id, []).append(state)

        changes = {}

        for order_id in sorted(by_order):
            candidates_for_order = sorted(by_order[order_id], key=lambda state: state.revision)
            existing = self._orders.get(order_id)
            current = existing

            for state in candidates_for_order:
                if current is not None and state.revision < current.revision:
                    continue

                if current is not None and state.revision == current.revision:
                    if current.content() != state.content():
                        conflicts.add((order_id, state.revision))
                    continue

                current = state

            if conflicts:
                continue

            if existing is None or current != existing:
                changes[order_id] = current

        if conflicts:
            raise RevisionConflictError(conflicts)

        if not changes:
            return PsiBatchResult(
                stale_rows=stale_rows,
                duplicate_rows=duplicate_rows,
                unchanged_rows=unchanged_rows,
            )

        affected_buyers = set()
        affected_dates = set()
        old_reference_buckets = {}
        pre_batch_orders = {
            order_id: self._orders.get(order_id)
            for order_id in changes
        }

        for order_id in sorted(changes):
            old = pre_batch_orders[order_id]
            new = changes[order_id]

            for state in (old, new):
                if state is not None and not state.canceled:
                    affected_buyers.add(state.buyer_id)
                    affected_dates.add(state.business_date)

        for buyer_id in affected_buyers:
            old_reference_buckets[buyer_id] = self._reference_bucket_by_buyer.get(buyer_id)

        for order_id in sorted(changes):
            old = pre_batch_orders.get(order_id)
            new = changes[order_id]

            if old is not None:
                self._remove_state(old)

            if new is not None:
                self._add_state(new)

            self._orders[order_id] = new

        for buyer_id in sorted(affected_buyers):
            self._refresh_reference_bucket(buyer_id)

        reference_changed = any(
            old_reference_buckets.get(buyer_id) != self._reference_bucket_by_buyer.get(buyer_id)
            for buyer_id in affected_buyers
        )

        published = self._publish_after_changes(
            changes,
            affected_dates,
            reference_changed,
        )

        return PsiBatchResult(
            changed_order_ids=tuple(sorted(changes)),
            published_reports=tuple(published),
            stale_rows=stale_rows,
            duplicate_rows=duplicate_rows,
            unchanged_rows=unchanged_rows,
        )

    def _add_state(self, state):
        if state.canceled:
            return

        daily = self._daily_index.setdefault(state.business_date, {})
        orders = daily.setdefault(state.buyer_id, {})
        orders[state.order_id] = state.channel

        if self.reference_start <= state.business_date <= self.reference_end:
            self._reference_orders.setdefault(state.buyer_id, {})[state.order_id] = (
                state.business_date,
                state.channel,
            )

    def _remove_state(self, state):
        if state.canceled:
            return

        daily = self._daily_index.get(state.business_date)

        if daily is not None:
            orders = daily.get(state.buyer_id)

            if orders is not None:
                orders.pop(state.order_id, None)

                if not orders:
                    daily.pop(state.buyer_id, None)

            if not daily:
                self._daily_index.pop(state.business_date, None)

        reference_orders = self._reference_orders.get(state.buyer_id)

        if reference_orders is not None:
            reference_orders.pop(state.order_id, None)

            if not reference_orders:
                self._reference_orders.pop(state.buyer_id, None)

    def _refresh_reference_bucket(self, buyer_id):
        old_bucket = self._reference_bucket_by_buyer.get(buyer_id)

        if old_bucket is not None:
            self._reference_counts[old_bucket] -= 1

            if self._reference_counts[old_bucket] == 0:
                del self._reference_counts[old_bucket]

        bucket = self._reference_bucket(buyer_id)

        if bucket is None:
            self._reference_bucket_by_buyer.pop(buyer_id, None)
        else:
            self._reference_bucket_by_buyer[buyer_id] = bucket
            self._reference_counts[bucket] += 1

    def _reference_bucket(self, buyer_id):
        orders = self._reference_orders.get(buyer_id)

        if not orders:
            return None

        order_id, (business_date, channel) = max(
            orders.items(),
            key=lambda item: (item[1][0], item[0]),
        )

        return _bucket(channel)

    def _daily_buyers(self, report_date):
        return self._daily_index.get(report_date, {})

    def _daily_bucket(self, report_date, buyer_id):
        orders = self._daily_buyers(report_date).get(buyer_id)

        if not orders:
            return None

        last_order_id = max(orders)

        return _bucket(orders[last_order_id])

    def _report_counts(self, report_date):
        daily_counts = Counter()
        reference_counts = Counter(self._reference_counts)
        daily_buyers = self._daily_buyers(report_date)

        for buyer_id in daily_buyers:
            bucket = self._daily_bucket(report_date, buyer_id)
            daily_counts[bucket] += 1

            excluded_bucket = self._reference_bucket_by_buyer.get(buyer_id)

            if excluded_bucket is not None:
                reference_counts[excluded_bucket] -= 1

                if reference_counts[excluded_bucket] == 0:
                    del reference_counts[excluded_bucket]

        return (
            {bucket: daily_counts.get(bucket, 0) for bucket in BUCKETS},
            {bucket: reference_counts.get(bucket, 0) for bucket in BUCKETS},
        )

    @staticmethod
    def _metrics(daily_counts, reference_counts):
        daily_counts = {bucket: int(daily_counts.get(bucket, 0)) for bucket in BUCKETS}
        reference_counts = {bucket: int(reference_counts.get(bucket, 0)) for bucket in BUCKETS}

        daily_total = sum(daily_counts.values())
        reference_total = sum(reference_counts.values())

        if daily_total == 0 or reference_total == 0:
            return 'no_data', None, None, None, None

        with localcontext() as context:
            context.prec = 28

            daily_denominator = Decimal(daily_total + len(BUCKETS))
            reference_denominator = Decimal(reference_total + len(BUCKETS))

            daily_proportions = {
                bucket: (Decimal(daily_counts[bucket]) + 1) / daily_denominator
                for bucket in BUCKETS
            }
            reference_proportions = {
                bucket: (Decimal(reference_counts[bucket]) + 1) / reference_denominator
                for bucket in BUCKETS
            }

            contributions = {}
            psi = _ZERO

            for bucket in BUCKETS:
                daily_proportion = daily_proportions[bucket]
                reference_proportion = reference_proportions[bucket]

                if daily_proportion == reference_proportion:
                    contribution = _ZERO
                else:
                    contribution = (
                        (daily_proportion - reference_proportion)
                        * (daily_proportion / reference_proportion).ln()
                    )

                contributions[bucket] = contribution
                psi += contribution

        return 'ok', daily_proportions, reference_proportions, contributions, psi

    def _compute_report(self, report_date):
        daily_counts, reference_counts = self._report_counts(report_date)
        status, daily_proportions, reference_proportions, contributions, psi = self._metrics(
            daily_counts,
            reference_counts,
        )

        return PsiReport(
            report_id=0,
            report_date=report_date,
            reference_start=self.reference_start,
            reference_end=self.reference_end,
            daily_counts=daily_counts,
            reference_counts=reference_counts,
            status=status,
            daily_proportions=daily_proportions,
            reference_proportions=reference_proportions,
            contributions=contributions,
            psi=psi,
        )

    @staticmethod
    def _same_report_content(left, right):
        return (
            left.report_date == right.report_date
            and left.reference_start == right.reference_start
            and left.reference_end == right.reference_end
            and left.daily_counts == right.daily_counts
            and left.reference_counts == right.reference_counts
            and left.status == right.status
            and left.daily_proportions == right.daily_proportions
            and left.reference_proportions == right.reference_proportions
            and left.contributions == right.contributions
            and left.psi == right.psi
        )

    def _publish_after_changes(self, changes, affected_dates, reference_changed):
        if not changes:
            return []

        candidate_dates = set(
            report_date
            for report_date in affected_dates
            if report_date > self.reference_end
        )

        if reference_changed:
            candidate_dates.update(self._latest_by_date)

        published = []

        for report_date in sorted(candidate_dates):
            report = self._compute_report(report_date)
            latest = self._latest_by_date.get(report_date)

            if latest is not None and self._same_report_content(latest, report):
                continue

            report = replace(report, report_id=self._next_report_id)
            self._next_report_id += 1

            self._reports_by_id[report.report_id] = report
            self._latest_by_date[report_date] = report
            self._reports_by_date.setdefault(report_date, []).append(report)
            published.append(report)

        return published

    def publish(self, report_date):
        """
        Publish a report for a business date from the current state.

        This is only necessary when a report side needs to be materialized
        without an order change. :meth:`ingest` publishes automatically.

        :returns: The new :class:`PsiReport`, or `None` when the latest
            published report already matches the current state.
        """
        report_date = _coerce_date(report_date, 'report_date')

        if report_date <= self.reference_end:
            raise ValueError('Reports are only published after the reference period.')

        published = self._publish_after_changes(
            {report_date: None},
            {report_date},
            False,
        )

        return published[0] if published else None

    def latest_report(self, report_date):
        """
        Return the latest report for a business date, or `None`.
        """
        return self._latest_by_date.get(_coerce_date(report_date, 'report_date'))

    def report_for(self, report_date):
        """
        Alias for :meth:`latest_report`.
        """
        return self.latest_report(report_date)

    def get_latest_report(self, report_date):
        """
        Alias for :meth:`latest_report`.
        """
        return self.latest_report(report_date)

    def get_report(self, report_id):
        """
        Return a published report by its immutable numeric id.
        """
        try:
            report_id = int(report_id)
        except (TypeError, ValueError):
            raise KeyError(report_id)

        try:
            return self._reports_by_id[report_id]
        except KeyError:
            raise KeyError('No published report with id %r.' % (report_id,))

    report_by_id = get_report

    def reports_for(self, report_date):
        """
        Return every published version for a business date, oldest first.
        """
        return tuple(self._reports_by_date.get(_coerce_date(report_date, 'report_date'), ()))

    def latest_reports(self):
        """
        Return a mapping of business date to latest report.
        """
        return dict(sorted(self._latest_by_date.items()))

    @property
    def published_reports(self):
        return tuple(self._reports_by_id[report_id] for report_id in sorted(self._reports_by_id))

    def to_dict(self):
        """
        Return the complete durable state as a JSON-friendly dictionary.
        """

        orders = []

        for order_id in sorted(self._orders):
            state = self._orders[order_id]
            orders.append({
                'order_id': state.order_id,
                'revision': state.revision,
                'operation': state.operation,
                'buyer_id': state.buyer_id,
                'business_date': None if state.business_date is None else state.business_date.isoformat(),
                'channel': state.channel,
            })

        latest_report_ids = {
            report_date.isoformat(): report.report_id
            for report_date, report in sorted(self._latest_by_date.items())
        }

        return {
            'version': 1,
            'reference_start': self.reference_start.isoformat(),
            'reference_end': self.reference_end.isoformat(),
            'column_names': dict(self._column_names),
            'next_report_id': self._next_report_id,
            'orders': orders,
            'reports': [report.as_dict() for report in self.published_reports],
            'latest_report_ids': latest_report_ids,
        }

    @classmethod
    def from_dict(cls, data):
        """
        Restore a reporter from state produced by :meth:`to_dict`.
        """
        reporter = cls(
            reference_start=data['reference_start'],
            reference_end=data['reference_end'],
            column_names=data.get('column_names'),
        )

        for item in data.get('orders', ()):
            state = OrderState(
                order_id=item['order_id'],
                revision=int(item['revision']),
                operation=item['operation'],
                buyer_id=item.get('buyer_id'),
                business_date=(
                    None
                    if item.get('business_date') is None
                    else _coerce_date(item['business_date'], 'business_date')
                ),
                channel=item.get('channel'),
            )

            reporter._orders[state.order_id] = state

            if not state.canceled:
                reporter._add_state(state)

        for buyer_id in sorted(reporter._reference_orders):
            bucket = reporter._reference_bucket(buyer_id)

            if bucket is not None:
                reporter._reference_bucket_by_buyer[buyer_id] = bucket
                reporter._reference_counts[bucket] += 1

        for item in data.get('reports', ()):
            report = _report_from_dict(item)

            reporter._reports_by_id[report.report_id] = report
            reporter._reports_by_date.setdefault(report.report_date, []).append(report)

        for report_date, reports in reporter._reports_by_date.items():
            reports.sort(key=lambda report: report.report_id)

        latest_report_ids = data.get('latest_report_ids', {})

        if latest_report_ids:
            for report_date, report_id in latest_report_ids.items():
                reporter._latest_by_date[_coerce_date(report_date, 'report_date')] = (
                    reporter._reports_by_id[int(report_id)]
                )
        else:
            for report_date, reports in reporter._reports_by_date.items():
                reporter._latest_by_date[report_date] = reports[-1]

        maximum_id = max(reporter._reports_by_id, default=0)
        reporter._next_report_id = max(
            int(data.get('next_report_id', 1)),
            maximum_id + 1,
        )

        return reporter

    def save(self, path):
        """
        Write the complete durable state to a JSON file.
        """
        if not isinstance(path, (str, PathLike)):
            raise TypeError('path must be a string or path-like object.')

        with open(path, 'w', encoding='utf-8') as file:
            json.dump(self.to_dict(), file, ensure_ascii=False, indent=2, sort_keys=True)

    save_state = save

    @classmethod
    def load(cls, path):
        """
        Load a reporter from a JSON file written by :meth:`save`.
        """
        with open(path, encoding='utf-8') as file:
            return cls.from_dict(json.load(file))

    load_state = load


def _report_from_dict(item):
    def _counts(values):
        return {bucket: int(values.get(bucket, 0)) for bucket in BUCKETS}

    def _decimals(values):
        if values is None:
            return None

        return {bucket: Decimal(values[bucket]) for bucket in BUCKETS}

    return PsiReport(
        report_id=int(item['report_id']),
        report_date=_coerce_date(item['report_date'], 'report_date'),
        reference_start=_coerce_date(item['reference_start'], 'reference_start'),
        reference_end=_coerce_date(item['reference_end'], 'reference_end'),
        daily_counts=_counts(item['daily_counts']),
        reference_counts=_counts(item['reference_counts']),
        status=item['status'],
        daily_proportions=_decimals(item.get('daily_proportions')),
        reference_proportions=_decimals(item.get('reference_proportions')),
        contributions=_decimals(item.get('contributions')),
        psi=None if item.get('psi') is None else Decimal(item['psi']),
    )

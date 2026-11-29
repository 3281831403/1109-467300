"""
Incremental validation of an editable row list against a compiled contract.

This module implements a persistent validation session. A session is opened
from a validator created by :any:`fastjsonschema.compile` (Draft 7) and keeps
a list of rows under continuous validation. After every single-row edit
(insert, delete or replace at a zero-based position) the session reports the
complete validation result of the current list, identical to validating the
whole document from scratch with ``fast_fail=False``.

Edits that are themselves valid (in-range position) are always kept, even
when the list currently violates the contract, so the caller can keep fixing
it step by step. Default values are never filled in (``use_default=False``);
the normal whole-document validation of the compiled contract is unaffected.

For contracts of the supported shape -- a homogeneous ``rows`` array whose
per-row rules are selected between two tiers referenced by local ``$ref``
depending on whether any row matches a ``contains`` probe -- a single edit
costs O(log n + k), where k is the number of reported errors. Custom
``format`` callables (e.g. an external catalog lookup) are invoked at most
once per distinct value and session, and only rows that were actually
inserted or replaced are (re)checked; rows that merely shifted position or a
whole-table tier switch never trigger a re-check. Any other contract shape
falls back to a full re-validation per edit, which is still correct.
"""
import random
from collections.abc import Mapping

from .exceptions import (
    JsonSchemaException,
    JsonSchemaValueException,
    JsonSchemaValuesException,
)

__all__ = ('IncrementalSession',)


_ROOT_IGNORED_KEYS = {'$schema', '$comment', 'title', 'description', 'definitions'}
_ROOT_ALLOWED_KEYS = _ROOT_IGNORED_KEYS | {'type', 'properties', 'required', 'additionalProperties'}
_ARRAY_ALLOWED_KEYS = {'$comment', 'title', 'description', 'type', 'items', 'if', 'then', 'else'}


def _memoize_formats(formats):
    """
    Wrap custom format callables so that results are fixed within a session:
    the same value is checked at most once per session.
    """
    memoized = {}
    for name, fmt in (formats or {}).items():
        if callable(fmt):
            memoized[name] = _memoize_format(fmt)
        else:
            memoized[name] = fmt
    return memoized


def _memoize_format(fmt):
    cache = {}
    missing = object()

    def check(value):
        try:
            result = cache.get(value, missing)
        except TypeError:  # unhashable value, cannot be cached
            return fmt(value)
        if result is missing:
            result = fmt(value)
            cache[value] = result
        return result

    return check


def _resolve_pointer(root, pointer):
    """Resolve a local JSON pointer (without the leading '#') or return None."""
    if pointer == '':
        return root
    if not pointer.startswith('/'):
        return None
    target = root
    for raw_part in pointer[1:].split('/'):
        part = raw_part.replace('~1', '/').replace('~0', '~')
        if isinstance(target, dict) and part in target:
            target = target[part]
        else:
            return None
    return target


def _resolve_ref(root, subschema):
    """Follow local ``$ref`` chains; return None for anything non-local."""
    while isinstance(subschema, dict) and '$ref' in subschema:
        ref = subschema['$ref']
        if not isinstance(ref, str) or not ref.startswith('#'):
            return None
        subschema = _resolve_pointer(root, ref[1:])
        if subschema is None:
            return None
    return subschema


def _compile_subschema(root, subschema, handlers, formats, use_formats, fast_fail):
    """
    Compile a subschema of ``root`` as a standalone validator.

    The root ``definitions`` and ``$schema`` are carried over so that local
    references keep working and the same draft is used. Default values are
    turned off for the incremental entry point. Returns None when the
    subschema cannot be compiled on its own (the caller then falls back to
    full re-validation).
    """
    from . import compile as _compile  # late import, this module is imported by __init__

    try:
        if isinstance(subschema, bool):
            standalone = subschema
        elif isinstance(subschema, dict):
            standalone = dict(subschema)
            if isinstance(root, dict):
                if 'definitions' in root and 'definitions' not in standalone:
                    standalone['definitions'] = root['definitions']
                if '$schema' in root:
                    standalone.setdefault('$schema', root['$schema'])
        else:
            return None
        return _compile(
            standalone,
            handlers=handlers,
            formats=formats,
            use_default=False,
            use_formats=use_formats,
            detailed_exceptions=True,
            fast_fail=fast_fail,
        )
    except Exception:  # pylint: disable=broad-except
        return None


def _collect_errors(validator, row):
    """Run a fast_fail=False subvalidator on one row, return its errors as a tuple."""
    try:
        validator(row)
    except JsonSchemaValuesException as exc:
        return tuple(exc.errors)
    except JsonSchemaValueException as exc:  # defensive, fast_fail=False collects instead
        return (exc,)
    return ()


def _make_probe(validator):
    def probe(row):
        try:
            validator(row)
        except JsonSchemaException:
            return False
        return True

    return probe


class _Plan:
    """
    Precompiled fast-path machinery for the supported contract shape:

     * ``base_validator`` validates each row (the ``items`` pass),
     * ``probe`` decides whether a row matches the ``contains`` subschema,
     * ``then_validator`` / ``else_validator`` validate each row against the
       tier selected by the probe outcome (the ``if``/``then``/``else`` pass).
    """

    __slots__ = ('base_validator', 'probe', 'then_validator', 'else_validator')

    def __init__(self, base_validator, probe, then_validator, else_validator):
        self.base_validator = base_validator
        self.probe = probe
        self.then_validator = then_validator
        self.else_validator = else_validator


def _array_plan(root, array_schema, handlers, formats, use_formats):
    """Build a :any:`_Plan` for an array schema, or None when it has another shape."""
    array_schema = _resolve_ref(root, array_schema)
    if not isinstance(array_schema, dict):
        return None
    if set(array_schema) - _ARRAY_ALLOWED_KEYS:
        return None
    if array_schema.get('type', 'array') != 'array':
        return None

    base_validator = None
    if 'items' in array_schema:
        base_validator = _compile_subschema(
            root, array_schema['items'], handlers, formats, use_formats, fast_fail=False,
        )
        if base_validator is None:
            return None

    probe = then_validator = else_validator = None
    if 'if' in array_schema:
        if_schema = _resolve_ref(root, array_schema['if'])
        if not isinstance(if_schema, dict) or set(if_schema) != {'contains'}:
            return None
        contains = _resolve_ref(root, if_schema['contains'])
        if not isinstance(contains, dict):
            return None
        probe_validator = _compile_subschema(
            root, contains, handlers, formats, use_formats, fast_fail=True,
        )
        if probe_validator is None:
            return None
        probe = _make_probe(probe_validator)
        for branch in ('then', 'else'):
            if branch not in array_schema:
                continue
            branch_schema = _resolve_ref(root, array_schema[branch])
            if not isinstance(branch_schema, dict) or set(branch_schema) != {'items'}:
                return None
            validator = _compile_subschema(
                root, branch_schema['items'], handlers, formats, use_formats, fast_fail=False,
            )
            if validator is None:
                return None
            if branch == 'then':
                then_validator = validator
            else:
                else_validator = validator

    return _Plan(base_validator, probe, then_validator, else_validator)


def _build_plan(definition, handlers, formats, use_formats):
    """
    Recognize the supported contract shape. Returns ``(plan, prefix, wrap)``:

     * ``plan`` is the fast-path :any:`_Plan`,
     * ``prefix`` is the error name prefix for rows (``data.rows`` or ``data``),
     * ``wrap`` tells whether the document is ``{'rows': [...]}`` (True) or
       the bare row list (False).

    Returns None when the contract has any other shape; the session then
    falls back to full re-validation on every edit.
    """
    if not isinstance(definition, dict):
        return None
    if '$id' in definition or 'id' in definition:
        return None

    if set(definition) <= _ROOT_ALLOWED_KEYS and isinstance(definition.get('properties'), dict):
        properties = definition['properties']
        required = definition.get('required', [])
        if (
            set(properties) == {'rows'}
            and definition.get('type', 'object') == 'object'
            and all(key == 'rows' for key in required)
        ):
            plan = _array_plan(definition, properties['rows'], handlers, formats, use_formats)
            if plan is not None:
                return plan, 'data.rows', True
        return None

    if set(definition) <= (_ARRAY_ALLOWED_KEYS | _ROOT_IGNORED_KEYS):
        plan = _array_plan(definition, definition, handlers, formats, use_formats)
        if plan is not None:
            return plan, 'data', False
    return None


class _Node:
    """One row in the treap, with precomputed per-tier errors and subtree aggregates."""

    __slots__ = (
        'row', 'priority', 'left', 'right', 'size', 'matches',
        'base_errors', 'then_errors', 'else_errors',
        'match_count', 'base_count', 'then_count', 'else_count',
    )

    def __init__(self, row, priority, matches, base_errors, then_errors, else_errors):
        self.row = row
        self.priority = priority
        self.left = None
        self.right = None
        self.matches = matches
        self.base_errors = base_errors
        self.then_errors = then_errors
        self.else_errors = else_errors
        self.size = 0
        self.match_count = 0
        self.base_count = 0
        self.then_count = 0
        self.else_count = 0
        _recalc(self)


def _size(node):
    return node.size if node is not None else 0


def _recalc(node):
    node.size = 1 + _size(node.left) + _size(node.right)
    node.match_count = node.matches
    node.base_count = len(node.base_errors)
    node.then_count = len(node.then_errors)
    node.else_count = len(node.else_errors)
    for child in (node.left, node.right):
        if child is not None:
            node.match_count += child.match_count
            node.base_count += child.base_count
            node.then_count += child.then_count
            node.else_count += child.else_count


def _split(node, count):
    """Split into two treaps, the first holding the first ``count`` nodes."""
    if node is None:
        return None, None
    left_size = _size(node.left)
    if count <= left_size:
        left, right = _split(node.left, count)
        node.left = right
        _recalc(node)
        return left, node
    left, right = _split(node.right, count - left_size - 1)
    node.right = left
    _recalc(node)
    return node, right


def _merge(left, right):
    if left is None:
        return right
    if right is None:
        return left
    if left.priority < right.priority:
        left.right = _merge(left.right, right)
        _recalc(left)
        return left
    right.left = _merge(left, right.left)
    _recalc(right)
    return right


def _build(nodes):
    """Build a treap from an ordered list of nodes in O(n)."""
    stack = []
    for node in nodes:
        last = None
        while stack and stack[-1].priority > node.priority:
            last = stack.pop()
        node.left = last
        if stack:
            stack[-1].right = node
        stack.append(node)
    # Recompute aggregates bottom-up (iterative post-order).
    if stack:
        todo = [(stack[0], False)]
        while todo:
            node, processed = todo.pop()
            if processed:
                _recalc(node)
            else:
                todo.append((node, True))
                if node.left is not None:
                    todo.append((node.left, False))
                if node.right is not None:
                    todo.append((node.right, False))
    return stack[0] if stack else None


def _shift_error(error, prefix, index):
    """Rebuild an error reported by a row subvalidator with its absolute position."""
    name = error.name or 'data'
    suffix = name[4:] if name.startswith('data') else ''
    new_name = '{}[{}]{}'.format(prefix, index, suffix)
    message = error.message
    if message.startswith(name):
        message = new_name + message[len(name):]
    return JsonSchemaValueException(
        message,
        value=error.value,
        name=new_name,
        definition=error.definition,
        rule=error.rule,
    )


def _emit_errors(node, count_attr, errors_attr, prefix, index, out):
    """In-order traversal emitting shifted errors, pruning subtrees without any."""
    if node is None or getattr(node, count_attr) == 0:
        return
    left_size = _size(node.left)
    _emit_errors(node.left, count_attr, errors_attr, prefix, index, out)
    node_index = index + left_size
    for error in getattr(node, errors_attr):
        out.append(_shift_error(error, prefix, node_index))
    _emit_errors(node.right, count_attr, errors_attr, prefix, node_index + 1, out)


def _collect_rows(node, out):
    if node is None:
        return
    _collect_rows(node.left, out)
    out.append(node.row)
    _collect_rows(node.right, out)


def _normalize_insert_index(index, size):
    if not isinstance(index, int) or isinstance(index, bool):
        raise TypeError('index must be an integer')
    if index < 0:
        index += size
    if not 0 <= index <= size:
        raise IndexError('insert index {} out of range for {} rows'.format(index, size))
    return index


def _normalize_existing_index(index, size):
    if not isinstance(index, int) or isinstance(index, bool):
        raise TypeError('index must be an integer')
    if index < 0:
        index += size
    if not 0 <= index < size:
        raise IndexError('index {} out of range for {} rows'.format(index, size))
    return index


class IncrementalSession:
    """
    A persistently validated, editable list of rows.

    Opened via ``validator.incremental(rows)`` on a validator created by
    :any:`fastjsonschema.compile`. ``insert``, ``delete`` and ``replace``
    apply a single-row edit at a zero-based position and return the complete
    list of validation errors of the current list; :any:`errors` and
    :any:`validate` report the same result at any time. Valid edits are kept
    even when the list violates the contract. Default values are never
    filled in.
    """

    def __init__(self, definition, handlers, formats, use_formats, data):
        formats = _memoize_formats(formats)
        plan_info = _build_plan(definition, handlers, formats, use_formats)
        if plan_info is not None:
            self._plan, self._prefix, self._wrap = plan_info
        else:
            self._plan = None
            self._wrap = (
                isinstance(definition, dict)
                and isinstance(definition.get('properties'), dict)
                and 'rows' in definition['properties']
            )
            self._prefix = 'data.rows' if self._wrap else 'data'

        if self._wrap and isinstance(data, Mapping):
            rows = data.get('rows', [])
        else:
            rows = data
        rows = list(rows)

        if self._plan is None:
            from . import compile as _compile  # late import, this module is imported by __init__

            self._root = None
            self._rows = rows
            self._validator = _compile(
                definition,
                handlers=handlers,
                formats=formats,
                use_default=False,
                use_formats=use_formats,
                detailed_exceptions=True,
                fast_fail=False,
            )
        else:
            self._rows = None
            self._validator = None
            self._root = _build([self._make_node(row) for row in rows])

    def _make_node(self, row):
        plan = self._plan
        return _Node(
            row,
            random.random(),
            matches=bool(plan.probe(row)) if plan.probe is not None else False,
            base_errors=_collect_errors(plan.base_validator, row) if plan.base_validator else (),
            then_errors=_collect_errors(plan.then_validator, row) if plan.then_validator else (),
            else_errors=_collect_errors(plan.else_validator, row) if plan.else_validator else (),
        )

    def __len__(self):
        if self._plan is None:
            return len(self._rows)
        return _size(self._root)

    def __iter__(self):
        return iter(self.rows)

    def __getitem__(self, index):
        return self.rows[index]

    @property
    def rows(self):
        """The current list of rows."""
        if self._plan is None:
            return list(self._rows)
        out = []
        _collect_rows(self._root, out)
        return out

    @property
    def errors(self):
        """All validation errors of the current list, in reporting order."""
        return self.validate()

    @property
    def valid(self):
        """Whether the current list satisfies the contract."""
        return not self.validate()

    def validate(self):
        """
        Return the complete validation result of the current list: a list of
        :any:`JsonSchemaValueException` identical (order, position, value and
        rule details) to validating the whole document with ``fast_fail=False``.
        """
        if self._plan is None:
            document = {'rows': self._rows} if self._wrap else self._rows
            try:
                self._validator(document)
            except JsonSchemaValuesException as exc:
                return list(exc.errors)
            return []
        out = []
        _emit_errors(self._root, 'base_count', 'base_errors', self._prefix, 0, out)
        if self._root is not None and self._root.match_count:
            _emit_errors(self._root, 'then_count', 'then_errors', self._prefix, 0, out)
        else:
            _emit_errors(self._root, 'else_count', 'else_errors', self._prefix, 0, out)
        return out

    def insert(self, index, row):
        """Insert ``row`` so that it ends up at zero-based ``index``; return current errors."""
        index = _normalize_insert_index(index, len(self))
        if self._plan is None:
            self._rows.insert(index, row)
            return self.validate()
        node = self._make_node(row)
        left, right = _split(self._root, index)
        self._root = _merge(_merge(left, node), right)
        return self.validate()

    def delete(self, index):
        """Delete the row at zero-based ``index``; return current errors."""
        index = _normalize_existing_index(index, len(self))
        if self._plan is None:
            del self._rows[index]
            return self.validate()
        left, rest = _split(self._root, index)
        _, right = _split(rest, 1)
        self._root = _merge(left, right)
        return self.validate()

    #: Alias for :any:`delete`.
    remove = delete

    def replace(self, index, row):
        """Replace the row at zero-based ``index`` with ``row``; return current errors."""
        index = _normalize_existing_index(index, len(self))
        if self._plan is None:
            self._rows[index] = row
            return self.validate()
        node = self._make_node(row)
        left, rest = _split(self._root, index)
        _, right = _split(rest, 1)
        self._root = _merge(_merge(left, node), right)
        return self.validate()

    #: Alias for :any:`replace`.
    update = replace

    def __setitem__(self, index, row):
        self.replace(index, row)

    def __delitem__(self, index):
        self.delete(index)

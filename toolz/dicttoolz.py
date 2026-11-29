import operator
import collections
import re
from functools import reduce
from collections.abc import Mapping

__all__ = ('merge', 'merge_with', 'valmap', 'keymap', 'itemmap',
           'valfilter', 'keyfilter', 'itemfilter',
           'assoc', 'dissoc', 'assoc_in', 'update_in', 'get_in',
           'update_in_many', 'assoc_in_many',
           'update_in_batch', 'assoc_in_batch',
           'update_paths', 'assoc_paths')


class _Missing:
    def __repr__(self):
        return "<missing>"


_MISSING = _Missing()


class InvalidPathError(KeyError, IndexError, ValueError, TypeError):
    """Raised when a path in a batch edit cannot be resolved.

    Attributes:
        path: the path as supplied by the caller
        index: zero-based position of the failing edit in the batch
        step: zero-based position of the failing component in ``path``
        reason: a short description of the failure
    """

    def __init__(self, path, index=None, step=None, reason=None):
        self.path = path
        self.index = index
        self.step = step
        self.reason = reason

        message = "Invalid path"
        if index is not None:
            message += " at edit {}".format(index)
        message += ": {}".format(_format_path(path))
        if step is not None:
            message += " (step {})".format(step)
        if reason:
            message += ": {}".format(reason)
        self.message = message
        super().__init__(message)

    def __str__(self):
        return self.message


def _format_path(path):
    if isinstance(path, str):
        return path
    try:
        parts = list(path)
    except TypeError:
        return repr(path)
    formatted = ""
    for part in parts:
        if isinstance(part, int) and not isinstance(part, bool):
            formatted += "[{}]".format(part)
        else:
            if formatted:
                formatted += "."
            formatted += str(part)
    return formatted or "[]"


def _parse_path_string(path):
    """Turn ``detail[0].amount`` into ``['detail', 0, 'amount']``."""
    parts = []
    for match in re.finditer(r"([^.\[\]]+)|\[([^\]]+)\]", path):
        name, index = match.groups()
        if name is not None:
            parts.append(name)
        else:
            try:
                idx = int(index)
            except ValueError:
                parts.append(index)
            else:
                parts.append(idx)
    return parts


def _normalize_path(path):
    if isinstance(path, str):
        return _parse_path_string(path)
    if isinstance(path, (list, tuple)):
        return list(path)
    raise TypeError("a path must be a string, list, or tuple")


def _is_mapping(obj):
    return isinstance(obj, Mapping)


def _is_container(obj):
    return isinstance(obj, (Mapping, list))


def _empty_clone(obj):
    if isinstance(obj, list):
        return []
    try:
        clone = obj.copy()
        clone.clear()
        return clone
    except Exception:
        try:
            return type(obj)()
        except Exception:
            return {}


def _path_error(path, index, step, reason):
    return InvalidPathError(path, index=index, step=step, reason=reason)


def _step(container, key, path, edit_index, depth):
    if _is_mapping(container):
        try:
            exists = key in container
        except TypeError:
            raise _path_error(path, edit_index, depth,
                              "unhashable key {!r}".format(key))
        if not exists:
            raise _path_error(path, edit_index, depth,
                              "missing key {!r}".format(key))
        return container[key]

    if isinstance(container, list):
        if not isinstance(key, int) or isinstance(key, bool):
            raise _path_error(path, edit_index, depth,
                              "list indices must be integers")
        if key < 0:
            raise _path_error(path, edit_index, depth,
                              "list indices must be non-negative")
        try:
            return container[key]
        except IndexError:
            raise _path_error(path, edit_index, depth,
                              "index {} is out of range".format(key))

    raise _path_error(path, edit_index, depth,
                      "cannot traverse into {!r}".format(type(container).__name__))


def _resolve_parent(root, path, edit_index, original_path):
    if not path:
        raise _path_error(original_path, edit_index, None,
                          "a path must contain at least one step")

    node = root
    for depth, key in enumerate(path[:-1]):
        node = _step(node, key, original_path, edit_index, depth)

    key = path[-1]
    value = _step(node, key, original_path, edit_index, len(path) - 1)
    return node, key, value


def _collect_graph(root):
    """Return nodes, forward child ids, and reverse edges reachable from root."""
    nodes = {}
    children = {}
    reverse = {}
    stack = [root]

    while stack:
        obj = stack.pop()
        oid = id(obj)
        if oid in nodes:
            continue
        nodes[oid] = obj

        if _is_mapping(obj):
            values = list(obj.values())
        elif isinstance(obj, list):
            values = obj
        else:
            children[oid] = ()
            continue

        child_ids = []
        for value in values:
            if _is_container(value):
                cid = id(value)
                child_ids.append(cid)
                reverse.setdefault(cid, set()).add(oid)
                if cid not in nodes:
                    stack.append(value)
        children[oid] = child_ids

    return nodes, children, reverse


def _clone_container(obj, factory):
    if isinstance(obj, list):
        return []
    try:
        return factory()
    except Exception:
        return _empty_clone(obj)


def _rewrite(root, replaced, overrides, factory):
    """Rebuild the graph, replacing the given nodes by identity.

    ``replaced`` holds ids of nodes whose slot is edited.  ``overrides`` maps
    ``id(old_node)`` to ``{key: value}`` for explicitly edited slots.  Nodes
    that do not (transitively) refer to a replaced node are returned unchanged,
    which keeps untouched branches shared with the original record.
    """
    nodes, _, reverse = _collect_graph(root)

    dirty = set(replaced)
    pending = list(dirty)
    while pending:
        oid = pending.pop()
        for parent in reverse.get(oid, ()):
            if parent not in dirty:
                dirty.add(parent)
                pending.append(parent)

    mapping = {}
    for oid in dirty:
        mapping[oid] = _clone_container(nodes[oid], factory)

    for oid in dirty:
        old = nodes[oid]
        new = mapping[oid]
        changes = overrides.get(oid, {})

        if _is_mapping(old):
            for key, value in old.items():
                if key in changes:
                    value = changes[key]
                elif _is_container(value) and id(value) in mapping:
                    value = mapping[id(value)]
                new[key] = value
        else:
            for key, value in enumerate(old):
                if key in changes:
                    value = changes[key]
                elif _is_container(value) and id(value) in mapping:
                    value = mapping[id(value)]
                new.append(value)

    return mapping.get(id(root), root)


def _apply_edit(root, path, action, mode, edit_index, original_path, factory):
    parent, key, old_value = _resolve_parent(root, path, edit_index,
                                             original_path)

    if mode == "update":
        new_value = action(old_value)
    else:
        new_value = action

    replaced = {id(parent)}
    overrides = {id(parent): {key: new_value}}
    return _rewrite(root, replaced, overrides, factory)


def _normalize_edit(item, update_mode):
    """Convert one edit to ``(path, action, mode)``.

    Supported forms include ``(path, func)``, ``(path, value)``, and mappings
    such as ``{'path': path, 'func': func}``.  ``update_in`` treats a callable
    action as an update and a non-callable action as a replacement.  Explicit
    ``('set', value)`` and ``('update', func)`` pairs are also accepted.
    """
    if _is_mapping(item) and "path" in item:
        path = item["path"]
        if "func" in item:
            action = item["func"]
            mode = item.get("mode", "update")
        elif "value" in item:
            action = item["value"]
            mode = item.get("mode", "set")
        elif "set" in item:
            action = item["set"]
            mode = "set"
        else:
            raise TypeError("an edit mapping needs a 'func' or 'value'")
        return path, action, mode

    if not isinstance(item, (list, tuple)) or len(item) < 2:
        raise TypeError("an edit must be a (path, action) pair")

    path, action = item[0], item[1]
    mode = None
    if len(item) >= 3 and isinstance(item[2], str):
        if item[2] in ("set", "update", "replace", "apply"):
            mode = "set" if item[2] in ("set", "replace") else "update"

    if mode is None:
        if isinstance(action, (list, tuple)) and len(action) == 2 \
                and isinstance(action[0], str):
            tag, value = action
            if tag in ("set", "replace", "assoc"):
                action, mode = value, "set"
            elif tag in ("update", "apply"):
                action, mode = value, "update"

    if mode is None:
        mode = "set" if update_mode == "set" else (
            "update" if callable(action) else "set")

    if mode == "update" and not callable(action):
        raise TypeError("an update action must be callable")

    return path, action, mode


def _normalize_edits(edits, update_mode, func=None):
    if isinstance(edits, tuple) and len(edits) == 2 \
            and isinstance(edits[0], (list, tuple)) \
            and not _is_mapping(edits[1]):
        raw = [edits]
    elif _is_mapping(edits):
        payload = _edit_payload(edits)
        if payload is not _MISSING:
            return _normalize_edits(payload, update_mode, func)
        if "path" in edits:
            raw = [edits]
        else:
            raw = list(edits.items())
    else:
        raw = list(edits)

    # Also accept parallel sequences: update_in(d, [path1, path2], [f1, f2])
    if raw and func is not None and isinstance(func, (list, tuple)) \
            and len(raw) == len(func) \
            and all(isinstance(path, list) for path in raw):
        raw = list(zip(raw, func))

    return [_normalize_edit(item, update_mode) for item in raw]


def _apply_edits(d, edits, update_mode, factory, func=None):
    normalized = _normalize_edits(edits, update_mode, func)
    root = d
    for edit_index, (path, action, mode) in enumerate(normalized):
        try:
            keys = _normalize_path(path)
        except TypeError as exc:
            raise InvalidPathError(path, index=edit_index,
                                   reason=str(exc)) from None
        root = _apply_edit(root, keys, action, mode, edit_index, path, factory)
    return root


def update_in_many(d, edits=_MISSING, factory=dict, **kwargs):
    """Apply several path updates to a record and return a new record.

    ``edits`` is an iterable of ``(path, func)`` pairs.  Paths may walk
    dictionaries and lists, list indices must be non-negative integers, and
    every step in every path must already exist.  Edits are applied in order,
    each path being resolved against the record produced by the previous
    edit.

    Updating a value inside a record rebuilds that record by identity, so
    every entry in the returned graph that still refers to the record sees
    the change.  Untouched branches are shared with the input.

    >>> record = {'items': [{'amount': 10}, {'amount': 20}]}
    >>> update_in_many(record, [(['items', 0, 'amount'], lambda x: x + 1)])
    {'items': [{'amount': 11}, {'amount': 20}]}
    """
    if kwargs:
        _unexpected_keyword("update_in_many", kwargs)
    if edits is _MISSING:
        raise TypeError("update_in_many() missing required argument: 'edits'")
    return _apply_edits(d, edits, "update", factory)


def assoc_in_many(d, edits=_MISSING, factory=dict, **kwargs):
    """Apply several path replacements to a record and return a new record.

    This is the batch counterpart of :func:`assoc_in`.  Each edit is a
    ``(path, value)`` pair; only the entry at ``path`` is rebound.  Paths are
    strict: every step must exist and list indices must be non-negative.
    """
    if kwargs:
        _unexpected_keyword("assoc_in_many", kwargs)
    if edits is _MISSING:
        raise TypeError("assoc_in_many() missing required argument: 'edits'")
    return _apply_edits(d, edits, "set", factory)


# Common spellings used by callers for the batch form.
update_in_batch = update_in_many
update_paths = update_in_many
assoc_in_batch = assoc_in_many
assoc_paths = assoc_in_many


def _get_factory(f, kwargs):
    factory = kwargs.pop('factory', dict)
    if kwargs:
        raise TypeError("{}() got an unexpected keyword argument "
                        "'{}'".format(f.__name__, kwargs.popitem()[0]))
    return factory


def merge(*dicts, **kwargs):
    """ Merge a collection of dictionaries

    >>> merge({1: 'one'}, {2: 'two'})
    {1: 'one', 2: 'two'}

    Later dictionaries have precedence

    >>> merge({1: 2, 3: 4}, {3: 3, 4: 4})
    {1: 2, 3: 3, 4: 4}

    See Also:
        merge_with
    """
    if len(dicts) == 1 and not isinstance(dicts[0], Mapping):
        dicts = dicts[0]
    factory = _get_factory(merge, kwargs)

    rv = factory()
    for d in dicts:
        rv.update(d)
    return rv


def merge_with(func, *dicts, **kwargs):
    """ Merge dictionaries and apply function to combined values

    A key may occur in more than one dict, and all values mapped from the key
    will be passed to the function as a list, such as func([val1, val2, ...]).

    >>> merge_with(sum, {1: 1, 2: 2}, {1: 10, 2: 20})
    {1: 11, 2: 22}

    >>> merge_with(first, {1: 1, 2: 2}, {2: 20, 3: 30})  # doctest: +SKIP
    {1: 1, 2: 2, 3: 30}

    See Also:
        merge
    """
    if len(dicts) == 1 and not isinstance(dicts[0], Mapping):
        dicts = dicts[0]
    factory = _get_factory(merge_with, kwargs)

    values = collections.defaultdict(lambda: [].append)
    for d in dicts:
        for k, v in d.items():
            values[k](v)

    result = factory()
    for k, v in values.items():
        result[k] = func(v.__self__)
    return result


def valmap(func, d, factory=dict):
    """ Apply function to values of dictionary

    >>> bills = {"Alice": [20, 15, 30], "Bob": [10, 35]}
    >>> valmap(sum, bills)  # doctest: +SKIP
    {'Alice': 65, 'Bob': 45}

    See Also:
        keymap
        itemmap
    """
    rv = factory()
    rv.update(zip(d.keys(), map(func, d.values())))
    return rv


def keymap(func, d, factory=dict):
    """ Apply function to keys of dictionary

    >>> bills = {"Alice": [20, 15, 30], "Bob": [10, 35]}
    >>> keymap(str.lower, bills)  # doctest: +SKIP
    {'alice': [20, 15, 30], 'bob': [10, 35]}

    See Also:
        valmap
        itemmap
    """
    rv = factory()
    rv.update(zip(map(func, d.keys()), d.values()))
    return rv


def itemmap(func, d, factory=dict):
    """ Apply function to items of dictionary

    >>> accountids = {"Alice": 10, "Bob": 20}
    >>> itemmap(reversed, accountids)  # doctest: +SKIP
    {10: "Alice", 20: "Bob"}

    See Also:
        keymap
        valmap
    """
    rv = factory()
    rv.update(map(func, d.items()))
    return rv


def valfilter(predicate, d, factory=dict):
    """ Filter items in dictionary by value

    >>> iseven = lambda x: x % 2 == 0
    >>> d = {1: 2, 2: 3, 3: 4, 4: 5}
    >>> valfilter(iseven, d)
    {1: 2, 3: 4}

    See Also:
        keyfilter
        itemfilter
        valmap
    """
    rv = factory()
    for k, v in d.items():
        if predicate(v):
            rv[k] = v
    return rv


def keyfilter(predicate, d, factory=dict):
    """ Filter items in dictionary by key

    >>> iseven = lambda x: x % 2 == 0
    >>> d = {1: 2, 2: 3, 3: 4, 4: 5}
    >>> keyfilter(iseven, d)
    {2: 3, 4: 5}

    See Also:
        valfilter
        itemfilter
        keymap
    """
    rv = factory()
    for k, v in d.items():
        if predicate(k):
            rv[k] = v
    return rv


def itemfilter(predicate, d, factory=dict):
    """ Filter items in dictionary by item

    >>> def isvalid(item):
    ...     k, v = item
    ...     return k % 2 == 0 and v < 4

    >>> d = {1: 2, 2: 3, 3: 4, 4: 5}
    >>> itemfilter(isvalid, d)
    {2: 3}

    See Also:
        keyfilter
        valfilter
        itemmap
    """
    rv = factory()
    for item in d.items():
        if predicate(item):
            k, v = item
            rv[k] = v
    return rv


def assoc(d, key, value, factory=dict):
    """ Return a new dict with new key value pair

    New dict has d[key] set to value. Does not modify the initial dictionary.

    >>> assoc({'x': 1}, 'x', 2)
    {'x': 2}
    >>> assoc({'x': 1}, 'y', 3)   # doctest: +SKIP
    {'x': 1, 'y': 3}
    """
    d2 = factory()
    d2.update(d)
    d2[key] = value
    return d2


def dissoc(d, *keys, **kwargs):
    """ Return a new dict with the given key(s) removed.

    New dict has d[key] deleted for each supplied key.
    Does not modify the initial dictionary.

    >>> dissoc({'x': 1, 'y': 2}, 'y')
    {'x': 1}
    >>> dissoc({'x': 1, 'y': 2}, 'y', 'x')
    {}
    >>> dissoc({'x': 1}, 'y') # Ignores missing keys
    {'x': 1}
    """
    factory = _get_factory(dissoc, kwargs)
    d2 = factory()

    if len(keys) < len(d) * .6:
        d2.update(d)
        for key in keys:
            if key in d2:
                del d2[key]
    else:
        remaining = set(d)
        remaining.difference_update(keys)
        for k in remaining:
            d2[k] = d[k]
    return d2


def _is_path_spec(value):
    return isinstance(value, (list, tuple, Mapping))


def _is_edit_item(item, loose=False):
    if _is_mapping(item):
        return "path" in item
    if not isinstance(item, (list, tuple)) or len(item) < 2:
        return False
    path = item[0]
    if isinstance(path, str):
        return loose or "." in path or "[" in path
    return isinstance(path, (list, tuple))


def _looks_like_edits(value, loose=False):
    """Decide whether ``value`` is a batch of edits rather than a path."""
    if _is_mapping(value):
        if _edit_payload(value) is not _MISSING:
            return True
        if "path" in value and any(k in value for k in ("func", "value", "set")):
            return True
        return bool(value) and all(
            isinstance(path, (list, tuple)) for path in value
        )

    if not isinstance(value, (list, tuple)) or not value:
        return False

    return all(_is_edit_item(item, loose) for item in value)


def _looks_like_single_edit(value):
    return (
        isinstance(value, tuple) and len(value) == 2 and
        isinstance(value[0], (list, tuple))
    )


def _edit_payload(value):
    """Return the edits held by a keyword-style mapping, if there are any."""
    if not _is_mapping(value):
        return _MISSING
    for name in ("edits", "paths", "changes"):
        if name in value:
            return value[name]
    return _MISSING


def _looks_like_parallel(value):
    return (
        isinstance(value, (list, tuple)) and
        bool(value) and
        all(isinstance(item, (list, tuple, Mapping)) for item in value)
    )


def _pop_edit_kwargs(kwargs, mapping=None):
    if mapping is not None:
        edits = _edit_payload(mapping)
        if edits is not _MISSING:
            for name in ("edits", "paths", "changes"):
                kwargs.pop(name, None)
            return edits

    edits = _MISSING
    for name in ("edits", "paths", "changes"):
        if name in kwargs:
            if edits is not _MISSING:
                raise TypeError("only one of 'edits', 'paths', or 'changes' "
                                "may be given")
            edits = kwargs.pop(name)
    return edits


def _unexpected_keyword(name, kwargs):
    key = next(iter(kwargs))
    raise TypeError("{}() got an unexpected keyword argument "
                    "'{}'".format(name, key))


def assoc_in(d, keys=_MISSING, value=_MISSING, factory=dict, **kwargs):
    """ Return a new dict with new, potentially nested, key value pair

    The batch form takes a sequence of ``(path, value)`` edits and applies
    them in order; see :func:`assoc_in_many`.

    >>> purchase = {'name': 'Alice',
    ...             'order': {'items': ['Apple', 'Orange'],
    ...                       'costs': [0.50, 1.25]},
    ...             'credit card': '5555-1234-1234-1234'}
    >>> assoc_in(purchase, ['order', 'costs'], [0.25, 1.00]) # doctest: +SKIP
    {'credit card': '5555-1234-1234-1234',
     'name': 'Alice',
     'order': {'costs': [0.25, 1.00], 'items': ['Apple', 'Orange']}}
    """
    edits = _pop_edit_kwargs(kwargs, mapping=keys if isinstance(keys, Mapping)
                             else None)
    if edits is not _MISSING:
        return _apply_edits(d, edits, "set", factory)

    if value is _MISSING:
        if keys is _MISSING:
            raise TypeError("assoc_in() missing required argument: 'keys'")
        if _looks_like_edits(keys):
            return _apply_edits(d, keys, "set", factory)
        raise TypeError("assoc_in() missing required argument: 'value'")

    if kwargs:
        _unexpected_keyword("assoc_in", kwargs)

    if _looks_like_edits(keys) and not _is_path_spec(value):
        return _apply_edits(d, keys, "set", factory)

    if _looks_like_edits(keys) and _looks_like_edits(value):
        return _apply_edits(d, keys, "set", factory)

    if _looks_like_parallel(keys) and isinstance(value, (list, tuple)) \
            and len(keys) == len(value):
        return _apply_edits(d, list(zip(keys, value)), "set", factory)

    return update_in(d, keys, lambda x: value, value, factory)


def update_in(d, keys=_MISSING, func=_MISSING, default=None, factory=dict,
              **kwargs):
    """ Update value in a (potentially) nested dictionary

    inputs:
    d - dictionary on which to operate
    keys - list or tuple giving the location of the value to be changed in d
    func - function to operate on that value

    If keys == [k0,..,kX] and d[k0]..[kX] == v, update_in returns a copy of the
    original dictionary with v replaced by func(v), but does not mutate the
    original dictionary.

    If k0 is not a key in d, update_in creates nested dictionaries to the depth
    specified by the keys, with the innermost value set to func(default).

    The batch form takes a sequence of ``(path, func)`` edits and applies them
    in order.  Each path is resolved against the record produced so far, list
    indices must be non-negative, and every step must already exist.  See
    :func:`update_in_many`.

    >>> inc = lambda x: x + 1
    >>> update_in({'a': 0}, ['a'], inc)
    {'a': 1}

    >>> transaction = {'name': 'Alice',
    ...                'purchase': {'items': ['Apple', 'Orange'],
    ...                             'costs': [0.50, 1.25]},
    ...                'credit card': '5555-1234-1234-1234'}
    >>> update_in(transaction, ['purchase', 'costs'], sum) # doctest: +SKIP
    {'credit card': '5555-1234-1234-1234',
     'name': 'Alice',
     'purchase': {'costs': 1.75, 'items': ['Apple', 'Orange']}}

    >>> # updating a value when k0 is not in d
    >>> update_in({}, [1, 2, 3], str, default="bar")
    {1: {2: {3: 'bar'}}}
    >>> update_in({1: 'foo'}, [2, 3, 4], inc, 0)
    {1: 'foo', 2: {3: {4: 1}}}
    """
    edits = _pop_edit_kwargs(kwargs, mapping=keys if isinstance(keys, Mapping)
                             else None)
    if edits is not _MISSING:
        return _apply_edits(d, edits, "update", factory)

    if kwargs:
        _unexpected_keyword("update_in", kwargs)

    if keys is _MISSING:
        raise TypeError("update_in() missing required argument: 'keys'")

    if func is _MISSING:
        if _looks_like_edits(keys, loose=True):
            return _apply_edits(d, keys, "update", factory)
        raise TypeError("update_in() missing required argument: 'func'")

    if _looks_like_single_edit(keys):
        return _apply_edits(d, keys, "update", factory)

    if _looks_like_parallel(keys) and isinstance(func, (list, tuple)) \
            and len(keys) == len(func):
        return _apply_edits(d, list(zip(keys, func)), "update", factory)

    if _looks_like_edits(keys, loose=True):
        if not callable(func):
            return _apply_edits(d, keys, "update", factory)
        return _apply_edits(d, [(keys, func)], "update", factory)

    ks = iter(keys)
    k = next(ks)

    rv = inner = factory()
    rv.update(d)

    for key in ks:
        if k in d:
            d = d[k]
            dtemp = factory()
            dtemp.update(d)
        else:
            d = dtemp = factory()

        inner[k] = inner = dtemp
        k = key

    if k in d:
        inner[k] = func(d[k])
    else:
        inner[k] = func(default)
    return rv


def get_in(keys, coll, default=None, no_default=False):
    """ Returns coll[i0][i1]...[iX] where [i0, i1, ..., iX]==keys.

    If coll[i0][i1]...[iX] cannot be found, returns ``default``, unless
    ``no_default`` is specified, then it raises KeyError or IndexError.

    ``get_in`` is a generalization of ``operator.getitem`` for nested data
    structures such as dictionaries and lists.

    >>> transaction = {'name': 'Alice',
    ...                'purchase': {'items': ['Apple', 'Orange'],
    ...                             'costs': [0.50, 1.25]},
    ...                'credit card': '5555-1234-1234-1234'}
    >>> get_in(['purchase', 'items', 0], transaction)
    'Apple'
    >>> get_in(['name'], transaction)
    'Alice'
    >>> get_in(['purchase', 'total'], transaction)
    >>> get_in(['purchase', 'items', 'apple'], transaction)
    >>> get_in(['purchase', 'items', 10], transaction)
    >>> get_in(['purchase', 'total'], transaction, 0)
    0
    >>> get_in(['y'], {}, no_default=True)
    Traceback (most recent call last):
        ...
    KeyError: 'y'

    See Also:
        itertoolz.get
        operator.getitem
    """
    try:
        return reduce(operator.getitem, keys, coll)
    except (KeyError, IndexError, TypeError):
        if no_default:
            raise
        return default

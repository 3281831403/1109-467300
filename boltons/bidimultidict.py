"""This module adds a writable, bidirectional view on top of the
many-to-many relationship data that :class:`OrderedMultiDict` stores as
ordered key/value entries.

:class:`OrderedMultiDict` (and its :meth:`~OrderedMultiDict.inverted`
copy) stays exactly as it was.  When operations staff need to browse and
edit the same relationships from either end -- aliases on one side,
shared codes on the other -- :class:`BiDirectionalOrderedMultiDict` keeps
two live, writable views over one shared, ordered set of entries:

  * every entry gets a stable, monotonically issued entry id;
  * both views show the same entries, in the same global order, with the
    same ids;
  * an edit made on either side is immediately visible from the other;
  * deleting and re-entering the same relationship always issues a new
    id.

Browsing a single side yields entries in their global insertion order,
so "the last entry under a key" is unambiguous on both sides.

>>> bomd = BiDirectionalOrderedMultiDict([('jia', 'X'), ('yi', 'X')])
>>> bomd.forward.getlist('yi')
['X']
>>> bomd.reverse.getlist('X')
['jia', 'yi']
>>> _ = bomd.reverse.add('X', 'bing')
>>> bomd.forward.getlist('bing')
['X']

Plain :class:`OrderedMultiDict` usage, including the independent copy
returned by :meth:`~OrderedMultiDict.inverted`, is intentionally
untouched.
"""

import random
from fractions import Fraction
from collections.abc import MutableMapping

try:
    from .typeutils import make_sentinel
    _KEEP = make_sentinel(var_name='_KEEP')
    _MISSING = make_sentinel(var_name='_MISSING')
except ImportError:
    _KEEP = object()
    _MISSING = object()


__all__ = ['BiDirectionalOrderedMultiDict', 'BOMD', 'RelationEntry',
           'MultiDictSide', 'CorrectionOrder', 'CorrectionError']


_PREV, _NEXT = 0, 1
_ROOT, _HEAD, _TAIL, _SIZE = 0, 1, 2, 3

_FIELDS = ('fl', 'fr', 'fp', 'fprio')
_R_FIELDS = ('rl', 'rr', 'rp', 'rprio')

_RANDOM = random.Random(20261130)


class RelationEntry:
    """One relationship entry shared by both sides of a
    :class:`BiDirectionalOrderedMultiDict`.

    An entry is a single ``(key, value)`` occurrence.  Its :attr:`eid`
    is issued once and never reused, even after the entry is deleted and
    the same relationship is entered again.  Entry objects are the same
    object when reached from either view.
    """
    __slots__ = ('eid', 'key', 'value', 'version', 'label',
                 'prev', 'next',
                 'fl', 'fr', 'fp', 'fprio',
                 'rl', 'rr', 'rp', 'rprio')

    def __init__(self, eid, key, value, version, label):
        self.eid = eid
        self.key = key
        self.value = value
        self.version = version
        self.label = label
        self.prev = self.next = None
        self.fl = self.fr = self.fp = None
        self.fprio = 0
        self.rl = self.rr = self.rp = None
        self.rprio = 0

    def pair(self):
        """Return the entry's ``(key, value)`` tuple."""
        return self.key, self.value

    def __repr__(self):
        return 'RelationEntry(eid=%r, key=%r, value=%r)' % (
            self.eid, self.key, self.value)

    def __eq__(self, other):
        if not isinstance(other, RelationEntry):
            return NotImplemented
        return self.eid == other.eid

    def __hash__(self):
        return hash(self.eid)


class CorrectionError(Exception):
    """Raised when a :class:`CorrectionOrder` cannot be committed.

    The mapping is left exactly as it was before the failed commit.
    :attr:`problems` lists every detected issue as
    ``(operation_index, entry_id, reason, detail)`` tuples;
    :attr:`entry_id` is the id of the first offending entry (or ``None``
    when the problem is an insertion that never received an id).
    """
    def __init__(self, problems):
        self.problems = list(problems)
        self.entry_id = self.problems[0][1] if self.problems else None
        details = '; '.join(
            ('op #%s entry %s: %s %s' % (idx, eid, reason, detail)).rstrip()
            for idx, eid, reason, detail in self.problems)
        super().__init__('correction order rejected: %s' % details)


class BiDirectionalOrderedMultiDict:
    """A writable many-to-many mapping with two synchronized views.

    Args:
        items (iterable): Optional iterable of ``(key, value)`` pairs,
            an :class:`OrderedMultiDict`, or another
            :class:`BiDirectionalOrderedMultiDict`, entered in iteration
            order.

    The :attr:`forward` view is keyed by the relationship key (the
    alias side); the :attr:`reverse` view is keyed by the value (the
    shared-code side) and yields keys as its values.  Both are ordinary
    mutable multi-dict-style objects backed by the same entries, so an
    edit through one view is instantly visible through the other.

    Entries are issued stable ids, available on
    :class:`RelationEntry` objects or via :meth:`entry_ids`.  Ids are
    never reused: deleting an entry and adding the same pair mints a new
    id.

    Deferred, atomic edits are built with :meth:`correction_order`.

    Internally the global entry order lives in a doubly linked list,
    while each side keeps one randomized treap per index value.  That
    keeps single-entry edits, last-entry removal, and anchored insertion
    independent of the total table size and of any single hot bucket:
    operations touch O(log bucket size) nodes rather than scanning or
    copying a bucket or the whole table.
    """

    def __init__(self, items=None):
        self._fmap = {}
        self._rmap = {}
        self._emap = {}
        self._root = [None, None]
        self._root[_PREV] = self._root[_NEXT] = self._root
        self._next_eid = 1
        self._version = 0
        self._last_label = Fraction(0)
        self.forward = MultiDictSide(self, 0)
        self.reverse = MultiDictSide(self, 1)
        self.forward._peer = self.reverse
        self.reverse._peer = self.forward
        if items is not None:
            self.update(items)

    # -- basic facts ------------------------------------------------------

    def __len__(self):
        return len(self._emap)

    def __bool__(self):
        return bool(self._emap)

    def __iter__(self):
        return self.forward.iterkeys()

    def __contains__(self, pair):
        try:
            key, value = pair
        except (TypeError, ValueError):
            return False
        bucket = self._fmap.get(key)
        if bucket is None:
            return False
        for entry in self._treap_iter(bucket[_ROOT], _FIELDS):
            if entry.value == value:
                return True
        return False

    def __repr__(self):
        return 'BiDirectionalOrderedMultiDict(%r)' % (
            [entry.pair() for entry in self.iterentries()],)

    # -- treap mechanics --------------------------------------------------

    @staticmethod
    def _treap_iter(root, fields):
        left_attr, right_attr = fields[0], fields[1]
        stack = []
        current = root
        while stack or current is not None:
            while current is not None:
                stack.append(current)
                current = getattr(current, left_attr)
            current = stack.pop()
            yield current
            current = getattr(current, right_attr)

    @staticmethod
    def _rotate_left(node, bucket, fields):
        left_attr, right_attr, parent_attr = fields[0], fields[1], fields[2]
        other = getattr(node, right_attr)
        parent = getattr(node, parent_attr)
        moved = getattr(other, left_attr)
        setattr(node, right_attr, moved)
        if moved is not None:
            setattr(moved, parent_attr, node)
        setattr(other, left_attr, node)
        setattr(node, parent_attr, other)
        setattr(other, parent_attr, parent)
        if parent is None:
            bucket[_ROOT] = other
        elif getattr(parent, left_attr) is node:
            setattr(parent, left_attr, other)
        else:
            setattr(parent, right_attr, other)

    @staticmethod
    def _rotate_right(node, bucket, fields):
        left_attr, right_attr, parent_attr = fields[0], fields[1], fields[2]
        other = getattr(node, left_attr)
        parent = getattr(node, parent_attr)
        moved = getattr(other, right_attr)
        setattr(node, left_attr, moved)
        if moved is not None:
            setattr(moved, parent_attr, node)
        setattr(other, right_attr, node)
        setattr(node, parent_attr, other)
        setattr(other, parent_attr, parent)
        if parent is None:
            bucket[_ROOT] = other
        elif getattr(parent, left_attr) is node:
            setattr(parent, left_attr, other)
        else:
            setattr(parent, right_attr, other)

    def _treap_insert(self, bucket, entry, fields):
        left_attr, right_attr, parent_attr, prio_attr = fields
        setattr(entry, prio_attr, _RANDOM.getrandbits(64))
        setattr(entry, left_attr, None)
        setattr(entry, right_attr, None)
        root = bucket[_ROOT]
        if root is None:
            setattr(entry, parent_attr, None)
            bucket[_ROOT] = bucket[_HEAD] = bucket[_TAIL] = entry
            bucket[_SIZE] = 1
            return
        parent = None
        current = root
        go_left = False
        while current is not None:
            parent = current
            if entry.label < current.label:
                current = getattr(current, left_attr)
                go_left = True
            else:
                current = getattr(current, right_attr)
                go_left = False
        setattr(entry, parent_attr, parent)
        if go_left:
            setattr(parent, left_attr, entry)
        else:
            setattr(parent, right_attr, entry)

        current = entry
        current_parent = parent
        while current_parent is not None and \
                getattr(current, prio_attr) > getattr(current_parent, prio_attr):
            if getattr(current_parent, left_attr) is current:
                self._rotate_right(current_parent, bucket, fields)
            else:
                self._rotate_left(current_parent, bucket, fields)
            current_parent = getattr(current, parent_attr)

        if entry.label < bucket[_HEAD].label:
            bucket[_HEAD] = entry
        if entry.label > bucket[_TAIL].label:
            bucket[_TAIL] = entry
        bucket[_SIZE] += 1

    def _treap_remove(self, bucket, entry, fields):
        left_attr, right_attr, parent_attr, prio_attr = fields
        while getattr(entry, left_attr) is not None and \
                getattr(entry, right_attr) is not None:
            left_priority = getattr(getattr(entry, left_attr), prio_attr)
            right_priority = getattr(getattr(entry, right_attr), prio_attr)
            if left_priority > right_priority:
                self._rotate_right(entry, bucket, fields)
            else:
                self._rotate_left(entry, bucket, fields)
        child = getattr(entry, left_attr) or getattr(entry, right_attr)
        parent = getattr(entry, parent_attr)
        if child is not None:
            setattr(child, parent_attr, parent)
        if parent is None:
            bucket[_ROOT] = child
        elif getattr(parent, left_attr) is entry:
            setattr(parent, left_attr, child)
        else:
            setattr(parent, right_attr, child)
        setattr(entry, left_attr, None)
        setattr(entry, right_attr, None)
        setattr(entry, parent_attr, None)

        bucket[_SIZE] -= 1
        if bucket[_SIZE] == 0:
            bucket[_ROOT] = bucket[_HEAD] = bucket[_TAIL] = None
            return
        if bucket[_HEAD] is entry:
            node = bucket[_ROOT]
            while getattr(node, left_attr) is not None:
                node = getattr(node, left_attr)
            bucket[_HEAD] = node
        if bucket[_TAIL] is entry:
            node = bucket[_ROOT]
            while getattr(node, right_attr) is not None:
                node = getattr(node, right_attr)
            bucket[_TAIL] = node

    # -- global list ------------------------------------------------------

    def _bump(self):
        self._version += 1
        return self._version

    def _link_global_tail(self, entry):
        root = self._root
        last = root[_PREV]
        entry.prev = last
        entry.next = root
        if last is root:
            root[_NEXT] = entry
        else:
            last.next = entry
        root[_PREV] = entry

    def _link_global_before(self, entry, anchor):
        root = self._root
        previous = anchor.prev
        entry.prev = previous
        entry.next = anchor
        if previous is root:
            root[_NEXT] = entry
        else:
            previous.next = entry
        anchor.prev = entry

    def _unlink_global(self, entry):
        root = self._root
        previous = entry.prev
        following = entry.next
        if previous is root:
            root[_NEXT] = following
        else:
            previous.next = following
        if following is root:
            root[_PREV] = previous
        else:
            following.prev = previous
        entry.prev = entry.next = None

    @staticmethod
    def _new_bucket():
        return [None, None, None, 0]

    def _index_entry(self, entry):
        forward_bucket = self._fmap.get(entry.key)
        if forward_bucket is None:
            forward_bucket = self._new_bucket()
            self._fmap[entry.key] = forward_bucket
        self._treap_insert(forward_bucket, entry, _FIELDS)

        reverse_bucket = self._rmap.get(entry.value)
        if reverse_bucket is None:
            reverse_bucket = self._new_bucket()
            self._rmap[entry.value] = reverse_bucket
        self._treap_insert(reverse_bucket, entry, _R_FIELDS)

    def _deindex_entry(self, entry):
        forward_bucket = self._fmap[entry.key]
        self._treap_remove(forward_bucket, entry, _FIELDS)
        if forward_bucket[_SIZE] == 0:
            del self._fmap[entry.key]

        reverse_bucket = self._rmap[entry.value]
        self._treap_remove(reverse_bucket, entry, _R_FIELDS)
        if reverse_bucket[_SIZE] == 0:
            del self._rmap[entry.value]

    def _add(self, key, value):
        hash(key)
        hash(value)
        self._last_label += 1
        entry = RelationEntry(self._next_eid, key, value,
                              self._bump(), self._last_label)
        self._next_eid += 1
        self._link_global_tail(entry)
        self._index_entry(entry)
        self._emap[entry.eid] = entry
        return entry

    def _remove_entry(self, entry):
        self._unlink_global(entry)
        self._deindex_entry(entry)
        del self._emap[entry.eid]
        self._bump()

    def _retarget(self, entry, new_key, new_value):
        """Move an entry between index buckets in place, keeping its
        global position and order label."""
        changed = False
        if new_key is not _KEEP and new_key != entry.key:
            hash(new_key)
            forward_bucket = self._fmap[entry.key]
            self._treap_remove(forward_bucket, entry, _FIELDS)
            if forward_bucket[_SIZE] == 0:
                del self._fmap[entry.key]
            entry.key = new_key
            target = self._fmap.get(new_key)
            if target is None:
                target = self._new_bucket()
                self._fmap[new_key] = target
            self._treap_insert(target, entry, _FIELDS)
            changed = True
        if new_value is not _KEEP and new_value != entry.value:
            hash(new_value)
            reverse_bucket = self._rmap[entry.value]
            self._treap_remove(reverse_bucket, entry, _R_FIELDS)
            if reverse_bucket[_SIZE] == 0:
                del self._rmap[entry.value]
            entry.value = new_value
            target = self._rmap.get(new_value)
            if target is None:
                target = self._new_bucket()
                self._rmap[new_value] = target
            self._treap_insert(target, entry, _R_FIELDS)
            changed = True
        if changed:
            entry.version = self._bump()
        return changed

    def _insert_before(self, anchor, key, value):
        hash(key)
        hash(value)
        previous = anchor.prev
        previous_label = Fraction(0) if previous is self._root \
            else previous.label
        label = (previous_label + anchor.label) / 2
        entry = RelationEntry(self._next_eid, key, value,
                              self._bump(), label)
        self._next_eid += 1
        self._link_global_before(entry, anchor)
        self._index_entry(entry)
        self._emap[entry.eid] = entry
        return entry

    # -- public immediate mutation ----------------------------------------

    def add(self, key, value):
        """Append a ``(key, value)`` entry and return its new
        :class:`RelationEntry`.
        """
        return self._add(key, value)

    def addlist(self, key, values):
        """Append one entry per value in *values* under *key*."""
        return [self._add(key, value) for value in values]

    def update(self, items):
        """Append every ``(key, value)`` pair in *items*."""
        if isinstance(items, BiDirectionalOrderedMultiDict):
            iterator = (entry.pair() for entry in items.iterentries())
        elif hasattr(items, 'iteritems'):
            iterator = items.iteritems(multi=True)
        elif hasattr(items, 'keys'):
            iterator = ((key, items[key]) for key in items.keys())
        else:
            iterator = iter(items)
        for key, value in iterator:
            self._add(key, value)

    def clear(self):
        """Remove every entry; already-issued ids are not reused."""
        self._fmap.clear()
        self._rmap.clear()
        self._emap.clear()
        self._root[_PREV] = self._root[_NEXT] = self._root
        self._bump()

    # -- entry browsing ---------------------------------------------------

    def iterentries(self, key=_MISSING, value=_MISSING):
        """Yield :class:`RelationEntry` objects in global display order.

        With no arguments every entry is yielded from the global list.
        Passing *key* or *value* restricts the walk to that side's
        treap; it never scans unrelated buckets or the whole table.
        """
        if key is not _MISSING:
            bucket = self._fmap.get(key)
            if bucket is None:
                return
            return self._treap_iter(bucket[_ROOT], _FIELDS)
        if value is not _MISSING:
            bucket = self._rmap.get(value)
            if bucket is None:
                return
            return self._treap_iter(bucket[_ROOT], _R_FIELDS)
        root = self._root

        def walk():
            entry = root[_NEXT]
            while entry is not root:
                yield entry
                entry = entry.next

        return walk()

    def entries(self, key=_MISSING, value=_MISSING, limit=None, offset=0):
        """Return a window of entries as a list.

        *offset* and *limit* apply to the requested traversal, so a
        requested range is walked entry by entry instead of copying a
        whole bucket or table.
        """
        iterator = self.iterentries(key=key, value=value)
        for _ in range(offset):
            try:
                next(iterator)
            except StopIteration:
                return []
        if limit is None:
            return list(iterator)
        return [entry for _, entry in zip(range(limit), iterator)]

    def entry(self, eid):
        """Return the live :class:`RelationEntry` with id *eid*.

        Raises :exc:`KeyError` if no current entry has that id.
        """
        return self._emap[eid]

    def entry_ids(self, key=_MISSING, value=_MISSING):
        """Return entry ids in display order, optionally restricted to a
        key or value bucket.
        """
        return [entry.eid for entry in
                self.iterentries(key=key, value=value)]

    def correction_order(self):
        """Start a new deferred :class:`CorrectionOrder`."""
        return CorrectionOrder(self)

    def to_omd(self):
        """Return an independent :class:`OrderedMultiDict` copy of the
        forward side, in entry display order.
        """
        from .dictutils import OrderedMultiDict
        return OrderedMultiDict(entry.pair() for entry in self.iterentries())

    def _snapshot(self, eid):
        return self._emap[eid].version


class MultiDictSide(MutableMapping):
    """A writable one-sided view of a
    :class:`BiDirectionalOrderedMultiDict`.

    ``forward`` views are keyed by relationship keys; ``reverse`` views
    by relationship values.  Both expose the same entries, order, and
    entry ids, and every mutator goes straight through to the shared
    backing entries.  Use :attr:`inv` to reach the opposite view.
    """

    def __init__(self, owner, side):
        self._owner = owner
        self._side = side  # 0 = key/forward, 1 = value/reverse
        self._peer = None

    @property
    def inv(self):
        """The opposite :class:`MultiDictSide`."""
        return self._peer

    def _bucket_map(self):
        owner = self._owner
        return owner._fmap if self._side == 0 else owner._rmap

    def _fields(self):
        return _FIELDS if self._side == 0 else _R_FIELDS

    def _own(self, entry):
        return entry.key if self._side == 0 else entry.value

    def _other(self, entry):
        return entry.value if self._side == 0 else entry.key

    # -- reads ------------------------------------------------------------

    def __getitem__(self, key):
        bucket = self._bucket_map()[key]
        return self._other(bucket[_TAIL])

    def __iter__(self):
        return self.iterkeys()

    def __len__(self):
        return len(self._bucket_map())

    def __contains__(self, key):
        return key in self._bucket_map()

    def getlist(self, key):
        """Return all opposite-side values under *key*, in display
        order.  Returns a fresh list; ``[]`` for an unknown key.
        """
        bucket = self._bucket_map().get(key)
        if bucket is None:
            return []
        return [self._other(entry) for entry in
                self._owner._treap_iter(bucket[_ROOT], self._fields())]

    def count(self, key):
        """Return the number of entries under *key* (0 if unknown)."""
        bucket = self._bucket_map().get(key)
        return 0 if bucket is None else bucket[_SIZE]

    def iterentries(self, key=None):
        """Yield this side's :class:`RelationEntry` objects.

        Without *key*, every entry is yielded in shared global order.
        With *key*, only that bucket's entries are yielded, in the same
        relative order.
        """
        owner = self._owner
        if key is None:
            return owner.iterentries()
        if self._side == 0:
            return owner.iterentries(key=key)
        return owner.iterentries(value=key)

    def entries(self, key=None, limit=None, offset=0):
        """Return a range-limited list of this side's entries."""
        iterator = self.iterentries(key)
        for _ in range(offset):
            try:
                next(iterator)
            except StopIteration:
                return []
        if limit is None:
            return list(iterator)
        return [entry for _, entry in zip(range(limit), iterator)]

    def entry_ids(self, key=None):
        """Return entry ids in display order, optionally for one key."""
        return [entry.eid for entry in self.iterentries(key)]

    def iterkeys(self, multi=False):
        """Yield this side's keys. Unique by default; every occurrence
        when *multi* is true.
        """
        if multi:
            for entry in self.iterentries():
                yield self._own(entry)
            return
        seen = set()
        for entry in self.iterentries():
            own = self._own(entry)
            if own not in seen:
                seen.add(own)
                yield own

    def itervalues(self, multi=False):
        """Yield opposite-side values in display order."""
        if multi:
            for entry in self.iterentries():
                yield self._other(entry)
            return
        for key in self.iterkeys():
            yield self._other(self._bucket_map()[key][_TAIL])

    def iteritems(self, multi=False):
        """Yield ``(key, opposite_value)`` pairs in display order."""
        if multi:
            for entry in self.iterentries():
                yield self._own(entry), self._other(entry)
            return
        for key in self.iterkeys():
            yield key, self._other(self._bucket_map()[key][_TAIL])

    def keys(self, multi=False):
        return list(self.iterkeys(multi=multi))

    def values(self, multi=False):
        return list(self.itervalues(multi=multi))

    def items(self, multi=False):
        return list(self.iteritems(multi=multi))

    def __reversed__(self):
        seen = set()
        owner = self._owner
        root = owner._root
        entry = root[_PREV]
        while entry is not root:
            own = self._own(entry)
            if own not in seen:
                seen.add(own)
                yield own
            entry = entry.prev

    def todict(self, multi=False):
        """Return a plain :class:`dict` snapshot of this side."""
        if multi:
            return {key: self.getlist(key) for key in self.iterkeys()}
        return {key: self[key] for key in self.iterkeys()}

    def to_omd(self):
        """Return an independent :class:`OrderedMultiDict` copy of this
        side's current contents.
        """
        from .dictutils import OrderedMultiDict
        return OrderedMultiDict(self.iteritems(multi=True))

    # -- writes -----------------------------------------------------------

    def add(self, key, value):
        """Append an entry; the opposite side is updated too."""
        own_key, other_value = (key, value) if self._side == 0 \
            else (value, key)
        return self._owner._add(own_key, other_value)

    def addlist(self, key, values):
        """Append one entry per value under this side's *key*."""
        return [self.add(key, value) for value in values]

    def __setitem__(self, key, value):
        # OMD semantics: assigning replaces every entry under the key.
        if key in self._bucket_map():
            self._remove_bucket(key)
        self.add(key, value)

    def __delitem__(self, key):
        if key not in self._bucket_map():
            raise KeyError(key)
        self._remove_bucket(key)

    def _remove_bucket(self, key):
        owner = self._owner
        bucket_map = self._bucket_map()
        while key in bucket_map:
            entry = bucket_map[key][_TAIL]
            owner._remove_entry(entry)

    def popall(self, key, default=_MISSING):
        """Remove every entry under *key* and return the opposite-side
        values in display order.
        """
        if key not in self._bucket_map():
            if default is _MISSING:
                raise KeyError(key)
            return default
        values = self.getlist(key)
        self._remove_bucket(key)
        return values

    def clear(self):
        """Remove every entry from both views."""
        self._owner.clear()

    def pop(self, key, default=_MISSING):
        """Remove every entry under *key* and return the last
        opposite-side value.
        """
        try:
            return self.popall(key)[-1]
        except KeyError:
            if default is _MISSING:
                raise
            return default

    def poplast(self, key=_MISSING, default=_MISSING):
        """Remove the last entry under *key* per this side's current
        display order and return its opposite-side value.

        With no *key*, the globally last entry is removed.  The bucket
        tail pointer is followed directly, so this never scans the
        bucket to locate the entry.
        """
        owner = self._owner
        try:
            if key is _MISSING:
                root = owner._root
                if root[_NEXT] is root:
                    raise KeyError('empty %r' % type(owner))
                entry = root[_PREV]
            else:
                entry = self._bucket_map()[key][_TAIL]
        except KeyError:
            if default is _MISSING:
                raise
            return default
        value = self._other(entry)
        owner._remove_entry(entry)
        return value

    def __eq__(self, other):
        if isinstance(other, MultiDictSide):
            return self.items(multi=True) == other.items(multi=True)
        if hasattr(other, 'keys'):
            return self.todict() == dict(other)
        return NotImplemented

    def __ne__(self, other):
        result = self.__eq__(other)
        if result is NotImplemented:
            return result
        return not result

    def __repr__(self):
        side = 'forward' if self._side == 0 else 'reverse'
        return 'MultiDictSide(%s, %r)' % (side, self.items(multi=True))


class CorrectionOrder:
    """A deferred, atomic batch of corrections.

    Operations staff first :meth:`select` the records they are working
    on, then stage deletes, in-place endpoint changes, and insertions
    anchored before a selected entry.  Nothing changes on the mapping
    until :meth:`commit`.  A commit validates every reference first:

      * each referenced entry must still be the same record that was
        selected and must not have changed since selection;
      * every key/value that will be used as an index must be hashable;
      * each insertion anchor must be an entry that survives the order.

    If any check fails, :meth:`commit` raises :class:`CorrectionError`,
    names the offending entries, and leaves both sides exactly as they
    were before the attempt.  Changes made elsewhere to entries that
    this order does not reference do not invalidate the order.

    Validation and application only touch the selected records and their
    treap paths; no whole-table or whole-bucket list is copied or
    scanned.
    """

    def __init__(self, owner):
        self._owner = owner
        self._snapshots = {}
        self._ops = []

    @property
    def selected_ids(self):
        """Ids currently held by selection snapshots."""
        return list(self._snapshots)

    def select(self, eid):
        """Record entry *eid* as selected, snapshotting its version.

        Selecting the same id again refreshes its snapshot.
        """
        self._snapshots[eid] = self._owner._snapshot(eid)
        return eid

    def delete(self, eid):
        """Stage deletion of the selected entry *eid*."""
        self._ops.append(('delete', eid))

    def update(self, eid, key=_KEEP, value=_KEEP):
        """Stage an in-place endpoint change on selected entry *eid*.

        The entry keeps its global position.  Omitted endpoints are left
        untouched.
        """
        if key is _KEEP and value is _KEEP:
            raise ValueError('update() requires a new key and/or value')
        self._ops.append(('update', eid, key, value))

    def insert_before(self, anchor_eid, key, value):
        """Stage insertion of a new ``(key, value)`` entry immediately
        before the selected anchor entry.
        """
        self._ops.append(('insert', anchor_eid, key, value))

    def _validate(self):
        owner = self._owner
        problems = []
        referenced = {}
        anchors = []

        for index, op in enumerate(self._ops):
            eid = op[1]
            if eid not in self._snapshots:
                problems.append((index, eid, 'unselected',
                                 'entry was never selected'))
                continue
            if op[0] == 'insert':
                anchors.append((index, eid))
                continue
            if eid in referenced:
                problems.append((index, eid, 'conflict',
                                 'entry referenced by more than one edit'))
            else:
                referenced[eid] = index

        for eid in self._snapshots:
            entry = owner._emap.get(eid)
            if entry is None:
                for index, op in enumerate(self._ops):
                    if op[1] == eid:
                        problems.append((index, eid, 'stale',
                                         'entry no longer exists'))
                continue
            if entry.version != self._snapshots[eid]:
                for index, op in enumerate(self._ops):
                    if op[1] == eid:
                        problems.append((index, eid, 'stale',
                                         'entry changed since selection'))

        deleted = {op[1] for op in self._ops if op[0] == 'delete'}
        for index, anchor_eid in anchors:
            if anchor_eid in deleted:
                problems.append((index, anchor_eid, 'conflict',
                                 'insert anchor is deleted in same order'))

        for index, op in enumerate(self._ops):
            if op[0] == 'update':
                _, eid, new_key, new_value = op
                if new_key is not _KEEP:
                    try:
                        hash(new_key)
                    except TypeError as exc:
                        problems.append((index, eid, 'unhashable', str(exc)))
                if new_value is not _KEEP:
                    try:
                        hash(new_value)
                    except TypeError as exc:
                        problems.append((index, eid, 'unhashable', str(exc)))
            elif op[0] == 'insert':
                _, anchor_eid, key, value = op
                for candidate, label in ((key, 'key'), (value, 'value')):
                    try:
                        hash(candidate)
                    except TypeError as exc:
                        problems.append((index, anchor_eid, 'unhashable',
                                         '%s: %s' % (label, exc)))

        return problems

    def commit(self):
        """Validate and apply every staged operation atomically.

        Raises :class:`CorrectionError` without touching the mapping if
        any staged operation is stale or otherwise invalid.  On success
        the order is reset and can be reused with fresh selections.
        """
        problems = self._validate()
        if problems:
            raise CorrectionError(problems)

        owner = self._owner
        new_entries = []
        for op in self._ops:
            kind = op[0]
            if kind == 'delete':
                owner._remove_entry(owner._emap[op[1]])
            elif kind == 'update':
                _, eid, new_key, new_value = op
                owner._retarget(owner._emap[eid], new_key, new_value)
            else:
                _, anchor_eid, key, value = op
                new_entries.append(
                    owner._insert_before(owner._emap[anchor_eid], key, value))

        self._snapshots.clear()
        self._ops.clear()
        return new_entries

    def __len__(self):
        return len(self._ops)

    def __repr__(self):
        return 'CorrectionOrder(selected=%r, ops=%r)' % (
            self.selected_ids, self._ops)


# Convenience alias
BOMD = BiDirectionalOrderedMultiDict

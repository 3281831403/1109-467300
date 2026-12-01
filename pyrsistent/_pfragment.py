"""
Fragment assembled persistent vectors.

This module provides a way to build a new :class:`PVector` by assembling a
small number of contiguous forward fragments taken from already stored
vectors.  Fragments are referenced by ``(source, start, stop)`` ranges rather
than copied into a fresh trie, so a table with millions of untouched rows keeps
being shared through the original pages.  The same source may contribute
several (possibly overlapping) fragments.

The assembled vector behaves exactly like any other PVector: it supports
indexing, slicing, iteration, ``len``, ``set``/``append``/``extend`` and the
standard evolver workflow.  Point updates only copy the trie path belonging to
the touched fragment; all other fragments keep referencing the old data.

A fragment specification may be:

* a :class:`Fragment` instance;
* a PVector (or any PVector-like sequence), used as the whole source;
* a ``(source, start, stop)`` tuple describing a half-open forward range;
* a ``(source, slice)`` tuple;
* a plain list/tuple of new rows, stored as a literal tail segment.

The main factory is :func:`pvector_from_fragments` (available as
``pconcat`` and a few other aliases).

>>> old = pvector(range(200))
>>> new = pvector_from_fragments(
...     (old, 63, 129), (old, 0, 63), (old, 63, 65), (old, 129, 200))
>>> len(new)
202
>>> new[0], new[129]
(63, 63)
>>> marked = new.set(0, '报损')
>>> marked[0]
'报损'
>>> marked[129]
63
>>> old[63]
63
>>> evolver = marked.evolver()
>>> evolver[65] = 'front-tail'
>>> evolver[131] = 'back-head'
>>> result = evolver.persistent()
>>> result[65], result[131]
('front-tail', 'back-head')
"""

from bisect import bisect_right
from numbers import Integral
import operator

from pyrsistent._transformations import transform
from pyrsistent._pvector import PVector, compare_pvector, pvector, _index_or_slice


__all__ = (
    'Fragment',
    'PFragmentVector',
    'FragmentedPVector',
    'PVectorView',
    'PFragmentEvolver',
    'pvector_from_fragments',
    'pconcat',
    'pfragments',
    'pvector_fragments',
    'concat_fragments',
    'assemble_pvector',
    'assemble',
    'build_pvector_from_fragments',
    'reassemble_pvector',
    'pvector_concat',
    'pvector_view',
    'fragment',
)


class Fragment(object):
    """
    An immutable contiguous segment of an assembled vector.

    A reference fragment keeps a ``(source, start, stop)`` range and reads
    through the source without copying it.  A literal fragment holds a tuple
    of newly written rows.
    """

    __slots__ = ('_source', '_start', '_stop', '_values')

    def __init__(self, source=None, start=0, stop=None, values=None):
        if values is not None:
            self._source = None
            self._values = tuple(values)
            self._start = 0
            self._stop = len(self._values)
            return

        if source is None:
            raise TypeError('Fragment requires a source sequence or values')

        source_length = len(source)
        if stop is None:
            stop = source_length
        if not isinstance(start, Integral) or not isinstance(stop, Integral):
            raise TypeError('Fragment bounds must be integers')

        start = int(start)
        stop = int(stop)
        if start < 0 or stop > source_length or start > stop:
            raise IndexError(
                'Fragment range [%s, %s) is outside source of length %s'
                % (start, stop, source_length))

        self._source = source
        self._start = start
        self._stop = stop
        self._values = None

    @classmethod
    def from_values(cls, values):
        """Create a literal fragment holding newly written rows."""
        return cls(values=values)

    @property
    def source(self):
        return self._source

    @property
    def start(self):
        return self._start

    @property
    def stop(self):
        return self._stop

    @property
    def length(self):
        return self._stop - self._start

    def __len__(self):
        return self.length

    def get(self, local_index):
        """Return the element at ``local_index`` within this fragment."""
        if self._values is not None:
            return self._values[local_index]
        return self._source[self._start + local_index]

    def materialize(self):
        """Return the fragment contents as a fresh list."""
        if self._values is not None:
            return list(self._values)
        return [self._source[self._start + offset] for offset in range(self.length)]

    def updated(self, local_index, value):
        """Return a copy of this fragment with one local position replaced."""
        if self._values is not None:
            new_values = list(self._values)
            new_values[local_index] = value
            return Fragment(values=new_values)

        absolute_index = self._start + local_index
        set_value = getattr(self._source, 'set', None)
        if callable(set_value):
            new_source = self._source.set(absolute_index, value)
        else:
            values = self.materialize()
            values[local_index] = value
            return Fragment(values=values)

        return Fragment(source=new_source, start=self._start, stop=self._stop)

    def sliced(self, local_start, local_stop):
        """Return a fragment covering the contiguous local range."""
        if self._values is not None:
            return Fragment(values=self._values[local_start:local_stop])
        return Fragment(
            source=self._source,
            start=self._start + local_start,
            stop=self._start + local_stop)

    def __repr__(self):
        if self._values is not None:
            return 'Fragment(values={0!r})'.format(self._values)
        return 'Fragment(source={0!r}, start={1}, stop={2})'.format(
            self._source, self._start, self._stop)


def _is_sequence_like(obj):
    return (hasattr(obj, '__len__') and hasattr(obj, '__getitem__')
            and not isinstance(obj, (str, bytes, bytearray)))


def _is_range_spec(spec):
    if isinstance(spec, Fragment):
        return True
    if isinstance(spec, tuple) and len(spec) == 2 and isinstance(spec[1], slice):
        return _is_sequence_like(spec[0])
    if (isinstance(spec, (tuple, list)) and len(spec) == 3
            and _is_sequence_like(spec[0])
            and isinstance(spec[1], Integral)
            and isinstance(spec[2], Integral)):
        return True
    return False


def _is_spec(spec):
    if _is_range_spec(spec):
        return True
    if isinstance(spec, PVector):
        return True
    return False


def _is_spec_list(container):
    if not isinstance(container, (list, tuple)) or len(container) == 0:
        return False
    return all(_is_spec(spec) for spec in container)


def _coerce_fragments(spec):
    if isinstance(spec, Fragment):
        return [spec]

    if isinstance(spec, PFragmentVector):
        return list(spec._fragments)

    if isinstance(spec, PVector):
        if len(spec) == 0:
            return []
        return [Fragment(source=spec)]

    if isinstance(spec, tuple) and len(spec) == 2 and isinstance(spec[1], slice):
        source, range_slice = spec
        start, stop, step = range_slice.indices(len(source))
        if step != 1:
            return [Fragment(values=[source[index] for index in range(start, stop, step)])]
        return [Fragment(source=source, start=start, stop=stop)]

    if (isinstance(spec, (tuple, list)) and len(spec) == 3
            and _is_sequence_like(spec[0])
            and isinstance(spec[1], Integral)
            and isinstance(spec[2], Integral)):
        source, start, stop = spec
        return [Fragment(source=source, start=start, stop=stop)]

    if isinstance(spec, (tuple, list)):
        return [Fragment(values=spec)]

    if _is_sequence_like(spec):
        return [Fragment(values=spec)]

    raise TypeError('Cannot build a vector fragment from {0!r}'.format(spec))


def fragment(source, start=0, stop=None):
    """
    Create a :class:`Fragment` describing a forward ``[start, stop)`` range
    of ``source`` without copying the source.

    >>> old = pvector(range(10))
    >>> piece = fragment(old, 2, 7)
    >>> piece.length
    5
    >>> piece.get(0), piece.get(4)
    (2, 6)
    """
    return Fragment(source=source, start=start, stop=stop)


def pvector_view(source, start=0, stop=None):
    """
    Return a :class:`PFragmentVector` containing a single forward
    ``[start, stop)`` fragment of ``source``.
    """
    return PFragmentVector([Fragment(source=source, start=start, stop=stop)])


class PFragmentVector(PVector):
    """
    A PVector assembled from an ordered list of :class:`Fragment` segments.

    The structure is a flat rope: global indexes are mapped to the owning
    fragment and a local index.  Reads and point updates are therefore
    O(number of fragments to locate) plus O(log32 n) when the touched fragment
    is backed by a trie PVector.  Assembly itself only touches the fragment
    descriptors, never the referenced rows.
    """

    __slots__ = ('_fragments', '_prefix', '_count')

    def __init__(self, fragments):
        fragments = tuple(fragment for fragment in fragments
                         if fragment.length > 0)
        self._fragments = fragments

        prefix = []
        offset = 0
        for part in fragments:
            prefix.append(offset)
            offset += part.length
        self._prefix = tuple(prefix)
        self._count = offset

    @property
    def segments(self):
        """The tuple of fragments making up this version, in order."""
        return self._fragments

    def __len__(self):
        return self._count

    def _locate(self, index):
        fragment_index = bisect_right(self._prefix, index) - 1
        if fragment_index < 0 or fragment_index >= len(self._fragments):
            raise IndexError('Index out of range: %s' % index)
        return fragment_index, index - self._prefix[fragment_index]

    def __getitem__(self, index):
        if isinstance(index, slice):
            return self._get_slice(index)

        if not isinstance(index, Integral):
            raise TypeError("'%s' object cannot be interpreted as an index"
                            % type(index).__name__)

        if index < 0:
            index += self._count

        if not 0 <= index < self._count:
            raise IndexError('Index out of range: %s' % index)

        fragment_index, local_index = self._locate(index)
        return self._fragments[fragment_index].get(local_index)

    def _get_slice(self, index):
        start, stop, step = index.indices(self._count)

        if start == 0 and stop == self._count and step == 1:
            return self

        if step == 1 and start <= stop:
            selected = []
            for part, base in zip(self._fragments, self._prefix):
                fragment_start = base
                fragment_stop = base + part.length
                low = max(start, fragment_start)
                high = min(stop, fragment_stop)
                if low < high:
                    selected.append(
                        part.sliced(low - fragment_start, high - fragment_start))
            return PFragmentVector(selected)

        return pvector(self.tolist()[index])

    def __iter__(self):
        for part in self._fragments:
            for local_index in range(part.length):
                yield part.get(local_index)

    def tolist(self):
        """Return the full contents as a Python list."""
        result = []
        for part in self._fragments:
            result.extend(part.materialize())
        return result

    def _totuple(self):
        return tuple(self.tolist())

    def __repr__(self):
        return 'pvector({0})'.format(str(self.tolist()))

    def __str__(self):
        return self.__repr__()

    def __reduce__(self):
        return _reconstruct_fragment_vector, (self.tolist(),)

    def __hash__(self):
        return hash(self._totuple())

    def __eq__(self, other):
        return (self is other
                or (hasattr(other, '__len__') and self._count == len(other)
                    and compare_pvector(self, other, operator.eq)))

    def __ne__(self, other):
        return not self.__eq__(other)

    def __gt__(self, other):
        return compare_pvector(self, other, operator.gt)

    def __lt__(self, other):
        return compare_pvector(self, other, operator.lt)

    def __ge__(self, other):
        return compare_pvector(self, other, operator.ge)

    def __le__(self, other):
        return compare_pvector(self, other, operator.le)

    def __add__(self, other):
        return self.extend(other)

    def __mul__(self, times):
        if not isinstance(times, Integral):
            raise TypeError("can't multiply sequence by non-int of type '%s'"
                            % type(times).__name__)

        times = int(times)
        if times <= 0 or self._count == 0:
            return PFragmentVector(())
        if times == 1:
            return self
        return PFragmentVector(self._fragments * times)

    __rmul__ = __mul__

    def set(self, index, value):
        if not isinstance(index, Integral):
            raise TypeError("'%s' object cannot be interpreted as an index"
                            % type(index).__name__)

        if index < 0:
            index += self._count

        if index == self._count:
            return self.append(value)

        if not 0 <= index < self._count:
            raise IndexError('Index out of range: %s' % index)

        fragment_index, local_index = self._locate(index)
        new_fragments = list(self._fragments)
        new_fragments[fragment_index] = (
            self._fragments[fragment_index].updated(local_index, value))
        return PFragmentVector(new_fragments)

    def mset(self, *args):
        if len(args) % 2:
            raise TypeError('mset expected an even number of arguments')

        evolver = self.evolver()
        for position in range(0, len(args), 2):
            evolver[args[position]] = args[position + 1]
        return evolver.persistent()

    def append(self, value):
        new_fragments = list(self._fragments)
        if new_fragments and new_fragments[-1]._values is not None:
            last = new_fragments[-1]
            new_fragments[-1] = Fragment(values=last._values + (value,))
        else:
            new_fragments.append(Fragment(values=(value,)))
        return PFragmentVector(new_fragments)

    def extend(self, obj):
        if isinstance(obj, PFragmentVector):
            return PFragmentVector(self._fragments + obj._fragments)

        if isinstance(obj, PVector):
            if len(obj) == 0:
                return self
            return PFragmentVector(self._fragments + (Fragment(source=obj),))

        values = tuple(obj)
        if not values:
            return self

        new_fragments = list(self._fragments)
        if new_fragments and new_fragments[-1]._values is not None:
            last = new_fragments[-1]
            new_fragments[-1] = Fragment(values=last._values + values)
        else:
            new_fragments.append(Fragment(values=values))
        return PFragmentVector(new_fragments)

    def evolver(self):
        return PFragmentEvolver(self)

    def index(self, value, *args, **kwargs):
        return self.tolist().index(value, *args, **kwargs)

    def count(self, value):
        return self.tolist().count(value)

    def transform(self, *transformations):
        return transform(self, transformations)

    def delete(self, index, stop=None):
        values = self.tolist()
        del values[_index_or_slice(index, stop)]
        return pvector(values)

    def remove(self, value):
        values = self.tolist()
        values.remove(value)
        return pvector(values)


class PFragmentEvolver(object):
    """
    Mutable transaction-like view over a :class:`PFragmentVector`.

    Point assignments replace only the touched fragment; appended rows are
    buffered and folded into a trailing literal fragment on ``persistent()``.
    """

    __slots__ = ('_vector', '_fragments', '_count', '_extra', '_dirty')

    def __init__(self, vector):
        self._vector = vector
        self._fragments = list(vector._fragments)
        self._count = vector._count
        self._extra = []
        self._dirty = False

    def __len__(self):
        return self._count + len(self._extra)

    def _locate(self, index):
        offset = 0
        for fragment_index, part in enumerate(self._fragments):
            if index < offset + part.length:
                return fragment_index, index - offset
            offset += part.length
        raise IndexError('Index out of range: %s' % index)

    def __getitem__(self, index):
        if isinstance(index, slice):
            return self._current_vector()[index]

        if not isinstance(index, Integral):
            raise TypeError("'%s' object cannot be interpreted as an index"
                            % type(index).__name__)

        total = len(self)
        if index < 0:
            index += total

        extra_start = self._count
        extra_stop = self._count + len(self._extra)
        if extra_start <= index < extra_stop:
            return self._extra[index - extra_start]

        if 0 <= index < self._count:
            fragment_index, local_index = self._locate(index)
            return self._fragments[fragment_index].get(local_index)

        raise IndexError('Index out of range: %s' % index)

    def __setitem__(self, index, value):
        if not isinstance(index, Integral):
            raise TypeError("'%s' object cannot be interpreted as an index"
                            % type(index).__name__)

        total = len(self)
        if index < 0:
            index += total

        extra_start = self._count
        extra_stop = self._count + len(self._extra)

        if 0 <= index < self._count:
            fragment_index, local_index = self._locate(index)
            self._fragments[fragment_index] = (
                self._fragments[fragment_index].updated(local_index, value))
            self._dirty = True
        elif extra_start <= index < extra_stop:
            self._extra[index - extra_start] = value
        elif index == extra_stop:
            self._extra.append(value)
        else:
            raise IndexError('Index out of range: %s' % index)

    def __delitem__(self, key):
        current = self._current_list()
        del current[key]
        self._fragments = []
        self._count = 0
        self._extra = current
        self._dirty = True

    def append(self, element):
        self._extra.append(element)
        return self

    def extend(self, iterable):
        self._extra.extend(iterable)
        return self

    def set(self, index, value):
        self[index] = value
        return self

    def delete(self, index):
        del self[index]
        return self

    def is_dirty(self):
        return bool(self._dirty or self._extra)

    def _current_list(self):
        result = []
        for part in self._fragments:
            result.extend(part.materialize())
        result.extend(self._extra)
        return result

    def _current_vector(self):
        fragments = list(self._fragments)
        if self._extra:
            fragments.append(Fragment(values=tuple(self._extra)))
        return PFragmentVector(fragments)

    def persistent(self):
        if not self.is_dirty():
            return self._vector

        fragments = list(self._fragments)
        if self._extra:
            extra_fragment = Fragment(values=tuple(self._extra))
            if fragments and fragments[-1]._values is not None:
                last = fragments[-1]
                fragments[-1] = Fragment(
                    values=last._values + extra_fragment._values)
            else:
                fragments.append(extra_fragment)

        result = PFragmentVector(fragments)
        self._vector = result
        self._fragments = list(result._fragments)
        self._count = result._count
        self._extra = []
        self._dirty = False
        return result


def _coerce_argument(spec):
    if (isinstance(spec, (list, tuple))
            and not _is_range_spec(spec)
            and _is_spec_list(spec)):
        fragments = []
        for item in spec:
            fragments.extend(_coerce_fragments(item))
        return fragments
    return _coerce_fragments(spec)


def _reconstruct_fragment_vector(values):
    # Stable pickle reconstruction target: keeping it in this module avoids
    # identity problems if the core _pvector module is reloaded in-process.
    return PFragmentVector([Fragment(values=values)])


def pvector_from_fragments(*segments):
    """
    Assemble a new PVector from ordered fragment specifications.

    A single list/tuple argument is treated as the sequence of specs when it
    looks like one (e.g. ``pvector_from_fragments([(old, 63, 129), ...])``);
    otherwise every positional argument is one spec.  A spec-list may also be
    passed together with further specs, for example a trailing list of new
    rows.  See the module documentation for the accepted spec forms.
    """
    if len(segments) == 1 and isinstance(segments[0], PFragmentVector):
        return segments[0]

    fragments = []
    for spec in segments:
        fragments.extend(_coerce_argument(spec))

    return PFragmentVector(fragments)


# Short, discoverable alias following the lowercase factory convention.
pconcat = pvector_from_fragments

pfragments = pvector_from_fragments
pvector_fragments = pvector_from_fragments
concat_fragments = pvector_from_fragments
assemble_pvector = pvector_from_fragments
assemble = pvector_from_fragments
build_pvector_from_fragments = pvector_from_fragments
reassemble_pvector = pvector_from_fragments
pvector_concat = pvector_from_fragments

# Class-name aliases for callers that prefer a "fragmented vector"/"view"
# reading of the assembled structure.
FragmentedPVector = PFragmentVector
PVectorView = PFragmentVector

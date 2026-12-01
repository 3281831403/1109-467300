import collections.abc
import itertools
import numbers
from functools import wraps
from copy import copy
import inspect


# set version string using versioneer
from ._version import get_versions
__version__ = get_versions()['version']
del get_versions


def _iter_attr(obj):
    try:
        for ns in [obj] + obj.__class__.mro():
            for attr in ns.__dict__:
                yield ns.__dict__[attr]
    except AttributeError:
        return  # obj has no __dict__


def _resolve_window(before=0, after=0, window=None):
    """Normalize a window specification to ``(before, after)``."""
    if window is not None:
        if before or after:
            raise ValueError("Specify either `window` or `before`/`after`, "
                             "not both.")
        if isinstance(window, numbers.Integral):
            before = after = int(window)
        else:
            try:
                bounds = list(window)
            except TypeError:
                raise ValueError("`window` has to be an integer or a pair "
                                 "(before, after).")
            if len(bounds) != 2:
                raise ValueError("`window` has to be an integer or a pair "
                                 "(before, after).")
            before, after = bounds
    if (not isinstance(before, numbers.Integral) or
            not isinstance(after, numbers.Integral) or
            before < 0 or after < 0):
        raise ValueError("Window bounds have to be non-negative integers.")
    return int(before), int(after)


def _window_kwargs(kwargs):
    return any(name in kwargs for name in ('window', 'before', 'after'))


def _segments_from_reader(reader):
    """Look for segment metadata already attached to a recording object.

    This keeps the common case convenient: a reader (or a ``Slicerator``
    wrapping one) can advertise its recording boundaries once, and every
    window built on it sees the same edges.  Wrapper objects are followed via
    their ``_ancestor`` so metadata on the raw reader is still found.
    """
    seen = set()
    current = reader
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        for name in ('segments', '_segments', 'recording_segments',
                     'frame_segments'):
            try:
                value = getattr(current, name)
            except (AttributeError, RuntimeError):
                continue
            if value is not None and not callable(value):
                return value, None
        for name in ('boundaries', '_boundaries', 'segment_boundaries',
                     'cuts', '_cuts', 'breaks', '_breaks'):
            try:
                value = getattr(current, name)
            except (AttributeError, RuntimeError):
                continue
            if value is not None and not callable(value):
                return None, value
        current = getattr(current, '_ancestor', None)
    return None, None


def _normalize_segments(segments, boundaries, length):
    """Return a validated tuple of half-open ``(start, stop)`` segments.

    ``segments`` may contain pairs, slices, ``range`` objects, or objects with
    ``start``/``stop`` attributes.  ``boundaries`` is a convenience spelling:
    ``[0, 5, 10]`` means ``[(0, 5), (5, 10)]``.  A list of interior cut
    points, such as ``[5]``, is also accepted.
    """
    if segments is not None and boundaries is not None:
        raise ValueError("Specify either `segments` or `boundaries`, "
                         "not both.")

    if segments is not None:
        segments = list(segments)
        # A flat run of integers is a shorthand for consecutive segments:
        # [0, 5, 10] -> [(0, 5), (5, 10)].  Traits like bytes/str are
        # iterable but not segment specifications.
        if segments and all(isinstance(s, numbers.Integral)
                            for s in segments):
            boundaries = segments
            segments = None
        elif not segments:
            # An empty list means "no sub-segments specified"; fall back to
            # the reader's full extent or attached metadata.
            segments = None

    if segments is None:
        if boundaries is None:
            if length is None:
                raise ValueError("Segments or a reader with a length are "
                                 "required.")
            segments = [(0, length)]
        else:
            boundaries = list(boundaries)
            if len(boundaries) < 2:
                # A single value is an interior cut, e.g. [5] for [0, 5, 10).
                if length is None:
                    raise ValueError("At least two boundaries are required.")
                boundaries = [0] + boundaries
                if boundaries[-1] < length:
                    boundaries = boundaries + [length]
            segments = list(zip(boundaries[:-1], boundaries[1:]))

    normalized = []
    for segment in segments:
        if isinstance(segment, slice):
            if segment.step not in (None, 1):
                raise ValueError("Segment slices cannot have a step.")
            start, stop = segment.start, segment.stop
        elif isinstance(segment, range):
            if segment.step != 1:
                raise ValueError("Segment ranges cannot have a step.")
            start, stop = segment.start, segment.stop
        elif hasattr(segment, 'start') and hasattr(segment, 'stop'):
            start, stop = segment.start, segment.stop
        else:
            try:
                start, stop = segment
            except (TypeError, ValueError):
                raise TypeError("A segment has to be a (start, stop) pair, a "
                                "slice, or a range.")

        if start is None:
            start = 0
        if stop is None:
            if length is None:
                raise ValueError("Open-ended segments require a reader with "
                                 "a length.")
            stop = length
        try:
            start, stop = int(start), int(stop)
        except (TypeError, ValueError):
            raise TypeError("Segment boundaries have to be integers.")
        if start < 0 or stop < start:
            raise ValueError("Invalid segment [{0}, {1}).".format(start, stop))
        normalized.append((start, stop))

    if not normalized:
        raise ValueError("At least one segment is required.")

    # A root frame has to belong to exactly one segment: that is what defines
    # the edge used for clamping a window.
    ordered = sorted(normalized)
    for (_, previous_stop), (next_start, _) in zip(ordered, ordered[1:]):
        if next_start < previous_stop:
            raise ValueError("Segments must not overlap.")
    if length is not None:
        for start, stop in normalized:
            if stop > length:
                raise ValueError("Segment [{0}, {1}) is outside the reader "
                                 "with length {2}."
                                 .format(start, stop, length))
    return tuple(normalized)


def _window_positions(center, bounds, before, after):
    """Return root indices for a window, clamped to one segment.

    The returned sequence always has ``before + after + 1`` entries.  Values
    past either edge repeat the nearest frame *inside that same segment*.
    """
    start, stop = bounds
    return tuple(min(max(center + offset, start), stop - 1)
                 for offset in range(-before, after + 1))


def _call_with_window(func, window):
    """Call a window processing function with either a list or splat args.

    A function may be written as ``def f(window):`` (the portable form) or as
    ``def f(prev, current, next):`` when the window has a fixed size.  We
    inspect the signature so a ``TypeError`` raised inside the user's function
    is not mistaken for a calling-convention mismatch.
    """
    try:
        signature = inspect.signature(func)
    except (TypeError, ValueError):
        return func(window)

    try:
        signature.bind(window)
    except TypeError:
        return func(*window)
    return func(window)


class _EvalContext(object):
    """Per-query cache and read log.

    A new context is created for every batch (or scalar) query.  Memoizing by
    node and original frame number is what makes overlapping windows in one
    batch share source reads.
    """

    def __init__(self, source):
        self.source = source
        self.source_cache = {}
        self.memo = {}
        self.reads = []


class BatchResult(list):
    """A list of batch results in request order, with read metadata.

    ``reads`` contains the original-frame numbers that were actually fetched
    from the underlying reader for this batch.  Each frame appears at most
    once even when several requested windows overlap.
    """

    def __init__(self, values, reads=(), positions=(),
                 values_by_position=None):
        super(BatchResult, self).__init__(values)
        self.reads = tuple(reads)
        self.positions = tuple(positions)
        # Distinct positions only; repeated requests keep one value each in
        # the sequence above.
        self.values_by_position = dict(values_by_position or {})

    @property
    def by_position(self):
        return dict(self.values_by_position)

    @property
    def read_log(self):
        return self.reads


class _SourceNode(object):
    """The root of a lazy frame graph, including segment boundaries."""

    def __init__(self, reader, segments=None, boundaries=None, read_log=None):
        self.reader = reader
        try:
            length = len(reader)
        except TypeError:
            length = None
        if segments is None and boundaries is None:
            segments, boundaries = _segments_from_reader(reader)
        self.segments = _normalize_segments(segments, boundaries, length)
        self.positions = tuple(i for start, stop in self.segments
                               for i in range(start, stop))

        if read_log is False:
            self.read_log = None
            self._read_callback = None
        elif callable(read_log):
            self.read_log = None
            self._read_callback = read_log
        elif read_log is None:
            self.read_log = []
            self._read_callback = None
        else:
            self.read_log = read_log
            self._read_callback = None

    def segment_bounds(self, index):
        for start, stop in self.segments:
            if start <= index < stop:
                return start, stop
        raise IndexError("Frame {0} is not inside any recording segment."
                         .format(index))

    def neighbors(self, index, before, after):
        return _window_positions(index, self.segment_bounds(index),
                                 before, after)

    def value(self, index, context):
        if index in context.source_cache:
            return context.source_cache[index]
        value = self.reader[index]
        context.source_cache[index] = value
        context.reads.append(index)
        if self.read_log is not None:
            self.read_log.append(index)
        if self._read_callback is not None:
            self._read_callback(index)
        return value


class _WindowNode(object):
    """One lazily evaluated windowed processing stage."""

    def __init__(self, proc_func, ancestor_node, before, after, source):
        self.proc_func = proc_func
        self.ancestor_node = ancestor_node
        self.before = before
        self.after = after
        self.source = source

    def neighbors(self, index):
        return self.source.neighbors(index, self.before, self.after)

    def value(self, index, context):
        key = (id(self), index)
        try:
            return context.memo[key]
        except KeyError:
            pass

        # Copy each input for the same reason Pipeline does: a processing
        # function is allowed to mutate its input without corrupting a value
        # that another requested window will reuse.
        window = [copy(self.ancestor_node.value(i, context))
                  for i in self.neighbors(index)]
        value = self.call(window)
        context.memo[key] = value
        return value

    def call(self, window):
        return _call_with_window(self.proc_func, window)


class SegmentedSlicerator(object):
    """A lazy view over one or more recorded segments.

    The segments are given in the original recording's frame-number frame of
    reference.  They define window edges for every processing stage built on
    top of this object.  Slicing a ``SegmentedSlicerator`` (or any
    ``WindowPipeline`` built from it) only changes which frames are addressed;
    it never changes the segment that supplies neighbours.

    Parameters
    ----------
    ancestor : object
        Indexable and sized object holding the original frames.
    segments : iterable of (start, stop), optional
        Non-overlapping half-open ranges in original frame numbers.
    boundaries : iterable of int, optional
        Convenience spelling for consecutive segments.  For example,
        ``[0, 5, 10]`` is equivalent to ``[(0, 5), (5, 10)]``.
    read_log : list, callable, False, optional
        If a list, every actual read is appended to it.  If callable, it is
        called with the original frame number.  ``False`` disables the log.
        By default a list is kept as :attr:`read_log`.
    propagate_attrs : list of str, optional
        Attributes to expose from the ancestor.
    """

    _slicerator_flag = True

    def __init__(self, ancestor, segments=None, boundaries=None,
                 read_log=None, propagate_attrs=None):
        if isinstance(ancestor, SegmentedSlicerator):
            source = ancestor._node
            if (segments is not None or boundaries is not None or
                    read_log is not None):
                raise ValueError("A segmented view already has segments; "
                                 "slice it instead.")
            positions = ancestor._positions
        else:
            source = _SourceNode(ancestor, segments, boundaries,
                                 read_log=read_log)
            positions = source.positions

        self._node = source
        self._positions = tuple(positions)
        self._propagate_attrs = list(propagate_attrs or [])
        self._last_reads = ()

    @classmethod
    def from_boundaries(cls, ancestor, boundaries, **kwargs):
        """Build a segmented view from consecutive boundary frame numbers."""
        return cls(ancestor, boundaries=boundaries, **kwargs)

    @classmethod
    def from_reader(cls, reader, **kwargs):
        """Build a lazy view, using segment metadata attached to the reader.

        Equivalent to ``SegmentedSlicerator(reader, ...)`` and provided as a
        named entry point for readability at call sites.
        """
        return cls(reader, **kwargs)

    @classmethod
    def from_segments(cls, ancestor, segments, **kwargs):
        """Build a view from explicit half-open ``(start, stop)`` pairs."""
        return cls(ancestor, segments=segments, **kwargs)

    @property
    def segments(self):
        return self._node.segments

    @property
    def positions(self):
        """Original-frame numbers addressed by this view, in order."""
        return self._positions

    @property
    def read_log(self):
        return self._node.read_log

    @property
    def last_reads(self):
        return self._last_reads

    @property
    def reads(self):
        return self._last_reads

    def take(self, keys):
        """Alias for :meth:`batch`."""
        return self.batch(keys)

    def select(self, keys):
        """Alias for :meth:`batch`."""
        return self.batch(keys)

    def _view(self, positions):
        view = copy(self)
        view._positions = tuple(positions)
        view._last_reads = ()
        return view

    def __copy__(self):
        new = object.__new__(type(self))
        new.__dict__.update(self.__dict__)
        return new

    def _read(self, index):
        context = _EvalContext(self._node)
        value = self._node.value(index, context)
        self._last_reads = tuple(context.reads)
        return value

    def segment_bounds(self, index):
        """Return the segment containing an original frame, without reading."""
        return self._node.segment_bounds(index)

    def neighbors(self, index, before=0, after=0):
        """Return neighbours, clamped within ``index``'s own segment."""
        return self._node.neighbors(index, before, after)

    def batch(self, keys=None, indices=None):
        """Read selected frames in request order with one shared read cache."""
        if keys is None:
            keys = indices
        if keys is None:
            raise TypeError("batch() requires keys")
        rel_indices, _ = key_to_indices(keys, len(self))
        positions = tuple(self._positions[i] for i in rel_indices)
        context = _EvalContext(self._node)
        values = [self._node.value(i, context) for i in positions]
        self._last_reads = tuple(context.reads)
        return BatchResult(values, reads=context.reads, positions=positions,
                           values_by_position=dict(zip(positions, values)))

    def __len__(self):
        return len(self._positions)

    def __iter__(self):
        context = _EvalContext(self._node)
        return self._iter_with(context)

    def _iter_with(self, context):
        for index in self._positions:
            yield self._node.value(index, context)
        self._last_reads = tuple(context.reads)

    def __getitem__(self, key):
        if not (isinstance(key, slice) or
                isinstance(key, collections.abc.Iterable)):
            index, new_length = key_to_indices(key, len(self))
            if new_length is not None:
                raise IndexError("Key out of range")
            return self._read(self._positions[index])

        rel_indices, new_length = key_to_indices(key, len(self))
        if new_length is None:
            return (self._read(self._positions[i]) for i in rel_indices)
        positions = tuple(self._positions[i] for i in rel_indices)
        return self._view(positions)

    def __repr__(self):
        return "SegmentedSlicerator(segments={0!r}, positions={1!r})".format(
            self.segments, self._positions)

    def __getattr__(self, name):
        if '_node' not in self.__dict__:
            raise AttributeError(name)
        if name in self.__dict__.get('_propagate_attrs', []):
            return getattr(self._node.reader, name)
        raise AttributeError(name)


class Slicerator(object):
    def __new__(cls, ancestor=None, *args, **kwargs):
        if cls is Slicerator and ('segments' in kwargs or
                                  'boundaries' in kwargs):
            # A segment-aware view is a different object, not a plain
            # Slicerator.  Returning it here keeps the familiar constructor
            # usable: Slicerator(reader, boundaries=[0, 5, 10]).
            return SegmentedSlicerator(ancestor, **kwargs)
        return object.__new__(cls)

    @classmethod
    def from_segments(cls, ancestor, segments, **kwargs):
        """Build a segment-aware view from explicit (start, stop) pairs."""
        return SegmentedSlicerator(ancestor, segments=segments, **kwargs)

    @classmethod
    def from_boundaries(cls, ancestor, boundaries, **kwargs):
        """Build a segment-aware view from consecutive frame boundaries."""
        return SegmentedSlicerator(ancestor, boundaries=boundaries, **kwargs)

    def __init__(self, ancestor, indices=None, length=None,
                 propagate_attrs=None):
        """A generator that supports fancy indexing

        When sliced using any iterable with a known length, it returns another
        object like itself, a Slicerator. When sliced with an integer,
        it returns the data payload.

        Also, the attributes of the parent object can be propagated, exposed
        through the child Slicerators. By default, no attributes are
        propagated. Attributes can be white_listed by using the optional
        parameter `propagated_attrs`.

        Methods taking an index will be remapped if they are decorated
        with `index_attr`. They also have to be present in the
        `propagate_attrs` list.

        Parameters
        ----------
        ancestor : object
        indices : iterable
            Giving indices into `ancestor`.
            Required if len(ancestor) is invalid.
        length : integer
            length of indices
            This is required if `indices` is a generator,
            that is, if `len(indices)` is invalid
        propagate_attrs : list of str, optional
            list of attributes to be propagated into Slicerator

        Examples
        --------
        # Slicing on a Slicerator returns another Slicerator...
        >>> v = Slicerator([0, 1, 2, 3], range(4), 4)
        >>> v1 = v[:2]
        >>> type(v[:2])
        Slicerator
        >>> v2 = v[::2]
        >>> type(v2)
        Slicerator
        >>> v2[0]
        0
        # ...unless the slice itself has an unknown length, which makes
        # slicing impossible.
        >>> v3 = v2((i for i in [0]))  # argument is a generator
        >>> type(v3)
        generator
        """
        if indices is None and length is None:
            try:
                length = len(ancestor)
                indices = list(range(length))
            except TypeError:
                raise ValueError("The length parameter is required in this "
                                 "case because len(ancestor) is not valid.")
        elif indices is None:
            indices = list(range(length))
        elif length is None:
            try:
                length = len(indices)
            except TypeError:
                raise ValueError("The length parameter is required in this "
                                 "case because len(indices) is not valid.")

        # when list of propagated attributes are given explicitly,
        # take this list and ignore the class definition
        if propagate_attrs is not None:
            self._propagate_attrs = propagate_attrs
        else:
            # check propagated_attrs field from the ancestor definition
            self._propagate_attrs = []
            if hasattr(ancestor, '_propagate_attrs'):
                self._propagate_attrs += ancestor._propagate_attrs
            if hasattr(ancestor, 'propagate_attrs'):
                self._propagate_attrs += ancestor.propagate_attrs

            # add methods having the _propagate flag
            for attr in _iter_attr(ancestor):
                if hasattr(attr, '_propagate_flag'):
                    self._propagate_attrs.append(attr.__name__)

        self._len = length
        self._ancestor = ancestor
        self._indices = indices

    @classmethod
    def from_func(cls, func, length, propagate_attrs=None):
        """
        Make a Slicerator from a function that accepts an integer index

        Parameters
        ----------
        func : callback
            callable that accepts an integer as its argument
        length : int
            number of elements; used to supposed revserse slicing like [-1]
        propagate_attrs : list, optional
            list of attributes to be propagated into Slicerator
        """
        class Dummy:

            def __getitem__(self, i):
                return func(i)

            def __len__(self):
                return length

        return cls(Dummy(), propagate_attrs=propagate_attrs)

    @classmethod
    def from_class(cls, some_class, propagate_attrs=None):
        """Make a class support fancy indexing via Slicerator objects.

        When sliced using any iterable with a known length, it returns a
        Slicerator. When sliced with an integer, it returns the data payload.

        Also, the attributes of the parent object can be propagated, exposed
        through the child Slicerators. By default, no attributes are
        propagated. Attributes can be white_listed in the following ways:

        1. using the optional parameter `propagate_attrs`; the contents of this
           list will overwrite any other list of propagated attributes
        2. using the @propagate_attr decorator inside the class definition
        3. using a `propagate_attrs` class attribute inside the class
           definition

        The difference between options 2 and 3 appears when subclassing. As
        option 2 is bound to the method, the method will always be propagated.
        On the contrary, option 3 is bound to the class, so this can be
        overwritten by the subclass.

        Methods taking an index will be remapped if they are decorated
        with `index_attr`. This decorator does not ensure that the method is
        propagated.

        The existing class should support indexing (method __getitem__) and
        it should define a length (method __len__).

        The result will look like the existing class (__name__, __doc__,
        __module__, __repr__ will be propagated), but the __getitem__ will be
        renamed to _get and __getitem__ will produce a Slicerator object
        when sliced.

        Parameters
        ----------
        some_class : class
        propagated_attrs : list, optional
            list of attributes to be propagated into Slicerator
            this will overwrite any other propagation list
        """

        class SliceratorSubclass(some_class):
            _slicerator_flag = True
            _get = some_class.__getitem__

            def __getitem__(self, i):
                """Getitem supports repeated slicing via Slicerator objects."""
                indices, new_length = key_to_indices(i, len(self))
                if new_length is None:
                    return self._get(indices)
                else:
                    return cls(self, indices, new_length, propagate_attrs)

        for name in ['__name__', '__module__', '__repr__', '__doc__']:
            try:
                setattr(SliceratorSubclass, name, getattr(some_class, name))
            except AttributeError:
                pass

        return SliceratorSubclass

    @property
    def indices(self):
        # Advancing indices won't affect this new copy of self._indices.
        indices, self._indices = itertools.tee(iter(self._indices))
        return indices

    def _get(self, key):
        return self._ancestor[key]

    def _map_index(self, key):
        if key < -self._len or key >= self._len:
            raise IndexError("Key out of range")
        try:
            abs_key = self._indices[key]
        except TypeError:
            key = key if key >= 0 else self._len + key
            for _, i in zip(range(key + 1), self.indices):
                abs_key = i
        return abs_key

    def __repr__(self):
        msg = "Sliced {0}. Original repr:\n".format(
                type(self._ancestor).__name__)
        old = '\n'.join("    " + ln for ln in repr(self._ancestor).split('\n'))
        return msg + old

    def __iter__(self):
        return (self._get(i) for i in self.indices)

    def __len__(self):
        return self._len

    def __getitem__(self, key):
        """for data access"""
        if not (isinstance(key, slice) or
                isinstance(key, collections.abc.Iterable)):
            return self._get(self._map_index(key))
        else:
            rel_indices, new_length = key_to_indices(key, len(self))
            if new_length is None:
                return (self[k] for k in rel_indices)
            indices = _index_generator(rel_indices, self.indices)
            return Slicerator(self._ancestor, indices, new_length,
                              self._propagate_attrs)

    def __getattr__(self, name):
        # to avoid infinite recursion, always check if public field is there
        if '_propagate_attrs' not in self.__dict__:
            self._propagate_attrs = []
        if name in self._propagate_attrs:
            attr = getattr(self._ancestor, name)
            if (isinstance(attr, SliceableAttribute) or
                    hasattr(attr, '_index_flag')):
                return SliceableAttribute(self, attr)
            else:
                return attr
        raise AttributeError

    def __getstate__(self):
        # When serializing, return a list of the sliced data
        # Any exposed attrs are lost.
        return list(self)

    def __setstate__(self, data_as_list):
        # When deserializing, restore a Slicerator instance
        return self.__init__(data_as_list)


def key_to_indices(key, length):
    """Converts a fancy key into a list of indices.

    Parameters
    ----------
    key : slice, iterable of numbers, or boolean mask
    length : integer
        length of object that will be indexed

    Returns
    -------
    indices, new_length
    """
    if isinstance(key, slice):
        # if we have a slice, return a range object returning the indices
        start, stop, step = key.indices(length)
        indices = range(start, stop, step)
        return indices, len(indices)

    if isinstance(key, collections.abc.Iterable):
        # if the input is an iterable, doing 'fancy' indexing
        if hasattr(key, '__array__') and hasattr(key, 'dtype'):
            if key.dtype == bool:
                # if we have a bool array, set up masking and return indices
                nums = range(length)
                # This next line fakes up numpy's bool masking without
                # importing numpy.
                indices = [x for x, y in zip(nums, key) if y]
                return indices, sum(key)
        try:
            new_length = len(key)
        except TypeError:
            # The key is a generator; return a plain old generator.
            # Withoug using the generator, we cannot know its length.
            # Also it cannot be checked if values are in range.
            gen = ((_k if _k >= 0 else length + _k) for _k in key)
            return gen, None
        else:
            # The key is a list of in-range values. Check if they are in range.
            if any(_k < -length or _k >= length for _k in key):
                raise IndexError("Keys out of range")
            rel_indices = ((_k if _k >= 0 else length + _k) for _k in key)
            return rel_indices, new_length

    # other cases: it's possibly a number
    try:
        key = int(key)
    except TypeError:
        pass
    else:
        # allow negative indexing
        if -length < key < 0:
            return length + key, None
        elif 0 <= key < length:
            return key, None
        else:
            raise IndexError('index out of range')

    # in all other case, just return the key and let user deal with the type.
    return key, None


def _index_generator(new_indices, old_indices):
    """Find locations of new_indicies in the ref. frame of the old_indices.

    Example: (1, 3), (1, 3, 5, 10) -> (3, 10)

    The point of all this trouble is that this is done lazily, returning
    a generator without actually looping through the inputs."""
    # Use iter() to be safe. On a generator, this returns an identical ref.
    new_indices = iter(new_indices)
    n = next(new_indices)
    last_n = None
    done = False
    while True:
        old_indices_, old_indices = itertools.tee(iter(old_indices))
        for i, o in enumerate(old_indices_):
            # If new_indices is not strictly monotonically increasing, break
            # and start again from the beginning of old_indices.
            if last_n is not None and n <= last_n:
                last_n = None
                break
            if done:
                return
            if i == n:
                last_n = n
                try:
                    n = next(new_indices)
                except StopIteration:
                    done = True
                    # Don't stop yet; we still have one last thing to yield.
                yield o
            else:
                continue


class Pipeline(object):
    def __new__(cls, *args, **kwargs):
        if cls is Pipeline and any(name in kwargs for name in
                                   ('window', 'before', 'after')):
            # WindowPipeline is defined below; the module-level name is
            # resolved at call time.
            return object.__new__(WindowPipeline)
        return object.__new__(cls)

    def __init__(self, proc_func, *ancestors,
                 propagate_attrs=None, propagate_how='first'):
        """A class to support lazy function evaluation on an iterable.

        When a ``Pipeline`` object is indexed, it returns an element of its
        ancestor modified with a process function.

        Parameters
        ----------
        proc_func : function
            function that processes data returned by Slicerator. The function
            acts element-wise and is only evaluated when data is actually
            returned
        *ancestors : objects
            Object to be processed.
        propagate_attrs : set of str or None, optional
            Names of attributes to be propagated through the pipeline. If this
            is `None`, go through ancestors and look at `_propagate_attrs`
            and `propagate_attrs` attributes and search for attributes having
            a `_propagate_flag` attribute. Defaults to `None`.
        propagate_how : {'first', 'last'} or int, optional
            Where to look for attributes to propagate. If this is an integer,
            it specifies the index of the ancestor (in `ancestors`). If it is
            'first', go through all ancestors starting with the first one until
            one is found that has the attribute. If it is 'last', go through
            the ancestors in reverse order. Defaults to 'first'.

        Example
        -------
        Construct the pipeline object that multiplies elements by two:
        >>> ancestor = [0, 1, 2, 3, 4]
        >>> times_two = Pipeline(lambda x: 2*x, ancestor)

        Whenever the pipeline object is indexed, it takes the correct element
        from its ancestor, and then applies the process function.
        >>> times_two[3]  # returns 6

        See also
        --------
        pipeline
        """
        # Only accept ancestors of the same length are accepted
        self._len = len(ancestors[0])
        if not all(len(a) == self._len for a in ancestors):
            raise ValueError('Ancestors have to be of same length.')

        self._ancestors = ancestors
        self._proc_func = proc_func
        self._propagate_how = propagate_how

        # when list of propagated attributes are given explicitly,
        # take this list and ignore the class definition
        if propagate_attrs is not None:
            self._propagate_attrs = set(propagate_attrs)
        else:
            # check propagated_attrs field from the ancestor definition
            self._propagate_attrs = set()
            for a in self._get_prop_ancestors():
                if hasattr(a, '_propagate_attrs'):
                    self._propagate_attrs.update(a._propagate_attrs)
                if hasattr(a, 'propagate_attrs'):
                    self._propagate_attrs.update(a.propagate_attrs)

                # add methods having the _propagate flag
                for attr in _iter_attr(a):
                    if hasattr(attr, '_propagate_flag'):
                        self._propagate_attrs.add(attr.__name__)

    def _get_prop_ancestors(self):
        """Get relevant ancestor(s) for attribute propagation

        Returns
        -------
        list
            List of ancestors.
        """
        if isinstance(self._propagate_how, int):
            return self._ancestors[self._propagate_how:self._propagate_how+1]
        if self._propagate_how == 'first':
            return self._ancestors
        if self._propagate_how == 'last':
            return self._ancestors[::-1]
        raise ValueError("propagate_how has to be an index, 'first', or "
                         "'last'.")

    def _get(self, key):
        # We need to copy here: else any _proc_func that acts inplace would
        # change the ancestor value.
        return self._proc_func(*(copy(a[key]) for a in self._ancestors))

    def __repr__(self):
        anc_str = ", ".join(type(a).__name__ for a in self._ancestors)
        msg = '({0},) processed through {1}. Original repr:\n    '.format(
            anc_str, self._proc_func.__name__)
        old = [repr(a).replace('\n', '\n    ') for a in self._ancestors]
        return msg + "\n    ----\n    ".join(old)

    def __len__(self):
        return self._len

    def __iter__(self):
        return (self._get(i) for i in range(len(self)))

    def __getitem__(self, i):
        """for data access"""
        indices, new_length = key_to_indices(i, len(self))
        if new_length is None:
            return self._get(indices)
        else:
            return Slicerator(self, indices, new_length, self._propagate_attrs)

    def __getattr__(self, name):
        # to avoid infinite recursion, always check if public field is there
        pa = self.__dict__.get('_propagate_attrs', [])
        if not isinstance(pa, collections.abc.Iterable):
            raise TypeError('_propagate_attrs is not iterable')
        if name in pa:
            for a in self._get_prop_ancestors():
                try:
                    return getattr(a, name)
                except AttributeError:
                    pass
        raise AttributeError('No attribute `{}` propagated.'.format(name))

    def __getstate__(self):
        # When serializing, return a list of the processed data
        # Any exposed attrs are lost.
        return list(self)

    def __setstate__(self, data_as_list):
        # When deserializing, restore the Pipeline
        return self.__init__(lambda x: x, data_as_list)


def _window_ancestor(ancestor, segments=None, boundaries=None, read_log=None):
    """Return (node, positions, source) for a new windowed stage."""
    if isinstance(ancestor, WindowPipeline):
        if (segments is not None or boundaries is not None or
                read_log is not None):
            raise ValueError("Segments/read_log belong on the root recording, "
                             "not on an already windowed stage.")
        return ancestor._node, ancestor._positions, ancestor.source
    if isinstance(ancestor, SegmentedSlicerator):
        if (segments is not None or boundaries is not None or
                read_log is not None):
            raise ValueError("Segments/read_log belong on the root recording, "
                             "not on an already segmented view.")
        return ancestor._node, ancestor._positions, ancestor._node
    # A plain ancestor gets an implicit single segment covering its length,
    # unless boundaries/segments are supplied here.
    source = _SourceNode(ancestor, segments, boundaries, read_log=read_log)
    return source, source.positions, source


class WindowPipeline(Pipeline):
    """A lazily evaluated pipeline whose process function sees a window.

    The process function receives a list of ``before + after + 1`` frames,
    centred on the requested frame.  Near a segment edge, the nearest frame in
    *that same segment* is repeated, so a frame next to a shutdown boundary
    never borrows a frame from the neighbouring segment.

    Instances are normally built through :func:`pipeline` or by passing a
    ``window``/``before``/``after`` keyword to :class:`Pipeline`::

        @pipeline(window=1)
        def calibrate(window):
            return window[1]['cal'] - (window[0]['cal'] + window[2]['cal']) / 2

        cal = calibrate(recording)
        cal[[8, 2, 8]]

    Slicing only changes which frames are addressed.  Neighbour lookup always
    uses the root recording's segments, even when slicing happens before
    building a downstream stage.
    """

    def __init__(self, proc_func, ancestor, before=0, after=0, window=None,
                 segments=None, boundaries=None, read_log=None,
                 propagate_attrs=None, propagate_how='first'):
        before, after = _resolve_window(before, after, window)
        node, positions, source = _window_ancestor(
            ancestor, segments, boundaries, read_log)

        self._node = _WindowNode(proc_func, node, before, after, source)
        self._positions = tuple(positions)
        self._ancestor = ancestor
        self._propagate_how = propagate_how
        self._last_reads = ()

        if propagate_attrs is not None:
            self._propagate_attrs = set(propagate_attrs)
        else:
            self._propagate_attrs = set()
            if hasattr(ancestor, '_propagate_attrs'):
                self._propagate_attrs.update(ancestor._propagate_attrs)
            if hasattr(ancestor, 'propagate_attrs'):
                self._propagate_attrs.update(ancestor.propagate_attrs)
            for attr in _iter_attr(ancestor):
                if hasattr(attr, '_propagate_flag'):
                    self._propagate_attrs.add(attr.__name__)

    @property
    def before(self):
        return self._node.before

    @property
    def after(self):
        return self._node.after

    @property
    def window(self):
        return (self._node.before, self._node.after)

    @property
    def source(self):
        return self._node.source

    @property
    def segments(self):
        return self.source.segments

    @property
    def positions(self):
        """Original-frame numbers addressed by this view, in order."""
        return self._positions

    @property
    def indices(self):
        return iter(self._positions)

    @property
    def read_log(self):
        return self.source.read_log

    @property
    def last_reads(self):
        return self._last_reads

    @property
    def reads(self):
        return self._last_reads

    def take(self, keys):
        """Alias for :meth:`batch`."""
        return self.batch(keys)

    def select(self, keys):
        """Alias for :meth:`batch`."""
        return self.batch(keys)

    def _view(self, positions):
        view = copy(self)
        view._positions = tuple(positions)
        view._last_reads = ()
        return view

    def __copy__(self):
        new = object.__new__(type(self))
        new.__dict__.update(self.__dict__)
        return new

    def _value(self, index, context):
        return self._node.value(index, context)

    def _read(self, index):
        context = _EvalContext(self.source)
        value = self._node.value(index, context)
        self._last_reads = tuple(context.reads)
        return value

    def _get(self, key):
        return self._read(key)

    def neighbors(self, index, before=None, after=None):
        """Return source frame numbers needed around an original frame."""
        if before is None:
            before = self._node.before
        if after is None:
            after = self._node.after
        return self.source.neighbors(index, before, after)

    def batch(self, keys=None, indices=None):
        """Evaluate selected frames in order with shared source reads."""
        if keys is None:
            keys = indices
        if keys is None:
            raise TypeError("batch() requires keys")
        rel_indices, _ = key_to_indices(keys, len(self))
        positions = tuple(self._positions[i] for i in rel_indices)
        context = _EvalContext(self.source)
        values = [self._node.value(i, context) for i in positions]
        self._last_reads = tuple(context.reads)
        return BatchResult(values, reads=context.reads, positions=positions,
                           values_by_position=dict(zip(positions, values)))

    def __len__(self):
        return len(self._positions)

    def __iter__(self):
        context = _EvalContext(self.source)
        return self._iter_with(context)

    def _iter_with(self, context):
        for index in self._positions:
            yield self._node.value(index, context)
        self._last_reads = tuple(context.reads)

    def __getitem__(self, key):
        """Scalars give a value; slices give views; iterables give a batch."""
        if not (isinstance(key, slice) or
                isinstance(key, collections.abc.Iterable)):
            index, new_length = key_to_indices(key, len(self))
            if new_length is not None:
                raise IndexError("Key out of range")
            return self._read(self._positions[index])

        if isinstance(key, slice):
            rel_indices, _ = key_to_indices(key, len(self))
            return self._view(self._positions[i] for i in rel_indices)

        return self.batch(key)

    def __repr__(self):
        return ('WindowPipeline({0}, window=({1}, {2}), positions={3!r})'
                .format(getattr(self._node.proc_func, '__name__', 'func'),
                        self._node.before, self._node.after,
                        self._positions))

    def __getattr__(self, name):
        if '_node' not in self.__dict__:
            raise AttributeError(name)
        if name in self.__dict__.get('_propagate_attrs', ()):
            return getattr(self.__dict__['_ancestor'], name)
        raise AttributeError('No attribute `{}` propagated.'.format(name))


class SegmentSlicerator(SegmentedSlicerator):
    """Alias spelling for :class:`SegmentedSlicerator`."""


def pipeline(func=None, **kwargs):
    """Decorator to enable lazy evaluation of a function.

    When the function is applied to a Slicerator or Pipeline object, it
    returns another lazily-evaluated, Pipeline object.

    When the function is applied to any other object, it falls back on its
    normal behavior.

    Parameters
    ----------
    func : callable or type
        Function or class type for lazy evaluation
    retain_doc : bool, optional
        If True, don't modify `func`'s doc string to say that it has been
        made lazy. Defaults to False
    ancestor_count : int or 'all', optional
        Number of inputs to the pipeline. For instance,
        a function taking three parameters that adds up the elements of
        two :py:class:`Slicerators` and a constant offset would have
        ``ancestor_count=2``. If 'all', all the function's arguments are used
        for the pipeline. Defaults to 1.
    window : int or (int, int), optional
        If given, the decorated function receives a window of frames instead
        of one frame.  An integer means equal frames on both sides; a pair is
        ``(before, after)``.  ``before`` and ``after`` may also be passed
        separately.  The result is a :class:`WindowPipeline`.

    Returns
    -------
    Pipeline
        Lazy function evaluation :py:class:`Pipeline` for `func`.

    See also
    --------
    Pipeline

    Examples
    --------
    Apply the pipeline decorator to your image processing function.

    >>> @pipeline
    ...  def color_channel(image, channel):
    ...      return image[channel, :, :]
    ...


    In order to preserve the original function's doc string (i. e. do not add
    a note saying that it was made lazy), use the decorator like so:

    >>> @pipeline(retain_doc=True)
    ... def color_channel(image, channel):
    ...     '''This doc string will not be changed'''
    ...     return image[channel, :, :]


    Passing a Slicerator the function returns a Pipeline
    that "lazily" applies the function when the images come out. Different
    functions can be applied to the same underlying images, creating
    independent objects.

    >>> red_images = color_channel(images, 0)
    >>> green_images = color_channel(images, 1)

    Pipeline functions can also be composed.

    >>> @pipeline
    ... def rescale(image):
    ... return (image - image.min())/image.ptp()
    ...
    >>> rescale(color_channel(images, 0))

    The function can still be applied to ordinary images. The decorator
    only takes affect when a Slicerator object is passed.

    >>> single_img = images[0]
    >>> red_img = red_channel(single_img)  # normal behavior


    Pipeline functions can take more than one slicerator.

    >>> @pipeline(ancestor_count=2)
    ...  def sum_offset(img1, img2, offset):
    ...      return img1 + img2 + offset
    """
    def wrapper(f):
        return _pipeline(f, **kwargs)

    if func is None:
        return wrapper
    else:
        return wrapper(func)


def _window_pipeline_fromfunc(func, retain_doc=False, ancestor_count=1,
                              window=None, before=0, after=0):
    """Windowed counterpart of :func:`_pipeline_fromfunc`."""
    if ancestor_count != 1:
        raise ValueError("Windowed pipelines take exactly one ancestor.")
    before, after = _resolve_window(before, after, window)

    @wraps(func)
    def process(*args, **kwargs_):
        ancestors = args[:ancestor_count]
        args = args[ancestor_count:]
        all_pipe = all(isinstance(a, Pipeline) or
                       isinstance(a, SegmentedSlicerator) or
                       hasattr(a, '_slicerator_flag') for a in ancestors)
        if all_pipe:
            def proc_func(w):
                try:
                    signature = inspect.signature(func)
                    signature.bind(w, *args, **kwargs_)
                except (TypeError, ValueError):
                    return func(*(tuple(w) + args), **kwargs_)
                return func(w, *args, **kwargs_)

            return WindowPipeline(proc_func, ancestors[0],
                                  before=before, after=after)
        else:
            return func(*(ancestors + args), **kwargs_)

    if not retain_doc:
        if process.__doc__ is None:
            process.__doc__ = ''
        process.__doc__ = ("This function has been made lazy and windowed. "
                           "When passed\na Slicerator, it will return a \n"
                           "WindowPipeline of the results. When passed \n"
                           "any other objects, its behavior is "
                           "unchanged.\n\n") + process.__doc__
    process.__name__ = func.__name__
    return process


def _window_pipeline_fromclass(cls, retain_doc=False, ancestor_count=1,
                               window=None, before=0, after=0):
    """Windowed counterpart of :func:`_pipeline_fromclass`."""
    if ancestor_count == 'all':
        ancestor_count = len(inspect.getfullargspec(cls).args) - 1
    if ancestor_count != 1:
        raise ValueError("Windowed pipelines take exactly one ancestor.")
    before, after = _resolve_window(before, after, window)

    @wraps(cls)
    def process(*args, **kwargs_):
        ancestors = args[:ancestor_count]
        args = args[ancestor_count:]
        all_pipe = all(isinstance(a, (Pipeline, SegmentedSlicerator)) or
                       hasattr(a, '_slicerator_flag') for a in ancestors)
        if all_pipe:
            return cls(*(ancestors + args), **kwargs_)
        else:
            return cls(*(tuple([a] for a in ancestors) + args),
                       **kwargs_)[0]

    if not retain_doc:
        if process.__doc__ is None:
            process.__doc__ = ''
        process.__doc__ = ("This function has been made lazy and windowed. "
                           "When passed\na Slicerator, it will return a \n"
                           "WindowPipeline of the results. When passed \n"
                           "any other objects, its behavior is "
                           "unchanged.\n\n") + process.__doc__
    process.__name__ = cls.__name__
    return process


def _pipeline(func_or_class, **kwargs):
    try:
        is_class = issubclass(func_or_class, Pipeline)
    except TypeError:
        is_class = False
    if _window_kwargs(kwargs):
        if is_class:
            return _window_pipeline_fromclass(func_or_class, **kwargs)
        return _window_pipeline_fromfunc(func_or_class, **kwargs)
    if is_class:
        return _pipeline_fromclass(func_or_class, **kwargs)
    else:
        return _pipeline_fromfunc(func_or_class, **kwargs)


def _pipeline_fromclass(cls, retain_doc=False, ancestor_count=1, **kwargs):
    """Actual `pipeline` implementation

    Parameters
    ----------
    func : class
        Class for lazy evaluation
    retain_doc : bool
        If True, don't modify `func`'s doc string to say that it has been
        made lazy
    ancestor_count : int or 'all', optional
        Number of inputs to the pipeline. Defaults to 1.
    **kwargs
        Forwarded to the pipeline class.  A ``window``/``before``/``after``
        keyword selects windowed evaluation.

    Returns
    -------
    Pipeline
        Lazy function evaluation :py:class:`Pipeline` for `func`.
    """
    if ancestor_count == 'all':
        # subtract 1 for `self`
        ancestor_count = len(inspect.getfullargspec(cls).args) - 1

    @wraps(cls)
    def process(*args, **kwargs_):
        ancestors = args[:ancestor_count]
        args = args[ancestor_count:]
        all_pipe = all(hasattr(a, '_slicerator_flag') or
                       isinstance(a, Slicerator) or
                       isinstance(a, Pipeline) for a in ancestors)
        if all_pipe:
            return cls(*(ancestors + args), **kwargs_)
        else:
            # Fall back on normal behavior of func, interpreting input
            # as a single image.
            return cls(*(tuple([a] for a in ancestors) + args),
                       **kwargs_)[0]

    if kwargs:
        process._pipeline_kwargs = kwargs

    if not retain_doc:
        if process.__doc__ is None:
            process.__doc__ = ''
        process.__doc__ = ("This function has been made lazy. When passed\n"
                           "a Slicerator, it will return a \n"
                           "Pipeline of the results. When passed \n"
                           "any other objects, its behavior is "
                           "unchanged.\n\n") + process.__doc__
    process.__name__ = cls.__name__
    return process


def _pipeline_fromfunc(func, retain_doc=False, ancestor_count=1, **kwargs):
    """Actual `pipeline` implementation

    Parameters
    ----------
    func : callable
        Function for lazy evaluation
    retain_doc : bool
        If True, don't modify `func`'s doc string to say that it has been
        made lazy
    ancestor_count : int or 'all', optional
        Number of inputs to the pipeline. Defaults to 1.
    **kwargs
        Forwarded to :class:`Pipeline`.  A ``window``/``before``/``after``
        keyword selects windowed evaluation.

    Returns
    -------
    Pipeline
        Lazy function evaluation :py:class:`Pipeline` for `func`.
    """
    if ancestor_count == 'all':
        ancestor_count = len(inspect.getfullargspec(func).args)

    @wraps(func)
    def process(*args, **kwargs_):
        ancestors = args[:ancestor_count]
        args = args[ancestor_count:]
        all_pipe = all(hasattr(a, '_slicerator_flag') or
                       isinstance(a, Slicerator) or
                       isinstance(a, Pipeline) or
                       isinstance(a, SegmentedSlicerator) for a in ancestors)
        if all_pipe:
            def proc_func(*x):
                return func(*(x + args), **kwargs_)

            return Pipeline(proc_func, *ancestors, **kwargs)
        else:
            # Fall back on normal behavior of func, interpreting input
            # as a single image.
            return func(*(ancestors + args), **kwargs_)

    if kwargs:
        process._pipeline_kwargs = kwargs

    if not retain_doc:
        if process.__doc__ is None:
            process.__doc__ = ''
        process.__doc__ = ("This function has been made lazy. When passed\n"
                           "a Slicerator, it will return a \n"
                           "Pipeline of the results. When passed \n"
                           "any other objects, its behavior is "
                           "unchanged.\n\n") + process.__doc__
    process.__name__ = func.__name__
    return process


def propagate_attr(func):
    func._propagate_flag = True
    return func


def index_attr(func):
    @wraps(func)
    def wrapper(obj, key, *args, **kwargs):
        indices = key_to_indices(key, len(obj))[0]
        if isinstance(indices, collections.abc.Iterable):
            return (func(obj, i, *args, **kwargs) for i in indices)
        else:
            return func(obj, indices, *args, **kwargs)
    wrapper._index_flag = True
    return wrapper


class SliceableAttribute(object):
    """This class enables index-taking methods that are linked to a Slicerator
    object to remap their indices according to the Slicerator indices.

    It also enables fancy indexing, exactly like the Slicerator itself. The new
    attribute supports both calling and indexing to give identical results."""

    def __init__(self, slicerator, attribute):
        self._ancestor = slicerator._ancestor
        self._len = slicerator._len
        self._get = attribute
        self._indices = slicerator.indices  # make an independent copy

    @property
    def indices(self):
        # Advancing indices won't affect this new copy of self._indices.
        indices, self._indices = itertools.tee(iter(self._indices))
        return indices

    def _map_index(self, key):
        if key < -self._len or key >= self._len:
            raise IndexError("Key out of range")
        try:
            abs_key = self._indices[key]
        except TypeError:
            key = key if key >= 0 else self._len + key
            for _, i in zip(range(key + 1), self.indices):
                abs_key = i
        return abs_key

    def __iter__(self):
        return (self._get(i) for i in self.indices)

    def __len__(self):
        return self._len

    def __call__(self, key, *args, **kwargs):
        if not (isinstance(key, slice) or
                isinstance(key, collections.abc.Iterable)):
            return self._get(self._map_index(key), *args, **kwargs)
        else:
            rel_indices, new_length = key_to_indices(key, len(self))
            return (self[k] for k in rel_indices)

    def __getitem__(self, key):
        return self(key)

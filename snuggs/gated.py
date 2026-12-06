"""Gated evaluation for snuggs expressions.

``where`` is lazy here: only the positions selected by its gate cause
branch evaluation.  A branch may be a broadcast array or a view of an
original raster with a fixed start, direction and step.  Original cells
selected by more than one view are requested from the provider only once
and each view maps the shared value back to its own output position.
"""

from __future__ import absolute_import

from collections import namedtuple
import inspect
import math
import operator
import weakref

import numpy


# ---------------------------------------------------------------------------
# Claims
# ---------------------------------------------------------------------------

Claim = namedtuple('Claim', 'start stop step')


def _claim_length(claim):
    start, stop, step = claim
    if step <= 0:
        raise ValueError('claim step must be positive')
    if stop <= start:
        return 0
    return (stop - start + step - 1) // step


def _claim_last(claim):
    length = _claim_length(claim)
    if length <= 0:
        return claim.start - claim.step
    return claim.start + claim.step * (length - 1)


def _claim_contains(claim, value):
    start, stop, step = claim
    return value >= start and value < stop and (value - start) % step == 0


def _claim_points(claim, dtype=numpy.intp):
    return numpy.arange(claim.start, claim.stop, claim.step, dtype=dtype)


def _canonical_claim(first, last, step):
    """Return an ascending claim covering first..last at |step|."""
    first = int(first)
    last = int(last)
    step = abs(int(step))
    if step == 0:
        raise ValueError('claim step must be positive')
    if first > last:
        first, last = last, first
    return Claim(first, last + 1, step)


def _coalesce_points(points):
    """Coalesce integer points into disjoint ascending strided claims."""
    points = numpy.asarray(points, dtype=numpy.intp).ravel()
    if points.size == 0:
        return []
    if points.size == 1:
        return [Claim(int(points[0]), int(points[0]) + 1, 1)]

    points = numpy.sort(points, kind='mergesort')
    diffs = numpy.diff(points)
    if numpy.all(diffs == diffs[0]) and diffs[0] != 0:
        return [_canonical_claim(points[0], points[-1], abs(diffs[0]))]

    unique = numpy.unique(points)
    if unique.size == 1:
        return [Claim(int(unique[0]), int(unique[0]) + 1, 1)]
    diffs = numpy.diff(unique)
    claims = []
    run_start = int(unique[0])
    run_step = int(diffs[0])
    previous = int(unique[0])
    for value, diff in zip(unique[1:], diffs):
        value = int(value)
        diff = int(diff)
        if diff != run_step:
            claims.append(_canonical_claim(run_start, previous, run_step))
            run_start = previous
            run_step = diff
        previous = value
    claims.append(_canonical_claim(run_start, previous, run_step))
    return claims


def _unique_coalesce(indices):
    indices = numpy.asarray(indices, dtype=numpy.intp).ravel()
    if indices.size <= 1:
        return _coalesce_points(indices)
    # Detect regular runs without sorting the whole array.
    if numpy.all(numpy.diff(indices) == indices[1] - indices[0]):
        step = abs(int(indices[1] - indices[0]))
        if step != 0:
            return [_canonical_claim(indices[0], indices[-1], step)]
    return _coalesce_points(numpy.unique(indices))


def _subtract_same_step(segment, other):
    start, stop, step = segment
    if (other.start - start) % step:
        return [segment]
    seg_last = _claim_last(segment)
    oth_last = _claim_last(other)
    lo = max(start, other.start)
    hi = min(seg_last, oth_last)
    if lo > hi:
        return [segment]
    pieces = []
    if start < lo:
        pieces.append(Claim(start, lo, step))
    if hi < seg_last:
        pieces.append(Claim(hi + step, seg_last + 1, step))
    return pieces
def _subtract_different_step(segment, other):
    """Subtract a different-step claim using residue classes."""
    start, stop, step = segment
    n = _claim_length(segment)
    if n == 0:
        return []
    ostart, ostop, ostep = other
    n_other = _claim_length(other)
    if n_other == 0:
        return [segment]

    o_last = _claim_last(other)
    common = math.gcd(step, ostep)
    if (ostart - start) % common:
        return [segment]
    lo = max(start, ostart)
    hi = min(_claim_last(segment), o_last)
    if lo > hi:
        return [segment]

    period = step * ostep // common
    m = ostep // common
    inv = pow(step // common, -1, m) if m > 1 else 0
    i0 = ((ostart - start) // common * inv) % m if m > 1 else 0
    removed_residue = (step * i0) % period

    classes = list(range(0, period, step))
    if len(classes) > 4096:
        raise ValueError('claim intersection is too fragmented')

    last = _claim_last(segment)
    pieces = []
    for residue in classes:
        first = start + residue
        if first > last:
            continue
        if residue != removed_residue:
            pieces.append(Claim(first, last + 1, period))
            continue

        # This class contains the cells claimed by ``other``.  Only the
        # overlap [lo, hi] is removed; its head and tail survive.
        removed_first = first + ((lo - first + period - 1) // period) * period
        removed_last = first + ((hi - first) // period) * period
        if removed_first > removed_last or removed_first > hi or \
                removed_last < lo:
            pieces.append(Claim(first, last + 1, period))
            continue
        if first < removed_first:
            pieces.append(Claim(first, removed_first, period))
        if removed_last < last:
            pieces.append(Claim(removed_last + period, last + 1, period))
    return pieces


def _subtract_segment(segment, other):
    if segment.step == other.step:
        return _subtract_same_step(segment, other)
    return _subtract_different_step(segment, other)


class Claims(object):
    """Disjoint strided segments of original cells claimed by views."""

    def __init__(self, segments=None):
        self._segments = []
        if segments:
            for segment in segments:
                self.add(segment)

    @property
    def segments(self):
        return list(self._segments)

    @property
    def ranges(self):
        return self.slices()

    def __iter__(self):
        return iter(self._segments)

    def __len__(self):
        return len(self._segments)

    def __repr__(self):
        return 'Claims(%r)' % (self._segments,)

    def __eq__(self, other):
        if isinstance(other, Claims):
            return self._segments == other._segments
        return self._segments == list(other)

    def __ne__(self, other):
        return not self == other

    @property
    def total(self):
        return sum(_claim_length(segment) for segment in self._segments)

    def slices(self):
        return [slice(segment.start, segment.stop, segment.step)
                for segment in self._segments]

    def points(self):
        for segment in self._segments:
            for value in range(segment.start, segment.stop, segment.step):
                yield value

    def contains(self, value):
        return any(_claim_contains(segment, value)
                   for segment in self._segments)

    def add(self, segment):
        """Add a claim, returning the pieces not already claimed."""
        if not isinstance(segment, Claim):
            segment = Claim(*segment)
        segment = Claim(int(segment.start), int(segment.stop),
                        abs(int(segment.step)))
        if _claim_length(segment) <= 0:
            return []
        uncovered = [segment]
        for covered in list(self._segments):
            next_uncovered = []
            for piece in uncovered:
                next_uncovered.extend(_subtract_segment(piece, covered))
            uncovered = next_uncovered
            if not uncovered:
                break
        if uncovered:
            self._segments.extend(uncovered)
            self._normalise()
        return uncovered

    def _normalise(self):
        merged = []
        for segment in sorted(self._segments,
                              key=lambda c: (c.step, c.start, c.stop)):
            if not merged:
                merged.append(segment)
                continue
            previous = merged[-1]
            if previous.step == segment.step:
                following = _claim_last(previous) + previous.step
                if following == segment.start:
                    merged[-1] = Claim(previous.start, segment.stop,
                                       previous.step)
                    continue
            merged.append(segment)
        self._segments = merged


# ---------------------------------------------------------------------------
# Providers and views
# ---------------------------------------------------------------------------

_SOURCE_CACHE = {}


def _weak_or_strong(value):
    try:
        return weakref.ref(value)
    except TypeError:
        return lambda: value


def _cached_source(key, factory):
    entry = _SOURCE_CACHE.get(id(key))
    if entry is not None:
        ref, source = entry
        if ref() is key:
            return source
    source = factory()
    _SOURCE_CACHE[id(key)] = (_weak_or_strong(key), source)
    return source


def _root_array(data):
    root = data
    seen = set()
    while isinstance(root, numpy.ndarray) and root.base is not None \
            and id(root) not in seen:
        seen.add(id(root))
        base = root.base
        if isinstance(base, numpy.ndarray):
            root = base
        else:
            break
    return root


def _array_offset(array, root):
    try:
        return int((array.__array_interface__['data'][0] -
                    root.__array_interface__['data'][0]) // root.itemsize)
    except Exception:
        return 0


def _provider_method(data):
    if isinstance(data, numpy.ndarray):
        return None
    for name in ('read', 'fetch', 'get_values', 'values_at', 'read_segment'):
        method = getattr(data, name, None)
        if callable(method):
            return method
    if callable(data):
        return data
    return None


class Source(object):
    """Original cells supplied by an array or a provider.

    A provider may expose ``read(start, stop, step)``,
    ``read(slice(start, stop, step))``, or a single segment argument.
    """

    def __init__(self, data=None, read=None, name=None, dtype=None):
        self.data = data
        self.name = name
        self.dtype = numpy.dtype(dtype) if dtype is not None else None
        self._read = read if read is not None else _provider_method(data)
        self._read_log = []
        self._claims = Claims()
        self._blocks = []
        self._ndarray_root = None
        if isinstance(data, numpy.ndarray):
            self._ndarray_root = _root_array(data)
            if self.dtype is None:
                self.dtype = self._ndarray_root.dtype

    # -- ledger ------------------------------------------------------------
    @property
    def claims(self):
        return self._claims

    @property
    def ledger(self):
        return self._claims

    @property
    def claimed(self):
        return self._claims

    @property
    def handoff(self):
        return self._claims

    @property
    def segments(self):
        return self._claims.segments

    @property
    def read_log(self):
        return list(self._read_log)

    @property
    def requests(self):
        return list(self._read_log)

    def clear(self):
        self._claims = Claims()
        self._read_log = []
        self._blocks = []

    # -- provider protocol -------------------------------------------------
    def _call_read(self, start, stop, step):
        read = self._read
        if read is None:
            raise TypeError('source has no provider')

        if isinstance(read, numpy.ndarray):
            return read[start:stop:step]

        try:
            signature = inspect.signature(read)
        except (TypeError, ValueError):
            signature = None

        if signature is not None:
            params = [p for p in signature.parameters.values()
                      if p.kind in (p.POSITIONAL_ONLY,
                                    p.POSITIONAL_OR_KEYWORD,
                                    p.VAR_POSITIONAL)]
            if any(p.kind == p.VAR_POSITIONAL for p in params):
                return read(start, stop, step)
            count = len(params)
            if count >= 3:
                return read(start, stop, step)
            if count == 2:
                return read(start, stop)
            if count == 1:
                name = params[0].name.lower()
                annotation = params[0].annotation
                if annotation is slice or 'slice' in name:
                    candidates = [slice(start, stop, step),
                                  Claim(start, stop, step),
                                  numpy.arange(start, stop, step)]
                elif annotation is Claim or 'claim' in name:
                    candidates = [Claim(start, stop, step),
                                  slice(start, stop, step),
                                  numpy.arange(start, stop, step)]
                elif 'index' in name or 'point' in name:
                    candidates = [numpy.arange(start, stop, step),
                                  slice(start, stop, step),
                                  Claim(start, stop, step)]
                else:
                    candidates = [slice(start, stop, step),
                                  Claim(start, stop, step),
                                  numpy.arange(start, stop, step)]
                expected = _claim_length(Claim(start, stop, step))
                last_error = None
                for value in candidates:
                    try:
                        result = read(value)
                    except Exception as exc:
                        last_error = exc
                        continue
                    if isinstance(result, tuple):
                        result = result[0]
                    if numpy.ndim(result) == 0 or len(result) != expected:
                        last_error = ValueError('provider returned wrong size')
                        continue
                    return result
                if last_error is not None:
                    raise last_error
                raise TypeError('unsupported provider signature')

        for args in ((start, stop, step), (slice(start, stop, step),
                                           Claim(start, stop, step))):
            try:
                return read(*args)
            except TypeError:
                continue
        raise TypeError('unsupported provider signature')

    def _fetch_one(self, claim):
        self._read_log.append(claim)
        if self._ndarray_root is not None:
            return self._ndarray_root[claim.start:claim.stop:claim.step]
        value = self._call_read(claim.start, claim.stop, claim.step)
        if isinstance(value, tuple) and len(value) == 2:
            data, mask = value
            return numpy.ma.masked_array(numpy.ma.getdata(data),
                                         mask=mask)
        return numpy.asanyarray(value)

    def _fetch(self, claims):
        return [self._fetch_one(claim) for claim in claims]

    # -- reads -------------------------------------------------------------
    def read(self, indices):
        """Return values for original indices, claiming unread cells."""
        indices = numpy.asarray(indices, dtype=numpy.intp).ravel()
        if indices.size == 0:
            return numpy.empty(0, dtype=self.dtype or float)

        requested = _unique_coalesce(indices)
        uncovered = []
        for segment in requested:
            uncovered.extend(self._claims.add(segment))

        if self._ndarray_root is not None:
            return self._ndarray_root.ravel()[indices]

        fetched = self._fetch(uncovered)
        for segment, values in zip(uncovered, fetched):
            self._blocks.append((segment, values))
        return self._lookup(indices)

    def prefetch(self, indices):
        """Claim and read originals without returning an output mapping."""
        indices = numpy.asarray(indices, dtype=numpy.intp).ravel()
        if indices.size == 0:
            return
        requested = _unique_coalesce(indices)
        uncovered = []
        for segment in requested:
            uncovered.extend(self._claims.add(segment))
        if self._ndarray_root is None:
            fetched = self._fetch(uncovered)
            for segment, values in zip(uncovered, fetched):
                self._blocks.append((segment, values))

    def _lookup(self, indices):
        if self.dtype is not None:
            dtype = self.dtype
        else:
            dtype = None
            for _, block in self._blocks:
                block_dtype = numpy.ma.asanyarray(block).dtype
                dtype = block_dtype if dtype is None else \
                    numpy.result_type(dtype, block_dtype)
            if dtype is None:
                dtype = numpy.dtype(float)
        result = numpy.empty(len(indices), dtype=dtype)
        result_mask = numpy.zeros(len(indices), dtype=bool)
        found = numpy.zeros(len(indices), dtype=bool)

        for segment, block in self._blocks:
            block = numpy.ma.asanyarray(block)
            positions = (indices - segment.start)
            in_range = ((positions >= 0) &
                        (positions < segment.step * _claim_length(segment)) &
                        (positions % segment.step == 0))
            if not numpy.any(in_range):
                continue
            where = numpy.nonzero(in_range)[0]
            offsets = positions[where] // segment.step
            data = numpy.ma.getdata(block).ravel()[offsets]
            mask = numpy.ma.getmaskarray(block).ravel()[offsets]
            result[where] = data
            result_mask[where] |= mask
            found[where] = True

        if not numpy.all(found):
            raise KeyError('missing original cell value')
        if result_mask.any():
            return numpy.ma.masked_array(result, mask=result_mask)
        return result


def source(data, read=None, name=None, dtype=None):
    if isinstance(data, Source):
        return data
    if isinstance(data, numpy.ndarray):
        root = _root_array(data)
        return _cached_source(root, lambda: Source(root, name=name,
                                                   dtype=dtype))
    return _cached_source(data, lambda: Source(data, read=read, name=name,
                                               dtype=dtype))


def _source_of(value, read=None):
    if isinstance(value, Source):
        return value
    if isinstance(value, View):
        return value.source
    if isinstance(value, numpy.ndarray):
        return source(_root_array(value))
    return source(value, read=read)


class View(object):
    """A view with a start, direction, step and number of logical cells.

    ``view[i]`` addresses original cell ``start + direction*step*i``.
    """

    __array_priority__ = 1000

    def __init__(self, source, start=0, direction=1, step=1, count=None,
                 size=None, length=None, stride=None, sign=None):
        self.source = _source_of(source)
        if stride is not None:
            step = stride
        if step < 0:
            step = -step
            direction = -direction
        if sign is not None:
            direction = sign
        if direction is None:
            direction = 1
        direction = 1 if int(direction) >= 0 else -1
        if count is None:
            count = size if size is not None else length
        self.start = int(start)
        self.direction = direction
        self.step = abs(int(step))
        if self.step == 0:
            raise ValueError('view step must not be zero')
        if count is None:
            count = self._infer_count()
        self.count = int(count)
        if self.count < 0:
            raise ValueError('view count must not be negative')

    def _infer_count(self):
        data = self.source.data
        if not isinstance(data, numpy.ndarray):
            raise TypeError('count is required for non-array sources')
        available = data.size
        if self.direction > 0:
            if self.start >= available:
                return 0
            return (available - self.start + self.step - 1) // self.step
        if self.start < 0:
            return 0
        return self.start // self.step + 1

    @classmethod
    def from_ndarray(cls, array):
        if array.ndim != 1:
            raise TypeError('only one-dimensional views are supported')
        root = _root_array(array)
        if not isinstance(root, numpy.ndarray):
            raise TypeError('array has no original source')
        offset = _array_offset(array, root)
        stride = int(array.strides[0]) // root.itemsize
        if stride == 0:
            raise ValueError('view stride must not be zero')
        return cls(root, start=offset,
                   direction=1 if stride > 0 else -1,
                   step=abs(stride), count=array.shape[0])

    @property
    def shape(self):
        return (self.count,)

    @property
    def size(self):
        return self.count

    @property
    def ndim(self):
        return 1

    @property
    def dtype(self):
        return self.source.dtype or numpy.dtype(float)

    @property
    def claims(self):
        return self.source.claims

    @property
    def ledger(self):
        return self.source.claims

    @property
    def original(self):
        return self.source.data

    def index(self, position):
        """Map logical view positions to original cell indices."""
        scalar = numpy.isscalar(position)
        values = numpy.asarray(position, dtype=numpy.intp)
        values = numpy.where(values < 0, values + self.count, values)
        result = self.start + self.direction * self.step * values
        return int(result) if scalar else result

    original_index = index
    cell = index
    source_index = index

    def indices(self):
        return self.index(numpy.arange(self.count, dtype=numpy.intp))

    def original_indices(self):
        return self.indices()

    source_indices = original_indices

    def read(self, positions):
        return self.source.read(self.index(positions))

    def materialize(self, chunk_size=8000000):
        return Lazy(_ViewNode(self)).materialize(chunk_size=chunk_size)

    def __len__(self):
        return self.count

    def __getitem__(self, position):
        if isinstance(position, slice):
            start, stop, step = position.indices(self.count)
            return View(self.source,
                        start=self.start + self.direction * self.step * start,
                        direction=self.direction,
                        step=self.step * step,
                        count=len(range(start, stop, step)))
        values = self.read(numpy.asarray(position, dtype=numpy.intp))
        if numpy.isscalar(position):
            return values[0]
        return values

    def __repr__(self):
        return ('View(start=%d, direction=%d, step=%d, count=%d)' %
                (self.start, self.direction, self.step, self.count))

    # -- lazy operators ----------------------------------------------------
    def _binary(self, func, other):
        return Lazy(_BinaryNode(func, _ViewNode(self), _as_node(other)))

    def __add__(self, other):
        return self._binary(operator.add, other)

    def __radd__(self, other):
        return Lazy(_BinaryNode(operator.add, _as_node(other),
                                _ViewNode(self)))

    def __sub__(self, other):
        return self._binary(operator.sub, other)

    def __rsub__(self, other):
        return Lazy(_BinaryNode(operator.sub, _as_node(other),
                                _ViewNode(self)))

    def __mul__(self, other):
        return self._binary(operator.mul, other)

    def __rmul__(self, other):
        return Lazy(_BinaryNode(operator.mul, _as_node(other),
                                _ViewNode(self)))

    def __truediv__(self, other):
        return self._binary(operator.truediv, other)

    def __rtruediv__(self, other):
        return Lazy(_BinaryNode(operator.truediv, _as_node(other),
                                _ViewNode(self)))

    def __and__(self, other):
        return self._binary(operator.and_, other)

    def __rand__(self, other):
        return Lazy(_BinaryNode(operator.and_, _as_node(other),
                                _ViewNode(self)))

    def __or__(self, other):
        return self._binary(operator.or_, other)

    def __ror__(self, other):
        return Lazy(_BinaryNode(operator.or_, _as_node(other),
                                _ViewNode(self)))

    def __lt__(self, other):
        return self._binary(operator.lt, other)

    def __le__(self, other):
        return self._binary(operator.le, other)

    def __eq__(self, other):
        return self._binary(operator.eq, other)

    def __ne__(self, other):
        return self._binary(operator.ne, other)

    def __ge__(self, other):
        return self._binary(operator.ge, other)

    def __gt__(self, other):
        return self._binary(operator.gt, other)

    def __neg__(self):
        return Lazy(_UnaryNode(operator.neg, _ViewNode(self)))

    def __invert__(self):
        return Lazy(_UnaryNode(operator.invert, _ViewNode(self)))

    def __array_ufunc__(self, ufunc, method, *inputs, **kwargs):
        if method != '__call__' or kwargs:
            return NotImplemented
        return Lazy(_NaryNode(ufunc, [_as_node(item) for item in inputs]))

    def __array__(self, dtype=None, copy=None):
        value = self.materialize()
        if dtype is not None:
            value = value.astype(dtype)
        return numpy.asanyarray(value)


def view(source, start=0, direction=1, step=1, count=None, size=None,
         length=None, stride=None, sign=None):
    return View(source, start=start, direction=direction, step=step,
                count=count, size=size, length=length, stride=stride,
                sign=sign)


# ---------------------------------------------------------------------------
# Lazy expression nodes
# ---------------------------------------------------------------------------

def _shape_size(shape):
    return int(numpy.prod(shape)) if shape else 1


def _broadcast_shape(shape_a, shape_b):
    return numpy.broadcast_shapes(tuple(shape_a), tuple(shape_b))


def _map_out_indices(operand_shape, out_shape, out_flat):
    out_flat = numpy.asarray(out_flat, dtype=numpy.intp).ravel()
    if tuple(operand_shape) == tuple(out_shape):
        return out_flat
    if _shape_size(operand_shape) == 1 or _shape_size(out_shape) == 1:
        return numpy.zeros_like(out_flat)
    coords = numpy.unravel_index(out_flat, out_shape)
    aligned = []
    shift = len(out_shape) - len(operand_shape)
    for axis, size in enumerate(operand_shape):
        if size == 1:
            aligned.append(numpy.zeros_like(out_flat))
        else:
            aligned.append(coords[axis + shift])
    return numpy.ravel_multi_index(tuple(aligned), tuple(operand_shape))


class _Node(object):
    shape = ()

    @property
    def dtype(self):
        return numpy.dtype(float)

    def gather(self, out_flat, out_shape):
        raise NotImplementedError

    def _indices(self, out_flat, out_shape):
        return _map_out_indices(self.shape, out_shape, out_flat)


class _ValueNode(_Node):
    def __init__(self, value):
        array = numpy.ma.asanyarray(value) if isinstance(
            value, numpy.ma.MaskedArray) else numpy.asanyarray(value)
        self.value = array
        self.shape = array.shape

    @property
    def dtype(self):
        return self.value.dtype

    def gather(self, out_flat, out_shape):
        flat = self._indices(out_flat, out_shape)
        data = numpy.ma.getdata(self.value)
        if self.shape:
            values = data.ravel()[flat]
        else:
            values = numpy.full(len(flat), data.reshape(())[()], data.dtype)
        if isinstance(self.value, numpy.ma.MaskedArray):
            mask = numpy.ma.getmaskarray(self.value)
            if self.shape:
                masks = mask.ravel()[flat]
            else:
                masks = numpy.full(len(flat), mask.reshape(())[()], bool)
            return numpy.ma.masked_array(values, mask=masks)
        return values


class _ViewNode(_Node):
    def __init__(self, view):
        self.view = view
        self.shape = view.shape

    @property
    def dtype(self):
        return self.view.dtype

    def gather(self, out_flat, out_shape):
        flat = self._indices(out_flat, out_shape)
        return self.view.source.read(self.view.index(flat))


class _ForeignViewNode(_Node):
    """A duck-typed view supplied by a caller."""

    def __init__(self, view):
        self.view = view
        self.source = _source_of(getattr(view, 'source',
                                          getattr(view, 'base',
                                                   getattr(view, 'parent',
                                                            view))))
        count = getattr(view, 'count', None)
        if count is None:
            count = getattr(view, 'size', None)
        if count is None:
            shape = getattr(view, 'shape', None)
            count = int(shape[0]) if shape else 1
        self.count = int(count)
        self.shape = (self.count,)
        self.start = getattr(view, 'start', getattr(view, 'offset', 0))
        step = getattr(view, 'step', getattr(view, 'stride',
                                             getattr(view, 'step_size', 1)))
        if isinstance(step, tuple):
            step = step[0]
        direction = getattr(view, 'direction',
                            getattr(view, 'sign', None))
        if direction is None:
            direction = -1 if int(step) < 0 else 1
        self.direction = -1 if int(direction) < 0 else 1
        self.step = abs(int(step))
        self.mapper = None
        for name in ('index', 'original_index', 'cell_index', 'map_index'):
            mapper = getattr(view, name, None)
            if callable(mapper):
                self.mapper = mapper
                break
        self.indices_method = getattr(view, 'indices', None)

    @property
    def dtype(self):
        return self.source.dtype or numpy.dtype(float)

    def original_indices(self, positions):
        positions = numpy.asarray(positions, dtype=numpy.intp).ravel()
        if self.mapper is not None:
            return numpy.asarray(self.mapper(positions), dtype=numpy.intp).ravel()
        if callable(self.indices_method) and positions.size == self.count and \
                numpy.array_equal(positions, numpy.arange(self.count)):
            return numpy.asarray(self.indices_method(), dtype=numpy.intp).ravel()
        return self.start + self.direction * self.step * positions

    def gather(self, out_flat, out_shape):
        flat = self._indices(out_flat, out_shape)
        return self.source.read(self.original_indices(flat))


class _UnaryNode(_Node):
    def __init__(self, func, operand):
        self.func = func
        self.operand = _as_node(operand)
        self.shape = self.operand.shape

    @property
    def dtype(self):
        result = self.func(numpy.zeros(1, dtype=self.operand.dtype))
        return numpy.asarray(result).dtype

    def gather(self, out_flat, out_shape):
        return self.func(self.operand.gather(out_flat, out_shape))


class _BinaryNode(_Node):
    def __init__(self, func, left, right):
        self.func = func
        self.left = _as_node(left)
        self.right = _as_node(right)
        self.shape = _broadcast_shape(self.left.shape, self.right.shape)

    @property
    def dtype(self):
        left = numpy.zeros(1, dtype=self.left.dtype)
        right = numpy.zeros(1, dtype=self.right.dtype)
        return numpy.asarray(self.func(left, right)).dtype

    def gather(self, out_flat, out_shape):
        return self.func(self.left.gather(out_flat, out_shape),
                         self.right.gather(out_flat, out_shape))


class _NaryNode(_Node):
    def __init__(self, func, operands):
        self.func = func
        self.operands = [_as_node(item) for item in operands]
        shape = ()
        for operand in self.operands:
            shape = _broadcast_shape(shape, operand.shape)
        self.shape = shape

    @property
    def dtype(self):
        args = [numpy.zeros(1, dtype=item.dtype) for item in self.operands]
        return numpy.asarray(self.func(*args)).dtype

    def gather(self, out_flat, out_shape):
        return self.func(*[operand.gather(out_flat, out_shape)
                           for operand in self.operands])


class _WhereNode(_Node):
    def __init__(self, condition, true_value, false_value):
        self.condition = _as_node(condition)
        self.true_value = _as_node(true_value)
        self.false_value = _as_node(false_value)
        self.shape = _broadcast_shape(
            _broadcast_shape(self.condition.shape, self.true_value.shape),
            self.false_value.shape)

    @property
    def dtype(self):
        return numpy.result_type(self.true_value.dtype,
                                 self.false_value.dtype)

    def gather(self, out_flat, out_shape):
        condition = self.condition.gather(out_flat, out_shape)
        if isinstance(condition, numpy.ma.MaskedArray):
            truth = numpy.ma.getdata(condition).astype(bool).ravel()
            known = ~numpy.ma.getmaskarray(condition).ravel()
        else:
            truth = numpy.asarray(condition, dtype=bool).ravel()
            known = numpy.ones_like(truth, dtype=bool)

        out_flat = numpy.asarray(out_flat, dtype=numpy.intp).ravel()
        selected_true = out_flat[truth & known]
        selected_false = out_flat[~truth & known]

        result = numpy.zeros(len(out_flat), dtype=self.dtype)
        result_mask = numpy.zeros(len(out_flat), dtype=bool)
        result_mask[~known] = True

        if len(selected_true):
            values = self.true_value.gather(selected_true, out_shape)
            result[truth & known] = numpy.ma.getdata(values)
            if isinstance(values, numpy.ma.MaskedArray):
                result_mask[truth & known] |= numpy.ma.getmaskarray(values)

        if len(selected_false):
            values = self.false_value.gather(selected_false, out_shape)
            result[~truth & known] = numpy.ma.getdata(values)
            if isinstance(values, numpy.ma.MaskedArray):
                result_mask[~truth & known] |= numpy.ma.getmaskarray(values)

        if result_mask.any():
            return numpy.ma.masked_array(result, mask=result_mask)
        return result


def _as_node(value):
    if isinstance(value, Lazy):
        return value.node
    if isinstance(value, View):
        return _ViewNode(value)
    if isinstance(value, Source):
        data = value.data
        count = int(data.size) if isinstance(data, numpy.ndarray) else 0
        return _ViewNode(View(value, start=0, direction=1, step=1,
                              count=count))
    if isinstance(value, _Node):
        return value
    if _is_foreign_view(value):
        return _ForeignViewNode(value)
    return _ValueNode(value)


def _is_source(value):
    return isinstance(value, Source) and isinstance(value.data, numpy.ndarray)


def _is_foreign_view(value):
    if isinstance(value, (Lazy, View, numpy.ndarray, numpy.ma.MaskedArray)):
        return False
    if isinstance(value, (list, tuple, int, float, complex, bool,
                          numpy.number, type(None))):
        return False
    has_source = any(hasattr(value, name)
                     for name in ('source', 'base', 'parent'))
    has_layout = any(hasattr(value, name)
                     for name in ('index', 'original_index', 'indices',
                                  'start', 'step', 'stride'))
    has_shape = any(hasattr(value, name)
                    for name in ('count', 'size', 'shape'))
    return has_source and has_layout and has_shape


def _maybe_view(value):
    if isinstance(value, (Lazy, View)):
        return value
    if isinstance(value, numpy.ndarray) and \
            not isinstance(value, numpy.ma.MaskedArray) and \
            value.ndim == 1 and value.base is not None and \
            value.size > 1 and value.strides[0] != 0 and \
            value.strides[0] % value.itemsize == 0 and \
            value.flags.writeable:
        return View.from_ndarray(value)
    return value


class Lazy(object):
    """A deferred elementwise expression."""

    __array_priority__ = 1000

    def __init__(self, node):
        self.node = node

    @property
    def shape(self):
        return self.node.shape

    @property
    def ndim(self):
        return len(self.shape)

    @property
    def size(self):
        return _shape_size(self.shape)

    @property
    def dtype(self):
        return self.node.dtype

    def __len__(self):
        if len(self.shape) == 0:
            raise TypeError('len() of unsized object')
        return self.shape[0]

    def __repr__(self):
        return 'Lazy(shape=%r, dtype=%r)' % (self.shape, self.dtype)

    def evaluate(self, out_flat, out_shape=None):
        return self.node.gather(numpy.asarray(out_flat, dtype=numpy.intp),
                                self.shape if out_shape is None else out_shape)

    def compute(self, chunk_size=8000000):
        return self.materialize(chunk_size=chunk_size)

    def materialize(self, chunk_size=8000000):
        shape = tuple(self.shape)
        size = _shape_size(shape)
        dtype = self.dtype
        data = numpy.empty(size, dtype=dtype)
        mask = numpy.zeros(size, dtype=bool)
        has_mask = False

        for start in range(0, size, chunk_size):
            stop = min(size, start + chunk_size)
            indices = numpy.arange(start, stop, dtype=numpy.intp)
            values = self.evaluate(indices, shape)
            if isinstance(values, numpy.ma.MaskedArray):
                has_mask = True
                data[start:stop] = numpy.ma.getdata(values)
                mask[start:stop] = numpy.ma.getmaskarray(values)
            else:
                data[start:stop] = values

        if has_mask:
            result = numpy.ma.masked_array(data.reshape(shape), mask=mask.reshape(shape))
        else:
            result = data.reshape(shape)
        if isinstance(result, numpy.ma.MaskedArray) and not result.mask.any():
            return numpy.asarray(result)
        return result

    def __getitem__(self, position):
        shape = self.shape
        scalar = not isinstance(position, (slice, list, tuple, numpy.ndarray))
        if isinstance(position, slice):
            indices = numpy.arange(*position.indices(_shape_size(shape)))
        elif isinstance(position, tuple):
            indices = numpy.ravel_multi_index(position, shape)
        elif isinstance(position, numpy.ndarray):
            indices = position.astype(numpy.intp)
        else:
            if len(shape) == 1:
                if position < 0:
                    position += shape[0]
                indices = numpy.array([position], dtype=numpy.intp)
            else:
                indices = numpy.array([numpy.ravel_multi_index(position, shape)
                                       ], dtype=numpy.intp)
        values = self.evaluate(indices, shape)
        if numpy.isscalar(position) or scalar:
            return values[0]
        return numpy.asarray(values).reshape(
            numpy.asarray(self._positions_shape(position, shape)))

    @staticmethod
    def _positions_shape(position, shape):
        if isinstance(position, slice):
            return (len(range(*position.indices(_shape_size(shape)))),)
        if isinstance(position, numpy.ndarray):
            return position.shape
        return ()

    def tolist(self):
        return self.materialize().tolist()

    def flatten(self):
        return self.materialize().flatten()

    ravel = flatten

    def sum(self, *args, **kwargs):
        return self.materialize().sum(*args, **kwargs)

    def mean(self, *args, **kwargs):
        return self.materialize().mean(*args, **kwargs)

    def __array__(self, dtype=None, copy=None):
        value = self.materialize()
        if dtype is not None:
            value = numpy.asanyarray(value).astype(dtype)
        return numpy.asanyarray(value)

    def __array_ufunc__(self, ufunc, method, *inputs, **kwargs):
        if method != '__call__' or kwargs:
            return NotImplemented
        return Lazy(_NaryNode(ufunc, [_as_node(item) for item in inputs]))

    def __iter__(self):
        for value in self.materialize().ravel():
            yield value

    # -- operators ---------------------------------------------------------
    def _binary(self, func, other):
        return Lazy(_BinaryNode(func, self.node, _as_node(other)))

    def __add__(self, other):
        return self._binary(operator.add, other)

    def __radd__(self, other):
        return Lazy(_BinaryNode(operator.add, _as_node(other), self.node))

    def __sub__(self, other):
        return self._binary(operator.sub, other)

    def __rsub__(self, other):
        return Lazy(_BinaryNode(operator.sub, _as_node(other), self.node))

    def __mul__(self, other):
        return self._binary(operator.mul, other)

    def __rmul__(self, other):
        return Lazy(_BinaryNode(operator.mul, _as_node(other), self.node))

    def __truediv__(self, other):
        return self._binary(operator.truediv, other)

    def __rtruediv__(self, other):
        return Lazy(_BinaryNode(operator.truediv, _as_node(other), self.node))

    def __and__(self, other):
        return self._binary(operator.and_, other)

    def __rand__(self, other):
        return Lazy(_BinaryNode(operator.and_, _as_node(other), self.node))

    def __or__(self, other):
        return self._binary(operator.or_, other)

    def __ror__(self, other):
        return Lazy(_BinaryNode(operator.or_, _as_node(other), self.node))

    def __lt__(self, other):
        return self._binary(operator.lt, other)

    def __le__(self, other):
        return self._binary(operator.le, other)

    def __eq__(self, other):
        return self._binary(operator.eq, other)

    def __ne__(self, other):
        return self._binary(operator.ne, other)

    def __ge__(self, other):
        return self._binary(operator.ge, other)

    def __gt__(self, other):
        return self._binary(operator.gt, other)

    def __neg__(self):
        return Lazy(_UnaryNode(operator.neg, self.node))

    def __invert__(self):
        return Lazy(_UnaryNode(operator.invert, self.node))


def _might_mask(node):
    if isinstance(node, _WhereNode):
        return True
    if isinstance(node, _ValueNode):
        return isinstance(node.value, numpy.ma.MaskedArray)
    if isinstance(node, (_ViewNode, _ForeignViewNode)):
        return isinstance(node.source._ndarray_root, numpy.ma.MaskedArray)
    if isinstance(node, _UnaryNode):
        return _might_mask(node.operand)
    if isinstance(node, _BinaryNode):
        return _might_mask(node.left) or _might_mask(node.right)
    if isinstance(node, _NaryNode):
        return any(_might_mask(item) for item in node.operands)
    return False


# ---------------------------------------------------------------------------
# where
# ---------------------------------------------------------------------------

def where(condition, true_value=None, false_value=None):
    """Gated select: true left, false right, unknown neither.

    With only a condition, this matches ``numpy.where(condition)``.
    """
    if true_value is None and false_value is None:
        return _numpy_where(condition, true_value, false_value)
    if true_value is None or false_value is None:
        raise TypeError('where requires either one or three arguments')

    condition = _maybe_view(condition)
    true_value = _maybe_view(true_value)
    false_value = _maybe_view(false_value)
    if any(isinstance(item, (Lazy, View)) or _is_source(item) or
           _is_foreign_view(item)
           for item in (condition, true_value, false_value)):
        return Lazy(_WhereNode(condition, true_value, false_value))
    return _numpy_where(condition, true_value, false_value)


def _numpy_where(condition, true_value=None, false_value=None):
    if true_value is None and false_value is None:
        return numpy.nonzero(numpy.ma.getdata(numpy.ma.asanyarray(condition)))
    condition_array = numpy.ma.asanyarray(condition)
    if isinstance(condition_array, numpy.ma.MaskedArray):
        data = numpy.ma.getdata(condition_array).astype(bool)
        mask = numpy.ma.getmaskarray(condition_array)
        result = numpy.where(data, true_value, false_value)
        if mask.any():
            mask = numpy.broadcast_to(mask, numpy.shape(result))
            if isinstance(result, numpy.ma.MaskedArray):
                result.mask = numpy.ma.getmaskarray(result) | mask
            else:
                result = numpy.ma.masked_array(result, mask=mask)
        return result
    return numpy.where(condition, true_value, false_value)


def materialize(value, chunk_size=8000000):
    if isinstance(value, Lazy):
        return value.materialize(chunk_size=chunk_size)
    if isinstance(value, View):
        return value.materialize(chunk_size=chunk_size)
    return value


compute = materialize


__all__ = [
    'Claim', 'Claims', 'Source', 'View', 'Lazy', 'where', 'view',
    'source', 'materialize', 'compute'
]

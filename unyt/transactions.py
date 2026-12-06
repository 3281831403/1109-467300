"""
Trial-write transactions over fixed unyt storage cells.

A :class:`TrialWriteTransaction` batches several unyt operations (addition and
``modf``) into a single all-or-nothing order ("sheet"). Every destination view
fixes its unit, numeric dtype and byte location ahead of time.

Within an order a later step may read the provisional bytes written by an
earlier step through that step's own view, but the underlying storage is not
exposed to outside readers until the whole order commits. Two outputs landing
in the same step must agree on every real byte they share, otherwise the whole
order is rejected and nothing is written; when a later step explicitly rewrites
the same bytes the newer value simply supersedes the older one.

Only the individual bytes an order actually touches are staged in sparse maps,
so the backing storage is never copied wholesale.
"""

# -----------------------------------------------------------------------------
# Copyright (c) 2018, yt Development Team.
#
# Distributed under the terms of the Modified BSD License.
# The full license is in the LICENSE file, distributed with this software.
# -----------------------------------------------------------------------------

import numpy as np

from unyt.array import unyt_array
from unyt.unit_object import Unit


class TransactionConflictError(Exception):
    """Raised when two writes in one step demand different real bytes."""

    def __init__(self, location, positions, overlaps):
        self.location = location
        self.positions = tuple(sorted(set(int(p) for p in positions)))
        # exact bytes whose required values disagree
        self.conflicts = _byte_spans(self.positions)
        # geometric byte ranges shared by the disagreeing outputs
        self.overlaps = tuple(overlaps)
        super(TransactionConflictError, self).__init__()

    def __str__(self):
        spans = ", ".join("[%d, %d)" % (start, start + length)
                          for start, length in self.conflicts)
        return "conflicting byte requirements in %s at %s" % (
            self.location.name,
            spans,
        )


def _byte_spans(positions):
    """Group sorted byte offsets into contiguous (start, length) spans."""
    if not positions:
        return []
    spans = []
    start = previous = positions[0]
    for position in positions[1:]:
        if position == previous + 1:
            previous = position
            continue
        spans.append((start, previous - start + 1))
        start = previous = position
    spans.append((start, previous - start + 1))
    return spans


def _destination_overlap(first, second):
    """Return (start, length) of the shared range of two same-storage views."""
    if first.storage is not second.storage:
        return None
    start = max(first.offset, second.offset)
    end = min(first.end, second.end)
    if start >= end:
        return None
    return start, end - start


class _Storage(object):
    """A named, writable byte buffer indexed by absolute byte offset."""

    def __init__(self, name, buffer):
        self.name = name
        self.buffer = buffer

    def __len__(self):
        return len(self.buffer)


class _Destination(object):
    """A fixed view onto a storage location: unit, dtype and position."""

    def __init__(self, storage, offset, unit, dtype):
        self.storage = storage
        self.offset = int(offset)
        self.unit = unit if isinstance(unit, Unit) else Unit(unit)
        self.dtype = np.dtype(dtype)

    @property
    def end(self):
        return self.offset + self.dtype.itemsize

    def encode(self, value):
        """Serialize a unyt value into this view's unit and dtype."""
        if not isinstance(value, unyt_array):
            value = unyt_array(value, self.unit)
        scalar = value.in_units(self.unit).to_value()
        return np.asarray(scalar, dtype=self.dtype).tobytes()

    def read_provisional(self, staged):
        """Read this view, preferring staged bytes over the backing store."""
        raw = self._gather(staged)
        return np.frombuffer(raw, dtype=self.dtype, count=1)[0]

    def read_quantity(self, staged):
        return unyt_array(self.read_provisional(staged), self.unit)

    def _gather(self, staged):
        staged_bytes = staged.get(self.storage, {})
        backing = self.storage.buffer
        return bytes(
            staged_bytes.get(position, backing[position])
            for position in range(self.offset, self.end)
        )


class TrialWriteTransaction(object):
    """
    Buffer unyt writes and apply them atomically.

    Parameters
    ----------
    storages : iterable of _Storage
        Every backing buffer the order is allowed to touch.
    """

    def __init__(self, storages):
        self.storages = tuple(storages)
        self._storage_set = set(id(storage) for storage in self.storages)
        self._steps = []
        self._committed = False

    def add_step(self, step):
        if self._committed:
            raise RuntimeError("cannot add a step to a committed order")
        for destination in step.writes:
            if id(destination.storage) not in self._storage_set:
                raise ValueError(
                    "destination storage %r is not part of this order"
                    % destination.storage.name
                )
        self._steps.append(step)
        return self

    def run(self):
        """Plan every step, returning the sparse staged bytes per storage.

        Raises TransactionConflictError on a same-step byte disagreement.
        The backing storage is never modified on either path.
        """
        staged = {storage: {} for storage in self.storages}
        for step in self._steps:
            writes = step.plan(staged)
            self._check_step(writes)
            self._merge_step(writes, staged)
        return staged

    def commit(self):
        """Validate the order and publish it to the backing storage."""
        if self._committed:
            raise RuntimeError("this order has already been committed")
        staged = self.run()
        for storage, bytemap in staged.items():
            for position, value in bytemap.items():
                storage.buffer[position] = value
        self._committed = True
        return self

    def is_valid(self):
        """Return True when the order commits without a byte conflict."""
        try:
            self.run()
        except TransactionConflictError:
            return False
        return True

    @staticmethod
    def _check_step(writes):
        # key (storage, position) -> (byte value, destination that wrote it)
        seen = {}
        conflicts = {}
        for write in writes:
            destination = write.destination
            storage = destination.storage
            for index, value in enumerate(write.bytes):
                position = destination.offset + index
                key = (storage, position)
                if key in seen and seen[key][0] != value:
                    record = conflicts.setdefault(
                        storage, {"positions": [], "overlaps": []}
                    )
                    record["positions"].append(position)
                    other = seen[key][1]
                    span = _destination_overlap(destination, other)
                    if span is not None and span not in record["overlaps"]:
                        record["overlaps"].append(span)
                else:
                    seen[key] = (value, destination)
        if conflicts:
            storage, record = next(iter(conflicts.items()))
            raise TransactionConflictError(
                storage, record["positions"], sorted(record["overlaps"])
            )

    @staticmethod
    def _merge_step(writes, staged):
        for write in writes:
            bytemap = staged[write.destination.storage]
            for index, value in enumerate(write.bytes):
                bytemap[write.destination.offset + index] = value


class _Write(object):
    def __init__(self, destination, raw_bytes):
        self.destination = destination
        self.bytes = raw_bytes


class _Step(object):
    writes = ()

    def plan(self, staged):
        raise NotImplementedError


class AddStep(_Step):
    """Add an operand to the provisional value read through a source view."""

    def __init__(self, source, operand, destination):
        self.source = source
        self.operand = operand
        self.destination = destination
        self.writes = (destination,)

    def plan(self, staged):
        current = self.source.read_quantity(staged)
        result = current + self.operand
        return [_Write(self.destination, self.destination.encode(result))]


class ModfStep(_Step):
    """Split one cell into fractional and integer parts, each its own output."""

    def __init__(self, source, fractional, integral):
        self.source = source
        self.fractional = fractional
        self.integral = integral
        self.writes = (fractional, integral)

    def plan(self, staged):
        current = self.source.read_quantity(staged)
        fraction, integer = np.modf(current)
        return [
            _Write(self.fractional, self.fractional.encode(fraction)),
            _Write(self.integral, self.integral.encode(integer)),
        ]


def array_storage(array, name=None):
    """Build a little-endian byte storage sharing memory with an ndarray."""
    flat = np.ascontiguousarray(array).reshape(-1)
    byte_view = flat.view(np.uint8).reshape(-1)
    if name is None:
        name = getattr(array, "name", None) or "array"
    return _Storage(name, byte_view)


def byte_storage(raw, name="bytes"):
    """Build a writable storage around an explicit byte buffer."""
    if isinstance(raw, (bytes, bytearray, memoryview)):
        buffer = bytearray(raw)
    else:
        buffer = bytearray(np.asarray(raw, dtype=np.uint8).tobytes())
    return _Storage(name, np.frombuffer(buffer, dtype=np.uint8))


def cell_view(storage, index, unit, dtype="<f8"):
    """A destination for element ``index`` of a homogeneous array storage."""
    itemsize = np.dtype(dtype).itemsize
    return _Destination(storage, int(index) * itemsize, unit, dtype)


def offset_view(storage, offset, unit, dtype):
    """A destination placed at an explicit byte offset."""
    return _Destination(storage, offset, unit, dtype)

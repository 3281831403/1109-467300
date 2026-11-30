# Copyright (c) 2016, Science and Technology Facilities Council
# This software is distributed under a BSD licence. See LICENSE.txt.
"""
periodic_query
--------------

Module which provides a query interface for a partially measured periodic
unit cell stored in an MRC file.

An MRC data block normally holds a complete, regularly sampled grid. This
module covers the case where only a small block of physical grid points has
actually been measured. The full unit cell is defined by its confirmed grid
counts along each axis, while the measured block sits at a known physical
start location inside that cell.

Only the measured data is held in the MRC file; the full unit-cell volume is
never materialised. Values for any physical grid point in the cell are
resolved by combining:

* the measured block values, wrapped back into the unit cell according to the
  real axis grid counts, and
* a set of approved integer-lattice symmetry operations which state which
  grid points are equivalent. Any grid point reachable from another by
  applying the approved operations any number of times belongs to the same
  equivalence class.

A grid point with no measured support remains unmeasured: no value is guessed.
If distinct measured values are equivalent to the same grid point, the point
is reported as contradictory and every original measurement is retained as
evidence.

Classes:
    :class:`LatticeOperation`: An integer-lattice symmetry operation.
    :class:`Measurement`: A single original measured value.
    :class:`GridPoint`: The result of querying one physical grid point.
    :class:`PeriodicGridQuery`: The query interface for a partially measured
        unit cell.

"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any, Union

import numpy as np

from .mrcobject import MrcObject

# Evidence states reported for a queried grid point.
UNMEASURED = "unmeasured"
MEASURED = "measured"
CONTRADICTORY = "contradictory"

GridIndex = Sequence[int]
"""An integer grid index, given in physical grid (x, y, z) coordinates."""

OperationInput = Union["LatticeOperation", tuple[Any, Any]]
"""A symmetry operation, or a ``(matrix, shift)`` tuple defining one."""


class LatticeOperation:
    """An integer-lattice symmetry operation.

    The operation maps a grid point ``p`` (an integer index along each axis)
    to ``matrix @ p + shift``. Both the matrix and the shift contain only
    integers, so the operation always maps grid points onto grid points.
    Fractional or non-integer operations cannot be expressed on the integer
    grid and are rejected.

    Args:
        matrix: The linear part of the operation, as an array-like of
            integers with shape ``(ndim, ndim)``.
        shift: The translation part of the operation, as an array-like of
            integers with shape ``(ndim,)``. The default is no translation.

    Raises:
        ValueError: If the matrix is not square, the dimensions do not match,
            or any value is not an integer.
    """

    def __init__(self, matrix: Any, shift: Any = None) -> None:
        """Initialise a lattice operation from an integer matrix and shift."""
        self._matrix = self._coerce_matrix(matrix)
        self._shift = self._coerce_shift(shift, self._matrix.shape[0])

    @staticmethod
    def _coerce_matrix(matrix: Any) -> np.ndarray:
        array = np.asarray(matrix)
        if array.ndim == 0 or (array.ndim == 1 and array.size == 1):
            # Allow a scalar or one-element value for a 1D grid.
            array = array.reshape(1, 1)
        if array.ndim != 2 or array.shape[0] != array.shape[1]:
            raise ValueError(
                f"Operation matrix must be square and 2D; got shape {array.shape}"
            )
        if not np.issubdtype(array.dtype, np.integer):
            raise ValueError("Operation matrix must contain only integers")
        return array.astype(np.int64, copy=True)

    @staticmethod
    def _coerce_shift(shift: Any, ndim: int) -> np.ndarray:
        if shift is None:
            return np.zeros(ndim, dtype=np.int64)
        array = np.asarray(shift)
        if ndim == 1 and array.ndim == 0:
            array = array.reshape(1)
        if array.shape != (ndim,):
            raise ValueError(
                f"Operation shift must have shape ({ndim},); got shape {array.shape}"
            )
        if not np.issubdtype(array.dtype, np.integer):
            raise ValueError("Operation shift must contain only integers")
        return array.astype(np.int64, copy=True)

    @property
    def matrix(self) -> np.ndarray:
        """The linear part of the operation, as an integer array."""
        return self._matrix

    @property
    def shift(self) -> np.ndarray:
        """The translation part of the operation, as an integer array."""
        return self._shift

    @property
    def ndim(self) -> int:
        """The number of grid dimensions this operation acts on."""
        return int(self._matrix.shape[0])

    def apply(self, point: GridIndex) -> tuple[int, ...]:
        """Apply the operation to a grid point.

        Args:
            point: The grid point to transform, as a sequence of integers.

        Returns:
            The transformed grid point, as a tuple of integers.

        Raises:
            ValueError: If the point has the wrong number of dimensions or
                contains non-integer coordinates.
        """
        index = self.as_index(point, self.ndim)
        result = self._matrix @ index + self._shift
        return tuple(int(value) for value in result)

    def compose(self, other: LatticeOperation) -> LatticeOperation:
        """Return the operation equivalent to applying ``other`` then ``self``.

        Args:
            other: The operation to apply first.

        Returns:
            A new :class:`LatticeOperation` representing the composition.

        Raises:
            ValueError: If the operations act on different numbers of
                dimensions.
        """
        if other.ndim != self.ndim:
            raise ValueError(
                f"Cannot compose operations on {other.ndim} and {self.ndim} dimensions"
            )
        matrix = self._matrix @ other.matrix
        shift = self._matrix @ other.shift + self._shift
        return LatticeOperation(matrix, shift)

    @staticmethod
    def as_index(point: GridIndex, ndim: int) -> np.ndarray:
        """Validate and convert a grid point to an integer numpy array."""
        array = np.asarray(point)
        if array.shape != (ndim,):
            raise ValueError(
                f"Grid point must have {ndim} dimensions; got shape {array.shape}"
            )
        if not np.issubdtype(array.dtype, np.integer):
            raise ValueError("Grid point coordinates must be integers")
        return array.astype(np.int64, copy=False)

    def __eq__(self, other: object) -> bool:
        """Check whether this operation has the same matrix and shift."""
        if not isinstance(other, LatticeOperation):
            return NotImplemented
        return (
            self.ndim == other.ndim
            and np.array_equal(self._matrix, other._matrix)
            and np.array_equal(self._shift, other._shift)
        )

    def __hash__(self) -> int:
        """Return a hash consistent with :meth:`__eq__`."""
        return hash((self._matrix.tobytes(), self._shift.tobytes()))

    def __repr__(self) -> str:
        """Return a string representation of the operation."""
        return f"LatticeOperation({self._matrix.tolist()}, {self._shift.tolist()})"


@dataclass(frozen=True)
class Measurement:
    """A single original measured value.

    Each measurement records the physical grid point where a value was
    measured, the measured value itself and where it was read from inside the
    measured data block. Repeated or corrected reports of the same physical
    grid point are kept as separate measurements rather than overwritten.

    Attributes:
        physical_index: The physical grid point that was measured.
        value: The measured value.
        block_index: The corresponding position inside the measured data
            block, given in data-array (z, y, x) order. This is :data:`None`
            for a measurement reported separately from the data block.
        measurement_id: A unique identifier for this original measurement.
        source: Where the measurement came from. Every recorded measurement
            is an original observation; values derived through symmetry are
            never stored as measurements.
    """

    physical_index: tuple[int, ...]
    value: Any
    block_index: tuple[int, ...] | None
    measurement_id: int
    source: str = "mrc data block"


@dataclass(frozen=True)
class GridPoint:
    """The result of querying a physical grid point.

    Attributes:
        index: The queried physical grid point, wrapped into the unit cell.
        status: One of :data:`UNMEASURED`, :data:`MEASURED` or
            :data:`CONTRADICTORY`.
        value: The resolved value, or :data:`None` if the point is
            unmeasured or contradictory.
        evidence: The original :class:`Measurement` objects supporting the
            point. Each distinct original measurement appears once, even if
            it reaches the point through several symmetry paths.
    """

    index: tuple[int, ...]
    status: str
    value: Any
    evidence: tuple[Measurement, ...] = field(default_factory=tuple)

    @property
    def is_measured(self) -> bool:
        """:data:`True` if the point has exactly one consistent measured value."""
        return self.status == MEASURED

    @property
    def is_contradictory(self) -> bool:
        """:data:`True` if distinct measured values map to this grid point."""
        return self.status == CONTRADICTORY

    @property
    def is_unmeasured(self) -> bool:
        """:data:`True` if there is no measured support for this grid point."""
        return self.status == UNMEASURED


class PeriodicGridQuery:
    """A query interface for a partially measured periodic unit cell.

    The measured data is the data array of an :class:`~mrcfile.mrcobject.MrcObject`
    (typically an opened :class:`~mrcfile.mrcfile.MrcFile`). Only this measured
    block is stored; the complete unit-cell volume is never built. The block
    occupies a contiguous range of physical grid points starting at
    ``origin`` and extending along each axis for the corresponding size of
    the data array.

    Grid counts define the full periodic unit cell along each axis. Queries
    may use any integer coordinates: points outside the cell are wrapped back
    into it using the real axis grid counts, so points across a cell boundary
    are checked against the same in-cell grid point.

    Symmetry operations are integer-lattice operations, applied any number of
    times in any order. Two grid points are in the same equivalence class if
    one can be reached from the other through the approved operations on the
    periodic grid. Because every operation image is wrapped back into the
    cell, crossing a cell boundary is handled automatically.

    Args:
        mrc: The MRC object holding the measured data block.
        grid_counts: The number of grid points in the full unit cell along
            each axis, given in physical (x, y, z) order. If :data:`None`,
            the measured block is assumed to span the whole cell.
        origin: The physical grid index of the first point of the measured
            block, in (x, y, z) order. The default is the origin of the cell.
        operations: Approved integer-lattice symmetry operations. Each item
            may be a :class:`LatticeOperation` or a ``(matrix, shift)``
            tuple. The default is no additional operations.
        mask: An optional boolean array with the same shape as the data
            block. Only positions where the mask is true are treated as
            measured; other positions inside the block window do not provide
            evidence. If :data:`None`, every position in the block is
            measured.
        measurements: Additional original measurements supplied separately
            from the data block. Each item is a ``(physical_index, value)``
            pair. These are recorded as genuine original observations; use
            :meth:`report_measurement` to add further reports later.

    Raises:
        ValueError: If any argument is inconsistent with the data array or
            dimensions.
    """

    def __init__(  # noqa: PLR0913
        self,
        mrc: MrcObject,
        grid_counts: Sequence[int] | None = None,
        origin: GridIndex | None = None,
        operations: Iterable[OperationInput] | None = None,
        *,
        mask: np.ndarray | None = None,
        measurements: Iterable[tuple[GridIndex, Any]] | None = None,
    ) -> None:
        """Initialise a periodic grid query.

        See the class docstring for details of the arguments and the
        exceptions that can be raised.
        """
        if mrc.data is None:
            raise ValueError(
                "Cannot create a periodic query from an MRC object without a data array"
            )
        self._mrc = mrc
        self._data = np.asarray(mrc.data)
        self._block_shape_xyz = tuple(int(size) for size in self._data.shape[::-1])
        self._ndim = len(self._block_shape_xyz)

        self._grid_counts = self._check_grid_counts(grid_counts)
        self._origin = self._check_origin(origin)
        self._operations = self._check_operations(operations)
        self._mask = self._check_mask(mask)

        self._measurements: list[Measurement] = []
        self._next_id = 0
        self._collect_measurements()
        for physical_index, value in measurements or ():
            self.report_measurement(
                physical_index, value, source="reported measurement"
            )
        self._parent: list[int] | None = None
        self._root_measurements: dict[int, list[Measurement]] | None = None

    def _check_mask(self, mask: np.ndarray | None) -> np.ndarray | None:
        if mask is None:
            return None
        mask_array = np.asarray(mask)
        if mask_array.shape != self._data.shape:
            raise ValueError(
                f"mask shape {mask_array.shape} does not match data shape"
                f" {self._data.shape}"
            )
        return mask_array.astype(bool, copy=True)

    def _check_grid_counts(self, grid_counts: Sequence[int] | None) -> tuple[int, ...]:
        if grid_counts is None:
            return self._block_shape_xyz
        counts = tuple(int(count) for count in grid_counts)
        if len(counts) != self._ndim:
            raise ValueError(
                f"grid_counts must have {self._ndim} dimensions to match the data;"
                f" got {len(counts)}"
            )
        for axis, (count, block_size) in enumerate(zip(counts, self._block_shape_xyz)):
            if count <= 0:
                raise ValueError("grid_counts must all be positive")
            if block_size > count:
                raise ValueError(
                    f"Measured block has {block_size} points along axis {axis} but the"
                    f" unit cell only has {count}"
                )
        return counts

    def _check_origin(self, origin: GridIndex | None) -> tuple[int, ...]:
        if origin is None:
            return tuple(0 for _ in range(self._ndim))
        start = tuple(int(value) for value in origin)
        if len(start) != self._ndim:
            raise ValueError(
                f"origin must have {self._ndim} dimensions to match the data; got"
                f" {len(start)}"
            )
        return start

    def _check_operations(
        self, operations: Iterable[OperationInput] | None
    ) -> tuple[LatticeOperation, ...]:
        if operations is None:
            return ()
        checked: list[LatticeOperation] = []
        for operation in operations:
            if isinstance(operation, LatticeOperation):
                lattice_operation = operation
            else:
                matrix, shift = operation
                lattice_operation = LatticeOperation(matrix, shift)
            if lattice_operation.ndim != self._ndim:
                raise ValueError(
                    f"All operations must act on {self._ndim} dimensions; found one"
                    f" acting on {lattice_operation.ndim}"
                )
            checked.append(lattice_operation)
        return tuple(checked)

    def _collect_measurements(self) -> None:
        for block_index in np.ndindex(self._data.shape):
            if self._mask is not None and not self._mask[block_index]:
                continue
            physical_index = tuple(
                start + offset for start, offset in zip(self._origin, block_index[::-1])
            )
            self._add_measurement(
                physical_index=physical_index,
                value=self._data[block_index],
                block_index=tuple(int(value) for value in block_index),
                source="mrc data block",
            )

    def _add_measurement(
        self,
        physical_index: tuple[int, ...],
        value: Any,
        block_index: tuple[int, ...] | None,
        source: str,
    ) -> Measurement:
        index = LatticeOperation.as_index(physical_index, self._ndim)
        measurement = Measurement(
            physical_index=tuple(int(coordinate) for coordinate in index),
            value=value,
            block_index=block_index,
            measurement_id=self._next_id,
            source=source,
        )
        self._next_id += 1
        self._measurements.append(measurement)
        return measurement

    def report_measurement(
        self,
        physical_index: GridIndex,
        value: Any,
        *,
        source: str = "reported measurement",
    ) -> Measurement:
        """Record a further original measurement without overwriting anything.

        Every recorded measurement is treated as a genuine original
        observation. Reporting a different value at an equivalent physical
        grid point does not replace the earlier value: both are retained and
        the affected grid points become contradictory. Reporting the same
        value at the same point adds a separate observation but never counts
        a symmetry-derived point as new evidence.

        Args:
            physical_index: The physical grid point that was measured, in
                (x, y, z) order. Any integer coordinates are accepted.
            value: The measured value.
            source: A short label recording where the measurement came from.

        Returns:
            The newly recorded :class:`Measurement`.
        """
        measurement = self._add_measurement(
            physical_index=tuple(int(v) for v in physical_index),
            value=value,
            block_index=None,
            source=source,
        )
        self._invalidate_equivalence()
        return measurement

    def _invalidate_equivalence(self) -> None:
        self._parent = None
        self._root_measurements = None

    @property
    def mrc(self) -> MrcObject:
        """The MRC object that supplies the measured data block."""
        return self._mrc

    @property
    def data(self) -> np.ndarray:
        """The measured data block, as held in the MRC object."""
        return self._data

    @property
    def ndim(self) -> int:
        """The number of grid dimensions."""
        return self._ndim

    @property
    def grid_counts(self) -> tuple[int, ...]:
        """The full unit-cell grid counts, in physical (x, y, z) order."""
        return self._grid_counts

    @property
    def origin(self) -> tuple[int, ...]:
        """The physical start index of the measured block, in (x, y, z) order."""
        return self._origin

    @property
    def operations(self) -> tuple[LatticeOperation, ...]:
        """The approved symmetry operations."""
        return self._operations

    @property
    def mask(self) -> np.ndarray | None:
        """The mask of measured positions in the data block, or :data:`None`."""
        return None if self._mask is None else self._mask.copy()

    @property
    def measurements(self) -> tuple[Measurement, ...]:
        """All original measurements taken from the measured data block."""
        return tuple(self._measurements)

    def wrap(self, point: GridIndex) -> tuple[int, ...]:
        """Wrap a physical grid point back into the unit cell.

        Wrapping uses the real axis grid counts, so any integer coordinates
        are accepted, including points across cell boundaries.

        Args:
            point: The physical grid point to wrap.

        Returns:
            The equivalent grid point inside the unit cell, as a tuple.

        Raises:
            ValueError: If the point has the wrong number of dimensions or
                contains non-integer coordinates.
        """
        index = LatticeOperation.as_index(point, self._ndim)
        return tuple(
            int(coordinate % count)
            for coordinate, count in zip(index, self._grid_counts)
        )

    def _strides(self) -> tuple[int, ...]:
        strides: list[int] = []
        stride = 1
        for count in reversed(self._grid_counts):
            strides.append(stride)
            stride *= count
        return tuple(reversed(strides))

    def _flatten(self, point: tuple[int, ...], strides: tuple[int, ...]) -> int:
        return sum(coordinate * stride for coordinate, stride in zip(point, strides))

    def _unflatten(self, flat: int, strides: tuple[int, ...]) -> tuple[int, ...]:
        point: list[int] = []
        remainder = flat
        for stride in strides:
            point.append(remainder // stride)
            remainder %= stride
        return tuple(point)

    def _build_equivalence(
        self,
    ) -> tuple[list[int], dict[int, list[Measurement]]]:
        # Union-find over every in-cell grid point. Each approved operation is
        # applied to every point and the image is wrapped into the cell, so
        # repeated applications and cell-boundary crossings both reduce to
        # connected components on this finite grid.
        number_of_points = int(np.prod(self._grid_counts))
        parent = list(range(number_of_points))

        def find(member: int) -> int:
            while parent[member] != member:
                parent[member] = parent[parent[member]]
                member = parent[member]
            return member

        def union(first: int, second: int) -> None:
            first_root = find(first)
            second_root = find(second)
            if first_root != second_root:
                parent[second_root] = first_root

        strides = self._strides()
        for point in np.ndindex(*self._grid_counts):
            member = self._flatten(point, strides)
            for operation in self._operations:
                mapped = self.wrap(operation.apply(point))
                union(member, self._flatten(mapped, strides))

        root_measurements: dict[int, list[Measurement]] = {}
        for measurement in self._measurements:
            wrapped = self.wrap(measurement.physical_index)
            root = find(self._flatten(wrapped, strides))
            root_measurements.setdefault(root, []).append(measurement)

        return parent, root_measurements

    def _ensure_equivalence(
        self,
    ) -> tuple[list[int], dict[int, list[Measurement]]]:
        if self._parent is None or self._root_measurements is None:
            self._parent, self._root_measurements = self._build_equivalence()
        return self._parent, self._root_measurements

    def _root_of(self, point: tuple[int, ...]) -> int:
        parent, _ = self._ensure_equivalence()
        strides = self._strides()
        member = self._flatten(point, strides)
        while parent[member] != member:
            parent[member] = parent[parent[member]]
            member = parent[member]
        return member

    def equivalence_class(self, point: GridIndex) -> tuple[tuple[int, ...], ...]:
        """Return every in-cell grid point equivalent to the given point.

        The queried point is wrapped into the cell first. The result includes
        the wrapped point itself and every point reachable from it through any
        number of approved operations on the periodic grid.

        Args:
            point: The physical grid point to query.

        Returns:
            A sorted tuple of the equivalent grid points, all inside the unit
            cell.
        """
        target_root = self._root_of(self.wrap(point))
        return tuple(
            sorted(
                candidate
                for candidate in np.ndindex(*self._grid_counts)
                if self._root_of(candidate) == target_root
            )
        )

    def query(self, point: GridIndex) -> GridPoint:
        """Query the resolved state of a physical grid point.

        The point is wrapped into the unit cell, then resolved against every
        original measurement in its equivalence class. Grid points without
        measured support are reported as unmeasured and no value is guessed.
        Where distinct measured values reach the same point, every original
        measurement is retained as evidence and the point is contradictory.

        Args:
            point: The physical grid point to query. Any integer coordinates
                are accepted.

        Returns:
            A :class:`GridPoint` describing the status, value and evidence.
        """
        wrapped = self.wrap(point)
        _, root_measurements = self._ensure_equivalence()
        evidence = tuple(root_measurements.get(self._root_of(wrapped), ()))
        return self._build_result(wrapped, evidence)

    def query_many(self, points: Iterable[GridIndex]) -> tuple[GridPoint, ...]:
        """Query several physical grid points.

        Args:
            points: The physical grid points to query.

        Returns:
            A tuple with one :class:`GridPoint` per input point, in order.
        """
        return tuple(self.query(point) for point in points)

    @staticmethod
    def _distinct_values(evidence: Sequence[Measurement]) -> list[Any]:
        distinct: list[Any] = []
        for measurement in evidence:
            value = np.asarray(measurement.value)
            if not any(np.array_equal(value, np.asarray(other)) for other in distinct):
                distinct.append(value)
        return distinct

    def _build_result(
        self, index: tuple[int, ...], evidence: Sequence[Measurement]
    ) -> GridPoint:
        if not evidence:
            return GridPoint(index, UNMEASURED, None, ())
        if len(self._distinct_values(evidence)) > 1:
            return GridPoint(index, CONTRADICTORY, None, tuple(evidence))
        return GridPoint(index, MEASURED, evidence[0].value, tuple(evidence))

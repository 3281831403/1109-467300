# Copyright (c) 2013-2023, Freja Nordsiek
# All rights reserved.
#
# Redistribution and use in source and binary forms, with or without
# modification, are permitted provided that the following conditions are
# met:
#
# 1. Redistributions of source code must retain the above copyright
# notice, this list of conditions and the following disclaimer.
#
# 2. Redistributions in binary form must reproduce the above copyright
# notice, this list of conditions and the following disclaimer in the
# documentation and/or other materials provided with the distribution.
#
# THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS
# "AS IS" AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT
# LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR
# A PARTICULAR PURPOSE ARE DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT
# HOLDER OR CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL,
# SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT
# LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE,
# DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY
# THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT
# (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
# OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.

"""Reading HDF5 region references as ticket selections.

A region reference points at a dataset and at a selection inside that
dataset. Reading it the same way as an ordinary object reference would
hand back the whole target, which loses both the selected values and
where they came from. The classes in this module keep that information
together:

* :py:class:`RegionSelection` is one ticket. It holds the selected
  values, the original physical coordinates (in the stored column, row
  order), and the logical row, column coordinates used on handover.
* :py:class:`RegionTickets` is the sequence of tickets read from one
  HDF5 Reference dataset. Invalid references and valid selections with
  no points can be queried separately.
* :py:class:`PendingCell` records a logical cell whose approval was
  revoked, together with the physical location it came from.

Only numeric two dimensional targets are interpreted as tickets. Other
region references are reported as unsupported instead of being
dereferenced to their whole target. Ordinary object references are not
affected and keep the package's usual read behaviour.

"""

import collections.abc
import dataclasses
import itertools
from typing import (
    Any,
    Dict,
    Iterable,
    Iterator,
    List,
    Mapping,
    Optional,
    Sequence,
    Tuple,
)

import h5py
import numpy as np

__all__ = [
    "PendingCell",
    "RegionSelection",
    "RegionTickets",
    "TicketIssue",
    "ValueEntry",
    "apply_revocations",
    "as_tickets",
]

#: Status of a value that was actually selected and handed over.
DELIVERED = "delivered"

#: Status of a cell whose approval was revoked.
PENDING = "pending"

#: Reason recorded on a :py:class:`PendingCell`.
REVOKED = "approval_revoked"

#: Reasons an HDF5 Reference cannot be turned into a ticket.
INVALID_NULL = "null_reference"
INVALID_MISSING = "missing_target"
INVALID_UNSUPPORTED = "unsupported_target"
INVALID_UNREADABLE = "unreadable_reference"


@dataclasses.dataclass(frozen=True)
class PendingCell:
    """A revoked logical cell and the physical cell it came from.

    Parameters
    ----------
    ticket : int
        Ticket number the cell belongs to.
    logical : tuple of two int
        Logical ``(row, column)`` coordinates.
    physical : tuple of two int
        Physical ``(column, row)`` coordinates in storage order.
    status : str, optional
        Cell status. The default is ``'pending'``.
    reason : str, optional
        Why the cell is pending. The default is
        ``'approval_revoked'``.
    target_path : str or None, optional
        Path of the numerical two dimensional base map the cell was
        selected from.

    Attributes
    ----------
    logical_coordinates : tuple of two int
        Alias of `logical`.
    physical_coordinates : tuple of two int
        Alias of `physical`.

    """

    ticket: int
    logical: Tuple[int, int]
    physical: Tuple[int, int]
    status: str = PENDING
    reason: str = REVOKED
    target_path: Optional[str] = None

    @property
    def logical_coordinates(self: "PendingCell") -> Tuple[int, int]:
        """tuple of two int: Logical ``(row, column)`` coordinates."""
        return self.logical

    @property
    def physical_coordinates(self: "PendingCell") -> Tuple[int, int]:
        """tuple of two int: Physical ``(column, row)`` coordinates."""
        return self.physical

    def to_dict(self: "PendingCell") -> Dict[str, Any]:
        """Convert the pending cell to a plain ``dict``."""
        return {
            "ticket": self.ticket,
            "status": self.status,
            "reason": self.reason,
            "logical": self.logical,
            "physical": self.physical,
            "target_path": self.target_path,
        }


@dataclasses.dataclass(frozen=True)
class ValueEntry:
    """One handed over value and its provenance.

    Parameters
    ----------
    ticket : int
        Ticket number.
    value : any
        The value handed over, or ``None`` for a pending cell.
    logical : tuple of two int
        Logical ``(row, column)`` coordinates.
    physical : tuple of two int
        Physical ``(column, row)`` coordinates.
    status : str
        Either ``'delivered'`` or ``'pending'``.
    pending : PendingCell or None, optional
        The pending record if the cell is pending, otherwise ``None``.

    """

    ticket: int
    value: Any
    logical: Tuple[int, int]
    physical: Tuple[int, int]
    status: str = DELIVERED
    pending: Optional[PendingCell] = None

    def to_dict(self: "ValueEntry") -> Dict[str, Any]:
        """Convert the entry to a plain ``dict``."""
        return {
            "ticket": self.ticket,
            "value": self.value,
            "status": self.status,
            "logical": self.logical,
            "physical": self.physical,
            "pending": None if self.pending is None else self.pending.to_dict(),
        }


@dataclasses.dataclass(frozen=True)
class TicketIssue:
    """A ticket that could not be read, or that selected no points.

    Parameters
    ----------
    ticket : int
        Ticket number.
    reason : str
        Short machine readable reason.
    target_path : str or None, optional
        Path of the target if it could be determined.
    detail : str or None, optional
        Human readable detail.

    """

    ticket: int
    reason: str
    target_path: Optional[str] = None
    detail: Optional[str] = None

    def to_dict(self: "TicketIssue") -> Dict[str, Any]:
        """Convert the issue to a plain ``dict``."""
        return {
            "ticket": self.ticket,
            "reason": self.reason,
            "target_path": self.target_path,
            "detail": self.detail,
        }


def _as_int_pair(value: Any) -> Tuple[int, int]:
    pair = tuple(value)
    if len(pair) != 2:
        raise ValueError("A logical coordinate must have two elements.")
    return (int(pair[0]), int(pair[1]))


def _parse_cells(cells: Sequence[Any]) -> List[Tuple[int, int]]:
    # Accept revoke(row, column), revoke((row, column)), and
    # revoke([(row, column), ...]) alike.
    if len(cells) == 2 and all(isinstance(x, (int, np.integer)) for x in cells):
        return [(int(cells[0]), int(cells[1]))]
    if len(cells) == 1:
        only = cells[0]
        if isinstance(only, (int, np.integer)):
            raise ValueError("A logical coordinate needs a row and a column.")
        try:
            first = tuple(only)
        except TypeError:
            raise ValueError("A logical coordinate needs a row and a column.")
        if len(first) == 2 and all(isinstance(x, (int, np.integer)) for x in first):
            return [(int(first[0]), int(first[1]))]
        return [_as_int_pair(x) for x in first]
    raise ValueError("Expected a row and column, or an iterable of them.")


def _read_selected_values(
    target: h5py.Dataset,
    space: h5py.h5s.SpaceID,
    npoints: int,
) -> np.ndarray:
    # Read exactly the selected points. The memory dataspace is only
    # one dimensional and has the number of selected points as its
    # extent, so the whole target dataset is not requested.
    memspace = h5py.h5s.create_simple((npoints,))
    values = np.empty((npoints,), dtype=target.dtype)
    target.id.read(memspace, space, values)
    return values


def _selection_coordinates(
    space: h5py.h5s.SpaceID,
    ndim: int,
) -> np.ndarray:
    # Point selections keep the order they were registered in. For
    # hyperslab selections, HDF5 iterates in increasing coordinate
    # order, so the blocks are expanded and sorted lexicographically.
    select_type = space.get_select_type()
    if select_type == h5py.h5s.SEL_POINTS:
        points = space.get_select_elem_pointlist()
        return np.asarray(points, dtype=np.int64).reshape((-1, ndim))
    if select_type == h5py.h5s.SEL_NONE:
        return np.empty((0, ndim), dtype=np.int64)
    if select_type == h5py.h5s.SEL_ALL:
        shape = tuple(space.get_simple_extent_dims())
        grid = np.indices(shape).reshape((ndim, -1)).T
        return np.asarray(grid, dtype=np.int64)

    blocks = np.asarray(space.get_select_hyper_blocklist(), dtype=np.int64)
    coordinates: List[Tuple[int, ...]] = []
    for block in blocks.reshape((-1, 2, ndim)):
        starts = [int(x) for x in block[0]]
        stops = [int(x) for x in block[1]]
        coordinates.extend(
            itertools.product(
                *(range(start, stop + 1) for start, stop in zip(starts, stops)),
            ),
        )
    if not coordinates:
        return np.empty((0, ndim), dtype=np.int64)
    coordinates_array = np.asarray(coordinates, dtype=np.int64)
    # Sort with dimension 0 as the primary key so that the order
    # matches HDF5's selection iteration order.
    order = np.lexsort(tuple(coordinates_array[:, d] for d in reversed(range(ndim))))
    return coordinates_array[order]


def _regular_storage_shape(
    coordinates: np.ndarray,
) -> Optional[Tuple[int, ...]]:
    # Determine whether a hyperslab selection covers the complete
    # Cartesian product of its per dimension coordinate sets. If it
    # does, the flat values can be put back into the selection's
    # natural storage shape.
    if coordinates.size == 0:
        return None
    ndim = coordinates.shape[1]
    uniques = [np.unique(coordinates[:, d]) for d in range(ndim)]
    count = int(np.prod([len(x) for x in uniques]))
    if count != len(coordinates):
        return None
    expected = np.asarray(
        list(itertools.product(*uniques)),
        dtype=np.int64,
    ).reshape((-1, ndim))
    if expected.shape != coordinates.shape:
        return None
    if not np.array_equal(expected, coordinates):
        return None
    return tuple(len(x) for x in uniques)


class RegionSelection:
    """The selection of one ticket.

    Parameters
    ----------
    ticket : int
        Ticket number inside the Reference dataset.
    target_path : str or None
        Path of the selected numerical two dimensional base map.
    values : numpy.ndarray or None
        Selected values. A regular two dimensional selection is in
        logical ``(row, column)`` orientation. A point selection is a
        one dimensional array in its original point order. ``None`` is
        used for an invalid reference.
    physical_coordinates : numpy.ndarray or None
        Original coordinates in physical storage order
        ``(column, row)``. Its shape matches `values` followed by a
        length two axis.
    logical_coordinates : numpy.ndarray or None
        Coordinates in logical handover order ``(row, column)``. Its
        shape matches `values` followed by a length two axis.
    storage_values : numpy.ndarray or None, optional
        The selected values in physical storage orientation. This
        differs from `values` only for regular two dimensional
        selections.
    valid : bool, optional
        Whether the reference could be interpreted.
    error : str or None, optional
        Reason the reference is invalid.
    pending : tuple of PendingCell, optional
        Cells whose approval was revoked.
    detail : str or None, optional
        Human readable detail for an invalid reference.

    Attributes
    ----------
    empty : bool
        Whether the reference is valid and selected no points.
    logical_rows, logical_columns
        Per value logical row and column indices.
    physical_columns, physical_rows
        Per value physical column and row indices.
    entries : list of ValueEntry
        Every value with its provenance in storage/value order.
    provenance : list of ValueEntry
        Alias of `entries`.
    pending_cells : tuple of PendingCell
        Alias of `pending`.

    """

    def __init__(
        self: "RegionSelection",
        ticket: int,
        target_path: Optional[str],
        values: Optional[np.ndarray],
        physical_coordinates: Optional[np.ndarray],
        logical_coordinates: Optional[np.ndarray],
        storage_values: Optional[np.ndarray] = None,
        valid: bool = True,
        error: Optional[str] = None,
        pending: Tuple[PendingCell, ...] = (),
        detail: Optional[str] = None,
    ) -> None:
        self.ticket = int(ticket)
        self.target_path = target_path
        self.values = values
        self.physical_coordinates = physical_coordinates
        self.logical_coordinates = logical_coordinates
        self.storage_values = storage_values
        self.valid = bool(valid)
        self.error = error
        self.pending = tuple(pending)
        self.detail = detail

    def __repr__(self: "RegionSelection") -> str:
        if not self.valid:
            return (
                f"RegionSelection(ticket={self.ticket}, valid=False, "
                f"error={self.error!r})"
            )
        shape = None if self.values is None else self.values.shape
        return (
            f"RegionSelection(ticket={self.ticket}, "
            f"target_path={self.target_path!r}, shape={shape}, "
            f"pending={len(self.pending)})"
        )

    def __bool__(self: "RegionSelection") -> bool:
        return self.valid

    @property
    def empty(self: "RegionSelection") -> bool:
        """bool: Whether this is a valid selection with no points."""
        return self.valid and self.values is not None and self.values.size == 0

    @property
    def status(self: "RegionSelection") -> str:
        """str: ``'delivered'``, ``'pending'``, ``'empty'``, or ``'invalid'``."""
        if not self.valid:
            return "invalid"
        if self.empty:
            return "empty"
        if any(entry.status == PENDING for entry in self.entries):
            return PENDING
        return DELIVERED

    @property
    def delivered(self: "RegionSelection") -> bool:
        """bool: Whether the selection is valid and has delivered values."""
        return self.status == DELIVERED

    @property
    def count(self: "RegionSelection") -> int:
        """int: Number of selected points."""
        if self.values is None:
            return 0
        return int(self.values.size)

    @property
    def pending_cells(self: "RegionSelection") -> Tuple[PendingCell, ...]:
        """tuple of PendingCell: The revoked cells."""
        return self.pending

    @property
    def delivered_values(self: "RegionSelection") -> Optional[np.ndarray]:
        """numpy.ndarray or None: Alias of `values`."""
        return self.values

    @property
    def pending_values(self: "RegionSelection") -> List[Any]:
        """list: The revoked values, which are all ``None``."""
        return [None for _ in self.pending]

    @property
    def logical_rows(self: "RegionSelection") -> Optional[np.ndarray]:
        """numpy.ndarray or None: Logical row index for every value."""
        if self.logical_coordinates is None:
            return None
        return self.logical_coordinates[..., 0]

    @property
    def logical_columns(self: "RegionSelection") -> Optional[np.ndarray]:
        """numpy.ndarray or None: Logical column index for every value."""
        if self.logical_coordinates is None:
            return None
        return self.logical_coordinates[..., 1]

    @property
    def physical_columns(self: "RegionSelection") -> Optional[np.ndarray]:
        """numpy.ndarray or None: Physical column for every value."""
        if self.physical_coordinates is None:
            return None
        return self.physical_coordinates[..., 0]

    @property
    def physical_rows(self: "RegionSelection") -> Optional[np.ndarray]:
        """numpy.ndarray or None: Physical row for every value."""
        if self.physical_coordinates is None:
            return None
        return self.physical_coordinates[..., 1]

    @property
    def coordinates(self: "RegionSelection") -> Optional[np.ndarray]:
        """numpy.ndarray or None: Alias of `logical_coordinates`."""
        return self.logical_coordinates

    @property
    def storage_coordinates(self: "RegionSelection") -> Optional[np.ndarray]:
        """numpy.ndarray or None: Alias of `physical_coordinates`."""
        return self.physical_coordinates

    @property
    def selected_values(self: "RegionSelection") -> Optional[np.ndarray]:
        """numpy.ndarray or None: Alias of `values`."""
        return self.values

    @property
    def selection_values(self: "RegionSelection") -> Optional[np.ndarray]:
        """numpy.ndarray or None: Alias of `values`."""
        return self.values

    @property
    def selection(self: "RegionSelection") -> Optional[np.ndarray]:
        """numpy.ndarray or None: Alias of `values`."""
        return self.values

    @property
    def rows(self: "RegionSelection") -> Optional[np.ndarray]:
        """numpy.ndarray or None: Alias of `logical_rows`."""
        return self.logical_rows

    @property
    def columns(self: "RegionSelection") -> Optional[np.ndarray]:
        """numpy.ndarray or None: Alias of `logical_columns`."""
        return self.logical_columns

    @property
    def origin(self: "RegionSelection") -> Optional[np.ndarray]:
        """numpy.ndarray or None: Alias of `physical_coordinates`."""
        return self.physical_coordinates

    @property
    def physical(self: "RegionSelection") -> Optional[np.ndarray]:
        """numpy.ndarray or None: Alias of `physical_coordinates`."""
        return self.physical_coordinates

    @property
    def logical(self: "RegionSelection") -> Optional[np.ndarray]:
        """numpy.ndarray or None: Alias of `logical_coordinates`."""
        return self.logical_coordinates

    def __getitem__(self: "RegionSelection", key: Any) -> Any:
        """Get a named field, so selections can be used like a dict."""
        fields = {
            "ticket": self.ticket,
            "target_path": self.target_path,
            "valid": self.valid,
            "error": self.error,
            "empty": self.empty,
            "values": self.values,
            "selected_values": self.values,
            "selection": self.values,
            "physical_coordinates": self.physical_coordinates,
            "storage_coordinates": self.physical_coordinates,
            "physical": self.physical_coordinates,
            "origin": self.physical_coordinates,
            "logical_coordinates": self.logical_coordinates,
            "coordinates": self.logical_coordinates,
            "logical": self.logical_coordinates,
            "logical_rows": self.logical_rows,
            "logical_columns": self.logical_columns,
            "physical_columns": self.physical_columns,
            "physical_rows": self.physical_rows,
            "pending": self.pending,
            "pending_cells": self.pending,
            "entries": self.entries,
            "provenance": self.entries,
            "status": self.status,
            "delivered": self.delivered,
            "count": self.count,
        }
        if key in fields:
            return fields[key]
        raise KeyError(key)

    def get(self: "RegionSelection", key: Any, default: Any = None) -> Any:
        """Get a named field, or `default` if it isn't present."""
        try:
            return self[key]
        except KeyError:
            return default

    def keys(self: "RegionSelection") -> List[str]:
        """list of str: The named fields available on a selection."""
        return [
            "ticket",
            "target_path",
            "valid",
            "error",
            "empty",
            "values",
            "physical_coordinates",
            "logical_coordinates",
            "pending",
            "entries",
        ]

    @property
    def entries(self: "RegionSelection") -> List[ValueEntry]:
        """list of ValueEntry: All values with their provenance."""
        if not self.valid or self.values is None:
            return []
        pending_by_cell = {
            (cell.logical, cell.physical): cell for cell in self.pending
        }
        result: List[ValueEntry] = []
        for index in np.ndindex(self.values.shape):
            value = self.values[index]
            logical = tuple(int(x) for x in self.logical_coordinates[index])
            physical = tuple(int(x) for x in self.physical_coordinates[index])
            cell = pending_by_cell.get((logical, physical))
            is_pending = cell is not None or value is None
            if cell is None and is_pending:
                cell = PendingCell(
                    ticket=self.ticket,
                    logical=logical,
                    physical=physical,
                    target_path=self.target_path,
                )
            result.append(
                ValueEntry(
                    ticket=self.ticket,
                    value=None if is_pending else value,
                    logical=logical,
                    physical=physical,
                    status=PENDING if is_pending else DELIVERED,
                    pending=cell,
                ),
            )
        return result

    @property
    def provenance(self: "RegionSelection") -> List[ValueEntry]:
        """list of ValueEntry: Alias of `entries`."""
        return self.entries

    @property
    def cells(self: "RegionSelection") -> List[ValueEntry]:
        """list of ValueEntry: Alias of `entries`."""
        return self.entries

    def revoke(
        self: "RegionSelection",
        row: Any,
        column: Optional[int] = None,
    ) -> "RegionSelection":
        """Revoke the approval of one or more logical cells.

        The remaining values keep their original arrangement. Revoked
        positions become ``None`` in `values` and their physical
        provenance is kept in `pending`.

        Parameters
        ----------
        row : int or iterable
            Logical row, a ``(row, column)`` pair, or an iterable of
            such pairs.
        column : int, optional
            Logical column when `row` is just the row number.

        Returns
        -------
        selection : RegionSelection
            A new selection with the requested cells pending. This
            object is not modified.

        Raises
        ------
        ValueError
            If a coordinate is malformed.
        KeyError
            If the ticket does not contain one of the logical cells.

        """
        if not self.valid or self.values is None:
            raise ValueError(f"Ticket {self.ticket} is not a valid selection.")
        if column is not None:
            cells = [(int(row), int(column))]
        else:
            cells = _parse_cells((row,))

        new_values = np.array(self.values, dtype=object, copy=True)
        pending = list(self.pending)
        already_pending = {
            (cell.logical, cell.physical) for cell in self.pending
        }
        for cell_row, cell_column in cells:
            mask = (self.logical_coordinates[..., 0] == cell_row) & (
                self.logical_coordinates[..., 1] == cell_column
            )
            if not np.any(mask):
                raise KeyError(
                    f"Ticket {self.ticket} does not select logical cell "
                    f"({cell_row}, {cell_column}).",
                )
            for index in zip(*np.nonzero(mask)):
                physical = tuple(
                    int(x) for x in self.physical_coordinates[index]
                )
                # Every matching position loses its value, including
                # repeated selections of the same physical cell. Only
                # the pending record itself is kept unique.
                new_values[index] = None
                if ((cell_row, cell_column), physical) in already_pending:
                    continue
                pending_cell = PendingCell(
                    ticket=self.ticket,
                    logical=(cell_row, cell_column),
                    physical=physical,
                    target_path=self.target_path,
                )
                pending.append(pending_cell)
                already_pending.add(((cell_row, cell_column), physical))

        new_storage: Optional[np.ndarray]
        if (
            new_values.ndim == 2
            and self.storage_values is not None
            and self.storage_values.shape == new_values.T.shape
        ):
            new_storage = new_values.T
        else:
            new_storage = new_values

        return RegionSelection(
            ticket=self.ticket,
            target_path=self.target_path,
            values=new_values,
            physical_coordinates=self.physical_coordinates,
            logical_coordinates=self.logical_coordinates,
            storage_values=new_storage,
            valid=True,
            pending=tuple(pending),
        )

    def to_dict(self: "RegionSelection") -> Dict[str, Any]:
        """Convert the selection to a plain ``dict``."""
        return {
            "ticket": self.ticket,
            "target_path": self.target_path,
            "valid": self.valid,
            "error": self.error,
            "empty": self.empty,
            "values": None if self.values is None else self.values.tolist(),
            "physical_coordinates": (
                None
                if self.physical_coordinates is None
                else self.physical_coordinates.tolist()
            ),
            "logical_coordinates": (
                None
                if self.logical_coordinates is None
                else self.logical_coordinates.tolist()
            ),
            "pending": [cell.to_dict() for cell in self.pending],
            "entries": [entry.to_dict() for entry in self.entries],
        }


def _invalid_selection(
    ticket: int,
    reason: str,
    target_path: Optional[str] = None,
    detail: Optional[str] = None,
) -> RegionSelection:
    return RegionSelection(
        ticket=ticket,
        target_path=target_path,
        values=None,
        physical_coordinates=None,
        logical_coordinates=None,
        valid=False,
        error=reason,
        detail=detail,
    )


def _selection_from_reference(
    file: h5py.File,
    reference: h5py.Reference,
    ticket: int,
) -> RegionSelection:
    try:
        present = bool(reference)
    except (TypeError, ValueError):
        present = False
    if not present:
        return _invalid_selection(ticket, INVALID_NULL)

    try:
        target_path = h5py.h5r.get_name(reference, file.id)
    except (ValueError, TypeError):
        target_path = None
    if isinstance(target_path, bytes):
        target_path = target_path.decode(errors="replace")
    if target_path is None:
        return _invalid_selection(ticket, INVALID_MISSING)

    try:
        target_id = h5py.h5r.dereference(reference, file.id)
        target = h5py.Dataset(target_id)
    except (ValueError, TypeError):
        return _invalid_selection(ticket, INVALID_MISSING, target_path)

    if target.ndim != 2 or not np.issubdtype(target.dtype, np.number):
        return _invalid_selection(
            ticket,
            INVALID_UNSUPPORTED,
            target_path,
            "Only numeric two dimensional base maps are supported.",
        )

    try:
        space = h5py.h5r.get_region(reference, file.id)
        npoints = int(space.get_select_npoints())
        coordinates = _selection_coordinates(space, target.ndim)
    except (ValueError, TypeError, RuntimeError) as exc:
        return _invalid_selection(ticket, INVALID_UNREADABLE, target_path, str(exc))

    if npoints == 0:
        empty_values = np.empty((0,), dtype=target.dtype)
        empty_coordinates = np.empty((0, 2), dtype=np.int64)
        return RegionSelection(
            ticket=ticket,
            target_path=target_path,
            values=empty_values,
            physical_coordinates=empty_coordinates,
            logical_coordinates=empty_coordinates.copy(),
            storage_values=empty_values,
            valid=True,
        )

    try:
        flat_values = _read_selected_values(target, space, npoints)
    except (ValueError, TypeError, RuntimeError) as exc:
        return _invalid_selection(ticket, INVALID_UNREADABLE, target_path, str(exc))

    if coordinates.shape != (npoints, target.ndim):
        return _invalid_selection(
            ticket,
            INVALID_UNREADABLE,
            target_path,
            "Selected coordinates do not match the selected point count.",
        )

    is_point_selection = (
        space.get_select_type() == h5py.h5s.SEL_POINTS
    )
    storage_shape = None
    if not is_point_selection:
        storage_shape = _regular_storage_shape(coordinates)

    if storage_shape is None:
        values = flat_values
        physical = coordinates
        logical = coordinates[..., ::-1]
        storage_values = flat_values
    else:
        storage_values = flat_values.reshape(storage_shape)
        values = storage_values.T
        physical = coordinates.reshape(storage_shape + (target.ndim,))
        # The stored axis order is (column, row); the handover order is
        # (row, column), so the axes are swapped together with the
        # coordinates.
        physical = np.transpose(physical, (1, 0, 2))
        logical = physical[..., ::-1]

    return RegionSelection(
        ticket=ticket,
        target_path=target_path,
        values=values,
        physical_coordinates=physical,
        logical_coordinates=logical,
        storage_values=storage_values,
        valid=True,
    )


class RegionTickets(collections.abc.Sequence):
    """The tickets read from one HDF5 Reference dataset.

    Tickets are numbered in C order over the Reference dataset. An
    invalid ticket still occupies its number, so indexing never shifts;
    it is available from `invalid` as well. A valid ticket whose
    selection has no points is available from `empty`.

    Parameters
    ----------
    tickets : iterable of RegionSelection
        The tickets in number order.
    dataset_path : str or None, optional
        Path of the Reference dataset.
    shape : tuple of int or None, optional
        Shape of the Reference dataset.

    Attributes
    ----------
    invalid : list of TicketIssue
        Tickets whose references are null, dangling, or point at
        something other than a numeric two dimensional dataset.
    empty : list of int
        Valid tickets whose selections contain no points.
    empty_tickets : list of int
        Alias of `empty`.
    invalid_tickets : list of TicketIssue
        Alias of `invalid`.

    """

    def __init__(
        self: "RegionTickets",
        tickets: Iterable[RegionSelection],
        dataset_path: Optional[str] = None,
        shape: Optional[Tuple[int, ...]] = None,
    ) -> None:
        self._tickets: List[RegionSelection] = list(tickets)
        self.dataset_path = dataset_path
        self.shape = None if shape is None else tuple(shape)

    def __repr__(self: "RegionTickets") -> str:
        return (
            f"RegionTickets(dataset_path={self.dataset_path!r}, "
            f"count={len(self._tickets)}, invalid={len(self.invalid)}, "
            f"empty={len(self.empty)})"
        )

    def __len__(self: "RegionTickets") -> int:
        return len(self._tickets)

    def __iter__(self: "RegionTickets") -> Iterator[RegionSelection]:
        return iter(self._tickets)

    def __getitem__(self: "RegionTickets", index: Any) -> Any:
        if isinstance(index, slice):
            return RegionTickets(
                self._tickets[index],
                dataset_path=self.dataset_path,
                shape=None,
            )
        if isinstance(index, tuple):
            if self.shape is None:
                raise IndexError("This ticket collection has no shape.")
            flat_index = int(np.ravel_multi_index(index, self.shape))
            return self._tickets[flat_index]
        if isinstance(index, (int, np.integer)):
            return self._tickets[int(index)]
        raise TypeError("Ticket indices must be integers or index tuples.")

    @property
    def tickets(self: "RegionTickets") -> List[RegionSelection]:
        """list of RegionSelection: The tickets in number order."""
        return list(self._tickets)

    @property
    def invalid(self: "RegionTickets") -> List[TicketIssue]:
        """list of TicketIssue: Invalid references."""
        return [
            TicketIssue(
                ticket=selection.ticket,
                reason=selection.error or INVALID_UNREADABLE,
                target_path=selection.target_path,
                detail=selection.detail,
            )
            for selection in self._tickets
            if not selection.valid
        ]

    @property
    def invalid_tickets(self: "RegionTickets") -> List[TicketIssue]:
        """list of TicketIssue: Alias of `invalid`."""
        return self.invalid

    @property
    def delivered(self: "RegionTickets") -> List[int]:
        """list of int: Valid tickets with at least one value."""
        return [
            selection.ticket
            for selection in self._tickets
            if selection.valid and not selection.empty
        ]

    @property
    def delivered_tickets(self: "RegionTickets") -> List[int]:
        """list of int: Alias of `delivered`."""
        return self.delivered

    @property
    def empty(self: "RegionTickets") -> List[int]:
        """list of int: Valid tickets that selected no points."""
        return [selection.ticket for selection in self._tickets if selection.empty]

    @property
    def empty_tickets(self: "RegionTickets") -> List[int]:
        """list of int: Alias of `empty`."""
        return self.empty

    @property
    def rows(self: "RegionTickets") -> List[int]:
        """list of int: Ticket numbers with delivered values."""
        return self.delivered

    @property
    def values(self: "RegionTickets") -> List[Any]:
        """list: Every ticket's `values` in ticket order.

        Invalid tickets contribute ``None``, and empty tickets
        contribute an empty array.
        """
        return self.all_values

    @property
    def selected_values(self: "RegionTickets") -> List[Any]:
        """list: Alias of `values`."""
        return self.all_values

    @property
    def logical_coordinates(self: "RegionTickets") -> List[Any]:
        """list: Every ticket's logical coordinates in ticket order."""
        return self.all_logical_coordinates

    @property
    def coordinates(self: "RegionTickets") -> List[Any]:
        """list: Alias of `logical_coordinates`."""
        return self.all_logical_coordinates

    @property
    def physical_coordinates(self: "RegionTickets") -> List[Any]:
        """list: Every ticket's physical coordinates in ticket order."""
        return self.all_physical_coordinates

    @property
    def storage_coordinates(self: "RegionTickets") -> List[Any]:
        """list: Alias of `physical_coordinates`."""
        return self.all_physical_coordinates

    @property
    def pending(self: "RegionTickets") -> List[PendingCell]:
        """list of PendingCell: Every revoked cell, in ticket order."""
        return [
            cell for selection in self._tickets for cell in selection.pending
        ]

    @property
    def all_entries(self: "RegionTickets") -> Dict[int, List[ValueEntry]]:
        """dict: Ticket number to its value entries."""
        return {
            selection.ticket: selection.entries for selection in self._tickets
        }

    @property
    def all_provenance(self: "RegionTickets") -> Dict[int, List[ValueEntry]]:
        """dict: Alias of `all_entries`."""
        return self.all_entries

    @property
    def by_ticket(self: "RegionTickets") -> Dict[int, RegionSelection]:
        """dict: Ticket number to its selection."""
        return {selection.ticket: selection for selection in self._tickets}

    @property
    def all_values(self: "RegionTickets") -> List[Any]:
        """list: Every ticket's `values` in ticket order.

        Invalid tickets contribute ``None``, and empty tickets
        contribute an empty array.
        """
        return [
            None if selection.values is None else selection.values
            for selection in self._tickets
        ]

    @property
    def all_logical_coordinates(self: "RegionTickets") -> List[Any]:
        """list: Every ticket's logical coordinates in ticket order."""
        return [
            None if selection.logical_coordinates is None
            else selection.logical_coordinates
            for selection in self._tickets
        ]

    @property
    def all_physical_coordinates(self: "RegionTickets") -> List[Any]:
        """list: Every ticket's physical coordinates in ticket order."""
        return [
            None if selection.physical_coordinates is None
            else selection.physical_coordinates
            for selection in self._tickets
        ]

    def ticket(self: "RegionTickets", ticket: int) -> RegionSelection:
        """Get one ticket by number.

        Parameters
        ----------
        ticket : int
            Ticket number. Negative numbers count from the end.

        Returns
        -------
        selection : RegionSelection
            The ticket.

        Raises
        ------
        IndexError
            If there is no ticket with that number.

        """
        ticket = int(ticket)
        if ticket < 0:
            ticket += len(self._tickets)
        if not 0 <= ticket < len(self._tickets):
            raise IndexError(f"No ticket with number {ticket}.")
        return self._tickets[ticket]

    def open(self: "RegionTickets", ticket: int) -> RegionSelection:
        """Alias of `ticket`.

        Parameters
        ----------
        ticket : int
            Ticket number.

        Returns
        -------
        selection : RegionSelection
            The ticket.

        """
        return self.ticket(ticket)

    def cell(self: "RegionTickets", ticket: int, row: int, column: int) -> ValueEntry:
        """Look up one logical cell of a ticket.

        Parameters
        ----------
        ticket : int
            Ticket number.
        row : int
            Logical row.
        column : int
            Logical column.

        Returns
        -------
        entry : ValueEntry
            The value and its provenance.

        Raises
        ------
        KeyError
            If the ticket does not contain the logical cell.

        """
        for entry in self.ticket(ticket).entries:
            if entry.logical == (int(row), int(column)):
                return entry
        raise KeyError(
            f"Ticket {ticket} does not contain logical cell ({row}, {column}).",
        )

    def revoke(
        self: "RegionTickets",
        ticket: int,
        *cells: Any,
    ) -> "RegionTickets":
        """Revoke logical cells of one ticket.

        Parameters
        ----------
        ticket : int
            Ticket number.
        *cells
            Either ``row, column``, a ``(row, column)`` pair, or an
            iterable of pairs.

        Returns
        -------
        tickets : RegionTickets
            A new collection. This object is not modified.

        """
        ticket = int(ticket)
        if ticket < 0:
            ticket += len(self._tickets)
        if not 0 <= ticket < len(self._tickets):
            raise IndexError(f"No ticket with number {ticket}.")
        parsed = _parse_cells(cells)
        new_tickets = list(self._tickets)
        selection = new_tickets[ticket]
        for row, column in parsed:
            selection = selection.revoke(row, column)
        new_tickets[ticket] = selection
        return RegionTickets(
            new_tickets,
            dataset_path=self.dataset_path,
            shape=self.shape,
        )

    def revoke_cells(
        self: "RegionTickets",
        revocations: Mapping[int, Iterable[Tuple[int, int]]],
    ) -> "RegionTickets":
        """Revoke logical cells of several tickets.

        Parameters
        ----------
        revocations : Mapping
            Mapping of ticket numbers to iterables of logical
            ``(row, column)`` pairs.

        Returns
        -------
        tickets : RegionTickets
            A new collection. This object is not modified.

        """
        result = self
        for ticket, cells in revocations.items():
            result = result.revoke(ticket, cells)
        return result

    def provenance(
        self: "RegionTickets",
        ticket: Optional[int] = None,
    ) -> Any:
        """Get the value provenance.

        Parameters
        ----------
        ticket : int or None, optional
            Ticket number. If ``None``, a mapping of every ticket
            number to its entries is returned. The default is ``None``.

        Returns
        -------
        entries : list of ValueEntry or dict
            Every value and where it came from for the requested ticket,
            or for every ticket if `ticket` is ``None``.

        """
        if ticket is None:
            return self.all_entries
        return self.ticket(ticket).entries

    def to_dict(self: "RegionTickets") -> Dict[str, Any]:
        """Convert the collection to plain data.

        Returns
        -------
        data : dict
            The dataset path, shape, every ticket, and the separate
            invalid and empty ticket lists.

        """
        return {
            "dataset_path": self.dataset_path,
            "shape": None if self.shape is None else list(self.shape),
            "tickets": [selection.to_dict() for selection in self._tickets],
            "invalid": [issue.to_dict() for issue in self.invalid],
            "empty": list(self.empty),
            "delivered": list(self.delivered),
        }

    @classmethod
    def from_dataset(
        cls: "type[RegionTickets]",
        file: h5py.File,
        dataset: h5py.Dataset,
    ) -> "RegionTickets":
        """Read all tickets from a Reference dataset.

        Parameters
        ----------
        file : h5py.File
            The open file.
        dataset : h5py.Dataset
            Dataset holding the region references.

        Returns
        -------
        tickets : RegionTickets
            The tickets in C order.

        """
        references = dataset[...]
        references_array = np.asarray(references)
        flat = references_array.reshape(-1)
        tickets = [
            _selection_from_reference(file, reference, index)
            for index, reference in enumerate(flat)
        ]
        return cls(tickets, dataset_path=dataset.name, shape=references_array.shape)

    @classmethod
    def from_reference(
        cls: "type[RegionTickets]",
        file: h5py.File,
        reference: h5py.Reference,
        ticket: int = 0,
    ) -> "RegionTickets":
        """Read a single region reference as a collection.

        Parameters
        ----------
        file : h5py.File
            The open file.
        reference : h5py.Reference
            The region reference.
        ticket : int, optional
            Ticket number to give it. The default is ``0``.

        Returns
        -------
        tickets : RegionTickets
            A collection holding the one ticket.

        """
        return cls(
            [_selection_from_reference(file, reference, int(ticket))],
            shape=(1,),
        )


def as_tickets(data: Any) -> RegionTickets:
    """Turn a region selection or collection into a collection.

    Parameters
    ----------
    data : RegionSelection or RegionTickets or any
        The value returned by reading a region Reference dataset.

    Returns
    -------
    tickets : RegionTickets
        `data` itself if it already is a collection, or a one ticket
        collection holding `data`.

    Raises
    ------
    TypeError
        If `data` is neither a selection nor a collection.

    """
    if isinstance(data, RegionTickets):
        return data
    if isinstance(data, RegionSelection):
        return RegionTickets([data], shape=(1,))
    raise TypeError("Expected a RegionSelection or RegionTickets.")


def apply_revocations(
    data: Any,
    revocations: Optional[Mapping[int, Iterable[Tuple[int, int]]]],
) -> Any:
    """Apply ticket revocations to a read result.

    Parameters
    ----------
    data : RegionSelection or RegionTickets or any
        The value returned by reading a region Reference dataset.
    revocations : Mapping or None
        Mapping of ticket numbers to iterables of logical
        ``(row, column)`` pairs. If ``None``, `data` is returned
        unchanged.

    Returns
    -------
    data : RegionSelection or RegionTickets or any
        The result with the requested cells pending. Non region results
        are returned unchanged.

    Raises
    ------
    TypeError
        If revocations are requested for something that is not a
        region selection.

    """
    if revocations is None:
        return data
    if isinstance(data, RegionSelection):
        selection = data
        for cell in revocations.get(selection.ticket, ()):  # type: ignore[arg-type]
            selection = selection.revoke(cell)
        return selection
    if isinstance(data, RegionTickets):
        return data.revoke_cells(revocations)
    raise TypeError("Revocations require a region reference selection.")

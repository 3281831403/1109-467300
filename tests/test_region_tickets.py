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

"""Tests for reading HDF5 region references as ticket selections."""

import h5py
import numpy as np
import pytest

import hdf5storage
import hdf5storage.regions


def _base_map() -> np.ndarray:
    # Stored axes are (column, row) and the logical reading is
    # 10 * row + column.
    return np.array(
        [[10 * row + column for row in range(10)] for column in range(10)],
        dtype="int64",
    )


def _point_reference(
    base: h5py.Dataset,
    points,
) -> h5py.RegionReference:
    space = h5py.h5s.create_simple(base.shape)
    space.select_elements(np.array(points, dtype=np.uint64))
    return h5py.h5r.create(
        base.id,
        b".",
        h5py.h5r.DATASET_REGION,
        space,
    )


def _make_tickets(path, base_only=False):
    with h5py.File(path, "w") as f:
        base = f.create_dataset("base", data=_base_map())
        if base_only:
            return
        tickets = f.create_dataset("tickets", (2,), dtype=h5py.regionref_dtype)
        # Physical columns 1 and 3 crossed with physical rows 0 and 2.
        tickets[0] = base.regionref[1:4:2, 0:3:2]
        # Points taken in collection order, given as (column, row).
        tickets[1] = _point_reference(base, [(3, 2), (1, 0), (4, 1)])


@pytest.fixture
def tickets_file(tmp_path):
    path = str(tmp_path / "tickets.h5")
    _make_tickets(path)
    return path


def test_strided_ticket_values_and_logical_coordinates(tickets_file):
    tickets = hdf5storage.read_tickets("/tickets", filename=tickets_file)
    ticket = tickets[0]

    assert ticket.valid
    assert ticket.target_path == "/base"
    assert ticket.values.tolist() == [[1, 3], [21, 23]]
    # Storage order is column, row; handover order is row, column.
    assert ticket.storage_values.tolist() == [[1, 21], [3, 23]]
    assert ticket.logical_coordinates.tolist() == [
        [[0, 1], [0, 3]],
        [[2, 1], [2, 3]],
    ]
    assert ticket.physical_coordinates.tolist() == [
        [[1, 0], [3, 0]],
        [[1, 2], [3, 2]],
    ]


def test_point_ticket_keeps_collection_order(tickets_file):
    tickets = hdf5storage.read_tickets("/tickets", filename=tickets_file)
    ticket = tickets[1]

    assert ticket.valid
    assert ticket.values.tolist() == [23, 1, 14]
    assert ticket.logical_coordinates.tolist() == [[2, 3], [0, 1], [1, 4]]
    assert ticket.physical_coordinates.tolist() == [[3, 2], [1, 0], [4, 1]]


def test_shared_cells_are_not_reinterpreted(tickets_file):
    tickets = hdf5storage.read_tickets("/tickets", filename=tickets_file)
    # The cell shared by both tickets is still a point in ticket 2.
    assert tickets[1].values[0] == 23
    assert tickets[1].logical_coordinates[0].tolist() == [2, 3]


def test_default_read_returns_tickets(tickets_file):
    data = hdf5storage.read("/tickets", filename=tickets_file)

    assert isinstance(data, hdf5storage.regions.RegionTickets)
    assert len(data) == 2
    assert data[0].values.tolist() == [[1, 3], [21, 23]]


def test_revoke_leaves_pending_cell_with_physical_origin(tickets_file):
    tickets = hdf5storage.read_tickets("/tickets", filename=tickets_file)
    revoked = tickets.revoke(0, 2, 3)

    assert revoked[0].values.tolist() == [[1, 3], [21, None]]
    assert revoked[0].pending_cells == (
        hdf5storage.regions.PendingCell(
            ticket=0,
            logical=(2, 3),
            physical=(3, 2),
            target_path="/base",
        ),
    )
    assert revoked[0].pending_cells[0].status == "pending"
    assert revoked[0].pending_cells[0].reason == "approval_revoked"
    # The other ticket is untouched and its 23 still comes through.
    assert revoked[1].values.tolist() == [23, 1, 14]


def test_revocation_does_not_modify_original(tickets_file):
    tickets = hdf5storage.read_tickets("/tickets", filename=tickets_file)
    tickets.revoke(0, 2, 3)

    assert tickets[0].values.tolist() == [[1, 3], [21, 23]]
    assert tickets[0].pending_cells == ()


def test_revoke_through_read_keyword(tickets_file):
    data = hdf5storage.read("/tickets", filename=tickets_file, revoke={0: [(2, 3)]})

    assert data[0].values.tolist() == [[1, 3], [21, None]]
    assert data[1].values.tolist() == [23, 1, 14]


def test_unknown_logical_cell_is_rejected(tickets_file):
    tickets = hdf5storage.read_tickets("/tickets", filename=tickets_file)
    with pytest.raises(KeyError):
        tickets.revoke(0, 9, 9)


def test_invalid_and_empty_tickets_are_separate(tmp_path):
    path = str(tmp_path / "invalid.h5")
    with h5py.File(path, "w") as f:
        base = f.create_dataset("base", data=_base_map())
        tickets = f.create_dataset("tickets", (4,), dtype=h5py.regionref_dtype)
        tickets[0] = base.regionref[0:2, 0:2]
        # A genuine empty selection: a valid target with no points.
        empty_space = h5py.h5s.create_simple(base.shape)
        empty_space.select_none()
        tickets[1] = h5py.h5r.create(
            base.id,
            b".",
            h5py.h5r.DATASET_REGION,
            empty_space,
        )
        # Ticket 2 is left as the null reference.
        dangling_target = f.create_dataset("dangling", data=np.arange(9).reshape(3, 3))
        tickets[3] = dangling_target.regionref[0:1, 0:1]
        del f["dangling"]

    tickets = hdf5storage.read_tickets("/tickets", filename=path)

    assert [issue.ticket for issue in tickets.invalid] == [2, 3]
    assert tickets.invalid[0].reason == "null_reference"
    assert tickets.invalid[1].reason == "missing_target"
    assert tickets.empty == [1]
    assert tickets[1].empty
    assert tickets[1].values.size == 0


def test_provenance_lists_every_value(tickets_file):
    tickets = hdf5storage.read_tickets("/tickets", filename=tickets_file)
    entries = tickets.provenance(0)

    assert [(entry.value, entry.logical, entry.physical) for entry in entries] == [
        (1, (0, 1), (1, 0)),
        (3, (0, 3), (3, 0)),
        (21, (2, 1), (1, 2)),
        (23, (2, 3), (3, 2)),
    ]
    assert all(entry.status == "delivered" for entry in entries)


def test_pending_cell_provenance(tickets_file):
    tickets = hdf5storage.read_tickets("/tickets", filename=tickets_file)
    entry = tickets.revoke(0, 2, 3).cell(0, 2, 3)

    assert entry.value is None
    assert entry.status == "pending"
    assert entry.physical == (3, 2)
    assert entry.pending is not None
    assert entry.pending.target_path == "/base"


def test_only_selected_points_are_read(tmp_path, monkeypatch):
    path = str(tmp_path / "tickets.h5")
    _make_tickets(path)

    reads = []
    original = hdf5storage.regions._read_selected_values

    def tracking_read(target, space, npoints):
        reads.append(npoints)
        return original(target, space, npoints)

    monkeypatch.setattr(
        hdf5storage.regions,
        "_read_selected_values",
        tracking_read,
    )
    hdf5storage.read_tickets("/tickets", filename=path)

    # Four points for the strided ticket and three for the point ticket,
    # never the one hundred cells of the full base map.
    assert reads == [4, 3]


def test_ordinary_object_references_still_read(tmp_path):
    path = str(tmp_path / "objects.h5")
    with h5py.File(path, "w") as f:
        target = f.create_dataset("target", data=np.arange(4))
        refs = f.create_dataset("refs", (1,), dtype=h5py.ref_dtype)
        refs[0] = target.ref

    data = hdf5storage.read("/refs", filename=path)

    assert isinstance(data, np.ndarray)
    assert data.dtype == np.dtype("object")
    assert data.flat[0].tolist() == [0, 1, 2, 3]


def test_non_numeric_region_reference_is_unsupported(tmp_path):
    path = str(tmp_path / "text.h5")
    with h5py.File(path, "w") as f:
        target = f.create_dataset("target", data=np.array([b"a", b"b"]))
        refs = f.create_dataset("refs", (1,), dtype=h5py.regionref_dtype)
        refs[0] = target.regionref[0:1]

    tickets = hdf5storage.read_tickets("/refs", filename=path)

    assert not tickets[0].valid
    assert tickets[0].error == "unsupported_target"
    assert tickets.invalid_tickets[0].reason == "unsupported_target"


def test_to_dict_is_plain_data(tickets_file):
    tickets = hdf5storage.read_tickets("/tickets", filename=tickets_file)
    data = tickets[0].to_dict()

    assert data["values"] == [[1, 3], [21, 23]]
    assert data["logical_coordinates"] == [
        [[0, 1], [0, 3]],
        [[2, 1], [2, 3]],
    ]
    assert data["entries"][0]["physical"] == (1, 0)


def test_rectangular_selection_uses_logical_orientation(tmp_path):
    path = str(tmp_path / "rect.h5")
    with h5py.File(path, "w") as f:
        base = f.create_dataset("base", data=_base_map())
        tickets = f.create_dataset("tickets", (1,), dtype=h5py.regionref_dtype)
        tickets[0] = base.regionref[0:2, 1:3]

    ticket = hdf5storage.read_tickets("/tickets", filename=path)[0]

    assert ticket.storage_values.tolist() == [[10, 20], [11, 21]]
    assert ticket.values.tolist() == [[10, 11], [20, 21]]
    assert ticket.logical_coordinates.tolist() == [
        [[1, 0], [1, 1]],
        [[2, 0], [2, 1]],
    ]


def test_repeated_points_keep_every_occurrence(tmp_path):
    path = str(tmp_path / "repeat.h5")
    with h5py.File(path, "w") as f:
        base = f.create_dataset("base", data=_base_map())
        tickets = f.create_dataset("tickets", (1,), dtype=h5py.regionref_dtype)
        tickets[0] = _point_reference(base, [(1, 0), (1, 0), (2, 2)])

    ticket = hdf5storage.read_tickets("/tickets", filename=path)[0]

    assert ticket.values.tolist() == [1, 1, 22]
    assert ticket.logical_coordinates.tolist() == [[0, 1], [0, 1], [2, 2]]
    revoked = ticket.revoke(0, 1)
    # Both occurrences lose their value, but the pending record is one.
    assert revoked.values.tolist() == [None, None, 22]
    assert len(revoked.pending_cells) == 1


def test_status_values(tickets_file):
    tickets = hdf5storage.read_tickets("/tickets", filename=tickets_file)

    assert tickets[0].status == "delivered"
    assert tickets.revoke(0, 2, 3)[0].status == "pending"


def test_revoke_accepts_pair_and_iterable(tickets_file):
    tickets = hdf5storage.read_tickets("/tickets", filename=tickets_file)

    assert tickets.revoke(0, (2, 3))[0].values.tolist() == [[1, 3], [21, None]]
    assert tickets.revoke(0, [(2, 3)])[0].values.tolist() == [[1, 3], [21, None]]
    assert tickets.revoke(0, 2, 3)[0].values.tolist() == [[1, 3], [21, None]]


def test_revoked_ticket_is_still_handed_over(tickets_file):
    tickets = hdf5storage.read_tickets("/tickets", filename=tickets_file)
    revoked = tickets.revoke(0, 2, 3)

    assert revoked.delivered == [0, 1]
    entries = revoked.provenance(0)
    assert entries[-1].logical == (2, 3)
    assert entries[-1].value is None
    assert entries[-1].status == "pending"
    # The remaining values keep their original arrangement.
    assert [entry.logical for entry in entries] == [(0, 1), (0, 3), (2, 1), (2, 3)]


def test_collection_summaries(tickets_file):
    tickets = hdf5storage.read_tickets("/tickets", filename=tickets_file)

    assert [value.tolist() for value in tickets.values] == [
        [[1, 3], [21, 23]],
        [23, 1, 14],
    ]
    assert set(tickets.provenance()) == {0, 1}
    assert tickets.by_ticket[0].target_path == "/base"
    assert tickets.ticket(1).values.tolist() == [23, 1, 14]
    assert tickets.open(1).values.tolist() == [23, 1, 14]



"""
Tests for all-or-nothing trial-write transactions over unyt storage cells.




"""

# ----------------------------------------------------------------------------
# Copyright (c) 2018, yt Development Team.
#
# Distributed under the terms of the Modified BSD License.
#
# The full license is in the file COPYING.txt, distributed with this software.
# ----------------------------------------------------------------------------

import numpy as np
import pytest

from unyt import unyt_array, unyt_quantity, m, cm
from unyt.transactions import (
    AddStep,
    ModfStep,
    TrialWriteTransaction,
    TransactionConflictError,
    array_storage,
    byte_storage,
    cell_view,
    offset_view,
)


def _eight_byte_slot(value=0.0):
    raw = np.zeros(1, dtype="<f8")
    raw[0] = value
    return byte_storage(raw.tobytes(), name="slot")


def test_mixed_unit_addition_lands_in_centimetre_column():
    # 2 m plus 25 cm, written into a column whose fixed view is centimetres,
    # must hold 225 (cm) after the order commits.
    table = unyt_array([0.0], cm, dtype="<f8")
    storage = array_storage(table)
    column = cell_view(storage, 0, cm, "<f8")

    order = TrialWriteTransaction([storage])
    order.add_step(AddStep(column, unyt_quantity(2.0, m), column))
    order.add_step(AddStep(column, unyt_quantity(25.0, cm), column))
    order.commit()

    assert table.units == cm
    assert table.to_value() == pytest.approx([225.0])


def test_modf_then_addition_commits_the_whole_sheet():
    cells = unyt_array([1.25, 2.5, 0.0], m, dtype="<f8")
    storage = array_storage(cells)
    first = cell_view(storage, 0, m)
    second = cell_view(storage, 1, m)
    third = cell_view(storage, 2, m)

    order = TrialWriteTransaction([storage])
    # modf the first cell: fraction back into the first, integer into second.
    order.add_step(ModfStep(first, first, second))
    # the second step reads the provisional integer (1 m) written above.
    order.add_step(AddStep(second, unyt_quantity(2.0, m), third))
    order.commit()

    assert cells.units == m
    np.testing.assert_array_equal(cells.to_value(), [0.25, 1.0, 3.0])


def test_later_step_reads_provisional_bytes_before_commit():
    cells = unyt_array([1.25, 2.5, 0.0], m, dtype="<f8")
    storage = array_storage(cells)
    first = cell_view(storage, 0, m)
    second = cell_view(storage, 1, m)
    third = cell_view(storage, 2, m)

    order = TrialWriteTransaction([storage])
    order.add_step(ModfStep(first, first, second))
    order.add_step(AddStep(second, unyt_quantity(2.0, m), third))

    # nothing is visible to outside readers until commit, even after planning
    np.testing.assert_array_equal(cells.to_value(), [1.25, 2.5, 0.0])
    order.run()
    np.testing.assert_array_equal(cells.to_value(), [1.25, 2.5, 0.0])


def test_same_step_overlapping_outputs_reject_the_whole_order():
    slot = _eight_byte_slot(1.5)
    before = bytes(slot.buffer)
    source = offset_view(slot, 0, m, "<f8")
    fractional = offset_view(slot, 4, m, "<f4")
    integral = offset_view(slot, 0, m, "<f8")

    frac_before = fractional.read_quantity({})
    int_before = integral.read_quantity({})

    order = TrialWriteTransaction([slot])
    order.add_step(ModfStep(source, fractional, integral))

    assert not order.is_valid()
    with pytest.raises(TransactionConflictError) as excinfo:
        order.commit()

    error = excinfo.value
    # the two outputs geometrically share the [4, 8) byte range ...
    assert error.overlaps == ((4, 4),)
    # ... and byte 6 is where the f4 fraction and f8 integer actually disagree
    assert error.conflicts == [(6, 1)]

    # the backing storage is untouched on failure
    assert bytes(slot.buffer) == before

    # both read views keep their unit, dtype and content from before the order
    frac_after = fractional.read_quantity({})
    int_after = integral.read_quantity({})
    assert frac_after.dtype == frac_before.dtype == np.dtype("<f4")
    assert int_after.dtype == int_before.dtype == np.dtype("<f8")
    assert str(frac_after.units) == str(frac_before.units) == "m"
    assert str(int_after.units) == str(int_before.units) == "m"
    assert frac_after.to_value() == frac_before.to_value()
    assert int_after.to_value() == int_before.to_value()


def test_zero_outputs_can_share_the_overlapping_bytes():
    slot = _eight_byte_slot(0.0)
    source = offset_view(slot, 0, m, "<f8")
    fractional = offset_view(slot, 4, m, "<f4")
    integral = offset_view(slot, 0, m, "<f8")

    order = TrialWriteTransaction([slot])
    order.add_step(ModfStep(source, fractional, integral))
    order.commit()

    # both modf results are zero, so the shared [4, 8) bytes genuinely agree
    assert bytes(slot.buffer) == bytes(8)


def test_trailing_conflict_rolls_back_every_earlier_step():
    cells = unyt_array([1.25, 2.5, 0.0], m, dtype="<f8")
    original = cells.to_value().copy()
    storage = array_storage(cells)
    first = cell_view(storage, 0, m)
    second = cell_view(storage, 1, m)
    third = cell_view(storage, 2, m)

    order = TrialWriteTransaction([storage])
    order.add_step(ModfStep(first, first, second))
    order.add_step(AddStep(second, unyt_quantity(2.0, m), third))
    # a final conflicting step must undo the two otherwise-valid steps
    order.add_step(
        ModfStep(
            first,
            offset_view(storage, 0, m, "<f8"),
            offset_view(storage, 4, m, "<f4"),
        )
    )

    with pytest.raises(TransactionConflictError):
        order.commit()

    np.testing.assert_array_equal(cells.to_value(), original)
    assert cells.units == m


def test_later_step_rewriting_same_bytes_uses_the_new_value():
    cells = unyt_array([1.25, 2.5, 0.0], m, dtype="<f8")
    storage = array_storage(cells)
    first = cell_view(storage, 0, m)

    order = TrialWriteTransaction([storage])
    order.add_step(AddStep(first, unyt_quantity(1.0, m), first))
    order.add_step(AddStep(first, unyt_quantity(1.0, m), first))
    order.commit()

    np.testing.assert_array_equal(cells.to_value(), [3.25, 2.5, 0.0])


def test_only_used_cells_are_staged_not_the_whole_backing_store():
    cells = unyt_array([1.25, 2.5, 0.0], m, dtype="<f8")
    storage = array_storage(cells)
    first = cell_view(storage, 0, m)

    order = TrialWriteTransaction([storage])
    order.add_step(AddStep(first, unyt_quantity(1.0, m), first))
    staged = order.run()

    bytemap = staged[storage]
    # a single eight-byte cell, never a copy of the 24-byte backing array
    assert len(bytemap) == 8
    assert sorted(bytemap) == list(range(8))
    np.testing.assert_array_equal(cells.to_value(), [1.25, 2.5, 0.0])


def test_destination_view_pins_unit_and_dtype():
    table = unyt_array([0.0], cm, dtype="<f8")
    storage = array_storage(table)
    column = cell_view(storage, 0, cm, "<f8")

    order = TrialWriteTransaction([storage])
    order.add_step(AddStep(column, unyt_quantity(2.0, m), column))
    order.commit()

    # the stored raw bytes interpret as a little-endian float64 centimetre value
    raw = np.frombuffer(bytes(storage.buffer), dtype="<f8")
    assert raw[0] == pytest.approx(200.0)
    assert column.unit == cm
    assert column.dtype == np.dtype("<f8")

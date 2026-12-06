"""Tests for unyt.slice_summary: batch slice-dimension summarization."""

import pytest

from unyt import unyt_quantity
from unyt.slice_summary import SliceLedger


def build_shared_xy_ledger():
    """Two three-axis samples and one shared XY cross-section receipt.

    Both samples hold a stamped YZ section of 12 m**2 and a Z edge of
    400 cm; a single XY section of 6 m**2 has a blurred product number
    and may belong to either sample.
    """
    ledger = SliceLedger({"甲": "XYZ", "乙": "XYZ"})
    ledger.add_receipt("yz-甲", "YZ", unyt_quantity(12, "m**2"), ("甲",))
    ledger.add_receipt("z-甲", "Z", unyt_quantity(400, "cm"), ("甲",))
    ledger.add_receipt("yz-乙", "YZ", unyt_quantity(12, "m**2"), ("乙",))
    ledger.add_receipt("z-乙", "Z", unyt_quantity(400, "cm"), ("乙",))
    ledger.add_receipt("xy-shared", "XY", unyt_quantity(6, "m**2"), ("甲", "乙"))
    return ledger


def test_pending_receipt_maximizes_batch_coverage():
    summary = build_shared_xy_ledger().summarize()
    # The shared receipt is used wherever it helps: 3 + 2 axes covered.
    assert summary.covered_axis_count == 5
    # Exactly one sample can be complete in any single scheme.
    assert summary.complete_count == 1
    for scheme in summary.schemes:
        completes = [s for s in scheme.samples.values() if s.complete]
        assert len(completes) == 1
    # Which sample is complete is not decided, so neither is reported.
    assert summary.sample("甲").complete is None
    assert summary.sample("乙").complete is None
    assert summary.undecided_samples == frozenset(["甲", "乙"])
    # The pending attribution is kept on file for review.
    assert summary.pending_attributions == {"xy-shared": frozenset(["甲", "乙"])}


def test_pending_receipt_delivered_options():
    summary = build_shared_xy_ledger().summarize()
    # Depending on the scheme a sample delivers either the 24 m**3 volume
    # (6 m**2 XY section times 400 cm Z edge) or the 12 m**2 YZ section.
    for sample_id in ("甲", "乙"):
        options = summary.sample(sample_id).delivered_options
        assert len(options) == 2
        assert any(option == unyt_quantity(24, "m**3") for option in options)
        assert any(option == unyt_quantity(12, "m**2") for option in options)
        # No single delivered value can be reported yet.
        assert summary.sample(sample_id).delivered is None
        assert summary.sample(sample_id).missing_axes is None


def test_each_sample_axis_participates_once():
    ledger = build_shared_xy_ledger()
    ledger.confirm("xy-shared", "甲")
    scheme = ledger.summarize().schemes[0]
    summary = scheme.samples["甲"]
    # The delivered volume multiplies the disjoint XY and Z receipts;
    # the YZ section cannot join because Z would take part twice.
    assert summary.components == ("xy-shared", "z-甲")
    assert summary.delivered == unyt_quantity(24, "m**3")


def test_confirm_attribution_settles_batch():
    ledger = build_shared_xy_ledger()
    ledger.confirm("xy-shared", "甲")
    summary = ledger.summarize()
    assert summary.complete_samples == frozenset(["甲"])
    assert summary.incomplete_samples == frozenset(["乙"])
    assert summary.complete_count == 1
    first = summary.sample("甲")
    assert first.complete is True
    assert first.missing_axes == frozenset()
    assert first.delivered == unyt_quantity(24, "m**3")
    second = summary.sample("乙")
    assert second.complete is False
    assert second.missing_axes == frozenset(["X"])
    assert second.delivered == unyt_quantity(12, "m**2")
    # Nothing left to review once the attribution is confirmed.
    assert summary.pending_attributions == {}


def test_void_and_reopen_along_original_receipt():
    ledger = build_shared_xy_ledger()
    ledger.confirm("xy-shared", "甲")
    ledger.void("xy-shared")
    summary = ledger.summarize()
    # With the XY section withdrawn neither sample is complete.
    assert summary.complete_count == 0
    for sample_id in ("甲", "乙"):
        verdict = summary.sample(sample_id)
        assert verdict.complete is False
        assert verdict.missing_axes == frozenset(["X"])
        assert verdict.delivered == unyt_quantity(12, "m**2")
    # The old ticket can be reopened along the original receipt.
    ledger.reopen("xy-shared")
    reopened = ledger.summarize()
    assert reopened.complete_samples == frozenset(["甲"])
    assert reopened.sample("甲").delivered == unyt_quantity(24, "m**3")
    # The audit trail keeps the whole ticket history.
    actions = [event[0] for event in ledger.history]
    assert actions[-3:] == ["confirm", "void", "reopen"]


def test_same_source_zero_value_survives_single_void():
    ledger = SliceLedger({"丙": "XYZ"})
    ledger.add_receipt(
        "x-copy-1", "X", unyt_quantity(0, "m"), ("丙",), source="x-source"
    )
    ledger.add_receipt(
        "x-copy-2", "X", unyt_quantity(0, "m"), ("丙",), source="x-source"
    )
    ledger.add_receipt("y-丙", "Y", unyt_quantity(3, "m"), ("丙",))
    ledger.add_receipt("z-丙", "Z", unyt_quantity(4, "m"), ("丙",))
    # Zero is a valid actual measurement with units, not missing data.
    summary = ledger.summarize()
    assert summary.sample("丙").complete is True
    assert summary.sample("丙").delivered == unyt_quantity(0, "m**3")
    # Voiding one of two same-source copies keeps the measurement.
    ledger.void("x-copy-1")
    summary = ledger.summarize()
    verdict = summary.sample("丙")
    assert verdict.complete is True
    assert verdict.delivered is not None
    assert verdict.delivered == unyt_quantity(0, "m**3")
    # Voiding the last valid copy removes the measurement.
    ledger.void("x-copy-2")
    summary = ledger.summarize()
    assert summary.sample("丙").missing_axes == frozenset(["X"])


def test_area_is_not_reverse_derived_into_edges():
    ledger = SliceLedger({"丁": "XYZ"})
    ledger.add_receipt("xy-丁", "XY", unyt_quantity(6, "m**2"), ("丁",))
    summary = ledger.summarize()
    scheme = summary.schemes[0]
    sample = scheme.samples["丁"]
    # The stamped section covers both participating axes as a whole...
    assert sample.covered_axes == frozenset(["X", "Y"])
    assert sample.missing_axes == frozenset(["Z"])
    assert sample.delivered == unyt_quantity(6, "m**2")
    # ...but no edge length is reverse derived from the area.
    assert sample.edge_values["X"] is None
    assert sample.edge_values["Y"] is None


def test_single_axis_receipt_supplies_edge_value():
    ledger = build_shared_xy_ledger()
    ledger.confirm("xy-shared", "甲")
    scheme = ledger.summarize().schemes[0]
    edge_values = scheme.samples["甲"].edge_values
    assert edge_values["Z"] == unyt_quantity(400, "cm")
    assert edge_values["X"] is None
    assert edge_values["Y"] is None


def test_receipt_credited_to_at_most_one_sample():
    summary = build_shared_xy_ledger().summarize()
    for scheme in summary.schemes:
        owners = [
            owner
            for key, owner in scheme.attribution.items()
            if key == "xy-shared"
        ]
        assert len(owners) <= 1
        # The shared receipt can never complete both samples at once.
        assert not all(s.complete for s in scheme.samples.values())


def test_validation_errors():
    ledger = SliceLedger({"甲": "XYZ"})
    ledger.add_receipt("z-1", "Z", unyt_quantity(1, "m"), ("甲",))
    with pytest.raises(ValueError, match="duplicate receipt id"):
        ledger.add_receipt("z-1", "Z", unyt_quantity(1, "m"), ("甲",))
    with pytest.raises(ValueError, match="unknown sample"):
        ledger.add_receipt("z-2", "Z", unyt_quantity(1, "m"), ("乙",))
    with pytest.raises(ValueError, match="not required"):
        ledger.add_receipt("w-1", "W", unyt_quantity(1, "m"), ("甲",))
    with pytest.raises(TypeError, match="unyt quantity"):
        ledger.add_receipt("z-3", "Z", 1.0, ("甲",))
    with pytest.raises(ValueError, match="not a candidate"):
        ledger.confirm("z-1", "乙")
    with pytest.raises(ValueError, match="unknown receipt"):
        ledger.void("no-such-receipt")


def test_conflicting_transcriptions_rejected():
    ledger = SliceLedger({"甲": "XYZ"})
    ledger.add_receipt(
        "x-1", "X", unyt_quantity(1, "m"), ("甲",), source="x-source"
    )
    ledger.add_receipt(
        "x-2", "Y", unyt_quantity(1, "m"), ("甲",), source="x-source"
    )
    with pytest.raises(ValueError, match="conflicting transcriptions"):
        ledger.summarize()

"""Tests for ordered ImageJ ROI experiment annotations."""

from __future__ import annotations

import json

import pytest

from roifile import ImagejRoi
from roifile.experiment import (
    CORRECTION_APPLIED,
    CORRECTION_CONFLICT,
    EXPERIMENT_FIELDS,
    STATUS_BLANK,
    STATUS_OK,
    STATUS_PENDING,
    STATUS_UNEXPLAINED,
    STATUS_UNKNOWN_UNIT,
    STATUS_UNREGISTERED,
    CorrectionConflict,
    ExperimentRegister,
    InsertUnit,
    PropertyDict,
    RetractUnit,
    normalize_unit,
    parse_properties,
    parse_roi_properties,
    register_from_rois,
)


def sample_roi(name: str = "sample") -> ImagejRoi:
    """Return the ROI from the specification."""
    return ImagejRoi(
        name=name,
        props=("specimen: 001\nunit: mm\nreading: 1\nunit: um\nreading: 1\n"),
    )


def test_parse_properties_keeps_order_and_literals() -> None:
    """Occurrence numbers and literals are from the original props string."""
    props = (
        "specimen: 001\n"
        "\n"
        "unit: mm\n"
        "reading: 1\n"
        "unit: um\n"
        "reading: 1\n"
        "comment: A:B\n"
        "A note\n"
        "blank:   \n"
    )
    occurrences = parse_properties(props)
    assert [item.occurrence for item in occurrences] == [1, 2, 3, 4, 5, 6, 7, 8]
    assert [item.line for item in occurrences] == [1, 3, 4, 5, 6, 7, 8, 9]
    assert occurrences[0].value == "001"
    assert occurrences[0].text == "specimen: 001"
    assert occurrences[5].key == "comment"
    assert occurrences[5].value == "A:B"
    assert occurrences[6].key is None
    assert occurrences[6].is_comment
    assert occurrences[7].value == ""


def test_parse_properties_field_filter_does_not_renumber() -> None:
    """Filtering experiment fields retains original occurrence numbers."""
    occurrences = parse_properties(
        "custom: x\nspecimen: 001\nunit: mm\n",
        fields=EXPERIMENT_FIELDS,
    )
    assert [(item.key, item.occurrence, item.line) for item in occurrences] == [
        ("specimen", 2, 2),
        ("unit", 3, 3),
    ]


def test_properties_mapping_remains_compatible() -> None:
    """The existing properties dictionary call pattern still works."""
    roi = ImagejRoi(
        name="sample",
        props="specimen: 001\nunit: mm\nreading: 1\nunit: um\nreading: 1\n",
    )
    properties = roi.properties
    assert isinstance(properties, dict)
    assert properties["specimen"] == 1
    assert properties["unit"] == "um"
    assert properties["reading"] == 1
    assert isinstance(properties, PropertyDict)
    assert len(properties.occurrences) == 5
    assert isinstance(parse_roi_properties(roi), dict)


def test_units_apply_forward_only() -> None:
    """A unit takes effect from its own line, not previous readings."""
    roi = ImagejRoi(
        name="sample",
        props=("reading: 1\nunit: mm\nreading: 1\nspecimen: 001\n"),
    )
    register = ExperimentRegister(roi)
    first, second = register.records()
    assert first.reading == "1"
    assert first.unit is None
    assert first.status == STATUS_PENDING
    assert first.length_mm is None
    assert second.unit == "mm"
    assert second.status == STATUS_OK
    assert second.length_mm == 1.0


def test_two_units_give_two_actual_lengths() -> None:
    """Repeated unit and reading lines yield distinct actual lengths."""
    register = ExperimentRegister(sample_roi())
    records = register.records()
    assert len(records) == 2
    assert [record.reading for record in records] == ["1", "1"]
    assert [record.reading_literal for record in records] == ["1", "1"]
    assert [record.unit for record in records] == ["mm", "um"]
    assert [record.length_mm for record in records] == [1.0, 0.001]
    assert [record.unit_occurrence for record in records] == [2, 4]
    assert [record.unit_line for record in records] == [2, 4]
    assert [record.status for record in records] == [STATUS_OK, STATUS_OK]

    from decimal import Decimal

    assert records[0].length_in("um") == Decimal("1000")
    assert records[1].length_in("mm") == Decimal("0.001")
    assert records[0].decimal_length_mm == Decimal("1")
    assert records[1].decimal_length_mm == Decimal("0.001")


def test_specimen_literals_are_not_numeric_labels() -> None:
    """Specimen 001 and specimen 1 stay distinct and are never merged."""
    register = ExperimentRegister(
        [
            ImagejRoi(
                name="a",
                props="specimen: 001\nunit: mm\nreading: 1\n",
            ),
            ImagejRoi(
                name="b",
                props="specimen: 1\nunit: mm\nreading: 1\n",
            ),
        ]
    )
    groups = register.specimen_groups()
    assert set(groups) == {"001", "1"}
    assert len(groups["001"]) == 1
    assert len(groups["1"]) == 1
    assert groups["001"][0].roi == "a"
    assert groups["1"][0].roi == "b"


def test_specimen_applies_to_roi() -> None:
    """Specimen is a ROI label even when declared after readings."""
    roi = ImagejRoi(
        name="sample",
        props="unit: mm\nreading: 1\nreading: 2\nspecimen: 001\n",
    )
    register = ExperimentRegister(roi)
    records = register.records()
    assert [record.specimen for record in records] == ["001", "001"]
    assert [record.reading_occurrence for record in records] == [2, 3]


def test_blank_and_unexplained_values_are_not_data() -> None:
    """Explicitly blank and non-numeric readings get review statuses."""
    roi = ImagejRoi(
        name="sample",
        props=(
            "specimen: 001\n"
            "unit: mm\n"
            "reading:\n"
            "reading: not-a-number\n"
            "reading: 1\n"
            "unit: zz\n"
            "reading: 2\n"
        ),
    )
    register = ExperimentRegister(roi)
    blank, unexplained, good, unknown = register.records()
    assert blank.reading == ""
    assert blank.status == STATUS_BLANK
    assert blank.length_mm is None
    assert unexplained.reading == "not-a-number"
    assert unexplained.status == STATUS_UNEXPLAINED
    assert unexplained.length_mm is None
    assert good.status == STATUS_OK
    assert good.length_mm == 1.0
    assert unknown.status == STATUS_UNKNOWN_UNIT
    assert unknown.length_mm is None
    assert [row["reading"] for row in register.table()] == [
        "",
        "not-a-number",
        "1",
        "2",
    ]


def test_unregistered_reading_and_specimen() -> None:
    """Readings without specimen or without any registered field are marked."""
    register = ExperimentRegister(
        [
            ImagejRoi(name="no-specimen", props="unit: mm\nreading: 1\n"),
            ImagejRoi(name="specimen-only", props="specimen: 001\n"),
            ImagejRoi(name="empty", props="comment: nothing\n\n"),
        ]
    )
    records = register.records()
    assert records[0].status == STATUS_UNREGISTERED
    assert records[0].specimen is None
    assert records[1].status == STATUS_UNREGISTERED
    assert records[1].reading is None
    assert [record for record in records if record.roi == "empty"] == []


def test_comments_and_blank_lines_are_not_data_rows() -> None:
    """Free text and blank lines do not produce records."""
    roi = ImagejRoi(
        name="sample",
        props=("\ncomment: A:B\nplain note\n\nspecimen: 001\nunit: mm\nreading: 1\n"),
    )
    register = ExperimentRegister(roi)
    records = register.records()
    assert len(records) == 1
    assert records[0].reading_occurrence == 5
    assert records[0].reading_line == 7
    assert register.table() == [
        {
            "roi": "sample",
            "specimen": "001",
            "reading": "1",
            "unit": "mm",
            "length_mm": 1.0,
            "status": STATUS_OK,
        }
    ]


def test_correction_retract_then_insert() -> None:
    """The correction sequence in the specification resolves both readings."""
    register = ExperimentRegister(sample_roi())
    assert register.version == 0

    retract = register.apply(RetractUnit("sample", occurrence=4, line=4))
    assert retract.status == CORRECTION_APPLIED
    assert retract.version == 1
    assert register.version == 1
    first, second = register.records()
    assert first.unit == "mm"
    assert second.unit == "mm"
    assert second.unit_occurrence == 2
    assert second.unit_line == 2
    assert second.length_mm == 1.0

    insert = register.apply(InsertUnit("sample", "cm", before_reading=5, before_line=5))
    assert insert.status == CORRECTION_APPLIED
    assert insert.version == 2
    first, second = register.records()
    assert first.unit == "mm"
    assert first.length_mm == 1.0
    assert second.unit == "cm"
    assert second.length_mm == 10.0
    assert second.unit_occurrence is None
    assert second.unit_source is not None
    assert second.unit_source.inserted
    assert second.unit_source.event_id == "I2.1"

    original = register.records(version=0)
    assert [record.unit for record in original] == ["mm", "um"]
    assert [record.length_mm for record in original] == [1.0, 0.001]


def test_insert_uses_nearest_effective_unit() -> None:
    """A withdrawn declaration is skipped; a later declaration wins."""
    roi = ImagejRoi(
        name="sample",
        props=("specimen: 001\nunit: mm\nreading: 1\nunit: um\nreading: 2\n"),
    )
    register = ExperimentRegister(roi)
    register.apply(RetractUnit("sample", occurrence=4))
    register.apply(InsertUnit("sample", "cm", before_reading=5))
    first, second = register.records()
    assert first.unit == "mm"
    assert first.length_mm == 1.0
    assert second.unit == "cm"
    assert second.length_mm == 20.0


def test_retracted_declaration_conflicts() -> None:
    """A second retraction of the same original declaration conflicts."""
    register = ExperimentRegister(sample_roi())
    assert register.apply(RetractUnit("sample", occurrence=4)).ok
    conflict = register.apply(RetractUnit("sample", occurrence=4))
    assert conflict.status == CORRECTION_CONFLICT
    assert conflict.version == register.version
    assert "already retracted" in conflict.message
    assert len(register.conflicts) == 1
    first, second = register.records()
    assert first.unit == "mm"
    assert second.unit == "mm"


def test_insert_after_retracted_declaration_is_new_unit() -> None:
    """Inserted units have their own identity, not the retracted line."""
    register = ExperimentRegister(sample_roi())
    register.apply(RetractUnit("sample", occurrence=4))
    register.apply(InsertUnit("sample", "cm", before_reading=5))
    conflict = register.apply(RetractUnit("sample", occurrence=4))
    assert conflict.status == CORRECTION_CONFLICT
    first, second = register.records()
    assert first.unit == "mm"
    assert second.unit == "cm"
    assert second.unit_source is not None
    assert second.unit_source.event_id == "I2.1"


def test_strict_conflict_raises() -> None:
    """strict corrections raise without changing the version."""
    register = ExperimentRegister(sample_roi())
    register.apply(RetractUnit("sample", occurrence=4))
    with pytest.raises(CorrectionConflict):
        register.apply(RetractUnit("sample", occurrence=4), strict=True)
    assert register.version == 1


def test_correction_scoped_to_roi_name() -> None:
    """Corrections do not affect same-named fields in other ROIs."""
    rois = [
        ImagejRoi(
            name="a",
            props="specimen: 001\nunit: mm\nreading: 1\n",
        ),
        ImagejRoi(
            name="b",
            props="specimen: 1\nunit: mm\nreading: 1\n",
        ),
    ]
    register = ExperimentRegister(rois)
    register.apply(RetractUnit("a", occurrence=2))
    records = register.records()
    by_roi = {record.roi: record for record in records}
    assert by_roi["a"].unit is None
    assert by_roi["a"].status == STATUS_PENDING
    assert by_roi["b"].unit == "mm"
    assert by_roi["b"].length_mm == 1.0


def test_duplicate_roi_names_require_index() -> None:
    """Duplicate ROI names are disambiguated by roi_index."""
    rois = [
        ImagejRoi(name="same", props="specimen: 001\nunit: mm\nreading: 1\n"),
        ImagejRoi(name="same", props="specimen: 001\nunit: um\nreading: 1\n"),
    ]
    register = ExperimentRegister(rois)
    conflict = register.apply(RetractUnit("same", occurrence=2))
    assert conflict.status == CORRECTION_CONFLICT
    assert "duplicated" in conflict.message
    result = register.apply(RetractUnit("same", occurrence=2, roi_index=2))
    assert result.ok
    records = register.records()
    assert records[0].unit == "mm"
    assert records[1].unit is None


def test_invalid_corrections_conflict() -> None:
    """Wrong targets, line mismatches, and inactive anchors conflict."""
    register = ExperimentRegister(sample_roi())
    wrong_occurrence = register.apply(RetractUnit("sample", occurrence=3))
    assert wrong_occurrence.status == CORRECTION_CONFLICT
    assert "not a unit" in wrong_occurrence.message

    wrong_line = register.apply(RetractUnit("sample", occurrence=4, line=3))
    assert wrong_line.status == CORRECTION_CONFLICT
    assert "line 4" in wrong_line.message

    unknown_roi = register.apply(RetractUnit("missing", occurrence=4))
    assert unknown_roi.status == CORRECTION_CONFLICT

    prior = register.apply(InsertUnit("sample", "cm", before_reading=2))
    assert prior.status == CORRECTION_CONFLICT
    assert "not a reading" in prior.message
    assert register.version == 0


def test_accept_rechecks_at_chosen_version() -> None:
    """An explicitly accepted version governs default queries."""
    register = ExperimentRegister(sample_roi())
    register.apply(RetractUnit("sample", occurrence=4))
    register.apply(InsertUnit("sample", "cm", before_reading=5))
    assert register.accepted_version == 2
    register.accept(0)
    assert register.accepted_version == 0
    assert [record.unit for record in register.records()] == ["mm", "um"]
    assert [record.unit for record in register.records(2)] == ["mm", "cm"]
    register.accept()
    assert register.accepted_version == 2
    assert [record.unit for record in register.records()] == ["mm", "cm"]


def test_locate_by_roi_and_occurrence() -> None:
    """A reading is located by ROI name and occurrence number."""
    register = ExperimentRegister(sample_roi())
    first = register.locate("sample", 3)
    second = register.locate("sample", 5)
    assert first.reading == "1"
    assert first.unit == "mm"
    assert second.unit == "um"
    assert register.find("sample", 4) is None


def test_json_and_csv_exports(tmp_path) -> None:
    """Exports contain only experiment fields and preserve literals."""
    register = ExperimentRegister(sample_roi())
    text = register.to_json()
    data = json.loads(text)
    assert data["version"] == 0
    assert data["records"][0] == {
        "roi": "sample",
        "specimen": "001",
        "reading": "1",
        "unit": "mm",
        "length_mm": 1.0,
        "status": STATUS_OK,
    }

    path = tmp_path / "register.csv"
    register.to_csv(path)
    content = path.read_text(encoding="utf-8")
    lines = content.splitlines()
    assert lines[0] == "roi,specimen,reading,unit,length_mm"
    assert lines[1] == "sample,001,1,mm,1.0"
    assert len(lines) == 3


def test_register_from_rois_helpers() -> None:
    """The convenience constructors produce equivalent registers."""
    roi = sample_roi()
    for register in (
        ExperimentRegister(roi),
        ExperimentRegister([roi]),
        register_from_rois(roi),
        ExperimentRegister.from_rois(roi),
        ExperimentRegister.from_props(
            [("sample", roi.props)],
        ),
    ):
        assert [record.length_mm for record in register.records()] == [
            1.0,
            0.001,
        ]


def test_normalize_unit() -> None:
    """Unit spellings are normalized without changing stored literals."""
    assert normalize_unit("MM") == "mm"
    assert normalize_unit("µm") == "um"
    assert normalize_unit("  ") is None
    register = ExperimentRegister(
        ImagejRoi(name="sample", props="specimen: 001\nunit: μm\nreading: 1\n")
    )
    record = register.records()[0]
    assert record.unit == "μm"
    assert record.length_mm == 0.001


def test_blank_unit_declaration_withdraws_scope() -> None:
    """An explicit blank unit makes subsequent readings pending."""
    register = ExperimentRegister(
        ImagejRoi(
            name="sample",
            props=("specimen: 001\nunit: mm\nreading: 1\nunit:\nreading: 2\n"),
        )
    )
    first, second = register.records()
    assert first.status == STATUS_OK
    assert second.unit is None
    assert second.status == STATUS_PENDING
    assert second.length_mm is None


def test_accepted_version_survives_later_corrections() -> None:
    """Old records remain queryable after the current version advances."""
    register = ExperimentRegister(sample_roi())
    register.apply(RetractUnit("sample", occurrence=4))
    register.accept(0)
    register.apply(InsertUnit("sample", "cm", before_reading=5))
    assert register.accepted_version == 0
    assert [record.unit for record in register.records()] == ["mm", "um"]
    assert [record.unit for record in register.records(2)] == ["mm", "cm"]


def test_custom_experiment_field_names() -> None:
    """Specified experiment field names drive parsing and corrections."""
    roi = ImagejRoi(
        name="sample",
        props=("patient: 001\nscale: mm\nvalue: 1\nscale: um\nvalue: 1\n"),
    )
    register = ExperimentRegister(roi, fields=("patient", "scale", "value"))
    assert register.fields == ("patient", "scale", "value")
    assert [
        (record.specimen, record.reading, record.unit, record.length_mm)
        for record in register.records()
    ] == [
        ("001", "1", "mm", 1.0),
        ("001", "1", "um", 0.001),
    ]
    assert register.apply(RetractUnit("sample", occurrence=4)).ok
    assert register.apply(InsertUnit("sample", "cm", before_reading=5)).ok
    second = register.records()[1]
    assert second.unit == "cm"
    assert second.unit_source is not None
    assert second.unit_source.key == "scale"
    with pytest.raises(ValueError):
        ExperimentRegister(roi, fields=("patient", "scale"))

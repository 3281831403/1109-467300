"""
Tests for the ODS slicer that republishes mapped cells while rewriting
formula references onto their new coordinates.
"""

import csv
import os

import ezodf
import pytest
from ezodf.xmlns import CN

from pyexcel_ods3.slicer import (
    BlockingReferenceError,
    FragmentedRangeError,
    MappingError,
    Slicer,
    UnsupportedReferenceError,
    index_to_address,
    slice_workbook,
)

DETAIL_SHEET = "明细"
PRICE_SHEET = "单价页"
REPORT_SHEET = "报表"
NEW_PRICE_SHEET = "新单价"


def _build_source(path):
    doc = ezodf.newdoc(doctype="ods", filename=path)
    doc.backup = False
    detail = ezodf.Sheet(DETAIL_SHEET, size=(14, 9))
    price = ezodf.Sheet(PRICE_SHEET, size=(4, 4))
    doc.sheets += detail
    doc.sheets += price

    detail["C9"].set_value(10, value_type="float")
    detail["C10"].set_value(20, value_type="float")
    detail["C11"].set_value(30, value_type="float")

    price["B2"].set_value(5, value_type="float")

    formula_specs = [
        ("F10", "of:=[.C9]*单价页.$B$2", 50),
        ("F11", "of:=SUM([.C9:.C11])", 60),
        ("F12", "of:=AVERAGE([.C9:.C11])", 20),
        ("F13", 'of:=IF([.C9]>5;"C9 ok";"no")', 1),
        ("H5", "of:=[.Z99]+1", 2),
    ]
    for address, formula, cached in formula_specs:
        cell = ezodf.Cell(value=cached, value_type="float")
        cell.formula = formula
        detail[address] = cell

    doc.save()
    return path


@pytest.fixture()
def source_ods(tmp_path):
    return _build_source(str(tmp_path / "source.ods"))


def _fragmented_mapping():
    return {
        (DETAIL_SHEET, "F10"): (REPORT_SHEET, "G4"),
        (DETAIL_SHEET, "F11"): (REPORT_SHEET, "G5"),
        (DETAIL_SHEET, "F13"): (REPORT_SHEET, "G7"),
        (DETAIL_SHEET, "H5"): (REPORT_SHEET, "H8"),
        (DETAIL_SHEET, "C9"): (REPORT_SHEET, "I7"),
        (DETAIL_SHEET, "C10"): (REPORT_SHEET, "I10"),
        (DETAIL_SHEET, "C11"): (REPORT_SHEET, "J10"),
    }


def _dependencies():
    return [
        {(PRICE_SHEET, "B2"): (NEW_PRICE_SHEET, "B2")},
    ]


def test_formula_references_land_on_new_coordinates(source_ods, tmp_path):
    target = str(tmp_path / "report.ods")
    report = slice_workbook(
        source_ods,
        target,
        _fragmented_mapping(),
        extra_dependencies=_dependencies(),
        blocking_externals=[(DETAIL_SHEET, "Z99")],
        sheet_renames={PRICE_SHEET: NEW_PRICE_SHEET},
        default_sheet=DETAIL_SHEET,
    )

    doc = ezodf.opendoc(target)
    report_sheet = doc.sheets[REPORT_SHEET]

    # Relative C9 and the absolute, renamed-sheet $B$2 are both redirected.
    assert report_sheet["G4"].formula == "of:=I7*新单价.$B$2"
    # Cached display value travels with the formula cell.
    assert report_sheet["G4"].value == 50

    # Fragmented C9:C11 becomes an explicit union, all three cells included.
    sum_formula = report_sheet["G5"].formula
    assert sum_formula == "of:=SUM((I7~I10~J10))"
    assert report_sheet["G5"].value == 60

    # String literals are left untouched while real references move.
    assert report_sheet["G7"].formula == 'of:=IF(I7>5;"C9 ok";"no")'

    # Blocking external survives verbatim on the original sheet name and is
    # recorded on the receipt.
    assert report_sheet["H8"].formula == "of:=明细.Z99+1"
    assert report.blocked_rows[0]["kind"] == "blocking-external"

    # Values referenced by the rewritten formulas really sit at new slots.
    assert report_sheet["I7"].value == 10
    assert report_sheet["I10"].value == 20
    assert report_sheet["J10"].value == 30
    assert doc.sheets[NEW_PRICE_SHEET]["B2"].value == 5


def test_anchoring_intent_is_recorded_per_reference(source_ods, tmp_path):
    target = str(tmp_path / "report.ods")
    report = slice_workbook(
        source_ods,
        target,
        _fragmented_mapping(),
        extra_dependencies=_dependencies(),
        blocking_externals=[(DETAIL_SHEET, "Z99")],
        sheet_renames={PRICE_SHEET: NEW_PRICE_SHEET},
        default_sheet=DETAIL_SHEET,
    )

    g4_rows = [
        row
        for row in report.audit_rows
        if row["formula_sheet"] == DETAIL_SHEET
        and row["formula_cell"] == "F10"
    ]
    assert len(g4_rows) == 2
    by_source = {row["source_ref"]: row for row in g4_rows}
    assert by_source["C9"]["anchoring"] == "C/R"
    assert by_source["C9"]["target_ref"] == "I7"
    assert by_source["B2"]["anchoring"] == "$C/$R"
    assert by_source["B2"]["target_sheet"] == NEW_PRICE_SHEET

    union_row = next(
        row
        for row in report.audit_rows
        if row["kind"] == "fragmented-union"
    )
    assert union_row["source_ref"] == "C9:C11"
    assert union_row["target_ref"] == "I7~I10~J10"


def test_continuous_range_function_rejects_fragmentation(
    source_ods, tmp_path
):
    target = str(tmp_path / "broken.ods")
    mapping = _fragmented_mapping()
    mapping[(DETAIL_SHEET, "F12")] = (REPORT_SHEET, "G6")
    with pytest.raises(FragmentedRangeError) as excinfo:
        slice_workbook(
            source_ods,
            target,
            mapping,
            extra_dependencies=_dependencies(),
            sheet_renames={PRICE_SHEET: NEW_PRICE_SHEET},
            default_sheet=DETAIL_SHEET,
        )
    assert "AVERAGE" in str(excinfo.value)
    assert not os.path.exists(target)


def test_fragmented_range_stays_contiguous_when_mapping_aligns(
    source_ods, tmp_path
):
    target = str(tmp_path / "aligned.ods")
    mapping = {
        (DETAIL_SHEET, "F11"): (REPORT_SHEET, "G5"),
        (DETAIL_SHEET, "C9"): (REPORT_SHEET, "I9"),
        (DETAIL_SHEET, "C10"): (REPORT_SHEET, "I10"),
        (DETAIL_SHEET, "C11"): (REPORT_SHEET, "I11"),
    }
    slice_workbook(
        source_ods,
        target,
        mapping,
        default_sheet=DETAIL_SHEET,
    )
    doc = ezodf.opendoc(target)
    assert doc.sheets[REPORT_SHEET]["G5"].formula == "of:=SUM(I9:I11)"


def test_unpublished_dependency_blocks_publication(source_ods, tmp_path):
    target = str(tmp_path / "blocked.ods")
    mapping = {(DETAIL_SHEET, "F10"): (REPORT_SHEET, "G4")}
    with pytest.raises(BlockingReferenceError):
        slice_workbook(
            source_ods,
            target,
            mapping,
            default_sheet=DETAIL_SHEET,
        )


def test_duplicate_target_slot_is_rejected(source_ods):
    mapping = {
        (DETAIL_SHEET, "C9"): (REPORT_SHEET, "I7"),
        (DETAIL_SHEET, "C10"): (REPORT_SHEET, "I7"),
    }
    with pytest.raises(MappingError):
        Slicer(
            source_ods,
            mapping,
            default_sheet=DETAIL_SHEET,
        )


def test_audit_sheet_and_csv_receipt_are_written(source_ods, tmp_path):
    target = str(tmp_path / "report.ods")
    csv_path = str(tmp_path / "audit.csv")
    report = slice_workbook(
        source_ods,
        target,
        _fragmented_mapping(),
        extra_dependencies=_dependencies(),
        blocking_externals=[(DETAIL_SHEET, "Z99")],
        sheet_renames={PRICE_SHEET: NEW_PRICE_SHEET},
        default_sheet=DETAIL_SHEET,
        audit_csv_path=csv_path,
    )
    report.write_csv(csv_path)

    doc = ezodf.opendoc(target)
    audit_sheet = doc.sheets["Reference Audit"]
    header = [audit_sheet[0, col].value for col in range(9)]
    assert header == [
        "Formula Sheet",
        "Formula Cell",
        "Source Sheet",
        "Source Reference",
        "Target Sheet",
        "Target Reference",
        "Anchoring",
        "Kind",
        "Cached Value",
    ]
    kinds = {
        audit_sheet[row, 7].value for row in range(1, audit_sheet.nrows())
    }
    assert "fragmented-union" in kinds
    assert "blocking-external" in kinds
    cached = {
        audit_sheet[row, 1].value: audit_sheet[row, 8].value
        for row in range(1, audit_sheet.nrows())
        if audit_sheet[row, 1].value == "F10"
    }
    assert cached
    assert all(value == "50" for value in cached.values())

    with open(csv_path, encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    assert any(row["kind"] == "cell" for row in rows)
    assert any(row["kind"] == "blocking-external" for row in rows)
    assert len(rows) == len(report.audit_rows) + len(report.blocked_rows)


def test_styles_and_cache_travel_with_copied_cells(source_ods, tmp_path):
    source_doc = ezodf.opendoc(source_ods)
    detail = source_doc.sheets[DETAIL_SHEET]
    styles_root = source_doc.content.automatic_styles.xmlnode

    from lxml import etree

    number_style = etree.SubElement(
        styles_root, CN("number:number-style")
    )
    number_style.set(CN("style:name"), "N1")
    cell_style = etree.SubElement(styles_root, CN("style:style"))
    cell_style.set(CN("style:name"), "Cs1")
    cell_style.set(CN("style:data-style-name"), "N1")
    detail["C9"].xmlnode.set(CN("table:style-name"), "Cs1")
    # A repetition artifact must not survive into the slice.
    detail["C9"].xmlnode.set(
        CN("table:number-columns-repeated"), "3"
    )
    source_doc.save()

    target = str(tmp_path / "styled.ods")
    slice_workbook(
        source_ods,
        target,
        {(DETAIL_SHEET, "C9"): (REPORT_SHEET, "I7")},
        default_sheet=DETAIL_SHEET,
    )

    target_doc = ezodf.opendoc(target)
    cell = target_doc.sheets[REPORT_SHEET]["I7"]
    assert cell.xmlnode.get(CN("table:style-name")) == "Cs1"
    assert cell.xmlnode.get(CN("table:number-columns-repeated")) is None
    target_styles = target_doc.content.automatic_styles.xmlnode
    names = {
        node.get(CN("style:name"))
        for node in target_styles
        if node.tag in _STYLE_TAGS
    }
    assert {"Cs1", "N1"}.issubset(names)


_STYLE_TAGS = (
    CN("style:style"),
    CN("number:number-style"),
    CN("number:currency-style"),
    CN("number:percentage-style"),
    CN("number:date-style"),
    CN("number:time-style"),
    CN("number:boolean-style"),
    CN("number:text-style"),
)


def test_string_literal_with_colon_is_not_mistaken_for_range(
    source_ods, tmp_path
):
    source_doc = ezodf.opendoc(source_ods)
    detail = source_doc.sheets[DETAIL_SHEET]
    cell = ezodf.Cell(value=1, value_type="float")
    cell.formula = 'of:=IF([.C9]>5;"批:甲";"批:乙")'
    detail["F14"] = cell
    source_doc.save()

    target = str(tmp_path / "strings.ods")
    slice_workbook(
        source_ods,
        target,
        {
            (DETAIL_SHEET, "F14"): (REPORT_SHEET, "G14"),
            (DETAIL_SHEET, "C9"): (REPORT_SHEET, "I7"),
        },
        default_sheet=DETAIL_SHEET,
    )
    reopened = ezodf.opendoc(target)
    assert (
        reopened.sheets[REPORT_SHEET]["G14"].formula
        == 'of:=IF(I7>5;"批:甲";"批:乙")'
    )


def test_index_to_address_helper():
    assert index_to_address(0, 0) == "A1"
    assert index_to_address(9, 8) == "I10"


@pytest.mark.parametrize(
    "formula",
    [
        "of:=SUM([1].Sheet1.A1)",
        "of:=SUM([.A:.B])",
        "of:=SUM([.1:.2])",
        "of:=SUM(明细甲.A1:明细乙.A2)",
    ],
)
def test_unsupported_reference_forms_are_rejected(
    source_ods, tmp_path, formula
):
    source_doc = ezodf.opendoc(source_ods)
    detail = source_doc.sheets[DETAIL_SHEET]
    cell = ezodf.Cell(value=1, value_type="float")
    cell.formula = formula
    detail["F14"] = cell
    source_doc.save()

    target = str(tmp_path / "unsupported.ods")
    mapping = {(DETAIL_SHEET, "F14"): (REPORT_SHEET, "G14")}
    with pytest.raises(UnsupportedReferenceError):
        slice_workbook(
            source_ods,
            target,
            mapping,
            blocking_externals=[(DETAIL_SHEET, "A1")],
            default_sheet=DETAIL_SHEET,
        )


def test_two_detail_segments_publish_into_one_report(tmp_path):
    source = str(tmp_path / "two_segments.ods")
    doc = ezodf.newdoc(doctype="ods", filename=source)
    doc.backup = False
    seg_a = ezodf.Sheet("明细甲", size=(6, 4))
    seg_b = ezodf.Sheet("明细乙", size=(6, 4))
    doc.sheets += seg_a
    doc.sheets += seg_b
    seg_a["A1"].set_value(1, value_type="float")
    seg_a["A2"].set_value(2, value_type="float")
    seg_b["A1"].set_value(3, value_type="float")
    seg_b["A2"].set_value(4, value_type="float")
    total = ezodf.Cell(value=10, value_type="float")
    total.formula = "of:=SUM([.A1:.A2];明细乙.A1:明细乙.A2)"
    seg_a["A4"] = total
    doc.save()

    target = str(tmp_path / "merged.ods")
    mapping = {
        ("明细甲", "A1"): (REPORT_SHEET, "C2"),
        ("明细甲", "A2"): (REPORT_SHEET, "C3"),
        ("明细甲", "A4"): (REPORT_SHEET, "C8"),
        ("明细乙", "A1"): (REPORT_SHEET, "F2"),
        ("明细乙", "A2"): (REPORT_SHEET, "F3"),
    }
    report = slice_workbook(
        source,
        target,
        mapping,
        default_sheet="明细甲",
    )

    reopened = ezodf.opendoc(target)
    sheet = reopened.sheets[REPORT_SHEET]
    formula = sheet["C8"].formula
    # Each source segment stays a contiguous range argument; the two source
    # segments are kept separate and no foreign cell is interpolated.
    assert formula == "of:=SUM(C2:C3;F2:F3)"
    assert sheet["C8"].value == 10
    assert sheet["C2"].value == 1
    assert sheet["F3"].value == 4
    assert len(report.audit_rows) == 2
    assert all(row["kind"] == "range" for row in report.audit_rows)

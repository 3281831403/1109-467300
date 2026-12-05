import json

import pytest

from pytablewriter import MarkdownTableWriter
from pytablewriter.writer.text._markdown_byte_correction import (
    ByteRegionVisa,
    CellInstruction,
    CellKind,
    ReviewReason,
    correct_markdown_byte_regions,
    read_jia_cell,
    read_yi_cell,
    split_jia_row,
    split_yi_row,
)


def _nine_byte_visa(
    visa_id="V1",
    region_id="circle-xy",
    start=0,
    end=9,
    separator_offset=3,
    allow_right_shift=1,
    left_value="X",
    right_value="Y",
    left_kind=CellKind.NORMAL,
    right_kind=CellKind.NORMAL,
    left_min=4,
    right_min=4,
):
    return ByteRegionVisa(
        visa_id=visa_id,
        region_id=region_id,
        start=start,
        end=end,
        separator_offset=separator_offset,
        allow_right_shift=allow_right_shift,
        cells=[
            CellInstruction(
                cell_id="left",
                value=left_value,
                kind=left_kind,
                min_body_bytes=left_min,
            ),
            CellInstruction(
                cell_id="right",
                value=right_value,
                kind=right_kind,
                min_body_bytes=right_min,
            ),
        ],
    )


class TestMarkdownByteCorrection:
    def test_nine_byte_circles_move_separator_and_pad_ascii_positions(self):
        source = "abc|defgh\n123|45678"
        visas = [
            _nine_byte_visa(region_id="circle-xy"),
            _nine_byte_visa(
                visa_id="V2",
                region_id="circle-ab",
                start=10,
                end=19,
                separator_offset=13,
                left_value="a",
                right_value="b",
            ),
        ]

        report = MarkdownTableWriter().correct_signed_byte_regions(source, visas)

        assert report.corrected_text == "X   |Y   \na   |b   "
        assert report.applied_count == 2
        assert report.pending_count == 0

        first, second = report.results
        assert first.status == "applied"
        assert first.original == "abc|defgh"
        assert first.corrected == "X   |Y   "
        assert first.separator_moves[0].old_offset == 3
        assert first.separator_moves[0].new_offset == 4
        assert first.separator_moves[0].delta == 1
        assert [address.offset for address in first.addresses if address.role == "separator"] == [4]
        assert [(cell.readback_jia, cell.readback_yi) for cell in first.cells] == [
            ("X", "X"),
            ("Y", "Y"),
        ]
        assert all(cell.dual_readable for cell in first.cells)

        assert second.separator_moves[0].old_offset == 13
        assert second.separator_moves[0].new_offset == 14
        assert second.corrected == "a   |b   "
        assert [cell.readback_jia for cell in second.cells] == ["a", "b"]

        json_report = json.loads(report.to_json())
        assert json_report["applied_count"] == 2
        assert json_report["unchanged_outside_ranges"] == [[9, 10]]
        assert report.unchanged_outside_ranges == [(9, 10)]
        assert json_report["results"][0]["separator_moves"][0]["new_offset"] == 4

    def test_locked_separator_rolls_back_circle_as_visa_locked(self):
        visa = _nine_byte_visa(allow_right_shift=0)
        report = correct_markdown_byte_regions("abc|defgh", [visa])

        result = report.results[0]
        assert report.corrected_text == "abc|defgh"
        assert result.status == "rolled_back"
        assert result.reason == ReviewReason.VISA_LOCKED.value
        assert result.review.reason == "visa_locked"
        assert result.review.diagnostics["available_body_bytes"] == 3
        assert report.pending_reviews[0].reason == "visa_locked"

    def test_insufficient_bytes_reports_capacity(self):
        visa = _nine_byte_visa(left_min=5, right_min=5)
        report = correct_markdown_byte_regions("abc|defgh", [visa])

        result = report.results[0]
        assert report.corrected_text == "abc|defgh"
        assert result.status == "rolled_back"
        assert result.reason == ReviewReason.BYTE_CAPACITY.value
        assert result.review.reason == "byte_capacity"

    def test_code_cell_backslash_before_pipe_is_dual_read_mismatch(self):
        visa = _nine_byte_visa(
            left_value=r"X\|Y",
            left_kind=CellKind.CODE,
            left_min=4,
        )
        report = correct_markdown_byte_regions("abc|defgh", [visa])

        result = report.results[0]
        assert report.corrected_text == "abc|defgh"
        assert result.status == "rolled_back"
        assert result.reason == ReviewReason.DUAL_READ_MISMATCH.value
        assert result.review.reason == "dual_read_mismatch"
        assert result.review.diagnostics["dual_read"]["jia_cell_count"] == 2
        assert result.review.diagnostics["dual_read"]["yi_cell_count"] == 3

    def test_locked_single_cell_is_kept_unchanged(self):
        visa = ByteRegionVisa(
            visa_id="lock-1",
            region_id="locked-name",
            start=0,
            end=3,
            scope="locked_cell",
        )

        report = correct_markdown_byte_regions("abc|defgh", [visa])

        result = report.results[0]
        assert report.corrected_text == "abc|defgh"
        assert result.status == "locked"
        assert result.reason == "visa_locked"
        assert report.pending_reviews[0].region_id == "locked-name"

    def test_normal_special_values_use_entities_for_both_readers(self):
        source = "aaaaaaaa|bbbbbbbb"
        visa = ByteRegionVisa(
            visa_id="V-entities",
            region_id="entity-circle",
            start=0,
            end=17,
            separator_offset=8,
            allow_right_shift=0,
            cells=[
                CellInstruction("left", "X|Y"),
                CellInstruction("right", "a|b"),
            ],
        )

        report = correct_markdown_byte_regions(source, [visa])
        result = report.results[0]

        assert result.status == "applied"
        assert result.corrected == "X&#124;Y|a&#124;b"
        assert report.corrected_text == "X&#124;Y|a&#124;b"
        assert [cell.readback_jia for cell in result.cells] == ["X|Y", "a|b"]
        assert [cell.readback_yi for cell in result.cells] == ["X|Y", "a|b"]

    def test_code_cell_keeps_literal_edge_spaces(self):
        source = "xxxxxxxx|yyyy"
        visa = ByteRegionVisa(
            visa_id="V-code-spaces",
            region_id="code-spaces",
            start=0,
            end=13,
            separator_offset=8,
            allow_right_shift=0,
            cells=[
                CellInstruction("code", "  code  ", kind=CellKind.CODE),
                CellInstruction("text", "Y", min_body_bytes=4),
            ],
        )

        report = correct_markdown_byte_regions(source, [visa])
        result = report.results[0]

        assert result.status == "applied"
        assert result.corrected == "  code  |Y   "
        code_cell = result.cells[0]
        assert code_cell.raw_bytes == "  code  "
        assert code_cell.readback_jia == "  code  "
        assert code_cell.readback_yi == "  code  "
        assert code_cell.dual_readable is True

    def test_jia_and_yi_have_distinct_backslash_pipe_splitting(self):
        row = r"X\|Y|a\|b"

        jia_cells = split_jia_row(row)
        yi_cells = split_yi_row(row)

        assert [cell.raw for cell in jia_cells] == [r"X\|Y", r"a\|b"]
        assert [cell.value for cell in jia_cells] == ["X|Y", "a|b"]
        assert [cell.raw for cell in yi_cells] == ["X", "Y", "a", "b"]
        assert [cell.value for cell in yi_cells] == ["X", "Y", "a", "b"]

    def test_normal_trimming_only_removes_ascii_spaces_before_entities(self):
        raw_cell = " \tX　 "

        assert read_jia_cell(raw_cell) == "\tX　"
        assert read_yi_cell(raw_cell) == "\tX　"
        assert read_jia_cell("&#92;&#124;&amp;") == "\\|&"

    def test_mapping_visa_input_is_accepted(self):
        visas = [
            {
                "visa_id": "dict-v",
                "region_id": "dict-circle",
                "start": 0,
                "end": 9,
                "separator_offset": 3,
                "allow_right_shift": 1,
                "cells": [
                    {"cell_id": "left", "value": "X", "min_body_bytes": 4},
                    {"cell_id": "right", "value": "Y", "min_body_bytes": 4},
                ],
            }
        ]

        report = MarkdownTableWriter().correct_signed_byte_regions("abc|defgh", visas)

        assert report.corrected_text == "X   |Y   "
        assert report.results[0].visa_id == "dict-v"

    def test_invalid_visa_mapping_raises(self):
        with pytest.raises(ValueError):
            ByteRegionVisa(
                visa_id="bad",
                region_id="bad",
                start=0,
                end=1,
                scope="unknown",
            )

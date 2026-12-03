"""
Tests for the factory handover escaped-quote convention.

Covers the C008 well-name scenario from the handover specification:
doubled-quote escaping, empty cells and significant business spaces,
declared-width space-padded binary character members with an effective
length table, chunk-boundary-safe parsing, structured record/value/source
errors, backward compatibility with apostrophe-free tables, manifest
driven recovery and reopen certification.
"""

import io
import tempfile
from pathlib import Path

import numpy as np
import pytest

import resfo
from resfo import handover as ho
from resfo._formatted.escape import quote_field
from resfo.errors import ResfoFieldError, ResfoParsingError

# The canonical C008 handover record. The four cells are, in order:
#   1. O'BRIEN            -> 'O''BRIEN'
#   2. empty string       -> ''
#   3. A' (real trailing   -> 'A'''  (three consecutive quotes at the end)
#      apostrophe)
#   4. "B " (one business  -> 'B '
#      space after B)
# A second record carrying the same keyword follows.
C008_RECORD = "'WELLNAME' 4 'C008' 'O''BRIEN' '' 'A''' 'B '"
C008_VOLUME = C008_RECORD + "\n" + C008_RECORD + "\n"

EXPECTED_VALUES = ["O'BRIEN", "", "A'", "B "]
EXPECTED_LENGTHS = [7, 0, 2, 2]
EXPECTED_BINARY = [
    b"O'BRIEN ",
    b"        ",
    b"A'      ",
    b"B       ",
]


class ChunkTextStream(io.StringIO):
    """Text stream whose ``read(n)`` never returns more than ``chunk`` chars."""

    def __init__(self, text: str, chunk: int) -> None:
        super().__init__(text)
        self._chunk = chunk

    def read(self, size: int = -1) -> str:  # type: ignore[override]
        if size is None or size < 0:
            return super().read()
        return super().read(min(self._chunk, size))


def test_quote_field_convention_examples():
    assert quote_field("O'BRIEN") == "'O''BRIEN'"
    assert quote_field("") == "''"
    assert quote_field("A'") == "'A'''"
    assert quote_field("B ") == "'B '"
    rendered = quote_field("A'")
    assert rendered.endswith("'''")


def test_c008_record_delivers_values_lengths_and_binary_members():
    volume = ho.parse_handover_text(C008_VOLUME)

    assert volume.record_count == 2
    assert [record.record_index for record in volume.records] == [1, 2]
    for record in volume.records:
        assert record.keyword == "WELLNAME"
        assert record.type == b"C008"
        assert record.count == 4
        assert record.width == 8
        assert record.values == EXPECTED_VALUES
        assert record.effective_lengths == EXPECTED_LENGTHS
        assert [cell.binary for cell in record.cells] == EXPECTED_BINARY
        assert record.binary_array.dtype == np.dtype("|S8")
        assert record.binary_array.tolist() == EXPECTED_BINARY
        for cell in record.cells:
            assert cell.binary == cell.value.encode("ascii").ljust(8, b" ")


def test_empty_cell_is_eight_spaces_with_effective_length_zero():
    record = ho.parse_handover_text(C008_RECORD).records[0]
    empty_cell = record.cells[1]
    assert not empty_cell.value
    assert empty_cell.effective_length == 0
    assert empty_cell.binary == b"        "
    assert not ho.recover_effective_value(empty_cell.binary, 0)


def test_business_space_counts_in_effective_length_not_stripped():
    record = ho.parse_handover_text(C008_RECORD).records[0]
    b_cell = record.cells[3]
    assert b_cell.value == "B "
    assert b_cell.effective_length == 2
    assert b_cell.binary == b"B       "
    # Naive rstrip would destroy the significant business space.
    assert b_cell.binary.rstrip(b" ") == b"B"
    assert ho.recover_effective_value(b_cell.binary, b_cell.effective_length) == "B "
    assert ho.recover_effective_value(b_cell.binary, 1) == "B"


def test_third_cell_triple_quote_is_followed_by_next_cell_and_record():
    text = ho.write_handover_text(ho.parse_handover_text(C008_VOLUME).records)
    assert "'A''' 'B '" in text
    assert text.count("'WELLNAME' 4 'C008'") == 2
    # The three-quote run closes A' and the parser continues into B cell
    # and the second same-name record.
    reparsed = ho.parse_handover_text(text)
    assert reparsed.record_count == 2
    for record in reparsed.records:
        assert record.values == EXPECTED_VALUES
        assert record.effective_lengths == EXPECTED_LENGTHS


def test_handover_writer_preserves_effective_cells_without_width_padding():
    records = ho.parse_handover_text(C008_VOLUME).records
    text = ho.write_handover_text(records)
    lines = text.strip().splitlines()
    assert len(lines) == 2
    for line in lines:
        # Empty cell stays an empty quoted string, not eight spaces.
        assert "'O''BRIEN' '' 'A''' 'B '" in line
        assert "'''" in line


def test_character_binary_array_helper():
    arr = ho.character_binary_array(EXPECTED_VALUES, 8)
    assert arr.dtype == np.dtype("|S8")
    assert arr.tolist() == EXPECTED_BINARY
    empty = ho.character_binary_array([], 8)
    assert empty.shape == (0,) and empty.dtype == np.dtype("|S8")


def test_chunking_is_independent_of_chunk_boundaries():
    reference = ho.parse_handover_text(C008_VOLUME)
    reference_signature = [
        (
            record.record_index,
            record.start_offset,
            record.end_offset,
            record.keyword,
            record.type,
            tuple(record.values),
            tuple(record.effective_lengths),
            tuple(cell.binary for cell in record.cells),
        )
        for record in reference.records
    ]

    # Fixed-size chunks of every small size.
    for size in range(1, 17):
        chunks = [C008_VOLUME[i : i + size] for i in range(0, len(C008_VOLUME), size)]
        volume = ho.parse_handover_chunks(chunks)
        signature = [
            (
                record.record_index,
                record.start_offset,
                record.end_offset,
                record.keyword,
                record.type,
                tuple(record.values),
                tuple(record.effective_lengths),
                tuple(cell.binary for cell in record.cells),
            )
            for record in volume.records
        ]
        assert signature == reference_signature, size

    # Every possible two-chunk split, including splits inside quote runs.
    for cut in range(1, len(C008_VOLUME)):
        volume = ho.parse_handover_chunks([C008_VOLUME[:cut], C008_VOLUME[cut:]])
        signature = [
            (
                record.record_index,
                record.start_offset,
                tuple(record.values),
                tuple(record.effective_lengths),
                tuple(cell.binary for cell in record.cells),
            )
            for record in volume.records
        ]
        ref = [
            (
                s[0],
                s[1],
                s[5],
                s[6],
                s[7],
            )
            for s in reference_signature
        ]
        assert signature == ref, cut


def test_critical_quote_boundary_waits_for_next_chunk():
    # The third cell rendering is 'A''' ; cut immediately after the first
    # of the three trailing quotes: the cursor must wait for the next
    # chunk to learn that the quote is part of the doubled escape pair.
    run_start = C008_VOLUME.index("'A'''") + len("'A")  # first trailing quote
    for cut in range(run_start, run_start + 3):
        chunks = [C008_VOLUME[:cut], C008_VOLUME[cut:]]
        volume = ho.parse_handover_chunks(chunks)
        assert volume.records[0].cells[2].value == "A'"
        assert volume.records[0].cells[2].effective_length == 2
        assert volume.records[0].cells[2].binary == b"A'      "


def test_chunked_text_stream_yields_same_result(tmp_path):
    path = tmp_path / "volume.res"
    path.write_text(C008_VOLUME)

    with path.open("r") as stream:
        volume = ho.read_handover(stream)
    assert [r.values for r in volume.records] == [EXPECTED_VALUES, EXPECTED_VALUES]

    for chunk_size in (1, 2, 3, 7, 4096):
        volume = ho.read_handover(ChunkTextStream(C008_VOLUME, chunk_size))
        assert [r.values for r in volume.records] == [EXPECTED_VALUES, EXPECTED_VALUES]
        assert [r.start_offset for r in volume.records] == [0, len(C008_RECORD) + 1]


def test_unpaired_quote_reports_record_value_and_source():
    bad = "'WELLNAME' 1 'C008' 'O'BRIEN'\n"
    with pytest.raises(ResfoFieldError) as exc_info:
        ho.parse_handover_text(bad)
    error = exc_info.value
    assert error.kind == "unpaired_quote"
    assert error.record_index == 1
    assert error.value_index == 1
    assert error.position is not None
    # The offending quote is the one after O.
    assert bad[error.position.offset] == "'"
    assert error.position.line == 1
    assert "第 1 次记录" in str(error) and "第 1 个值" in str(error)
    assert "record=1" in str(error) and "value=1" in str(error)

    # The classic public reader raises the same structured error type.
    with pytest.raises(ResfoFieldError) as classic_exc:
        resfo.read(io.StringIO(bad), resfo.Format.FORMATTED)
    assert classic_exc.value.record_index == 1
    assert classic_exc.value.value_index == 1
    assert isinstance(classic_exc.value, ResfoParsingError)


def test_error_context_names_second_record_and_third_value():
    bad = "'WELLONE' 1 'C008' 'OK'\n'WELLTWO' 3 'C008' 'AA' 'BB' 'X'Y'\n"
    with pytest.raises(ResfoFieldError) as exc_info:
        ho.parse_handover_text(bad)
    error = exc_info.value
    assert error.kind == "unpaired_quote"
    assert error.record_index == 2
    assert error.value_index == 3
    assert error.position is not None
    assert error.position.line == 2
    assert "第 2 次记录" in str(error) and "第 3 个值" in str(error)


def test_width_overflow_is_reported_not_truncated():
    bad = "'WELLNAME' 1 'C008' 'ABCDEFGHI'\n"  # 10 effective bytes > 8
    with pytest.raises(ResfoFieldError) as exc_info:
        ho.parse_handover_text(bad)
    error = exc_info.value
    assert error.kind == "width_exceeded"
    assert error.record_index == 1
    assert error.value_index == 1
    assert error.position is not None

    # Exactly the declared width is accepted, and doubled quotes do not
    # count twice towards the effective byte span.
    ok = ho.parse_handover_text("'WELLNAME' 1 'C008' 'O''BRIEN'\n")
    assert ok.records[0].cells[0].effective_length == 7
    assert ok.records[0].cells[0].binary == b"O'BRIEN "

    exact = ho.parse_handover_text("'WELLNAME' 1 'C008' 'ABCDEFGH'\n")
    assert exact.records[0].cells[0].effective_length == 8


def test_unterminated_quote_is_reported():
    with pytest.raises(ResfoFieldError, match="unterminated|未闭合"):
        ho.parse_handover_text("'WELLNAME' 1 'C008' 'OBRIEN")
    # A quote followed by a non-quote character is the unpaired case,
    # not an unterminated one.
    with pytest.raises(ResfoFieldError, match="unpaired_quote|没有配对"):
        ho.parse_handover_text("'WELLNAME' 1 'C008' 'O'BRIEN")


def test_apostrophe_free_tables_still_read_as_before():
    contents = (
        "'SPECGRID' 4 'INTE' 40 64 14 1 \n"
        "'CHARARR1' 2 'CHAR' 'HELLO   ' 'WORLD   ' \n"
        "'KEYWORD1' 2 'LOGI' T F \n"
    )
    records = resfo.read(io.StringIO(contents), resfo.Format.FORMATTED)
    assert [keyword for keyword, _ in records] == ["SPECGRID", "CHARARR1", "KEYWORD1"]
    assert records[0][1].tolist() == [40, 64, 14, 1]
    assert records[1][1].tolist() == ["HELLO   ", "WORLD   "]
    assert records[2][1].tolist() == [True, False]


def test_classic_writer_escapes_apostrophes_and_round_trips():
    values = np.array(["O'BRIEN", "A'"], dtype="<U7")
    buffer = io.StringIO()
    resfo.write(buffer, [("WELNAME1", values)], fileformat=resfo.Format.FORMATTED)
    text = buffer.getvalue()
    assert "'O''BRIEN'" in text
    assert "'A''" in text
    reread = resfo.read(io.StringIO(text), resfo.Format.FORMATTED)
    assert reread[0][1].tolist()[0] == "O'BRIEN"
    assert reread[0][1].tolist()[1].startswith("A'")


def test_keyword_with_apostrophe_still_rejected_on_write():
    with pytest.raises(resfo.ResfoWriteError, match="keywords"):
        resfo.write(
            io.StringIO(),
            [("O'BRIEN", ["x"])],
            fileformat=resfo.Format.FORMATTED,
        )


def test_length_table_registers_by_record_and_field():
    volume = ho.parse_handover_text(C008_VOLUME)
    table = volume.length_table
    assert len(table) == 8
    assert table.get(1, 1) == 7
    assert table.get(1, 2) == 0
    assert table.get(1, 3) == 2
    assert table.get(1, 4) == 2
    assert table.get(2, 1) == 7
    assert table.for_record(1) == EXPECTED_LENGTHS
    assert [entry.record_index for entry in table] == [1, 1, 1, 1, 2, 2, 2, 2]
    assert table.correspondence_mismatches(volume.records) == []


def test_length_table_sidecar_text_and_json_round_trip(tmp_path):
    volume = ho.parse_handover_text(C008_VOLUME)
    table = volume.length_table

    text_path = tmp_path / "lengths.table"
    table.write(text_path)
    reloaded = ho.read_length_table(text_path)
    assert len(reloaded) == len(table)
    assert reloaded.to_text() == table.to_text()
    assert reloaded.get(2, 4) == 2

    json_path = tmp_path / "lengths.json"
    json_path.write_text(table.to_json(), encoding="utf-8")
    json_table = ho.EffectiveLengthTable.from_json(json_path.read_text())
    assert json_table.to_json() == table.to_json()

    # Tampering with one registered length breaks correspondence.
    tampered = ho.EffectiveLengthTable(
        [ho.LengthEntry(1, 4, 99)]
        + [
            entry
            for entry in table.entries()
            if (entry.record_index, entry.field_index) != (1, 4)
        ]
    )
    mismatches = tampered.correspondence_mismatches(volume.records)
    assert any("record 1 field 4" in message for message in mismatches)


def test_manifest_sidecar_round_trip_and_anchors():
    volume = ho.parse_handover_text(C008_VOLUME)
    manifest = volume.manifest
    assert manifest.record_count == 2
    assert manifest.start_offset(1) == 0
    assert manifest.start_offset(2) == len(C008_RECORD) + 1
    assert manifest.next_start_offset(1) == manifest.start_offset(2)

    json_text = manifest.to_json()
    reloaded = ho.HandoverManifest.from_json(json_text)
    assert reloaded.record_count == 2
    assert reloaded.start_offset(2) == manifest.start_offset(2)


def test_reopen_verify_with_sidecars_by_true_record_count(tmp_path):
    volume = ho.parse_handover_text(C008_VOLUME)
    volume_path = tmp_path / "delivery.res"
    table_path = tmp_path / "lengths.table"
    manifest_path = tmp_path / "manifest.json"
    volume_path.write_text(C008_VOLUME, encoding="utf-8")
    ho.write_length_table(table_path, volume.length_table)
    ho.write_manifest(manifest_path, volume.manifest)

    report = ho.reopen_and_verify(
        volume_path, table_path=table_path, manifest_path=manifest_path
    )
    assert report.ok
    assert report.record_count == 2
    assert report.expected_record_count == 2
    assert report.table_rows == 8
    assert report.binary_members == 8
    assert report.mismatches == []

    # A manifest claiming a different true record count fails certification.
    wrong_manifest = ho.HandoverManifest.from_starts([0, len(C008_RECORD) + 1, 999])
    report_bad_count = ho.reopen_and_verify(
        volume_path, manifest=wrong_manifest, length_table=volume.length_table
    )
    assert not report_bad_count.ok
    assert any("record count" in message for message in report_bad_count.mismatches)

    # A table that omits a row is detected against the binary members.
    incomplete = ho.EffectiveLengthTable(
        [
            e
            for e in volume.length_table.entries()
            if not (e.record_index == 2 and e.field_index == 4)
        ]
    )
    report_bad_table = ho.reopen_and_verify(
        volume_path, length_table=incomplete, manifest=volume.manifest
    )
    assert not report_bad_table.ok
    assert any(
        "no matching binary character member" in m or "Missing" in m
        for m in report_bad_table.mismatches
    )


def test_manifest_recovery_skips_damaged_record_to_approved_start():
    damaged = (
        "'WELLONE' 1 'C008' 'FIRST'\n"
        "'WELLTWO' 4 'C008' 'O'BRIEN  \n"
        "'FAKEKW01' 1 'C008' 'LOOKLIKE'\n"
        "'WELLTHR' 1 'C008' 'REAL3'\n"
    )
    start_one = damaged.index("'WELLONE'")
    start_two = damaged.index("'WELLTWO'")
    start_three = damaged.index("'WELLTHR'")
    fake_start = damaged.index("'FAKEKW01'")
    assert start_two < fake_start < start_three

    manifest = ho.HandoverManifest.from_starts(
        [start_one, start_two, start_three],
        keywords=["WELLONE", "WELLTWO", "WELLTHR"],
        counts=[1, 4, 1],
        types=[b"C008", b"C008", b"C008"],
    )

    # Without recovery the damage propagates with context.
    with pytest.raises(ResfoFieldError) as exc_info:
        ho.parse_handover_text(damaged, manifest=manifest)
    assert exc_info.value.record_index == 2

    volume = ho.parse_handover_text(damaged, manifest=manifest, recovery=True)
    assert [record.keyword for record in volume.records] == ["WELLONE", "WELLTHR"]
    assert [record.record_index for record in volume.records] == [1, 3]
    recovered_three = volume.records[1]
    assert recovered_three.start_offset == start_three
    assert recovered_three.values == ["REAL3"]
    assert not any("FAKE" in record.keyword for record in volume.records)

    assert len(volume.events) == 1
    event = volume.events[0]
    assert event.record_index == 2
    assert event.error.kind == "unpaired_quote"
    assert event.resumed_at_offset == start_three
    assert event.resumed_record_index == 3
    assert event.failed_at_offset is not None
    assert event.failed_at_offset < fake_start < event.resumed_at_offset

    # The file-based recovery entry point behaves the same.
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "damaged.res"
        path.write_text(damaged, encoding="utf-8")
        recovered = ho.recover_handover(path, manifest)
        assert [r.keyword for r in recovered.records] == ["WELLONE", "WELLTHR"]
        assert recovered.events[0].resumed_at_offset == start_three


def test_binary_product_bridges_to_unformatted_receiving_library():
    volume = ho.parse_handover_text(C008_VOLUME)
    binary_bytes = ho.handover_to_unformatted_bytes(volume)
    assert isinstance(binary_bytes, bytes) and binary_bytes

    read_back = resfo.read(io.BytesIO(binary_bytes), resfo.Format.UNFORMATTED)
    assert len(read_back) == 2
    for (keyword, array), record in zip(read_back, volume.records, strict=True):
        assert keyword == "WELLNAME"
        assert array.dtype == np.dtype("|S8")
        assert array.tolist() == [cell.binary for cell in record.cells]
        # The attached length table recovers every effective value exactly.
        for cell, member in zip(record.cells, array.tolist(), strict=True):
            assert (
                ho.recover_effective_value(member, cell.effective_length) == cell.value
            )


def test_round_trip_through_writer_and_chunked_reader_agrees():
    volume = ho.parse_handover_text(C008_VOLUME)
    text = volume.to_text()
    for size in (1, 5, 37):
        chunks = [text[i : i + size] for i in range(0, len(text), size)]
        reread = ho.parse_handover_chunks(chunks)
        assert [r.values for r in reread.records] == [r.values for r in volume.records]
        assert [r.effective_lengths for r in reread.records] == [
            r.effective_lengths for r in volume.records
        ]
        assert [r.start_offset for r in reread.records] == [
            r.start_offset for r in ho.parse_handover_text(text).records
        ]

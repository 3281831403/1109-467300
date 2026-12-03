"""
Tests of character-key verification before joining across R datasets.

The data are built with the parser/unparser machinery instead of R, so the
tests do not require a working R installation. Each character is created
with an explicit encoding flag and exact raw bytes, including values that
R itself would refuse to produce (e.g. a byte marked UTF-8 that is not
valid UTF-8).
"""
from __future__ import annotations

import io
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np
import pytest

import rdata
from rdata import verify
from rdata.missing import R_INT_NA
from rdata.parser import (
    CharFlags,
    RData,
    RExtraInfo,
    RObject,
    RObjectInfo,
    RObjectType,
    RVersions,
)
from rdata.unparser import unparse_data

if TYPE_CHECKING:
    from collections.abc import Sequence

NIL = RObject(
    RObjectInfo(RObjectType.NILVALUE, False, False, False, 0, 0),
    None,
    None,
)


def rinfo(
    type_: RObjectType,
    *,
    gp: int = 0,
    object_: bool = False,
    attributes: bool = False,
    tag: bool = False,
) -> RObjectInfo:
    return RObjectInfo(type_, object_, attributes, tag, gp, 0)


def rchar(value: bytes | None, gp: int) -> RObject:
    return RObject(rinfo(RObjectType.CHAR, gp=gp), value, None)


def rsym(name: str) -> RObject:
    return RObject(
        rinfo(RObjectType.SYM),
        rchar(name.encode("ascii"), CharFlags.ASCII),
        None,
    )


def rpairlist(tag: str, value: RObject, cdr: RObject) -> RObject:
    return RObject(
        RObjectInfo(
            RObjectType.LIST,
            False,
            cdr is not NIL,
            True,
            0,
            0,
        ),
        (value, cdr),
        cdr if cdr is not NIL else None,
        rsym(tag),
    )


def rstr(chars: Sequence[RObject]) -> RObject:
    return RObject(rinfo(RObjectType.STR), list(chars), None)


def rfactor(levels: Sequence[RObject], codes: Sequence[int]) -> RObject:
    data = np.ma.masked_equal(
        np.array(codes, dtype=np.int32),
        R_INT_NA,
    )
    attributes = rpairlist(
        "levels",
        rstr(levels),
        rpairlist(
            "class",
            rstr([rchar(b"factor", CharFlags.ASCII)]),
            NIL,
        ),
    )
    return RObject(
        RObjectInfo(RObjectType.INT, True, True, False, 0, 0),
        data,
        attributes,
    )


def rds(
    obj: RObject,
    *,
    version: int = 3,
    encoding: str | None = "UTF-8",
) -> bytes:
    serialized = 0x30000 if version == 3 else 0x20000
    minimum = 0x20300 if version == 3 else 0x10300
    return unparse_data(
        RData(
            RVersions(version, serialized, minimum),
            RExtraInfo(encoding),
            obj,
        ),
        file_format="xdr",
        file_type="rds",
    )


def rvec(elements: Sequence[RObject]) -> RObject:
    return RObject(rinfo(RObjectType.VEC), list(elements), None)


def test_default_read_is_unchanged() -> None:
    """Without ``verify`` the read returns the plain Python value."""
    blob = rds(
        rstr([
            rchar(b"ok", CharFlags.UTF8),
            rchar(b"yes", CharFlags.ASCII),
        ]),
    )

    plain = rdata.read_rds(io.BytesIO(blob))
    verified = rdata.read_rds(
        io.BytesIO(blob),
        verify=True,
    )

    assert isinstance(plain, np.ndarray)
    assert not hasattr(plain, "verification")
    assert isinstance(verified, verify.VerifiedResult)
    np.testing.assert_array_equal(verified.value, plain)
    assert len(verified.verification.records) == 2
    assert verified.verification.source == "<data>"


def test_same_raw_bytes_bytes_vs_corrupt_utf8() -> None:
    """Only the explicit BYTES record joins the scan code table."""
    blob = rds(
        rstr([
            rchar(b"\xe9", CharFlags.BYTES),
            rchar(b"\xe9", CharFlags.UTF8),
        ]),
    )
    report = verify.combine_audits(
        verify.audit_data(blob, source="store", extension=".rds"),
    )

    byte_record, corrupt_record = report.records
    assert byte_record.record_number == 1
    assert byte_record.is_byte_match
    assert byte_record.interpretation is verify.KeyInterpretation.BYTES

    assert corrupt_record.record_number == 2
    assert corrupt_record.interpretation is (
        verify.KeyInterpretation.CORRUPT_TEXT
    )
    assert not corrupt_record.is_byte_match
    assert not corrupt_record.is_text_match
    assert report.corrupt_text == (corrupt_record,)

    scan = report.scan_code_matches([b"\xe9"])
    assert list(scan) == [b"\xe9"]
    assert scan[b"\xe9"] == (byte_record,)
    assert b"\xe9" not in report.text_matches


def test_missing_empty_and_real_binary_are_separate() -> None:
    """NA, the empty string and a NUL-bearing scan code never merge."""
    blob = rds(
        rstr([
            rchar(None, 0),
            rchar(b"", CharFlags.ASCII),
            rchar(b"\x00\x01", CharFlags.BYTES),
        ]),
    )
    report = verify.combine_audits(
        verify.audit_data(blob, source="store", extension=".rds"),
    )

    missing, empty, binary = report.records
    assert missing.interpretation is verify.KeyInterpretation.MISSING
    assert empty.interpretation is verify.KeyInterpretation.EMPTY
    assert empty.text == ""
    assert binary.interpretation is verify.KeyInterpretation.BYTES
    assert binary.bytes_value == b"\x00\x01"

    assert [r.record_number for r in report.records] == [1, 2, 3]
    assert report.missing == (missing,)
    assert report.empty == (empty,)
    assert b"" not in report.byte_matches
    assert None not in report.byte_matches


def test_manifest_encoding_selective_text_merge() -> None:
    """One archive's unregistered char merges with text, the other does not."""
    # Version 2 has no file-level encoding, so the unmarked character relies
    # entirely on the per-archive manifest (default_encoding).
    blob = rds(rstr([rchar(b"\xe9", 0)]), version=2, encoding=None)

    latin = verify.audit_data(
        blob,
        source="latin_archive",
        default_encoding="latin-1",
        extension=".rds",
    )
    utf8 = verify.audit_data(
        blob,
        source="utf8_archive",
        default_encoding="utf-8",
        extension=".rds",
    )
    report = verify.combine_audits(latin, utf8)

    latin_record, utf8_record = report.records
    assert latin_record.is_text_match
    assert latin_record.text == "é"
    assert utf8_record.interpretation is (
        verify.KeyInterpretation.CORRUPT_TEXT
    )

    assert report.text_matches == {"é": (latin_record,)}
    assert report.records_of("utf8_archive") == (utf8_record,)
    assert report.find("latin_archive", 1) is latin_record


def test_unregistered_char_without_manifest_is_unknown() -> None:
    """No flag and no available fallback leaves the char unknown."""
    blob = rds(rstr([rchar(b"\xe9", 0)]), version=2, encoding=None)
    audit = verify.audit_data(
        blob,
        source="archive",
        extension=".rds",
    )
    (record,) = audit.records
    assert record.interpretation is verify.KeyInterpretation.UNKNOWN
    assert verify.combine_audits(audit).records_of("archive") == audit.records


def test_confirmed_text_keeps_every_source() -> None:
    """Cross-source text matches keep all occurrences of the same text."""
    latin_blob = rds(rstr([rchar(b"\xe9", CharFlags.LATIN1)]))
    utf8_blob = rds(rstr([rchar(b"\xc3\xa9", CharFlags.UTF8)]))

    report = verify.combine_audits(
        verify.audit_data(latin_blob, source="latin_archive",
                          extension=".rds"),
        verify.audit_data(utf8_blob, source="utf8_archive",
                          extension=".rds"),
    )

    (latin_record, utf8_record) = report.records
    assert latin_record.text == utf8_record.text == "é"
    assert report.text_matches["é"] == (latin_record, utf8_record)
    assert {r.source for r in report.text_matches["é"]} == {
        "latin_archive",
        "utf8_archive",
    }


def test_insufficient_material_is_queryable_per_archive() -> None:
    """A key absent from every archive can still be checked per source."""
    blob = rds(rstr([rchar(b"abc", CharFlags.ASCII)]))
    report = verify.combine_audits(
        verify.audit_data(blob, source="archive", extension=".rds"),
    )

    assert "missing-key" not in report.text_matches
    assert report.scan_code_matches([b"missing-key"]) == {}
    with pytest.raises(KeyError):
        report.find("archive", 99)
    assert report.records_of("archive") == report.records


def test_factor_level_correction_is_scoped() -> None:
    """Correcting one level moves only its actual rows to the byte join."""
    levels = [
        rchar(b"other", CharFlags.ASCII),
        rchar(b"\xe9", CharFlags.LATIN1),
    ]
    factor_a = rfactor(levels, [2, 1, 2])
    scan_table = rstr([rchar(b"\xe9", CharFlags.BYTES)])
    blob_a = rds(rvec([factor_a, scan_table]))

    factor_b = rfactor(
        [
            rchar(b"other", CharFlags.ASCII),
            rchar(b"\xe9", CharFlags.LATIN1),
        ],
        [2, R_INT_NA, 1],
    )
    saved_pairing = rstr([rchar(b"\xe9", CharFlags.LATIN1)])
    blob_b = rds(rvec([factor_b, saved_pairing]))

    report = verify.combine_audits(
        verify.audit_data(blob_a, source="archive_a", extension=".rds"),
        verify.audit_data(blob_b, source="archive_b", extension=".rds"),
    )

    (audit_a, audit_b) = report.factors
    level_a = audit_a.occurrences[1].record
    level_b = audit_b.occurrences[1].record
    assert level_a.interpretation is verify.KeyInterpretation.TEXT
    assert level_b.interpretation is verify.KeyInterpretation.TEXT
    assert audit_a.occurrences[1].rows == (1, 3)
    assert audit_b.data == (2, None, 1)

    corrected = verify.apply_level_corrections(
        report,
        [
            verify.LevelCorrection(
                "archive_a",
                level_a.record_number,
                "BYTES",
            ),
        ],
    )

    corrected_a = corrected.find("archive_a", level_a.record_number)
    untouched_b = corrected.find("archive_b", level_b.record_number)
    assert corrected_a.interpretation is verify.KeyInterpretation.BYTES
    assert corrected_a.declared_flag == "BYTES"
    assert untouched_b.interpretation is verify.KeyInterpretation.TEXT

    # The corrected level joins the explicit scan code in the byte join.
    byte_records = corrected.byte_matches[b"\xe9"]
    assert corrected_a in byte_records
    assert {record.source for record in byte_records} == {"archive_a"}
    assert all(
        record.interpretation is verify.KeyInterpretation.BYTES
        for record in byte_records
    )

    # The old text match loses archive_a but keeps archive_b and the
    # separately saved pairing.
    text_sources = {
        record.source
        for record in corrected.text_matches["é"]
    }
    assert text_sources == {"archive_b"}
    assert len(corrected.text_matches["é"]) == 2

    # Rows and the missing value survive, attached to the same level.
    corrected_factor_a = next(
        factor for factor in corrected.factors
        if factor.source == "archive_a"
    )
    assert corrected_factor_a.data == (2, 1, 2)
    assert corrected_factor_a.occurrences[1].rows == (1, 3)
    assert corrected_factor_a.occurrences[1].record is corrected_a

    corrected_factor_b = next(
        factor for factor in corrected.factors
        if factor.source == "archive_b"
    )
    assert corrected_factor_b.data == (2, None, 1)


def test_correction_does_not_touch_other_records() -> None:
    """A correction leaves every non-target record identical."""
    blob = rds(
        rstr([
            rchar(b"a", CharFlags.ASCII),
            rchar(b"\xe9", CharFlags.LATIN1),
            rchar(b"\xe9", CharFlags.BYTES),
        ]),
    )
    report = verify.combine_audits(
        verify.audit_data(blob, source="store", extension=".rds"),
    )
    target = report.find("store", 2)
    corrected = verify.apply_level_corrections(
        report,
        [verify.LevelCorrection("store", 2, "BYTES")],
    )

    assert corrected.find("store", 1) == report.find("store", 1)
    assert corrected.find("store", 3) == report.find("store", 3)
    assert corrected.find("store", 2) != target
    assert corrected.find("store", 2).interpretation is (
        verify.KeyInterpretation.BYTES
    )
    assert len(corrected.records) == len(report.records)


def test_audit_file_uses_path_as_default_source(
    tmp_path: Path,
) -> None:
    """The default source of a file audit is its path."""
    path = tmp_path / "keys.rds"
    path.write_bytes(rds(rstr([rchar(b"a", CharFlags.ASCII)])))

    audit = verify.audit_file(path)
    assert audit.source == str(path)
    assert audit.records[0].object_path.startswith("$")


def test_verify_files_combines_several_archives(
    tmp_path: Path,
) -> None:
    """The multi-file helper returns one report with one source per file."""
    first = tmp_path / "first.rds"
    second = tmp_path / "second.rds"
    first.write_bytes(rds(rstr([rchar(b"\xe9", CharFlags.LATIN1)])))
    second.write_bytes(rds(rstr([rchar(b"\xc3\xa9", CharFlags.UTF8)])))

    report = verify.verify_files([first, second])

    assert report.sources == (str(first), str(second))
    assert len(report.records) == 2
    assert [
        record.source for record in report.text_matches["é"]
    ] == [str(first), str(second)]

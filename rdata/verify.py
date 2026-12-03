"""
Verification of character keys before joining across R datasets.

This module provides an opt-in, read-only audit of how every serialized
character (``CHAR``) object is interpreted. It never changes the values
returned by :func:`rdata.read_rds` and friends: unless verification is
explicitly requested, the default read still returns the plain Python
values.

A character in a R file stores raw bytes together with an encoding flag
(UTF-8, Latin-1, ASCII, explicit bytes, or no flag at all). Two records
holding the same raw bytes can therefore be genuinely different keys:

* An explicit ``bytes`` (``CE_BYTES``) record is never a text key. It is
  returned as bytes and may only participate in a byte (scan code) join.
* A record flagged UTF-8, Latin-1 or ASCII is a text key. If its bytes
  cannot be decoded with the claimed encoding it is *corrupt text* and
  must be repaired instead of joined.
* A record without an encoding flag is an unregistered character. Its
  interpretation comes from the encoding stored in the file, the
  ``default_encoding`` argument, or an ASCII fallback.

Every source record is kept separately and identified by its source and
a within-source record number. Records are never collapsed just because
they display the same text before the encoding is resolved.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from enum import Enum
from typing import TYPE_CHECKING, Any, Final

import numpy as np

from .parser import (
    CharFlags,
    RData,
    RObject,
    RObjectType,
    parse_data,
    parse_file,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

    from .parser._parser import AcceptableFile, Traversable

#: Encodings that represent genuine text, mapped to their Python names.
_TEXT_ENCODING: Final = {
    "UTF8": "utf-8",
    "LATIN1": "latin-1",
    "ASCII": "ascii",
}

#: Character flags that explicitly mark the encoding of a CHAR object.
_FLAG_NAME: Final = (
    ("BYTES", CharFlags.BYTES),
    ("UTF8", CharFlags.UTF8),
    ("LATIN1", CharFlags.LATIN1),
    ("ASCII", CharFlags.ASCII),
)


class KeyInterpretation(str, Enum):
    """How a character record may be used when joining keys."""

    #: Decodable UTF-8 / Latin-1 / ASCII text. Joins through its text.
    TEXT = "text"
    #: Explicit ``CE_BYTES`` value. Joins only through its raw bytes.
    BYTES = "bytes"
    #: Claimed to be text but its bytes do not decode. Needs repair.
    CORRUPT_TEXT = "corrupt_text"
    #: A missing character (``NA_character_``).
    MISSING = "missing"
    #: A zero-length text character (``""``).
    EMPTY = "empty"
    #: No encoding flag and not decodable with the available fallback.
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class CharacterRecord:
    """Evidence for a single serialized character object."""

    source: str
    record_number: int
    object_path: str
    bytes_value: bytes | None
    declared_flag: str | None
    interpretation: KeyInterpretation
    text: str | None
    encoding: str | None

    @property
    def is_text_match(self) -> bool:
        """Whether the record may join through a text key."""
        return self.interpretation is KeyInterpretation.TEXT

    @property
    def is_byte_match(self) -> bool:
        """Whether the record may join through its raw bytes."""
        return self.interpretation is KeyInterpretation.BYTES


@dataclass(frozen=True)
class LevelOccurrence:
    """A factor level together with the data rows that reference it."""

    level_index: int
    record: CharacterRecord
    rows: tuple[int, ...]


@dataclass(frozen=True)
class FactorAudit:
    """Audit of the levels and actual rows of a factor object."""

    source: str
    object_path: str
    occurrences: tuple[LevelOccurrence, ...]
    data: tuple[int | None, ...]

    @property
    def levels(self) -> tuple[CharacterRecord, ...]:
        """The character record of every level, in level order."""
        return tuple(occ.record for occ in self.occurrences)


@dataclass(frozen=True)
class LevelCorrection:
    """
    Correction of the interpretation of a single factor level.

    Only the level identified by its source and record number changes.
    The correction never touches other factors, older saved pairings or
    missing rows, even if they display the same text.
    """

    source: str
    record_number: int
    declared_flag: str | None


@dataclass(frozen=True)
class SourceAudit:
    """All character evidence collected from one file or buffer."""

    source: str
    records: tuple[CharacterRecord, ...]
    factors: tuple[FactorAudit, ...]


@dataclass(frozen=True)
class VerifiedResult:
    """Python value of a read together with its character audit."""

    value: Any
    verification: SourceAudit


@dataclass(frozen=True)
class VerificationReport:
    """Cross-source evidence and the joins that are actually allowed."""

    sources: tuple[str, ...]
    records: tuple[CharacterRecord, ...]
    factors: tuple[FactorAudit, ...]
    text_matches: Mapping[str, tuple[CharacterRecord, ...]]
    byte_matches: Mapping[bytes, tuple[CharacterRecord, ...]]
    corrupt_text: tuple[CharacterRecord, ...]
    missing: tuple[CharacterRecord, ...]
    empty: tuple[CharacterRecord, ...]
    unknown: tuple[CharacterRecord, ...]

    def records_of(self, source: str) -> tuple[CharacterRecord, ...]:
        """Return every record coming from a given source (archive)."""
        return tuple(
            record for record in self.records if record.source == source
        )

    def find(
        self,
        source: str,
        record_number: int,
    ) -> CharacterRecord:
        """Find a record by its source and within-source record number."""
        for record in self.records:
            if (
                record.source == source
                and record.record_number == record_number
            ):
                return record
        msg = (
            f"No character record {record_number} in source {source!r}"
        )
        raise KeyError(msg)

    def scan_code_matches(
        self,
        scan_codes: Iterable[bytes],
    ) -> Mapping[bytes, tuple[CharacterRecord, ...]]:
        """
        Restrict the byte join to the keys of a scan code table.

        Only explicit ``CE_BYTES`` records are considered, so corrupt
        text is never admitted to the join.
        """
        wanted = frozenset(scan_codes)
        return {
            key: value
            for key, value in self.byte_matches.items()
            if key in wanted
        }


def _declared_flag(gp: int) -> str | None:
    for name, flag in _FLAG_NAME:
        if gp & flag:
            return name
    return None


def _classify(
    raw: bytes | None,
    declared: str | None,
    default_encoding: str | None,
) -> tuple[KeyInterpretation, str | None, str | None]:
    """Return the interpretation, decoded text and encoding of a CHAR."""
    if raw is None:
        return KeyInterpretation.MISSING, None, None

    if declared == "BYTES":
        return KeyInterpretation.BYTES, None, None

    if len(raw) == 0:
        return KeyInterpretation.EMPTY, "", None

    if declared is not None:
        encoding = _TEXT_ENCODING[declared]
    elif default_encoding is not None:
        encoding = default_encoding
    else:
        try:
            return KeyInterpretation.TEXT, raw.decode("ascii"), "ascii"
        except UnicodeDecodeError:
            return KeyInterpretation.UNKNOWN, None, None

    try:
        return KeyInterpretation.TEXT, raw.decode(encoding), encoding
    except UnicodeDecodeError:
        return KeyInterpretation.CORRUPT_TEXT, None, encoding


def _raw_attributes(obj: RObject) -> dict[str, RObject]:
    """Read the attributes of an object as a name -> RObject mapping."""
    attrs: dict[str, RObject] = {}
    pairlist = obj.attributes
    while pairlist is not None and pairlist.info.type is RObjectType.LIST:
        tag = pairlist.tag
        if tag is not None and tag.info.type is RObjectType.SYM:
            name_obj = tag.value
            if isinstance(name_obj.value, bytes):
                attrs[name_obj.value.decode("ascii")] = pairlist.value[0]
        pairlist = pairlist.value[1]
    return attrs


@dataclass
class _AuditBuilder:
    source: str
    default_encoding: str | None
    record_counter: int = 0
    records: list[CharacterRecord] = field(default_factory=list)
    factors: list[FactorAudit] = field(default_factory=list)
    _by_id: dict[int, CharacterRecord] = field(default_factory=dict)
    _visited: set[int] = field(default_factory=set)

    def _make_record(
        self,
        obj: RObject,
        object_path: str,
    ) -> CharacterRecord:
        existing = self._by_id.get(id(obj))
        if existing is not None:
            return existing

        self.record_counter += 1
        declared = _declared_flag(obj.info.gp)
        interpretation, text, encoding = _classify(
            obj.value,
            declared,
            self.default_encoding,
        )
        record = CharacterRecord(
            source=self.source,
            record_number=self.record_counter,
            object_path=object_path,
            bytes_value=obj.value,
            declared_flag=declared,
            interpretation=interpretation,
            text=text,
            encoding=encoding,
        )
        self.records.append(record)
        self._by_id[id(obj)] = record
        return record

    def _audit_factor(self, obj: RObject, object_path: str) -> None:
        if not obj.info.object:
            return

        attrs = _raw_attributes(obj)
        class_obj = attrs.get("class")
        levels_obj = attrs.get("levels")
        if class_obj is None or levels_obj is None:
            return
        if levels_obj.info.type is not RObjectType.STR:
            return

        class_names = {
            level.value.decode("ascii")
            for level in class_obj.value
            if isinstance(level.value, bytes)
        }
        if not class_names & {"factor", "ordered"}:
            return

        masked = obj.value
        if np.ma.is_masked(masked):
            mask = np.ma.getmaskarray(masked)
            data: tuple[int | None, ...] = tuple(
                None if mask[index] else int(masked[index])
                for index in range(len(masked))
            )
        else:
            data = tuple(int(value) for value in masked)

        occurrences: list[LevelOccurrence] = []
        for level_index, level_obj in enumerate(levels_obj.value):
            level_path = f"{object_path}.levels[{level_index}]"
            record = self._by_id.get(id(level_obj))
            if record is None:
                record = self._make_record(level_obj, level_path)
            rows = tuple(
                row
                for row, code in enumerate(data, start=1)
                if code == level_index + 1
            )
            occurrences.append(
                LevelOccurrence(
                    level_index=level_index,
                    record=record,
                    rows=rows,
                ),
            )

        self.factors.append(
            FactorAudit(
                source=self.source,
                object_path=object_path,
                occurrences=tuple(occurrences),
                data=data,
            ),
        )

    def walk(
        self,
        obj: RObject | None,
        object_path: str = "$",
    ) -> None:
        """Recursively collect every character of an object."""
        if obj is None or id(obj) in self._visited:
            return
        self._visited.add(id(obj))

        if obj.info.type is RObjectType.CHAR:
            self._make_record(obj, object_path)
            return

        if obj.info.type is RObjectType.INT:
            self._audit_factor(obj, object_path)

        if obj.tag is not None:
            self.walk(obj.tag, f"{object_path}.tag")

        if obj.attributes is not None:
            self.walk(obj.attributes, f"{object_path}.attributes")

        value = obj.value
        if isinstance(value, RObject):
            self.walk(value, object_path)
        elif isinstance(value, (list, tuple)):
            for index, element in enumerate(value):
                if isinstance(element, RObject):
                    self.walk(element, f"{object_path}[{index}]")


def audit_rdata(
    r_data: RData,
    *,
    source: str,
    default_encoding: str | None = None,
) -> SourceAudit:
    """
    Audit the characters of an already parsed R dataset.

    Args:
        r_data: Parsed R dataset.
        source: Identifier used for the records of this source.
        default_encoding: Encoding for characters without a flag.
            If ``None``, the encoding stored in the file is used.

    Returns:
        The evidence collected for the source.
    """
    return _audit_rdata(
        r_data,
        source=source,
        default_encoding=default_encoding,
    )


def _audit_rdata(
    r_data: RData,
    *,
    source: str,
    default_encoding: str | None,
) -> SourceAudit:
    effective_default = (
        default_encoding
        if default_encoding is not None
        else r_data.extra.encoding
    )
    builder = _AuditBuilder(
        source=source,
        default_encoding=effective_default,
    )
    builder.walk(r_data.object)
    return SourceAudit(
        source=source,
        records=tuple(builder.records),
        factors=tuple(builder.factors),
    )


def audit_data(
    data: bytes,
    *,
    source: str,
    default_encoding: str | None = None,
    extension: str | None = None,
) -> SourceAudit:
    """
    Audit the characters of a R dataset received as bytes.

    Args:
        data: Data extracted of a R file.
        source: Identifier used for the records of this source.
        default_encoding: Encoding for characters without a flag.
            If ``None``, the encoding stored in the file is used.
        extension: Extension of the file (``.rds`` or ``.rda``).

    Returns:
        The evidence collected for the source.
    """
    parsed = parse_data(data, extension=extension)
    return _audit_rdata(
        parsed,
        source=source,
        default_encoding=default_encoding,
    )


def audit_file(
    file_or_path: AcceptableFile | os.PathLike[Any] | Traversable | str,
    *,
    source: str | None = None,
    default_encoding: str | None = None,
    extension: str | None = None,
) -> SourceAudit:
    """
    Audit the characters of a R dataset stored in a file.

    Args:
        file_or_path: File in the R serialization format.
        source: Identifier used for the records of this source.
            Defaults to the file path when available.
        default_encoding: Encoding for characters without a flag.
            If ``None``, the encoding stored in the file is used.
        extension: Extension of the file (``.rds`` or ``.rda``).

    Returns:
        The evidence collected for the source.
    """
    if source is None:
        source = (
            str(file_or_path)
            if isinstance(file_or_path, (str, os.PathLike))
            else getattr(file_or_path, "name", "<data>")
        )

    parsed = parse_file(
        file_or_path,
        extension=extension,
    )
    return _audit_rdata(
        parsed,
        source=source,
        default_encoding=default_encoding,
    )


def _group_text(
    records: Sequence[CharacterRecord],
) -> dict[str, tuple[CharacterRecord, ...]]:
    grouped: dict[str, list[CharacterRecord]] = {}
    for record in records:
        if record.is_text_match and record.text is not None:
            grouped.setdefault(record.text, []).append(record)
    return {key: tuple(value) for key, value in grouped.items()}


def _group_bytes(
    records: Sequence[CharacterRecord],
) -> dict[bytes, tuple[CharacterRecord, ...]]:
    grouped: dict[bytes, list[CharacterRecord]] = {}
    for record in records:
        if record.is_byte_match and record.bytes_value is not None:
            grouped.setdefault(record.bytes_value, []).append(record)
    return {key: tuple(value) for key, value in grouped.items()}


def _build_report(
    sources: Sequence[str],
    records: Sequence[CharacterRecord],
    factors: Sequence[FactorAudit],
) -> VerificationReport:
    return VerificationReport(
        sources=tuple(sources),
        records=tuple(records),
        factors=tuple(factors),
        text_matches=_group_text(records),
        byte_matches=_group_bytes(records),
        corrupt_text=tuple(
            record
            for record in records
            if record.interpretation is KeyInterpretation.CORRUPT_TEXT
        ),
        missing=tuple(
            record
            for record in records
            if record.interpretation is KeyInterpretation.MISSING
        ),
        empty=tuple(
            record
            for record in records
            if record.interpretation is KeyInterpretation.EMPTY
        ),
        unknown=tuple(
            record
            for record in records
            if record.interpretation is KeyInterpretation.UNKNOWN
        ),
    )


def combine_audits(*audits: SourceAudit) -> VerificationReport:
    """
    Combine the audits of several sources into a joinable report.

    Confirmed text matches may have several occurrences, possibly across
    sources. Every occurrence is preserved.
    """
    records = [
        record
        for audit in audits
        for record in audit.records
    ]
    factors = [
        factor
        for audit in audits
        for factor in audit.factors
    ]
    return _build_report(
        tuple(audit.source for audit in audits),
        records,
        factors,
    )


def verify_files(
    files: Iterable[
        AcceptableFile | os.PathLike[Any] | Traversable | str
    ],
    *,
    default_encoding: str | None = None,
    extension: str | None = None,
) -> VerificationReport:
    """Audit several files and combine them in a single report."""
    audits = [
        audit_file(
            file_or_path,
            default_encoding=default_encoding,
            extension=extension,
        )
        for file_or_path in files
    ]
    return combine_audits(*audits)


def apply_level_corrections(
    report: VerificationReport,
    corrections: Iterable[LevelCorrection],
) -> VerificationReport:
    """
    Apply factor-level corrections and recompute the allowed joins.

    Each correction reinterprets a single level, identified by its source
    and record number. The actual rows keep referencing the same level;
    only its text/byte membership changes. Unrelated factors, older saved
    pairings and missing rows are left untouched.
    """
    overrides = {
        (correction.source, correction.record_number):
            correction.declared_flag
        for correction in corrections
    }

    corrected_records: list[CharacterRecord] = []
    for record in report.records:
        new_flag = overrides.get((record.source, record.record_number))
        if new_flag is None:
            corrected_records.append(record)
            continue

        interpretation, text, encoding = _classify(
            record.bytes_value,
            new_flag,
            None,
        )
        corrected_records.append(
            CharacterRecord(
                source=record.source,
                record_number=record.record_number,
                object_path=record.object_path,
                bytes_value=record.bytes_value,
                declared_flag=new_flag,
                interpretation=interpretation,
                text=text,
                encoding=encoding,
            ),
        )

    record_lookup = {
        (record.source, record.record_number): record
        for record in corrected_records
    }
    corrected_factors = tuple(
        FactorAudit(
            source=factor.source,
            object_path=factor.object_path,
            occurrences=tuple(
                LevelOccurrence(
                    level_index=occurrence.level_index,
                    record=record_lookup[
                        (
                            occurrence.record.source,
                            occurrence.record.record_number,
                        )
                    ],
                    rows=occurrence.rows,
                )
                for occurrence in factor.occurrences
            ),
            data=factor.data,
        )
        for factor in report.factors
    )

    return _build_report(
        report.sources,
        corrected_records,
        corrected_factors,
    )

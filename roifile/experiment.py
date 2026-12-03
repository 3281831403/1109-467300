"""Read ordered experiment annotations from ImageJ ROI properties.

ImageJ stores ROI annotations as a ``key: value`` properties string.  The
:attr:`ImagejRoi.properties` mapping is convenient for random access to a
single value per key, but it cannot represent repeated ``unit`` and
``reading`` entries or the order in which they occurred in the original
annotation.  This module keeps that order and turns it into an experiment
register.

A ``unit`` declaration applies to readings that follow it in the same ROI,
up to the next ``unit`` declaration.  It is never applied backwards.  A
``specimen`` is a scanned label and is kept as the exact literal text, so
``specimen: 001`` and ``specimen: 1`` are different specimens.

Each register entry references the original ROI name, the non-empty property
occurrence number, and the physical property line.  Corrections therefore
address stable original events instead of positions that may have shifted:

* :class:`RetractUnit` withdraws one original ``unit`` declaration.
* :class:`InsertUnit` inserts a new declaration before a reading.
* Applying a correction to an already withdrawn declaration reports a
  conflict and does not retarget a declaration that was inserted later.

Every accepted correction creates a version.  Records can be queried at any
version, including the unchanged version 0.

Example::

    >>> from roifile import ImagejRoi
    >>> from roifile.experiment import (
    ...     ExperimentRegister,
    ...     InsertUnit,
    ...     RetractUnit,
    ... )
    >>> roi = ImagejRoi(
    ...     name='sample',
    ...     props=(
    ...         'specimen: 001\\n'
    ...         'unit: mm\\n'
    ...         'reading: 1\\n'
    ...         'unit: um\\n'
    ...         'reading: 1\\n'
    ...     ),
    ... )
    >>> register = ExperimentRegister(roi)
    >>> [record.length_mm for record in register.records()]
    [1.0, 0.001]
    >>> register.apply(RetractUnit('sample', occurrence=4, line=4))
    CorrectionResult(status='applied', ...)
    >>> [record.unit for record in register.records()]
    ['mm', 'mm']
    >>> register.apply(InsertUnit('sample', 'cm', before_reading=5))
    CorrectionResult(status='applied', ...)
    >>> [record.unit for record in register.records()]
    ['mm', 'cm']
    >>> [record.length_mm for record in register.records(version=0)]
    [1.0, 0.001]

"""

from __future__ import annotations

import contextlib
import csv
import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    import os

    from .roifile import ImagejRoi

__all__ = [
    "CORRECTION_APPLIED",
    "CORRECTION_CONFLICT",
    "EXPERIMENT_FIELDS",
    "STATUS_BLANK",
    "STATUS_OK",
    "STATUS_PENDING",
    "STATUS_UNEXPLAINED",
    "STATUS_UNKNOWN_UNIT",
    "STATUS_UNREGISTERED",
    "CorrectionConflict",
    "CorrectionResult",
    "ExperimentRegister",
    "InsertUnit",
    "PropertyDict",
    "PropertyOccurrence",
    "ReadingRecord",
    "RetractUnit",
    "UnitSource",
    "normalize_unit",
    "parse_properties",
    "parse_roi_properties",
    "register_from_rois",
]


FIELD_SPECIMEN = "specimen"
FIELD_UNIT = "unit"
FIELD_READING = "reading"

EXPERIMENT_FIELDS = (FIELD_SPECIMEN, FIELD_UNIT, FIELD_READING)
"""Property keys that take part in the experiment register."""

STATUS_OK = "ok"
STATUS_PENDING = "pending"
STATUS_BLANK = "blank"
STATUS_UNREGISTERED = "unregistered"
STATUS_UNEXPLAINED = "unexplained"
STATUS_UNKNOWN_UNIT = "unknown-unit"

CORRECTION_APPLIED = "applied"
CORRECTION_CONFLICT = "conflict"

_NUMBER = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$")

_UNIT_FACTORS_MM: dict[str, Decimal] = {
    "nm": Decimal("0.000001"),
    "nanometre": Decimal("0.000001"),
    "nanometer": Decimal("0.000001"),
    "um": Decimal("0.001"),
    "micron": Decimal("0.001"),
    "microns": Decimal("0.001"),
    "micrometre": Decimal("0.001"),
    "micrometer": Decimal("0.001"),
    "micrometres": Decimal("0.001"),
    "micrometers": Decimal("0.001"),
    "mm": Decimal(1),
    "millimetre": Decimal(1),
    "millimeter": Decimal(1),
    "millimetres": Decimal(1),
    "millimeters": Decimal(1),
    "cm": Decimal(10),
    "centimetre": Decimal(10),
    "centimeter": Decimal(10),
    "centimetres": Decimal(10),
    "centimeters": Decimal(10),
    "m": Decimal(1000),
    "metre": Decimal(1000),
    "meter": Decimal(1000),
    "metres": Decimal(1000),
    "meters": Decimal(1000),
    "in": Decimal("25.4"),
    "inch": Decimal("25.4"),
    "inches": Decimal("25.4"),
}


@dataclass(frozen=True, slots=True)
class PropertyOccurrence:
    """One non-empty annotation line in its original order."""

    line: int
    """Physical, 1-based line number in the properties string."""

    occurrence: int
    """1-based ordinal among all non-empty property lines.

    Custom properties and comments consume occurrence numbers.  Blank lines
    do not.
    """

    text: str
    """Original line text, without the line terminator."""

    key: str | None
    """Property key, or None for a free-text annotation line."""

    value: str | None
    """Text after the first colon, stripped of surrounding whitespace.

    The remainder is not split again, so ``comment: A:B`` has value ``A:B``.
    """

    @property
    def line_number(self) -> int:
        """Return the physical 1-based line number."""
        return self.line

    @property
    def is_property(self) -> bool:
        """Return whether the line contains a key and colon."""
        return self.key is not None

    @property
    def is_comment(self) -> bool:
        """Return whether the line has no key."""
        return self.key is None


def parse_properties(
    props: str,
    /,
    *,
    fields: Iterable[str] | None = None,
) -> list[PropertyOccurrence]:
    """Return property occurrences in their original order.

    Parameters:
        props:
            ImageJ ROI properties string.
        fields:
            Optional property keys to return.  Occurrence numbers are always
            based on the complete properties string and are not renumbered.

    Returns:
        List of :class:`PropertyOccurrence` instances.

    """
    result: list[PropertyOccurrence] = []
    occurrence = 0
    for line_number, text in enumerate(props.splitlines(), 1):
        if not text.strip():
            continue
        occurrence += 1
        if ":" in text:
            key, value = text.split(":", 1)
            occurrence_value = PropertyOccurrence(
                line=line_number,
                occurrence=occurrence,
                text=text,
                key=key.strip(),
                value=value.strip(),
            )
            if fields is None or occurrence_value.key in fields:
                result.append(occurrence_value)
        else:
            occurrence_value = PropertyOccurrence(
                line=line_number,
                occurrence=occurrence,
                text=text,
                key=None,
                value=text.strip(),
            )
            if fields is None:
                result.append(occurrence_value)
    return result


class PropertyDict(dict[str, Any]):
    """Dictionary of decoded properties that retains occurrence order.

    This behaves like :attr:`ImagejRoi.properties` for existing callers.  The
    :attr:`occurrences` attribute keeps every non-empty property line, in
    order, including repeated keys, comments, and blank-valued properties.

    The mapping itself contains the last value for each key, matching ImageJ
    and the historical ``properties`` mapping.
    """

    __slots__ = ("occurrences",)

    def __init__(
        self,
        occurrences: Iterable[PropertyOccurrence] = (),
    ) -> None:
        super().__init__()
        self.occurrences = tuple(occurrences)
        for occurrence in self.occurrences:
            if occurrence.key is not None and occurrence.value is not None:
                self[occurrence.key] = _decode_property_value(occurrence.value)


def _decode_property_value(value: str) -> Any:
    if value == "true":
        return True
    if value == "false":
        return False
    try:
        return int(value)
    except ValueError:
        with contextlib.suppress(ValueError):
            return float(value)
    return value


def parse_roi_properties(roi: ImagejRoi) -> PropertyDict:
    """Return ROI properties decoded with their original occurrence order."""
    return PropertyDict(parse_properties(roi.props))


def normalize_unit(unit: str | None) -> str | None:
    """Return a normalized unit symbol or None for a blank unit.

    Micro sign and Greek mu are normalized to ASCII ``u`` before matching.

    """
    if unit is None:
        return None
    value = unit.strip().lower()
    value = value.replace("µ", "u").replace("μ", "u")
    if not value:
        return None
    return value


def unit_factor_mm(unit: str | None) -> Decimal | None:
    """Return factor converting one unit to millimetres, or None."""
    value = normalize_unit(unit)
    if value is None:
        return None
    return _UNIT_FACTORS_MM.get(value)


@dataclass(frozen=True, slots=True)
class UnitSource:
    """The unit declaration actually adopted by a reading."""

    roi: str
    roi_index: int
    unit: str
    occurrence: int | None
    line: int | None
    event_id: str
    inserted: bool = False
    correction_version: int = 0
    key: str = FIELD_UNIT

    @property
    def source(self) -> str:
        """Return a compact source locator."""
        if self.inserted:
            return f"{self.roi}#{self.event_id}"
        return f"{self.roi}#{self.occurrence}"

    def as_dict(self) -> dict[str, Any]:
        """Return source as a plain dictionary."""
        return {
            "unit_roi": self.roi,
            "unit_roi_index": self.roi_index,
            "unit": self.unit,
            "unit_occurrence": self.occurrence,
            "unit_line": self.line,
            "unit_event": self.event_id,
            "unit_inserted": self.inserted,
            "unit_key": self.key,
            "unit_correction_version": self.correction_version,
        }


@dataclass(frozen=True, slots=True)
class ReadingRecord:
    """One resolved reading at one version of the register."""

    roi: str
    roi_index: int
    specimen: str | None
    reading: str | None
    reading_occurrence: int | None
    reading_line: int | None
    unit: str | None
    unit_source: UnitSource | None
    status: str
    value: float | None = None
    length_mm: float | None = None
    specimen_occurrence: int | None = None
    specimen_line: int | None = None

    @property
    def reading_literal(self) -> str | None:
        """Return the original reading text, without numeric conversion."""
        return self.reading

    @property
    def actual_length(self) -> float | None:
        """Return the reading converted to millimetres."""
        return self.length_mm

    @property
    def decimal_value(self) -> Decimal | None:
        """Return the reading as an exact decimal, when numeric."""
        if self.reading is None or not self.reading.strip():
            return None
        return _parse_value(self.reading)

    @property
    def decimal_length_mm(self) -> Decimal | None:
        """Return the actual length as an exact decimal, when convertible."""
        value = self.decimal_value
        if value is None or self.unit is None:
            return None
        factor = unit_factor_mm(self.unit)
        if factor is None:
            return None
        return value * factor

    @property
    def unit_line(self) -> int | None:
        """Return the adopted unit's original physical line."""
        return None if self.unit_source is None else self.unit_source.line

    @property
    def unit_occurrence(self) -> int | None:
        """Return the adopted unit's original occurrence number."""
        return None if self.unit_source is None else self.unit_source.occurrence

    @property
    def source(self) -> str:
        """Return the ROI and reading occurrence locator."""
        if self.reading_occurrence is None:
            return f"{self.roi}#unregistered"
        return f"{self.roi}#{self.reading_occurrence}"

    def length_in(self, unit: str) -> Decimal | None:
        """Return the exact reading converted to the given unit."""
        length_mm = self.decimal_length_mm
        factor = unit_factor_mm(unit)
        if length_mm is None or factor is None:
            return None
        return length_mm / factor

    def as_dict(self) -> dict[str, Any]:
        """Return the experiment fields as a dictionary."""
        return {
            "roi": self.roi,
            "specimen": self.specimen,
            "reading": self.reading,
            "unit": self.unit,
            "length_mm": self.length_mm,
            "status": self.status,
        }

    def provenance(self) -> dict[str, Any]:
        """Return provenance, amount, unit, and review status as a dict."""
        result: dict[str, Any] = {
            "roi": self.roi,
            "roi_index": self.roi_index,
            "specimen": self.specimen,
            "specimen_occurrence": self.specimen_occurrence,
            "specimen_line": self.specimen_line,
            "reading": self.reading,
            "reading_occurrence": self.reading_occurrence,
            "reading_line": self.reading_line,
            "value": self.value,
            "unit": self.unit,
            "length_mm": self.length_mm,
            "status": self.status,
        }
        if self.unit_source is None:
            result.update(
                {
                    "unit_roi": None,
                    "unit_roi_index": None,
                    "unit_occurrence": None,
                    "unit_line": None,
                    "unit_event": None,
                    "unit_inserted": False,
                    "unit_key": None,
                    "unit_correction_version": 0,
                }
            )
        else:
            result.update(self.unit_source.as_dict())
        return result


@dataclass(frozen=True, slots=True)
class RetractUnit:
    """Withdraw one original unit declaration.

    Parameters:
        roi:
            Original ROI name.
        occurrence:
            Original non-empty property occurrence number.  If omitted,
            ``line`` must identify the declaration uniquely.
        line:
            Optional original physical property line.  When both are given,
            they must refer to the same declaration.
        roi_index:
            Optional 1-based ROI index, needed when ROI names are duplicated.

    """

    roi: str
    occurrence: int | None = None
    line: int | None = None
    roi_index: int | None = None


@dataclass(frozen=True, slots=True)
class InsertUnit:
    """Insert a unit declaration before an original reading.

    Parameters:
        roi:
            Original ROI name.
        unit:
            Unit literal to insert.
        before_reading:
            Original non-empty property occurrence number of the reading
            before which to insert.  If omitted, ``before_line`` must
            identify the reading uniquely.
        before_line:
            Optional original physical line of that reading.
        roi_index:
            Optional 1-based ROI index, needed when ROI names are duplicated.

    """

    roi: str
    unit: str
    before_reading: int | None = None
    before_line: int | None = None
    roi_index: int | None = None

    @property
    def before(self) -> int | None:
        """Return the anchor reading occurrence number."""
        return self.before_reading


@dataclass(frozen=True, slots=True)
class CorrectionResult:
    """Outcome of applying a correction."""

    status: Literal["applied", "conflict"]
    version: int
    action: str
    roi: str
    message: str = ""
    event_id: str | None = None
    correction: Any = field(default=None, repr=False, compare=False)

    @property
    def ok(self) -> bool:
        """Return whether the correction was applied."""
        return self.status == CORRECTION_APPLIED


class CorrectionConflict(ValueError):
    """Raised when a correction cannot be applied to the current version."""


@dataclass(slots=True)
class _Event:
    event_id: str
    kind: str
    key: str
    value: str
    occurrence: int | None
    line: int | None
    inserted: bool = False
    correction_version: int = 0


class ExperimentRegister:
    """Ordered, versioned experiment annotations from ImageJ ROI properties.

    Version 0 is the register as originally ingested.  Each successfully
    applied correction creates the next version.  Conflicting corrections
    are reported and do not change the current version.

    """

    def __init__(
        self,
        rois: ImagejRoi | Iterable[ImagejRoi] | None = None,
        /,
        *,
        fields: Sequence[str] = EXPERIMENT_FIELDS,
    ) -> None:
        self.fields = tuple(fields)
        if len(self.fields) != 3 or len(set(self.fields)) != 3:
            raise ValueError(
                "fields must name three distinct specimen, unit, and reading "
                f"properties: {self.fields!r}"
            )
        self._roles = dict(zip(EXPERIMENT_FIELDS, self.fields, strict=True))
        self._base: dict[int, list[_Event]] = {}
        self._base_by_id: dict[tuple[int, str], _Event] = {}
        self._state: dict[int, list[_Event]] = {}
        self._roi_names: dict[int, str] = {}
        self._roi_indexes_by_name: dict[str, list[int]] = {}
        self._snapshots: list[dict[int, list[_Event]]] = []
        self._corrections: list[CorrectionResult] = []
        self._conflicts: list[CorrectionResult] = []
        self._retracted: dict[tuple[int, str], int] = {}
        self._accepted_version: int | None = None
        self._inserted_serial = 0

        if rois is not None:
            entries = _roi_entries(rois)
        else:
            entries = []
        self._build(entries)

    @classmethod
    def from_rois(
        cls,
        rois: ImagejRoi | Iterable[ImagejRoi],
        /,
        *,
        fields: Sequence[str] = EXPERIMENT_FIELDS,
    ) -> ExperimentRegister:
        """Return a register from one or more ImagejRoi instances."""
        return cls(rois, fields=fields)

    @classmethod
    def from_props(
        cls,
        entries: Iterable[tuple[str, str] | Mapping[str, str]],
        /,
        *,
        fields: Sequence[str] = EXPERIMENT_FIELDS,
    ) -> ExperimentRegister:
        """Return a register from ``(roi name, properties)`` entries."""
        normalized: list[tuple[str, str]] = []
        for entry in entries:
            if isinstance(entry, Mapping):
                normalized.append(
                    (str(entry.get("name", "")), str(entry.get("props", "")))
                )
            else:
                normalized.append((str(entry[0]), str(entry[1])))
        self = cls(fields=fields)
        self._build(normalized)
        return self

    @classmethod
    def fromfile(
        cls,
        filename: os.PathLike[Any] | str,
        /,
        *,
        fields: Sequence[str] = EXPERIMENT_FIELDS,
    ) -> ExperimentRegister:
        """Return a register from an ROI, ZIP, or TIFF file."""
        from .roifile import ImagejRoi

        rois = ImagejRoi.fromfile(filename)
        return cls(rois, fields=fields)

    def _build(self, entries: Iterable[tuple[str, str]]) -> None:
        for roi_index, (name, props) in enumerate(entries, 1):
            self._roi_names[roi_index] = name
            self._roi_indexes_by_name.setdefault(name, []).append(roi_index)
            events: list[_Event] = []
            for occurrence in parse_properties(props):
                if occurrence.key is None:
                    continue
                event_id = f"B{occurrence.occurrence}"
                event = _Event(
                    event_id=event_id,
                    kind=self._event_kind(occurrence.key),
                    key=occurrence.key,
                    value=occurrence.value or "",
                    occurrence=occurrence.occurrence,
                    line=occurrence.line,
                )
                events.append(event)
                self._base_by_id[(roi_index, event_id)] = event
            self._base[roi_index] = events
        self._state = {
            roi_index: list(events) for roi_index, events in self._base.items()
        }
        self._snapshots = [self._copy_state(self._state)]

    def _event_kind(self, key: str) -> str:
        value = key.strip()
        for role, field_name in self._roles.items():
            if value == field_name:
                return role
        return "other"

    @property
    def version(self) -> int:
        """Return the latest applied version (0 is the original)."""
        return len(self._snapshots) - 1

    @property
    def versions(self) -> tuple[int, ...]:
        """Return all queryable version numbers."""
        return tuple(range(self.version + 1))

    @property
    def accepted_version(self) -> int:
        """Return the explicitly accepted version, or the latest version."""
        if self._accepted_version is None:
            return self.version
        return self._accepted_version

    @property
    def corrections(self) -> tuple[CorrectionResult, ...]:
        """Return all correction results, including conflicts."""
        return tuple(self._corrections)

    @property
    def conflicts(self) -> tuple[CorrectionResult, ...]:
        """Return correction results that reported a conflict."""
        return tuple(self._conflicts)

    def accept(self, version: int | None = None) -> int:
        """Set the accepted version used by default queries."""
        if version is None:
            version = self.version
        self._check_version(version)
        self._accepted_version = version
        return version

    def apply(
        self,
        correction: RetractUnit | InsertUnit | Mapping[str, Any],
        /,
        *,
        strict: bool = False,
    ) -> CorrectionResult:
        """Apply one correction and return its result.

        A conflicting correction reports a conflict against the current
        version and leaves that version unchanged.  Set ``strict`` to raise
        :class:`CorrectionConflict` instead.
        """
        normalized = _coerce_correction(correction)
        trial = self._copy_state(self._state)
        try:
            if isinstance(normalized, RetractUnit):
                result, event_id = self._apply_retract(trial, normalized)
            else:
                result, event_id = self._apply_insert(trial, normalized)
        except CorrectionConflict as exc:
            outcome = CorrectionResult(
                status=CORRECTION_CONFLICT,
                version=self.version,
                action=_correction_action(normalized),
                roi=normalized.roi,
                message=str(exc),
                correction=normalized,
            )
            self._corrections.append(outcome)
            self._conflicts.append(outcome)
            if strict:
                raise
            return outcome

        self._state = trial
        self._snapshots.append(self._copy_state(trial))
        outcome = CorrectionResult(
            status=CORRECTION_APPLIED,
            version=self.version,
            action=result,
            roi=normalized.roi,
            event_id=event_id,
            correction=normalized,
        )
        self._corrections.append(outcome)
        return outcome

    def apply_all(
        self,
        corrections: Iterable[RetractUnit | InsertUnit | Mapping[str, Any]],
        /,
        *,
        strict: bool = False,
    ) -> list[CorrectionResult]:
        """Apply several corrections in order."""
        return [self.apply(item, strict=strict) for item in corrections]

    def _apply_retract(
        self,
        state: dict[int, list[_Event]],
        correction: RetractUnit,
    ) -> tuple[str, str]:
        roi_index = self._resolve_roi_index(correction.roi, correction.roi_index)
        events = self._base[roi_index]
        if correction.occurrence is None:
            if correction.line is None:
                raise CorrectionConflict(
                    "retract correction requires occurrence or line"
                )
            candidates = [
                event
                for event in events
                if event.kind == "unit" and event.line == correction.line
            ]
            if not candidates:
                raise CorrectionConflict(
                    f"ROI {correction.roi!r} has no unit declaration on line "
                    f"{correction.line}"
                )
            if len(candidates) > 1:
                raise CorrectionConflict(
                    f"ROI {correction.roi!r} has several property occurrences "
                    f"on line {correction.line}; specify occurrence"
                )
            base_event = candidates[0]
        else:
            event_id = f"B{correction.occurrence}"
            base_event = self._base_by_id.get((roi_index, event_id))
            if base_event is None:
                raise CorrectionConflict(
                    f"ROI {correction.roi!r} has no property occurrence "
                    f"{correction.occurrence}"
                )
            if correction.line is not None and correction.line != base_event.line:
                raise CorrectionConflict(
                    f"property occurrence {correction.occurrence} of ROI "
                    f"{correction.roi!r} is on line {base_event.line}, not "
                    f"{correction.line}"
                )
        event_id = base_event.event_id
        if base_event.kind != "unit":
            raise CorrectionConflict(
                f"property occurrence {base_event.occurrence} of ROI "
                f"{correction.roi!r} is {base_event.key!r}, not a unit"
            )
        if (roi_index, event_id) in self._retracted:
            raise CorrectionConflict(
                f"the unit declaration at ROI {correction.roi!r} occurrence "
                f"{base_event.occurrence} line {base_event.line} was already "
                f"retracted at version {self._retracted[(roi_index, event_id)]}"
            )
        active = state[roi_index]
        if base_event not in active:
            raise CorrectionConflict(
                f"the unit declaration at ROI {correction.roi!r} occurrence "
                f"{base_event.occurrence} is not active at version "
                f"{self.version}"
            )
        active.remove(base_event)
        self._retracted[(roi_index, event_id)] = self.version + 1
        return "retract-unit", event_id

    def _anchor_reading(
        self,
        roi_index: int,
        occurrence: int | None,
        line: int | None,
    ) -> _Event:
        events = self._base[roi_index]
        if occurrence is None:
            if line is None:
                raise CorrectionConflict(
                    "insert correction requires before_reading or before_line"
                )
            candidates = [
                event
                for event in events
                if event.kind == "reading" and event.line == line
            ]
            if not candidates:
                raise CorrectionConflict(
                    f"ROI {self._roi_names[roi_index]!r} has no reading on line {line}"
                )
            if len(candidates) > 1:
                raise CorrectionConflict(
                    f"ROI {self._roi_names[roi_index]!r} has several property "
                    f"occurrences on line {line}; specify before_reading"
                )
            return candidates[0]
        event_id = f"B{occurrence}"
        anchor = self._base_by_id.get((roi_index, event_id))
        if anchor is None:
            raise CorrectionConflict(
                f"ROI {self._roi_names[roi_index]!r} has no property "
                f"occurrence {occurrence}"
            )
        if anchor.kind != "reading":
            raise CorrectionConflict(
                f"property occurrence {occurrence} of ROI "
                f"{self._roi_names[roi_index]!r} is {anchor.key!r}, not a "
                f"reading"
            )
        if line is not None and line != anchor.line:
            raise CorrectionConflict(
                f"reading occurrence {occurrence} of ROI "
                f"{self._roi_names[roi_index]!r} is on line {anchor.line}, "
                f"not {line}"
            )
        return anchor

    def _apply_insert(
        self,
        state: dict[int, list[_Event]],
        correction: InsertUnit,
    ) -> tuple[str, str]:
        roi_index = self._resolve_roi_index(correction.roi, correction.roi_index)
        anchor = self._anchor_reading(
            roi_index, correction.before_reading, correction.before_line
        )
        active = state[roi_index]
        if anchor not in active:
            raise CorrectionConflict(
                f"reading occurrence {anchor.occurrence} of ROI "
                f"{correction.roi!r} is not active at version {self.version}"
            )
        self._inserted_serial += 1
        event_id = f"I{self.version + 1}.{self._inserted_serial}"
        event = _Event(
            event_id=event_id,
            kind="unit",
            key=self._roles["unit"],
            value=correction.unit,
            occurrence=None,
            line=None,
            inserted=True,
            correction_version=self.version + 1,
        )
        active.insert(active.index(anchor), event)
        return "insert-unit", event_id

    def _resolve_roi_index(self, name: str, index: int | None) -> int:
        if index is not None:
            if index not in self._roi_names:
                raise CorrectionConflict(f"ROI index {index} does not exist")
            if self._roi_names[index] != name:
                raise CorrectionConflict(
                    f"ROI index {index} is named {self._roi_names[index]!r}, "
                    f"not {name!r}"
                )
            return index
        indexes = self._roi_indexes_by_name.get(name, [])
        if not indexes:
            raise CorrectionConflict(f"ROI {name!r} does not exist")
        if len(indexes) > 1:
            raise CorrectionConflict(
                f"ROI name {name!r} is duplicated; specify roi_index"
            )
        return indexes[0]

    def records(
        self,
        version: int | None = None,
        *,
        roi: str | None = None,
        roi_index: int | None = None,
    ) -> list[ReadingRecord]:
        """Return resolved reading records at a version.

        Parameters:
            version:
                Version to resolve.  Defaults to the accepted version, or the
                latest version if none was accepted.
            roi:
                Optional ROI name filter.
            roi_index:
                Optional 1-based ROI index filter.

        """
        if version is None:
            version = self.accepted_version
        self._check_version(version)
        state = self._snapshots[version]
        result: list[ReadingRecord] = []
        for index, events in state.items():
            if roi_index is not None and index != roi_index:
                continue
            name = self._roi_names[index]
            if roi is not None and name != roi:
                continue
            result.extend(self._resolve_roi(name, index, events))
        return result

    def _resolve_roi(
        self,
        name: str,
        roi_index: int,
        events: list[_Event],
    ) -> list[ReadingRecord]:
        base_events = self._base[roi_index]
        records: list[ReadingRecord] = []
        specimen: str | None = None
        specimen_occurrence: int | None = None
        specimen_line: int | None = None
        unit_source: UnitSource | None = None
        specimen_values: list[tuple[str, int, int]] = []
        fallback_specimen: tuple[str, int, int] | None = None
        for event in base_events:
            if event.kind != "specimen":
                continue
            entry = (event.value, event.occurrence or 0, event.line or 0)
            specimen_values.append(entry)
            if fallback_specimen is None:
                fallback_specimen = entry

        for event in events:
            if event.kind == "specimen":
                specimen = event.value
                specimen_occurrence = event.occurrence
                specimen_line = event.line
            elif event.kind == "unit":
                if not event.value.strip():
                    unit_source = None
                else:
                    unit_source = UnitSource(
                        roi=name,
                        roi_index=roi_index,
                        unit=event.value,
                        occurrence=event.occurrence,
                        line=event.line,
                        event_id=event.event_id,
                        inserted=event.inserted,
                        correction_version=event.correction_version,
                        key=event.key,
                    )
            elif event.kind == "reading":
                record_specimen = specimen
                record_occurrence = specimen_occurrence
                record_line = specimen_line
                if record_specimen is None and fallback_specimen is not None:
                    record_specimen, record_occurrence, record_line = fallback_specimen
                records.append(
                    _reading_record(
                        name=name,
                        roi_index=roi_index,
                        specimen=record_specimen,
                        specimen_occurrence=record_occurrence or None,
                        specimen_line=record_line or None,
                        reading=event,
                        unit_source=unit_source,
                    )
                )

        represented = {
            record.specimen for record in records if record.specimen is not None
        }
        for value, occurrence, line in specimen_values:
            if value not in represented:
                represented.add(value)
                records.append(
                    ReadingRecord(
                        roi=name,
                        roi_index=roi_index,
                        specimen=value,
                        reading=None,
                        reading_occurrence=None,
                        reading_line=None,
                        unit=None,
                        unit_source=None,
                        status=STATUS_UNREGISTERED,
                        specimen_occurrence=occurrence or None,
                        specimen_line=line or None,
                    )
                )
        return records

    def specimen_groups(
        self,
        version: int | None = None,
    ) -> dict[str, list[ReadingRecord]]:
        """Return records keyed by the exact specimen literal.

        No numeric normalization is performed, so ``'001'`` and ``'1'`` are
        distinct keys.
        """
        groups: dict[str, list[ReadingRecord]] = {}
        for record in self.records(version):
            if record.specimen is None:
                continue
            groups.setdefault(record.specimen, []).append(record)
        return groups

    def locate(
        self,
        roi: str,
        occurrence: int,
        /,
        *,
        version: int | None = None,
        roi_index: int | None = None,
    ) -> ReadingRecord:
        """Return the reading record at an original ROI occurrence number."""
        found = self.find(roi, occurrence, version=version, roi_index=roi_index)
        if found is None:
            raise LookupError(f"no reading at ROI {roi!r} occurrence {occurrence}")
        return found

    def find(
        self,
        roi: str,
        occurrence: int,
        /,
        *,
        version: int | None = None,
        roi_index: int | None = None,
    ) -> ReadingRecord | None:
        """Return the matching reading record or None."""
        for record in self.records(version, roi=roi, roi_index=roi_index):
            if record.reading_occurrence == occurrence:
                return record
        return None

    def table(
        self,
        version: int | None = None,
    ) -> list[dict[str, Any]]:
        """Return records as experiment-field dictionaries.

        Only the experiment fields are data columns.  Provenance and review
        status are returned as keyed metadata by :meth:`provenance`.
        """
        return [record.as_dict() for record in self.records(version)]

    def provenance(
        self,
        version: int | None = None,
    ) -> list[dict[str, Any]]:
        """Return per-record provenance and review status."""
        return [record.provenance() for record in self.records(version)]

    def to_csv(
        self,
        filename: os.PathLike[Any] | str,
        /,
        *,
        version: int | None = None,
    ) -> None:
        """Write the experiment fields as CSV.

        Comments and blank annotation lines never become data rows.
        """
        rows = self.table(version)
        fieldnames = ["roi", "specimen", "reading", "unit", "length_mm"]
        with open(filename, "w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=fieldnames, extrasaction="ignore")
            writer.writeheader()
            for row in rows:
                writer.writerow(
                    {key: _format_value(row.get(key)) for key in fieldnames}
                )

    def to_json(
        self,
        filename: os.PathLike[Any] | str | None = None,
        /,
        *,
        version: int | None = None,
        indent: int | None = 2,
    ) -> str:
        """Return the register table as JSON, optionally writing a file."""
        rows = [
            {key: _json_value(value) for key, value in row.items()}
            for row in self.table(version)
        ]
        text = json.dumps(
            {
                "version": self.accepted_version if version is None else version,
                "records": rows,
            },
            indent=indent,
            ensure_ascii=False,
        )
        if filename is not None:
            with open(filename, "w", encoding="utf-8") as fh:
                fh.write(text)
                fh.write("\n")
        return text

    def _check_version(self, version: int) -> None:
        if not isinstance(version, int) or not 0 <= version <= self.version:
            raise ValueError(f"version {version!r} is not in {self.versions}")

    @staticmethod
    def _copy_state(
        state: dict[int, list[_Event]],
    ) -> dict[int, list[_Event]]:
        return {index: list(events) for index, events in state.items()}


def register_from_rois(
    rois: ImagejRoi | Iterable[ImagejRoi],
    /,
    *,
    fields: Sequence[str] = EXPERIMENT_FIELDS,
) -> ExperimentRegister:
    """Return an :class:`ExperimentRegister` from ImagejRoi instances."""
    return ExperimentRegister(rois, fields=fields)


def _roi_entries(rois: ImagejRoi | Iterable[ImagejRoi]) -> list[tuple[str, str]]:
    from .roifile import ImagejRoi

    if isinstance(rois, ImagejRoi):
        items = [rois]
    else:
        items = list(rois)
    return [(roi.name, roi.props) for roi in items]


def _parse_value(value: str) -> Decimal | None:
    if not _NUMBER.match(value.strip()):
        return None
    try:
        result = Decimal(value.strip())
    except InvalidOperation:
        return None
    if not result.is_finite():
        return None
    return result


def _reading_record(
    *,
    name: str,
    roi_index: int,
    specimen: str | None,
    specimen_occurrence: int | None,
    specimen_line: int | None,
    reading: _Event,
    unit_source: UnitSource | None,
) -> ReadingRecord:
    literal = reading.value
    unit = None if unit_source is None else unit_source.unit
    if not literal.strip():
        status = STATUS_BLANK
        value = None
        length_mm = None
    else:
        exact = _parse_value(literal)
        if exact is None:
            status = STATUS_UNEXPLAINED
            value = None
            length_mm = None
        elif specimen is None:
            status = STATUS_UNREGISTERED
            value = float(exact)
            length_mm = None
        elif unit_source is None:
            status = STATUS_PENDING
            value = float(exact)
            length_mm = None
        else:
            factor = unit_factor_mm(unit)
            if factor is None:
                status = STATUS_UNKNOWN_UNIT
                value = float(exact)
                length_mm = None
            else:
                status = STATUS_OK
                value = float(exact)
                length_mm = float(exact * factor)
    return ReadingRecord(
        roi=name,
        roi_index=roi_index,
        specimen=specimen,
        reading=literal,
        reading_occurrence=reading.occurrence,
        reading_line=reading.line,
        unit=unit,
        unit_source=unit_source,
        status=status,
        value=value,
        length_mm=length_mm,
        specimen_occurrence=specimen_occurrence,
        specimen_line=specimen_line,
    )


def _correction_action(correction: RetractUnit | InsertUnit) -> str:
    if isinstance(correction, RetractUnit):
        return "retract-unit"
    return "insert-unit"


def _coerce_correction(
    value: RetractUnit | InsertUnit | Mapping[str, Any],
) -> RetractUnit | InsertUnit:
    if isinstance(value, (RetractUnit, InsertUnit)):
        return value
    if not isinstance(value, Mapping):
        raise TypeError(f"unsupported correction {value!r}")
    action = str(
        value.get("action") or value.get("type") or value.get("op") or ""
    ).lower()
    roi = str(value.get("roi") or value.get("roi_name") or "")
    roi_index = value.get("roi_index")
    if action in {"retract", "retract-unit", "retract_unit", "withdraw"}:
        occurrence = value.get("occurrence")
        if occurrence is None:
            occurrence = value.get("property_occurrence")
        line = value.get("line")
        if line is None:
            line = value.get("property_line")
        if occurrence is None and line is None:
            raise ValueError("retract correction requires occurrence or line")
        return RetractUnit(
            roi=roi,
            occurrence=None if occurrence is None else int(occurrence),
            line=None if line is None else int(line),
            roi_index=None if roi_index is None else int(roi_index),
        )
    if action in {"insert", "insert-unit", "insert_unit", "add-unit"}:
        before = value.get("before_reading")
        if before is None:
            before = value.get("before")
        if before is None:
            before = value.get("reading_occurrence")
        before_line = value.get("before_line")
        if before is None and before_line is None:
            raise ValueError("insert correction requires before_reading or before_line")
        unit = value.get("unit")
        if unit is None:
            raise ValueError("insert correction requires unit")
        return InsertUnit(
            roi=roi,
            unit=str(unit),
            before_reading=None if before is None else int(before),
            before_line=(None if before_line is None else int(before_line)),
            roi_index=None if roi_index is None else int(roi_index),
        )
    raise ValueError(f"unsupported correction action {action!r}")


def _format_value(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _json_value(value: Any) -> Any:
    if isinstance(value, Decimal):
        return format(value, "f")
    return value


def main(argv: list[str] | None = None) -> int:
    """Command line interface for the experiment register."""
    import argparse
    import sys

    parser = argparse.ArgumentParser(
        prog="python -m roifile.experiment",
        description="Export an ordered ImageJ ROI experiment register.",
    )
    parser.add_argument(
        "files",
        nargs="+",
        help="ROI, ZIP, or TIFF files",
    )
    parser.add_argument(
        "--corrections",
        help="JSON file with a list of corrections",
    )
    parser.add_argument(
        "--version",
        type=int,
        default=None,
        help="version to export (default: accepted or latest)",
    )
    parser.add_argument(
        "--format",
        choices=("csv", "json", "table"),
        default="table",
    )
    parser.add_argument(
        "-o",
        "--output",
        help="output file for csv or json",
    )
    args = parser.parse_args(argv)

    entries: list[tuple[str, str]] = []
    for filename in args.files:
        from .roifile import ImagejRoi

        rois = ImagejRoi.fromfile(filename)
        if isinstance(rois, list):
            entries.extend((roi.name, roi.props) for roi in rois)
        else:
            entries.append((rois.name, rois.props))
    register = ExperimentRegister.from_props(entries)
    if args.corrections:
        with open(args.corrections, encoding="utf-8") as fh:
            corrections = json.load(fh)
        register.apply_all(corrections)

    if args.format == "csv":
        if args.output:
            register.to_csv(args.output, version=args.version)
        else:
            import io

            text = io.StringIO()
            rows = register.table(args.version)
            fieldnames = ["roi", "specimen", "reading", "unit", "length_mm"]
            writer = csv.DictWriter(
                text,
                fieldnames=fieldnames,
                extrasaction="ignore",
            )
            writer.writeheader()
            for row in rows:
                writer.writerow(
                    {key: _format_value(row.get(key)) for key in fieldnames}
                )
            sys.stdout.write(text.getvalue())
    elif args.format == "json":
        text = register.to_json(args.output, version=args.version)
        if args.output is None:
            sys.stdout.write(text + "\n")
    else:
        rows = register.provenance(args.version)
        for row in rows:
            sys.stdout.write(
                "  ".join(
                    f"{key}={_format_value(value)}"
                    for key, value in row.items()
                    if key
                    in {
                        "roi",
                        "specimen",
                        "reading_occurrence",
                        "reading_line",
                        "reading",
                        "unit",
                        "unit_occurrence",
                        "unit_line",
                        "length_mm",
                        "status",
                    }
                )
                + "\n"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

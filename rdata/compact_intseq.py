"""Reconciliation, provenance, and writing of R ``compact_intseq`` objects.

Windows are expressed in output coordinates.  Each window has a fixed position
and length and one or more possible source tickets.  A ticket names an original
column, the starting value and step of the original sequence, and the inclusive
original-position range.  The original value at original position ``p`` is::

    origin + step * p

A ticket whose ``position_start`` is greater than ``position_end`` walks the
original positions in reverse order.

All sequence and window arithmetic is integer based and lazy.  A window
covering billions of positions is represented with a few integers and is never
expanded to an array for signing, reconciliation, or provenance.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from itertools import pairwise
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

import numpy as np

from rdata.conversion.to_r import (
    ConverterFromPythonToR,
    build_r_list,
    build_r_object,
)
from rdata.missing import R_INT_NA
from rdata.parser import (
    DEFAULT_ALTREP_MAP,
    RData,
    RExtraInfo,
    RObject,
    RObjectType,
    RVersions,
    parse_data,
)
from rdata.unparser import unparse_data, unparse_file

if TYPE_CHECKING:
    import os as os_types

    from rdata.unparser import Compression, FileFormat

Version = int | str

R_INT32_MIN: Final = -(2**31)
R_INT32_MAX: Final = 2**31 - 1
R_ALTREP_MINIMUM_VERSION: Final = 3
R_ALTREP_SERIALIZED: Final = 0x40201
R_ALTREP_MINIMUM_R: Final = 0x30500
READBACK_EXPAND_LIMIT: Final = 100_000
CATALOG_FORMAT: Final = "rdata-compact-intseq-unsigned/v1"


class CompactIntseqError(ValueError):
    """Base exception for compact sequence reconciliation."""


class UnsignableError(CompactIntseqError):
    """Base exception for an artifact that cannot be signed or handed off."""


class TrueNAError(UnsignableError):
    """Raised when a true NA is needed in the signed sequence."""


class ExplicitGapError(UnsignableError):
    """Raised when the windows leave an unsigned output position."""


class VersionConflictError(UnsignableError):
    """Raised when a signing group needs more than one version number."""


class AmbiguousSequenceError(UnsignableError):
    """Raised when legal versions would produce different number sequences."""


class ReadbackError(UnsignableError):
    """Raised when the current rdata reader would truncate the artifact."""


def _is_true_na(value: int | None) -> bool:
    if value is None:
        return True
    try:
        return bool(np.any(np.asarray(value, dtype=np.int64) == R_INT_NA))
    except (OverflowError, TypeError, ValueError):
        return False


def _coerce_int(value: int | np.integer, name: str) -> int:
    if not isinstance(value, (int, np.integer)):
        msg = f"{name} must be an integer"
        raise TypeError(msg)
    return int(value)


def _coerce_version(value: Version, name: str = "version") -> Version:
    if not isinstance(value, (int, str)):
        msg = f"{name} must be an int or a string"
        raise TypeError(msg)
    return value


@dataclass(frozen=True)
class SourceTicket:
    """One possible source for a fixed window.

    The original sequence value at original position ``p`` is
    ``origin + step * p``.  The ticket covers the inclusive original-position
    range ``[position_start, position_end]``.  A start greater than the end
    means the window reads the original positions in reverse order.
    """

    column: str
    origin: int | None
    step: int
    position_start: int
    position_end: int
    version: Version = 0
    label: str | None = None

    def __post_init__(self) -> None:
        """Validate and normalize the fields."""
        if not isinstance(self.column, str):
            msg = "column must be a string"
            raise TypeError(msg)
        if self.origin is not None:
            object.__setattr__(
                self,
                "origin",
                _coerce_int(self.origin, "origin"),
            )
        object.__setattr__(self, "step", _coerce_int(self.step, "step"))
        object.__setattr__(
            self,
            "position_start",
            _coerce_int(self.position_start, "position_start"),
        )
        object.__setattr__(
            self,
            "position_end",
            _coerce_int(self.position_end, "position_end"),
        )
        object.__setattr__(
            self,
            "version",
            _coerce_version(self.version),
        )
        if self.label is not None and not isinstance(self.label, str):
            msg = "label must be a string or None"
            raise TypeError(msg)

    @property
    def direction(self) -> int:
        """Return 1 for a forward range and -1 for a reverse range."""
        return 1 if self.position_start <= self.position_end else -1

    @property
    def length(self) -> int:
        """Number of original positions covered by the ticket."""
        return abs(self.position_end - self.position_start) + 1

    @property
    def is_na(self) -> bool:
        """Whether the original sequence starts with a true R integer NA."""
        return _is_true_na(self.origin)

    def original_position_at(self, offset: int) -> int:
        """Original position for a zero-based offset inside the ticket."""
        if offset < 0 or offset >= self.length:
            msg = "ticket offset out of range"
            raise IndexError(msg)
        return self.position_start + self.direction * offset

    def value_at_offset(self, offset: int) -> int | None:
        """Value read at a zero-based offset inside the ticket."""
        if self.is_na:
            return None
        assert self.origin is not None
        return self.origin + self.step * self.original_position_at(offset)

    @property
    def value_step_in_output(self) -> int:
        """Value difference between consecutive output positions."""
        return self.step * self.direction

    def source_at(
        self,
        output_position: int,
        window_position: int,
    ) -> tuple[str, int]:
        """Return ``(column, original_position)`` for an output position."""
        offset = output_position - window_position
        return self.column, self.original_position_at(offset)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-compatible representation."""
        return {
            "column": self.column,
            "origin": self.origin,
            "step": self.step,
            "position_start": self.position_start,
            "position_end": self.position_end,
            "version": self.version,
            "label": self.label,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> SourceTicket:
        """Build a ticket from :meth:`to_dict` output."""
        return cls(
            column=data["column"],
            origin=data["origin"],
            step=data["step"],
            position_start=data["position_start"],
            position_end=data["position_end"],
            version=data.get("version", 0),
            label=data.get("label"),
        )


@dataclass(frozen=True)
class Window:
    """A fixed output window and its possible source tickets.

    Windows sharing a ``group`` must use one common version number, even when
    they are not adjacent.
    """

    position: int
    length: int
    tickets: tuple[SourceTicket, ...]
    group: Version = 0
    name: str | None = None

    def __post_init__(self) -> None:
        """Validate and normalize the fields."""
        object.__setattr__(
            self,
            "position",
            _coerce_int(self.position, "window position"),
        )
        object.__setattr__(
            self,
            "length",
            _coerce_int(self.length, "window length"),
        )
        object.__setattr__(self, "tickets", tuple(self.tickets))
        object.__setattr__(
            self,
            "group",
            _coerce_version(self.group, "group"),
        )
        if self.length <= 0:
            msg = "window length must be positive"
            raise ValueError(msg)
        if not self.tickets:
            msg = "window must have at least one source ticket"
            raise ValueError(msg)
        if not all(
            isinstance(ticket, SourceTicket)
            for ticket in self.tickets
        ):
            msg = "window tickets must be SourceTicket objects"
            raise TypeError(msg)
        if self.name is not None and not isinstance(self.name, str):
            msg = "window name must be a string or None"
            raise TypeError(msg)

    @property
    def stop(self) -> int:
        """One past the last output position."""
        return self.position + self.length

    def contains(self, position: int) -> bool:
        """Whether an output position falls in this window."""
        return self.position <= position < self.stop

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-compatible representation."""
        return {
            "position": self.position,
            "length": self.length,
            "group": self.group,
            "name": self.name,
            "tickets": [ticket.to_dict() for ticket in self.tickets],
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Window:
        """Build a window from :meth:`to_dict` output."""
        return cls(
            position=data["position"],
            length=data["length"],
            group=data.get("group", 0),
            name=data.get("name"),
            tickets=tuple(
                SourceTicket.from_dict(ticket)
                for ticket in data["tickets"]
            ),
        )


@dataclass(frozen=True)
class SampleCell:
    """A signed sample cell constraining the actual value at a position."""

    position: int
    value: int | None

    def __post_init__(self) -> None:
        """Validate and normalize the fields."""
        object.__setattr__(
            self,
            "position",
            _coerce_int(self.position, "sample position"),
        )
        if self.value is not None:
            object.__setattr__(
                self,
                "value",
                _coerce_int(self.value, "sample value"),
            )

    @property
    def is_na(self) -> bool:
        """Whether the signed cell is a true R integer NA."""
        return _is_true_na(self.value)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-compatible representation."""
        return {
            "position": self.position,
            "value": None if self.is_na else self.value,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> SampleCell:
        """Build a sample cell from :meth:`to_dict` output."""
        return cls(position=data["position"], value=data.get("value"))


@dataclass(frozen=True)
class CompactSequence:
    """Lazy arithmetic integer sequence with absolute output positions."""

    length: int
    start: int
    step: int
    first_position: int = 0

    def __post_init__(self) -> None:
        """Validate and normalize the fields."""
        for name in ("length", "start", "step", "first_position"):
            object.__setattr__(
                self,
                name,
                _coerce_int(getattr(self, name), name),
            )
        if self.length < 0:
            msg = "sequence length must not be negative"
            raise ValueError(msg)

    def __len__(self) -> int:
        """Number of positions in the sequence."""
        return self.length

    @property
    def stop(self) -> int:
        """One past the last absolute output position."""
        return self.first_position + self.length

    def value_at_position(self, position: int) -> int:
        """Value at an absolute output position."""
        if not self.first_position <= position < self.stop:
            msg = "output position out of range"
            raise IndexError(msg)
        return self.start + self.step * (position - self.first_position)

    def __getitem__(self, key: int | slice) -> int | CompactSequence:
        """Value at an index, or a lazy sub-sequence for a step-1 slice."""
        if isinstance(key, slice):
            start, stop, step = key.indices(self.length)
            if step != 1:
                msg = "only slices with step 1 are supported"
                raise ValueError(msg)
            return CompactSequence(
                length=max(0, stop - start),
                start=self.start + self.step * start,
                step=self.step,
                first_position=self.first_position + start,
            )
        index = key
        if index < 0:
            index += self.length
        if index < 0 or index >= self.length:
            msg = "output index out of range"
            raise IndexError(msg)
        return self.value_at_position(self.first_position + index)

    def iter_values(
        self,
        start: int | None = None,
        stop: int | None = None,
    ) -> Iterator[int]:
        """Yield values lazily over an absolute output interval."""
        low = self.first_position if start is None else max(
            start,
            self.first_position,
        )
        high = self.stop if stop is None else min(stop, self.stop)
        value = self.start + self.step * (low - self.first_position)
        for _ in range(max(0, high - low)):
            yield value
            value += self.step

    def to_rds_parameters(self) -> tuple[int, int, int]:
        """Return ``(length, start, step)`` for the ALTREP state."""
        return self.length, self.start, self.step

    def stop_value(self) -> int:
        """Exclusive range stop matching this sequence."""
        return self.start + self.step * self.length

    def as_range(self) -> range:
        """Return an equivalent Python range without materializing values."""
        return range(self.start, self.stop_value(), self.step)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-compatible representation."""
        return {
            "length": self.length,
            "start": self.start,
            "step": self.step,
            "first_position": self.first_position,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> CompactSequence:
        """Build a sequence from :meth:`to_dict` output."""
        return cls(
            length=data["length"],
            start=data["start"],
            step=data["step"],
            first_position=data.get("first_position", 0),
        )


@dataclass(frozen=True)
class SourceOccurrence:
    """One provenance occurrence at one output position.

    Occurrences are never deduplicated: the same original position used by two
    windows yields two occurrences.
    """

    output_position: int
    column: str
    original_position: int
    window_position: int
    version: Version
    ticket: SourceTicket | None = None

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-compatible representation."""
        ticket = None if self.ticket is None else self.ticket.to_dict()
        return {
            "output_position": self.output_position,
            "column": self.column,
            "original_position": self.original_position,
            "window_position": self.window_position,
            "version": self.version,
            "ticket": ticket,
        }


@dataclass(frozen=True)
class ProvenanceInterval:
    """A contiguous output interval with one determined source mapping."""

    start: int
    length: int
    column: str
    original_position_start: int
    original_position_step: int
    window_position: int
    version: Version

    @property
    def stop(self) -> int:
        """One past the last output position in the interval."""
        return self.start + self.length

    def source_at(self, position: int) -> tuple[str, int]:
        """Return ``(column, original_position)`` at an output position."""
        if not self.start <= position < self.stop:
            msg = "position outside provenance interval"
            raise IndexError(msg)
        return (
            self.column,
            self.original_position_start
            + self.original_position_step * (position - self.start),
        )

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-compatible representation."""
        return {
            "start": self.start,
            "length": self.length,
            "column": self.column,
            "original_position_start": self.original_position_start,
            "original_position_step": self.original_position_step,
            "window_position": self.window_position,
            "version": self.version,
        }


@dataclass(frozen=True)
class AmbiguousProvenance:
    """A window whose values are fixed but whose sources are not unique."""

    start: int
    length: int
    window_position: int
    alternatives: tuple[SourceTicket, ...]
    reason: str = "multiple sources produce the same signed values"

    @property
    def stop(self) -> int:
        """One past the last output position in the ambiguous window."""
        return self.start + self.length

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-compatible representation."""
        return {
            "start": self.start,
            "length": self.length,
            "window_position": self.window_position,
            "reason": self.reason,
            "alternatives": [
                ticket.to_dict() for ticket in self.alternatives
            ],
        }


@dataclass(frozen=True)
class ReadbackFailure:
    """The first failure observed while reading the artifact back."""

    position: int
    expected: int | None
    observed: int | None
    source: tuple[SourceOccurrence, ...]
    reason: str

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-compatible representation."""
        return {
            "position": self.position,
            "expected": self.expected,
            "observed": self.observed,
            "source": [occurrence.to_dict() for occurrence in self.source],
            "reason": self.reason,
        }


@dataclass(frozen=True)
class ReadbackResult:
    """Result of checking an artifact with the current rdata reader."""

    handoffable: bool
    expected_length: int
    readback_length: int
    first_error: ReadbackFailure | None = None

    @property
    def truncated(self) -> bool:
        """Whether the reader returned fewer positions than expected."""
        return self.readback_length < self.expected_length

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-compatible representation."""
        first_error = (
            None if self.first_error is None else self.first_error.to_dict()
        )
        return {
            "handoffable": self.handoffable,
            "expected_length": self.expected_length,
            "readback_length": self.readback_length,
            "first_error": first_error,
        }


@dataclass
class ReconciliationResult:
    """Outcome of reconciling windows and signed sample cells."""

    sequence: CompactSequence | None
    signable: bool
    reason: str | None
    provenance: tuple[ProvenanceInterval, ...] = ()
    ambiguous: tuple[AmbiguousProvenance, ...] = ()
    versions: Mapping[Version, tuple[Version, ...]] = field(
        default_factory=dict,
    )
    windows: tuple[Window, ...] = ()
    samples: tuple[SampleCell, ...] = ()
    readback: ReadbackResult | None = None
    attempted_sequence: CompactSequence | None = None
    failed_sequences: tuple[tuple[int, int], ...] = ()
    error: UnsignableError | None = field(default=None, repr=False)

    @property
    def can_handoff(self) -> bool:
        """Whether the signed artifact survives the current read-back."""
        return bool(
            self.signable
            and self.sequence is not None
            and self.readback is not None
            and self.readback.handoffable,
        )

    @property
    def deliverable(self) -> bool:
        """Alias for :attr:`can_handoff`."""
        return self.can_handoff

    @property
    def first_readback_error(self) -> ReadbackFailure | None:
        """First read-back failure, if any."""
        return None if self.readback is None else self.readback.first_error

    def raise_if_unsignable(self) -> None:
        """Raise the typed reason when the sequence cannot be handed off."""
        if self.error is not None:
            raise self.error
        if not self.can_handoff:
            msg = self.reason or "reconciliation is not handoffable"
            raise UnsignableError(msg)

    def value_at(self, position: int) -> int | None:
        """Value at an output position, or ``None`` if no sequence is known."""
        sequence = self.sequence
        if sequence is None:
            sequence = self.attempted_sequence
        if sequence is None:
            return None
        return sequence.value_at_position(position)

    def provenance_at(self, position: int) -> tuple[SourceOccurrence, ...]:
        """All provenance occurrences at one output position."""
        result: list[SourceOccurrence] = []
        for interval in self.provenance:
            if interval.start <= position < interval.stop:
                column, original_position = interval.source_at(position)
                result.append(SourceOccurrence(
                    output_position=position,
                    column=column,
                    original_position=original_position,
                    window_position=interval.window_position,
                    version=interval.version,
                ))
        for ambiguous in self.ambiguous:
            if ambiguous.start <= position < ambiguous.stop:
                for ticket in ambiguous.alternatives:
                    column, original_position = ticket.source_at(
                        position,
                        ambiguous.window_position,
                    )
                    result.append(SourceOccurrence(
                        output_position=position,
                        column=column,
                        original_position=original_position,
                        window_position=ambiguous.window_position,
                        version=ticket.version,
                        ticket=ticket,
                    ))
        return tuple(result)

    def iter_occurrences(
        self,
        start: int | None = None,
        stop: int | None = None,
    ) -> Iterator[SourceOccurrence]:
        """Iterate provenance occurrences lazily over an output interval."""
        for interval in self.provenance:
            low = interval.start if start is None else max(
                start,
                interval.start,
            )
            high = interval.stop if stop is None else min(stop, interval.stop)
            for position in range(low, high):
                column, original_position = interval.source_at(position)
                yield SourceOccurrence(
                    output_position=position,
                    column=column,
                    original_position=original_position,
                    window_position=interval.window_position,
                    version=interval.version,
                )
        for ambiguous in self.ambiguous:
            low = ambiguous.start if start is None else max(
                start,
                ambiguous.start,
            )
            high = ambiguous.stop if stop is None else min(
                stop,
                ambiguous.stop,
            )
            for position in range(low, high):
                for ticket in ambiguous.alternatives:
                    column, original_position = ticket.source_at(
                        position,
                        ambiguous.window_position,
                    )
                    yield SourceOccurrence(
                        output_position=position,
                        column=column,
                        original_position=original_position,
                        window_position=ambiguous.window_position,
                        version=ticket.version,
                        ticket=ticket,
                    )


@dataclass(frozen=True)
class _Candidate:
    window: Window
    ticket: SourceTicket

    @property
    def slope(self) -> int:
        return self.ticket.value_step_in_output

    def value_at_position(self, position: int) -> int | None:
        return self.ticket.value_at_offset(position - self.window.position)

    def sequence_key(self) -> tuple[int, int] | None:
        if self.ticket.is_na:
            return None
        value = self.value_at_position(self.window.position)
        assert value is not None
        return value - self.slope * self.window.position, self.slope

    def matches_samples(self, samples: tuple[SampleCell, ...]) -> bool:
        for sample in samples:
            if not self.window.contains(sample.position):
                continue
            value = self.value_at_position(sample.position)
            if value is None or value != sample.value:
                return False
        return True


def _validate_layout(windows: tuple[Window, ...]) -> None:
    if not windows:
        msg = "at least one window is required"
        raise ExplicitGapError(msg)

    ordered = tuple(sorted(windows, key=lambda window: window.position))
    if any(window.position < 0 for window in ordered):
        msg = "window positions must not be negative"
        raise UnsignableError(msg)
    if ordered[0].position != 0:
        msg = (
            "output position 0 is not covered by a window; "
            f"first covered position is {ordered[0].position}"
        )
        raise ExplicitGapError(msg)

    for previous, current in pairwise(ordered):
        if current.position < previous.stop:
            msg = (
                "windows at "
                f"{previous.position} and {current.position} overlap"
            )
            raise UnsignableError(msg)
        if current.position > previous.stop:
            msg = (
                f"explicit gap between output positions {previous.stop} and "
                f"{current.position}"
            )
            raise ExplicitGapError(msg)


def _validate_ticket_lengths(windows: tuple[Window, ...]) -> None:
    for window in windows:
        for ticket in window.tickets:
            if ticket.length != window.length:
                msg = (
                    f"window {window.name or window.position}: ticket "
                    f"{ticket.column}[{ticket.position_start}:"
                    f"{ticket.position_end}] has {ticket.length} positions, "
                    f"but the fixed window needs {window.length}"
                )
                raise ExplicitGapError(msg)


def _validate_samples(
    windows: tuple[Window, ...],
    samples: tuple[SampleCell, ...],
) -> None:
    seen: dict[int, int] = {}
    for sample in samples:
        if sample.is_na:
            msg = (
                f"signed sample cell at output position {sample.position} "
                "is a true NA"
            )
            raise TrueNAError(msg)
        covering = [
            window for window in windows if window.contains(sample.position)
        ]
        if not covering:
            msg = (
                f"signed sample cell at output position {sample.position} "
                "falls into an explicit gap"
            )
            raise ExplicitGapError(msg)
        previous = seen.get(sample.position)
        if previous is not None and previous != sample.value:
            msg = (
                f"signed sample cells at output position {sample.position} "
                "disagree"
            )
            raise UnsignableError(msg)
        assert sample.value is not None
        seen[sample.position] = sample.value


def _grouped_windows(
    windows: tuple[Window, ...],
) -> dict[Version, tuple[Window, ...]]:
    groups: dict[Version, list[Window]] = {}
    for window in windows:
        groups.setdefault(window.group, []).append(window)
    return {group: tuple(items) for group, items in groups.items()}


def _collect_candidates(
    windows: tuple[Window, ...],
) -> tuple[dict[tuple[int, int], dict[int, list[_Candidate]]], bool]:
    by_key: dict[tuple[int, int], dict[int, list[_Candidate]]] = {}
    saw_na = False
    for window in windows:
        for ticket in window.tickets:
            candidate = _Candidate(window=window, ticket=ticket)
            key = candidate.sequence_key()
            if key is None:
                saw_na = True
                continue
            by_key.setdefault(key, {}).setdefault(
                window.position,
                [],
            ).append(candidate)
    return by_key, saw_na


def _filter_for_key(
    windows: tuple[Window, ...],
    per_window: Mapping[int, list[_Candidate]],
    samples: tuple[SampleCell, ...],
) -> dict[int, list[_Candidate]] | None:
    filtered: dict[int, list[_Candidate]] = {}
    for window in windows:
        options = [
            candidate
            for candidate in per_window.get(window.position, ())
            if candidate.matches_samples(samples)
        ]
        if not options:
            return None
        filtered[window.position] = options
    return filtered


def _restrict_versions(
    windows: tuple[Window, ...],
    filtered: Mapping[int, list[_Candidate]],
) -> tuple[dict[int, list[_Candidate]], bool]:
    groups = _grouped_windows(windows)
    allowed: dict[Version, set[Version]] = {}
    for group, group_windows in groups.items():
        common: set[Version] | None = None
        for window in group_windows:
            versions = {
                candidate.ticket.version
                for candidate in filtered[window.position]
            }
            common = versions if common is None else common & versions
        allowed[group] = set() if common is None else common
        if not allowed[group]:
            return {}, False

    restricted: dict[int, list[_Candidate]] = {}
    for window in windows:
        options = [
            candidate
            for candidate in filtered[window.position]
            if candidate.ticket.version in allowed[window.group]
        ]
        if not options:
            return {}, False
        restricted[window.position] = options
    return restricted, True


def _source_is_same(
    left: SourceTicket,
    right: SourceTicket,
    length: int,
) -> bool:
    if left.column != right.column:
        return False
    if length <= 1:
        return True
    return (
        left.original_position_at(0) == right.original_position_at(0)
        and left.original_position_at(1) == right.original_position_at(1)
    )


def _build_provenance(
    windows: tuple[Window, ...],
    chosen: Mapping[int, list[_Candidate]],
) -> tuple[tuple[ProvenanceInterval, ...], tuple[AmbiguousProvenance, ...]]:
    intervals: list[ProvenanceInterval] = []
    ambiguous: list[AmbiguousProvenance] = []
    for window in windows:
        candidates = chosen.get(window.position, [])
        if not candidates:
            continue
        first = candidates[0].ticket
        if all(
            _source_is_same(first, candidate.ticket, window.length)
            for candidate in candidates[1:]
        ):
            intervals.append(ProvenanceInterval(
                start=window.position,
                length=window.length,
                column=first.column,
                original_position_start=first.original_position_at(0),
                original_position_step=first.direction,
                window_position=window.position,
                version=first.version,
            ))
            continue
        tickets: list[SourceTicket] = []
        seen: set[SourceTicket] = set()
        for candidate in candidates:
            if candidate.ticket not in seen:
                seen.add(candidate.ticket)
                tickets.append(candidate.ticket)
        ambiguous.append(AmbiguousProvenance(
            start=window.position,
            length=window.length,
            window_position=window.position,
            alternatives=tuple(tickets),
        ))
    return tuple(intervals), tuple(ambiguous)


def _check_int32(sequence: CompactSequence) -> None:
    if sequence.length > R_INT32_MAX:
        msg = (
            f"sequence length {sequence.length} exceeds the R vector limit "
            f"{R_INT32_MAX}"
        )
        raise UnsignableError(msg)
    if sequence.length == 0:
        return
    first = sequence.value_at_position(sequence.first_position)
    last = sequence.value_at_position(sequence.stop - 1)
    low, high = min(first, last), max(first, last)
    if low < R_INT32_MIN or high > R_INT32_MAX:
        msg = (
            f"sequence values [{low}, {high}] do not fit in signed 32-bit "
            "R integers"
        )
        raise UnsignableError(msg)


def _unresolved_na_windows(
    windows: tuple[Window, ...],
    samples: tuple[SampleCell, ...],
) -> tuple[Window, ...]:
    """Windows with still-legal true-NA tickets.

    A signed numeric cell in the window rules out an NA ticket, because the
    value must equal that cell.  Without such a cell, an NA ticket remains a
    legal alternative and compact_intseq cannot represent it.
    """
    unresolved: list[Window] = []
    for window in windows:
        if not any(ticket.is_na for ticket in window.tickets):
            continue
        if any(window.contains(sample.position) for sample in samples):
            continue
        unresolved.append(window)
    return tuple(unresolved)


def _unsignable(
    reason: str,
    error: UnsignableError,
    *,
    windows: tuple[Window, ...],
    samples: tuple[SampleCell, ...],
    failed_sequences: tuple[tuple[int, int], ...] = (),
) -> ReconciliationResult:
    return ReconciliationResult(
        sequence=None,
        signable=False,
        reason=reason,
        windows=windows,
        samples=samples,
        failed_sequences=failed_sequences,
        error=error,
    )


def _search(
    windows: tuple[Window, ...],
    samples: tuple[SampleCell, ...],
) -> tuple[
    dict[tuple[int, int], dict[int, list[_Candidate]]],
    list[tuple[int, int]],
    list[tuple[int, int]],
    list[tuple[tuple[int, int], dict[int, list[_Candidate]]]],
]:
    """Search all feasible global sequences without expanding windows."""
    by_key, _saw_na = _collect_candidates(windows)
    sample_failures: list[tuple[int, int]] = []
    version_failures: list[tuple[int, int]] = []
    feasible: list[tuple[tuple[int, int], dict[int, list[_Candidate]]]] = []
    for key, per_window in by_key.items():
        if any(window.position not in per_window for window in windows):
            continue
        filtered = _filter_for_key(windows, per_window, samples)
        if filtered is None:
            sample_failures.append(key)
            continue
        restricted, versions_ok = _restrict_versions(windows, filtered)
        if not versions_ok:
            version_failures.append(key)
            continue
        feasible.append((key, restricted))
    return by_key, sample_failures, version_failures, feasible


def _no_feasible_error(
    windows: tuple[Window, ...],
    by_key: dict[tuple[int, int], dict[int, list[_Candidate]]],
    sample_failures: list[tuple[int, int]],
    version_failures: list[tuple[int, int]],
    *,
    saw_na: bool,
) -> ReconciliationResult:
    if saw_na:
        error: UnsignableError = TrueNAError(
            "a legal source ticket contains a true NA",
        )
    elif version_failures:
        groups = sorted({window.group for window in windows}, key=str)
        error = VersionConflictError(
            "the same signing group cannot adopt one common version "
            f"number; groups checked: {groups}",
        )
    elif sample_failures:
        error = UnsignableError(
            "signed sample cells conflict with every legal source "
            "combination",
        )
    else:
        error = UnsignableError(
            "the candidate windows do not join into one arithmetic sequence",
        )
    return _unsignable(
        str(error),
        error,
        windows=windows,
        samples=(),
        failed_sequences=tuple(by_key),
    )


def _versions_report(
    windows: tuple[Window, ...],
    chosen: Mapping[int, list[_Candidate]],
) -> dict[Version, tuple[Version, ...]]:
    report: dict[Version, list[Version]] = {}
    for window in windows:
        report.setdefault(window.group, [])
        for candidate in chosen[window.position]:
            version = candidate.ticket.version
            if version not in report[window.group]:
                report[window.group].append(version)
    return {
        group: tuple(sorted(values, key=str))
        for group, values in report.items()
    }


def _apply_readback(
    result: ReconciliationResult,
    sequence: CompactSequence,
) -> None:
    result.attempted_sequence = sequence
    readback = _verify_readback(result)
    result.readback = readback
    if readback.handoffable:
        return
    failure = readback.first_error
    assert failure is not None
    source = (
        "an unknown source"
        if not failure.source
        else ", ".join(
            f"{occurrence.column}[{occurrence.original_position}]"
            for occurrence in failure.source
        )
    )
    error = ReadbackError(
        f"current rdata reads only {readback.readback_length} of "
        f"{readback.expected_length} positions; first error at "
        f"output position {failure.position} from {source}",
    )
    result.sequence = None
    result.signable = False
    result.reason = str(error)
    result.error = error


def _reconcile(
    windows: tuple[Window, ...],
    samples: tuple[SampleCell, ...],
    *,
    verify_readback: bool,
) -> ReconciliationResult:
    ordered = tuple(sorted(windows, key=lambda window: window.position))
    try:
        _validate_layout(ordered)
        _validate_ticket_lengths(ordered)
        _validate_samples(ordered, samples)
    except UnsignableError as error:
        return _unsignable(str(error), error, windows=ordered, samples=samples)

    by_key, saw_na = _collect_candidates(ordered)
    unresolved_na = _unresolved_na_windows(ordered, samples)
    if unresolved_na:
        positions = ", ".join(str(window.position) for window in unresolved_na)
        error = TrueNAError(
            "a still-legal source ticket contains a true NA at output "
            f"position {positions}",
        )
        return _unsignable(
            str(error),
            error,
            windows=ordered,
            samples=samples,
            failed_sequences=tuple(by_key),
        )

    sample_failures: list[tuple[int, int]]
    version_failures: list[tuple[int, int]]
    feasible: list[tuple[tuple[int, int], dict[int, list[_Candidate]]]]
    sample_failures, version_failures, feasible = _search(ordered, samples)[1:]

    if not feasible:
        result = _no_feasible_error(
            ordered,
            by_key,
            sample_failures,
            version_failures,
            saw_na=saw_na,
        )
        result.samples = samples
        return result

    keys = {key for key, _ in feasible}
    if len(keys) > 1:
        error = AmbiguousSequenceError(
            "legal versions produce different number sequences: "
            + ", ".join(
                f"start={key[0]}, step={key[1]}"
                for key in sorted(keys)
            ),
        )
        return _unsignable(
            str(error),
            error,
            windows=ordered,
            samples=samples,
            failed_sequences=tuple(sorted(keys)),
        )

    key, chosen = feasible[0]
    sequence = CompactSequence(
        length=ordered[-1].stop,
        start=key[0],
        step=key[1],
    )
    try:
        _check_int32(sequence)
        if sequence.step == 0:
            msg = "a compact_intseq step must not be zero"
            raise ReadbackError(msg)
    except UnsignableError as error:
        return _unsignable(str(error), error, windows=ordered, samples=samples)

    provenance, ambiguous = _build_provenance(ordered, chosen)
    result = ReconciliationResult(
        sequence=sequence,
        signable=True,
        reason=None,
        provenance=provenance,
        ambiguous=ambiguous,
        versions=_versions_report(ordered, chosen),
        windows=ordered,
        samples=samples,
    )
    if verify_readback:
        _apply_readback(result, sequence)
    return result


def reconcile(
    windows: Iterable[Window],
    samples: Iterable[SampleCell] = (),
    *,
    verify_readback: bool = True,
) -> ReconciliationResult:
    """Reconcile fixed output windows and signed sample cells.

    This never expands a window.  It reports signability, determined and
    ambiguous provenance, and (unless disabled) whether the current rdata
    reader can hand the true compact_intseq back intact.

    Args:
        windows: Fixed windows in output coordinates.
        samples: Signed sample cells that constrain actual values.
        verify_readback: Perform the current-rdata read-back check.

    Returns:
        Reconciliation result.  Unsatisfiable input is reported through
        ``signable``, ``reason``, and ``error`` rather than raised.
    """
    return _reconcile(
        tuple(windows),
        tuple(samples),
        verify_readback=verify_readback,
    )


def sign(
    windows: Iterable[Window],
    samples: Iterable[SampleCell] = (),
) -> ReconciliationResult:
    """Reconcile and raise a typed error when handoff is impossible."""
    result = reconcile(windows, samples)
    result.raise_if_unsignable()
    return result


def reconcile_strict(
    windows: Iterable[Window],
    samples: Iterable[SampleCell] = (),
) -> ReconciliationResult:
    """Alias for :func:`sign`."""
    return sign(windows, samples)


def compact_intseq_to_r_object(sequence: CompactSequence) -> RObject:
    """Build an R ALTREP object containing a true ``compact_intseq``."""
    converter = ConverterFromPythonToR(
        format_version=R_ALTREP_MINIMUM_VERSION,
        r_version_serialized=R_ALTREP_SERIALIZED,
    )
    altrep_info = build_r_list([
        converter.convert_to_r_sym("compact_intseq"),
        converter.convert_to_r_sym("base"),
        converter.convert_to_r_object(RObjectType.INT.value),
    ])
    length, start, step = sequence.to_rds_parameters()
    state = converter.convert_to_r_object(
        np.array([length, start, step], dtype=np.float64),
    )
    attributes = converter.convert_to_r_object(None)
    return build_r_object(
        RObjectType.ALTREP,
        value=(altrep_info, state, attributes),
    )


def compact_intseq_to_r_data(sequence: CompactSequence) -> RData:
    """Build RData containing exactly one true ``compact_intseq``."""
    return RData(
        versions=RVersions(
            R_ALTREP_MINIMUM_VERSION,
            R_ALTREP_SERIALIZED,
            R_ALTREP_MINIMUM_R,
        ),
        extra=RExtraInfo("UTF-8"),
        object=compact_intseq_to_r_object(sequence),
    )


def compact_intseq_rds_bytes(sequence: CompactSequence) -> bytes:
    """Serialize a true ``compact_intseq`` RDS without expanding it."""
    return unparse_data(
        compact_intseq_to_r_data(sequence),
        file_format="xdr",
        file_type="rds",
    )


def _unwrap_reference(obj: RObject) -> RObject:
    while obj.info.type is RObjectType.REF:
        obj = obj.referenced_object
    return obj


def _altrep_name(altrep_info: RObject) -> bytes:
    info = _unwrap_reference(altrep_info)
    if info.info.type is not RObjectType.LIST:
        msg = "ALTREP class information is not a pairlist"
        raise ReadbackError(msg)
    class_sym = _unwrap_reference(info.value[0])
    if class_sym.info.type is not RObjectType.SYM:
        msg = "ALTREP class name is not a symbol"
        raise ReadbackError(msg)
    char = _unwrap_reference(class_sym.value)
    if char.info.type is not RObjectType.CHAR:
        msg = "ALTREP class name is not a string"
        raise ReadbackError(msg)
    name = char.value
    if not isinstance(name, bytes):
        msg = "ALTREP class name is not bytes"
        raise ReadbackError(msg)
    return name


def read_compact_intseq_state(
    obj: RObject,
) -> tuple[int, int, int]:
    """Return the ``(length, start, step)`` state of an ALTREP object."""
    root = _unwrap_reference(obj)
    if root.info.type is not RObjectType.ALTREP:
        msg = "artifact is not an ALTREP object"
        raise ReadbackError(msg)
    altrep_info, state, _attributes = root.value
    if _altrep_name(altrep_info) != b"compact_intseq":
        msg = "artifact is not a compact_intseq ALTREP"
        raise ReadbackError(msg)
    state = _unwrap_reference(state)
    if state.info.type is not RObjectType.REAL:
        msg = "compact_intseq state is not REAL"
        raise ReadbackError(msg)
    values = np.asarray(state.value, dtype=np.float64)
    if values.shape != (3,):
        msg = f"compact_intseq state has shape {values.shape}, not (3,)"
        raise ReadbackError(msg)
    if not np.all(np.isfinite(values)):
        msg = "compact_intseq state contains non-finite values"
        raise ReadbackError(msg)
    if not np.all(np.floor(values) == values):
        msg = "compact_intseq state contains non-integers"
        raise ReadbackError(msg)
    length, start, step = (int(value) for value in values)
    if length < 0:
        msg = "compact_intseq length is negative"
        raise ReadbackError(msg)
    return length, start, step


def _current_reader_length(length: int, start: int, step: int) -> int:
    """Length the current rdata reader produces from that state.

    The current constructor computes ``stop = start + (length - 1) * step``
    and then expands ``range(start, stop + 1, step)``.  For a negative step
    the final element is dropped, so this returns the range's actual length
    without materializing it.
    """
    if length == 0:
        return 0
    stop = start + (length - 1) * step
    return len(range(start, stop + 1, step))


def _first_readback_difference(
    sequence: CompactSequence,
    actual_length: int,
    actual_start: int,
    actual_step: int,
) -> int | None:
    """First 0-based position where the reader's result differs.

    Both results are arithmetic, so this is O(1) and never walks a window.
    """
    if actual_length == 0:
        return 0 if sequence.length > 0 else None
    if sequence.length == 0 or actual_start != sequence.start:
        return 0
    if sequence.length > 1 and actual_step != sequence.step:
        return 1
    if actual_length < sequence.length:
        return actual_length
    if actual_length > sequence.length:
        return sequence.length
    return None


def _readback_source(
    result: ReconciliationResult,
    position: int,
) -> tuple[SourceOccurrence, ...]:
    length = (
        result.attempted_sequence.length
        if result.attempted_sequence is not None
        else 0
    )
    if position < 0 or position >= length:
        return ()
    return result.provenance_at(position)


def _actual_values_match(
    parsed: RObject,
    sequence: CompactSequence,
) -> int | None:
    """Actually expand with the current reader when the size is moderate."""
    if sequence.length > READBACK_EXPAND_LIMIT:
        return None
    constructor = DEFAULT_ALTREP_MAP[b"compact_intseq"]
    _info, values = constructor(parsed.value[1])
    actual = np.asarray(values)
    limit = min(sequence.length, int(actual.shape[0]))
    for position in range(limit):
        if int(actual[position]) != sequence.value_at_position(position):
            return position
    if int(actual.shape[0]) != sequence.length:
        return limit
    return None


def _verify_sequence(
    sequence: CompactSequence,
    *,
    result: ReconciliationResult | None = None,
    parsed: RObject | None = None,
) -> ReadbackResult:
    if parsed is None:
        data = compact_intseq_rds_bytes(sequence)
        parsed = parse_data(
            data,
            expand_altrep=False,
            extension=".rds",
        ).object
    stored_length, actual_start, actual_step = read_compact_intseq_state(
        parsed,
    )
    actual_length = _current_reader_length(
        stored_length,
        actual_start,
        actual_step,
    )
    position = _actual_values_match(parsed, sequence)
    if position is not None:
        actual_length = min(actual_length, sequence.length)
    else:
        position = _first_readback_difference(
            sequence,
            actual_length,
            actual_start,
            actual_step,
        )
    if position is None:
        return ReadbackResult(
            handoffable=True,
            expected_length=sequence.length,
            readback_length=actual_length,
        )

    expected = (
        sequence.value_at_position(position)
        if position < sequence.length
        else None
    )
    observed = (
        actual_start + actual_step * position
        if position < actual_length
        else None
    )
    source = () if result is None else _readback_source(result, position)
    reason = (
        f"current rdata reads {actual_length} of {sequence.length} "
        f"positions; first error at output position {position}"
    )
    return ReadbackResult(
        handoffable=False,
        expected_length=sequence.length,
        readback_length=actual_length,
        first_error=ReadbackFailure(
            position=position,
            expected=expected,
            observed=observed,
            source=source,
            reason=reason,
        ),
    )


def _verify_readback(result: ReconciliationResult) -> ReadbackResult:
    if result.sequence is None:
        msg = "cannot verify a missing sequence"
        raise ReadbackError(msg)
    return _verify_sequence(result.sequence, result=result)


def describe_readback(result: ReconciliationResult) -> str | None:
    """Human-readable first read-back failure, including its source."""
    failure = result.first_readback_error
    if failure is None:
        return None
    source = (
        "unknown source"
        if not failure.source
        else "; ".join(
            f"{occurrence.column}[{occurrence.original_position}] "
            f"(window at {occurrence.window_position}, "
            f"version {occurrence.version})"
            for occurrence in failure.source
        )
    )
    expected = "absent" if failure.expected is None else failure.expected
    observed = "absent" if failure.observed is None else failure.observed
    return (
        f"first read-back error at output position {failure.position}: "
        f"expected {expected}, read {observed}, source {source}"
    )


def write_compact_intseq_rds(
    path: os_types.PathLike[Any] | str,
    data: CompactSequence | ReconciliationResult,
    *,
    file_format: FileFormat = "xdr",
    compression: Compression = "gzip",
    overwrite: bool = True,
    verify: bool = True,
) -> ReadbackResult:
    """Write a true compact_intseq RDS, refusing anything not handoffable.

    Args:
        path: Output RDS path.
        data: Lazy sequence or a signed reconciliation result.
        file_format: R serialization format.
        compression: RDS compression.
        overwrite: Whether an existing file may be replaced.
        verify: Check the written artifact with the current rdata reader.

    Returns:
        Read-back result for the artifact.

    Raises:
        UnsignableError: If the artifact is not handoffable or the read-back
            fails.
        TypeError: If ``data`` is of an unsupported type.
    """
    sequence: CompactSequence
    result: ReconciliationResult | None
    if isinstance(data, ReconciliationResult):
        result = data
        if data.error is not None:
            raise data.error
        if data.sequence is None or not data.signable:
            msg = data.reason or "reconciliation is not signable"
            raise UnsignableError(msg)
        sequence = data.sequence
    elif isinstance(data, CompactSequence):
        result = None
        sequence = data
    else:
        msg = (
            "expected CompactSequence or ReconciliationResult, "
            f"got {type(data)}"
        )
        raise TypeError(msg)

    target = Path(path)
    if target.exists() and not overwrite:
        msg = f"refusing to overwrite existing file: {target}"
        raise UnsignableError(msg)

    target.parent.mkdir(parents=True, exist_ok=True)
    unparse_file(
        target,
        compact_intseq_to_r_data(sequence),
        file_type="rds",
        file_format=file_format,
        compression=compression,
    )

    written = parse_data(
        target.read_bytes(),
        expand_altrep=False,
        extension=".rds",
    ).object
    check = _verify_sequence(
        sequence,
        result=result,
        parsed=written,
    )
    if result is not None and result.signable:
        result.readback = check
        if not check.handoffable:
            failure = check.first_error
            assert failure is not None
            result.attempted_sequence = sequence
            result.sequence = None
            result.signable = False
            result.reason = (
                f"written artifact reads only {check.readback_length} of "
                f"{check.expected_length} positions; first error at output "
                f"position {failure.position}"
            )
            result.error = ReadbackError(result.reason)

    if verify and not check.handoffable:
        failure = check.first_error
        assert failure is not None
        msg = (
            f"written artifact is not handoffable: {check.readback_length} of "
            f"{check.expected_length} positions read back; first error at "
            f"output position {failure.position}"
        )
        raise ReadbackError(msg)

    return check


def write_compact_intseq(
    path: os_types.PathLike[Any] | str,
    data: CompactSequence | ReconciliationResult,
    *,
    file_format: FileFormat = "xdr",
    compression: Compression = "gzip",
    overwrite: bool = True,
    verify: bool = True,
) -> ReadbackResult:
    """Alias for :func:`write_compact_intseq_rds`."""
    return write_compact_intseq_rds(
        path,
        data,
        file_format=file_format,
        compression=compression,
        overwrite=overwrite,
        verify=verify,
    )


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


class UnsignedCatalog:
    """On-demand query catalog for reconciliations that cannot be signed.

    The catalog stores windows, samples, and the typed reason.  Values and
    provenance are calculated on demand; no window is ever expanded.
    """

    def __init__(
        self,
        directory: os_types.PathLike[Any] | str,
        *,
        catalog_id: str | None = None,
    ) -> None:
        """Create a catalog handle in ``directory``."""
        self.directory = Path(directory)
        self.catalog_id = (
            catalog_id
            if catalog_id is not None
            else f"{uuid.uuid4().hex}"
        )
        self.path = self.directory / f"{self.catalog_id}.json"

    def write(
        self,
        result: ReconciliationResult,
        *,
        replace: bool = False,
    ) -> Path:
        """Write an unsignable reconciliation to the catalog."""
        if result.signable or result.can_handoff:
            msg = "signable reconciliations belong in an RDS, not here"
            raise UnsignableError(msg)
        if self.path.exists() and not replace:
            msg = f"catalog entry already exists: {self.path}"
            raise UnsignableError(msg)

        self.directory.mkdir(parents=True, exist_ok=True)
        payload = self.to_payload(result)
        suffix = uuid.uuid4().hex
        temporary = (
            self.directory / f".{self.catalog_id}.{suffix}.tmp"
        )
        try:
            temporary.write_text(
                json.dumps(payload, indent=2, sort_keys=True),
                encoding="utf-8",
            )
            temporary.replace(self.path)
        finally:
            if temporary.exists():
                temporary.unlink()
        return self.path

    def to_payload(self, result: ReconciliationResult) -> dict[str, Any]:
        """Build the JSON payload for a reconciliation."""
        attempted = (
            None
            if result.attempted_sequence is None
            else result.attempted_sequence.to_dict()
        )
        payload: dict[str, Any] = {
            "format": CATALOG_FORMAT,
            "id": self.catalog_id,
            "created_at": _utc_now(),
            "signable": result.signable,
            "can_handoff": result.can_handoff,
            "reason": result.reason,
            "error_type": (
                None if result.error is None else type(result.error).__name__
            ),
            "windows": [window.to_dict() for window in result.windows],
            "samples": [sample.to_dict() for sample in result.samples],
            "attempted_sequence": attempted,
            "failed_sequences": list(result.failed_sequences),
        }
        sequence = result.sequence or result.attempted_sequence
        if sequence is not None:
            provenance = self._provenance_for(sequence, result.windows)
            payload["signed"] = {
                "sequence": sequence.to_dict(),
                "signable": result.signable,
                "provenance": [
                    interval.to_dict() for interval in provenance[0]
                ],
                "ambiguous": [
                    item.to_dict() for item in provenance[1]
                ],
            }
        return payload

    @staticmethod
    def _provenance_for(
        sequence: CompactSequence,
        windows: tuple[Window, ...],
    ) -> tuple[
        tuple[ProvenanceInterval, ...],
        tuple[AmbiguousProvenance, ...],
    ]:
        chosen: dict[int, list[_Candidate]] = {}
        for window in windows:
            chosen[window.position] = [
                candidate
                for candidate in (
                    _Candidate(window=window, ticket=ticket)
                    for ticket in window.tickets
                )
                if candidate.sequence_key() == (
                    sequence.start,
                    sequence.step,
                )
            ]
        return _build_provenance(windows, chosen)

    def load(self) -> ReconciliationResult:
        """Load an entry back into a lazy reconciliation result."""
        if not self.path.exists():
            msg = f"catalog entry does not exist: {self.path}"
            raise FileNotFoundError(msg)
        payload = json.loads(self.path.read_text(encoding="utf-8"))
        if payload.get("format") != CATALOG_FORMAT:
            msg = f"unsupported catalog format: {payload.get('format')}"
            raise ValueError(msg)
        return _result_from_payload(payload)

    def value_at(self, position: int) -> int | None:
        """Value at an output position, calculated on demand."""
        return self.load().value_at(position)

    def provenance_at(self, position: int) -> tuple[SourceOccurrence, ...]:
        """All provenance occurrences at an output position."""
        return self.load().provenance_at(position)

    def iter_occurrences(
        self,
        start: int | None = None,
        stop: int | None = None,
    ) -> Iterator[SourceOccurrence]:
        """Lazily iterate provenance over an output interval."""
        return self.load().iter_occurrences(start, stop)


class UnsignedCatalogDirectory:
    """Directory of on-demand unsigned reconciliation entries."""

    def __init__(self, directory: os_types.PathLike[Any] | str) -> None:
        """Create a directory of catalog entries."""
        self.directory = Path(directory)

    def put(
        self,
        result: ReconciliationResult,
        *,
        catalog_id: str | None = None,
        replace: bool = False,
    ) -> Path:
        """Write one unsignable reconciliation and return its path."""
        catalog = UnsignedCatalog(
            self.directory,
            catalog_id=catalog_id,
        )
        return catalog.write(result, replace=replace)

    def entry(self, catalog_id: str) -> UnsignedCatalog:
        """Return a handle for one catalog entry."""
        return UnsignedCatalog(
            self.directory,
            catalog_id=catalog_id,
        )

    def ids(self) -> tuple[str, ...]:
        """List catalog entry identifiers."""
        if not self.directory.exists():
            return ()
        return tuple(
            sorted(path.stem for path in self.directory.glob("*.json")),
        )

    def __iter__(self) -> Iterator[UnsignedCatalog]:
        """Iterate over catalog entries."""
        return (
            self.entry(catalog_id) for catalog_id in self.ids()
        )


def write_unsigned_catalog(
    directory: os_types.PathLike[Any] | str,
    result: ReconciliationResult,
    *,
    catalog_id: str | None = None,
    replace: bool = False,
) -> Path:
    """Write an unsignable reconciliation to the on-demand catalog."""
    return UnsignedCatalogDirectory(directory).put(
        result,
        catalog_id=catalog_id,
        replace=replace,
    )


def deliver(
    path: os_types.PathLike[Any] | str,
    result: ReconciliationResult,
    *,
    unsigned_directory: os_types.PathLike[Any] | str | None = None,
    catalog_id: str | None = None,
    file_format: FileFormat = "xdr",
    compression: Compression = "gzip",
    overwrite: bool = True,
) -> ReadbackResult | Path:
    """Deliver a signable RDS or a lazy catalog query entry.

    A signable result that has not yet been read back is verified first, so
    read-back truncation always routes to the unsigned catalog.
    """
    if result.signable and result.sequence is not None:
        sequence = result.sequence
        if result.readback is None:
            result.attempted_sequence = sequence
            result.readback = _verify_readback(result)
            if not result.readback.handoffable:
                failure = result.readback.first_error
                assert failure is not None
                error = ReadbackError(
                    "current rdata reads only "
                    f"{result.readback.readback_length} of "
                    f"{result.readback.expected_length} positions; first "
                    f"error at output position {failure.position}",
                )
                result.sequence = None
                result.signable = False
                result.reason = str(error)
                result.error = error
        if result.can_handoff:
            return write_compact_intseq_rds(
                path,
                result,
                file_format=file_format,
                compression=compression,
                overwrite=overwrite,
            )
    if unsigned_directory is None:
        result.raise_if_unsignable()
        msg = "unsignable result requires unsigned_directory"
        raise UnsignableError(msg)
    return write_unsigned_catalog(
        unsigned_directory,
        result,
        catalog_id=catalog_id,
    )


def _result_from_payload(payload: Mapping[str, Any]) -> ReconciliationResult:
    windows = tuple(
        Window.from_dict(window) for window in payload["windows"]
    )
    samples = tuple(
        SampleCell.from_dict(sample) for sample in payload.get("samples", ())
    )
    signed = payload.get("signed")
    sequence: CompactSequence | None = None
    provenance: tuple[ProvenanceInterval, ...] = ()
    ambiguous: tuple[AmbiguousProvenance, ...] = ()
    signable = bool(payload["signable"])
    if isinstance(signed, Mapping):
        if "sequence" in signed:
            sequence = CompactSequence.from_dict(signed["sequence"])
        if "signable" in signed:
            signable = bool(signed["signable"])
        provenance = tuple(
            ProvenanceInterval(
                start=item["start"],
                length=item["length"],
                column=item["column"],
                original_position_start=item["original_position_start"],
                original_position_step=item["original_position_step"],
                window_position=item["window_position"],
                version=item["version"],
            )
            for item in signed.get("provenance", ())
        )
        ambiguous = tuple(
            AmbiguousProvenance(
                start=item["start"],
                length=item["length"],
                window_position=item["window_position"],
                alternatives=tuple(
                    SourceTicket.from_dict(ticket)
                    for ticket in item["alternatives"]
                ),
                reason=item.get("reason", "multiple sources"),
            )
            for item in signed.get("ambiguous", ())
        )
    attempted = payload.get("attempted_sequence")
    attempted_sequence = (
        None
        if attempted is None
        else CompactSequence.from_dict(attempted)
    )
    failed_sequences = tuple(
        (int(item[0]), int(item[1]))
        for item in payload.get("failed_sequences", ())
    )
    return ReconciliationResult(
        sequence=sequence,
        signable=signable,
        reason=payload.get("reason"),
        provenance=provenance,
        ambiguous=ambiguous,
        windows=windows,
        samples=samples,
        readback=None,
        attempted_sequence=attempted_sequence,
        failed_sequences=failed_sequences,
    )

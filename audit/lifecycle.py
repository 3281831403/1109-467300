# Copyright (c) 2026. Offline diagnostic toolkit for page-billing audits.
"""The single allowed lifecycle record shared by every report.

The ledger turns raw samples into per-item attestations. Two attestation
strengths exist:

* ``stable``   -- the value was read inside a signed stable interval and is
  attested for *every* instant of that interval;
* ``instant``  -- the value is only attested at some legal read instant inside
  a window. Several instant readings can describe one real moment only when
  their windows share that moment. They are never auto-merged into a snapshot.

Readings that straddle an exit / mapping change / reclaim without a per-item
read window are quarantined: they prove nothing and never enter a bound.
"""

from __future__ import annotations

from dataclasses import dataclass
from dataclasses import field

from .schema import AuditInput
from .schema import Reading
from .schema import Sample
from .schema import Window


STABLE = "stable"
INSTANT = "instant"


@dataclass(frozen=True)
class Attestation:
    """A counter value attested on an interval with a known strength."""

    process: str
    mapping: str
    counters: dict[str, float | int]
    window: Window
    strength: str
    sample_id: str
    note: str = ""

    def covers(self, instant: float) -> bool:
        return self.window.contains(instant)


@dataclass(frozen=True)
class Quarantine:
    sample_id: str
    process: str
    mapping: str
    reason: str


@dataclass(frozen=True)
class LifecycleEvent:
    sample_id: str
    process: str
    kind: str
    at: float
    mapping: str | None


@dataclass
class LifecycleLedger:
    attestations: list[Attestation] = field(default_factory=list)
    quarantined: list[Quarantine] = field(default_factory=list)
    events: list[LifecycleEvent] = field(default_factory=list)

    @classmethod
    def build(cls, archive: AuditInput) -> "LifecycleLedger":
        ledger = cls()
        for sample in archive.samples:
            ledger._ingest(archive, sample)
        ledger.attestations.sort(key=lambda item: (item.window.start, item.process))
        ledger.events.sort(key=lambda event: event.at)
        return ledger

    def _ingest(self, archive: AuditInput, sample: Sample) -> None:
        disruptive = {
            (event.get("process"), event.get("mapping")): event
            for event in sample.events
        }
        for raw_event in sample.events:
            self.events.append(
                LifecycleEvent(
                    sample_id=sample.sample_id,
                    process=str(raw_event["process"]),
                    kind=str(raw_event["event"]),
                    at=float(raw_event["at"]),
                    mapping=raw_event.get("mapping"),
                )
            )
        for reading in sample.readings:
            reason = self._quarantine_reason(sample, reading, disruptive)
            if reason is not None:
                self.quarantined.append(
                    Quarantine(
                        sample_id=sample.sample_id,
                        process=reading.process,
                        mapping=reading.mapping,
                        reason=reason,
                    )
                )
                continue
            window, strength = self._attestation_window(archive, sample, reading)
            if window is None:
                self.quarantined.append(
                    Quarantine(
                        sample_id=sample.sample_id,
                        process=reading.process,
                        mapping=reading.mapping,
                        reason="no overlapping live interval",
                    )
                )
                continue
            self.attestations.append(
                Attestation(
                    process=reading.process,
                    mapping=reading.mapping,
                    counters=dict(reading.as_counters()),
                    window=window,
                    strength=strength,
                    sample_id=sample.sample_id,
                    note=reading.note,
                )
            )

    @staticmethod
    def _quarantine_reason(
        sample: Sample,
        reading: Reading,
        disruptive: dict[tuple[str | None, str | None], dict],
    ) -> str | None:
        if sample.signed_stable or reading.read_window is not None:
            return None
        if not sample.events:
            return None
        for (process, mapping) in disruptive:
            process_hit = process is None or process == reading.process
            mapping_hit = mapping is None or mapping == reading.mapping
            if process_hit and mapping_hit:
                return (
                    "sample spans exit/mapping change/reclaim and the reading "
                    "keeps no per-item read window"
                )
        return None

    def _attestation_window(
        self,
        archive: AuditInput,
        sample: Sample,
        reading: Reading,
    ) -> tuple[Window | None, str]:
        process = archive.process_map[reading.process]
        if sample.signed_stable:
            assert sample.stable_window is not None
            window = sample.stable_window.intersection(process.lifetime)
            return window, STABLE
        if reading.read_window is not None:
            window = reading.read_window.intersection(sample.window)
            window = window.intersection(process.lifetime) if window else None
            return window, INSTANT
        return sample.window.intersection(process.lifetime), INSTANT

    def attestations_at(self, instant: float) -> list[Attestation]:
        """All readings that can legally be read at ``instant`` together."""
        return [item for item in self.attestations if item.covers(instant)]

    def segments(self) -> list[tuple[float, float]]:
        """Elementary timeline slices cut by every attestation boundary."""
        points = set()
        for item in self.attestations:
            points.add(item.window.start)
            points.add(item.window.end)
        ordered = sorted(points)
        return [
            (left, right)
            for left, right in zip(ordered, ordered[1:])
            if left < right
        ]

# Copyright (c) 2026. Offline diagnostic toolkit for page-billing audits.
"""Intake schema for archived memory measurements.

The schema is the single contract every report shares ("same allowed
lifecycle record"). It deliberately models the limitations of real
psutil/PSS archives:

* a process identity is ``(pid, create_time)`` -- a reused PID with a new
  ``create_time`` is a different process and samples must never be merged;
* every reading carries the sample window in which it was actually read,
  optionally narrowed by a per-item read window;
* readings made inside a *signed stable interval* are valid for the whole
  interval, not only at the read instant;
* a reading that straddles a process exit, mapping change or reclaim without
  a per-item read window is unverifiable and is quarantined;
* one measurement may be page-precision only, in which case "a shared page
  is being reclaimed" and "a whole new page appeared" stay as two branches.
"""

from __future__ import annotations

import dataclasses
import json
import pathlib
from dataclasses import dataclass
from dataclasses import field
from typing import Any


class SchemaError(ValueError):
    """Raised when an archive violates the intake contract."""


_VALID_ROUNDING = ("floor", "half-up", "ceil", "none")
_VALID_PRECISION = ("exact", "page")
_VALID_KINDS = ("private", "shared", "unknown")


@dataclass(frozen=True)
class Window:
    """Half-open interval ``[start, end)`` on a shared monotonic clock."""

    start: float
    end: float

    def __post_init__(self) -> None:
        if self.start > self.end:
            raise SchemaError(f"window starts after it ends: {self}")

    @property
    def duration(self) -> float:
        return self.end - self.start

    def intersects(self, other: "Window") -> bool:
        return self.start < other.end and other.start < self.end

    def intersection(self, other: "Window") -> "Window | None":
        start = max(self.start, other.start)
        end = min(self.end, other.end)
        if start >= end:
            return None
        return Window(start, end)

    def contains(self, instant: float) -> bool:
        return self.start <= instant < self.end


@dataclass(frozen=True)
class ProcessRecord:
    """A process incarnation. PID alone is never an identity."""

    pid: int
    create_time: float
    display: str = ""
    exit_time: float | None = None

    @property
    def key(self) -> str:
        return f"{self.pid}@{self.create_time}"

    @property
    def lifetime(self) -> Window:
        # Open-ended lifetimes use +inf; the ledger clips against observations.
        return Window(self.create_time, self.exit_time or float("inf"))


@dataclass(frozen=True)
class MappingRecord:
    """A registered mapping.

    ``page_precision == "page"`` marks archives only accurate to a whole
    page, where reclaim of a shared mapping and arrival of a new page are
    indistinguishable.
    """

    mapping_id: str
    kind: str = "unknown"
    page_precision: str = "exact"

    def __post_init__(self) -> None:
        if self.kind not in _VALID_KINDS:
            raise SchemaError(f"bad mapping kind {self.kind!r}")
        if self.page_precision not in _VALID_PRECISION:
            raise SchemaError(f"bad precision {self.page_precision!r}")


@dataclass(frozen=True)
class Reading:
    """One archived counter read for one (process, mapping) pair."""

    process: str
    mapping: str
    uss_pages: float | None = None
    pss_pages: float | None = None
    rss_pages: float | None = None
    # Present only for page-precision archives: the single rounded counter.
    page_rounded_pages: int | None = None
    read_window: Window | None = None
    note: str = ""

    @property
    def counters(self) -> tuple[str, ...]:
        names = []
        for name in ("uss_pages", "pss_pages", "rss_pages", "page_rounded_pages"):
            if getattr(self, name) is not None:
                names.append(name)
        return tuple(names)

    def as_counters(self) -> dict[str, float | int]:
        return {name: getattr(self, name) for name in self.counters}


@dataclass(frozen=True)
class Sample:
    """One sampling pass.

    A pass need not cover every process. ``signed_stable`` plus
    ``stable_window`` records the signed interval on which every item read
    inside it stays valid. Items may narrow their own validity with a
    per-item read window.
    """

    sample_id: str
    window: Window
    signed_stable: bool
    stable_window: Window | None
    readings: tuple[Reading, ...]
    # Process exits / mapping changes / reclaims observed during the pass.
    # Each entry is ``{"process": key, "event": "exit|mapping_change|reclaim",
    # "at": float, "mapping": id|None}``.
    events: tuple[dict[str, Any], ...] = ()

    def __post_init__(self) -> None:
        if self.signed_stable and self.stable_window is None:
            raise SchemaError(
                f"signed-stable sample {self.sample_id} needs a stable_window"
            )


@dataclass(frozen=True)
class AuditInput:
    """The complete, self-contained archive for one audit."""

    page_size: int
    share_rounding: str
    # Minimum/maximum number of processes outside the billing group that may
    # still hold a registered shared page (the prompt allows one or two).
    external_sharers_min: int
    external_sharers_max: int
    group: tuple[str, ...]
    processes: tuple[ProcessRecord, ...]
    mappings: tuple[MappingRecord, ...]
    samples: tuple[Sample, ...]
    # Optional chargeable-page quota, used for overage verdicts.
    quota_pages: int | None = None
    report_instants: tuple[float, ...] = ()

    def __post_init__(self) -> None:
        if self.page_size <= 0:
            raise SchemaError("page_size must be positive")
        if self.share_rounding not in _VALID_ROUNDING:
            raise SchemaError(f"bad share_rounding {self.share_rounding!r}")
        if not (0 <= self.external_sharers_min <= self.external_sharers_max):
            raise SchemaError("external sharer range is inconsistent")
        keys = {proc.key for proc in self.processes}
        if len(keys) != len(self.processes):
            raise SchemaError("duplicate (pid, create_time) identities")
        if not set(self.group) <= keys:
            raise SchemaError("billing group names an unknown process")
        map_ids = {m.mapping_id for m in self.mappings}
        if len(map_ids) != len(self.mappings):
            raise SchemaError("duplicate mapping ids")
        seen_samples = set()
        for sample in self.samples:
            if sample.sample_id in seen_samples:
                raise SchemaError(f"duplicate sample id {sample.sample_id}")
            seen_samples.add(sample.sample_id)
            for reading in sample.readings:
                if reading.process not in keys:
                    raise SchemaError(
                        f"{sample.sample_id}: unknown process {reading.process}"
                    )
                if reading.mapping not in map_ids:
                    raise SchemaError(
                        f"{sample.sample_id}: unknown mapping {reading.mapping}"
                    )
                if reading.read_window is not None:
                    overlap = reading.read_window.intersection(sample.window)
                    if overlap is None:
                        raise SchemaError(
                            f"{sample.sample_id}/{reading.process}/"
                            f"{reading.mapping}: read window outside sample"
                        )
                if not reading.counters:
                    raise SchemaError(
                        f"{sample.sample_id}/{reading.process}/"
                        f"{reading.mapping}: reading has no counters"
                    )

    @property
    def process_map(self) -> dict[str, ProcessRecord]:
        return {proc.key: proc for proc in self.processes}

    @property
    def mapping_map(self) -> dict[str, MappingRecord]:
        return {m.mapping_id: m for m in self.mappings}


def _window(raw: dict[str, Any] | None) -> Window | None:
    if raw is None:
        return None
    return Window(float(raw["start"]), float(raw["end"]))


def _reading(raw: dict[str, Any]) -> Reading:
    return Reading(
        process=str(raw["process"]),
        mapping=str(raw["mapping"]),
        uss_pages=raw.get("uss_pages"),
        pss_pages=raw.get("pss_pages"),
        rss_pages=raw.get("rss_pages"),
        page_rounded_pages=raw.get("page_rounded_pages"),
        read_window=_window(raw.get("read_window")),
        note=str(raw.get("note", "")),
    )


def _sample(raw: dict[str, Any]) -> Sample:
    return Sample(
        sample_id=str(raw["sample_id"]),
        window=Window(
            float(raw["window"]["start"]), float(raw["window"]["end"])
        ),
        signed_stable=bool(raw.get("signed_stable", False)),
        stable_window=_window(raw.get("stable_window")),
        readings=tuple(_reading(item) for item in raw.get("readings", ())),
        events=tuple(dict(event) for event in raw.get("events", ())),
    )


def load_input(path: str | pathlib.Path) -> AuditInput:
    """Load and validate an archive from JSON."""
    with open(path, encoding="utf-8") as handle:
        raw = json.load(handle)
    return from_dict(raw)


def from_dict(raw: dict[str, Any]) -> AuditInput:
    processes = tuple(
        ProcessRecord(
            pid=int(item["pid"]),
            create_time=float(item["create_time"]),
            display=str(item.get("display", "")),
            exit_time=(
                float(item["exit_time"]) if item.get("exit_time") is not None
                else None
            ),
        )
        for item in raw.get("processes", ())
    )
    mappings = tuple(
        MappingRecord(
            mapping_id=str(item["mapping_id"]),
            kind=str(item.get("kind", "unknown")),
            page_precision=str(item.get("page_precision", "exact")),
        )
        for item in raw.get("mappings", ())
    )
    samples = tuple(_sample(item) for item in raw.get("samples", ()))
    instants = tuple(float(value) for value in raw.get("report_instants", ()))
    quota = raw.get("quota_pages")
    return AuditInput(
        page_size=int(raw["page_size"]),
        share_rounding=str(raw.get("share_rounding", "floor")),
        external_sharers_min=int(raw.get("external_sharers_min", 0)),
        external_sharers_max=int(raw.get("external_sharers_max", 0)),
        group=tuple(str(key) for key in raw["billing_group"]),
        processes=processes,
        mappings=mappings,
        samples=samples,
        quota_pages=None if quota is None else int(quota),
        report_instants=instants,
    )


def to_dict(archive: AuditInput) -> dict[str, Any]:
    """Serialise back to plain JSON-friendly data."""

    def window(value: Window | None) -> dict[str, float] | None:
        if value is None:
            return None
        return {"start": value.start, "end": value.end}

    return {
        "page_size": archive.page_size,
        "share_rounding": archive.share_rounding,
        "external_sharers_min": archive.external_sharers_min,
        "external_sharers_max": archive.external_sharers_max,
        "billing_group": list(archive.group),
        "quota_pages": archive.quota_pages,
        "report_instants": list(archive.report_instants),
        "processes": [
            {
                "pid": proc.pid,
                "create_time": proc.create_time,
                "display": proc.display,
                "exit_time": proc.exit_time,
            }
            for proc in archive.processes
        ],
        "mappings": [
            {
                "mapping_id": m.mapping_id,
                "kind": m.kind,
                "page_precision": m.page_precision,
            }
            for m in archive.mappings
        ],
        "samples": [
            {
                "sample_id": sample.sample_id,
                "window": window(sample.window),
                "signed_stable": sample.signed_stable,
                "stable_window": window(sample.stable_window),
                "events": [dict(event) for event in sample.events],
                "readings": [
                    {
                        "process": reading.process,
                        "mapping": reading.mapping,
                        "uss_pages": reading.uss_pages,
                        "pss_pages": reading.pss_pages,
                        "rss_pages": reading.rss_pages,
                        "page_rounded_pages": reading.page_rounded_pages,
                        "read_window": window(reading.read_window),
                        "note": reading.note,
                    }
                    for reading in sample.readings
                ],
            }
            for sample in archive.samples
        ],
    }

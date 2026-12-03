"""Versioned batch store: correction log, windowed reports and diffs.

A batch folds its correction events into immutable versions, so any
published or signed-off version stays re-queryable forever.  Querying uses
arbitrary time sub-windows and reports, per device, every valid interval
and the total in the chosen temperature-difference x time unit, together
with covered and unknown seconds.  ``diff`` compares two versions and
attributes changes to the segments that depend on the changed inputs;
segments (and whole devices) that do not depend on them are reported
unchanged.
"""
from __future__ import annotations

from dataclasses import dataclass

import quantities as pq

from .integrate import clip_ramp, overdose_area, zero_area
from .model import RegisterSample, as_time, seconds
from .timeline import Ramp

CANONICAL_AREA_UNIT = "s*degC"
DEFAULT_REPORT_UNIT = "degC*min"


@dataclass(frozen=True)
class SegmentReport:
    """One valid interval (ramp) or one un-computable stretch (gap),
    clipped to the query window.  ``inputs`` lists the original
    observations the interval was computed from, so it can be re-checked
    against the raw sampling."""

    device_id: str
    kind: str  # "ramp" | "gap"
    t0: pq.Quantity
    t1: pq.Quantity
    area: pq.Quantity  # in the report unit; zero for gaps
    inputs: tuple
    reason: str = None

    def key(self, unit=CANONICAL_AREA_UNIT):
        return (
            self.kind,
            round(seconds(self.t0), 9),
            round(seconds(self.t1), 9),
            round(float(self.area.rescale(unit).magnitude), 9),
            self.reason,
            tuple(sorted(self.inputs)),
        )


@dataclass(frozen=True)
class DeviceReport:
    device_id: str
    segments: tuple
    total_area: pq.Quantity  # in the report unit
    covered_seconds: float  # seconds backed by computable ramps
    unknown_seconds: float  # seconds without extrapolation basis


@dataclass(frozen=True)
class WindowReport:
    batch_id: str
    version: int
    t0: pq.Quantity
    t1: pq.Quantity
    setpoint: pq.Quantity
    report_unit: str
    devices: dict  # device_id -> DeviceReport


@dataclass(frozen=True)
class DeviceDiff:
    device_id: str
    area_before: pq.Quantity
    area_after: pq.Quantity
    area_delta: pq.Quantity
    covered_before: float
    covered_after: float
    unknown_before: float
    unknown_after: float
    affected_inputs: frozenset
    changed_segments: tuple  # after-state segments depending on changed inputs
    removed_segments: tuple  # before-state segments depending on changed inputs
    unchanged_ok: bool  # segments off the changed inputs are bit-identical

    @property
    def covered_delta(self):
        return self.covered_after - self.covered_before

    @property
    def unknown_delta(self):
        return self.unknown_after - self.unknown_before


@dataclass(frozen=True)
class WindowDiff:
    batch_id: str
    version_before: int
    version_after: int
    t0: pq.Quantity
    t1: pq.Quantity
    report_unit: str
    devices: dict  # device_id -> DeviceDiff


class _Version:
    __slots__ = ("number", "devices")

    def __init__(self, number, devices):
        self.number = number
        self.devices = devices  # device_id -> DeviceState (immutable, shared)


class Batch:
    """One published oven batch with its append-only correction log."""

    def __init__(self, batch_id):
        self.batch_id = batch_id
        self._events = []
        self._versions = [_Version(0, {})]
        self._signed = set()

    # -- correction log --------------------------------------------------------

    @property
    def version(self):
        return len(self._versions) - 1

    @property
    def events(self):
        return tuple(self._events)

    def apply(self, event, sign=False):
        """Append a correction event; returns the new version number."""
        from .timeline import DeviceState

        prev = self._versions[-1]
        devices = dict(prev.devices)
        state = devices.get(event.device_id, DeviceState())
        devices[event.device_id] = state.apply(event)
        self._events.append(event)
        self._versions.append(_Version(len(self._versions), devices))
        if sign:
            self._signed.add(self.version)
        return self.version

    def sign(self, version=None):
        version = self.version if version is None else version
        self._check_version(version)
        self._signed.add(version)

    def is_signed(self, version):
        return version in self._signed

    def observation(self, target_id):
        """Fetch an original observation (sample or zero epoch) by id."""
        for event in self._events:
            if isinstance(event, RegisterSample) and event.sample.sample_id == target_id:
                return event.sample
            if hasattr(event, "epoch") and event.epoch.epoch_id == target_id:
                return event.epoch
        raise KeyError(target_id)

    # -- queries ---------------------------------------------------------------

    def _check_version(self, version):
        if not 0 <= version <= self.version:
            raise ValueError(f"no version {version}; have 0..{self.version}")

    def query(self, t0, t1, setpoint, report_unit=DEFAULT_REPORT_UNIT, version=None):
        version = self.version if version is None else version
        self._check_version(version)
        w0, w1 = as_time(t0), as_time(t1)
        if not seconds(w1) > seconds(w0):
            raise ValueError("window end must be after window start")
        state = self._versions[version]
        devices = {
            device_id: self._device_report(
                device_id, device_state, w0, w1, setpoint, report_unit
            )
            for device_id, device_state in sorted(state.devices.items())
            if device_state.kind is not None
        }
        return WindowReport(
            self.batch_id, version, w0, w1, setpoint, report_unit, devices
        )

    @staticmethod
    def _device_report(device_id, state, w0, w1, setpoint, report_unit):
        zero = zero_area(setpoint).rescale(report_unit)
        pieces = []
        covered = 0.0
        unknown = 0.0
        cursor = w0

        def add_gap(t_start, t_end, reason, inputs=()):
            nonlocal unknown
            pieces.append(
                SegmentReport(
                    device_id, "gap", t_start, t_end, zero, tuple(inputs), reason
                )
            )
            unknown += seconds(t_end) - seconds(t_start)

        for seg in state.segments():
            if seconds(seg.t1) <= seconds(w0) or seconds(seg.t0) >= seconds(w1):
                continue
            if seconds(seg.t0) > seconds(cursor):
                add_gap(cursor, seg.t0, "no-samples")
            lo = cursor if seconds(cursor) >= seconds(seg.t0) else seg.t0
            hi = seg.t1 if seconds(seg.t1) <= seconds(w1) else w1
            if isinstance(seg, Ramp):
                ct0, cT0, ct1, cT1 = clip_ramp(seg.t0, seg.T0, seg.t1, seg.T1, lo, hi)
                area = overdose_area(ct0, cT0, ct1, cT1, setpoint).rescale(report_unit)
                pieces.append(
                    SegmentReport(
                        device_id, "ramp", ct0, ct1, area, tuple(sorted(seg.inputs))
                    )
                )
                covered += seconds(ct1) - seconds(ct0)
            else:
                add_gap(lo, hi, seg.reason, tuple(sorted(seg.inputs)))
            if seconds(hi) > seconds(cursor):
                cursor = hi
        if seconds(cursor) < seconds(w1):
            add_gap(cursor, w1, "no-samples")

        total = zero_area(setpoint)
        for piece in pieces:
            total = total + piece.area
        return DeviceReport(
            device_id,
            tuple(pieces),
            total.rescale(report_unit),
            covered,
            unknown,
        )

    # -- diffs -----------------------------------------------------------------

    def diff(self, version_before, version_after, t0, t1, setpoint,
             report_unit=DEFAULT_REPORT_UNIT):
        self._check_version(version_before)
        self._check_version(version_after)
        if not version_before < version_after:
            raise ValueError("version_before must be older than version_after")
        before = self.query(t0, t1, setpoint, report_unit, version_before)
        after = self.query(t0, t1, setpoint, report_unit, version_after)
        affected = frozenset().union(
            *(e.affected_ids for e in self._events[version_before:version_after])
        )
        touched_devices = {
            e.device_id for e in self._events[version_before:version_after]
        }
        devices = {}
        for device_id in sorted(set(before.devices) | set(after.devices)):
            old = before.devices.get(device_id)
            new = after.devices.get(device_id)
            devices[device_id] = self._device_diff(
                device_id, old, new, report_unit,
                affected if device_id in touched_devices else frozenset(),
            )
        return WindowDiff(
            self.batch_id, version_before, version_after,
            before.t0, before.t1, report_unit, devices,
        )

    @staticmethod
    def _device_diff(device_id, old, new, report_unit, affected):
        old_segments = old.segments if old else ()
        new_segments = new.segments if new else ()
        zero = zero_area(pq.Quantity(0.0, "degC")).rescale(report_unit)
        area_before = old.total_area if old else zero
        area_after = new.total_area if new else zero
        changed = tuple(
            s for s in new_segments if affected & frozenset(s.inputs)
        )
        removed = tuple(
            s for s in old_segments if affected & frozenset(s.inputs)
        )
        old_keys = {s.key() for s in old_segments if not affected & frozenset(s.inputs)}
        new_keys = {s.key() for s in new_segments if not affected & frozenset(s.inputs)}
        return DeviceDiff(
            device_id,
            area_before,
            area_after,
            area_after - area_before,
            old.covered_seconds if old else 0.0,
            new.covered_seconds if new else 0.0,
            old.unknown_seconds if old else 0.0,
            new.unknown_seconds if new else 0.0,
            affected,
            changed,
            removed,
            old_keys == new_keys,
        )


class ReportStore:
    """Published batches, queryable by arbitrary time sub-windows."""

    def __init__(self):
        self._batches = {}

    def publish(self, batch):
        self._batches[batch.batch_id] = batch
        return batch

    def batch(self, batch_id):
        return self._batches[batch_id]

    def query(self, batch_id, t0, t1, setpoint, report_unit=DEFAULT_REPORT_UNIT,
              version=None):
        return self._batches[batch_id].query(
            t0, t1, setpoint, report_unit, version
        )

    def diff(self, batch_id, version_before, version_after, t0, t1, setpoint,
             report_unit=DEFAULT_REPORT_UNIT):
        return self._batches[batch_id].diff(
            version_before, version_after, t0, t1, setpoint, report_unit
        )

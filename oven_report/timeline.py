"""Piecewise-linear temperature timeline for one device.

The collector promises a straight temperature change between two logged
points of the same registration.  Across a calibration switch the two ends
are registered against incompatible zero points, so they are never joined
into one ramp unless the site confirmed boundary values; each side of the
switch is then integrated separately and a jump at the switch is allowed.
"""
from __future__ import annotations

from dataclasses import dataclass

from .model import (
    ABSOLUTE,
    LEFT,
    RIGHT,
    ConfirmBoundary,
    RegisterDevice,
    RegisterSample,
    Retract,
    SetZero,
    boundary_id,
    seconds,
    to_delta,
)

MISSING_LEFT = "missing-left-boundary"
MISSING_RIGHT = "missing-right-boundary"
NO_ZERO = "no-zero-basis"
NO_SAMPLES = "no-samples"


@dataclass(frozen=True)
class Ramp:
    """A straight temperature change the collector stands behind."""

    device_id: str
    t0: object
    T0: object  # absolute temperature at t0
    t1: object
    T1: object  # absolute temperature at t1
    inputs: frozenset  # ids of the observations this ramp depends on


@dataclass(frozen=True)
class Gap:
    """A stretch with no extrapolation basis; reported, never integrated."""

    device_id: str
    t0: object
    t1: object
    reason: str
    inputs: frozenset


class DeviceState:
    """Immutable fold of one device's event log."""

    __slots__ = ("kind", "samples", "epochs", "boundaries", "_segments")

    def __init__(self, kind=None, samples=None, epochs=None, boundaries=None):
        self.kind = kind
        self.samples = dict(samples or {})
        self.epochs = dict(epochs or {})
        self.boundaries = dict(boundaries or {})
        self._segments = None

    def _replace(self, **changes) -> "DeviceState":
        state = DeviceState(
            changes.get("kind", self.kind),
            changes.get("samples", self.samples),
            changes.get("epochs", self.epochs),
            changes.get("boundaries", self.boundaries),
        )
        return state

    def apply(self, event) -> "DeviceState":
        if isinstance(event, RegisterDevice):
            if self.kind is not None:
                raise ValueError(f"device {event.device_id!r} already registered")
            return self._replace(kind=event.kind)
        if self.kind is None:
            raise ValueError(f"device {event.device_id!r} not registered yet")
        if isinstance(event, RegisterSample):
            samples = dict(self.samples)
            samples[event.sample.sample_id] = event.sample
            return self._replace(samples=samples)
        if isinstance(event, SetZero):
            if self.kind == ABSOLUTE:
                raise ValueError("absolute devices have no zero epochs")
            epochs = dict(self.epochs)
            epochs[event.epoch.epoch_id] = event.epoch
            return self._replace(epochs=epochs)
        if isinstance(event, ConfirmBoundary):
            if event.epoch_id not in self.epochs:
                raise KeyError(f"unknown zero epoch {event.epoch_id!r}")
            boundaries = dict(self.boundaries)
            boundaries[(event.epoch_id, event.side)] = event.value
            return self._replace(boundaries=boundaries)
        if isinstance(event, Retract):
            return self._retract(event.target_id)
        raise TypeError(f"unsupported event {event!r}")

    def _retract(self, target_id) -> "DeviceState":
        if target_id in self.samples:
            samples = dict(self.samples)
            del samples[target_id]
            return self._replace(samples=samples)
        if target_id in self.epochs:
            epochs = dict(self.epochs)
            del epochs[target_id]
            return self._replace(epochs=epochs)
        for epoch_id, side in self.boundaries:
            if boundary_id(epoch_id, side) == target_id:
                boundaries = dict(self.boundaries)
                del boundaries[(epoch_id, side)]
                return self._replace(boundaries=boundaries)
        raise KeyError(f"nothing to retract for id {target_id!r}")

    # -- timeline construction -------------------------------------------------

    def switches(self):
        """Zero epochs after the first; each starts at a calibration switch."""
        ordered = sorted(
            self.epochs.values(), key=lambda e: seconds(e.effective_from)
        )
        return ordered[1:]

    def _epoch_at(self, t):
        candidates = [
            e
            for e in self.epochs.values()
            if seconds(e.effective_from) <= seconds(t)
        ]
        if not candidates:
            return None
        return max(candidates, key=lambda e: seconds(e.effective_from))

    def _resolve(self, sample):
        """Absolute temperature of a sample, plus the epoch it relies on."""
        if self.kind == ABSOLUTE:
            return sample.value, None
        epoch = self._epoch_at(sample.t)
        if epoch is None:
            return None, None
        return epoch.zero + to_delta(sample.value), epoch

    def segments(self):
        if self._segments is None:
            self._segments = tuple(self._build())
        return self._segments

    def _build(self):
        samples = sorted(self.samples.values(), key=lambda s: seconds(s.t))
        resolved = {s.sample_id: self._resolve(s) for s in samples}
        switches = self.switches()
        for a, b in zip(samples, samples[1:]):
            Ta, epoch_a = resolved[a.sample_id]
            Tb, epoch_b = resolved[b.sample_id]
            between = [
                sw
                for sw in switches
                if seconds(a.t) < seconds(sw.effective_from) < seconds(b.t)
            ]
            if not between:
                inputs = {a.sample_id, b.sample_id}
                inputs.update(
                    e.epoch_id for e in (epoch_a, epoch_b) if e is not None
                )
                if Ta is None or Tb is None:
                    yield Gap(a.device_id, a.t, b.t, NO_ZERO, frozenset(inputs))
                else:
                    yield Ramp(a.device_id, a.t, Ta, b.t, Tb, frozenset(inputs))
                continue
            yield from self._build_across_switches(
                a, Ta, epoch_a, b, Tb, epoch_b, between
            )

    def _build_across_switches(self, a, Ta, epoch_a, b, Tb, epoch_b, switches):
        cur_t, cur_T = a.t, Ta
        cur_inputs = {a.sample_id}
        if epoch_a is not None:
            cur_inputs.add(epoch_a.epoch_id)
        cur_missing = NO_ZERO if Ta is None else None
        last_epoch_id = None
        for sw in switches:
            last_epoch_id = sw.epoch_id
            left_b = self.boundaries.get((sw.epoch_id, LEFT))
            left_id = boundary_id(sw.epoch_id, LEFT)
            if cur_missing is None and left_b is not None:
                yield Ramp(
                    a.device_id,
                    cur_t,
                    cur_T,
                    sw.effective_from,
                    left_b,
                    frozenset(cur_inputs | {left_id}),
                )
            else:
                reason = cur_missing or f"{MISSING_LEFT}:{sw.epoch_id}"
                yield Gap(
                    a.device_id,
                    cur_t,
                    sw.effective_from,
                    reason,
                    frozenset(cur_inputs | {left_id}),
                )
            right_b = self.boundaries.get((sw.epoch_id, RIGHT))
            right_id = boundary_id(sw.epoch_id, RIGHT)
            cur_t = sw.effective_from
            cur_inputs = {right_id}
            if right_b is None:
                cur_T = None
                cur_missing = f"{MISSING_RIGHT}:{sw.epoch_id}"
            else:
                cur_T = right_b
                cur_missing = None
        end_inputs = cur_inputs | {b.sample_id}
        if epoch_b is not None:
            end_inputs.add(epoch_b.epoch_id)
        if cur_missing is None and Tb is not None:
            yield Ramp(
                a.device_id, cur_t, cur_T, b.t, Tb, frozenset(end_inputs)
            )
        else:
            reason = cur_missing or (NO_ZERO if Tb is None else None)
            if reason is None:  # right boundary known but sample b has no basis
                reason = NO_ZERO
            yield Gap(a.device_id, cur_t, b.t, reason, frozenset(end_inputs))

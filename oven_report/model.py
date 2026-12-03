"""Domain model: devices, samples, zero epochs and correction events.

Unit conventions (orchestrated through python-quantities):

* Absolute temperatures are ordinary absolute quantities (``degC``, ``degF``,
  ``K`` ...).  The original absolute samples and each acquisition epoch's
  zero point are read on an absolute scale.
* Deviations reported by a relative logger are temperature *differences*.
  A difference never gets its zero point shifted; ``to_delta`` re-reads a
  logged number as a difference on the logger's own scale, and ordinary
  linear conversion is left to ``quantities``' existing rescale algorithm.
* Times are time quantities; plain floats are interpreted as seconds.
"""
from __future__ import annotations

from dataclasses import dataclass

import quantities as pq

ABSOLUTE = "absolute"
RELATIVE = "relative"

LEFT = "left"
RIGHT = "right"
SIDES = (LEFT, RIGHT)


def as_time(value) -> pq.Quantity:
    """Normalize a timestamp to a time quantity (floats mean seconds)."""
    if isinstance(value, pq.Quantity):
        return value
    return pq.Quantity(float(value), "s")


def seconds(value) -> float:
    """Magnitude of a time quantity in seconds."""
    return float(as_time(value).rescale("s").magnitude)


def to_delta(value) -> pq.Quantity:
    """Re-read a temperature quantity as a temperature difference.

    Subtracting the scale's own zero keeps the value on the same scale but
    marks it as a difference, so later rescaling stays purely linear (no
    zero-point shift), which is exactly what heating rates and temperature
    deviations require.
    """
    if not isinstance(value, pq.Quantity):
        value = pq.Quantity(float(value), "degC")
    return value - 0 * value.units


def boundary_id(epoch_id: str, side: str) -> str:
    """Observation id of a switch-boundary confirmation."""
    if side not in SIDES:
        raise ValueError(f"side must be one of {SIDES}, got {side!r}")
    return f"{epoch_id}@{side}"


@dataclass(frozen=True)
class Sample:
    """One logged point.

    ``value`` is an absolute temperature for an absolute device, or a
    deviation from the current zero point for a relative device.
    """

    sample_id: str
    device_id: str
    t: pq.Quantity
    value: pq.Quantity

    def __post_init__(self):
        object.__setattr__(self, "t", as_time(self.t))


@dataclass(frozen=True)
class ZeroEpoch:
    """One acquisition generation's zero point, read on an absolute scale.

    Active from ``effective_from`` until the next epoch starts; the start of
    every epoch after the first is a calibration switch.
    """

    epoch_id: str
    device_id: str
    effective_from: pq.Quantity
    zero: pq.Quantity

    def __post_init__(self):
        object.__setattr__(self, "effective_from", as_time(self.effective_from))


class Event:
    """Base class of the correction log entries.

    Every event exposes ``device_id`` and ``affected_ids`` (the observation
    ids it introduces or withdraws).
    """


@dataclass(frozen=True)
class RegisterDevice(Event):
    device_id: str
    kind: str  # ABSOLUTE | RELATIVE

    def __post_init__(self):
        if self.kind not in (ABSOLUTE, RELATIVE):
            raise ValueError(f"unknown device kind {self.kind!r}")

    @property
    def affected_ids(self):
        return frozenset()


@dataclass(frozen=True)
class RegisterSample(Event):
    sample: Sample

    @property
    def device_id(self):
        return self.sample.device_id

    @property
    def affected_ids(self):
        return frozenset({self.sample.sample_id})


@dataclass(frozen=True)
class SetZero(Event):
    epoch: ZeroEpoch

    @property
    def device_id(self):
        return self.epoch.device_id

    @property
    def affected_ids(self):
        return frozenset({self.epoch.epoch_id})


@dataclass(frozen=True)
class ConfirmBoundary(Event):
    """Confirmed absolute temperature at a calibration switch instant.

    ``side`` selects the registration the value was taken under: ``LEFT``
    (old zero) or ``RIGHT`` (new zero).  The two sides may differ; a jump at
    the switch is allowed once both are confirmed.
    """

    device_id: str
    epoch_id: str
    side: str
    value: pq.Quantity

    @property
    def affected_ids(self):
        return frozenset({boundary_id(self.epoch_id, self.side)})


@dataclass(frozen=True)
class Retract(Event):
    """Withdraw a previously registered observation (sample, boundary
    confirmation or zero epoch) by id."""

    device_id: str
    target_id: str

    @property
    def affected_ids(self):
        return frozenset({self.target_id})

"""Over-setpoint area over one straight ramp.

Only the part of the ramp actually above the setpoint is integrated: when
the ramp crosses the setpoint, the crossing instant is found on the straight
line and the exceeding triangle is integrated on its own.  All temperature
math runs on quantities, so the result is a genuine
temperature-difference x time quantity and converts to any report unit
through ``rescale`` with purely linear behaviour.
"""
from __future__ import annotations

import quantities as pq

from .model import as_time, seconds


def _kelvin(delta) -> float:
    """Magnitude of a temperature difference in kelvin."""
    return float(delta.rescale("K").magnitude)


def zero_area(setpoint) -> pq.Quantity:
    """A genuine difference-times-time zero (rescale-safe in any unit)."""
    return (setpoint - setpoint) * pq.Quantity(0.0, "s")


def temperature_at(t0, T0, t1, T1, t):
    """Linear interpolation the collector promises between two points."""
    frac = (as_time(t) - t0) / (t1 - t0)
    return T0 + frac * (T1 - T0)


def clip_ramp(t0, T0, t1, T1, w0, w1):
    """Clip a ramp to [w0, w1]; returns (t0, T0, t1, T1) or None."""
    w0, w1 = as_time(w0), as_time(w1)
    if seconds(t1) <= seconds(w0) or seconds(t0) >= seconds(w1):
        return None
    lo = t0 if seconds(t0) >= seconds(w0) else w0
    hi = t1 if seconds(t1) <= seconds(w1) else w1
    return lo, temperature_at(t0, T0, t1, T1, lo), hi, temperature_at(t0, T0, t1, T1, hi)


def overdose_area(t0, T0, t1, T1, setpoint) -> pq.Quantity:
    """Integral of max(T - setpoint, 0) dt over one straight ramp."""
    e0 = T0 - setpoint  # temperature difference
    e1 = T1 - setpoint
    dt = t1 - t0
    f0 = _kelvin(e0)
    f1 = _kelvin(e1)
    if f0 <= 0.0 and f1 <= 0.0:
        return zero_area(setpoint)
    if f0 >= 0.0 and f1 >= 0.0:
        return (e0 + e1) * 0.5 * dt
    frac = f0 / (f0 - f1)  # where the straight line crosses the setpoint
    if f0 > 0.0:
        return e0 * 0.5 * (frac * dt)
    return e1 * 0.5 * ((1.0 - frac) * dt)

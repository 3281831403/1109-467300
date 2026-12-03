"""Over-temperature reporting for oven batches, built on python-quantities.

Two recorder styles are supported: absolute-temperature loggers and
loggers that report deviations from a per-epoch zero point.  The report
integrates the time a batch spent above its setpoint
("degree-minutes over setpoint") over arbitrary time sub-windows, honouring
calibration switches, missing boundary data and later corrections.
"""
from .integrate import clip_ramp, overdose_area, temperature_at, zero_area
from .model import (
    ABSOLUTE,
    LEFT,
    RELATIVE,
    RIGHT,
    ConfirmBoundary,
    RegisterDevice,
    RegisterSample,
    Retract,
    Sample,
    SetZero,
    ZeroEpoch,
    as_time,
    boundary_id,
    seconds,
    to_delta,
)
from .store import (
    Batch,
    DeviceDiff,
    DeviceReport,
    ReportStore,
    SegmentReport,
    WindowDiff,
    WindowReport,
)
from .timeline import DeviceState, Gap, Ramp

__all__ = [
    "ABSOLUTE",
    "RELATIVE",
    "LEFT",
    "RIGHT",
    "Batch",
    "ConfirmBoundary",
    "DeviceDiff",
    "DeviceReport",
    "DeviceState",
    "Gap",
    "Ramp",
    "RegisterDevice",
    "RegisterSample",
    "ReportStore",
    "Retract",
    "Sample",
    "SegmentReport",
    "SetZero",
    "WindowDiff",
    "WindowReport",
    "ZeroEpoch",
    "as_time",
    "boundary_id",
    "clip_ramp",
    "overdose_area",
    "seconds",
    "temperature_at",
    "to_delta",
    "zero_area",
]

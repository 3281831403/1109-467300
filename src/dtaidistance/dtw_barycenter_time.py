# -*- coding: UTF-8 -*-
"""
dtaidistance.dtw_barycenter_time
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Time-aware DTW Barycenter Averaging.

This module extends :mod:`dtaidistance.dtw_barycenter` with template cells
that have a real time range, original samples that represent half-open time
spans, and optional per-device minimum coverage requirements.

The ordinary DBA implementation is not changed.  The functions in this module
are used when the time-aware option is explicitly enabled.
"""
import logging
import math
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from . import dtw
from . import innerdistance
from . import util_numpy
from .exceptions import NumpyException


logger = logging.getLogger("be.kuleuven.dtai.distance")

try:
    if util_numpy.test_without_numpy():
        raise ImportError()
    import numpy as np
except ImportError:
    np = None


_EPS = 1e-9


class CoverageConflictError(ValueError):
    """Raised when two hard coverage requirements of one device conflict."""

    def __init__(self, device, requirements, message=None):
        self.device = device
        self.requirements = list(requirements)
        if message is None:
            details = ", ".join(
                "cell {}{}: required {}s, covered {}s".format(
                    getattr(req, "cell", "?"),
                    " ({})".format(getattr(req, "cell_id", ""))
                    if getattr(req, "cell_id", None) is not None else "",
                    getattr(req, "min_seconds", "?"),
                    getattr(req, "covered_seconds", "?"),
                )
                for req in self.requirements
            )
            message = ("Coverage requirements conflict for device {!r}: {}"
                       .format(device, details))
        super().__init__(message)


def _is_mapping(value):
    return isinstance(value, Mapping)


def _field(obj, names, default=None):
    for name in names:
        if _is_mapping(obj):
            if name in obj:
                return obj[name]
        elif hasattr(obj, name):
            return getattr(obj, name)
    return default


def _has_field(obj, names):
    for name in names:
        if _is_mapping(obj):
            if name in obj:
                return True
        elif hasattr(obj, name):
            return True
    return False


def _as_float(value, name):
    try:
        return float(value)
    except (TypeError, ValueError):
        raise ValueError("Expected a number for {}, got {!r}".format(name, value))


def _value_add(a, b):
    if a is None:
        return b
    if np is not None:
        return a + b
    if isinstance(a, list):
        return [x + y for x, y in zip(a, b)]
    return a + b


def _value_mul(a, factor):
    if np is not None:
        return a * factor
    if isinstance(a, list):
        return [x * factor for x in a]
    return a * factor


def _value_div(a, divisor):
    if np is not None:
        return a / divisor
    if isinstance(a, list):
        return [x / divisor for x in a]
    return a / divisor


def _value_copy(a):
    if np is not None and isinstance(a, np.ndarray):
        return np.array(a, copy=True)
    if isinstance(a, list):
        return list(a)
    return a


def _value_abs_diff(a, b):
    if np is not None:
        try:
            return float(np.max(np.abs(np.asarray(a) - np.asarray(b))))
        except (TypeError, ValueError):
            pass
    return abs(a - b)


@dataclass
class TemplateCell:
    """One template cell with a half-open real-time range ``[start, end)``.

    :param start: Start time of the cell (inclusive).
    :param end: End time of the cell (exclusive).
    :param value: Optional initial value for the centre.
    :param id: Optional identifier.  By default the position is used.
    """
    start: float
    end: float
    value: Any = None
    id: Any = None
    index: Optional[int] = None

    def __post_init__(self):
        self.start = _as_float(self.start, "cell start")
        self.end = _as_float(self.end, "cell end")
        if self.end < self.start:
            raise ValueError("A template cell must have end >= start: {!r}".format(self))

    @property
    def range(self):
        return self.start, self.end

    @property
    def duration(self):
        return self.end - self.start

    def overlap(self, other_start, other_end):
        return _overlap(self.start, self.end, other_start, other_end)

    def keys(self):
        return ("index", "id", "start", "end", "range", "value", "center", "duration")

    def __getitem__(self, key):
        if key in ("range", "interval", "time_range"):
            return self.range
        if key in ("duration", "seconds"):
            return self.duration
        if key in ("value", "center", "centre"):
            return self.value
        if key in self.keys():
            return getattr(self, key)
        raise KeyError(key)


@dataclass
class Sample:
    """One corrected original sample with a half-open time span.

    :param value: Measured value.  Missing samples still take part in the DTW
        path, but never contribute valid seconds.
    :param start: Start time (inclusive).
    :param end: End time (exclusive).
    :param device: Device (press machine) identifier.
    :param missing: True for a lost-contact / missing segment.
    :param id: Optional sample identifier.
    """
    value: Any
    start: float
    end: float
    device: Any = None
    missing: bool = False
    id: Any = None
    index: Optional[int] = None

    def __post_init__(self):
        self.start = _as_float(self.start, "sample start")
        self.end = _as_float(self.end, "sample end")
        if self.end < self.start:
            raise ValueError("A sample must have end >= start: {!r}".format(self))

    @property
    def range(self):
        return self.start, self.end

    @property
    def duration(self):
        return self.end - self.start

    def overlap(self, cell_start, cell_end):
        return _overlap(cell_start, cell_end, self.start, self.end)

    def keys(self):
        return ("index", "id", "device", "start", "end", "range", "value",
                "missing", "duration", "seconds")

    def __getitem__(self, key):
        if key in ("range", "interval", "time_range"):
            return self.range
        if key in ("duration", "seconds"):
            return self.duration
        if key in self.keys():
            return getattr(self, key)
        raise KeyError(key)


@dataclass
class CoverageRequirement:
    """A hard minimum coverage for one device in one template cell."""
    cell: Any
    device: Any
    min_seconds: float

    def __post_init__(self):
        self.min_seconds = _as_float(self.min_seconds, "minimum coverage")
        if self.min_seconds < 0:
            raise ValueError("Minimum coverage cannot be negative: {!r}".format(self))

    @property
    def seconds(self):
        return self.min_seconds

    @property
    def min_coverage(self):
        return self.min_seconds


@dataclass
class PathPair:
    """A pair on the DTW path together with its valid overlap."""
    device: Any
    cell: int
    sample: int
    cell_start: float
    cell_end: float
    sample_start: float
    sample_end: float
    value: Any
    seconds: float
    missing: bool = False

    @property
    def valid_seconds(self):
        return self.seconds


@dataclass
class DeviceCellReport:
    device: Any
    cell: int
    value: Any
    seconds: float
    pairs: List[PathPair] = field(default_factory=list)

    @property
    def valid_seconds(self):
        return self.seconds

    @property
    def weighted_value(self):
        return self.value


@dataclass
class CellReport:
    index: int
    start: float
    end: float
    center: Any
    previous_center: Any = None
    missing: bool = False
    valid_seconds: float = 0.0
    devices: List[DeviceCellReport] = field(default_factory=list)
    pairs: List[PathPair] = field(default_factory=list)

    @property
    def value(self):
        return self.center

    @property
    def old_value(self):
        return self.previous_center

    @property
    def seconds(self):
        return self.valid_seconds

    @property
    def cell(self):
        return self.index


@dataclass
class RequirementReport:
    device: Any
    cell: int
    min_seconds: float
    covered_seconds: float = 0.0
    satisfied: bool = False
    fallback: bool = False
    cell_id: Any = None

    @property
    def required_seconds(self):
        return self.min_seconds

    @property
    def seconds(self):
        return self.covered_seconds


@dataclass
class DeviceReport:
    device: Any
    path: List[Tuple[int, int]] = field(default_factory=list)
    cost: float = float("inf")
    pairs: List[PathPair] = field(default_factory=list)
    requirements: List[RequirementReport] = field(default_factory=list)
    feasible: bool = True
    used: bool = True
    fallback: bool = False
    conflict: Optional[CoverageConflictError] = None

    @property
    def coverage(self):
        return {req.cell: req.covered_seconds for req in self.requirements}


@dataclass
class IterationReport:
    iteration: int
    center: Any
    cells: List[CellReport]
    devices: List[DeviceReport]
    missing_cells: List[int]
    conflicts: List[CoverageConflictError]

    @property
    def values(self):
        return self.center

    @property
    def reports(self):
        return self.cells


class TimeAwareDBAResult:
    """Result of one or more time-aware DBA rounds.

    The object behaves like the centre sequence (indexing, iteration, ``len``
    and ``numpy.asarray``), while also exposing the per-cell report and the
    pairings / seconds that were actually used.
    """
    def __init__(self, center, cells, devices, iterations,
                 missing_cells=None, conflicts=None, converged=False,
                 performed_it=1, previous_center=None):
        self.center = center
        self.values = center
        self.new_center = center
        self.previous_center = previous_center
        self.cells = cells
        self.reports = cells
        self.devices = devices
        self.device_reports = devices
        self.iterations = iterations
        self.missing_cells = list(missing_cells or [])
        self.conflicts = list(conflicts or [])
        self.converged = converged
        self.performed_it = performed_it
        self.final = iterations[-1] if iterations else None
        self.pairs = [pair for cell in cells for pair in cell.pairs]
        self.source_pairs = self.pairs
        self.seconds = {cell.index: cell.valid_seconds for cell in cells}
        self.valid_seconds = self.seconds

    def __len__(self):
        return len(self.center)

    def __getitem__(self, item):
        return self.center[item]

    def __iter__(self):
        return iter(self.center)

    def __array__(self, dtype=None, copy=None):
        if np is None:
            raise NumpyException("Numpy is not available")
        return np.asarray(self.center, dtype=dtype)

    def __array_ufunc__(self, ufunc, method, *inputs, **kwargs):
        if np is None:
            return NotImplemented
        converted = [np.asarray(value) if isinstance(value, TimeAwareDBAResult) else value
                     for value in inputs]
        if method == "__call__":
            return getattr(ufunc, method)(*converted, **kwargs)
        return NotImplemented

    def _as_array(self):
        if np is None:
            raise NumpyException("Numpy is not available")
        return np.asarray(self.center)

    def __add__(self, other):
        return self._as_array() + (np.asarray(other) if isinstance(other, TimeAwareDBAResult) else other)

    def __radd__(self, other):
        return other + self._as_array()

    def __sub__(self, other):
        return self._as_array() - (np.asarray(other) if isinstance(other, TimeAwareDBAResult) else other)

    def __rsub__(self, other):
        return other - self._as_array()

    def __mul__(self, other):
        return self._as_array() * (np.asarray(other) if isinstance(other, TimeAwareDBAResult) else other)

    def __rmul__(self, other):
        return other * self._as_array()

    def __truediv__(self, other):
        return self._as_array() / (np.asarray(other) if isinstance(other, TimeAwareDBAResult) else other)

    def __rtruediv__(self, other):
        return other / self._as_array()

    def __neg__(self):
        return -self._as_array()

    def __eq__(self, other):
        return self._as_array() == (np.asarray(other) if isinstance(other, TimeAwareDBAResult) else other)

    def __ne__(self, other):
        return self._as_array() != (np.asarray(other) if isinstance(other, TimeAwareDBAResult) else other)

    def __lt__(self, other):
        return self._as_array() < other

    def __le__(self, other):
        return self._as_array() <= other

    def __gt__(self, other):
        return self._as_array() > other

    def __ge__(self, other):
        return self._as_array() >= other

    def __getattr__(self, name):
        # Delegate numeric helpers (mean, sum, shape, astype, reshape, ...) to
        # the underlying centre so time-aware results can replace a plain DBA
        # centre in existing code.
        if name.startswith("__") or name in ("center", "values", "new_center"):
            raise AttributeError(name)
        center = self.__dict__.get("center")
        if center is None or not hasattr(center, name):
            raise AttributeError(name)
        return getattr(center, name)

    def tolist(self):
        if hasattr(self.center, "tolist"):
            return self.center.tolist()
        return list(self.center)

    def copy(self):
        return _value_copy(self.center)

    def astype(self, dtype):
        if np is None:
            raise NumpyException("Numpy is not available")
        return np.asarray(self.center, dtype=dtype)

    def reshape(self, *shape):
        if np is None:
            raise NumpyException("Numpy is not available")
        return np.asarray(self.center).reshape(*shape)

    def report(self):
        return {
            "center": self.center,
            "cells": self.cells,
            "devices": self.devices,
            "pairs": self.pairs,
            "seconds": self.seconds,
            "missing_cells": self.missing_cells,
            "conflicts": self.conflicts,
        }

    def raise_for_conflicts(self):
        if self.conflicts:
            raise self.conflicts[0]
        return self


@dataclass
class ConstrainedPathResult:
    path: List[Tuple[int, int]]
    cost: float
    pairs: List[PathPair]
    requirements: List[RequirementReport]
    feasible: bool = True
    fallback: bool = False


def _overlap(a_start, a_end, b_start, b_end):
    start = max(a_start, b_start)
    end = min(a_end, b_end)
    if end <= start:
        return 0.0
    return end - start


def _coerce_cell(obj, index=None):
    if isinstance(obj, TemplateCell):
        cell = obj
    elif _is_mapping(obj) or hasattr(obj, "start"):
        start = _field(obj, ("start", "begin", "t0", "start_time", "from", "lower"))
        end = _field(obj, ("end", "stop", "t1", "end_time", "to", "upper"))
        if start is None or end is None:
            rng = _field(obj, ("range", "interval", "span", "time_range", "times", "period"))
            if rng is not None and len(rng) == 2:
                start, end = rng
        value = _field(obj, ("value", "center", "centre", "val", "mean", "y"))
        cid = _field(obj, ("id", "name", "key", "cell_id", "label"))
        cell = TemplateCell(start, end, value=value, id=cid)
    elif isinstance(obj, (list, tuple)):
        if len(obj) == 2:
            cell = TemplateCell(obj[0], obj[1])
        elif len(obj) == 3:
            cell = TemplateCell(obj[0], obj[1], value=obj[2])
        else:
            raise ValueError("Expected a cell as (start, end) or (start, end, value): {!r}".format(obj))
    else:
        raise ValueError("Unsupported template cell: {!r}".format(obj))
    if index is not None:
        cell.index = index
    return cell


def _coerce_cells(template):
    if template is None:
        return None
    if isinstance(template, TemplateCell):
        template.index = 0
        return [template]
    if _is_mapping(template):
        for key in ("cells", "template", "ranges", "intervals", "windows", "cells_template"):
            if key in template:
                return _coerce_cells(template[key])
    cells = []
    if _is_mapping(template):
        items = list(template.items())
        for idx, (cid, value) in enumerate(items):
            if isinstance(value, (list, tuple)) and len(value) >= 2 and not _is_mapping(value):
                cell = _coerce_cell(value)
            elif _is_mapping(value) or hasattr(value, "start"):
                cell = _coerce_cell(value)
            else:
                raise ValueError("Unsupported template cell for {!r}: {!r}".format(cid, value))
            if cell.id is None:
                cell.id = cid
            cell.index = idx
            cells.append(cell)
        return cells
    if isinstance(template, (list, tuple)):
        if len(template) == 2 and all(isinstance(v, (int, float)) for v in template):
            return [_coerce_cell(template, index=0)]
        for idx, item in enumerate(template):
            cells.append(_coerce_cell(item, index=idx))
        return cells
    if hasattr(template, "start"):
        cell = _coerce_cell(template)
        cell.index = 0
        return [cell]
    raise ValueError("Unsupported template: {!r}".format(template))


def _coerce_sample(obj, device=None, index=None):
    if isinstance(obj, Sample):
        sample = obj
    elif _is_mapping(obj) or hasattr(obj, "value") or hasattr(obj, "start"):
        value = _field(obj, ("value", "val", "reading", "measurement", "y", "v", "data"))
        start = _field(obj, ("start", "begin", "t0", "start_time", "from", "lower"))
        end = _field(obj, ("end", "stop", "t1", "end_time", "to", "upper"))
        if start is None or end is None:
            rng = _field(obj, ("range", "interval", "span", "time_range", "times", "period"))
            if rng is not None and len(rng) == 2:
                start, end = rng
        dev = _field(obj, ("device", "device_id", "machine", "machine_id", "press", "equipment", "unit"))
        if dev is None:
            dev = device
        missing = _field(obj, ("missing", "lost", "offline", "disconnected", "gap", "is_missing", "lost_contact"))
        sid = _field(obj, ("id", "name", "key", "sample_id", "label"))
        sample = Sample(value=value, start=start, end=end, device=dev,
                        missing=bool(missing), id=sid)
    elif isinstance(obj, (list, tuple)):
        if len(obj) == 3:
            # value, start, end
            value, start, end = obj
            sample = Sample(value, start, end, device=device)
        elif len(obj) == 4:
            # Prefer (device, value, start, end) but also accept (value, start, end, device)
            if isinstance(obj[0], (int, float)) and not isinstance(obj[3], (int, float)):
                value, start, end, dev = obj
            else:
                dev, value, start, end = obj
            sample = Sample(value, start, end, device=dev if dev is not None else device)
        else:
            raise ValueError("Expected a sample as (value, start, end) or (device, value, start, end): {!r}".format(obj))
    else:
        raise ValueError("Unsupported sample: {!r}".format(obj))
    if device is not None and sample.device is None:
        sample.device = device
    if index is not None:
        sample.index = index
    return sample


def _coerce_samples(samples, default_device=None):
    """Normalize many sample representations into a list of :class:`Sample`."""
    if samples is None:
        return []
    if np is not None and isinstance(samples, np.ndarray):
        if samples.ndim == 1:
            samples = [
                Sample(value, index, index + 1, device=default_device)
                for index, value in enumerate(samples)
            ]
        elif samples.ndim == 2:
            samples = [
                Sample(row, index, index + 1, device=default_device)
                for index, row in enumerate(samples)
            ]
        else:
            raise ValueError("Unsupported samples array with ndim={}: {!r}"
                             .format(samples.ndim, samples))
    result = []
    if _is_mapping(samples):
        # Either a single sample record, or {device: [samples]}.
        if _has_field(samples, ("value", "val", "reading", "measurement", "y", "v", "data")) or \
                _has_field(samples, ("start", "begin", "t0", "start_time", "range", "interval", "span")):
            result.append(_coerce_sample(samples, device=default_device))
            return result
        for device, items in samples.items():
            if _is_mapping(items) and _has_field(items, ("values", "samples", "records")):
                values = _field(items, ("values", "samples", "records"))
            else:
                values = items
            if isinstance(values, (list, tuple)):
                for idx, item in enumerate(values):
                    result.append(_coerce_sample(item, device=device, index=idx))
            else:
                raise ValueError("Unsupported sample collection for device {!r}: {!r}".format(device, items))
        return result
    if isinstance(samples, (list, tuple)):
        for idx, item in enumerate(samples):
            if isinstance(item, tuple) and len(item) == 2 and not _is_mapping(item[1]) \
                    and isinstance(item[1], (list, tuple)) and not isinstance(item[1], Sample):
                # (device, [samples])
                device, values = item
                for sidx, value in enumerate(values):
                    result.append(_coerce_sample(value, device=device, index=sidx))
            else:
                result.append(_coerce_sample(item, device=default_device, index=idx))
        return result
    raise ValueError("Unsupported samples: {!r}".format(samples))


def _coerce_requirements(requirements, cells, devices):
    """Normalize coverage requirements.

    Supported forms include ``CoverageRequirement`` objects, dictionaries of
    ``{(cell, device): seconds}``, ``{cell: {device: seconds}}`` and
    ``{device: {cell: seconds}}``, and sequences of ``(cell, device, seconds)``.
    """
    if requirements is None:
        return []
    cell_ids = {cell.id: idx for idx, cell in enumerate(cells)}
    cell_ids.update({idx: idx for idx in range(len(cells))})

    def resolve_cell(value):
        if value in cell_ids:
            return cell_ids[value]
        if isinstance(value, str):
            try:
                value = int(value)
            except ValueError:
                pass
            if value in cell_ids:
                return cell_ids[value]
        raise ValueError("Unknown template cell {!r}".format(value))

    result = []

    def add(cell, device, seconds):
        result.append(CoverageRequirement(resolve_cell(cell), device, seconds))

    if isinstance(requirements, CoverageRequirement):
        add(requirements.cell, requirements.device, requirements.min_seconds)
        return result

    if _is_mapping(requirements):
        for key, value in requirements.items():
            if isinstance(key, tuple) and len(key) == 2:
                # Could be (cell, device) or (device, cell); choose the one that
                # can be resolved as a cell.
                try:
                    add(key[0], key[1], value)
                except ValueError:
                    add(key[1], key[0], value)
            elif _is_mapping(value):
                # Nested mapping.  Prefer {cell: {device: seconds}} when key
                # resolves to a cell, otherwise {device: {cell: seconds}}.
                try:
                    cell_idx = resolve_cell(key)
                except ValueError:
                    for cell, seconds in value.items():
                        add(cell, key, seconds)
                else:
                    for device, seconds in value.items():
                        add(key, device, seconds)
            else:
                raise ValueError("Ambiguous coverage requirement: {!r}: {!r}".format(key, value))
        return result

    if isinstance(requirements, (list, tuple)):
        for item in requirements:
            if isinstance(item, CoverageRequirement):
                add(item.cell, item.device, item.min_seconds)
            elif _is_mapping(item):
                cell = _field(item, ("cell", "cell_index", "index", "i", "template_cell"))
                device = _field(item, ("device", "device_id", "machine", "machine_id", "press"))
                seconds = _field(item, ("min_seconds", "minimum", "min", "seconds", "required",
                                        "required_seconds", "coverage", "min_coverage"))
                if cell is None or seconds is None:
                    raise ValueError("Unsupported coverage requirement: {!r}".format(item))
                add(cell, device, seconds)
            elif isinstance(item, (list, tuple)):
                if len(item) == 3:
                    cell, device, seconds = item
                elif len(item) == 2:
                    cell, seconds = item
                    device = None
                else:
                    raise ValueError("Unsupported coverage requirement: {!r}".format(item))
                add(cell, device, seconds)
            else:
                raise ValueError("Unsupported coverage requirement: {!r}".format(item))
        return result
    raise ValueError("Unsupported coverage requirements: {!r}".format(requirements))


def _group_samples(samples):
    groups = {}
    order = []
    for sample in samples:
        device = sample.device
        if device not in groups:
            groups[device] = []
            order.append(device)
        groups[device].append(sample)
    for device in order:
        groups[device].sort(key=lambda s: (s.start, s.end))
    return [(device, groups[device]) for device in order]


def _requirements_for(device, requirements):
    return [req for req in requirements if req.device == device or req.device is None]


def _fill_missing_values(samples):
    """Give missing samples a numeric placeholder for the DTW cost.

    A missing segment still participates in the path as a regular record, but
    it never contributes valid seconds.  If no value is available, borrow the
    nearest recorded value so the path can be computed.
    """
    values = [sample.value for sample in samples]

    def usable(value):
        if value is None:
            return False
        if np is not None:
            try:
                if np.all(np.isnan(value)):
                    return False
            except TypeError:
                pass
        return True

    if all(usable(value) for value in values):
        return
    known = [idx for idx, value in enumerate(values) if usable(value)]
    if not known:
        for sample in samples:
            sample.value = 0.0
        return
    for idx, sample in enumerate(samples):
        if usable(sample.value):
            continue
        previous = [k for k in known if k < idx]
        following = [k for k in known if k > idx]
        source = previous[-1] if previous else following[0]
        sample.value = _value_copy(values[source])


def _sample_pairs_seconds(cells, samples, path):
    pairs = []
    for cell_idx, sample_idx in path:
        cell = cells[cell_idx]
        sample = samples[sample_idx]
        seconds = 0.0 if sample.missing else sample.overlap(cell.start, cell.end)
        pairs.append(PathPair(device=sample.device, cell=cell_idx, sample=sample_idx,
                              cell_start=cell.start, cell_end=cell.end,
                              sample_start=sample.start, sample_end=sample.end,
                              value=sample.value, seconds=seconds,
                              missing=sample.missing))
    return pairs


def _settings(s, c, **kwargs):
    settings = dtw.DTWSettings.for_dtw(s, c, **kwargs)
    return settings


def _move_order(use_c):
    # The Python best_path uses argmin([diag, up, left]); the C implementation
    # prefers diagonal, then left, then up.
    if use_c:
        return {0: 0, 2: 1, 1: 2}
    return {0: 0, 1: 1, 2: 2}


class _State:
    __slots__ = ("cost", "cov", "prev", "pair", "move", "tie")

    def __init__(self, cost, cov, prev=None, pair=None, move=None, tie=()):
        self.cost = cost
        self.cov = cov
        self.prev = prev
        self.pair = pair
        self.move = move
        self.tie = tie


def _pareto(states, tie_order):
    if len(states) <= 1:
        return states
    # Sort by cost, then by the largest coverage, then by tie preference.
    states = sorted(states, key=lambda st: (st.cost, -sum(st.cov), st.tie))
    kept = []
    for state in states:
        dominated = False
        for other in kept:
            if other.cost <= state.cost + _EPS:
                if all(other.cov[d] >= state.cov[d] - _EPS for d in range(len(state.cov))):
                    # Equal cost/coverage is resolved by the path tie-break.
                    if (other.cost < state.cost - _EPS or
                            any(other.cov[d] > state.cov[d] + _EPS for d in range(len(state.cov))) or
                            other.tie <= state.tie):
                        dominated = True
                        break
        if not dominated:
            kept.append(state)
    return kept


def _c_available():
    return dtw.dtw_cc is not None


def _ordinary_path(center, samples, use_c=False, **kwargs):
    use_c = bool(use_c) and _c_available()
    values = [s.value for s in samples]
    path = dtw.warping_path(center, values, use_c=use_c, **kwargs)
    cost = dtw.distance(center, values, use_c=use_c, **kwargs)
    return path, cost


def constrained_warping_path(center, samples, cells, requirements=None,
                             use_c=False, **kwargs):
    """Find the least-cost path that respects per-device coverage requirements.

    :param center: Current centre values, one value per template cell.
    :param samples: Samples of one device, in chronological order.
    :param cells: Template cells (or their time ranges).
    :param requirements: Hard minimum coverage requirements for this device.
        Entries may be :class:`CoverageRequirement` objects or the forms
        accepted by :func:`_coerce_requirements`.
    :param use_c: Use the tie-breaking convention of the C implementation.
    :param kwargs: DTW settings, such as ``window``, ``penalty``, ``max_step``
        and ``inner_dist``.
    :returns: :class:`ConstrainedPathResult`
    """
    cells = _coerce_cells(cells)
    if cells is None:
        raise ValueError("Template cells are required")
    samples = list(samples)
    if len(samples) == 0 or len(cells) == 0:
        return ConstrainedPathResult([], float("inf"), [], [], feasible=False)
    if isinstance(requirements, CoverageRequirement):
        requirements = [requirements]
    elif _is_mapping(requirements) or (
            isinstance(requirements, (list, tuple)) and
            not any(isinstance(req, CoverageRequirement) for req in requirements)):
        requirements = _coerce_requirements(requirements, cells, None)
    req_list = []
    for req in (requirements or []):
        if isinstance(req, CoverageRequirement):
            req_list.append(req)
        elif _is_mapping(req) or isinstance(req, (list, tuple)):
            req_list.extend(_coerce_requirements(req, cells, None))
        else:
            raise ValueError("Unsupported coverage requirement: {!r}".format(req))
    req_by_cell = {}
    for req in req_list:
        req_by_cell[req.cell] = max(req_by_cell.get(req.cell, 0.0), float(req.min_seconds))
    constrained_cells = sorted(req_by_cell)
    if len(constrained_cells) == 0:
        # No hard evidence: ordinary DTW path, using the requested settings.
        path, cost = _ordinary_path(center, samples, use_c=use_c, **kwargs)
        pairs = _sample_pairs_seconds(cells, samples, path)
        return ConstrainedPathResult(path, cost, pairs, [], feasible=True)

    settings = _settings(center, [s.value for s in samples], **kwargs)
    cost_fn, result_fn, _ = innerdistance.inner_dist_fns(settings.inner_dist, use_ndim=settings.use_ndim)
    T, L = len(center), len(samples)
    if settings.adj_max_length_diff is not None and abs(T - L) > settings.adj_max_length_diff:
        return ConstrainedPathResult([], float("inf"), [], [], feasible=False)
    window = max(T, L) if settings.window is None else settings.window
    psi_1b, psi_1e, psi_2b, psi_2e = settings.split_psi()

    req = {cell: req_by_cell[cell] for cell in constrained_cells}
    req_dims = {cell: d for d, cell in enumerate(constrained_cells)}
    K = len(constrained_cells)

    def cov_add(cov, cell_idx, sample_idx):
        if K == 0 or cell_idx not in req_dims:
            return cov
        cell = cells[cell_idx]
        sample = samples[sample_idx]
        seconds = 0.0 if sample.missing else sample.overlap(cell.start, cell.end)
        if seconds <= 0:
            return cov
        d = req_dims[cell_idx]
        values = list(cov)
        values[d] = min(req[cell_idx], values[d] + seconds)
        return tuple(values)

    # DP state per (i, j), each state covers the path ending at pair (i, j).
    states = [[None] * L for _ in range(T)]
    tie_order = _move_order(use_c)

    for i in range(T):
        j_start = max(0, i - max(0, T - L) - window + 1)
        j_end = min(L, i + max(0, L - T) + window)
        for j in range(max(0, j_start), j_end):
            d = cost_fn(center[i], samples[j].value)
            if settings.adj_max_step is not None and d > settings.adj_max_step:
                continue
            candidates = []
            # Valid starts: ordinary (0,0), or a psi-relaxed start.  A relaxed
            # start means the first pair can be at any border cell within psi.
            if i == 0 and j == 0:
                cov = cov_add(tuple([0.0] * K), 0, 0)
                candidates.append(_State(d, cov, None, (0, 0), 0, (tie_order[0],)))
            elif i == 0 and j <= psi_2b:
                cov = cov_add(tuple([0.0] * K), 0, j)
                candidates.append(_State(d, cov, None, (0, j), 0, (tie_order[0],)))
            elif j == 0 and i <= psi_1b:
                cov = cov_add(tuple([0.0] * K), i, 0)
                candidates.append(_State(d, cov, None, (i, 0), 0, (tie_order[0],)))
            if i > 0 and j == 0 and i <= psi_1b:
                if states[i - 1][0] is not None:
                    for st in states[i - 1][0]:
                        cov = cov_add(st.cov, i, 0)
                        candidates.append(_State(st.cost + d, cov, st, (i, 0), 2,
                                                 (tie_order[2],) + st.tie))
            if j > 0 and i == 0 and j <= psi_2b:
                if states[0][j - 1] is not None:
                    for st in states[0][j - 1]:
                        cov = cov_add(st.cov, 0, j)
                        candidates.append(_State(st.cost + d, cov, st, (0, j), 1,
                                                 (tie_order[1],) + st.tie))
            if i > 0 and j > 0 and states[i - 1][j - 1] is not None:
                for st in states[i - 1][j - 1]:
                    cov = cov_add(st.cov, i, j)
                    candidates.append(_State(st.cost + d, cov, st, (i, j), 0,
                                             (tie_order[0],) + st.tie))
            if i > 0 and states[i - 1][j] is not None:
                for st in states[i - 1][j]:
                    cov = cov_add(st.cov, i, j)
                    candidates.append(_State(st.cost + d + settings.adj_penalty, cov, st, (i, j), 1,
                                             (tie_order[1],) + st.tie))
            if j > 0 and states[i][j - 1] is not None:
                for st in states[i][j - 1]:
                    cov = cov_add(st.cov, i, j)
                    candidates.append(_State(st.cost + d + settings.adj_penalty, cov, st, (i, j), 2,
                                             (tie_order[2],) + st.tie))
            if not candidates:
                continue
            if settings.adj_max_dist is not None and not math.isinf(settings.adj_max_dist):
                candidates = [st for st in candidates if st.cost <= settings.adj_max_dist]
            states[i][j] = _pareto(candidates, tie_order)

    # Valid ends: ordinary lower-right corner, or psi-relaxed end cells.
    end_candidates = []
    for i in range(T):
        for j in range(L):
            if states[i][j] is None:
                continue
            if i == T - 1 and j == L - 1:
                end_candidates.extend(states[i][j])
            elif psi_1e > 0 and j == L - 1 and T - 1 - i <= psi_1e:
                end_candidates.extend(states[i][j])
            elif psi_2e > 0 and i == T - 1 and L - 1 - j <= psi_2e:
                end_candidates.extend(states[i][j])
    if not end_candidates:
        # All settings were valid but no path reaches an end.  This is a hard
        # geometry conflict; report it rather than silently falling back.
        requirement_reports = [
            RequirementReport(device=samples[0].device, cell=cell,
                              min_seconds=req[cell], covered_seconds=0.0,
                              satisfied=False, cell_id=cells[cell].id)
            for cell in constrained_cells
        ]
        return ConstrainedPathResult([], float("inf"), [], requirement_reports, feasible=False)

    feasible_states = []
    for st in end_candidates:
        if all(st.cov[d] >= req[cell] - _EPS for d, cell in enumerate(constrained_cells)):
            feasible_states.append(st)
    if not feasible_states:
        # No path satisfies all hard requirements.  Return the best-effort
        # path so the report can show exactly which requirements were missed.
        best = min(end_candidates, key=lambda st: (st.cost, st.tie))
        path = []
        st = best
        while st is not None:
            if st.pair is not None:
                path.append(st.pair)
            st = st.prev
        path.reverse()
        pairs = _sample_pairs_seconds(cells, samples, path)
        coverage = {}
        for pair in pairs:
            coverage[pair.cell] = coverage.get(pair.cell, 0.0) + pair.seconds
        requirement_reports = [
            RequirementReport(device=samples[0].device, cell=cell,
                              min_seconds=req[cell], covered_seconds=coverage.get(cell, 0.0),
                              satisfied=coverage.get(cell, 0.0) >= req[cell] - _EPS,
                              cell_id=cells[cell].id)
            for cell in constrained_cells
        ]
        return ConstrainedPathResult(path, result_fn(best.cost), pairs,
                                     requirement_reports, feasible=False)
    best = min(feasible_states, key=lambda st: (st.cost, st.tie))
    path = []
    st = best
    while st is not None:
        if st.pair is not None:
            path.append(st.pair)
        st = st.prev
    path.reverse()
    pairs = _sample_pairs_seconds(cells, samples, path)
    coverage = {}
    for pair in pairs:
        coverage[pair.cell] = coverage.get(pair.cell, 0.0) + pair.seconds
    requirement_reports = [
        RequirementReport(device=samples[0].device, cell=cell,
                          min_seconds=req[cell], covered_seconds=coverage.get(cell, 0.0),
                          satisfied=coverage.get(cell, 0.0) >= req[cell] - _EPS,
                          cell_id=cells[cell].id)
        for cell in constrained_cells
    ]
    return ConstrainedPathResult(path, result_fn(best.cost), pairs,
                                 requirement_reports, feasible=True)


def _fallback_path(center, samples, cells, requirements, use_c=False, **kwargs):
    path, cost = _ordinary_path(center, samples, use_c=use_c, **kwargs)
    pairs = _sample_pairs_seconds(cells, samples, path)
    coverage = {}
    for pair in pairs:
        coverage[pair.cell] = coverage.get(pair.cell, 0.0) + pair.seconds
    reqs = []
    for req in requirements:
        covered = coverage.get(req.cell, 0.0)
        reqs.append(RequirementReport(
            device=samples[0].device if samples else None,
            cell=req.cell, min_seconds=req.min_seconds,
            covered_seconds=covered, satisfied=covered >= req.min_seconds - _EPS,
            fallback=True, cell_id=cells[req.cell].id))
    return ConstrainedPathResult(path, cost, pairs, reqs, feasible=True, fallback=True)


def _aggregate_cells(cells, center, device_alignments):
    """Aggregate one device-path per cell with equal device weight."""
    cell_values = []
    cell_reports = []
    for i, cell in enumerate(cells):
        contributions = []
        all_pairs = []
        for device, alignment in device_alignments:
            if not alignment.used:
                continue
            dev_pairs = [pair for pair in alignment.pairs if pair.cell == i and pair.seconds > 0]
            if not dev_pairs:
                continue
            seconds = sum(pair.seconds for pair in dev_pairs)
            if seconds <= 0:
                continue
            weighted = None
            for pair in dev_pairs:
                weighted = _value_add(weighted, _value_mul(pair.value, pair.seconds))
            value = _value_div(weighted, seconds)
            contributions.append(DeviceCellReport(device=device, cell=i, value=value,
                                                  seconds=seconds, pairs=dev_pairs))
            all_pairs.extend(dev_pairs)
        if contributions:
            # Equal weight per device that has at least one valid second.
            value = None
            for contribution in contributions:
                value = _value_add(value, contribution.value)
            value = _value_div(value, len(contributions))
            valid_seconds = sum(contribution.seconds for contribution in contributions)
            missing = False
        else:
            value = _value_copy(center[i])
            valid_seconds = 0.0
            missing = True
        cell_values.append(value)
        cell_reports.append(CellReport(
            index=i, start=cell.start, end=cell.end, center=value,
            previous_center=_value_copy(center[i]), missing=missing,
            valid_seconds=valid_seconds, devices=contributions, pairs=all_pairs))
    return cell_values, cell_reports


def _finalize_center(values, template):
    """Return a numpy array when Numpy is available and values are numeric."""
    if np is None:
        return values
    try:
        return np.asarray(values, dtype=float)
    except (TypeError, ValueError):
        return values


def _resolve_template_center(c, cells):
    if c is not None:
        if np is not None and not any(isinstance(v, (list, tuple, np.ndarray)) for v in c):
            return np.asarray(c, dtype=float).copy()
        if np is not None:
            return np.array(c, copy=True)
        return list(c)
    values = [cell.value for cell in cells]
    if all(value is not None for value in values):
        return _finalize_center(values, cells)
    return np.zeros(len(cells)) if np is not None else [0.0] * len(cells)


def dba_loop_time_aware(s, c=None, max_it=10, thr=0.001, mask=None,
                        template=None, cells=None, samples=None, segments=None,
                        requirements=None, coverage=None, constraints=None,
                        keep_averages=False, use_c=False, nb_initial_samples=None,
                        nb_prob_samples=None, return_info=True, **kwargs):
    """Time-aware DBA loop with optional hard coverage requirements.

    The first argument ``s`` may contain the samples directly (as sample
    records), or it may contain one sequence per device while ``samples``
    holds the metadata.  The explicit ``samples`` / ``segments`` argument is
    preferred.

    :param s: Samples or device sequences.  When ``samples`` is given this is
        ignored for sample data.
    :param c: Initial centre, one value per template cell.
        If omitted, values stored on the template cells are used.
    :param max_it: Maximal number of DBA rounds.
    :param thr: Convergence threshold on the average centre difference.
    :param mask: Accepted for compatibility; time-aware mode uses samples.
    :param template: Template cells.  Each cell has a half-open time range.
    :param cells: Alias for ``template``.
    :param samples: Corrected original samples with time spans and devices.
    :param segments: Alias for ``samples``.
    :param requirements: Hard per-device minimum coverage requirements.
    :param coverage: Alias for ``requirements``.
    :param constraints: Alias for ``requirements``.
    :param keep_averages: Keep all intermediate centres.
    :param use_c: Follow the C DTW tie-breaking convention.
    :param return_info: When false, only return the centre.
    :param kwargs: DTW settings (window, penalty, max_step, inner_dist, ...).
    :returns: :class:`TimeAwareDBAResult` (or the centre if
        ``return_info=False``).
    """
    if np is None:
        raise NumpyException('The time-aware DBA mode requires Numpy to be available')

    template = template if template is not None else cells
    sample_arg = samples if samples is not None else segments
    req_arg = requirements if requirements is not None else coverage
    if req_arg is None:
        req_arg = constraints
    if template is None:
        raise ValueError("A template with time ranges is required")
    cell_list = _coerce_cells(template)
    if sample_arg is None:
        # Allow s to be a sample collection when it is already in sample form.
        sample_arg = s
    sample_list = _coerce_samples(sample_arg)
    if not sample_list:
        raise ValueError("At least one sample is required")
    for idx, sample in enumerate(sample_list):
        if sample.index is None:
            sample.index = idx
    if mask is not None:
        # Mask is defined over the original sample order.
        mask_list = list(mask)
        if len(mask_list) == len(sample_list):
            sample_list = [sample for idx, sample in enumerate(sample_list) if mask_list[idx]]
    _fill_missing_values(sample_list)
    center = _resolve_template_center(c, cell_list)
    if len(center) != len(cell_list):
        raise ValueError("The centre must have one value per template cell ({} != {})"
                         .format(len(center), len(cell_list)))
    req_list = _coerce_requirements(req_arg, cell_list, None)
    grouped = _group_samples(sample_list)
    if not grouped:
        raise ValueError("At least one sample is required")

    iterations = []
    avgs = [] if keep_averages else None
    cur = center
    converged = False
    performed_it = 0
    for it in range(max_it):
        performed_it = it + 1
        device_reports = []
        device_alignments = []
        for device, device_samples in grouped:
            dev_reqs = _requirements_for(device, req_list)
            # Convert requirements to cell-index based objects for this device.
            formal_reqs = []
            for req in dev_reqs:
                formal_reqs.append(CoverageRequirement(cell=req.cell, device=device,
                                                       min_seconds=req.min_seconds))
            alignment = constrained_warping_path(
                cur, device_samples, cell_list, requirements=formal_reqs,
                use_c=use_c, **kwargs)
            report = DeviceReport(device=device, path=alignment.path,
                                  cost=alignment.cost, pairs=alignment.pairs,
                                  requirements=alignment.requirements,
                                  feasible=alignment.feasible,
                                  fallback=alignment.fallback)
            if not alignment.feasible:
                # A single pinned end still has an ordinary alignment answer.
                if len(formal_reqs) >= 2:
                    conflict = CoverageConflictError(device, alignment.requirements)
                    report.feasible = False
                    report.used = False
                    report.conflict = conflict
                else:
                    fallback = _fallback_path(cur, device_samples, cell_list,
                                              formal_reqs, use_c=use_c, **kwargs)
                    report.path = fallback.path
                    report.cost = fallback.cost
                    report.pairs = fallback.pairs
                    report.requirements = fallback.requirements
                    report.fallback = True
                    report.feasible = False
                    report.used = True
            device_reports.append(report)
            device_alignments.append((device, report))
        new_center, cell_reports = _aggregate_cells(cell_list, cur, device_alignments)
        new_center = _finalize_center(new_center, cell_list)
        missing_cells = [cell.index for cell in cell_reports if cell.missing]
        conflicts = [report.conflict for report in device_reports if report.conflict is not None]
        iteration = IterationReport(iteration=it, center=new_center,
                                    cells=cell_reports, devices=device_reports,
                                    missing_cells=missing_cells, conflicts=conflicts)
        iterations.append(iteration)
        if avgs is not None:
            avgs.append(new_center)
        if thr is not None and it > 0:
            diff = 0.0
            for value, old in zip(new_center, cur):
                diff += _value_abs_diff(value, old)
            diff /= max(1, len(new_center))
            if diff <= thr:
                converged = True
                cur = new_center
                break
        cur = new_center

    result = TimeAwareDBAResult(center=cur, cells=iterations[-1].cells,
                                devices=iterations[-1].devices,
                                iterations=iterations, missing_cells=iterations[-1].missing_cells,
                                conflicts=iterations[-1].conflicts,
                                converged=converged, performed_it=performed_it,
                                previous_center=center)
    if avgs is not None:
        result.averages = avgs
    if not return_info:
        return cur
    return result


# Common aliases.  They all share the same implementation.
time_aware_dba = dba_loop_time_aware
constrained_dba = dba_loop_time_aware
dba_with_coverage = dba_loop_time_aware
dba_loop_with_constraints = dba_loop_time_aware
dba_loop_temporal = dba_loop_time_aware


def dba_time_aware(s, c=None, **kwargs):
    """One time-aware DBA round (alias of :func:`dba_loop_time_aware` with ``max_it=1``)."""
    kwargs.setdefault("max_it", 1)
    return dba_loop_time_aware(s, c=c, **kwargs)

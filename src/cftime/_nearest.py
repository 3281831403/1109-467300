"""Multi-candidate nearest-time lookup for chunked time axes."""

from datetime import datetime as datetime_python
from datetime import timedelta

import numpy as np

from ._cftime import UNIT_CONVERSION_FACTORS, _datesplit, date2num

_SELECT_VALUES = ("exact", "before", "after", "nearest")

_ALIASES = {
    "tolerance": "max_tolerance",
    "max_distance": "max_tolerance",
    "chunk_slices": "chunks",
    "chunk_size": "chunks",
    "chunk_catalog": "catalog",
    "catalogs": "catalog",
    "catalog_ranges": "catalog",
    "returns": "return_type",
}


def _apply_aliases(constraints):
    merged = {}
    for key, value in constraints.items():
        merged[_ALIASES.get(key, key)] = value
    return merged


def _is_scalar(value):
    if isinstance(value, (str, bytes)):
        return True
    try:
        len(value)
    except TypeError:
        return True
    return False


def _masked(value):
    return value is None or value is np.ma.masked


def _is_date_like(value):
    return (
        isinstance(value, datetime_python)
        or hasattr(value, "calendar")
        or (hasattr(value, "year") and hasattr(value, "month") and hasattr(value, "day"))
    )


def _to_numeric_time(value, units, calendar, has_year_zero):
    if _masked(value):
        return None
    if isinstance(value, (bool, np.bool_)):
        return np.longdouble(value)
    if isinstance(value, (int, float, np.integer, np.floating)):
        return np.longdouble(value)
    if isinstance(value, np.datetime64):
        value = value.tolist()
    if _is_date_like(value):
        return np.longdouble(
            date2num(
                value,
                units,
                calendar=calendar,
                has_year_zero=has_year_zero,
            )
        )
    return np.longdouble(value)


def _values_to_numeric(raw, units, calendar, has_year_zero):
    """Return (finite numeric values, valid mask) for one chunk.

    Masked entries are removed before their stored contents are inspected, so
    the payload of a masked cell never influences a lookup.
    """
    if isinstance(raw, np.ma.MaskedArray):
        data = np.ma.getdata(raw)
        mask = np.array(np.ma.getmaskarray(raw), dtype=bool, copy=True)
        if data.dtype.kind == "O":
            values = []
            extra_mask = []
            base_mask = mask.ravel()
            for position, value in enumerate(data.ravel()):
                if base_mask[position] or _masked(value):
                    values.append(np.nan)
                    extra_mask.append(True)
                    continue
                if isinstance(value, (int, float, np.integer, np.floating)):
                    if isinstance(value, float) and not np.isfinite(value):
                        values.append(np.nan)
                        extra_mask.append(True)
                    else:
                        values.append(np.longdouble(value))
                        extra_mask.append(False)
                    continue
                converted = _to_numeric_time(value, units, calendar, has_year_zero)
                if converted is None or not np.isfinite(converted):
                    values.append(np.nan)
                    extra_mask.append(True)
                else:
                    values.append(converted)
                    extra_mask.append(False)
            data = np.array(values, dtype=np.longdouble).reshape(data.shape)
            mask = np.array(extra_mask, dtype=bool).reshape(data.shape)
    else:
        data = np.asarray(raw)

    if data.dtype.kind == "O":
        values = []
        extra_mask = []
        for value in data.ravel():
            if _masked(value):
                values.append(np.nan)
                extra_mask.append(True)
                continue
            if isinstance(value, (int, float, np.integer, np.floating)):
                if isinstance(value, float) and not np.isfinite(value):
                    values.append(np.nan)
                    extra_mask.append(True)
                else:
                    values.append(np.longdouble(value))
                    extra_mask.append(False)
                continue
            converted = _to_numeric_time(value, units, calendar, has_year_zero)
            if converted is None or not np.isfinite(converted):
                values.append(np.nan)
                extra_mask.append(True)
            else:
                values.append(converted)
                extra_mask.append(False)
        data = np.array(values, dtype=np.longdouble).reshape(data.shape)
        mask = np.array(extra_mask, dtype=bool).reshape(data.shape)
    elif data.dtype.kind in "iu":
        data = data.astype(np.longdouble, copy=False)
    elif data.dtype.kind == "f":
        data = data.astype(np.longdouble, copy=False)
    else:
        data = data.astype(np.longdouble)

    valid = ~mask & np.isfinite(data)
    return data, valid


def _catalog_bounds(entry, units, calendar, has_year_zero):
    """Normalise one catalog entry to (minimum, maximum, known, empty)."""
    if entry is None:
        return None, None, False, False
    if isinstance(entry, dict):
        if entry.get("empty") or entry.get("count") == 0 and (
            "min" not in entry and "max" not in entry
        ):
            return None, None, True, True
        minimum = None
        for key in ("min", "minimum", "valid_min", "lo", "min_time", "time_min"):
            if entry.get(key) is not None:
                minimum = entry[key]
                break
        maximum = None
        for key in ("max", "maximum", "valid_max", "hi", "max_time", "time_max"):
            if entry.get(key) is not None:
                maximum = entry[key]
                break
        if minimum is None and maximum is None:
            return None, None, True, bool(entry.get("empty"))
    elif isinstance(entry, (tuple, list)):
        if len(entry) == 0:
            return None, None, True, True
        if len(entry) != 2:
            return None, None, False, False
        minimum, maximum = entry
    else:
        minimum = None
        maximum = None
        for name in ("min", "minimum", "valid_min", "lo", "min_time", "time_min"):
            if getattr(entry, name, None) is not None:
                minimum = getattr(entry, name)
                break
        for name in ("max", "maximum", "valid_max", "hi", "max_time", "time_max"):
            if getattr(entry, name, None) is not None:
                maximum = getattr(entry, name)
                break
        if minimum is None and maximum is None:
            return None, None, False, False

    minimum = _to_numeric_time(minimum, units, calendar, has_year_zero)
    maximum = _to_numeric_time(maximum, units, calendar, has_year_zero)
    if minimum is None and maximum is None:
        return None, None, True, True
    if minimum is None or maximum is None:
        return None, None, False, False
    if minimum > maximum:
        return None, None, False, False
    return minimum, maximum, True, False


def _normalise_chunk_spec(spec, n):
    if isinstance(spec, slice):
        start = 0 if spec.start is None else int(spec.start)
        stop = n if spec.stop is None else int(spec.stop)
        if spec.step not in (None, 1):
            raise ValueError("only contiguous chunks with step 1 are supported")
        return slice(start, stop)
    if hasattr(spec, "start") and hasattr(spec, "stop"):
        start = 0 if spec.start is None else int(spec.start)
        stop = n if spec.stop is None else int(spec.stop)
        step = getattr(spec, "step", None)
        if step not in (None, 1):
            raise ValueError("only contiguous chunks with step 1 are supported")
        return slice(start, stop)
    if isinstance(spec, dict):
        start = spec.get("start", spec.get("begin", 0))
        stop = spec.get("stop", spec.get("end", n))
        start = 0 if start is None else int(start)
        stop = n if stop is None else int(stop)
        return slice(start, stop)
    if isinstance(spec, (tuple, list)):
        if len(spec) < 2:
            raise ValueError("chunk entries must contain start and stop")
        start, stop = spec[0], spec[1]
        start = 0 if start is None else int(start)
        stop = n if stop is None else int(stop)
        return slice(start, stop)
    raise ValueError("unsupported chunk specification: %r" % (spec,))


def _chunk_specs(passed, nctime, n):
    if passed is None:
        passed = getattr(nctime, "chunk_slices", None)
    if passed is None:
        passed = getattr(nctime, "chunks", None)
    if passed is None:
        return [slice(0, n)]

    if isinstance(passed, (int, np.integer)):
        size = int(passed)
        if size <= 0:
            raise ValueError("chunk size must be positive")
        return [slice(start, min(start + size, n)) for start in range(0, n, size)]

    if isinstance(passed, slice) or (
        hasattr(passed, "start") and not isinstance(passed, (tuple, list, dict))
    ):
        return [_normalise_chunk_spec(passed, n)]

    entries = list(passed)
    if entries and all(
        isinstance(item, (int, np.integer)) and not isinstance(item, (bool, np.bool_))
        for item in entries
    ):
        boundaries = [int(item) for item in entries]
        if boundaries and boundaries[0] != 0:
            boundaries.insert(0, 0)
        if boundaries[-1] != n:
            boundaries.append(n)
        return [
            slice(boundaries[i], boundaries[i + 1])
            for i in range(len(boundaries) - 1)
            if boundaries[i] < boundaries[i + 1]
        ]
    return [_normalise_chunk_spec(item, n) for item in entries]


def _catalog_entries(passed, nctime, count):
    if passed is None:
        passed = getattr(nctime, "chunk_catalog", None)
    if passed is None:
        passed = getattr(nctime, "catalogs", None)
    if passed is None:
        passed = getattr(nctime, "catalog", None)
    if passed is None:
        minimums = getattr(nctime, "chunk_min", None)
        maximums = getattr(nctime, "chunk_max", None)
        if minimums is not None and maximums is not None:
            passed = list(zip(list(minimums), list(maximums)))
    if passed is None:
        return [None] * count
    if isinstance(passed, dict):
        if any(key in passed for key in ("min", "max", "minimum", "maximum")):
            return [passed] + [None] * (count - 1)
        return [passed.get(index) for index in range(count)]
    entries = list(passed)
    if len(entries) < count:
        entries.extend([None] * (count - len(entries)))
    return entries[:count]


def _entries_with_bounds(passed, n, fallback):
    """Split a sequence of chunk-with-bounds entries into slices and catalogs."""
    if passed is None:
        return None, None
    if isinstance(passed, (int, np.integer, slice)):
        return None, None
    if hasattr(passed, "start") and not isinstance(passed, (tuple, list, dict)):
        if any(hasattr(passed, name) for name in ("min", "max", "minimum", "maximum")):
            spec = _normalise_chunk_spec(passed, n)
            return [spec], [passed]
        return None, None
    entries = list(passed)
    if not entries:
        return None, None
    if all(
        isinstance(item, (int, np.integer)) and not isinstance(item, (bool, np.bool_))
        for item in entries
    ):
        return None, None
    specs = []
    catalogs = []
    has_bounds = False
    for entry in entries:
        if isinstance(entry, dict):
            start = entry.get("start", entry.get("begin", 0))
            stop = entry.get("stop", entry.get("end", n))
            specs.append(slice(0 if start is None else int(start),
                                n if stop is None else int(stop)))
            catalogs.append(entry)
            has_bounds = True
        elif hasattr(entry, "start") and hasattr(entry, "stop"):
            specs.append(_normalise_chunk_spec(entry, n))
            if any(
                hasattr(entry, name)
                for name in ("min", "max", "minimum", "maximum")
            ):
                catalogs.append(entry)
                has_bounds = True
            else:
                catalogs.append(None)
        else:
            specs.append(_normalise_chunk_spec(entry, n))
            catalogs.append(None)
    return specs, catalogs if has_bounds else None


class _Chunk:
    __slots__ = ("index", "start", "stop", "lo", "hi", "known", "empty", "values", "valid")

    def __init__(self, index, chunk_slice, bounds):
        self.index = index
        self.start = chunk_slice.start
        self.stop = chunk_slice.stop
        self.lo, self.hi, self.known, self.empty = bounds
        self.values = None
        self.valid = None

    def load(self, nctime, units, calendar, has_year_zero):
        if self.values is not None:
            return self.values, self.valid
        raw = nctime[slice(self.start, self.stop)]
        self.values, self.valid = _values_to_numeric(
            raw, units, calendar, has_year_zero
        )
        if not self.known:
            if self.valid.any():
                valid_values = self.values[self.valid]
                self.lo = np.min(valid_values)
                self.hi = np.max(valid_values)
            else:
                self.empty = True
            self.known = True
        return self.values, self.valid


def _tolerance_in_units(max_tolerance, units):
    if max_tolerance is None:
        return None
    if isinstance(max_tolerance, timedelta):
        unit, _ = _datesplit(units)
        factor = UNIT_CONVERSION_FACTORS.get(unit)
        if factor is None:
            raise ValueError("unsupported time units for tolerance: %r" % (unit,))
        return np.longdouble(max_tolerance.total_seconds() * 1000000.0 / factor)
    if isinstance(max_tolerance, np.timedelta64):
        return np.longdouble(
            max_tolerance.astype("timedelta64[us]").astype(np.int64) / 1000000.0
        )
    value = np.longdouble(max_tolerance)
    if value < 0:
        raise ValueError("max_tolerance must not be negative")
    return value


def _distance_to_interval(query, lo, hi):
    if query < lo:
        return lo - query
    if query > hi:
        return query - hi
    return np.longdouble(0)


def _chunk_arrays(chunk):
    indices = np.nonzero(chunk.valid)[0]
    values = chunk.values[indices]
    return indices.astype(np.int64, copy=False), values


def _chunk_distance(chunk, query, select):
    """Best possible distance for this chunk, or None if it cannot qualify."""
    lo, hi = chunk.lo, chunk.hi
    if select == "exact":
        return np.longdouble(0) if lo <= query <= hi else None
    if select == "before":
        return np.longdouble(0) if lo < query else None
    if select == "after":
        return np.longdouble(0) if hi > query else None
    return _distance_to_interval(query, lo, hi)


def _order_chunks(chunks, query, select, tolerance):
    keyed = []
    for position, chunk in enumerate(chunks):
        if chunk.empty:
            continue
        if chunk.known:
            distance = _chunk_distance(chunk, query, select)
            if distance is None:
                continue
            if tolerance is not None and distance > tolerance and select == "nearest":
                continue
            step_distance = distance
        else:
            step_distance = np.longdouble(np.inf)
        keyed.append((step_distance, position, chunk))
    keyed.sort(key=lambda item: (item[0], item[1]))
    return [item[2] for item in keyed]


def _prunable(chunk, query, select, best):
    """True when this chunk cannot hold anything closer than *best*."""
    if chunk.empty:
        return True
    if not chunk.known:
        return False
    lo, hi = chunk.lo, chunk.hi
    if select == "exact":
        return best is not None and not (lo <= query <= hi)
    if select == "before":
        return best is not None and hi < best
    if select == "after":
        return best is not None and lo > best
    return best is not None and _distance_to_interval(query, lo, hi) > best


def _is_all_numeric(values):
    if isinstance(values, (int, float, np.integer, np.floating, np.timedelta64)):
        return not isinstance(values, (bool, np.bool_))
    array = np.asanyarray(values)
    if array.dtype.kind in "iuf":
        return True
    if np.ma.isMaskedArray(values):
        array = np.ma.getdata(values)
    if array.dtype.kind == "O":
        return all(
            isinstance(value, (int, float, np.integer, np.floating))
            and not isinstance(value, (bool, np.bool_))
            for value in np.ravel(array)
        )
    return False


def _to_numeric_query(dates, nctime, calendar, has_year_zero):
    if _is_all_numeric(dates):
        return np.ma.asarray(dates)
    return np.ma.asarray(
        date2num(
            dates,
            nctime.units,
            calendar=calendar,
            has_year_zero=has_year_zero,
        )
    )


def _chunk_candidates(chunk, query, select, tolerance):
    """Return (original_indices, values, deltas) for potentially useful cells."""
    indices, values = _chunk_arrays(chunk)
    deltas = values - query
    absolute = np.abs(deltas)
    if select == "exact":
        selected = absolute == 0
    elif select == "before":
        selected = deltas < 0
    elif select == "after":
        selected = deltas > 0
    else:
        selected = np.ones(deltas.shape, dtype=bool)
    if tolerance is not None and select != "exact":
        selected &= absolute <= tolerance
    return indices[selected] + chunk.start, values[selected], deltas[selected]


def _select_candidates(candidates, select, tolerance):
    if not candidates:
        return []
    index_parts, value_parts, delta_parts = [], [], []
    for indices, values, deltas in candidates:
        index_parts.append(indices)
        value_parts.append(values)
        delta_parts.append(deltas)
    indices = np.concatenate(index_parts)
    values = np.concatenate(value_parts)
    deltas = np.concatenate(delta_parts)

    if select == "exact":
        chosen = np.abs(deltas) == 0
    elif select == "before":
        chosen = values == values.max()
    elif select == "after":
        chosen = values == values.min()
    else:
        best_distance = np.abs(deltas).min()
        if tolerance is not None and best_distance > tolerance:
            return []
        chosen = np.abs(deltas) == best_distance

    order = np.lexsort((indices, chosen))
    chosen_indices = indices[order][chosen[order]]
    chosen_values = values[order][chosen[order]]
    chosen_deltas = deltas[order][chosen[order]]

    unique_indices = []
    unique_values = []
    unique_deltas = []
    seen = set()
    for index, value, delta in zip(
        chosen_indices.tolist(), chosen_values, chosen_deltas
    ):
        if index in seen:
            continue
        seen.add(index)
        unique_indices.append(index)
        unique_values.append(value)
        unique_deltas.append(delta)
    return list(zip(unique_indices, unique_values, unique_deltas))


def _reason_for_miss(select, tolerance, saw_valid, axis_has_values):
    if not saw_valid:
        if tolerance is not None and axis_has_values:
            return "out_of_tolerance"
        return "empty_axis"
    if select == "exact":
        return "no_exact_match"
    if select == "before":
        return "out_of_tolerance" if tolerance is not None else "no_before"
    if select == "after":
        return "out_of_tolerance" if tolerance is not None else "no_after"
    return "out_of_tolerance"


def _reason_details(select, tolerance, saw_valid, axis_has_values, chunks):
    """Explain why no candidate was returned, in structured form."""
    if not saw_valid and axis_has_values:
        detail = "all_candidate_chunks_outside_tolerance"
    elif not saw_valid:
        detail = "no_valid_values_in_scanned_chunks"
    elif select == "exact":
        detail = "no_time_equal_to_query"
    elif select == "before":
        detail = "no_time_strictly_before_query"
    elif select == "after":
        detail = "no_time_strictly_after_query"
    else:
        detail = "nearest_outside_tolerance"
    return {
        "kind": detail,
        "tolerance": None if tolerance is None else float(tolerance),
        "scanned_chunks": sum(1 for chunk in chunks if chunk.values is not None),
        "catalog_chunks": sum(1 for chunk in chunks if chunk.known),
    }


def _lookup_one(query, chunks, nctime, units, calendar, has_year_zero, select, tolerance):
    ordered = _order_chunks(chunks, query, select, tolerance)
    candidates = []
    best = tolerance if select == "nearest" else None
    saw_valid = False

    for chunk in ordered:
        if _prunable(chunk, query, select, best):
            continue
        values, valid = chunk.load(nctime, units, calendar, has_year_zero)
        if valid.any():
            saw_valid = True
        chunk_candidates = _chunk_candidates(chunk, query, select, tolerance)
        if chunk_candidates[0].size:
            candidates.append(chunk_candidates)
            distances = np.abs(chunk_candidates[2])
            if select == "nearest":
                value = distances.min()
                best = value if best is None else min(best, value)
            elif select == "before":
                value = chunk_candidates[1].max()
                best = value if best is None else max(best, value)
            elif select == "after":
                value = chunk_candidates[1].min()
                best = value if best is None else min(best, value)
            elif select == "exact":
                best = query

    return _select_candidates(candidates, select, tolerance), saw_valid


def _records(dates, nctime, select, calendar, has_year_zero, constraints, numeric=False):
    try:
        nctime.units
    except AttributeError:
        raise AttributeError("netcdf time variable is missing a 'units' attribute")
    if select not in _SELECT_VALUES:
        raise ValueError(
            "%s is not an option for the **select** argument." % select
        )

    if calendar is None:
        calendar = getattr(nctime, "calendar", None)

    shape = getattr(nctime, "shape", None)
    n = shape[0] if shape is not None and len(shape) else len(nctime)
    chunks_passed = constraints.get("chunks")
    catalog_passed = constraints.get("catalog")
    embedded_specs, embedded_catalogs = _entries_with_bounds(chunks_passed, n, None)
    if embedded_specs is not None:
        if catalog_passed is None:
            catalog_passed = embedded_catalogs
        chunks_passed = embedded_specs
    chunk_slices = _chunk_specs(chunks_passed, nctime, n)
    catalogs = _catalog_entries(
        catalog_passed, nctime, len(chunk_slices)
    )
    chunks = []
    for index, (chunk_slice, entry) in enumerate(zip(chunk_slices, catalogs)):
        bounds = _catalog_bounds(
            entry, nctime.units, calendar, has_year_zero
        )
        chunks.append(_Chunk(index, chunk_slice, bounds))

    tolerance = _tolerance_in_units(constraints.get("max_tolerance"), nctime.units)

    raw_array = None
    if numeric:
        scalar_input = _is_scalar(dates) and not isinstance(dates, np.ndarray)
        if scalar_input:
            numeric_scalar = dates
            value_array = np.ma.asarray([numeric_scalar], dtype=np.longdouble)
            raw_values = [numeric_scalar]
        else:
            value_array = np.ma.asarray(dates, dtype=np.longdouble).ravel()
            if isinstance(dates, np.ma.MaskedArray):
                raw_values = list(np.ma.getdata(dates).ravel())
            else:
                raw_values = list(np.asanyarray(dates).ravel())
    else:
        raw_array = np.asanyarray(dates)
        scalar_input = getattr(raw_array, "shape", ()) == ()
        value_array = _to_numeric_query(
            dates, nctime, calendar, has_year_zero
        ).ravel()
        raw_values = list(np.asanyarray(dates, dtype=object).ravel())
        if scalar_input and len(raw_values) != 1:
            raw_values = [dates]
    mask_array = np.ma.getmaskarray(value_array)

    if scalar_input:
        raw_values = raw_values or [dates]
        value_items = [value_array[0]]
        mask_items = [bool(mask_array[0])]
    else:
        value_items = [value_array[i] for i in range(value_array.size)]
        mask_items = [bool(mask_array[i]) for i in range(value_array.size)]

    records = []
    axis_has_values = any(not chunk.empty for chunk in chunks)
    for position, (raw_query, query_value, query_is_masked) in enumerate(
        zip(raw_values, value_items, mask_items)
    ):
        if raw_array is not None and not scalar_input:
            raw_query = raw_array.ravel()[position]
        if query_is_masked:
            records.append(_missing_record(raw_query, select, "missing_query"))
            continue
        data_value = np.ma.getdata(query_value) if np.ma.isMaskedArray(query_value) else query_value
        query_number = np.longdouble(data_value)
        if not np.isfinite(query_number):
            records.append(_missing_record(raw_query, select, "missing_query"))
            continue

        selected, saw_valid = _lookup_one(
            query_number,
            chunks,
            nctime,
            nctime.units,
            calendar,
            has_year_zero,
            select,
            tolerance,
        )
        indices = [int(item[0]) for item in selected]
        deltas = [float(item[2]) for item in selected]
        times = [float(item[1]) for item in selected]
        reason = None if selected else _reason_for_miss(
            select, tolerance, saw_valid, axis_has_values
        )
        details = None if selected else _reason_details(
            select, tolerance, saw_valid, axis_has_values, chunks
        )
        records.append(
            _LookupRecord(
                {
                    "query": raw_query,
                    "select": select,
                    "indices": indices,
                    "deltas": deltas,
                    "abs_deltas": [abs(delta) for delta in deltas],
                    "times": times,
                    "reason": reason,
                    "details": details,
                    "status": "ok" if reason is None else reason,
                }
            )
        )

    return records


def _missing_record(query, select, reason):
    return _LookupRecord(
        {
            "query": query,
            "select": select,
            "indices": [],
            "deltas": [],
            "abs_deltas": [],
            "times": [],
            "reason": reason,
            "details": {"kind": reason},
            "status": reason,
        }
    )


class _LookupRecord(dict):
    """A dictionary that also exposes its fields as attributes."""

    __slots__ = ()

    def __getattr__(self, name):
        try:
            return self[name]
        except KeyError:
            raise AttributeError(name)

    def __repr__(self):
        return "LookupRecord(indices=%r, deltas=%r, reason=%r)" % (
            self["indices"],
            self["deltas"],
            self["reason"],
        )


def _result(record, return_type):
    if return_type in (None, "records", "dict", "records_with_reason"):
        return record
    if return_type in ("indices", "index", "list"):
        return record["indices"]
    if return_type in ("deltas", "differences", "delta"):
        return record["deltas"]
    if return_type in ("times", "values"):
        return record["times"]
    if return_type in ("status", "reasons"):
        return record["status"]
    return record


def date2index_all(
    dates,
    nctime,
    calendar=None,
    select="nearest",
    has_year_zero=None,
    max_tolerance=None,
    chunks=None,
    catalog=None,
    **constraints,
):
    """Return every matching original index for each requested date.

    This is the multi-record companion of :func:`cftime.date2index`.  The
    original single-index function is unchanged; this function returns one
    record per requested date, always in request order.  Each record is a
    dictionary with ``indices`` (original indices in ascending order),
    ``deltas`` (observation time minus query time, in the units of
    ``nctime.units``), ``abs_deltas``, ``times`` (the original numeric time
    values), and ``reason``/``status`` (``None``/``"ok"`` when candidates
    were found).  Equal time values at different original indices are
    separate observations and are all reported.

    **dates**: A datetime object or a sequence of datetime objects.  They are
    converted with ``nctime.units`` and *nctime*'s calendar (or **calendar**
    when given).

    **nctime**: A time variable object with ``units``; it must support
    contiguous slicing, ``len()`` and either ``shape`` or ``__len__``.

    **select**: ``'exact'`` returns all records equal to the query;
    ``'before'`` and ``'after'`` return all records tied at the closest
    strictly earlier/later time; ``'nearest'`` returns all records tied at
    the minimum absolute distance.  Records are reported in original-index
    order.

    **max_tolerance**: Largest accepted distance from the query, expressed in
    the time units of *nctime* (or a :class:`datetime.timedelta`).  A query
    with no candidate inside this bound is reported with
    ``reason='out_of_tolerance'`` and does not prevent other queries in the
    same call from succeeding.

    **chunks** and **catalog**: ``chunks`` may be a chunk size, a sequence of
    slices, or ``(start, stop)`` pairs.  ``catalog`` may hold one entry per
    chunk with the actual valid minimum and maximum time of that chunk
    (``(min, max)``, a dictionary with ``min``/``max``, or an object with
    those attributes).  A catalog range that cannot contain a candidate
    prevents that chunk from being sliced.  If ``chunks``/``catalog`` are
    omitted, ``nctime.chunks``/``nctime.catalog`` (and a few equivalent
    spellings) are used when present; otherwise the whole axis is one
    chunk.  A missing catalog entry is treated as unknown and read.

    Masked entries are ignored entirely, including their stored values.
    """
    constraints = _apply_aliases(constraints)
    for key in ("chunks", "catalog", "max_tolerance"):
        if constraints.get(key) is not None:
            continue
        constraints[key] = locals()[key]
    return_type = constraints.pop("return_type", None)
    records = _records(
        dates,
        nctime,
        select,
        calendar,
        has_year_zero,
        constraints,
        numeric=False,
    )
    if return_type is None:
        return records
    return [_result(record, return_type) for record in records]


def time2index_all(
    times,
    nctime,
    calendar=None,
    select="nearest",
    max_tolerance=None,
    chunks=None,
    catalog=None,
    **constraints,
):
    """Numeric-time counterpart of :func:`date2index_all`.

    **times** are already in the units of *nctime*; all other arguments have
    the same meaning as in :func:`date2index_all`.
    """
    constraints = _apply_aliases(constraints)
    for key in ("chunks", "catalog", "max_tolerance"):
        if constraints.get(key) is not None:
            continue
        constraints[key] = locals()[key]
    return_type = constraints.pop("return_type", None)
    records = _records(
        times,
        nctime,
        select,
        calendar,
        None,
        constraints,
        numeric=True,
    )
    if return_type is None:
        return records
    return [_result(record, return_type) for record in records]


# Convenience spelling for callers that describe the operation rather than the
# legacy entry point.
date2index_multi = date2index_all

__all__ = ["date2index_all", "time2index_all", "date2index_multi"]

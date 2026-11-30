"""Average ranks for run-length compressed readings.

A :class:`CountPage` stores runs of equal readings together with the original
position interval covered by each run.  :class:`RankIndex` consumes pages once
and answers rank queries against a union of scopes without expanding the runs.

Ranks follow the same convention as :func:`bottleneck.nanrankdata`: ranks start
at one and tied values receive the average of the positions they occupy.  The
ranking population is the complete eligible scope, not merely the rows chosen
for display.  Missing readings occupy their original positions but do not
contribute to the denominator.  Values excluded from a scope are reported
separately from missing values.
"""

from __future__ import annotations

from bisect import bisect_left
from dataclasses import dataclass
from fractions import Fraction
import heapq
import operator
from typing import Any

import numpy as np

__all__ = [
    "CountPage",
    "CompressedPage",
    "RankIndex",
    "RankResult",
    "ValueRankResult",
    "CompressedRankIndex",
    "CountRankIndex",
    "build_index",
    "make_index",
    "rankdata_counts",
    "nanrankdata_counts",
    "rankdata_pages",
    "nanrankdata_pages",
    "rankdata_compressed",
    "nanrankdata_compressed",
]


_ALL_SEGMENTS = object()


def _is_missing(value: Any) -> bool:
    if value is None or value is np.ma.masked:
        return True
    if isinstance(value, (float, np.floating)):
        return bool(np.isnan(value))
    if isinstance(value, (complex, np.complexfloating)):
        return bool(np.isnan(value.real) or np.isnan(value.imag))
    try:
        return bool(value != value)
    except (TypeError, ValueError):
        return False


def _as_int(value: Any, name: str = "value") -> int:
    if isinstance(value, (bool, np.bool_)):
        raise TypeError(f"`{name}` must be an integer")
    if isinstance(value, (int, np.integer)):
        result = int(value)
    elif isinstance(value, (float, np.floating)):
        if not np.isfinite(value) or not float(value).is_integer():
            raise TypeError(f"`{name}` must be an integer")
        result = int(value)
    else:
        try:
            result = operator.index(value)
        except TypeError as exc:
            raise TypeError(f"`{name}` must be an integer") from exc
    if result < 0:
        raise ValueError(f"`{name}` must be non-negative")
    return result


def _as_array(value: Any, dtype: Any = None) -> np.ndarray:
    if isinstance(value, np.ndarray):
        return value.astype(dtype, copy=False) if dtype is not None else value
    return np.asarray(value, dtype=dtype)


def _is_ragged(value: Any) -> bool:
    if not isinstance(value, (list, tuple)) or not value:
        return False
    if any(isinstance(item, (CountPage, dict)) for item in value):
        return False
    first = np.ndim(value[0])
    return first > 0 and any(np.ndim(item) != first for item in value)


def _is_record_list(value: Any) -> bool:
    if not isinstance(value, (list, tuple)) or not value:
        return False
    if not all(isinstance(item, dict) for item in value):
        return False
    scalar_keys = (
        "value",
        "values",
        "a",
        "readings",
        "count",
        "counts",
        "start",
        "starts",
        "stop",
        "stops",
    )
    return all(
        not any(
            isinstance(item.get(key), (list, tuple, np.ndarray))
            for key in scalar_keys
            if key in item
        )
        for item in value
    )


def _get_field(obj: Any, *names: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        for name in names:
            if name in obj:
                return obj[name]
        return default
    for name in names:
        if hasattr(obj, name):
            return getattr(obj, name)
    return default


@dataclass
class CountPage:
    """A compressed page of nondecreasing readings.

    Parameters
    ----------
    values : array_like
        One reading for each run.  Missing readings are represented by NaN.
    counts : array_like
        Number of original positions covered by each run.  If omitted, the
        interval length is used when starts and stops are given, otherwise each
        run covers one position.
    starts, stops : array_like, optional
        Original position intervals.  ``stops`` is exclusive.  A scalar start is
        the beginning of a page whose runs are contiguous.  If both are omitted
        the runs are placed after the preceding page in input order.
    segment : hashable or array_like, optional
        Segment label for the page, or one label per run.  When omitted the
        page belongs to the common default segment shared by all pages.
    eligible : bool or array_like, optional
        Whether a run may contribute to a ranking.  Ineligible runs remain
        visible in query output but are distinct from missing readings.

    Notes
    -----
    Count pages are naturally read-only.  Adjacent runs with the same reading
    and segment are not required to be merged; scopes add them regardless.
    """

    values: Any
    counts: Any = None
    starts: Any = None
    stops: Any = None
    segment: Any = None
    eligible: Any = None

    def __post_init__(self) -> None:
        if np.ndim(self.values) != 1:
            raise ValueError("`values` must be one-dimensional")
        length = len(self.values)
        for name in ("counts", "starts", "stops"):
            value = getattr(self, name)
            if value is None or np.ndim(value) == 0:
                continue
            if np.ndim(value) != 1 or len(value) != length:
                raise ValueError(f"`{name}` must match the length of `values`")
        if self.eligible is not None and np.ndim(self.eligible) != 0:
            if np.ndim(self.eligible) != 1:
                raise ValueError("`eligible` must be one-dimensional")
            eligible_length = len(self.eligible)
            if eligible_length != length:
                total = self.length
                if eligible_length != total:
                    raise ValueError(
                        "`eligible` must match either `values` or the expanded "
                        "number of original positions"
                    )
        if self.segment is not None and np.ndim(self.segment) != 0:
            if np.ndim(self.segment) != 1 or len(self.segment) != length:
                raise ValueError(
                    "`segment` must be a scalar or match the length of `values`"
                )

    @property
    def length(self) -> int:
        if self.counts is not None:
            return int(sum(_as_int(item, "count") for item in _as_array(self.counts)))
        if self.starts is not None and self.stops is not None:
            if np.ndim(self.starts) and np.ndim(self.stops):
                return int(
                    sum(
                        _as_int(stop, "stop") - _as_int(start, "start")
                        for start, stop in zip(
                            _as_array(self.starts), _as_array(self.stops)
                        )
                    )
                )
        return len(self.values)

    def __len__(self) -> int:
        return len(self.values)

    def __iter__(self):
        counts = self.counts if self.counts is not None else [1] * len(self)
        return iter(zip(self.values, counts, strict=False))


CompressedPage = CountPage


@dataclass
class _Row:
    id: int
    page: int
    segment: Any
    value: Any
    count: int
    start: int
    stop: int
    eligible: bool
    missing: bool


@dataclass
class _PageSpec:
    values: np.ndarray
    counts: np.ndarray | None
    starts: Any
    stops: Any
    segment: Any
    eligible: Any
    page_index: int


def _coerce_page(obj: Any, page_index: int) -> _PageSpec:
    if isinstance(obj, CountPage):
        return _PageSpec(
            _as_array(obj.values),
            None if obj.counts is None else _as_array(obj.counts),
            obj.starts,
            obj.stops,
            obj.segment,
            obj.eligible,
            page_index,
        )
    if isinstance(obj, dict):
        values = _get_field(obj, "values", "a", "readings", "value")
        if values is None:
            raise TypeError("a page dictionary must contain `values`")
        return _PageSpec(
            _as_array(values),
            _as_array(_get_field(obj, "counts", "count", "repeats"))
            if _get_field(obj, "counts", "count", "repeats") is not None
            else None,
            _get_field(obj, "starts", "start", "origins", "offsets"),
            _get_field(obj, "stops", "stop", "ends"),
            _get_field(obj, "segment", "segments", "scope", "group"),
            _get_field(obj, "eligible", "include", "mask"),
            page_index,
        )
    if isinstance(obj, (tuple, list)):
        if len(obj) < 1:
            raise TypeError("a page tuple must contain values")
        optional = list(obj[1:]) + [None] * 5
        return _PageSpec(
            _as_array(obj[0]),
            None if optional[0] is None else _as_array(optional[0]),
            optional[1],
            optional[2],
            optional[3],
            optional[4],
            page_index,
        )
    return _PageSpec(_as_array(obj), None, None, None, None, None, page_index)


def _page_specs(
    pages: Any,
    values: Any,
    counts: Any,
    starts: Any,
    stops: Any,
    segments: Any,
    eligible: Any,
) -> list[_PageSpec]:
    if pages is not None:
        if isinstance(pages, CountPage):
            return [_coerce_page(pages, 0)]
        if isinstance(pages, dict):
            return [_coerce_page(pages, 0)]
        if isinstance(pages, np.ndarray) and pages.ndim == 1:
            return [_coerce_page(pages, 0)]
        if isinstance(pages, (list, tuple)):
            if not pages:
                return []
            if all(isinstance(item, (CountPage, dict)) for item in pages):
                return [_coerce_page(item, i) for i, item in enumerate(pages)]
            if all(isinstance(item, (tuple, list)) for item in pages):
                return [_coerce_page(item, i) for i, item in enumerate(pages)]
            if all(np.ndim(item) == 1 for item in pages):
                return [_coerce_page(item, i) for i, item in enumerate(pages)]
            raise TypeError("could not interpret `pages`")
        raise TypeError("could not interpret `pages`")

    if values is None:
        return []

    if _is_record_list(values):
        specs = []
        for i, item in enumerate(values):
            record = {key: value for key, value in item.items() if key != "value"}
            if "values" not in record:
                record["values"] = [item.get("value", item.get("a"))]
            for key, aliases in (
                ("counts", ("count", "repeats")),
                ("starts", ("start", "origins", "offsets")),
                ("stops", ("stop", "ends")),
            ):
                if key not in record:
                    for alias in aliases:
                        if alias in item:
                            record[key] = [item[alias]]
                            break
            spec = _coerce_page(record, i)
            specs.append(
                _PageSpec(
                    spec.values,
                    spec.counts,
                    spec.starts,
                    spec.stops,
                    spec.segment,
                    spec.eligible,
                    i,
                )
            )
        return specs

    if isinstance(values, (list, tuple)) and _is_ragged(values):
        page_values = list(values)
        page_counts = None
        if counts is not None and isinstance(counts, (list, tuple)):
            page_counts = list(counts)
        page_starts = starts if isinstance(starts, (list, tuple)) else None
        page_stops = stops if isinstance(stops, (list, tuple)) else None
        page_segments = segments if isinstance(segments, (list, tuple)) else None
        page_eligible = eligible if isinstance(eligible, (list, tuple)) else None
        specs = []
        for i, vals in enumerate(page_values):
            specs.append(
                _PageSpec(
                    _as_array(vals),
                    None
                    if page_counts is None or page_counts[i] is None
                    else _as_array(page_counts[i]),
                    None if page_starts is None else page_starts[i],
                    None if page_stops is None else page_stops[i],
                    None if page_segments is None else page_segments[i],
                    None if page_eligible is None else page_eligible[i],
                    i,
                )
            )
        return specs

    arr = _as_array(values)
    count_arr = None if counts is None else _as_array(counts)

    if arr.ndim == 1:
        segment = segments
        elig = eligible
        if segment is not None and np.ndim(segment) > 1:
            raise ValueError("`segments` must be a scalar or one-dimensional")
        if elig is not None and np.ndim(elig) > 1:
            raise ValueError("`eligible` must be a scalar or one-dimensional")
        return [_PageSpec(arr, count_arr, starts, stops, segment, elig, 0)]

    if arr.ndim != 2:
        raise ValueError("`values` must be one- or two-dimensional")

    n_pages = arr.shape[0]
    if count_arr is not None and count_arr.shape != arr.shape:
        if count_arr.ndim == 0:
            count_arr = np.full(arr.shape, count_arr)
        elif count_arr.ndim == 1 and len(count_arr) == n_pages:
            count_arr = np.repeat(count_arr[:, None], arr.shape[1], axis=1)
        else:
            raise ValueError("`counts` must match the shape of `values`")

    def page_field(field: Any, name: str) -> list[Any]:
        if field is None or np.ndim(field) == 0:
            return [field] * n_pages
        field_arr = _as_array(field)
        if field_arr.shape == arr.shape:
            return [field_arr[i] for i in range(n_pages)]
        if field_arr.ndim == 1 and len(field_arr) == n_pages:
            return list(field_arr)
        raise ValueError(f"`{name}` must be scalar, page-level, or match `values`")

    start_pages = page_field(starts, "starts")
    stop_pages = page_field(stops, "stops")
    segment_pages = page_field(segments, "segments")
    eligible_pages = page_field(eligible, "eligible")

    return [
        _PageSpec(
            arr[i],
            None if count_arr is None else count_arr[i],
            start_pages[i],
            stop_pages[i],
            segment_pages[i],
            eligible_pages[i],
            i,
        )
        for i in range(n_pages)
    ]


def _normalize_ranges(ranges: Any) -> tuple[tuple[int, int], ...] | None:
    if ranges is None:
        return None
    if isinstance(ranges, slice):
        if ranges.stop is None:
            raise ValueError("range slices must have a stop")
        ranges = [(ranges.start or 0, ranges.stop)]
    elif isinstance(ranges, range):
        ranges = [(ranges.start, ranges.stop)]
    elif isinstance(ranges, np.ndarray) and ranges.ndim == 2 and ranges.shape[1] == 2:
        ranges = [tuple(item) for item in ranges]
    elif isinstance(ranges, np.ndarray) and ranges.ndim == 1:
        if ranges.size == 2:
            ranges = [(ranges[0], ranges[1])]
        else:
            raise ValueError("position ranges must contain start/stop pairs")
    elif isinstance(ranges, list) and ranges and all(
        isinstance(item, np.ndarray) and item.ndim == 1 and len(item) == 2
        for item in ranges
    ):
        ranges = [tuple(item) for item in ranges]
    elif isinstance(ranges, (tuple, list)) and len(ranges) == 2:
        if np.ndim(ranges[0]) == 0 and np.ndim(ranges[1]) == 0:
            ranges = [ranges]

    result = []
    for item in ranges:
        if isinstance(item, slice):
            if item.stop is None:
                raise ValueError("range slices must have a stop")
            start = 0 if item.start is None else item.start
            stop = item.stop
        else:
            try:
                start, stop = item
            except (TypeError, ValueError) as exc:
                raise ValueError("position ranges must be start/stop pairs") from exc
        start = _as_int(start, "range start")
        stop = _as_int(stop, "range stop")
        if stop < start:
            raise ValueError("range stop must not be smaller than range start")
        if stop > start:
            result.append((start, stop))
    if not result:
        return ()
    result.sort()
    merged = [result[0]]
    for start, stop in result[1:]:
        last_start, last_stop = merged[-1]
        if start <= last_stop:
            merged[-1] = (last_start, max(last_stop, stop))
        else:
            merged.append((start, stop))
    return tuple(merged)


def _clip_intervals(
    start: int, stop: int, intervals: tuple[tuple[int, int], ...] | None
):
    if intervals is None:
        return ((start, stop),) if stop > start else ()
    if not intervals:
        return ()
    start_index = bisect_left(intervals, (start,))
    if start_index and intervals[start_index - 1][1] > start:
        start_index -= 1
    result = []
    for left, right in intervals[start_index:]:
        if left >= stop:
            break
        if right <= start:
            continue
        left = max(left, start)
        right = min(right, stop)
        if right > left:
            result.append((left, right))
    return tuple(result)


@dataclass
class _ScopeStats:
    value_counts: dict[Any, int]
    sorted_values: list[Any]
    cumulative: list[int]
    row_contributions: dict[int, int]
    missing_count: int
    total_count: int

    @classmethod
    def empty(cls) -> _ScopeStats:
        return cls({}, [], [], {}, 0, 0)

    def finish(self) -> None:
        self.sorted_values = sorted(self.value_counts)
        running = 0
        self.cumulative = []
        for value in self.sorted_values:
            self.cumulative.append(running)
            running += self.value_counts[value]
        self.total_count = running

    def equal_count(self, value: Any) -> int:
        if _is_missing(value):
            return 0
        return self.value_counts.get(value, 0)

    def rank2(self, value: Any) -> int | None:
        if _is_missing(value):
            return None
        index = bisect_left(self.sorted_values, value)
        if index == len(self.sorted_values) or self.sorted_values[index] != value:
            return None
        less = self.cumulative[index]
        equal = self.value_counts[value]
        return 2 * less + equal + 1

    def rank(self, value: Any) -> Fraction | None:
        numerator = self.rank2(value)
        return None if numerator is None else Fraction(numerator, 2)


class RankIndex:
    """Index compressed count pages for repeated average-rank queries.

    Pages are consumed once.  Each query selects a scope by segment, page, and
    original position range, then returns average ranks computed against the
    union of the selected original positions.  Overlapping scopes and repeated
    pages contribute a position only once.

    Parameters
    ----------
    pages : sequence of CountPage, optional
        Pages to index.
    values, counts, starts, stops, segments, eligible : optional
        Alternative array-oriented input accepted by :class:`CountPage`.

    Examples
    --------
    >>> first = bn.CountPage([5, 7], [3, 4])
    >>> second = bn.CountPage([5, 9], [2, 1])
    >>> index = bn.RankIndex([first, second])
    >>> index.value_ranks([5]).rank
    array([ 3.])
    >>> index.value_ranks([5], pages=1).rank
    array([ 1.5])
    """

    def __init__(
        self,
        pages: Any = None,
        *,
        values: Any = None,
        counts: Any = None,
        starts: Any = None,
        stops: Any = None,
        segments: Any = None,
        eligible: Any = None,
    ) -> None:
        self._rows: list[_Row] = []
        if (
            pages is not None
            and values is None
            and any(
                field is not None
                for field in (counts, starts, stops, segments, eligible)
            )
            and isinstance(pages, (list, tuple))
            and not all(isinstance(item, (CountPage, dict)) for item in pages)
        ):
            values = pages
            pages = None
        self._pages: list[_PageSpec] = _page_specs(
            pages, values, counts, starts, stops, segments, eligible
        )
        self._cache: dict[Any, _ScopeStats] = {}
        self._build_rows()

    def _build_rows(self) -> None:
        self._rows = []
        cursor = 0
        next_id = 0
        for spec in self._pages:
            values = spec.values
            length = len(values)
            if length == 0:
                continue
            counts = spec.counts
            starts = spec.starts
            stops = spec.stops

            if counts is None:
                if starts is not None and stops is not None:
                    if np.ndim(starts) == 0 or np.ndim(stops) == 0:
                        raise ValueError(
                            "counts must be given for scalar page starts/stops"
                        )
                    run_counts = [
                        _as_int(stop, "stop") - _as_int(start, "start")
                        for start, stop in zip(_as_array(starts), _as_array(stops))
                    ]
                else:
                    run_counts = [1] * length
            else:
                run_counts = [
                    _as_int(item, "count") for item in _as_array(counts).ravel()
                ]
                if len(run_counts) != length:
                    raise ValueError("`counts` must match `values`")

            if starts is None:
                if stops is not None and np.ndim(stops):
                    stop_values = [_as_int(item, "stop") for item in _as_array(stops)]
                    run_starts = []
                    previous = cursor
                    for stop in stop_values:
                        run_starts.append(previous)
                        previous = stop
                else:
                    run_starts = []
                    previous = cursor
                    for count in run_counts:
                        run_starts.append(previous)
                        previous += count
            elif np.ndim(starts) == 0:
                run_starts = []
                previous = _as_int(starts, "start")
                for count in run_counts:
                    run_starts.append(previous)
                    previous += count
            else:
                start_values = [_as_int(item, "start") for item in _as_array(starts)]
                if len(start_values) != length:
                    raise ValueError("`starts` must match `values`")
                run_starts = start_values

            if stops is None:
                run_stops = [
                    start + count for start, count in zip(run_starts, run_counts)
                ]
            elif np.ndim(stops) == 0:
                raise ValueError("scalar `stops` is ambiguous with multiple runs")
            else:
                stop_values = [_as_int(item, "stop") for item in _as_array(stops)]
                if len(stop_values) != length:
                    raise ValueError("`stops` must match `values`")
                run_stops = stop_values
                for start, stop, count in zip(
                    run_starts, run_stops, run_counts
                ):
                    if stop - start != count:
                        raise ValueError(
                            "each count must equal stop minus start"
                        )

            if spec.segment is None:
                run_segments = [None] * length
            elif np.ndim(spec.segment) == 0:
                run_segments = [spec.segment] * length
            else:
                segment_values = _as_array(spec.segment, dtype=object).ravel()
                if len(segment_values) != length:
                    raise ValueError("`segment` must match `values`")
                run_segments = list(segment_values)

            if spec.eligible is None:
                run_eligible = [True] * length
                position_eligible = None
                position_cursor = 0
            elif np.ndim(spec.eligible) == 0:
                run_eligible = [bool(spec.eligible)] * length
                position_eligible = None
                position_cursor = 0
            else:
                eligible_values = _as_array(spec.eligible, dtype=bool).ravel()
                if len(eligible_values) == length:
                    run_eligible = [bool(item) for item in eligible_values]
                    position_eligible = None
                    position_cursor = 0
                else:
                    run_eligible = [True] * length
                    position_eligible = [bool(item) for item in eligible_values]
                    position_cursor = 0

            for run_index in range(length):
                count = run_counts[run_index]
                if count == 0:
                    continue
                start = run_starts[run_index]
                stop = run_stops[run_index]
                if stop < start:
                    raise ValueError("run stop must not be smaller than run start")
                value = values[run_index]
                if isinstance(value, np.generic):
                    value = value.item()
                if position_eligible is None:
                    segments_to_add = [
                        (run_eligible[run_index], start, stop)
                    ]
                else:
                    allowed = position_eligible[
                        position_cursor : position_cursor + count
                    ]
                    if len(allowed) != count:
                        raise ValueError(
                            "`eligible` must cover all original positions"
                        )
                    position_cursor += count
                    segments_to_add = []
                    previous = start
                    for offset, include in enumerate(allowed):
                        position = start + offset
                        if not include:
                            if previous < position:
                                segments_to_add.append((True, previous, position))
                            segments_to_add.append((False, position, position + 1))
                            previous = position + 1
                    if previous < stop:
                        segments_to_add.append((True, previous, stop))
                missing = _is_missing(value)
                for include, run_start, run_stop in segments_to_add:
                    self._rows.append(
                        _Row(
                            id=next_id,
                            page=spec.page_index,
                            segment=run_segments[run_index],
                            value=value,
                            count=run_stop - run_start,
                            start=run_start,
                            stop=run_stop,
                            eligible=include,
                            missing=missing,
                        )
                    )
                    next_id += 1
                cursor = max(cursor, stop)
            if position_eligible is not None and position_cursor != len(
                position_eligible
            ):
                raise ValueError("`eligible` must cover all original positions")

        self._cache.clear()

    @property
    def segments(self) -> tuple[Any, ...]:
        return tuple(dict.fromkeys(row.segment for row in self._rows))

    @property
    def rows(self) -> tuple[_Row, ...]:
        return tuple(self._rows)

    def add_page(
        self,
        values: Any,
        counts: Any = None,
        *,
        starts: Any = None,
        stops: Any = None,
        segment: Any = None,
        eligible: Any = None,
    ) -> RankIndex:
        page_index = len(self._pages)
        if starts is None:
            starts = max((row.stop for row in self._rows), default=0)
        self._pages.append(
            _PageSpec(
                _as_array(values),
                None if counts is None else _as_array(counts),
                starts,
                stops,
                segment,
                eligible,
                page_index,
            )
        )
        self._build_rows()
        return self

    append = add_page

    def _normalized_segments(self, segments: Any) -> Any:
        if segments is None:
            return _ALL_SEGMENTS
        if isinstance(segments, (set, frozenset)):
            return frozenset(
                item.item() if isinstance(item, np.generic) else item
                for item in segments
            )
        if np.ndim(segments) == 0:
            segment = segments.item() if isinstance(segments, np.generic) else segments
            return frozenset([segment])
        return frozenset(
            item.item() if isinstance(item, np.generic) else item for item in segments
        )

    def _normalized_pages(self, pages: Any) -> Any:
        if pages is None:
            return _ALL_SEGMENTS
        if np.ndim(pages) == 0:
            return frozenset([_as_int(pages, "page")])
        return frozenset(_as_int(item, "page") for item in pages)

    def _build_stats(
        self,
        segments: Any,
        ranges: tuple[tuple[int, int], ...] | None,
        pages: Any = None,
    ):
        selected_segments = self._normalized_segments(segments)
        selected_pages = self._normalized_pages(pages)
        selected = [
            row
            for row in self._rows
            if row.eligible
            and (
                selected_segments is _ALL_SEGMENTS
                or row.segment in selected_segments
            )
            and (selected_pages is _ALL_SEGMENTS or row.page in selected_pages)
        ]
        if not selected:
            return _ScopeStats.empty()
        if ranges is not None:
            selected = [
                row
                for row in selected
                if any(
                    right > row.start and left < row.stop
                    for left, right in ranges
                )
            ]
            if not selected:
                return _ScopeStats.empty()

        events = []
        segments_by_index = []
        for row in selected:
            for start, stop in _clip_intervals(row.start, row.stop, ranges):
                segment_index = len(segments_by_index)
                segments_by_index.append((row, start, stop))
                events.append((start, 0, segment_index))
                events.append((stop, 1, segment_index))
        if not events:
            return _ScopeStats.empty()

        events.sort()
        value_counts: dict[Any, int] = {}
        contributions: dict[int, int] = {}
        missing_count = 0
        active: dict[int, bool] = {}
        heap: list[tuple[int, int]] = []
        previous = events[0][0]
        event_index = 0

        while event_index < len(events):
            position = events[event_index][0]
            length = position - previous
            while heap and not active.get(heap[0][1], False):
                heapq.heappop(heap)
            if length and heap:
                row = segments_by_index[heap[0][1]][0]
                contributions[row.id] = contributions.get(row.id, 0) + length
                if row.missing:
                    missing_count += length
                else:
                    value_counts[row.value] = (
                        value_counts.get(row.value, 0) + length
                    )
            previous = position

            while event_index < len(events) and events[event_index][0] == position:
                _, kind, segment_index = events[event_index]
                if kind == 0:
                    active[segment_index] = True
                    row = segments_by_index[segment_index][0]
                    heapq.heappush(heap, (row.id, segment_index))
                else:
                    active[segment_index] = False
                event_index += 1

        stats = _ScopeStats(
            value_counts=value_counts,
            sorted_values=[],
            cumulative=[],
            row_contributions=contributions,
            missing_count=missing_count,
            total_count=0,
        )
        stats.finish()
        return stats

    def _stats(
        self,
        segments: Any,
        ranges: tuple[tuple[int, int], ...] | None,
        pages: Any = None,
    ) -> _ScopeStats:
        key = (
            self._normalized_segments(segments),
            ranges,
            self._normalized_pages(pages),
        )
        stats = self._cache.get(key)
        if stats is None:
            stats = self._build_stats(segments, ranges, pages)
            self._cache[key] = stats
        return stats

    def scope(
        self,
        *,
        segments: Any = None,
        ranges: Any = None,
        pages: Any = None,
    ) -> _ScopeStats:
        return self._stats(segments, _normalize_ranges(ranges), pages)

    def value_ranks(
        self,
        values: Any = None,
        *,
        segments: Any = None,
        ranges: Any = None,
        pages: Any = None,
    ) -> ValueRankResult:
        stats = self._stats(segments, _normalize_ranges(ranges), pages)
        if values is None:
            query_values = list(stats.sorted_values)
        elif np.ndim(values) == 0:
            query_values = [values.item() if isinstance(values, np.generic) else values]
        else:
            query_values = [
                item.item() if isinstance(item, np.generic) else item
                for item in values
            ]
        ranks = []
        rank2s = []
        counts = []
        for value in query_values:
            rank = stats.rank(value)
            ranks.append(np.nan if rank is None else rank)
            rank2 = stats.rank2(value)
            rank2s.append(None if rank2 is None else rank2)
            counts.append(stats.equal_count(value))
        return ValueRankResult(
            values=np.asarray(query_values),
            rank=_make_rank_array(ranks),
            rank2=_make_int_array(rank2s),
            count=_make_int_array(counts),
        )

    rank_values = value_ranks
    ranks = value_ranks

    def rank(
        self,
        value: Any,
        *,
        segments: Any = None,
        ranges: Any = None,
        pages: Any = None,
    ):
        stats = self._stats(segments, _normalize_ranges(ranges), pages)
        return stats.rank(value)

    def count(
        self,
        value: Any,
        *,
        segments: Any = None,
        ranges: Any = None,
        pages: Any = None,
    ) -> int:
        stats = self._stats(segments, _normalize_ranges(ranges), pages)
        return stats.equal_count(value)

    def query(
        self,
        *,
        segments: Any = None,
        ranges: Any = None,
        scope: Any = None,
        scope_segments: Any = None,
        scope_ranges: Any = None,
        scope_pages: Any = None,
        pages: Any = None,
        display: Any = None,
        show: Any = None,
        display_ranges: Any = None,
        values: Any = None,
        value: Any = None,
        include_excluded: bool = True,
    ) -> RankResult:
        if scope is not None:
            if isinstance(scope, dict):
                if segments is None:
                    segments = _get_field(scope, "segments", "segment")
                if ranges is None:
                    ranges = _get_field(scope, "ranges", "positions")
                if pages is None:
                    pages = _get_field(scope, "pages", "page")
            elif segments is None and pages is None:
                segments = scope
        if scope_segments is not None:
            segments = scope_segments
        if scope_ranges is not None:
            ranges = scope_ranges
        if scope_pages is not None:
            pages = scope_pages
        if show is not None:
            display = show
        if display_ranges is not None:
            display = display_ranges
        if value is not None:
            if values is not None:
                raise ValueError("pass either `value` or `values`, not both")
            values = [value]

        scope_intervals = _normalize_ranges(ranges)
        display_intervals = (
            scope_intervals if display is None else _normalize_ranges(display)
        )
        if scope_intervals is not None and display_intervals is not None:
            display_intervals = _normalize_ranges(
                [
                    (max(start, left), min(stop, right))
                    for start, stop in display_intervals
                    for left, right in scope_intervals
                    if min(stop, right) > max(start, left)
                ]
            )
            if display_intervals is None:
                display_intervals = ()

        stats = self._stats(segments, scope_intervals, pages)
        selected_segments = self._normalized_segments(segments)
        selected_pages = self._normalized_pages(pages)

        if values is None:
            value_filter = None
        elif np.ndim(values) == 0:
            value_filter = [
                values.item() if isinstance(values, np.generic) else values
            ]
        else:
            value_filter = [
                item.item() if isinstance(item, np.generic) else item
                for item in values
            ]

        out_values = []
        out_rank = []
        out_rank2 = []
        out_count = []
        out_start = []
        out_stop = []
        out_segment = []
        out_status = []
        out_page = []
        out_contributed = []

        for row in self._rows:
            if (
                selected_segments is not _ALL_SEGMENTS
                and row.segment not in selected_segments
            ):
                continue
            if selected_pages is not _ALL_SEGMENTS and row.page not in selected_pages:
                continue
            if not include_excluded and not row.eligible:
                continue
            if value_filter is not None and not any(
                _same_value(row.value, wanted) for wanted in value_filter
            ):
                continue
            for start, stop in _clip_intervals(
                row.start, row.stop, display_intervals
            ):
                if row.missing:
                    status = "missing"
                    rank = np.nan
                    rank2 = None
                    count = 0
                elif not row.eligible:
                    status = "excluded"
                    rank = np.nan
                    rank2 = None
                    count = 0
                else:
                    rank2 = stats.rank2(row.value)
                    count = stats.equal_count(row.value)
                    if rank2 is None:
                        status = "duplicate"
                        rank = np.nan
                    else:
                        status = "ok"
                        rank = Fraction(rank2, 2)
                out_values.append(row.value)
                out_rank.append(rank)
                out_rank2.append(rank2)
                out_count.append(count)
                out_start.append(start)
                out_stop.append(stop)
                out_segment.append(row.segment)
                out_status.append(status)
                out_page.append(row.page)
                out_contributed.append(
                    stats.row_contributions.get(row.id, 0)
                    if row.eligible and not row.missing
                    else 0
                )

        return RankResult(
            value=np.asarray(out_values),
            rank=_make_rank_array(out_rank),
            rank2=_make_int_array(out_rank2),
            count=_make_int_array(out_count),
            start=_make_position_array(out_start),
            stop=_make_position_array(out_stop),
            segment=np.asarray(out_segment),
            status=np.asarray(out_status, dtype=str),
            page=_make_position_array(out_page),
            contributed=_make_int_array(out_contributed),
        )

    def rankdata(self, **kwargs: Any) -> RankResult:
        return self.query(**kwargs)


def _same_value(left: Any, right: Any) -> bool:
    if _is_missing(left) and _is_missing(right):
        return True
    try:
        return bool(left == right)
    except (TypeError, ValueError):
        return False


def _make_rank_array(values: list[Any]) -> np.ndarray:
    exact = [
        isinstance(value, Fraction) and not _fraction_is_float_exact(value)
        for value in values
    ]
    if any(exact):
        result = np.empty(len(values), dtype=object)
        for i, value in enumerate(values):
            result[i] = value
        return result
    result = np.empty(len(values), dtype=np.float64)
    for i, value in enumerate(values):
        result[i] = np.nan if value is None else float(value)
    return result
def _fraction_is_float_exact(value: Fraction) -> bool:
    try:
        as_float = float(value)
    except OverflowError:
        return False
    return np.isfinite(as_float) and Fraction.from_float(as_float) == value


def _make_int_array(values: list[Any]) -> np.ndarray:
    has_missing = any(value is None for value in values)
    if not has_missing and all(
        value is not None and -(2**63) <= value < 2**63 for value in values
    ):
        return np.asarray(values, dtype=np.int64)
    result = np.empty(len(values), dtype=object)
    for i, value in enumerate(values):
        result[i] = np.nan if value is None else value
    return result


def _make_position_array(values: list[Any]) -> np.ndarray:
    if all(-(2**63) <= value < 2**63 for value in values):
        return np.asarray(values, dtype=np.int64)
    result = np.empty(len(values), dtype=object)
    for i, value in enumerate(values):
        result[i] = value
    return result


@dataclass
class ValueRankResult:
    values: np.ndarray
    rank: np.ndarray
    rank2: np.ndarray
    count: np.ndarray

    ranks = property(lambda self: self.rank)
    counts = property(lambda self: self.count)

    def __len__(self) -> int:
        return len(self.values)

    def __getitem__(self, key: Any):
        if isinstance(key, str):
            return getattr(self, key)
        return {
            "value": self.values[key],
            "rank": self.rank[key],
            "rank2": self.rank2[key],
            "count": self.count[key],
        }

    def keys(self):
        return ("value", "rank", "rank2", "count")

    def to_dict(self) -> dict[str, np.ndarray]:
        return {
            "value": self.values,
            "rank": self.rank,
            "rank2": self.rank2,
            "count": self.count,
        }

    def as_float(self) -> np.ndarray:
        return np.asarray([float(value) for value in self.rank], dtype=np.float64)

    def __array__(self, dtype: Any = None) -> np.ndarray:
        return np.asarray(self.rank, dtype=dtype)


@dataclass
class RankResult:
    value: np.ndarray
    rank: np.ndarray
    rank2: np.ndarray
    count: np.ndarray
    start: np.ndarray
    stop: np.ndarray
    segment: np.ndarray
    status: np.ndarray
    page: np.ndarray
    contributed: np.ndarray

    values = property(lambda self: self.value)
    ranks = property(lambda self: self.rank)
    counts = property(lambda self: self.count)
    starts = property(lambda self: self.start)
    stops = property(lambda self: self.stop)
    segments = property(lambda self: self.segment)
    statuses = property(lambda self: self.status)
    pages = property(lambda self: self.page)

    def __len__(self) -> int:
        return len(self.value)

    def __getitem__(self, key: Any):
        if isinstance(key, str):
            return getattr(self, key)
        return {name: getattr(self, name)[key] for name in self.keys()}

    def __iter__(self):
        for index in range(len(self)):
            yield self[index]

    def keys(self):
        return (
            "value",
            "rank",
            "rank2",
            "count",
            "start",
            "stop",
            "segment",
            "status",
            "page",
            "contributed",
        )

    def to_dict(self) -> dict[str, np.ndarray]:
        return {name: getattr(self, name) for name in self.keys()}

    def as_float(self) -> np.ndarray:
        return np.asarray([float(value) for value in self.rank], dtype=np.float64)

    def __array__(self, dtype: Any = None) -> np.ndarray:
        return np.asarray(self.rank, dtype=dtype)


def build_index(
    pages: Any = None,
    *,
    values: Any = None,
    counts: Any = None,
    starts: Any = None,
    stops: Any = None,
    segments: Any = None,
    eligible: Any = None,
) -> RankIndex:
    return RankIndex(
        pages,
        values=values,
        counts=counts,
        starts=starts,
        stops=stops,
        segments=segments,
        eligible=eligible,
    )


make_index = build_index
CompressedRankIndex = RankIndex
CountRankIndex = RankIndex


def rankdata_counts(
    values: Any,
    counts: Any = None,
    *,
    starts: Any = None,
    stops: Any = None,
    segments: Any = None,
    eligible: Any = None,
    scope_segments: Any = None,
    scope_ranges: Any = None,
    scope_pages: Any = None,
    display: Any = None,
    values_to_rank: Any = None,
    index: RankIndex | None = None,
) -> RankResult:
    """Average ranks for compressed count pages.

    Parameters
    ----------
    values : array_like or sequence of pages
        Run values for one compressed page.  To pass several pages directly,
        use a one-dimensional sequence of arrays or :class:`CountPage`
        instances.  A two-dimensional array has one page per row.
    counts : array_like, optional
        Number of original positions covered by each run.
    starts, stops : array_like, optional
        Original position interval for each run.  ``stops`` is exclusive.
    segments : hashable or array_like, optional
        Scope segment labels.  Pages without a label share the default segment.
    eligible : bool or array_like, optional
        Values allowed to contribute to a rank.
    scope_segments, scope_ranges, scope_pages : optional
        The population used to compute ranks.  The default is the whole index.
    display : ranges, optional
        Original positions to include in the returned rows.  The ranking
        population is not reduced by this argument.
    values_to_rank : array_like, optional
        Only return rows whose run value is in this collection.
    index : RankIndex, optional
        Reuse a previously built index instead of building a temporary one.

    Returns
    -------
    result : RankResult
        Arrays for value, rank (``float64`` or exact ``Fraction`` objects),
        doubled rank (exact integer), equal-value count, original start and
        stop positions, segment, status, page, and contributed position count.
    """
    if index is None:
        if (
            isinstance(values, (list, tuple))
            and counts is None
            and starts is None
            and stops is None
            and segments is None
            and eligible is None
            and all(isinstance(item, (CountPage, dict)) for item in values)
        ):
            rank_index = RankIndex(values)
        else:
            rank_index = RankIndex(
                values=values,
                counts=counts,
                starts=starts,
                stops=stops,
                segments=segments,
                eligible=eligible,
            )
    else:
        rank_index = index
    return rank_index.query(
        segments=scope_segments,
        ranges=scope_ranges,
        pages=scope_pages,
        display=display,
        values=values_to_rank,
    )


nanrankdata_counts = rankdata_counts
rankdata_pages = rankdata_counts
nanrankdata_pages = rankdata_counts
rankdata_compressed = rankdata_counts
nanrankdata_compressed = rankdata_counts

"""Recompute reports from successive SDMX data releases with revisions and revocations.

This module is an :mod:`sdmx` extension, not part of the SDMX Information Model. It
addresses the situation of a statistics portal that must recompute a report from
successive deliveries ("releases") of observations from an older SDMX package, where:

- monthly and quarterly observations follow different working/fiscal calendars and carry
  their own fiscal labels, for instance a quarter labelled ``2024-Q1`` that actually
  covers ``[2023-10-01, 2024-01-01)``;
- a later release may revise only part of an earlier observation, explicitly declaring
  the half-open date range of the earlier observation that it replaces;
- a still later release may revoke that revision, restoring the superseded observation
  for new reports while previously checked-out snapshots remain re-queryable.

Design rules, enforced below:

1. Every observation is resolved to a true, half-open date interval
   ``[start, end)`` using **the calendar of the release that carries the observation**.
   A newer calendar specification never reaches back to reinterpret older observations.
2. A revision only changes the date ranges it explicitly declares. Replacement is
   implemented by interval arithmetic (clipping and splitting); the superseded
   fragments are retained with their provenance so that a revocation can restore them.
3. For any one series, at most one active source may cover any given point in time.
4. Queries work on the actual coverage intervals. Long windows are answered with one row
   per segment; observations are never expanded into daily tables.
5. The release identifier, full dimension key, applicable structure version and the
   identifier of any revoked prior revision travel with every emitted row.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date
from typing import Any

import numpy as np
import pandas as pd
from dateutil.relativedelta import relativedelta

from sdmx.message import DataMessage
from sdmx.model.common import BaseDataSet, BaseObservation

__all__ = [
    "ObservationCalendar",
    "ObservationRelease",
    "Replacement",
    "ReportCheck",
    "RevisionLedger",
    "read_observations",
    "validate_report",
]

#: Default identifier of the SDMX time dimension.
DEFAULT_TIME_DIMENSION = "TIME_PERIOD"

_MONTH = re.compile(r"^(?P<year>\d{4})-(?P<month>\d{2})$")
_QUARTER = re.compile(r"^(?P<year>\d{4})-Q(?P<quarter>[1-4])$")
_YEAR = re.compile(r"^(?P<year>\d{4})$")


def _timestamp(value: Any) -> pd.Timestamp:
    """Coerce `value` to a normalized :class:`pandas.Timestamp` at midnight."""
    return pd.Timestamp(value).normalize()


def _interval(start: Any, end: Any) -> pd.Interval:
    """Construct a half-open ``[start, end)`` interval of timestamps."""
    return pd.Interval(_timestamp(start), _timestamp(end), closed="left")


def _clip(iv: pd.Interval, window: pd.Interval) -> pd.Interval | None:
    """Return the overlap of half-open intervals `iv` and `window`, or :any:`None`."""
    start = max(iv.left, window.left)
    end = min(iv.right, window.right)
    return _interval(start, end) if start < end else None


def _subtract(iv: pd.Interval, hole: pd.Interval) -> list[pd.Interval]:
    """Return the parts of half-open `iv` not covered by half-open `hole`."""
    result: list[pd.Interval] = []
    if iv.left < hole.left:
        result.append(_interval(iv.left, min(iv.right, hole.left)))
    if hole.right < iv.right:
        result.append(_interval(max(iv.left, hole.right), iv.right))
    return result


@dataclass(frozen=True)
class ObservationCalendar:
    """Working calendar used to resolve the labels of one release's observations.

    The calendar is attached to a specific :class:`ObservationRelease` and therefore
    applies only to the observations of that release. It is never used to reinterpret
    observations received earlier.

    Parameters
    ----------
    id:
        Identifier of the calendar, carried for provenance.
    month_start:
        Calendar month (1–12) on which a fiscal year starts. The default ``1`` is the
        natural (Gregorian) calendar year.
    year_by_end:
        If :any:`True` (the default), a fiscal period is labelled with the calendar year
        in which it **ends**; otherwise with the year in which it starts.
    natural_quarters:
        If :any:`True`, ``YYYY-Qn`` labels always denote natural calendar quarters
        (``Q1`` = January–March) regardless of :attr:`month_start`.
    """

    id: str
    month_start: int = 1
    year_by_end: bool = True
    natural_quarters: bool = False

    def __post_init__(self) -> None:
        if not 1 <= self.month_start <= 12:
            raise ValueError(f"month_start must be in 1..12; got {self.month_start}")

    def interval(self, time_period: str) -> pd.Interval:
        """Resolve an original SDMX `time_period` label to a half-open interval."""
        label = time_period.strip()

        if match := _MONTH.fullmatch(label):
            # Reporting months are always natural calendar months, even within a release
            # whose quarterly labels follow a fiscal year.
            start = date(int(match["year"]), int(match["month"]), 1)
            return _interval(start, start + relativedelta(months=1))

        if match := _QUARTER.fullmatch(label):
            return self._quarter_interval(
                int(match["year"]), int(match["quarter"])
            )

        if match := _YEAR.fullmatch(label):
            label_year = int(match["year"])
            start_year = label_year - 1 if self.year_by_end else label_year
            start = date(start_year, self.month_start, 1)
            return _interval(start, start + relativedelta(years=1))

        raise ValueError(f"Cannot resolve TIME_PERIOD {time_period!r} with {self!r}")

    def _quarter_interval(self, label_year: int, quarter: int) -> pd.Interval:
        if self.natural_quarters or self.month_start == 1:
            start = date(label_year, 1 + 3 * (quarter - 1), 1)
        else:
            # Fiscal year ending in `label_year` starts in October of label_year - 1 for
            # an October-start calendar; quarter n begins (n - 1) months later.
            start_year = label_year - 1 if self.year_by_end else label_year
            start = date(start_year, self.month_start, 1)
            start = start + relativedelta(months=3 * (quarter - 1))
        return _interval(start, start + relativedelta(months=3))


@dataclass(frozen=True)
class Replacement:
    """Declaration that a release replaces part of an earlier observation.

    Parameters
    ----------
    series_key:
        The non-time dimensions identifying the series whose earlier observation is
        revised, as a mapping or ``(dimension, value)`` pairs.
    interval:
        The half-open date range of the earlier observation that is replaced.
    release_id:
        Identifier of the earlier release whose observation is revised. If :any:`None`,
        the most recent active observation covering the range is replaced.
    """

    series_key: Mapping[str, str] | tuple[tuple[str, str], ...]
    interval: pd.Interval
    release_id: str | None = None


@dataclass
class ObservationRelease:
    """One delivery of observations, with its calendar and provenance.

    Parameters
    ----------
    release_id:
        Publication identifier of the release.
    structure_version:
        Version of the applicable data structure definition.
    observations:
        Observations delivered by this release.
    calendar:
        Calendar used to resolve this release's ``TIME_PERIOD`` labels.
    revision_of:
        Identifier of the earlier release that this one revises, if any.
    revokes:
        Identifier of an earlier revision that this release revokes.
    replaces:
        Explicit half-open date ranges of earlier observations that this release
        replaces. A replacement never extends beyond the declared ranges.
    received_at:
        Point in time at which the release was received; used for :meth:`as_of`
        snapshots and checkouts.
    """

    release_id: str
    structure_version: str
    observations: DataMessage | BaseDataSet | Iterable[BaseObservation]
    calendar: ObservationCalendar
    revision_of: str | None = None
    revokes: str | None = None
    replaces: list[Replacement] = field(default_factory=list)
    received_at: Any = None
    series_calendars: (
        Mapping[tuple[tuple[str, str], ...], ObservationCalendar]
        | Iterable[tuple[Mapping[str, str] | tuple[tuple[str, str], ...], ObservationCalendar]]
        | None
    ) = None

    def __post_init__(self) -> None:
        if self.received_at is not None:
            self.received_at = _timestamp(self.received_at)
        if not isinstance(self.observations, list):
            self.observations = _iter_observations(self.observations)
        self.replaces = [
            replacement
            if isinstance(replacement, Replacement)
            else Replacement(
                series_key=replacement[0],
                interval=_interval(*replacement[1])
                if isinstance(replacement[1], tuple)
                else replacement[1],
            )
            for replacement in self.replaces
        ]
        # Normalize per-series calendars to fingerprints for fast lookup. Mapping keys
        # must be hashable (use tuples for dimension pairs); an iterable of pairs also
        # accepts plain mapping-style series keys.
        raw = self.series_calendars or {}
        pairs = raw.items() if isinstance(raw, Mapping) else raw
        self._series_calendars: dict[tuple[tuple[str, str], ...], ObservationCalendar] = {
            _as_fingerprint(series_key): calendar for series_key, calendar in pairs
        }

    def calendar_for(
        self, fingerprint: tuple[tuple[str, str], ...]
    ) -> ObservationCalendar:
        """Return the calendar applicable to one series, defaulting to :attr:`calendar`."""
        return self._series_calendars.get(fingerprint, self.calendar)


@dataclass
class _Segment:
    """One effective piece of an observation after clipping by later revisions."""

    series_fingerprint: tuple[tuple[str, str], ...]
    full_key: tuple[tuple[str, str], ...]
    time_period: str
    value: Any
    interval: pd.Interval
    obs_interval: pd.Interval
    release_id: str
    structure_version: str
    status: str = "active"  # one of: active, superseded, revoked
    superseded_by: str | None = None
    revocation_of: str | None = None


@dataclass
class ReportCheck:
    """Result of checking a recomputed report or a revision ledger."""

    overlaps: list[tuple] = field(default_factory=list)
    unexplained_keys: list[tuple] = field(default_factory=list)
    missing_keys: list[tuple] = field(default_factory=list)
    value_mismatches: list[tuple] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not (
            self.overlaps or self.unexplained_keys or self.missing_keys or self.value_mismatches
        )

    def raise_if_issues(self) -> None:
        if not self.ok:
            raise ValueError(
                "Report check failed: "
                f"{len(self.overlaps)} overlapping segment(s), "
                f"{len(self.unexplained_keys)} unexplained key(s), "
                f"{len(self.missing_keys)} missing key(s), "
                f"{len(self.value_mismatches)} value mismatch(es)"
            )


def _series_fingerprint(
    key: Any, time_dimension: str
) -> tuple[tuple[str, str], ...]:
    """Return the sorted ``(dimension, value)`` pairs excluding the time dimension."""
    return tuple(
        sorted(
            (dim, key_value.value)
            for dim, key_value in key.order().values.items()
            if dim != time_dimension
        )
    )


def _full_key(key: Any) -> tuple[tuple[str, str], ...]:
    return tuple((dim, kv.value) for dim, kv in key.order().values.items())


def _time_period(key: Any, time_dimension: str) -> str:
    try:
        return str(key[time_dimension].value)
    except (KeyError, AttributeError):
        # Fall back to the last key value, where SDMX places the time dimension.
        last = next(reversed(key.order().values.values()))
        return str(last.value)


def _as_fingerprint(
    series_key: Mapping[str, str] | tuple[tuple[str, str], ...],
) -> tuple[tuple[str, str], ...]:
    if isinstance(series_key, Mapping):
        return tuple(sorted(series_key.items()))
    return tuple(series_key)


def _iter_observations(
    source: DataMessage | BaseDataSet | Iterable[BaseObservation],
) -> list[BaseObservation]:
    if isinstance(source, DataMessage):
        return [obs for dataset in source.data for obs in dataset.obs]
    if isinstance(source, BaseDataSet):
        return list(source.obs)
    return list(source)


class RevisionLedger:
    """Ordered record of releases that resolves the currently effective segments.

    The ledger replays the releases in the order given. Revisions clip earlier
    observations only over their explicitly declared intervals; revocations remove a
    prior revision and reactivate the segments it had superseded.
    """

    def __init__(
        self,
        releases: Iterable[ObservationRelease],
        time_dimension: str = DEFAULT_TIME_DIMENSION,
    ) -> None:
        self.time_dimension = time_dimension
        self.releases: list[ObservationRelease] = list(releases)
        self._segments: list[_Segment] = []
        self._applied_release_ids: set[str] = set()
        self._replay(self.releases)

    # -- construction / replay -------------------------------------------------

    @classmethod
    def _through(
        cls,
        releases: list[ObservationRelease],
        release_id: str,
        time_dimension: str,
    ) -> "RevisionLedger":
        """Build a ledger replaying the releases up to and including `release_id`."""
        ids = [release.release_id for release in releases]
        try:
            cutoff = ids.index(release_id)
        except ValueError:
            raise KeyError(f"Unknown release {release_id!r}") from None
        return cls(releases[: cutoff + 1], time_dimension)

    def _replay(self, releases: list[ObservationRelease]) -> None:
        seen_ids: set[str] = set()
        for release in releases:
            if release.release_id in seen_ids:
                raise ValueError(f"Duplicate release_id {release.release_id!r}")
            seen_ids.add(release.release_id)
            self._applied_release_ids.add(release.release_id)
            self._apply_release(release)
        self._check_invariants()

    def _apply_release(self, release: ObservationRelease) -> None:
        if release.revokes is not None:
            self._apply_revocation(release)

        for replacement in release.replaces:
            self._apply_replacement(release, replacement)

        for obs in release.observations:
            self._add_observation(release, obs)

    def _apply_revocation(self, release: ObservationRelease) -> None:
        revoked_id = release.revokes
        if revoked_id not in self._applied_release_ids:
            raise ValueError(
                f"Release {release.release_id!r} revokes unknown release {revoked_id!r}"
            )
        for segment in self._segments:
            if segment.status == "active" and segment.release_id == revoked_id:
                segment.status = "revoked"
            elif segment.superseded_by == revoked_id:
                segment.status = "active"
                segment.superseded_by = None
                # The restored segment is effective again because of this revocation;
                # the revoked revision's identifier travels with the segment.
                segment.revocation_of = revoked_id

    def _apply_replacement(
        self, release: ObservationRelease, replacement: Replacement
    ) -> None:
        fingerprint = _as_fingerprint(replacement.series_key)
        hole = replacement.interval
        if hole.closed != "left":
            raise ValueError("Replacement intervals must be half-open [start, end)")

        to_remove: list[_Segment] = []
        for segment in list(self._segments):
            if segment.status != "active":
                continue
            if segment.series_fingerprint != fingerprint:
                continue
            if replacement.release_id is not None and (
                segment.release_id != replacement.release_id
            ):
                continue
            overlap = _clip(segment.interval, hole)
            if overlap is None:
                continue

            to_remove.append(segment)
            # Parts of the original observation outside the declared hole stay active.
            for piece in _subtract(segment.interval, hole):
                self._segments.append(
                    _Segment(
                        series_fingerprint=segment.series_fingerprint,
                        full_key=segment.full_key,
                        time_period=segment.time_period,
                        value=segment.value,
                        interval=piece,
                        obs_interval=segment.obs_interval,
                        release_id=segment.release_id,
                        structure_version=segment.structure_version,
                        revocation_of=segment.revocation_of,
                    )
                )
            # The overlapping fragment is retained but marked superseded, so a later
            # revocation can reactivate exactly this fragment with its provenance.
            self._segments.append(
                _Segment(
                    series_fingerprint=segment.series_fingerprint,
                    full_key=segment.full_key,
                    time_period=segment.time_period,
                    value=segment.value,
                    interval=overlap,
                    obs_interval=segment.obs_interval,
                    release_id=segment.release_id,
                    structure_version=segment.structure_version,
                    status="superseded",
                    superseded_by=release.release_id,
                )
            )

        for segment in to_remove:
            self._segments.remove(segment)

    def _add_observation(
        self, release: ObservationRelease, obs: BaseObservation
    ) -> None:
        key = obs.key
        fingerprint = _series_fingerprint(key, self.time_dimension)
        time_period = _time_period(key, self.time_dimension)
        calendar = release.calendar_for(fingerprint)
        interval = calendar.interval(time_period)
        segment = _Segment(
            series_fingerprint=fingerprint,
            full_key=_full_key(key),
            time_period=time_period,
            value=obs.value,
            interval=interval,
            obs_interval=interval,
            release_id=release.release_id,
            structure_version=release.structure_version,
            revocation_of=release.revokes,
        )
        for existing in self._segments:
            if (
                existing.status == "active"
                and existing.series_fingerprint == segment.series_fingerprint
                and existing.interval.overlaps(segment.interval)
            ):
                raise ValueError(
                    f"Release {release.release_id!r} observation {time_period!r} overlaps "
                    f"active segment {existing.interval} from {existing.release_id!r} "
                    "without a declared replacement"
                )
        self._segments.append(segment)

    def _check_invariants(self) -> None:
        check = self.validate()
        check.raise_if_issues()

    # -- queries ---------------------------------------------------------------

    @property
    def release_ids(self) -> tuple[str, ...]:
        return tuple(release.release_id for release in self.releases)

    def checkout(self, release_id: str) -> "RevisionLedger":
        """Return a snapshot ledger as of release `release_id` (inclusive).

        The snapshot remains re-queryable independently of later revisions and
        revocations.
        """
        return self._through(self.releases, release_id, self.time_dimension)

    def as_of(self, point_in_time: Any) -> "RevisionLedger":
        """Return a snapshot containing only releases received at or before `point_in_time`."""
        cutoff = _timestamp(point_in_time)
        included = [
            release
            for release in self.releases
            if release.received_at is not None and release.received_at <= cutoff
        ]
        return RevisionLedger(included, self.time_dimension)

    def _effective_interval(
        self, segment: "_Segment", target: pd.Interval, mode: str
    ) -> pd.Interval | None:
        """Return the interval to report for `segment` under `mode`."""
        if not segment.interval.overlaps(target):
            return None
        if mode == "contained":
            fully_inside = (
                target.left <= segment.interval.left
                and segment.interval.right <= target.right
            )
            return segment.interval if fully_inside else None
        return _clip(segment.interval, target)

    def _build_row(self, segment: "_Segment", effective: pd.Interval) -> dict[str, Any]:
        row: dict[str, Any] = {
            dim: value for dim, value in segment.series_fingerprint
        }
        row.update(
            {
                self.time_dimension: segment.time_period,
                "value": segment.value,
                "valid_start": effective.left,
                "valid_end": effective.right,
                "obs_start": segment.obs_interval.left,
                "obs_end": segment.obs_interval.right,
                "release_id": segment.release_id,
                "structure_version": segment.structure_version,
                "revocation_of": segment.revocation_of,
            }
        )
        return row

    def read(
        self,
        series_key: Mapping[str, str] | tuple[tuple[str, str], ...],
        window: tuple[Any, Any],
        *,
        mode: str = "intersect",
    ) -> pd.DataFrame:
        """Return the effective observations of one series inside a date window.

        Parameters
        ----------
        series_key:
            Non-time dimension values identifying the series.
        window:
            Half-open target date window ``[start, end)``.
        mode:
            - ``"intersect"`` (default): a segment is returned when its coverage
              intersects the window; its interval is clipped to the window.
            - ``"contained"``: only segments whose full coverage lies within the window
              are returned, unclipped.
        """
        if mode not in {"intersect", "contained"}:
            raise ValueError(f"mode must be 'intersect' or 'contained'; got {mode!r}")

        fingerprint = _as_fingerprint(series_key)
        target = _interval(window[0], window[1])
        rows: list[dict[str, Any]] = []

        for segment in self._segments:
            if segment.status != "active":
                continue
            if segment.series_fingerprint != fingerprint:
                continue
            effective = self._effective_interval(segment, target, mode)
            if effective is not None:
                rows.append(self._build_row(segment, effective))

        columns = [
            *(dim for dim, _ in fingerprint),
            self.time_dimension,
            "value",
            "valid_start",
            "valid_end",
            "obs_start",
            "obs_end",
            "release_id",
            "structure_version",
            "revocation_of",
        ]
        result = pd.DataFrame(rows, columns=columns)
        if not result.empty:
            result = (
                result.sort_values(["valid_start", self.time_dimension], kind="stable")
                .pipe(self._merge_adjacent)
                .reset_index(drop=True)
            )
        return result

    @staticmethod
    def _merge_adjacent(df: pd.DataFrame) -> pd.DataFrame:
        """Coalesce adjacent segments from the same observation into one interval.

        Segments are merged only when they touch (half-open) and share the full key,
        value, source release, structure version and revocation marker. Interval-based
        coalescing keeps long windows compact without expanding to daily rows.
        """
        identity = [
            column
            for column in df.columns
            if column
            not in {"valid_start", "valid_end", "obs_start", "obs_end", "revocation_of"}
        ]
        merged: list[dict[str, Any]] = []
        for row in df.to_dict("records"):
            if merged:
                previous = merged[-1]
                same_identity = all(
                    previous[column] == row[column] for column in identity
                )
                prev_rev_none = pd.isna(previous["revocation_of"])
                row_rev_none = pd.isna(row["revocation_of"])
                same_revocation = (
                    previous["revocation_of"] == row["revocation_of"]
                    or prev_rev_none
                    or row_rev_none
                )
                if same_identity and same_revocation and (
                    previous["valid_end"] == row["valid_start"]
                ):
                    previous["valid_end"] = row["valid_end"]
                    previous["obs_end"] = max(previous["obs_end"], row["obs_end"])
                    previous["obs_start"] = min(
                        previous["obs_start"], row["obs_start"]
                    )
                    if prev_rev_none:
                        previous["revocation_of"] = row["revocation_of"]
                    continue
            merged.append(row)
        return pd.DataFrame(merged, columns=df.columns)

    def validate(self) -> ReportCheck:
        """Check ledger invariants: unique active source per date segment per series."""
        check = ReportCheck()
        active = [segment for segment in self._segments if segment.status == "active"]
        for index, segment in enumerate(active):
            for other in active[index + 1 :]:
                if (
                    segment.series_fingerprint == other.series_fingerprint
                    and segment.interval.overlaps(other.interval)
                ):
                    check.overlaps.append(
                        (
                            segment.series_fingerprint,
                            segment.interval,
                            segment.release_id,
                            other.interval,
                            other.release_id,
                        )
                    )
        return check


def read_observations(
    releases: RevisionLedger | Iterable[ObservationRelease],
    series_key: Mapping[str, str] | tuple[tuple[str, str], ...],
    window: tuple[Any, Any],
    *,
    mode: str = "intersect",
    as_of: Any = None,
    time_dimension: str = DEFAULT_TIME_DIMENSION,
) -> pd.DataFrame:
    """Pandas reader for the currently effective observations of one series.

    Parameters
    ----------
    releases:
        The :class:`RevisionLedger` to query, or an iterable of
        :class:`ObservationRelease` in receipt order.
    series_key:
        Non-time dimension values identifying the target series.
    window:
        Target half-open date window ``[start, end)``.
    mode:
        ``"intersect"`` returns every effective segment touching the window, clipped to
        it; ``"contained"`` returns only segments fully inside the window.
    as_of:
        If given, only releases received at or before this point in time are replayed.
    time_dimension:
        ID of the time dimension, defaulting to ``TIME_PERIOD``.

    Returns
    -------
    pandas.DataFrame
        One row per effective segment, with the full dimension key, the original
        ``TIME_PERIOD`` label, the true half-open effective boundaries
        (``valid_start``/``valid_end``), the unclipped observation boundaries
        (``obs_start``/``obs_end``), the value and the source provenance. One row per
        segment only — long windows are not expanded into daily rows.
    """
    if isinstance(releases, RevisionLedger):
        ledger = releases.as_of(as_of) if as_of is not None else releases
    else:
        ledger = RevisionLedger(releases, time_dimension=time_dimension)
        if as_of is not None:
            ledger = ledger.as_of(as_of)
    return ledger.read(series_key, window, mode=mode)


def _dimension_columns(report: pd.DataFrame, time_dimension: str) -> list[str]:
    """Return the report columns that carry dimension (series key) values."""
    non_key = {
        "value",
        "valid_start",
        "valid_end",
        "obs_start",
        "obs_end",
        "release_id",
        "structure_version",
        "revocation_of",
        time_dimension,
    }
    return [column for column in report.columns if column not in non_key]


def _overlapping_segments(
    report: pd.DataFrame, key_columns: list[str]
) -> list[tuple]:
    """Return tuples describing overlapping half-open intervals within a series."""
    if report.empty or not {"valid_start", "valid_end"} <= set(report.columns):
        return []

    overlaps: list[tuple] = []
    grouper = key_columns if key_columns else lambda _: 0
    for _, group in report.groupby(grouper, sort=False):
        intervals = [
            _interval(row.valid_start, row.valid_end) for row in group.itertuples()
        ]
        for index, interval in enumerate(intervals):
            for other in intervals[index + 1 :]:
                if interval.overlaps(other):
                    identity = tuple(group.iloc[0][key_columns]) if key_columns else ()
                    overlaps.append((identity, interval, other))
    return overlaps


def _values_match(actual: Any, wanted: Any, atol: float, rtol: float) -> bool:
    """Return whether two values are equal, allowing rounding for numerics."""
    numeric = (int, float, np.floating)
    if isinstance(wanted, numeric) and isinstance(actual, numeric):
        return bool(np.isclose(actual, wanted, atol=atol, rtol=rtol))
    return actual == wanted


def validate_report(
    report: pd.DataFrame,
    expected: Mapping[tuple, Any] | pd.DataFrame | None = None,
    *,
    atol: float = 1e-9,
    rtol: float = 0.0,
    time_dimension: str = DEFAULT_TIME_DIMENSION,
) -> ReportCheck:
    """Check a recomputed report on small pages.

    Parameters
    ----------
    report:
        DataFrame returned by :func:`read_observations`.
    expected:
        Expected values keyed by the full dimension key including the original
        ``TIME_PERIOD`` label, either as a mapping or a DataFrame with the same key
        columns and a ``value`` column.
    atol, rtol:
        Absolute and relative tolerance: numeric values are accepted when equal apart
        from rounding, via :func:`numpy.isclose`. Non-numeric values must match exactly.

    Returns
    -------
    ReportCheck
        Lists of overlapping segments, unexplained keys, missing keys and value
        mismatches.
    """
    check = ReportCheck()
    key_columns = _dimension_columns(report, time_dimension)
    check.overlaps = _overlapping_segments(report, key_columns)

    if expected is None:
        return check

    if isinstance(expected, pd.DataFrame):
        expected_map = {
            tuple(row[column] for column in key_columns + [time_dimension]): row["value"]
            for _, row in expected.iterrows()
        }
    else:
        expected_map = dict(expected)

    present: set[tuple] = set()
    for _, row in report.iterrows():
        full_key = tuple(row[column] for column in key_columns + [time_dimension])
        present.add(full_key)
        if full_key not in expected_map:
            check.unexplained_keys.append(full_key)
        elif not _values_match(row["value"], expected_map[full_key], atol, rtol):
            check.value_mismatches.append(
                (full_key, row["value"], expected_map[full_key])
            )

    check.missing_keys = [key for key in expected_map if key not in present]
    return check

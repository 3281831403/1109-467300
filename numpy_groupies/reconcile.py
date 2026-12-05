"""Re-opening an old summary to re-check the identity of source positions.

The daily reports of the package aggregate values; this module carries the
evidence work *behind* a report, when the same original item can show up at
more than one source position (a position is a ``(page, slot)`` pair) and the
windowing of the report changes.

The vocabulary of the evidence:

- a :class:`SourceRecord` is one position in the intake: its in-page order,
  the first raw value observed there (a read ``nan`` keeps its own
  provenance and is not a missing value), the last valid value, the window
  of times the item could have happened at, and its pinned actual time once
  that is known;
- an :class:`IdentityLink` is an explicit piece of evidence about two or
  more positions: ``"same"`` (one original item), ``"distinct"`` (two
  items) or ``"ambiguous"`` (both readings still allowed);
- a :class:`ReconciliationCase` is a frozen summary built once from that
  evidence by :func:`reopen_summary`.  Old evidence stays queryable: a case
  never changes when later evidence arrives, a later case is a new object.

Identity is never inferred from values.  Links are only the ones handed in
with a stated basis, so two equal integers, or two read nans, cannot become
one item on their own.  A ``"same"`` link is one event with one actual
time: the windows of its members have to intersect, and pinned times have
to agree.  One whole output uses one identity partition; where a link is
ambiguous, :meth:`ReconciliationCase.partitions` enumerates the partitions
each report may be built on.
"""

from __future__ import annotations

from dataclasses import dataclass
from itertools import product
from typing import Literal

__all__ = [
    "BucketReport",
    "CanonicalEvent",
    "Discrepancy",
    "IdentityLink",
    "IdentityPartition",
    "ReconciliationCase",
    "SourceRecord",
    "WindowScheme",
    "compare_reports",
    "feasible_reports",
    "reopen_summary",
]

Position = tuple[str, int]
Verdict = Literal["same", "distinct", "ambiguous"]
DiscrepancyKind = Literal["identity", "time", "window"]


def _is_nan(value: float | None) -> bool:
    return value is not None and value != value


@dataclass(frozen=True)
class SourceRecord:
    """One source position of the intake.

    ``page`` and ``slot`` name the position; ``order`` is its in-page
    original order (kept explicit rather than assumed equal to the slot).
    ``observed`` is the first raw value read there, or ``None`` where the
    position carries no value of its own; a nan must be declared with
    ``nan_read=True``, so a nan that was really read keeps a provenance
    distinct from a value that was never addressed.  ``time_window`` is the
    inclusive interval of possible actual times; ``actual_time`` pins it
    once known and must lie inside the window.  ``addressed=False`` parks an
    original that has no address yet: it keeps its own provenance and stays
    out of every bucket and identity link.
    """

    page: str
    slot: int
    order: int
    observed: float | None
    time_window: tuple[float, float]
    actual_time: float | None = None
    nan_read: bool = False
    addressed: bool = True
    label: str | None = None
    last_valid: float | None = None

    @property
    def position(self) -> Position:
        return (self.page, self.slot)

    def __post_init__(self) -> None:
        low, high = self.time_window
        if low > high:
            raise ValueError(f"empty time window for {self.position}: {self.time_window}")
        if _is_nan(self.observed) and not self.nan_read:
            raise ValueError(
                f"a nan observed at {self.position} must be declared with nan_read=True "
                "so a read nan keeps its own provenance"
            )
        if self.nan_read and not _is_nan(self.observed):
            raise ValueError(f"nan_read=True for {self.position} but the observed value is not nan")
        if self.actual_time is not None and not (low <= self.actual_time <= high):
            raise ValueError(
                f"the pinned time {self.actual_time} of {self.position} lies outside "
                f"its window {self.time_window}"
            )


@dataclass(frozen=True)
class IdentityLink:
    """An explicit evidence statement about ``positions``.

    ``verdict`` is ``"same"`` (one original item behind every position),
    ``"distinct"`` (separate items) or ``"ambiguous"`` (both readings
    allowed).  ``basis`` is required: a link is a piece of evidence with a
    stated source, never a conclusion drawn from equal values.
    """

    positions: frozenset[Position]
    verdict: Verdict
    basis: str

    def __post_init__(self) -> None:
        if len(self.positions) < 2:
            raise ValueError("an identity link needs at least two positions")
        if not self.basis.strip():
            raise ValueError("an identity link needs a stated basis")


@dataclass(frozen=True)
class CanonicalEvent:
    """One original item as it stands under one identity partition.

    Several positions merged by a ``"same"`` link give one event, never a
    new one: ``positions`` keeps every source position behind it.  The
    event carries one actual time (pinned where any member is pinned,
    otherwise the intersection of the windows) and the first raw value of
    the merged positions in their original order.  ``observed`` may be a
    read nan; :attr:`valid_value` is the last value that is not one.
    """

    positions: frozenset[Position]
    labels: tuple[str, ...]
    time_window: tuple[float, float]
    actual_time: float | None
    observed: float | None
    nan_read: bool
    last_valid: float | None

    @property
    def valid_value(self) -> float | None:
        """The carried value once read nans and missing values are dropped."""
        if self.last_valid is not None:
            return self.last_valid
        if self.observed is not None and not _is_nan(self.observed):
            return self.observed
        return None


@dataclass(frozen=True)
class IdentityPartition:
    """One set of identity relations: a partition of all positions into
    canonical events, each given by the positions behind it.

    ``merged_ambiguous`` records which ambiguous links this partition takes
    as ``"same"``; the others stay split.
    """

    groups: tuple[frozenset[Position], ...]
    merged_ambiguous: frozenset[frozenset[Position]]
    note: str


@dataclass(frozen=True)
class ReconciliationCase:
    """A frozen summary reopened for checking.

    Built by :func:`reopen_summary`; the records and links cannot drift
    afterwards, so an old case answers old-evidence queries unchanged while
    a later case holds the later evidence.
    """

    records: tuple[SourceRecord, ...]
    links: tuple[IdentityLink, ...]
    _by_position: dict[Position, SourceRecord]

    def record(self, position: Position) -> SourceRecord:
        return self._by_position[position]

    @property
    def positions(self) -> tuple[Position, ...]:
        return tuple(record.position for record in self.records)

    @property
    def unaddressed(self) -> tuple[Position, ...]:
        return tuple(record.position for record in self.records if not record.addressed)

    def partitions(self) -> tuple[IdentityPartition, ...]:
        """Every identity partition the evidence allows.

        Forced ``"same"`` links are merged once (and validated while
        merging), ``"distinct"`` links forbid a merge, including a
        transitive one through several ambiguous links, and each
        ``"ambiguous"`` link may be taken either way, so every feasible
        reading appears and an impossible one does not.
        """
        forced = tuple(link.positions for link in self.links if link.verdict == "same")
        ambiguous = tuple(link for link in self.links if link.verdict == "ambiguous")

        singletons = tuple(frozenset({position}) for position in self.positions)
        base = _union_groups(singletons, forced)
        # a forced same link is one event with one actual time: intersecting
        # windows and agreeing pinned times are checked now, at re-open time
        for group in base:
            self._event(group)
        self._assert_no_distinct_pair_merged(base)

        distinct_pairs = {
            pair for link in self.links if link.verdict == "distinct" for pair in _pairs(link.positions)
        }
        # each choice is the set of ambiguous links taken as "same"; the
        # positions behind them are unioned only to test the resulting groups
        merged_choices: list[frozenset[frozenset[Position]]] = [frozenset()]
        for link in ambiguous:
            extended = [candidate | frozenset({link.positions}) for candidate in merged_choices]
            merged_choices.extend(
                candidate
                for candidate in extended
                if self._groups_are_feasible(_union_groups(base, (_flatten(candidate),)), distinct_pairs)
            )

        seen: set[tuple[frozenset[Position], ...]] = set()
        partitions: list[IdentityPartition] = []
        for merged in merged_choices:
            groups = _union_groups(base, (_flatten(merged),)) if merged else base
            key = tuple(sorted(groups, key=lambda group: tuple(sorted(group))))
            if key in seen:
                continue
            seen.add(key)
            note = "ambiguous links left split" if not merged else "ambiguous links merged where stated"
            partitions.append(
                IdentityPartition(groups=key, merged_ambiguous=merged, note=note)
            )
        return tuple(partitions)

    def events(self, partition: IdentityPartition) -> tuple[CanonicalEvent, ...]:
        """The canonical events of one partition, in original order."""
        events = tuple(self._event(group) for group in partition.groups)
        return tuple(sorted(events, key=lambda event: self._order_key(event.positions)))

    def _event(self, group: frozenset[Position]) -> CanonicalEvent:
        members = [self.record(position) for position in group]
        low = max(record.time_window[0] for record in members)
        high = min(record.time_window[1] for record in members)
        if low > high:
            raise ValueError(f"positions {sorted(group)} cannot be one item: windows do not intersect")
        pinned = {record.actual_time for record in members if record.actual_time is not None}
        if len(pinned) > 1:
            raise ValueError(
                f"positions {sorted(group)} cannot be one item: pinned times disagree {sorted(pinned)}"
            )
        actual_time = next(iter(pinned)) if pinned else None
        if actual_time is not None and not (low <= actual_time <= high):
            raise ValueError(
                f"positions {sorted(group)} cannot be one item: pinned time {actual_time} "
                f"outside the shared window {(low, high)}"
            )
        ordered = sorted(members, key=lambda record: (record.order, record.page))
        head = next((record for record in ordered if record.observed is not None), ordered[0])
        last_valid = next(
            (record.last_valid for record in reversed(ordered) if record.last_valid is not None), None
        )
        labels = tuple(record.label for record in ordered if record.label is not None)
        return CanonicalEvent(
            positions=frozenset(group),
            labels=labels,
            time_window=(low, high),
            actual_time=actual_time,
            observed=head.observed,
            nan_read=head.nan_read,
            last_valid=last_valid,
        )

    def _groups_are_feasible(
        self, groups: tuple[frozenset[Position], ...], distinct_pairs: set[tuple[Position, Position]]
    ) -> bool:
        try:
            self._assert_no_distinct_pair_merged(groups, distinct_pairs)
            for group in groups:
                self._event(group)
        except ValueError:
            return False
        return True

    def _assert_no_distinct_pair_merged(
        self,
        groups: tuple[frozenset[Position], ...],
        distinct_pairs: set[tuple[Position, Position]] | None = None,
    ) -> None:
        if distinct_pairs is None:
            distinct_pairs = {
                pair for link in self.links if link.verdict == "distinct" for pair in _pairs(link.positions)
            }
        owner = {position: group for group in groups for position in group}
        for left, right in sorted(distinct_pairs):
            if owner.get(left) is not None and owner[left] == owner.get(right):
                raise ValueError(f"distinct evidence contradicted by a merge of {(left, right)}")

    def _order_key(self, group: frozenset[Position]) -> tuple[float, str, int]:
        event = self._event(group)
        earliest = event.actual_time if event.actual_time is not None else event.time_window[0]
        record = min((self.record(position) for position in group), key=lambda item: (item.order, item.page))
        return (earliest, record.page, record.order)


def reopen_summary(
    records: tuple[SourceRecord, ...] | list[SourceRecord],
    links: tuple[IdentityLink, ...] | list[IdentityLink],
) -> ReconciliationCase:
    """Re-open an old summary from its intake evidence.

    ``records`` are the source positions with their in-page order, received
    values, windows and (where known) pinned times; ``links`` are the
    explicit identity statements.  The result is a frozen case the reports
    can be re-built from, including under a new windowing.  Nothing here
    infers identity from equal integers or nans: only the links handed in
    relate positions to each other.
    """
    by_position: dict[Position, SourceRecord] = {}
    orders: dict[str, set[int]] = {}
    for record in records:
        if record.position in by_position:
            raise ValueError(f"duplicate source position {record.position}")
        if record.order in orders.setdefault(record.page, set()):
            raise ValueError(f"duplicate in-page order {record.order} on page {record.page!r}")
        orders[record.page].add(record.order)
        by_position[record.position] = record

    unaddressed = {record.position for record in records if not record.addressed}
    for link in links:
        unknown = sorted(position for position in link.positions if position not in by_position)
        if unknown:
            raise ValueError(f"identity link names unknown positions {unknown}")
        if link.positions & unaddressed:
            raise ValueError(
                f"unaddressed originals {sorted(link.positions & unaddressed)} keep their own provenance "
                "and cannot enter an identity link until addressed"
            )

    case = ReconciliationCase(records=tuple(records), links=tuple(links), _by_position=by_position)
    # building the partitions validates every forced merge and distinct link now
    case.partitions()
    return case


@dataclass(frozen=True)
class WindowScheme:
    """The split into two buckets.

    Times strictly below ``boundary`` go to the first bucket, times at or
    above it to the second (``right_inclusive=True``: the boundary itself is
    counted in the later bucket, as in "from 15s on, the later bucket").
    """

    boundary: float
    buckets: tuple[str, str] = ("before", "after")
    right_inclusive: bool = True

    def bucket_of(self, time: float) -> str:
        later = time >= self.boundary if self.right_inclusive else time > self.boundary
        return self.buckets[1] if later else self.buckets[0]

    def feasible_buckets(self, window: tuple[float, float]) -> tuple[str, ...]:
        """The buckets an event whose time is only known within ``window``
        can land in.
        """
        low, high = window
        feasible: list[str] = []
        if self.right_inclusive:
            if low < self.boundary:
                feasible.append(self.buckets[0])
            if high >= self.boundary:
                feasible.append(self.buckets[1])
        else:
            if low <= self.boundary:
                feasible.append(self.buckets[0])
            if high > self.boundary:
                feasible.append(self.buckets[1])
        return tuple(feasible)


@dataclass(frozen=True)
class BucketReport:
    """The bucket metrics that hold under one partition and windowing.

    ``counts`` are the received counts per bucket; ``first`` keeps the first
    raw value on the true original order (a read nan stays a nan, with its
    position in ``first_positions``); ``last_valid`` keeps the last value
    that was neither a read nan nor missing.  ``unaddressed`` lists the
    originals without an address apart from the buckets, each with its
    source position, and ``read_nans`` lists the nans that were really read.
    ``events`` carries the canonical events behind the table, so two tables
    can be compared at the identity, time and window layers separately.
    """

    scheme: WindowScheme
    partition: IdentityPartition
    events: tuple[CanonicalEvent, ...]
    counts: dict[str, int]
    first: dict[str, float | None]
    first_positions: dict[str, tuple[Position, ...]]
    last_valid: dict[str, float | None]
    last_valid_positions: dict[str, tuple[Position, ...]]
    placements: tuple[tuple[frozenset[Position], str], ...]
    unaddressed: tuple[Position, ...]
    read_nans: tuple[Position, ...]
    counts_match: bool | None
    note: str


def feasible_reports(
    case: ReconciliationCase,
    scheme: WindowScheme,
    received: dict[str, int] | None = None,
) -> tuple[BucketReport, ...]:
    """Every bucket report that can hold at the same time as the evidence.

    Each feasible identity partition is tried, and for an event whose time
    is not pinned every bucket its window reaches is tried as well.  The
    same-source positions stay one event throughout, so merging removes a
    count rather than creating an item and the impossible counts never
    appear.  ``received``, when given, is the intake's per-bucket received
    counts and acts as hard evidence: a report whose counts disagree with it
    cannot hold at the same time and is left out, so every report returned
    carries ``counts_match=True``.
    """
    reports: list[BucketReport] = []
    parked = set(case.unaddressed)
    for partition in case.partitions():
        events = case.events(partition)
        placed = tuple(event for event in events if event.positions.isdisjoint(parked))
        choices: list[tuple[str, ...]] = []
        for event in placed:
            if event.actual_time is not None:
                choices.append((scheme.bucket_of(event.actual_time),))
            else:
                choices.append(scheme.feasible_buckets(event.time_window))
        for assignment in product(*choices):
            report = _build_report(case, scheme, partition, placed, assignment, received)
            if received is None or report.counts_match:
                reports.append(report)
    return tuple(reports)


def _build_report(
    case: ReconciliationCase,
    scheme: WindowScheme,
    partition: IdentityPartition,
    events: tuple[CanonicalEvent, ...],
    assignment: tuple[str, ...],
    received: dict[str, int] | None,
) -> BucketReport:
    counts = {bucket: 0 for bucket in scheme.buckets}
    members: dict[str, list[CanonicalEvent]] = {bucket: [] for bucket in scheme.buckets}
    placements: list[tuple[frozenset[Position], str]] = []
    for event, bucket in zip(events, assignment, strict=True):
        counts[bucket] += 1
        members[bucket].append(event)
        placements.append((event.positions, bucket))

    first: dict[str, float | None] = {}
    first_positions: dict[str, tuple[Position, ...]] = {}
    last_valid: dict[str, float | None] = {}
    last_valid_positions: dict[str, tuple[Position, ...]] = {}
    for bucket, bucket_events in members.items():
        ordered = sorted(bucket_events, key=lambda event: case._order_key(event.positions))
        head = ordered[0] if ordered else None
        first[bucket] = head.observed if head else None
        first_positions[bucket] = tuple(sorted(head.positions)) if head else ()
        valid = [event for event in ordered if event.valid_value is not None]
        tail = valid[-1] if valid else None
        last_valid[bucket] = tail.valid_value if tail else None
        last_valid_positions[bucket] = tuple(sorted(tail.positions)) if tail else ()

    read_nans = tuple(record.position for record in case.records if record.nan_read)
    counts_match = None if received is None else counts == received
    return BucketReport(
        scheme=scheme,
        partition=partition,
        events=events,
        counts=counts,
        first=first,
        first_positions=first_positions,
        last_valid=last_valid,
        last_valid_positions=last_valid_positions,
        placements=tuple(placements),
        unaddressed=case.unaddressed,
        read_nans=read_nans,
        counts_match=counts_match,
        note=partition.note,
    )


@dataclass(frozen=True)
class Discrepancy:
    """One point where an old and a new report diverge, tagged with the
    layer it lives on: the original number (identity), the actual time, or
    the window split.
    """

    kind: DiscrepancyKind
    positions: tuple[Position, ...]
    detail: str


def compare_reports(old: BucketReport, new: BucketReport) -> tuple[Discrepancy, ...]:
    """Locate where two reports disagree.

    Identity first: positions merged into one event in one report and split
    in the other are an original-number discrepancy.  Where the events are
    the same, a changed actual time is a time discrepancy; where events and
    times are the same but the bucket placement or counts differ, it is a
    windowing discrepancy.
    """
    discrepancies: list[Discrepancy] = []
    old_placement = dict(old.placements)
    new_placement = dict(new.placements)
    old_times = {event.positions: event.actual_time for event in old.events}
    new_times = {event.positions: event.actual_time for event in new.events}

    old_flat = {position: group for group in old_placement for position in group}
    new_flat = {position: group for group in new_placement for position in group}
    changed = {
        position
        for position in old_flat.keys() | new_flat.keys()
        if old_flat.get(position) != new_flat.get(position)
    }
    if changed:
        discrepancies.append(
            Discrepancy(
                kind="identity",
                positions=tuple(sorted(changed)),
                detail="the source positions do not form the same canonical events in the two reports",
            )
        )

    for group in old_placement.keys() & new_placement.keys():
        # an unpinned time is evidence still missing, not a claimed time:
        # pinning it later completes the evidence rather than contradicting it
        if (
            old_times[group] is not None
            and new_times[group] is not None
            and old_times[group] != new_times[group]
        ):
            discrepancies.append(
                Discrepancy(
                    kind="time",
                    positions=tuple(sorted(group)),
                    detail=f"actual time moved from {old_times[group]} to {new_times[group]}",
                )
            )
        elif old_placement[group] != new_placement[group]:
            discrepancies.append(
                Discrepancy(
                    kind="window",
                    positions=tuple(sorted(group)),
                    detail=(
                        f"the same event at the same time moved from bucket "
                        f"{old_placement[group]!r} to {new_placement[group]!r}"
                    ),
                )
            )

    # where the events themselves differ, a count change is an identity
    # consequence, not a windowing one: only summarise identical-event cases
    if not changed and old.counts != new.counts and not any(item.kind == "window" for item in discrepancies):
        discrepancies.append(
            Discrepancy(
                kind="window",
                positions=(),
                detail=f"bucket counts moved from {old.counts} to {new.counts}",
            )
        )
    return tuple(discrepancies)


def _flatten(nested: frozenset[frozenset[Position]]) -> frozenset[Position]:
    flattened: frozenset[Position] = frozenset()
    for positions in nested:
        flattened |= positions
    return flattened


def _union_groups(
    groups: tuple[frozenset[Position], ...], unions: tuple[frozenset[Position], ...]
) -> tuple[frozenset[Position], ...]:
    merged = list(groups)
    for union in unions:
        touched = [group for group in merged if group & union]
        if not touched:
            continue
        combined = frozenset().union(*touched) | union
        merged = [group for group in merged if not (group & union)] + [combined]
    return tuple(merged)


def _pairs(positions: frozenset[Position]) -> tuple[tuple[Position, Position], ...]:
    items = sorted(positions)
    return tuple((left, right) for index, left in enumerate(items) for right in items[index + 1 :])

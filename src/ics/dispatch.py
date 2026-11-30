"""Night-shift delivery planning for VALARM reminders.

This module turns the VALARM-based appointment reminders of one single,
explicitly UTC-scheduled event into the minimum number of local delivery
runs ("envelopes").

Every original alarm is expanded into its real UTC trigger occurrences
(an absolute TRIGGER, or a relative TRIGGER repeated ``REPEAT`` times every
``DURATION``).  Each occurrence may be moved to an administrator-approved
signed minute inside its tolerance window, and the dispatcher decides which
occurrences of which sources may share one envelope.

The optimum minimises, in order:

1. the number of envelopes,
2. the total movement in minutes (signed minutes are discrete, so this also
   fixes the real delivery minute of every envelope),
3. the original alarm order and the actual delivery minutes.

Only a single event with an explicit UTC schedule from the current period is
supported.  When an alarm repeats without a matching DURATION, or an
occurrence has no approved delivery minute, its event UID and occurrence
position are reported instead of silently dropping anything.

The dispatch directives ride along as non-standard properties parsed from the
original ICS via :mod:`ics`:

* ``X-DISPATCH-EARLY`` / ``X-DISPATCH-LATE`` on a VALARM: how many whole
  minutes earlier/later than the nominal trigger an envelope may leave.
* ``X-DISPATCH-APPROVED`` on a VALARM: comma-separated signed UTC minutes
  (``YYYYMMDDTHHMMSSZ``) that an envelope for this alarm may actually use.
* ``X-DISPATCH-ID`` on a VALARM: optional human-readable source identifier.
* ``X-DISPATCH-NO-PAIR`` on the VEVENT: a space-separated pair of
  ``alarmIndex.occurrenceIndex`` references that must never share an envelope;
  several pairs may be listed comma-separated or on repeated lines.
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Sequence, Tuple

from ics.alarm import BaseAlarm
from ics.contentline import ContentLine
from ics.event import Event
from ics.timezone import UTC

__all__ = [
    "Occurrence",
    "DispatchError",
    "DispatchPlan",
    "plan_event_deliveries",
    "plan_calendar_deliveries",
    "render_dispatch_table",
]


class DispatchError(ValueError):
    """Raised when an alarm cannot be turned into deliverable occurrences."""


@dataclass(frozen=True)
class Occurrence:
    """One real UTC trigger occurrence of one original alarm."""

    uid: str
    alarm_index: int
    occurrence_index: int
    source_id: Optional[str]
    nominal: datetime
    early: int
    late: int
    approved_minutes: Tuple[datetime, ...]
    feasible_minutes: Tuple[datetime, ...]

    @property
    def label(self) -> str:
        source = self.source_id or f"alarm-{self.alarm_index}"
        return f"{self.uid}/{source}#{self.occurrence_index}"


@dataclass
class DispatchPlan:
    """The minimum number of envelopes with a full audit trail."""

    uid: str
    occurrences: List[Occurrence]
    envelopes: List[List[Occurrence]]
    envelope_minutes: List[datetime]
    errors: List[str] = field(default_factory=list)

    @property
    def envelope_count(self) -> int:
        return len(self.envelopes)

    @property
    def total_movement_minutes(self) -> int:
        return sum(
            _minute_distance(occ.nominal, minute)
            for minute, group in zip(self.envelope_minutes, self.envelopes)
            for occ in group
        )

    def placement_of(self, occurrence: Occurrence) -> Tuple[int, datetime]:
        for index, (minute, group) in enumerate(
            zip(self.envelope_minutes, self.envelopes)
        ):
            if occurrence in group:
                return index, minute
        raise KeyError(occurrence.label)


def _extra_lines(component) -> Dict[str, List[str]]:
    lines: Dict[str, List[str]] = {}
    for line in component.extra:
        if isinstance(line, ContentLine):
            lines.setdefault(line.name, []).append(line.value)
    return lines


def _one_int(lines: Dict[str, List[str]], name: str, default: int) -> int:
    values = lines.get(name)
    if not values:
        return default
    return int(values[-1])


def _parse_minute(value: str) -> datetime:
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1]
    parsed = datetime.strptime(text, "%Y%m%dT%H%M%S")
    return parsed.replace(tzinfo=UTC)


def _parse_approved_lines(raw_values: Sequence[str]) -> Tuple[datetime, ...]:
    approved: List[datetime] = []
    for raw in raw_values:
        for part in raw.split(","):
            if part.strip():
                approved.append(_parse_minute(part))
    return tuple(sorted(set(approved)))


def _parse_approved(lines: Dict[str, List[str]]) -> Tuple[datetime, ...]:
    return _parse_approved_lines(lines.get("X-DISPATCH-APPROVED", []))


def _as_utc(moment: datetime) -> datetime:
    if moment.tzinfo is None:
        raise DispatchError(f"only explicit UTC schedules are supported, got {moment!r}")
    return moment.astimezone(UTC)


def _trigger_relation(alarm: BaseAlarm) -> str:
    trigger_params = alarm.extra_params.get("TRIGGER")
    if isinstance(trigger_params, dict):
        related = trigger_params.get("RELATED")
        if related:
            return related[-1].upper()
    return "START"


def _nominal_occurrences(event: Event, alarm_index: int, alarm: BaseAlarm) -> List[datetime]:
    trigger = alarm.trigger
    if trigger is None:
        raise DispatchError(
            f"alarm {alarm_index} of {event.uid} has no TRIGGER"
        )
    if isinstance(trigger, datetime):
        return [_as_utc(trigger)]

    anchor_name = _trigger_relation(alarm)
    if anchor_name == "END":
        anchor = event.end
    else:
        anchor = event.begin
    anchor = _as_utc(anchor)

    repeat = alarm.repeat if alarm.repeat is not None else 0
    if repeat < 0:
        raise DispatchError(
            f"{event.uid} alarm {alarm_index} has negative REPEAT {repeat}"
        )
    if repeat:
        if alarm.duration is None:
            raise DispatchError(
                f"{event.uid} alarm {alarm_index} repeats {repeat} time(s) "
                f"but has no DURATION"
            )
        if alarm.duration <= timedelta(0):
            raise DispatchError(
                f"{event.uid} alarm {alarm_index} has non-positive DURATION "
                f"{alarm.duration}"
            )
    step = alarm.duration or timedelta(0)
    base = anchor + trigger
    return [base + step * index for index in range(repeat + 1)]


def _build_occurrences(event: Event) -> Tuple[List[Occurrence], List[str]]:
    occurrences: List[Occurrence] = []
    errors: List[str] = []
    for alarm_index, alarm in enumerate(event.alarms):
        lines = _extra_lines(alarm)
        source_values = lines.get("X-DISPATCH-ID")
        source_id = source_values[-1] if source_values else None
        early = _one_int(lines, "X-DISPATCH-EARLY", 0)
        late = _one_int(lines, "X-DISPATCH-LATE", 0)
        if early < 0 or late < 0:
            errors.append(
                f"{event.uid} alarm {alarm_index} has negative tolerance "
                f"(early={early}, late={late})"
            )
            continue
        approved = _parse_approved(lines)
        try:
            nominals = _nominal_occurrences(event, alarm_index, alarm)
        except DispatchError as error:
            errors.append(str(error))
            continue
        for occurrence_index, nominal in enumerate(nominals):
            window = {
                nominal + timedelta(minutes=offset)
                for offset in range(-early, late + 1)
            }
            feasible = tuple(sorted(minute for minute in approved if minute in window))
            if not feasible:
                errors.append(
                    f"{event.uid} alarm {alarm_index} occurrence "
                    f"{occurrence_index} ({nominal:%Y-%m-%dT%H:%MZ}) has no "
                    f"approved delivery minute"
                )
                continue
            occurrences.append(
                Occurrence(
                    uid=event.uid,
                    alarm_index=alarm_index,
                    occurrence_index=occurrence_index,
                    source_id=source_id,
                    nominal=nominal,
                    early=early,
                    late=late,
                    approved_minutes=approved,
                    feasible_minutes=feasible,
                )
            )
    return occurrences, errors


def _parse_relation_lines(event: Event) -> List[Tuple[Tuple[int, int], Tuple[int, int]]]:
    lines = _extra_lines(event)
    pairs: List[Tuple[Tuple[int, int], Tuple[int, int]]] = []
    for name in ("X-DISPATCH-NO-PAIR", "X-DISPATCH-NO-ENVELOPE"):
        for raw in lines.get(name, []):
            for chunk in raw.split(","):
                chunk = chunk.strip()
                if not chunk:
                    continue
                left, right = chunk.split()
                pairs.append((_parse_ref(left), _parse_ref(right)))
    return pairs


def _parse_ref(ref: str) -> Tuple[int, int]:
    alarm_text, occurrence_text = ref.split(".")
    return int(alarm_text), int(occurrence_text)


def _forbidden_pairs(
    occurrences: Sequence[Occurrence],
    raw_pairs: Sequence[Tuple[Tuple[int, int], Tuple[int, int]]],
    uid: str,
) -> Tuple[List[Tuple[Occurrence, Occurrence]], List[str]]:
    by_ref = {
        (occ.alarm_index, occ.occurrence_index): occ for occ in occurrences
    }
    forbidden: List[Tuple[Occurrence, Occurrence]] = []
    errors: List[str] = []
    for left_ref, right_ref in raw_pairs:
        left = by_ref.get(left_ref)
        right = by_ref.get(right_ref)
        if left is not None and right is not None:
            forbidden.append((left, right))
        else:
            errors.append(
                f"{uid} no-pair reference {left_ref[0]}.{left_ref[1]} "
                f"{right_ref[0]}.{right_ref[1]} does not match a deliverable occurrence"
            )
    return forbidden, errors


def _minute_distance(left: datetime, right: datetime) -> int:
    return int(abs((right - left).total_seconds()) / 60)


def _minute_id(moment: datetime) -> int:
    return int(moment.timestamp() // 60)


def _candidate_minutes(occurrences: Sequence[Occurrence]) -> List[datetime]:
    minutes = {minute for occ in occurrences for minute in occ.feasible_minutes}
    return sorted(minutes)


def _search(
    occurrences: Sequence[Occurrence],
    forbidden: Sequence[Tuple[Occurrence, Occurrence]],
) -> Optional[
    Tuple[int, int, Tuple[int, ...], List[Optional[int]], List[datetime]]
]:
    candidates = _candidate_minutes(occurrences)
    minute_ids = {minute: index for index, minute in enumerate(candidates)}
    options = [
        [minute_ids[minute] for minute in occ.feasible_minutes]
        for occ in occurrences
    ]
    occurrence_ids = {occ: index for index, occ in enumerate(occurrences)}
    forbidden_ids = [
        (occurrence_ids[left], occurrence_ids[right]) for left, right in forbidden
    ]

    best: Optional[
        Tuple[int, int, Tuple[int, ...], List[Optional[int]], List[datetime]]
    ] = None
    groups: List[List[int]] = []
    group_minutes: List[int] = []

    def can_join(group_index: int, occ_index: int, minute_id: int) -> bool:
        if group_minutes[group_index] != minute_id:
            return False
        for member in groups[group_index]:
            if (member, occ_index) in forbidden_ids or (
                occ_index,
                member,
            ) in forbidden_ids:
                return False
        return True

    def recurse(occ_index: int, used_count: int, movement: int) -> None:
        nonlocal best
        if best is not None and used_count > best[0]:
            return
        if occ_index == len(occurrences):
            assignment = [None] * len(occurrences)
            minute_sequence: List[int] = []
            for group_index, members in enumerate(groups):
                for member in members:
                    assignment[member] = group_index
            for occ_index_done in range(len(occurrences)):
                minute_sequence.append(group_minutes[assignment[occ_index_done]])
            key = (used_count, movement, tuple(minute_sequence))
            if best is None or key < best[:3]:
                best = (
                    used_count,
                    movement,
                    tuple(minute_sequence),
                    assignment,
                    [candidates[minute] for minute in group_minutes],
                )
            return

        occ = occurrences[occ_index]
        nominal_minutes = _minute_id(occ.nominal)
        seen_groups = set()
        for minute_id in options[occ_index]:
            for group_index, members in enumerate(groups):
                if group_index in seen_groups:
                    continue
                if can_join(group_index, occ_index, minute_id):
                    seen_groups.add(group_index)
                    members.append(occ_index)
                    recurse(
                        occ_index + 1,
                        used_count,
                        movement
                        + abs(_minute_id(candidates[minute_id]) - nominal_minutes),
                    )
                    members.pop()
            groups.append([occ_index])
            group_minutes.append(minute_id)
            recurse(
                occ_index + 1,
                used_count + 1,
                movement
                + abs(_minute_id(candidates[minute_id]) - nominal_minutes),
            )
            groups.pop()
            group_minutes.pop()

    recurse(0, 0, 0)
    return best


def plan_event_deliveries(event: Event) -> DispatchPlan:
    """Plan the minimum-envelope delivery table for one UTC event."""

    if event.begin is None or event.begin.tzinfo is None:
        raise DispatchError(f"event {event.uid} has no explicit UTC schedule")
    occurrences, errors = _build_occurrences(event)
    if not occurrences:
        return DispatchPlan(event.uid, [], [], [], errors)

    raw_pairs = _parse_relation_lines(event)
    forbidden, relation_errors = _forbidden_pairs(
        occurrences, raw_pairs, event.uid
    )
    errors.extend(relation_errors)
    result = _search(occurrences, forbidden)
    if result is None:
        return DispatchPlan(event.uid, occurrences, [], [], errors)

    _, _, _, assignment, minutes = result
    envelopes: List[List[Occurrence]] = [[] for _ in minutes]
    for occ, group_index in zip(occurrences, assignment):
        envelopes[group_index].append(occ)
    ordered = sorted(
        ((minute, group) for minute, group in zip(minutes, envelopes) if group),
        key=lambda item: item[0],
    )
    minutes = [item[0] for item in ordered]
    envelopes = [item[1] for item in ordered]
    return DispatchPlan(event.uid, occurrences, envelopes, minutes, errors)


def plan_calendar_deliveries(calendar) -> DispatchPlan:
    """Plan deliveries for the single UTC event of one calendar."""

    events = list(calendar.events)
    if len(events) != 1:
        raise DispatchError(
            f"exactly one explicitly UTC event is supported, "
            f"calendar contains {len(events)}"
        )
    return plan_event_deliveries(events[0])


def render_dispatch_table(plan: DispatchPlan) -> str:
    """Render a human-readable local delivery table for one event."""

    lines = [
        f"delivery table for {plan.uid}",
        f"envelopes: {plan.envelope_count}",
        f"total movement: {plan.total_movement_minutes} minute(s)",
    ]
    for index, (minute, group) in enumerate(
        zip(plan.envelope_minutes, plan.envelopes)
    ):
        lines.append(f"envelope {index} at {minute:%Y-%m-%dT%H:%MZ}")
        for occ in group:
            shift = _minute_distance(occ.nominal, minute)
            direction = "on time" if shift == 0 else f"moved {shift} minute(s)"
            lines.append(
                f"  - {occ.label} nominal {occ.nominal:%Y-%m-%dT%H:%MZ} ({direction})"
            )
    for error in plan.errors:
        lines.append(f"ERROR: {error}")
    return "\n".join(lines)


def main(argv: Optional[Sequence[str]] = None) -> int:
    import argparse

    from ics import Calendar

    parser = argparse.ArgumentParser(
        description="Build the minimum-envelope night-shift delivery table "
        "for the single UTC event of an ICS file."
    )
    parser.add_argument("ics_path", help="path to the ICS schedule")
    parser.add_argument(
        "-o",
        "--output",
        help="write the table here instead of standard output",
    )
    args = parser.parse_args(argv)
    with open(args.ics_path, encoding="utf-8") as handle:
        calendar = Calendar(handle.read())
    try:
        plan = plan_calendar_deliveries(calendar)
    except DispatchError as error:
        parser.exit(2, f"dispatch planning failed: {error}\n")
    table = render_dispatch_table(plan)
    if args.output:
        with open(args.output, "w", encoding="utf-8") as handle:
            handle.write(table + "\n")
    else:
        print(table)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

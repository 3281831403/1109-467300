from datetime import datetime

import pytest

from ics import Calendar, DispatchError, plan_calendar_deliveries, render_dispatch_table
from ics.timezone import UTC

EVENT_ICS = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:dispatch-test
BEGIN:VEVENT
UID:repair-night@test
DTSTART:20260101T090000Z
DTEND:20260101T092000Z
BEGIN:VALARM
ACTION:DISPLAY
DESCRIPTION:start relative
TRIGGER:-PT5M
X-DISPATCH-EARLY:1
X-DISPATCH-LATE:0
X-DISPATCH-APPROVED:20260101T085400Z,20260101T085500Z,20260101T090400Z,20260101T090500Z,20260101T091400Z,20260101T091500Z
REPEAT:2
DURATION:PT10M
END:VALARM
BEGIN:VALARM
ACTION:DISPLAY
DESCRIPTION:end relative
TRIGGER;RELATED=END:-PT5M
X-DISPATCH-EARLY:1
X-DISPATCH-LATE:0
X-DISPATCH-APPROVED:20260101T091400Z,20260101T091500Z
END:VALARM
BEGIN:VALARM
ACTION:DISPLAY
DESCRIPTION:absolute
TRIGGER;VALUE=DATE-TIME:20260101T091500Z
X-DISPATCH-APPROVED:20260101T091500Z
END:VALARM
{no_pair}END:VEVENT
END:VCALENDAR"""


def _plan(no_pair_line=""):
    calendar = Calendar(EVENT_ICS.format(no_pair=no_pair_line))
    return plan_calendar_deliveries(calendar)


def _by_ref(plan, alarm_index, occurrence_index):
    for occ in plan.occurrences:
        if (
            occ.alarm_index == alarm_index
            and occ.occurrence_index == occurrence_index
        ):
            return occ
    raise KeyError((alarm_index, occurrence_index))


def _envelope_of(plan, occ):
    index, minute = plan.placement_of(occ)
    return index, minute, plan.envelopes[index]


def test_nominal_occurrences_follow_real_utc_minutes():
    plan = _plan()
    assert [occ.nominal for occ in plan.occurrences if occ.alarm_index == 0] == [
        datetime(2026, 1, 1, 8, 55, tzinfo=UTC),
        datetime(2026, 1, 1, 9, 5, tzinfo=UTC),
        datetime(2026, 1, 1, 9, 15, tzinfo=UTC),
    ]
    end_relative = _by_ref(plan, 1, 0)
    absolute = _by_ref(plan, 2, 0)
    assert end_relative.nominal == datetime(2026, 1, 1, 9, 15, tzinfo=UTC)
    assert absolute.nominal == datetime(2026, 1, 1, 9, 15, tzinfo=UTC)


def test_shared_envelope_when_pairing_allowed():
    plan = _plan()
    assert plan.envelope_count == 3
    start_last = _by_ref(plan, 0, 2)
    end_relative = _by_ref(plan, 1, 0)
    absolute = _by_ref(plan, 2, 0)
    _, minute, group = _envelope_of(plan, start_last)
    assert minute == datetime(2026, 1, 1, 9, 15, tzinfo=UTC)
    assert {start_last, end_relative, absolute} <= set(group)
    assert plan.total_movement_minutes == 0
    rendered = render_dispatch_table(plan)
    assert "2026-01-01T09:15Z" in rendered
    assert "repair-night@test" in rendered


def test_separate_envelopes_when_pairing_revoked():
    plan = _plan("X-DISPATCH-NO-PAIR:0.2 1.0\n")
    assert plan.envelope_count == 4
    start_last = _by_ref(plan, 0, 2)
    end_relative = _by_ref(plan, 1, 0)
    start_envelope, _, start_group = _envelope_of(plan, start_last)
    end_envelope, _, end_group = _envelope_of(plan, end_relative)
    assert start_envelope != end_envelope
    assert end_relative not in start_group
    assert start_last not in end_group
    placed = [occ for group in plan.envelopes for occ in group]
    assert sorted(placed, key=lambda occ: (occ.alarm_index, occ.occurrence_index)) == sorted(
        plan.occurrences,
        key=lambda occ: (occ.alarm_index, occ.occurrence_index),
    )


def test_end_correction_moves_only_relative_end_alarm():
    corrected = EVENT_ICS.format(no_pair="").replace(
        "DTEND:20260101T092000Z", "DTEND:20260101T091700Z"
    )
    corrected = corrected.replace(
        "X-DISPATCH-APPROVED:20260101T091400Z,20260101T091500Z\nEND:VALARM",
        "X-DISPATCH-APPROVED:20260101T091100Z,20260101T091200Z\nEND:VALARM",
    )
    plan = plan_calendar_deliveries(Calendar(corrected))
    end_relative = _by_ref(plan, 1, 0)
    start_last = _by_ref(plan, 0, 2)
    absolute = _by_ref(plan, 2, 0)
    assert end_relative.nominal == datetime(2026, 1, 1, 9, 12, tzinfo=UTC)
    assert start_last.nominal == datetime(2026, 1, 1, 9, 15, tzinfo=UTC)
    assert absolute.nominal == datetime(2026, 1, 1, 9, 15, tzinfo=UTC)
    _, end_minute, _ = _envelope_of(plan, end_relative)
    assert end_minute == datetime(2026, 1, 1, 9, 12, tzinfo=UTC)
    _, absolute_minute, absolute_group = _envelope_of(plan, absolute)
    assert absolute_minute == datetime(2026, 1, 1, 9, 15, tzinfo=UTC)
    assert start_last in absolute_group


def test_envelope_count_outranks_zero_movement():
    ics = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:movement-test
BEGIN:VEVENT
UID:move@test
DTSTART:20260101T090000Z
DTEND:20260101T093000Z
BEGIN:VALARM
ACTION:DISPLAY
TRIGGER;VALUE=DATE-TIME:20260101T091500Z
X-DISPATCH-EARLY:1
X-DISPATCH-APPROVED:20260101T091400Z,20260101T091500Z
END:VALARM
BEGIN:VALARM
ACTION:DISPLAY
TRIGGER;VALUE=DATE-TIME:20260101T091500Z
X-DISPATCH-EARLY:1
X-DISPATCH-APPROVED:20260101T091400Z
END:VALARM
END:VEVENT
END:VCALENDAR"""
    plan = plan_calendar_deliveries(Calendar(ics))
    assert plan.envelope_count == 1
    assert plan.envelope_minutes == [datetime(2026, 1, 1, 9, 14, tzinfo=UTC)]
    assert plan.total_movement_minutes == 2
    assert len(plan.envelopes[0]) == 2


def test_minimum_envelopes_beats_movement_but_movement_breaks_ties():
    ics = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:tie-test
BEGIN:VEVENT
UID:tie@test
DTSTART:20260101T090000Z
DTEND:20260101T093000Z
BEGIN:VALARM
ACTION:DISPLAY
TRIGGER;VALUE=DATE-TIME:20260101T091500Z
X-DISPATCH-APPROVED:20260101T091400Z,20260101T091500Z
END:VALARM
BEGIN:VALARM
ACTION:DISPLAY
TRIGGER;VALUE=DATE-TIME:20260101T091400Z
X-DISPATCH-APPROVED:20260101T091400Z
END:VALARM
BEGIN:VALARM
ACTION:DISPLAY
TRIGGER;VALUE=DATE-TIME:20260101T091500Z
X-DISPATCH-APPROVED:20260101T091500Z
END:VALARM
END:VEVENT
END:VCALENDAR"""
    plan = plan_calendar_deliveries(Calendar(ics))
    assert plan.envelope_count == 2
    movable = _by_ref(plan, 0, 0)
    fixed_late = _by_ref(plan, 2, 0)
    _, minute, group = _envelope_of(plan, movable)
    assert minute == datetime(2026, 1, 1, 9, 15, tzinfo=UTC)
    assert fixed_late in group
    assert plan.total_movement_minutes == 0


def test_repeat_without_duration_is_reported_with_uid_but_keeps_other_alarms():
    ics = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:error-test
BEGIN:VEVENT
UID:broken-repeat@test
DTSTART:20260101T090000Z
DTEND:20260101T092000Z
BEGIN:VALARM
ACTION:DISPLAY
TRIGGER:-PT5M
REPEAT:2
END:VALARM
BEGIN:VALARM
ACTION:DISPLAY
TRIGGER;VALUE=DATE-TIME:20260101T091500Z
X-DISPATCH-APPROVED:20260101T091500Z
END:VALARM
END:VEVENT
END:VCALENDAR"""
    plan = plan_calendar_deliveries(Calendar(ics))
    assert plan.envelope_count == 1
    assert plan.errors == [
        "broken-repeat@test alarm 0 repeats 2 time(s) but has no DURATION"
    ]
    assert [occ.uid for occ in plan.occurrences] == ["broken-repeat@test"]


def test_missing_approved_window_names_uid_and_occurrence():
    ics = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:error-test
BEGIN:VEVENT
UID:no-window@test
DTSTART:20260101T090000Z
DTEND:20260101T092000Z
BEGIN:VALARM
ACTION:DISPLAY
TRIGGER;VALUE=DATE-TIME:20260101T091500Z
X-DISPATCH-EARLY:1
END:VALARM
BEGIN:VALARM
ACTION:DISPLAY
TRIGGER;VALUE=DATE-TIME:20260101T093000Z
X-DISPATCH-APPROVED:20260101T093000Z
END:VALARM
END:VEVENT
END:VCALENDAR"""
    plan = plan_calendar_deliveries(Calendar(ics))
    assert plan.envelope_count == 1
    assert plan.errors == [
        "no-window@test alarm 0 occurrence 0 (2026-01-01T09:15Z) has no "
        "approved delivery minute"
    ]
    assert plan.occurrences[0].alarm_index == 1


def test_non_utc_event_is_rejected():
    ics = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:error-test
BEGIN:VEVENT
UID:floating@test
DTSTART:20260101T090000
DTEND:20260101T092000
END:VEVENT
END:VCALENDAR"""
    with pytest.raises(DispatchError):
        plan_calendar_deliveries(Calendar(ics))


def test_calendar_with_multiple_events_is_rejected():
    ics = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:error-test
BEGIN:VEVENT
UID:first@test
DTSTART:20260101T090000Z
DTEND:20260101T092000Z
END:VEVENT
BEGIN:VEVENT
UID:second@test
DTSTART:20260101T100000Z
DTEND:20260101T102000Z
END:VEVENT
END:VCALENDAR"""
    with pytest.raises(DispatchError):
        plan_calendar_deliveries(Calendar(ics))


def test_cli_writes_local_dispatch_table(tmp_path):
    from ics.dispatch import main

    schedule = tmp_path / "shift.ics"
    output = tmp_path / "dispatch.txt"
    schedule.write_text(EVENT_ICS.format(no_pair=""), encoding="utf-8")
    exit_code = main([str(schedule), "-o", str(output)])
    assert exit_code == 0
    rendered = output.read_text(encoding="utf-8")
    assert "envelopes: 3" in rendered
    assert "repair-night@test" in rendered

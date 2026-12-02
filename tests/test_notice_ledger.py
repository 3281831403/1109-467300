from datetime import time

import pandas as pd
import pytest

from exchange_calendars import errors
from exchange_calendars.calendar_helpers import UTC
from exchange_calendars.exchange_calendar import ExchangeCalendar
from exchange_calendars.notice_ledger import (
    ArrangementNotice,
    CancellationNotice,
    NoticeLedger,
    SessionSchedule,
)


class NightSessionCalendar(ExchangeCalendar):
    """Synthetic night session from 21:00 to 01:00 the following day."""

    name = "NIGHT"
    tz = UTC
    open_times = ((None, time(21)),)
    close_times = ((None, time(1)),)

    @property
    def open_offset(self):
        return -1


class DaySessionCalendar(ExchangeCalendar):
    """Synthetic day session with a 12:00 to 13:00 lunch break."""

    name = "DAY"
    tz = UTC
    open_times = ((None, time(9)),)
    break_start_times = ((None, time(12)),)
    break_end_times = ((None, time(13)),)
    close_times = ((None, time(17)),)


@pytest.fixture(scope="module")
def night():
    yield NightSessionCalendar("2015-01-01", "2027-01-01")


@pytest.fixture(scope="module")
def day():
    yield DaySessionCalendar("2015-01-01", "2027-01-01")


def event():
    return pd.Timestamp("2026-04-07 23:45", tz=UTC)


def notices_in_story_order():
    session = pd.Timestamp("2026-04-08")
    return [
        ArrangementNotice(
            exchange="NIGHT",
            session=session,
            sequence=10,
            received=pd.Timestamp("2026-04-07 22:00", tz=UTC),
            open=pd.Timestamp("2026-04-07 21:00", tz=UTC),
            close=pd.Timestamp("2026-04-07 23:30", tz=UTC),
        ),
        ArrangementNotice(
            exchange="NIGHT",
            session=session,
            sequence=12,
            received=pd.Timestamp("2026-04-07 21:50", tz=UTC),
            open=pd.Timestamp("2026-04-07 21:00", tz=UTC),
            close=pd.Timestamp("2026-04-08 00:30", tz=UTC),
        ),
        CancellationNotice(
            exchange="NIGHT",
            session=session,
            sequence=14,
            received=pd.Timestamp("2026-04-08 00:05", tz=UTC),
            cancels=12,
        ),
    ]


def test_story_cutoffs_resolve_expected_arrangements(night):
    ledger = NoticeLedger(night, notices_in_story_order())

    before = ledger.resolve(event(), "2026-04-07 21:40")
    assert before.session == pd.Timestamp("2026-04-08")
    assert before.is_open
    assert before.source == "base"
    assert before.notice_sequence is None
    assert before.schedule == SessionSchedule(
        open=pd.Timestamp("2026-04-07 21:00", tz=UTC),
        close=pd.Timestamp("2026-04-08 01:00", tz=UTC),
    )

    after_twelve = ledger.resolve(event(), "2026-04-07 22:15")
    assert after_twelve.session == pd.Timestamp("2026-04-08")
    assert after_twelve.is_open
    assert after_twelve.source == "notice"
    assert after_twelve.notice_sequence == 12

    after_cancel = ledger.resolve(event(), "2026-04-08 00:06")
    assert after_cancel.session == pd.Timestamp("2026-04-08")
    assert not after_cancel.is_open
    assert after_cancel.source == "notice"
    assert after_cancel.notice_sequence == 10
    assert [notice.sequence for notice in after_cancel.suppressed] == [14]
    assert after_cancel.suppressed[0].cancels == 12


def test_cutoff_is_inclusive(night):
    ledger = NoticeLedger(night, notices_in_story_order())
    at_receipt = ledger.resolve(event(), "2026-04-07 21:50")
    assert at_receipt.notice_sequence == 12

    just_before = ledger.resolve(
        event(), pd.Timestamp("2026-04-07 21:50", tz=UTC) - pd.Timedelta(1, "s")
    )
    assert just_before.notice_sequence is None


def test_late_arriving_cancellation_target_never_becomes_effective(night):
    session = pd.Timestamp("2026-04-08")
    standalone = ArrangementNotice(
        exchange="NIGHT",
        session=session,
        sequence=10,
        received=pd.Timestamp("2026-04-07 22:00", tz=UTC),
        open=pd.Timestamp("2026-04-07 21:00", tz=UTC),
        close=pd.Timestamp("2026-04-07 23:30", tz=UTC),
    )
    revised = ArrangementNotice(
        exchange="NIGHT",
        session=session,
        sequence=12,
        received=pd.Timestamp("2026-04-08 00:10", tz=UTC),
        open=pd.Timestamp("2026-04-07 21:00", tz=UTC),
        close=pd.Timestamp("2026-04-08 00:30", tz=UTC),
    )
    cancellation = CancellationNotice(
        exchange="NIGHT",
        session=session,
        sequence=14,
        received=pd.Timestamp("2026-04-08 00:05", tz=UTC),
        cancels=12,
    )
    ledger = NoticeLedger(night)
    ledger.add(cancellation)
    ledger.add(standalone)
    before_revision = ledger.resolve(event(), "2026-04-08 00:06")
    assert before_revision.notice_sequence == 10

    ledger.add(revised)
    after_revision = ledger.resolve(event(), "2026-04-08 00:11")
    assert after_revision.notice_sequence == 10
    assert not after_revision.is_open


@pytest.mark.parametrize(
    "permutation",
    [
        (0, 1, 2),
        (2, 1, 0),
        (1, 0, 2),
        (2, 0, 1),
    ],
)
def test_resolution_is_independent_of_arrival_order(night, permutation):
    notices = notices_in_story_order()
    ledger = NoticeLedger(night, [notices[i] for i in permutation])
    expected = NoticeLedger(night, notices).resolve(event(), "2026-04-08 00:06")
    assert ledger.resolve(event(), "2026-04-08 00:06") == expected


def test_cancellation_only_cancels_named_version(night):
    session = pd.Timestamp("2026-04-08")
    notices = [
        ArrangementNotice(
            exchange="NIGHT",
            session=session,
            sequence=10,
            received=pd.Timestamp("2026-04-07 22:00", tz=UTC),
            open=pd.Timestamp("2026-04-07 21:00", tz=UTC),
            close=pd.Timestamp("2026-04-07 23:30", tz=UTC),
        ),
        ArrangementNotice(
            exchange="NIGHT",
            session=session,
            sequence=12,
            received=pd.Timestamp("2026-04-07 21:50", tz=UTC),
            open=pd.Timestamp("2026-04-07 21:00", tz=UTC),
            close=pd.Timestamp("2026-04-08 00:30", tz=UTC),
        ),
        CancellationNotice(
            exchange="NIGHT",
            session=session,
            sequence=14,
            received=pd.Timestamp("2026-04-08 00:05", tz=UTC),
            cancels=10,
        ),
    ]
    ledger = NoticeLedger(night, notices)
    result = ledger.resolve(event(), "2026-04-08 00:06")
    assert result.notice_sequence == 12
    assert result.is_open


def test_newer_notice_survives_cancellation_of_predecessor(night):
    session = pd.Timestamp("2026-04-08")
    notices = [
        ArrangementNotice(
            exchange="NIGHT",
            session=session,
            sequence=10,
            received=pd.Timestamp("2026-04-07 22:00", tz=UTC),
            open=pd.Timestamp("2026-04-07 21:00", tz=UTC),
            close=pd.Timestamp("2026-04-07 23:30", tz=UTC),
        ),
        ArrangementNotice(
            exchange="NIGHT",
            session=session,
            sequence=12,
            received=pd.Timestamp("2026-04-07 21:50", tz=UTC),
            open=pd.Timestamp("2026-04-07 21:00", tz=UTC),
            close=pd.Timestamp("2026-04-08 00:30", tz=UTC),
        ),
        CancellationNotice(
            exchange="NIGHT",
            session=session,
            sequence=14,
            received=pd.Timestamp("2026-04-08 00:05", tz=UTC),
            cancels=12,
        ),
        ArrangementNotice(
            exchange="NIGHT",
            session=session,
            sequence=16,
            received=pd.Timestamp("2026-04-08 00:20", tz=UTC),
            open=pd.Timestamp("2026-04-07 21:00", tz=UTC),
            close=pd.Timestamp("2026-04-08 00:30", tz=UTC),
        ),
    ]
    ledger = NoticeLedger(night, notices)
    result = ledger.resolve(event(), "2026-04-08 00:21")
    assert result.notice_sequence == 16


def test_cancellation_naming_unknown_sequence_has_no_effect(night):
    session = pd.Timestamp("2026-04-08")
    notices = [
        ArrangementNotice(
            exchange="NIGHT",
            session=session,
            sequence=10,
            received=pd.Timestamp("2026-04-07 22:00", tz=UTC),
            open=pd.Timestamp("2026-04-07 21:00", tz=UTC),
            close=pd.Timestamp("2026-04-07 23:30", tz=UTC),
        ),
        CancellationNotice(
            exchange="NIGHT",
            session=session,
            sequence=12,
            received=pd.Timestamp("2026-04-08 00:05", tz=UTC),
            cancels=99,
        ),
    ]
    ledger = NoticeLedger(night, notices)
    result = ledger.resolve(event(), "2026-04-08 00:06")
    assert result.notice_sequence == 10
    assert not result.is_open


def test_notice_without_break_replaces_base_lunch_break(day):
    session = pd.Timestamp("2026-04-08")
    notice = ArrangementNotice(
        exchange="DAY",
        session=session,
        sequence=20,
        received=pd.Timestamp("2026-04-08 08:00", tz=UTC),
        open=pd.Timestamp("2026-04-08 09:00", tz=UTC),
        close=pd.Timestamp("2026-04-08 17:00", tz=UTC),
    )
    ledger = NoticeLedger(day, [notice])
    lunch = pd.Timestamp("2026-04-08 12:30", tz=UTC)

    covered = ledger.resolve(lunch, "2026-04-08 09:00")
    assert covered.notice_sequence == 20
    assert covered.is_open

    uncovered = NoticeLedger(day).resolve(lunch, "2026-04-08 09:00")
    assert uncovered.notice_sequence is None
    assert not uncovered.is_open


def test_notice_can_appoint_new_break(day):
    session = pd.Timestamp("2026-04-08")
    notice = ArrangementNotice(
        exchange="DAY",
        session=session,
        sequence=20,
        received=pd.Timestamp("2026-04-08 08:00", tz=UTC),
        open=pd.Timestamp("2026-04-08 09:00", tz=UTC),
        break_start=pd.Timestamp("2026-04-08 11:00", tz=UTC),
        break_end=pd.Timestamp("2026-04-08 11:30", tz=UTC),
        close=pd.Timestamp("2026-04-08 17:00", tz=UTC),
    )
    ledger = NoticeLedger(day, [notice])
    result = ledger.arrangement_at(session, "2026-04-08 09:00")
    assert result.schedule.has_break
    assert not result.is_open_at("2026-04-08 11:15")
    assert result.is_open_at("2026-04-08 11:30")


def test_resolve_many_uses_one_resolution_per_session(night):
    ledger = NoticeLedger(night, notices_in_story_order())
    times = [
        "2026-04-07 23:40",
        "2026-04-07 23:45",
        "2026-04-07 23:50",
        "2026-04-08 00:10",
    ]
    results = ledger.resolve_many(times, "2026-04-08 00:06")
    assert [result.session for result in results] == [pd.Timestamp("2026-04-08")] * 4
    assert [result.is_open for result in results] == [False, False, False, False]
    assert all(result.notice_sequence == 10 for result in results)


def test_archive_recomputes_past_observation(night):
    ledger = NoticeLedger(night, notices_in_story_order())
    result = ledger.resolve(event(), "2026-04-08 00:06")
    archived = tuple(ledger.notices)
    rebuilt = NoticeLedger(night, archived)
    assert rebuilt.resolve(event(), "2026-04-08 00:06") == result


def test_resolve_infers_session_for_night_session(night):
    ledger = NoticeLedger(night)
    result = ledger.resolve("2026-04-07 23:45", "2026-04-07 21:40")
    assert result.session == pd.Timestamp("2026-04-08")
    assert result.is_open


def test_resolve_with_explicit_session_keeps_label_when_closed_by_notice(night):
    ledger = NoticeLedger(night, notices_in_story_order())
    result = ledger.resolve(
        event(),
        "2026-04-08 00:06",
        session="2026-04-08",
    )
    assert result.session == pd.Timestamp("2026-04-08")
    assert not result.is_open


def test_duplicate_sequence_with_different_payload_is_rejected(night):
    ledger = NoticeLedger(night)
    notice = notices_in_story_order()[0]
    ledger.add(notice)
    conflicting = ArrangementNotice(
        exchange="NIGHT",
        session=notice.session,
        sequence=notice.sequence,
        received=notice.received,
        open=notice.open,
        close=pd.Timestamp("2026-04-08 00:00", tz=UTC),
    )
    with pytest.raises(ValueError, match="different notice"):
        ledger.add(conflicting)


def test_duplicate_notice_keeps_earliest_receipt(night):
    ledger = NoticeLedger(night)
    notice = notices_in_story_order()[0]
    later = ArrangementNotice(
        exchange="NIGHT",
        session=notice.session,
        sequence=notice.sequence,
        received=pd.Timestamp("2026-04-07 22:10", tz=UTC),
        open=notice.open,
        close=notice.close,
    )
    ledger.add(later)
    ledger.add(notice)
    result = ledger.resolve(event(), "2026-04-07 22:05")
    assert result.notice_sequence == 10


def test_notice_for_non_session_is_rejected(night):
    notice = ArrangementNotice(
        exchange="NIGHT",
        session=pd.Timestamp("2026-04-04"),
        sequence=1,
        received=pd.Timestamp("2026-04-01", tz=UTC),
        open=pd.Timestamp("2026-04-04 09:00", tz=UTC),
        close=pd.Timestamp("2026-04-04 17:00", tz=UTC),
    )
    with pytest.raises(errors.NotSessionError):
        NoticeLedger(night, [notice])


def test_break_bounds_must_be_passed_together():
    with pytest.raises(ValueError, match="passed together"):
        SessionSchedule(
            open=pd.Timestamp("2026-04-08 09:00", tz=UTC),
            close=pd.Timestamp("2026-04-08 17:00", tz=UTC),
            break_start=pd.Timestamp("2026-04-08 12:00", tz=UTC),
        )


def test_schedule_is_open_left_inclusive_right_exclusive():
    schedule = SessionSchedule(
        open=pd.Timestamp("2026-04-07 21:00", tz=UTC),
        close=pd.Timestamp("2026-04-08 01:00", tz=UTC),
    )
    assert schedule.is_open_at(pd.Timestamp("2026-04-07 21:00", tz=UTC))
    assert schedule.is_open_at(pd.Timestamp("2026-04-08 00:59", tz=UTC))
    assert not schedule.is_open_at(pd.Timestamp("2026-04-08 01:00", tz=UTC))
    assert not schedule.is_open_at(pd.Timestamp("2026-04-07 20:59", tz=UTC))


def test_ledger_keeps_exchanges_apart(night, day):
    session = pd.Timestamp("2026-04-08")
    night_notice = ArrangementNotice(
        exchange="NIGHT",
        session=session,
        sequence=1,
        received=pd.Timestamp("2026-04-07 20:00", tz=UTC),
        open=pd.Timestamp("2026-04-07 21:00", tz=UTC),
        close=pd.Timestamp("2026-04-07 23:30", tz=UTC),
    )
    ledger = NoticeLedger({"NIGHT": night, "DAY": day}, [night_notice])
    night_result = ledger.arrangement_at(session, "2026-04-07 21:00", "NIGHT")
    day_result = ledger.arrangement_at(session, "2026-04-07 21:00", "DAY")
    assert night_result.notice_sequence == 1
    assert day_result.notice_sequence is None
    with pytest.raises(ValueError, match="must be passed"):
        ledger.arrangement_at(session, "2026-04-07 21:00")


def test_notices_property_is_ordered_by_exchange_session_and_sequence(night, day):
    session = pd.Timestamp("2026-04-08")
    later = ArrangementNotice(
        exchange="NIGHT",
        session=session,
        sequence=12,
        received=pd.Timestamp("2026-04-07 22:00", tz=UTC),
        open=pd.Timestamp("2026-04-07 21:00", tz=UTC),
        close=pd.Timestamp("2026-04-08 00:30", tz=UTC),
    )
    earlier = ArrangementNotice(
        exchange="NIGHT",
        session=session,
        sequence=10,
        received=pd.Timestamp("2026-04-07 21:00", tz=UTC),
        open=pd.Timestamp("2026-04-07 21:00", tz=UTC),
        close=pd.Timestamp("2026-04-07 23:30", tz=UTC),
    )
    ledger = NoticeLedger({"NIGHT": night, "DAY": day}, [later, earlier])
    assert [notice.sequence for notice in ledger.notices] == [10, 12]


@pytest.mark.parametrize(
    "as_of",
    ["2026-04-07 21:40", "2026-04-07 22:15", "2026-04-08 00:06"],
)
def test_resolve_with_cutoffs_returns_one_result_per_cutoff(night, as_of):
    ledger = NoticeLedger(night, notices_in_story_order())
    results = ledger.resolve_with_cutoffs(event(), [as_of])
    assert len(results) == 1
    assert results[0].as_of == pd.Timestamp(as_of, tz=UTC)


def test_resolve_each_applies_its_own_cutoff(night):
    ledger = NoticeLedger(night, notices_in_story_order())
    results = ledger.resolve_each(
        [event(), event(), event()],
        ["2026-04-07 21:40", "2026-04-07 22:15", "2026-04-08 00:06"],
    )
    assert [result.notice_sequence for result in results] == [None, 12, 10]
    assert [result.is_open for result in results] == [True, True, False]


def test_resolve_each_rejects_mismatched_lengths(night):
    ledger = NoticeLedger(night)
    with pytest.raises(ValueError, match="same length"):
        ledger.resolve_each([event()], ["2026-04-07 21:40", "2026-04-07 22:15"])


def test_notices_for_filters_by_cutoff(night):
    ledger = NoticeLedger(night, notices_in_story_order())
    session = pd.Timestamp("2026-04-08")
    assert [notice.sequence for notice in ledger.notices_for(session)] == [10, 12, 14]
    assert [
        notice.sequence for notice in ledger.notices_for(session, "2026-04-07 22:15")
    ] == [
        10,
        12,
    ]
    assert [
        notice.sequence for notice in ledger.notices_for(session, "2026-04-07 21:40")
    ] == []


def test_effective_arrangement_reports_replaced_notice(night):
    ledger = NoticeLedger(night, notices_in_story_order())
    session = pd.Timestamp("2026-04-08")
    arrangement = ledger.arrangement_at(session, "2026-04-08 00:06")
    assert arrangement.notice_sequence == 10
    assert arrangement.replaced_notice is not None
    assert arrangement.replaced_notice.sequence == 12
    assert arrangement.base_schedule is not None
    assert arrangement.base_schedule.close == pd.Timestamp("2026-04-08 01:00", tz=UTC)


def test_arrangements_for_resolves_each_session(night):
    ledger = NoticeLedger(night, notices_in_story_order())
    sessions = [pd.Timestamp("2026-04-07"), pd.Timestamp("2026-04-08")]
    arrangements = ledger.arrangements_for(sessions, "2026-04-08 00:06")
    assert [item.session for item in arrangements] == sessions
    assert arrangements[0].source == "base"


def test_amending_copies_fields_from_base():
    base = SessionSchedule(
        open=pd.Timestamp("2026-04-07 21:00", tz=UTC),
        close=pd.Timestamp("2026-04-08 01:00", tz=UTC),
    )
    notice = ArrangementNotice(
        exchange="NIGHT",
        session="2026-04-08",
        sequence=10,
        received="2026-04-07 21:00",
        open=base.open,
        close=base.close,
    )
    amended = notice.amending(base, close_time="2026-04-07 23:30")
    assert amended.sequence == 10
    assert amended.received == pd.Timestamp("2026-04-07 21:00", tz=UTC)
    assert amended.close == pd.Timestamp("2026-04-07 23:30", tz=UTC)


def test_notice_with_nat_break_fields_appoints_no_break():
    notice = ArrangementNotice(
        exchange="DAY",
        session="2026-04-08",
        sequence=1,
        received="2026-04-08 08:00",
        open="2026-04-08 09:00",
        close="2026-04-08 17:00",
        break_start=pd.NaT,
        break_end=pd.NaT,
    )
    assert notice.break_start is None
    assert notice.break_end is None

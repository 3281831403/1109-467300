"""Temporary session arrangements received as exchange notices.

A market data warehouse can hold a base exchange calendar and a stream of
exchange notices that amend individual sessions. The notices may arrive in
an order other than the order in which the exchange published them. This
module archives the notices and resolves the arrangement that was in force
at an event time for a given receipt cutoff.

The resolution is deterministic: it is recomputed from the receipt archive
rather than from any mutable state, so the same query always returns the
same answer for the same archive and cutoff.

Notes
-----
Timestamps are interpreted as UTC. A timezone-naive timestamp is treated
as already being in UTC.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Literal

import pandas as pd

from .calendar_helpers import (
    UTC,
    Date,
    Minute,
    Session,
    parse_date,
    parse_session,
)
from .exchange_calendar import ExchangeCalendar

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence


def _to_utc(value: Date | Minute, param_name: str) -> pd.Timestamp:
    """Parse a timestamp and return it with UTC timezone."""
    try:
        ts = pd.Timestamp(value)
    except (TypeError, ValueError) as error:
        raise ValueError(
            f"`{param_name}` must be interpretable as a timestamp although"
            f" received {value!r}."
        ) from error
    if pd.isna(ts):
        raise ValueError(
            f"`{param_name}` must be a valid timestamp although received {value!r}."
        )
    if ts.tz is None:
        return ts.tz_localize(UTC)
    return ts.tz_convert(UTC)


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


@dataclass(frozen=True)
class SessionSchedule:
    """Complete timing arrangement for a single session.

    A session is open over the intervals ``[open, break_start)`` and
    ``[break_end, close)``. Each interval includes its left bound and
    excludes its right bound. If the session has no break, the session
    is open over ``[open, close)``.

    Parameters
    ----------
    open
        Session open time.

    close
        Session close time.

    break_start : optional
        Start of the intraday break, if the session has a break.

    break_end : optional
        End of the intraday break, if the session has a break.
    """

    open: pd.Timestamp
    close: pd.Timestamp
    break_start: pd.Timestamp | None = None
    break_end: pd.Timestamp | None = None

    def __post_init__(self) -> None:
        open_ = _to_utc(self.open, "open")
        close_ = _to_utc(self.close, "close")
        if self.break_start is None and self.break_end is None:
            break_start_ = None
            break_end_ = None
        elif self.break_start is not None and self.break_end is not None:
            break_start_ = _to_utc(self.break_start, "break_start")
            break_end_ = _to_utc(self.break_end, "break_end")
        else:
            raise ValueError(
                "`break_start` and `break_end` must be passed together or not at all."
            )

        if not open_ < close_:
            raise ValueError(
                f"`open` must be earlier than `close` although open parsed as"
                f" '{open_}' and close as '{close_}'."
            )
        if break_start_ is not None:
            if TYPE_CHECKING:
                assert break_end_ is not None
            if not open_ <= break_start_ < break_end_ <= close_:
                raise ValueError(
                    "Break bounds must satisfy open <= break_start < break_end"
                    f" <= close although received open '{open_}', break_start"
                    f" '{break_start_}', break_end '{break_end_}' and close"
                    f" '{close_}'."
                )
        object.__setattr__(self, "open", open_)
        object.__setattr__(self, "close", close_)
        object.__setattr__(self, "break_start", break_start_)
        object.__setattr__(self, "break_end", break_end_)

    def is_open_at(self, timestamp: Minute) -> bool:
        """Query if the session is open at a given timestamp.

        Parameters
        ----------
        timestamp
            Timestamp to query. A timezone-naive timestamp is treated as
            UTC.

        Returns
        -------
        bool
            True if the session is open at `timestamp`.
        """
        ts = _to_utc(timestamp, "timestamp")
        if not self.open <= ts < self.close:
            return False
        if self.break_start is not None:
            if TYPE_CHECKING:
                assert self.break_end is not None
            if self.break_start <= ts < self.break_end:
                return False
        return True

    @property
    def has_break(self) -> bool:
        """Query if the session has an intraday break."""
        return self.break_start is not None


@dataclass(frozen=True)
class ArrangementNotice:
    """Notice that appoints a complete arrangement for one session.

    Parameters
    ----------
    exchange
        Name of the exchange, as registered with the base calendar.

    session
        Session label to which the arrangement applies.

    sequence
        Exchange publication sequence number. Notices for one exchange
        and one session are ordered by this number.

    received
        Time at which the notice was received by the warehouse.

    open
        Session open time appointed by the notice.

    close
        Session close time appointed by the notice.

    break_start : optional
        Start of the intraday break appointed by the notice.

    break_end : optional
        End of the intraday break appointed by the notice.
    """

    exchange: str
    session: pd.Timestamp
    sequence: int
    received: pd.Timestamp
    open: pd.Timestamp
    close: pd.Timestamp
    break_start: pd.Timestamp | None = None
    break_end: pd.Timestamp | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.exchange, str) or not self.exchange:
            raise ValueError("`exchange` must be a non-empty string.")
        if not _is_int(self.sequence) or self.sequence < 0:
            raise ValueError(
                f"`sequence` must be a non-negative integer although received"
                f" {self.sequence!r}."
            )
        session_ = parse_date(self.session, "session", raise_oob=False)
        received_ = _to_utc(self.received, "received")
        break_start_ = None if pd.isna(self.break_start) else self.break_start
        break_end_ = None if pd.isna(self.break_end) else self.break_end
        schedule = SessionSchedule(
            open=self.open,
            close=self.close,
            break_start=break_start_,
            break_end=break_end_,
        )
        object.__setattr__(self, "session", session_)
        object.__setattr__(self, "received", received_)
        object.__setattr__(self, "open", schedule.open)
        object.__setattr__(self, "close", schedule.close)
        object.__setattr__(self, "break_start", schedule.break_start)
        object.__setattr__(self, "break_end", schedule.break_end)

    @property
    def schedule(self) -> SessionSchedule:
        """Arrangement appointed by the notice."""
        return SessionSchedule(
            open=self.open,
            close=self.close,
            break_start=self.break_start,
            break_end=self.break_end,
        )

    def amending(
        self,
        base: SessionSchedule,
        close_time: Date | Minute | None = None,
        open_time: Date | Minute | None = None,
        break_start: Date | Minute | None = None,
        break_end: Date | Minute | None = None,
    ) -> ArrangementNotice:
        """Return a new notice that amends this notice's arrangement.

        Parameters
        ----------
        base
            Arrangement that supplies the fields not amended. A notice
            replaces the whole arrangement, so fields not named explicitly
            are taken from `base`.

        close_time : optional
            New session close time. Defaults to the value on `base`.

        open_time : optional
            New session open time. Defaults to the value on `base`.

        break_start : optional
            New break start time. Pass `pd.NaT` to appoint no break.
            Defaults to the value on `base`.

        break_end : optional
            New break end time. Pass `pd.NaT` to appoint no break.
            Defaults to the value on `base`.

        Returns
        -------
        ArrangementNotice
            New notice with the same exchange, session and receipt time
            as this notice and with the amended arrangement.
        """
        return replace(
            self,
            open=base.open if open_time is None else open_time,
            close=base.close if close_time is None else close_time,
            break_start=base.break_start if break_start is None else break_start,
            break_end=base.break_end if break_end is None else break_end,
        )


@dataclass(frozen=True)
class CancellationNotice:
    """Notice that cancels one appointed arrangement.

    Parameters
    ----------
    exchange
        Name of the exchange, as registered with the base calendar.

    session
        Session label of the cancelled arrangement.

    sequence
        Exchange publication sequence number of the cancellation.

    received
        Time at which the notice was received by the warehouse.

    cancels
        Sequence number of the arrangement that the notice cancels.
    """

    exchange: str
    session: pd.Timestamp
    sequence: int
    received: pd.Timestamp
    cancels: int

    def __post_init__(self) -> None:
        if not isinstance(self.exchange, str) or not self.exchange:
            raise ValueError("`exchange` must be a non-empty string.")
        for name, value in (
            ("sequence", self.sequence),
            ("cancels", self.cancels),
        ):
            if not _is_int(value) or value < 0:
                raise ValueError(
                    f"`{name}` must be a non-negative integer although received"
                    f" {value!r}."
                )
        session_ = parse_date(self.session, "session", raise_oob=False)
        received_ = _to_utc(self.received, "received")
        object.__setattr__(self, "session", session_)
        object.__setattr__(self, "received", received_)


Notice = ArrangementNotice | CancellationNotice


@dataclass(frozen=True)
class EffectiveArrangement:
    """Arrangement in force for one session at a receipt cutoff.

    Parameters
    ----------
    exchange
        Name of the exchange.

    session
        Session label to which the arrangement applies.

    as_of
        Receipt cutoff. Only notices received at or before this time are
        admitted.

    schedule
        Complete timing arrangement in force.

    notice : optional
        Arrangement notice in force. None if the base calendar's
        arrangement applies.

    suppressed : optional
        Cancellation notices that suppressed a later arrangement and
        thereby contributed to the resolution.

    admitted : optional
        Notices received at or before `as_of` for this exchange and
        session.

    base_schedule : optional
        Arrangement of the base calendar for this session. The ledger
        retains it as evidence even if a notice is in force.
    """

    exchange: str
    session: pd.Timestamp
    as_of: pd.Timestamp
    schedule: SessionSchedule
    notice: ArrangementNotice | None = None
    suppressed: tuple[CancellationNotice, ...] = ()
    admitted: tuple[Notice, ...] = ()
    base_schedule: SessionSchedule | None = None

    @property
    def source(self) -> Literal["base", "notice"]:
        """Source of the arrangement, either "base" or "notice"."""
        return "base" if self.notice is None else "notice"

    @property
    def sequence(self) -> int | None:
        """Publication sequence, or None if the base arrangement applies."""
        return None if self.notice is None else self.notice.sequence

    @property
    def notice_sequence(self) -> int | None:
        """Publication sequence of the adopted notice."""
        return self.sequence

    @property
    def open(self) -> pd.Timestamp:
        """Session open time in force."""
        return self.schedule.open

    @property
    def close(self) -> pd.Timestamp:
        """Session close time in force."""
        return self.schedule.close

    @property
    def break_start(self) -> pd.Timestamp | None:
        """Break start time in force, or None if the session has no break."""
        return self.schedule.break_start

    @property
    def break_end(self) -> pd.Timestamp | None:
        """Break end time in force, or None if the session has no break."""
        return self.schedule.break_end

    @property
    def has_break(self) -> bool:
        """Query if the arrangement in force includes a break."""
        return self.schedule.has_break

    def is_open_at(self, timestamp: Minute) -> bool:
        """Query if the resolved session is open at a given timestamp."""
        return self.schedule.is_open_at(timestamp)

    @property
    def replaced_notice(self) -> ArrangementNotice | None:
        """Highest admitted arrangement notice that the adopted one replaces.

        None if no admitted arrangement notice has a higher sequence than
        the adopted notice. Also None if the base arrangement applies.
        """
        if self.notice is None:
            return None
        candidates = [
            notice
            for notice in self.admitted
            if isinstance(notice, ArrangementNotice)
            and notice.sequence > self.notice.sequence
        ]
        return max(candidates, key=lambda notice: notice.sequence, default=None)


@dataclass(frozen=True)
class Resolution:
    """Query result for one event time and one receipt cutoff.

    Parameters
    ----------
    event_time
        Time at which the market event occurred.

    as_of
        Receipt cutoff supplied to the query.

    exchange
        Name of the exchange.

    session
        Session label to which `event_time` belongs.

    is_open
        True if the resolved arrangement considers the session open at
        `event_time`.

    arrangement
        Complete effective arrangement and the evidence supporting it.
    """

    event_time: pd.Timestamp
    as_of: pd.Timestamp
    exchange: str
    session: pd.Timestamp
    is_open: bool
    arrangement: EffectiveArrangement

    @property
    def source(self) -> Literal["base", "notice"]:
        """Source of the arrangement, either "base" or "notice"."""
        return self.arrangement.source

    @property
    def notice_sequence(self) -> int | None:
        """Sequence of the adopted notice, or None for the base."""
        return self.arrangement.sequence

    @property
    def schedule(self) -> SessionSchedule:
        """Complete timing arrangement that was in force."""
        return self.arrangement.schedule

    @property
    def suppressed(self) -> tuple[CancellationNotice, ...]:
        """Cancellation notices that contributed to the resolution."""
        return self.arrangement.suppressed

    @property
    def session_label(self) -> pd.Timestamp:
        """Session label to which `event_time` belongs."""
        return self.session

    @property
    def evidence(self) -> EffectiveArrangement:
        """Complete arrangement and the evidence supporting it."""
        return self.arrangement

    @property
    def open(self) -> pd.Timestamp:
        """Session open time that was in force."""
        return self.arrangement.open

    @property
    def close(self) -> pd.Timestamp:
        """Session close time that was in force."""
        return self.arrangement.close


class NoticeLedger:
    """Archive of temporary arrangements and resolver of their effects.

    The ledger holds one or more base calendars. Each notice is keyed by
    exchange and session label. A resolution admits only notices received
    at or before the supplied cutoff. Among admitted arrangement notices,
    the one with the highest sequence is in force, unless a received
    cancellation names that sequence. If a cancellation suppresses the
    highest admitted arrangement, the next highest arrangement that no
    cancellation names is in force. If no admitted arrangement survives,
    the base calendar's arrangement is in force.

    Cancellations are archived independently of their targets. A
    cancellation therefore takes effect even if the notice it names
    arrives after the cancellation.

    Parameters
    ----------
    calendars
        Base calendar, or mapping of exchange names to base calendars.
        A notice's exchange must be a key of this mapping. If a single
        calendar is passed, its name is the only exchange in the ledger.
    """

    def __init__(
        self,
        calendars: ExchangeCalendar | Mapping[str, ExchangeCalendar],
        notices: Iterable[Notice] | None = None,
    ):
        if isinstance(calendars, ExchangeCalendar):
            calendars_ = {calendars.name: calendars}
        else:
            calendars_ = dict(calendars)
        if not calendars_:
            raise ValueError("`calendars` must define at least one calendar.")
        self._calendars = calendars_
        self._default_exchange = (
            next(iter(calendars_)) if len(calendars_) == 1 else None
        )
        # (exchange, session nanos) -> {sequence: notice}
        self._notices: dict[tuple[str, int], dict[int, Notice]] = {}
        self._cache: dict[tuple[str, int, int], EffectiveArrangement] = {}
        if notices is not None:
            self.add_many(notices)

    @property
    def exchanges(self) -> tuple[str, ...]:
        """Names of the base calendars held by the ledger."""
        return tuple(self._calendars)

    @property
    def notices(self) -> tuple[Notice, ...]:
        """All archived notices in publication order per session."""
        ordered: list[Notice] = []
        for (_exchange, _), record in sorted(self._notices.items()):
            ordered.extend(record[seq] for seq in sorted(record))
        return tuple(ordered)

    def __len__(self) -> int:
        return sum(len(record) for record in self._notices.values())

    def add(self, notice: Notice) -> None:
        """Archive a notice.

        Adding a notice with an existing sequence and the same payload
        keeps the earlier receipt time. Adding a notice with an existing
        sequence and a different payload raises ValueError.

        Parameters
        ----------
        notice
            Arrangement or cancellation notice to archive.

        Raises
        ------
        ValueError
            If `notice` has the same sequence as an archived notice of
            the same exchange and session although the two notices have
            different content.
        """
        calendar = self._calendar(notice.exchange)
        session_ = parse_session(calendar, notice.session, "session")
        key = (notice.exchange, session_.value)
        record = self._notices.setdefault(key, {})
        existing = record.get(notice.sequence)
        if existing is not None:
            if not self._same_payload(existing, notice):
                raise ValueError(
                    f"A different notice is already archived for exchange"
                    f" '{notice.exchange}', session '{session_}' and sequence"
                    f" {notice.sequence}."
                )
            if notice.received < existing.received:
                record[notice.sequence] = notice
                self._cache.clear()
            return
        record[notice.sequence] = notice
        self._cache.clear()

    def add_many(self, notices: Iterable[Notice]) -> None:
        """Archive each notice in an iterable.

        The order of the iterable does not affect the result of a query.
        """
        for notice in notices:
            self.add(notice)

    def arrangement_at(
        self,
        session: Session,
        as_of: Date | Minute,
        exchange: str | None = None,
    ) -> EffectiveArrangement:
        """Resolve the arrangement in force for a session.

        Parameters
        ----------
        session
            Session label for which to resolve the arrangement.

        as_of
            Receipt cutoff. Only notices received at or before this time
            are admitted.

        exchange
            Exchange name. May be omitted if the ledger holds one
            calendar.

        Returns
        -------
        EffectiveArrangement
            Arrangement in force and the evidence supporting it.
        """
        exchange_ = self._exchange(exchange)
        calendar = self._calendar(exchange_)
        session_ = parse_session(calendar, session, "session")
        as_of_ = _to_utc(as_of, "as_of")
        cache_key = (exchange_, session_.value, as_of_.value)
        cached = self._cache.get(cache_key)
        if cached is not None:
            return cached

        record = self._notices.get((exchange_, session_.value), {})
        admitted = [notice for notice in record.values() if notice.received <= as_of_]
        arrangements = {
            notice.sequence: notice
            for notice in admitted
            if isinstance(notice, ArrangementNotice)
        }
        cancellations = tuple(
            notice for notice in admitted if isinstance(notice, CancellationNotice)
        )
        cancelled_sequences = {notice.cancels for notice in cancellations}
        surviving = [seq for seq in arrangements if seq not in cancelled_sequences]
        if surviving:
            sequence = max(surviving)
            notice_ = arrangements[sequence]
            schedule = notice_.schedule
            suppressed = tuple(
                cancellation
                for cancellation in cancellations
                if cancellation.cancels in arrangements
                and cancellation.cancels > sequence
            )
        else:
            sequence = None
            notice_ = None
            schedule = self._base_schedule(calendar, session_)
            suppressed = tuple(
                cancellation
                for cancellation in cancellations
                if cancellation.cancels in arrangements
            )

        result = EffectiveArrangement(
            exchange=exchange_,
            session=session_,
            as_of=as_of_,
            schedule=schedule,
            notice=notice_,
            suppressed=suppressed,
            admitted=tuple(sorted(admitted, key=lambda item: item.sequence)),
            base_schedule=self._base_schedule(calendar, session_),
        )
        self._cache[cache_key] = result
        return result

    def notices_for(
        self,
        session: Session,
        as_of: Date | Minute | None = None,
        exchange: str | None = None,
    ) -> tuple[Notice, ...]:
        """Return archived notices for a session.

        Parameters
        ----------
        session
            Session label for which to return notices.

        as_of : optional
            Receipt cutoff. If passed, only notices received at or before
            this time are returned. If omitted, all archived notices are
            returned.

        exchange
            Exchange name. May be omitted if the ledger holds one
            calendar.

        Returns
        -------
        tuple of Notice
            Notices ordered by publication sequence.
        """
        exchange_ = self._exchange(exchange)
        calendar = self._calendar(exchange_)
        session_ = parse_session(calendar, session, "session")
        record = self._notices.get((exchange_, session_.value), {})
        notices = tuple(record[sequence] for sequence in sorted(record))
        if as_of is None:
            return notices
        cutoff = _to_utc(as_of, "as_of")
        return tuple(notice for notice in notices if notice.received <= cutoff)

    def arrangements_for(
        self,
        sessions: Sequence[Session],
        as_of: Date | Minute,
        exchange: str | None = None,
    ) -> list[EffectiveArrangement]:
        """Resolve the arrangement in force for several sessions.

        Resolving by session avoids rebuilding the calendar for each
        receipt cutoff and shares one cached resolution across event
        times that belong to the same session.

        Parameters
        ----------
        sessions
            Session labels for which to resolve arrangements.

        as_of
            Receipt cutoff. Only notices received at or before this time
            are admitted.

        exchange
            Exchange name. May be omitted if the ledger holds one
            calendar.

        Returns
        -------
        list of EffectiveArrangement
            One arrangement for each session, in the input order.
        """
        return [self.arrangement_at(session, as_of, exchange) for session in sessions]

    def resolve(
        self,
        event_time: Minute,
        as_of: Date | Minute,
        exchange: str | None = None,
        session: Session | None = None,
    ) -> Resolution:
        """Resolve the arrangement that applied to an event time.

        Parameters
        ----------
        event_time
            Time at which the market event occurred.

        as_of
            Receipt cutoff. Only notices received at or before this time
            are admitted.

        exchange
            Exchange name. May be omitted if the ledger holds one
            calendar.

        session
            Session label to which `event_time` belongs. If omitted, the
            session is inferred from the base calendar and the effective
            arrangements.

        Returns
        -------
        Resolution
            Session label, open status and adopted arrangement with its
            supporting evidence.
        """
        exchange_ = self._exchange(exchange)
        calendar = self._calendar(exchange_)
        event_time_ = _to_utc(event_time, "event_time")
        as_of_ = _to_utc(as_of, "as_of")
        if session is None:
            session_ = self._session_for_event(calendar, event_time_, as_of_, exchange_)
        else:
            session_ = parse_session(calendar, session, "session")
        arrangement = self.arrangement_at(session_, as_of_, exchange_)
        return Resolution(
            event_time=event_time_,
            as_of=as_of_,
            exchange=exchange_,
            session=session_,
            is_open=arrangement.is_open_at(event_time_),
            arrangement=arrangement,
        )

    def resolve_many(
        self,
        event_times: Sequence[Minute],
        as_of: Date | Minute,
        exchange: str | None = None,
    ) -> list[Resolution]:
        """Resolve several event times against one receipt cutoff.

        Event times that belong to the same session share one resolution
        of that session's arrangement.

        Parameters
        ----------
        event_times
            Times at which market events occurred.

        as_of
            Receipt cutoff. Only notices received at or before this time
            are admitted.

        exchange
            Exchange name. May be omitted if the ledger holds one
            calendar.

        Returns
        -------
        list of Resolution
            One result for each event time, in the input order.
        """
        exchange_ = self._exchange(exchange)
        calendar = self._calendar(exchange_)
        as_of_ = _to_utc(as_of, "as_of")
        times = [_to_utc(value, "event_time") for value in event_times]
        results: list[Resolution] = []
        for event_time_ in times:
            session_ = self._session_for_event(calendar, event_time_, as_of_, exchange_)
            arrangement = self.arrangement_at(session_, as_of_, exchange_)
            results.append(
                Resolution(
                    event_time=event_time_,
                    as_of=as_of_,
                    exchange=exchange_,
                    session=session_,
                    is_open=arrangement.is_open_at(event_time_),
                    arrangement=arrangement,
                )
            )
        return results

    def resolve_with_cutoffs(
        self,
        event_time: Minute,
        as_ofs: Sequence[Date | Minute],
        exchange: str | None = None,
        session: Session | None = None,
    ) -> list[Resolution]:
        """Resolve one event time against several receipt cutoffs.

        Parameters
        ----------
        event_time
            Time at which the market event occurred.

        as_ofs
            Receipt cutoffs. The result for a cutoff admits only notices
            received at or before that cutoff.

        exchange
            Exchange name. May be omitted if the ledger holds one
            calendar.

        session
            Session label to which `event_time` belongs. If omitted, the
            session is inferred from the base calendar and the effective
            arrangements.

        Returns
        -------
        list of Resolution
            One result for each cutoff, in the input order.
        """
        return [
            self.resolve(event_time, as_of, exchange=exchange, session=session)
            for as_of in as_ofs
        ]

    def resolve_each(
        self,
        event_times: Sequence[Minute],
        as_ofs: Sequence[Date | Minute],
        exchange: str | None = None,
        session: Session | None = None,
    ) -> list[Resolution]:
        """Resolve several event times, each against its own cutoff.

        Parameters
        ----------
        event_times
            Times at which market events occurred.

        as_ofs
            Receipt cutoff for each event time, in the same order.

        exchange
            Exchange name. May be omitted if the ledger holds one
            calendar.

        session
            Session label to which every event time belongs. If omitted,
            each session is inferred.

        Returns
        -------
        list of Resolution
            One result for each event time, in the input order.

        Raises
        ------
        ValueError
            If `as_ofs` has a different length to `event_times`.
        """
        if len(as_ofs) != len(event_times):
            raise ValueError(
                "`as_ofs` must have the same length as `event_times` although"
                f" received {len(as_ofs)} cutoffs for {len(event_times)}"
                " event times."
            )
        return [
            self.resolve(event_time, as_of, exchange=exchange, session=session)
            for event_time, as_of in zip(event_times, as_ofs, strict=True)
        ]

    def _exchange(self, exchange: str | None) -> str:
        if exchange is None:
            if self._default_exchange is None:
                raise ValueError(
                    "`exchange` must be passed if the ledger holds more than"
                    " one calendar."
                )
            return self._default_exchange
        if exchange not in self._calendars:
            raise ValueError(
                f"Exchange '{exchange}' is not held by the ledger. Available"
                f" exchanges are {self.exchanges}."
            )
        return exchange

    def _calendar(self, exchange: str) -> ExchangeCalendar:
        try:
            return self._calendars[exchange]
        except KeyError as error:
            raise ValueError(
                f"Exchange '{exchange}' is not held by the ledger. Available"
                f" exchanges are {self.exchanges}."
            ) from error

    @staticmethod
    def _same_payload(left: Notice, right: Notice) -> bool:
        if type(left) is not type(right):
            return False
        return replace(left, received=right.received) == right

    @staticmethod
    def _base_schedule(
        calendar: ExchangeCalendar, session: pd.Timestamp
    ) -> SessionSchedule:
        row = calendar.schedule.loc[session]
        break_start = None if pd.isna(row["break_start"]) else row["break_start"]
        break_end = None if pd.isna(row["break_end"]) else row["break_end"]
        return SessionSchedule(
            open=row["open"],
            close=row["close"],
            break_start=break_start,
            break_end=break_end,
        )

    def _session_for_event(
        self,
        calendar: ExchangeCalendar,
        event_time: pd.Timestamp,
        as_of: pd.Timestamp,
        exchange: str,
    ) -> pd.Timestamp:
        """Find the session to which an event time belongs."""
        sessions = calendar.sessions
        local_date = event_time.tz_convert(calendar.tz).tz_localize(None).normalize()
        position = int(sessions.searchsorted(local_date, side="left"))
        start = max(0, position - 2)
        stop = min(len(sessions), position + 3)
        containing = []
        for session_ in sessions[start:stop]:
            arrangement = self.arrangement_at(session_, as_of, exchange)
            if arrangement.schedule.open <= event_time < arrangement.schedule.close:
                containing.append(session_)
        if containing:
            return containing[-1]

        if event_time < calendar.first_minute:
            return calendar.first_session
        if event_time > calendar.last_minute:
            raise ValueError(
                f"`event_time` '{event_time}' is later than the calendar's"
                f" last minute '{calendar.last_minute}'."
            )
        return calendar.minute_to_session(event_time, direction="next", _parse=False)

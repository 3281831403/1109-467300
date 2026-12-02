#  holidays
#  --------
#  A fast, efficient Python library for generating country, province and state
#  specific sets of holidays on the fly. It aims to make determining whether a
#  specific date is a holiday as fast and flexible as possible.
#
#  Authors: Vacanza Team and individual contributors (see CONTRIBUTORS file)
#           dr-prodigy <dr.prodigy.github@gmail.com> (c) 2017-2023
#           ryanss <ryanssdev@icloud.com> (c) 2014-2017
#  Website: https://github.com/vacanza/holidays
#  License: MIT (see LICENSE file)

from __future__ import annotations

import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from functools import cached_property
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import quote, unquote

from holidays.calendars.gregorian import _timedelta
from holidays.version import __version__

if TYPE_CHECKING:
    from collections.abc import Iterable

    from holidays.holiday_base import HolidayBase

# iCal-specific constants
CONTENT_LINE_MAX_LENGTH = 75
CONTENT_LINE_DELIMITER = "\r\n"
CONTENT_LINE_DELIMITER_WRAP = f"{CONTENT_LINE_DELIMITER} "
UID_DOMAIN = "holidays.vacanza.dev"
UID_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_DNS, UID_DOMAIN)

# Incremental publishing extension properties. They are used to carry the stable
# announcement ownership across exports so a previous `.ics` file can be fed back
# into the next incremental run.
ANNOUNCEMENT_PROPERTY = "X-HOLIDAYS-ANNOUNCEMENT"
ORDINAL_PROPERTY = "X-HOLIDAYS-ORDINAL"
REGION_PROPERTY = "X-HOLIDAYS-REGION"


def _as_date(value: date | datetime | str) -> date:
    """Convert a supported date representation to a plain date."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return datetime.strptime(value[:10].replace("-", ""), "%Y%m%d").date()


def _unfold(content: str) -> str:
    """Unfold RFC 5545 content lines."""
    return content.replace(f"{CONTENT_LINE_DELIMITER} ", "").replace("\n ", "").replace("\r ", "")


def _unescape_text(value: str) -> str:
    """Reverse the escaping performed by `_escape_text`."""
    result = []
    i = 0
    while i < len(value):
        char = value[i]
        if char == "\\" and i + 1 < len(value):
            i += 1
            char = value[i]
            result.append("\n" if char == "n" else char)
        else:
            result.append(char)
        i += 1
    return "".join(result)


def _line_parts(line: str) -> tuple[str, str]:
    """Split an unfolded content line into its (parameterized) name and value."""
    separator = line.find(":")
    if separator == -1:
        return line.strip(), ""
    name = line[:separator].split(";", 1)[0].strip()
    return name, line[separator + 1 :]


@dataclass(frozen=True)
class Announcement:
    """A closure announcement ("公告").

    The announcement number is the stable identity of the closure. It must not
    change when the display text is translated, renamed, or the closure is
    rescheduled; doing so would create a new calendar event instead of updating
    the existing one.

    Announcements may be supplied per day (the same `number` repeated for each
    closure date) or as one item with several `dates`. Entries with the same
    number and region are coalesced; their names must match.

    Attributes:
        number:
            Stable announcement number.

        name:
            Current display text (holiday/closure name).

        dates:
            A single date or a sequence of dates covered by the announcement.
            Consecutive dates with the same name are published as one event.

        region:
            Optional subscription scope, e.g. a warehouse or trading area.
            Announcements with identical dates and names but different regions
            remain separate events and receive different UIDs.

        order:
            Position of the announcement in the publisher's input order. It
            breaks ties when several announcements start on the same earliest
            date. Defaults to the item's position in the input sequence.
    """

    number: int | str
    name: str
    dates: date | Iterable[date]
    region: str | None = None
    order: int | None = None

    def __post_init__(self) -> None:
        dates = self.dates
        if isinstance(dates, (date, datetime)):
            dates = (dates,)
        normalized = tuple(sorted({_as_date(dt) for dt in dates}))
        if not normalized:
            raise ValueError("An announcement must cover at least one date.")
        object.__setattr__(self, "dates", normalized)


@dataclass(frozen=True)
class PublishedEvent:
    """A previously published `VEVENT`, used as the base version for updates.

    Instances can be built by hand or read back from an existing incremental
    `.ics` file with [`parse_published_events`][holidays.ical.parse_published_events].

    Attributes:
        uid:
            The event UID that was already delivered.

        start:
            Event start date.

        sequence:
            The `SEQUENCE` value that was already delivered.

        duration_days:
            Number of days covered by the event.

        summary:
            The display text that was already delivered.

        announcement:
            Announcement number that owns the event. When omitted, ownership is
            inferred from the event's dates against the current announcements.

        ordinal:
            Ordinal of the owning announcement run. Defaults to `0`.

        region:
            Subscription scope of the published event, if any.

        status:
            `CONFIRMED` or `CANCELLED`.
    """

    uid: str
    start: date
    sequence: int = 0
    duration_days: int = 1
    summary: str = ""
    announcement: int | str | None = None
    ordinal: int = 0
    region: str | None = None
    status: str = "CONFIRMED"

    def __post_init__(self) -> None:
        object.__setattr__(self, "start", _as_date(self.start))
        object.__setattr__(self, "status", str(self.status).upper())
        if self.duration_days < 1:
            raise ValueError("A published event must cover at least one day.")


@dataclass(frozen=True)
class _AnnouncementItem:
    """One announcement on one date."""

    number: str
    name: str
    dt: date
    region: str | None
    order: int


@dataclass
class _CurrentEvent:
    """A current event assembled from one or more announcements."""

    start: date
    duration_days: int
    name: str
    region: str | None
    owner: _AnnouncementItem
    ordinal: int
    uid: str = ""
    sequence: int = 0
    matched: PublishedEvent | None = None


def _group_events(items: list[_AnnouncementItem]) -> list[_CurrentEvent]:
    """Merge same-name announcements into contiguous events.

    Announcements may overlap or repeat the same date. The earliest
    announcement (ties broken by input order) owns each merged run, matching the
    legacy exporter's behavior of publishing a single event per name and run.
    """
    groups: dict[tuple[str | None, str], list[_AnnouncementItem]] = {}
    for item in items:
        groups.setdefault((item.region, item.name), []).append(item)

    events: list[_CurrentEvent] = []
    for (region, name), group_items in sorted(
        groups.items(), key=lambda entry: ((entry[0][0] or ""), entry[0][1])
    ):
        group_items.sort(key=lambda item: (item.dt, item.order, item.number))
        runs: list[tuple[date, date, list[_AnnouncementItem]]] = []
        run: list[_AnnouncementItem] = []
        run_dates: set[date] = set()
        run_start: date | None = None
        run_end: date | None = None

        def close_run() -> None:
            nonlocal run, run_dates, run_start, run_end
            if run and run_start is not None and run_end is not None:
                runs.append((run_start, run_end, run))
            run = []
            run_dates = set()
            run_start = None
            run_end = None

        for item in group_items:
            if item.dt in run_dates:
                # Same date announced twice; keep the earlier announcement as owner.
                run.append(item)
                continue

            if (
                run_end is not None
                and item.dt == _timedelta(run_end, 1)
                and item.dt.year == run_end.year
            ):
                run.append(item)
                run_dates.add(item.dt)
                run_end = item.dt
                continue

            close_run()
            run = [item]
            run_dates = {item.dt}
            run_start = item.dt
            run_end = item.dt

        close_run()

        # Ordinals follow the announcement's run order. Assigning them after all
        # runs are known keeps ordinals stable when an earlier run is removed.
        owner_counts: dict[tuple[str | None, str], int] = {}
        for run_start, run_end, members in runs:
            owner = min(members, key=lambda item: (item.dt, item.order, item.number))
            owner_key = (region, owner.number)
            ordinal = owner_counts.get(owner_key, 0)
            owner_counts[owner_key] = ordinal + 1
            events.append(
                _CurrentEvent(
                    start=run_start,
                    duration_days=(run_end - run_start).days + 1,
                    name=name,
                    region=region,
                    owner=owner,
                    ordinal=ordinal,
                )
            )

    return events


class ICalExporter:
    """Export holiday data in the iCalendar format.

    The generated content follows
    [RFC 5545](https://web.archive.org/web/20260815171151/https://datatracker.ietf.org/doc/html/rfc5545).
    """

    def __init__(
        self,
        instance: HolidayBase,
        show_language: bool = False,
        *,
        refresh_interval_weeks: int | None = None,
    ) -> None:
        """Initialize iCalendar exporter.

        Args:
            instance:
                [`HolidayBase`][holidays.holiday_base.HolidayBase] object
                containing holiday data.

            show_language:
                Determines whether to include the `;LANGUAGE=` attribute in the
                `SUMMARY` field. Defaults to `False`.

                If the [`HolidayBase`][holidays.holiday_base.HolidayBase] object
                has a `language` attribute, it will be used. Otherwise,
                `default_language` will be used if available.

                If neither attribute exists and `show_language=True`, an
                exception will be raised.

            refresh_interval_weeks:
                Suggested refresh interval in weeks for calendar clients
                subscribed to the published calendar. Emits the `REFRESH-INTERVAL`
                ([RFC 7986](https://web.archive.org/web/20260611035104/https://datatracker.ietf.org/doc/html/rfc7986))
                and `X-PUBLISHED-TTL` properties. Defaults to `None` (not emitted).
        """
        self.holidays = instance
        self.holidays_version = __version__
        self.ical_timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        self.show_language = show_language

        language = getattr(self.holidays, "language", None) or getattr(
            self.holidays, "default_language", None
        )
        self.language = (
            self._validate_language(language)
            if isinstance(language, str)
            and language in getattr(self.holidays, "supported_languages", [])
            else None
        )

        if self.show_language and self.language is None:
            raise ValueError("LANGUAGE cannot be included because the language code is missing.")

        if refresh_interval_weeks is not None and (
            type(refresh_interval_weeks) is not int or refresh_interval_weeks < 1
        ):
            raise ValueError(
                f"Invalid refresh interval: {refresh_interval_weeks}. Expected a positive integer."
            )
        self.refresh_interval_weeks = refresh_interval_weeks

    def _validate_language(self, language: str) -> str:
        """Validate the language code to ensure it complies with
        [RFC 5646](https://web.archive.org/web/20261001095044/https://datatracker.ietf.org/doc/html/rfc5646).

        In the current implementation, all languages must comply with
        either [ISO 639-1 or ISO 639-2](https://web.archive.org/web/20261003082739/https://www.loc.gov/standards/iso639-2/php/code_list.php)
        if specified (part of [RFC 5646](https://web.archive.org/web/20261001095044/https://datatracker.ietf.org/doc/html/rfc5646)).

        Args:
            language:
                The language code to validate.

        Returns:
            Validated language code.
        """
        # Remove whitespace (if any), transforms HolidaysBase default to RFC 5646 compliant
        # i.e. `en_US` to `en-US`.
        language = language.strip().replace("_", "-")

        # ISO 639-1 and ISO 639-2 patterns, in compliance with RFC 5646.
        iso639_pattern = re.compile(r"^[a-z]{2,3}(?:-[A-Z]{2})?$")

        if not iso639_pattern.fullmatch(language):
            raise ValueError(
                f"Invalid language tag: '{language}'. Expected format follows "
                "ISO 639-1 or ISO 639-2, e.g., 'en', 'en-US'. For more details, "
                "refer to: https://www.loc.gov/standards/iso639-2/php/code_list.php."
            )
        return language

    @cached_property
    def entity_name(self) -> str:
        """Human-readable name of the exported entity.

        Taken from the docstring of a class that defines `country` or `market`
        (e.g. `Belgium holidays.`), ignoring holiday group mixins. Falls back to
        the entity code(s) for combined or custom holiday objects.
        """
        for cls in type(self.holidays).__mro__:
            if not (getattr(cls, "country", None) or getattr(cls, "market", None)):
                continue
            if match := re.fullmatch(
                r"(.+) holidays\.", (cls.__doc__ or "").strip().split("\n")[0]
            ):
                # Drop ISO 3166-style articles, e.g. "United States of America (the)".
                return match.group(1).removesuffix(" (the)")

        codes = self.holidays._entity_code
        return ", ".join(codes) if isinstance(codes, list) else codes or ""

    @cached_property
    def calendar_name(self) -> str:
        """Calendar display name used for the `X-WR-CALNAME` property.

        Examples: `Thailand Public Holidays [th]`, `Israel School Holidays [he]`,
        `Belgium Public Holidays [en-US]`.
        """
        parts = [self.entity_name] if self.entity_name else []

        # Skip subdiv when it duplicates the entity code (e.g. MP, VI territories).
        if (subdiv := self.holidays.subdiv) and subdiv != self.holidays._entity_code:
            parts.append(f"({', '.join(subdiv) if isinstance(subdiv, list) else subdiv})")

        parts.append(
            ", ".join(
                category.replace("_", " ").title() for category in self.holidays._sorted_categories
            )
        )
        parts.append("Holidays")

        if self.language:
            parts.append(f"[{self.language}]")

        return " ".join(parts)

    @cached_property
    def _uid_prefix(self) -> str:
        """Entity-specific part of the event UID key."""
        codes = self.holidays._entity_code
        subdiv = self.holidays.subdiv
        return "|".join(
            (
                ",".join(codes) if isinstance(codes, list) else codes or "",
                ",".join(subdiv) if isinstance(subdiv, list) else subdiv or "",
                self.language or "",
                ",".join(sorted(self.holidays.categories)),
            )
        )

    def _generate_uid(self, dt: date, holiday_name: str, holiday_length: int) -> str:
        """Generate a deterministic event UID.

        The UID is a UUID5 of the entity, subdivision, language, categories, holiday
        name, start date and length, so it stays the same across runs and library
        versions. Calendar clients rely on this to update subscribed events in place.

        Args:
            dt:
                Holiday start date.

            holiday_name:
                Holiday name.

            holiday_length:
                Holiday length in days.

        Returns:
            The event UID.
        """
        key = f"{self._uid_prefix}|{holiday_name}|{dt.isoformat()}|{holiday_length}"
        return f"{uuid.uuid5(UID_NAMESPACE, key)}@{UID_DOMAIN}"

    def _generate_announcement_uid(
        self,
        announcement: int | str,
        region: str | None,
        ordinal: int = 0,
    ) -> str:
        """Generate a stable UID owned by an announcement.

        Unlike [`ICalExporter._generate_uid`][holidays.ical.ICalExporter._generate_uid],
        this identity does not depend on the display text, dates or event length,
        so translated or rescheduled announcements update the same event. The first
        event of an announcement keeps the plain announcement key; subsequent
        non-contiguous runs append their ordinal.

        Args:
            announcement:
                Announcement number.

            region:
                Subscription scope, if any.

            ordinal:
                Run ordinal, `0` for the first run.

        Returns:
            The event UID.
        """
        key = f"{self._uid_prefix}|{region or ''}|announcement:{announcement}"
        if ordinal:
            key = f"{key}|{ordinal}"
        return f"{uuid.uuid5(UID_NAMESPACE, key)}@{UID_DOMAIN}"

    def _escape_text(self, text: str) -> str:
        """Escape special characters in a `TEXT` value per RFC 5545.

        Args:
            text:
                The text to escape.

        Returns:
            The escaped text.
        """
        return text.replace("\\", "\\\\").replace(",", "\\,").replace(":", "\\:")

    def _fold_line(self, line: str) -> str:
        """Fold long lines according to RFC 5545.

        Content lines SHOULD NOT exceed 75 octets. If a line is too long,
        it must be split into multiple lines, with each continuation line
        starting with a space.

        Args:
            line:
                The content line to be folded.

        Returns:
            The folded content line.
        """
        if line.isascii():
            # Simple split for ASCII: every (CONTENT_LINE_MAX_LENGTH - 1) chars,
            # as first char of the next line is space
            if len(line) > CONTENT_LINE_MAX_LENGTH:
                return CONTENT_LINE_DELIMITER_WRAP.join(
                    line[i : i + CONTENT_LINE_MAX_LENGTH - 1]
                    for i in range(0, len(line), CONTENT_LINE_MAX_LENGTH - 1)
                )

        elif len(line.encode()) > CONTENT_LINE_MAX_LENGTH:
            # Handle non-ASCII text while respecting byte length
            parts = []
            part_start = 0
            part_len = 0
            for i, char in enumerate(line):
                char_byte_len = len(char.encode())
                part_len += char_byte_len

                if part_len > CONTENT_LINE_MAX_LENGTH:
                    parts.append(line[part_start:i])
                    part_start = i
                    part_len = char_byte_len + 1  # line start with space

            parts.append(line[part_start:])
            return CONTENT_LINE_DELIMITER_WRAP.join(parts)

        # Return as-is if it doesn't exceed the limit
        return line

    def _generate_event(
        self, dt: date, holiday_name: str, holiday_length: int = 1
    ) -> Iterable[str]:
        """Generate a single holiday event.

        Args:
            dt:
                Holiday date.

            holiday_name:
                Holiday name.

            holiday_length:
                Holiday length in days, default to 1.

        Returns:
            Iterable of iCalendar format event lines.
        """
        # SEMICOLON is used as a delimiter in HolidayBase (HOLIDAY_NAME_DELIMITER = "; "),
        # so a name with a semicolon gets split into two separate `VEVENT`s.
        language_tag = f";LANGUAGE={self.language}" if self.show_language else ""

        yield "BEGIN:VEVENT"
        yield f"DTSTAMP:{self.ical_timestamp}"
        yield f"UID:{self._generate_uid(dt, holiday_name, holiday_length)}"
        yield self._fold_line(f"SUMMARY{language_tag}:{self._escape_text(holiday_name)}")
        yield f"DTSTART;VALUE=DATE:{dt:%Y%m%d}"
        yield f"DURATION:P{holiday_length}D"
        if len(self.holidays.categories) == 1:
            yield f"CATEGORIES:{next(iter(self.holidays.categories)).upper()}"
        yield "END:VEVENT"

    def generate(self, return_bytes: bool = False) -> str | bytes:
        """Generate iCalendar data.

        Args:
            return_bytes:
                If `True`, return bytes instead of string.

        Returns:
            The complete iCalendar data
            (string or UTF-8 bytes depending on return_bytes).
        """
        lines = [
            "BEGIN:VCALENDAR",
            f"PRODID:-//Vacanza//Open World Holidays Framework v{self.holidays_version}//EN",
            "VERSION:2.0",
            "CALSCALE:GREGORIAN",
            self._fold_line(f"X-WR-CALNAME:{self._escape_text(self.calendar_name)}"),
        ]
        if self.refresh_interval_weeks:
            duration = f"P{self.refresh_interval_weeks}W"
            lines.append(f"REFRESH-INTERVAL;VALUE=DURATION:{duration}")
            lines.append(f"X-PUBLISHED-TTL:{duration}")

        # Merged continuous holiday with the same name and use `DURATION` instead.
        holiday_sequences: dict[str, list[date]] = {}
        for dt in sorted(self.holidays.keys()):
            for name in self.holidays.get_list(dt):
                holiday_sequences.setdefault(name, []).append(dt)

        events: list[tuple[date, str, int]] = []
        for name, dates in holiday_sequences.items():
            start_date = dates[0]
            days = 1
            for next_date in dates[1:]:
                if next_date == _timedelta(start_date, days) and next_date.year == start_date.year:
                    days += 1
                else:
                    events.append((start_date, name, days))
                    start_date = next_date
                    days = 1
            events.append((start_date, name, days))

        for event in sorted(events):
            lines.extend(self._generate_event(*event))

        lines.append("END:VCALENDAR")
        lines.append("")

        output = CONTENT_LINE_DELIMITER.join(lines)
        return output.encode() if return_bytes else output

    def _normalize_announcements(
        self, announcements: Iterable[Announcement]
    ) -> list[_AnnouncementItem]:
        """Validate announcements and flatten them into per-date items."""
        items: list[_AnnouncementItem] = []
        numbers: dict[tuple[str, str | None], tuple[int, str]] = {}
        for index, announcement in enumerate(announcements):
            if not isinstance(announcement, Announcement):
                raise TypeError(
                    "announcements must be an iterable of Announcement, "
                    f"got {type(announcement).__name__}."
                )
            number = str(announcement.number).strip()
            if not number:
                raise ValueError("Announcement number must not be empty.")
            if number.startswith("__"):
                raise ValueError("Announcement numbers starting with '__' are reserved.")

            # The same announcement may be supplied one date at a time. Repeated
            # entries are coalesced, but its first input position remains the tie-breaker.
            number_key = (number, announcement.region)
            if number_key in numbers:
                first_order, first_name = numbers[number_key]
                if first_name != announcement.name:
                    raise ValueError(
                        f"Announcement {announcement.number!r} has conflicting names: "
                        f"{first_name!r} vs {announcement.name!r}."
                    )
                order = first_order
            else:
                order = index if announcement.order is None else announcement.order
                numbers[number_key] = (order, announcement.name)

            items.extend(
                _AnnouncementItem(
                    number=number,
                    name=announcement.name,
                    dt=dt,
                    region=announcement.region,
                    order=order,
                )
                for dt in announcement.dates
            )
        return items

    @staticmethod
    def _published_events_from(
        published_events: str | bytes | Iterable[PublishedEvent] | None,
    ) -> list[PublishedEvent]:
        """Accept a previous `.ics` content or an iterable of published events.

        When the same UID occurs several times (for example, a full export and
        its later cancellation), the latest version - highest `SEQUENCE`, with
        cancellations winning ties - is used as the base.
        """
        if published_events is None:
            return []
        if isinstance(published_events, bytes):
            published_events = published_events.decode("utf-8")
        if isinstance(published_events, str):
            published_events = parse_published_events(published_events)

        by_uid: dict[str, PublishedEvent] = {}
        for event in published_events:
            previous = by_uid.get(event.uid)
            if previous is None or (event.sequence, event.status == "CANCELLED") > (
                previous.sequence,
                previous.status == "CANCELLED",
            ):
                by_uid[event.uid] = event
        return list(by_uid.values())

    def _event_matches(self, event: _CurrentEvent, published: PublishedEvent) -> bool:
        """Check whether a published event covers part of a current event."""
        return (
            event.region == published.region
            and published.start < _timedelta(event.start, event.duration_days)
            and event.start < _timedelta(published.start, published.duration_days)
        )

    def _assign_incremental_uids(
        self,
        events: list[_CurrentEvent],
        published_events: list[PublishedEvent],
    ) -> list[PublishedEvent]:
        """Match current events against the previous version.

        Ownership rules:

        * the original UID of a merged event stays with its owner - the
          announcement with the earliest date (ties broken by input order);
        * split-off announcements receive a new UID derived from their own
          announcement number;
        * any previous UID that is not reused is emitted as a cancellation,
          even if its dates are covered by another UID.

        Returns:
            Cancellation events for published coverage that is now stale.
        """
        # Index published events by announcement ownership when it is known. The
        # first run of an announcement owns the UID with ordinal 0.
        owned: dict[tuple[str | None, str], list[PublishedEvent]] = {}
        for published in published_events:
            if published.announcement is not None:
                owned.setdefault((published.region, str(published.announcement)), []).append(
                    published
                )

        used_uids: set[str] = set()

        # First pass: exact announcement ownership. Announcement numbers are
        # stable, so a previous event owned by an announcement is reused for the
        # current runs of that announcement. Prefer the closest run, then the
        # same ordinal, so removing an earlier run does not reassign its UID to
        # a later run of the same announcement.
        unresolved: list[_CurrentEvent] = []
        ordered_events = sorted(
            events, key=lambda event: (event.start, event.owner.order, event.ordinal)
        )
        for event in ordered_events:
            candidates = sorted(
                owned.get((event.region, event.owner.number), []),
                key=lambda item: (
                    abs((item.start - event.start).days),
                    abs(item.duration_days - event.duration_days),
                    item.ordinal != event.ordinal,
                    item.ordinal,
                    item.uid,
                ),
            )
            match = next((item for item in candidates if item.uid not in used_uids), None)
            if match is None:
                unresolved.append(event)
                continue
            event.uid = match.uid
            event.matched = match
            used_uids.add(match.uid)

        # Second pass: adopt a previous event without announcement metadata that
        # still overlaps the current run. Explicitly owned events are matched only
        # through their stable announcement identity above; recycling them here
        # would move an UID to an announcement it does not belong to.
        for event in unresolved:
            candidates = [
                item
                for item in published_events
                if item.announcement is None
                and item.uid not in used_uids
                and self._event_matches(event, item)
            ]
            if not candidates:
                continue
            # Prefer the event closest to the run's start, then by name and
            # length. Start proximity keeps the original UID with the earliest
            # announcement, matching the ownership rule.
            match = min(
                candidates,
                key=lambda item: (
                    abs((item.start - event.start).days),
                    abs(item.duration_days - event.duration_days),
                    item.summary != event.name,
                    item.uid,
                ),
            )
            event.uid = match.uid
            event.matched = match
            used_uids.add(match.uid)

        # Remaining current events are new.
        for event in unresolved:
            if event.uid:
                continue
            event.uid = self._generate_announcement_uid(
                event.owner.number, event.region, event.ordinal
            )
            if event.uid in used_uids:
                raise ValueError(
                    "Two current events resolve to the same UID. Assign distinct "
                    "announcement numbers/orders or regions."
                )
            used_uids.add(event.uid)

        # Any published event not reused above is now obsolete. Every published
        # event must be either represented in this update or cancelled, otherwise
        # the client keeps the stale version forever.
        return self._build_cancellations(published_events, used_uids)

    def _build_cancellations(
        self,
        published_events: list[PublishedEvent],
        used_uids: set[str],
    ) -> list[PublishedEvent]:
        """Build cancellation events for published coverage that is now stale.

        Any previously delivered UID that is not reused by a current event is
        cancelled, even if its dates happen to be covered by a different UID.
        Replacing an UID with a new one without cancelling the old copy would
        leave the stale event in subscribers' calendars forever.
        """
        cancellations: list[PublishedEvent] = []
        for published in published_events:
            if published.uid in used_uids:
                continue

            # A re-sent batch must reproduce the same cancellation and sequence;
            # only a newly obsolete event advances the sequence.
            sequence = (
                published.sequence
                if published.status == "CANCELLED"
                else max(published.sequence + 1, 1)
            )
            cancellations.append(
                PublishedEvent(
                    uid=published.uid,
                    start=published.start,
                    duration_days=published.duration_days,
                    summary=published.summary,
                    announcement=published.announcement,
                    ordinal=published.ordinal,
                    region=published.region,
                    sequence=sequence,
                    status="CANCELLED",
                )
            )
        return cancellations

    def _generate_incremental_event(
        self,
        event: _CurrentEvent,
    ) -> Iterable[str]:
        """Generate an updated `VEVENT` for a current event."""
        language_tag = f";LANGUAGE={self.language}" if self.show_language else ""

        yield "BEGIN:VEVENT"
        yield f"DTSTAMP:{self.ical_timestamp}"
        yield f"UID:{event.uid}"
        yield f"SEQUENCE:{event.sequence}"
        yield "STATUS:CONFIRMED"
        yield f"{ANNOUNCEMENT_PROPERTY}:{quote(event.owner.number, safe='')}"
        yield f"{ORDINAL_PROPERTY}:{event.ordinal}"
        if event.region is not None:
            yield self._fold_line(f"{REGION_PROPERTY}:{self._escape_text(event.region)}")
        yield self._fold_line(f"SUMMARY{language_tag}:{self._escape_text(event.name)}")
        yield f"DTSTART;VALUE=DATE:{event.start:%Y%m%d}"
        yield f"DURATION:P{event.duration_days}D"
        if len(self.holidays.categories) == 1:
            yield f"CATEGORIES:{next(iter(self.holidays.categories)).upper()}"
        yield "END:VEVENT"

    def _generate_cancellation(self, event: PublishedEvent) -> Iterable[str]:
        """Generate a `CANCELLED` `VEVENT` for stale coverage."""
        language_tag = f";LANGUAGE={self.language}" if self.show_language else ""

        yield "BEGIN:VEVENT"
        yield f"DTSTAMP:{self.ical_timestamp}"
        yield f"UID:{event.uid}"
        yield f"SEQUENCE:{event.sequence}"
        yield "STATUS:CANCELLED"
        if event.announcement is not None:
            yield f"{ANNOUNCEMENT_PROPERTY}:{quote(str(event.announcement), safe='')}"
            yield f"{ORDINAL_PROPERTY}:{event.ordinal}"
        if event.region is not None:
            yield self._fold_line(f"{REGION_PROPERTY}:{self._escape_text(event.region)}")
        if event.summary:
            yield self._fold_line(f"SUMMARY{language_tag}:{self._escape_text(event.summary)}")
        yield f"DTSTART;VALUE=DATE:{event.start:%Y%m%d}"
        # RFC 5545 forbids DTEND together with DURATION; DURATION pins the
        # cancellation to the previously delivered range.
        yield f"DURATION:P{event.duration_days}D"
        yield "END:VEVENT"

    def generate_incremental(
        self,
        announcements: Iterable[Announcement],
        published_events: str | bytes | Iterable[PublishedEvent] | None = None,
        *,
        return_bytes: bool = False,
    ) -> str | bytes:
        """Generate an incremental iCalendar update.

        The output is a `METHOD:PUBLISH` calendar containing only the events that
        changed since the last publication. Updated events keep their UID and
        increase `SEQUENCE`; obsolete coverage is emitted with `STATUS:CANCELLED`
        and a higher `SEQUENCE`. Re-running the same announcements against the
        output of the previous run is idempotent: sequences and event content stay
        the same and no cancellation is re-emitted.

        Legacy full exports remain available through
        [`generate`][holidays.ical.ICalExporter.generate], which is not affected.

        Args:
            announcements:
                Current announcements. Order matters for ownership ties.

            published_events:
                The previously delivered version, either as `.ics` content
                (string/bytes) or as [`PublishedEvent`][holidays.ical.PublishedEvent]
                instances. `None` means first publication.

            return_bytes:
                If `True`, return bytes instead of string.

        Returns:
            Incremental iCalendar content.
        """
        items = self._normalize_announcements(announcements)
        current_events = _group_events(items) if items else []
        published = self._published_events_from(published_events)

        cancellations = self._assign_incremental_uids(current_events, published)

        # Determine sequence numbers. A matched event keeps its published sequence
        # when the content is identical; otherwise it is incremented. A UID whose
        # latest delivered version was a cancellation always advances, so a client
        # that already removed it accepts the resurrection as a newer version.
        for event in current_events:
            if event.matched is None:
                event.sequence = 0
                continue
            previous = event.matched
            unchanged = (
                previous.start == event.start
                and previous.duration_days == event.duration_days
                and previous.summary == event.name
                and previous.region == event.region
            )
            if unchanged and previous.status != "CANCELLED":
                event.sequence = previous.sequence
            else:
                event.sequence = max(previous.sequence + 1, 1)

        lines = [
            "BEGIN:VCALENDAR",
            f"PRODID:-//Vacanza//Open World Holidays Framework v{self.holidays_version}//EN",
            "VERSION:2.0",
            "METHOD:PUBLISH",
            "CALSCALE:GREGORIAN",
        ]
        if self.refresh_interval_weeks:
            duration = f"P{self.refresh_interval_weeks}W"
            lines.append(f"REFRESH-INTERVAL;VALUE=DURATION:{duration}")
            lines.append(f"X-PUBLISHED-TTL:{duration}")

        for event in sorted(
            current_events, key=lambda item: (item.start, item.region or "", item.name, item.uid)
        ):
            lines.extend(self._generate_incremental_event(event))
        for cancellation in sorted(
            cancellations,
            key=lambda item: (item.start, item.region or "", item.uid),
        ):
            lines.extend(self._generate_cancellation(cancellation))

        lines.append("END:VCALENDAR")
        lines.append("")

        output = CONTENT_LINE_DELIMITER.join(lines)
        return output.encode() if return_bytes else output

    def generate_incremental_for_days(
        self,
        days: Iterable[tuple[date | datetime | str, int | str]] | Mapping[date | str, int | str],
        name: str | None = None,
        *,
        published_events: str | bytes | Iterable[PublishedEvent] | None = None,
        region: str | None = None,
        return_bytes: bool = False,
    ) -> str | bytes:
        """Publish an incremental update from per-day announcement numbers.

        This is the simple form described by closure publishers: for every
        closure date, supply the announcement number that covers it. Same-name
        consecutive days are merged exactly like the full export; ownership
        follows the announcement with the earliest date and then input order.

        Args:
            days:
                Pairs of `(date, announcement_number)` or a mapping keyed by
                date. Mapping order is the announcement order used for ties.

            name:
                Display text shared by these closures. When omitted, the
                holiday names already present in the exporter's holidays object
                are used.

            published_events:
                Previously delivered version. See
                [`generate_incremental`][holidays.ical.ICalExporter.generate_incremental].

            region:
                Optional subscription scope applied to every day.

            return_bytes:
                If `True`, return bytes instead of string.

        Returns:
            Incremental iCalendar content.
        """
        if isinstance(days, Mapping):
            days = list(days.items())

        announcements: list[Announcement] = []
        for index, (dt, number) in enumerate(days):
            dt = _as_date(dt)
            if name is None:
                names = self.holidays.get_list(dt)
                if not names:
                    raise ValueError(f"No holiday found on {dt.isoformat()}; pass name.")
                if len(names) > 1:
                    raise ValueError(
                        f"Multiple holidays found on {dt.isoformat()}: "
                        f"{', '.join(repr(entry) for entry in names)}; pass name."
                    )
            else:
                names = [name]
            # Each holiday name on the date is a separate announcement scope.
            announcements.extend(
                Announcement(number, entry_name, dt, region=region, order=index)
                for entry_name in names
            )
        return self.generate_incremental(
            announcements, published_events, return_bytes=return_bytes
        )

    def save_ics(self, file_path: str | Path) -> None:
        """Export the calendar data to a `.ics` file.

        While RFC 5545 does not explicitly restrict filenames for `.ics` files, it is still
        advisable to follow general filesystem conventions and avoid problematic characters.

        Args:
            file_path:
                Path to save the `.ics` file, including the filename (with extension).
        """
        # Generate and write out content (always in bytes for .ics)
        content = self.generate(return_bytes=True)
        if not content:
            raise ValueError("Generated content is empty or invalid.")

        Path(file_path).write_bytes(content)  # type: ignore[arg-type]

    def save_incremental_ics(
        self,
        file_path: str | Path,
        announcements: Iterable[Announcement],
        published_events: str | bytes | Iterable[PublishedEvent] | None = None,
    ) -> None:
        """Write an incremental update to a `.ics` file.

        Args:
            file_path:
                Path to save the `.ics` file, including the filename.

            announcements:
                Current announcements.

            published_events:
                Previously delivered `.ics` content or
                [`PublishedEvent`][holidays.ical.PublishedEvent] instances.
        """
        content = self.generate_incremental(announcements, published_events, return_bytes=True)
        if not content:
            raise ValueError("Generated content is empty or invalid.")

        Path(file_path).write_bytes(content)  # type: ignore[arg-type]


def parse_published_events(content: str | bytes) -> list[PublishedEvent]:
    """Read previously published events from `.ics` content.

    Both legacy full exports and incremental exports are supported. For legacy
    exports, the announcement ownership is left as `None` and inferred by date
    overlap during the next incremental run.

    Args:
        content:
            `.ics` content as string or UTF-8 bytes.

    Returns:
        The published events found in the content.
    """
    if isinstance(content, bytes):
        content = content.decode("utf-8")

    events: list[PublishedEvent] = []
    current: dict[str, str] | None = None

    for line in _unfold(content).splitlines():
        if not line:
            continue
        name, value = _line_parts(line)
        upper_name = name.upper()

        if upper_name == "BEGIN" and value.strip().upper() == "VEVENT":
            current = {}
            continue
        if upper_name == "END" and value.strip().upper() == "VEVENT":
            if current is not None:
                events.append(_published_event_from(current))
            current = None
            continue
        if current is None:
            continue
        current[upper_name] = value

    return events


def _published_event_from(values: dict[str, str]) -> PublishedEvent:
    """Build a [`PublishedEvent`][holidays.ical.PublishedEvent] from VEVENT fields."""
    uid = values.get("UID", "").strip()
    if not uid:
        raise ValueError("Published VEVENT is missing a UID.")

    dtstart = values.get("DTSTART", "").strip()
    if not dtstart:
        raise ValueError(f"Published VEVENT {uid!r} is missing DTSTART.")
    dtstart = dtstart.replace("-", "")[:8]
    start = datetime.strptime(dtstart, "%Y%m%d").date()

    try:
        sequence = int(values.get("SEQUENCE", "0").strip() or 0)
    except ValueError:
        sequence = 0

    duration_days = 1
    duration = values.get("DURATION", "").strip().upper()
    if duration.startswith("P") and duration.endswith("D"):
        try:
            duration_days = max(1, int(duration[1:-1]))
        except ValueError:
            duration_days = 1

    announcement = values.get(ANNOUNCEMENT_PROPERTY)
    if announcement is not None:
        announcement = unquote(announcement.strip())
        if announcement and announcement.lstrip("-").isdigit():
            announcement = int(announcement)

    try:
        ordinal = int(values.get(ORDINAL_PROPERTY, "0").strip() or 0)
    except ValueError:
        ordinal = 0

    region = values.get(REGION_PROPERTY)
    if region is not None:
        region = _unescape_text(region)

    return PublishedEvent(
        uid=uid,
        start=start,
        sequence=sequence,
        duration_days=duration_days,
        summary=_unescape_text(values.get("SUMMARY", "")),
        announcement=announcement,
        ordinal=ordinal,
        region=region,
        status=values.get("STATUS", "CONFIRMED").strip().upper() or "CONFIRMED",
    )

#!/usr/bin/env python
# coding=utf8

"""Find calibration offsets that satisfy several playback receipts at once.

A receipt names a signed written index and the half-open window in which that
index was actually displayed.  Calibration is one integer microsecond offset
shared by every supplement; the base transcript does not move.  Each receipt
therefore narrows the offset to where its named written line plays exactly
that window.  Receipts far apart in the reel each admit their own offsets;
:func:`solve` intersects them rather than accepting one receipt at a time.

Written timestamps are truncated to whole milliseconds, and the numbers in the
written file are never rearranged.  The answer is given as offset ranges with
one real SRT per range and every original line's actual played windows, never
as one file per microsecond.
"""

from __future__ import unicode_literals

import collections

import srt_playback

DEFAULT_MAX_OFFSET = 4000000

Interval = collections.namedtuple("Interval", "low high")
RangeSRT = collections.namedtuple("RangeSRT", "low high srt ledgers")
LineAuthorisation = collections.namedtuple(
    "LineAuthorisation", "cue index ranges played"
)
Divergence = collections.namedtuple("Divergence", "left right segments")


class CalibrationError(ValueError):
    """Raised when the receipts cannot be applied to the package."""


# ---------------------------------------------------------------------------
# Closed-range algebra.  Offset sets are always kept sorted and disjoint.


def compress_ranges(ranges):
    """Sort and merge overlapping or adjacent closed ranges."""
    merged = []
    for interval in sorted(ranges):
        if merged and interval.low <= merged[-1].high + 1:
            merged[-1] = Interval(
                merged[-1].low, max(merged[-1].high, interval.high)
            )
        else:
            merged.append(interval)
    return merged


def intersect_ranges(*range_sets):
    """Intersect any number of closed-range lists into one list."""
    result = [Interval(-DEFAULT_MAX_OFFSET, DEFAULT_MAX_OFFSET)]
    for ranges in range_sets:
        merged = []
        for piece in result:
            for other in ranges:
                low = max(piece.low, other.low)
                high = min(piece.high, other.high)
                if low <= high:
                    merged.append(Interval(low, high))
        result = compress_ranges(merged)
        if not result:
            break
    return result


class Receipt(object):
    """One receipt: a signed written index observed over a half-open window.

    ``start`` and ``end`` are integer microseconds.  The window is
    ``[start, end)``.
    """

    __slots__ = ("index", "start", "end")

    def __init__(self, index, start_us, end_us):
        self.index = int(index)
        self.start = int(start_us)
        self.end = int(end_us)
        if self.end <= self.start:
            raise CalibrationError(
                "receipt window is empty or reversed: [%d, %d)"
                % (self.start, self.end)
            )

    def __repr__(self):
        return "Receipt(index=%r, start=%r, end=%r)" % (
            self.index,
            self.start,
            self.end,
        )


# ---------------------------------------------------------------------------
# Solving.


def _structural_events(pkg, low, high):
    """Offsets where an index assignment or overlap winner can change."""
    events = {low, high}
    base_values = []
    for entry in pkg.entries:
        if entry.base:
            base_values.extend([entry.start_us, entry.end_us])
    for entry in pkg.entries:
        if not entry.base:
            for value in (entry.start_us, entry.end_us):
                for delta in (-1, 0, 1):
                    event = -value + delta
                    if low <= event <= high:
                        events.add(event)
                for anchor in base_values:
                    for delta in (-1000, -1, 0, 1, 1000):
                        event = anchor - value + delta
                        if low <= event <= high:
                            events.add(event)
    return sorted(events)


def _millisecond_events(pkg, low, high):
    """Offsets where any supplement written start or end hits a ms edge."""
    events = set()
    for entry in pkg.entries:
        if entry.base:
            continue
        for value in (entry.start_us, entry.end_us):
            first = (low + value) // 1000
            last = (high + value) // 1000
            for multiple in range(first, last + 2):
                event = 1000 * multiple - value
                if low <= event <= high:
                    events.add(event)
    return events


def _event_offsets(pkg, receipts, low, high):
    events = {low, high}
    events |= _millisecond_events(pkg, low, high)
    events |= set(_structural_events(pkg, low, high))
    return sorted(events)


def _precheck(written_subs, receipts):
    """A cheap necessary condition before building the full ledger.

    The line carrying a receipt's written index must have a written span that
    covers the receipt window.  If it does not, the play segment can never
    equal the window.  This rejects the vast majority of offsets without
    constructing the ledger.
    """
    by_index = {}
    for sub in written_subs:
        by_index[sub.index] = sub
    for receipt in receipts:
        sub = by_index.get(receipt.index)
        if sub is None:
            return False
        if sub.end <= sub.start:
            return False
        if sub.start > receipt.start or sub.end < receipt.end:
            return False
    return True


def _fits(pkg, offset, receipts):
    written_subs = srt_playback.fast_written(pkg._sorted_entries, offset)
    if not _precheck(written_subs, receipts):
        return False
    ledger = srt_playback.play_ledger(written_subs)
    for receipt in receipts:
        if not any(
            segment.index == receipt.index
            and segment.start == receipt.start
            and segment.end == receipt.end
            for segment in ledger
        ):
            return False
    return True


def offset_classes(
    pkg, receipts, low=-DEFAULT_MAX_OFFSET, high=DEFAULT_MAX_OFFSET, max_events=2000000
):
    """Group satisfying offsets into ranges that write one identical SRT.

    ``max_events`` protects against an offset range so wide that the
    millisecond scan would be impractical; callers should narrow ``low`` and
    ``high`` instead.  The returned item is
    ``(Interval(low, high), Example offset, SRT text)`` per surviving range.
    """
    if low > high:
        raise CalibrationError("empty offset range")
    receipts = list(receipts)
    if not receipts:
        raise CalibrationError("at least one receipt is required")

    events = _event_offsets(pkg, receipts, low, high)
    if len(events) > max_events:
        raise CalibrationError(
            "offset range needs %d millisecond events (limit %d); narrow "
            "--min-offset/--max-offset"
            % (len(events), max_events)
        )

    classes = []
    for first, second in zip(events, events[1:]):
        if not _fits(pkg, first, receipts):
            continue
        text = pkg.write_srt(first)
        interval = Interval(first, second - 1)
        if (
            classes
            and classes[-1][2] == text
            and classes[-1][0].high + 1 == interval.low
        ):
            old = classes[-1]
            classes[-1] = (Interval(old[0].low, interval.high), old[1], text)
        else:
            classes.append((interval, first, text))
    last = events[-1]
    if _fits(pkg, last, receipts):
        text = pkg.write_srt(last)
        interval = Interval(last, last)
        if classes and classes[-1][2] == text and classes[-1][0].high + 1 == last:
            old = classes[-1]
            classes[-1] = (Interval(old[0].low, last), old[1], text)
        else:
            classes.append((interval, last, text))
    return classes


def solve(
    pkg, receipts, low=-DEFAULT_MAX_OFFSET, high=DEFAULT_MAX_OFFSET,
    max_events=2000000,
):
    """Return the feasible offset ranges grouped by their real written SRT."""
    classes = offset_classes(pkg, receipts, low, high, max_events=max_events)
    return [
        RangeSRT(
            interval.low,
            interval.high,
            text,
            srt_playback.play_ledger(srt_playback.written_from_srt(text)),
        )
        for interval, example, text in classes
    ]


def feasible_ranges(pkg, receipts, low=-DEFAULT_MAX_OFFSET, high=DEFAULT_MAX_OFFSET):
    """Return every offset range that satisfies all receipts at once."""
    return [
        Interval(item.low, item.high)
        for item in solve(pkg, receipts, low, high)
    ]


# ---------------------------------------------------------------------------
# Authorisation and report.


def _ledger_signature(ledger):
    return tuple((segment.start, segment.end, segment.index) for segment in ledger)


def line_authorisations(pkg, classes):
    """Describe, for every original line, what it does in each offset class.

    Numbers and windows are read from the real written SRT.  A cue whose
    written number never plays has an empty ``played`` tuple, which is the
    evidence that its number was reserved but not displayed.
    """
    cue_order = []
    for entry in pkg.entries:
        if entry.cue not in cue_order:
            cue_order.append(entry.cue)

    result = {cue: [] for cue in cue_order}
    for item in classes:
        interval = Interval(item.low, item.high)
        ledger = item.ledgers
        written_by_cue = {}
        for sub in srt_playback.written_from_srt(item.srt):
            written_by_cue[sub.cue] = sub
        for cue in cue_order:
            sub = written_by_cue.get(cue)
            if sub is None:
                result[cue].append(LineAuthorisation(cue, None, interval, ()))
                continue
            played = tuple(
                Interval(segment.start, segment.end)
                for segment in ledger
                if segment.cue == cue
            )
            result[cue].append(
                LineAuthorisation(cue, sub.index, interval, played)
            )

    for cue, records in result.items():
        merged = []
        for record in records:
            if (
                merged
                and merged[-1].ranges.high + 1 == record.ranges.low
                and merged[-1].index == record.index
                and merged[-1].played == record.played
            ):
                previous = merged[-1]
                merged[-1] = LineAuthorisation(
                    cue,
                    previous.index,
                    Interval(previous.ranges.low, record.ranges.high),
                    previous.played,
                )
            else:
                merged.append(record)
        result[cue] = merged
    return result


def divergences(classes):
    """Return ``(left_no, right_no, Divergence)`` for visible differences.

    "Different" is judged on the real play-out.  Two offset classes that write
    different files but play identically are not reported.
    """
    result = []
    seen = set()
    for left_index, left in enumerate(classes):
        left_sig = _ledger_signature(left.ledgers)
        for right_index in range(left_index + 1, len(classes)):
            right = classes[right_index]
            right_sig = _ledger_signature(right.ledgers)
            if left_sig == right_sig:
                continue
            key = (left_sig, right_sig)
            if key in seen or (right_sig, left_sig) in seen:
                continue
            seen.add(key)
            result.append(
                (
                    left_index + 1,
                    right_index + 1,
                    Divergence(
                        Interval(left.low, left.high),
                        Interval(right.low, right.high),
                        _divergent_segments(left.ledgers, right.ledgers),
                    ),
                )
            )
    return result


DivergentSegment = collections.namedtuple(
    "DivergentSegment", "start end left_index right_index"
)


def _active_index(ledger, start, end):
    active = [
        segment.index
        for segment in ledger
        if segment.start < end and segment.end > start
    ]
    return max(active) if active else None


def _divergent_segments(left, right):
    """Return boundary-separated segments where two ledgers differ."""
    boundaries = sorted(
        {segment.start for segment in left}
        | {segment.end for segment in left}
        | {segment.start for segment in right}
        | {segment.end for segment in right}
    )
    result = []
    for start, end in zip(boundaries, boundaries[1:]):
        if end <= start:
            continue
        left_index = _active_index(left, start, end)
        right_index = _active_index(right, start, end)
        if left_index == right_index:
            continue
        if (
            result
            and result[-1].end == start
            and result[-1].left_index == left_index
            and result[-1].right_index == right_index
        ):
            result[-1] = DivergentSegment(
                result[-1].start, end, left_index, right_index
            )
        else:
            result.append(DivergentSegment(start, end, left_index, right_index))
    return result


def _fmt_us(value):
    sign = "-" if value < 0 else ""
    value = abs(int(value))
    seconds, microseconds = divmod(value, 1000000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return "%s%d:%02d:%02d.%06d" % (
        sign,
        hours,
        minutes,
        seconds,
        microseconds,
    )


def _fmt_offset(interval):
    return "[%d, %d] µs" % (interval.low, interval.high)


def _fmt_window(interval):
    return "[%s, %s)" % (_fmt_us(interval.low), _fmt_us(interval.high))


def _none_index(index):
    return "nothing" if index is None else "#%d" % index


def build_report(pkg, receipts, classes, low, high):
    """Build the machine-readable result returned by :func:`analyse`."""
    ranges = [
        {
            "low_us": item.low,
            "high_us": item.high,
            "span_us": item.high - item.low + 1,
            "srt": item.srt,
            "ledger": [
                {
                    "start_us": segment.start,
                    "end_us": segment.end,
                    "index": segment.index,
                }
                for segment in item.ledgers
            ],
        }
        for item in classes
    ]

    authorisations = {}
    for cue, records in line_authorisations(pkg, classes).items():
        authorisations[cue] = [
            {
                "low_us": record.ranges.low,
                "high_us": record.ranges.high,
                "index": record.index,
                "played": [
                    {"start_us": window.low, "end_us": window.high}
                    for window in record.played
                ],
            }
            for record in records
        ]

    return {
        "receipts": [
            {"index": receipt.index, "start_us": receipt.start, "end_us": receipt.end}
            for receipt in receipts
        ],
        "bounds_us": [low, high],
        "feasible": bool(classes),
        "ranges": ranges,
        "authorisations": authorisations,
        "divergences": [
            {
                "left_class": left_class,
                "right_class": right_class,
                "left_us": [item.left.low, item.left.high],
                "right_us": [item.right.low, item.right.high],
                "segments": [
                    {
                        "start_us": segment.start,
                        "end_us": segment.end,
                        "left_index": segment.left_index,
                        "right_index": segment.right_index,
                    }
                    for segment in item.segments
                ],
            }
            for left_class, right_class, item in divergences(classes)
        ],
    }


def to_json(report):
    """Serialise a :func:`build_report` result."""
    import json

    return json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True)


def analyse(
    pkg, receipts, low=-DEFAULT_MAX_OFFSET, high=DEFAULT_MAX_OFFSET,
    max_events=2000000,
):
    """Solve the receipts and build the complete result report."""
    receipts = list(receipts)
    if not receipts:
        raise CalibrationError("at least one receipt is required")
    classes = solve(pkg, receipts, low, high, max_events=max_events)
    return build_report(pkg, receipts, classes, low, high)


def format_text_report(report):
    """Render a concise, human-readable calibration report."""
    lines = ["Calibration receipts: %d" % len(report["receipts"])]
    for receipt in report["receipts"]:
        lines.append(
            "  #%d plays %s"
            % (
                receipt["index"],
                _fmt_window(Interval(receipt["start_us"], receipt["end_us"])),
            )
        )
    lines.append("Offset bounds: %s" % _fmt_offset(Interval(*report["bounds_us"])))
    lines.append("")

    if not report["feasible"]:
        lines.append(
            "INFEASIBLE: no single offset satisfies every receipt at the same time."
        )
        return "\n".join(lines) + "\n"

    total = sum(item["span_us"] for item in report["ranges"])
    lines.append(
        "FEASIBLE: %d offset class(es), %d µs in total."
        % (len(report["ranges"]), total)
    )
    for number, item in enumerate(report["ranges"], start=1):
        lines.append(
            "  class %d: offsets %s"
            % (number, _fmt_offset(Interval(item["low_us"], item["high_us"])))
        )
        for segment in item["ledger"]:
            lines.append(
                "    #%d plays %s"
                % (
                    segment["index"],
                    _fmt_window(
                        Interval(segment["start_us"], segment["end_us"])
                    ),
                )
            )
        for srt_line in item["srt"].strip().splitlines():
            lines.append("    | " + srt_line)
        lines.append("")

    lines.append("Authorisation by original line:")
    for cue in sorted(report["authorisations"]):
        for record in report["authorisations"][cue]:
            played = (
                ", ".join(
                    _fmt_window(Interval(window["start_us"], window["end_us"]))
                    for window in record["played"]
                )
                or "never displayed"
            )
            index = "skipped" if record["index"] is None else "#%d" % record["index"]
            lines.append(
                "  cue %d: written %s over offsets %s, played %s"
                % (
                    cue,
                    index,
                    _fmt_offset(Interval(record["low_us"], record["high_us"])),
                    played,
                )
            )
    lines.append("")

    if report["divergences"]:
        lines.append("Substantive differences between offset classes:")
        for item in report["divergences"]:
            lines.append(
                "  class %d %s versus class %d %s"
                % (
                    item["left_class"],
                    _fmt_offset(Interval(*item["left_us"])),
                    item["right_class"],
                    _fmt_offset(Interval(*item["right_us"])),
                )
            )
            for segment in item["segments"]:
                lines.append(
                    "    %s: class %d plays %s, class %d plays %s"
                    % (
                        _fmt_window(
                            Interval(segment["start_us"], segment["end_us"])
                        ),
                        item["left_class"],
                        _none_index(segment["left_index"]),
                        item["right_class"],
                        _none_index(segment["right_index"]),
                    )
                )
    else:
        if len(report["ranges"]) > 1:
            lines.append(
                "No visible playback difference between the surviving offset "
                "classes; the current screening material cannot tell them apart."
            )
        else:
            lines.append(
                "Only one offset class survives; the current screening material "
                "cannot tell its offsets apart."
            )
    return "\n".join(lines) + "\n"

#!/usr/bin/env python
# coding=utf8

"""Write calibrated subtitle packages and report their real play-out.

A package is a base transcript (``base``) plus supplements (``fill``).  The
package carries one integer microsecond offset.  That offset is applied to
every supplement; the base transcript keeps its own times.  Calibration uses
:func:`srt.sort_and_reindex`, which sorts on microseconds, skips entries that
are not usable, and numbers the survivors continuously.  Equal start and end
times keep the signed supplier order, then the signed order within that
supplier's reel.

What actually plays is read back from the written, millisecond SRT rather than
from the microsecond objects.  A zero-length written entry does not play,
overlaps play the greatest written index currently covering the instant, and
the numbers already written into the file are never rearranged.
"""

from __future__ import unicode_literals

import collections
from datetime import timedelta

import srt

MICROSECONDS_PER_MILLISECOND = 1000


Interval = collections.namedtuple("Interval", "low high")
Written = collections.namedtuple("Written", "index start end content cue")
PlaySegment = collections.namedtuple("PlaySegment", "start end index cue")


class PackageError(ValueError):
    """Raised when a package cannot be calibrated."""


def timedelta_to_us(delta):
    """Return a :class:`datetime.timedelta` as an integer number of µs."""
    return (
        delta.days * 86400000000
        + delta.seconds * 1000000
        + delta.microseconds
    )


def us_to_timedelta(value):
    """Return an integer number of µs as a :class:`datetime.timedelta`."""
    return timedelta(microseconds=value)


class Entry(object):
    """One line in a package before calibration.

    ``cue`` is a stable identifier.  It is written into the SRT's proprietary
    field so the written file can be read back and tied to the original line.
    ``supplier`` is the signed supplier identifier and ``reel_order`` the
    signed order within that supplier's reel.  ``base`` entries never move.
    """

    __slots__ = (
        "cue",
        "content",
        "start_us",
        "end_us",
        "supplier",
        "reel_order",
        "base",
    )

    def __init__(
        self,
        cue,
        content,
        start_us,
        end_us,
        supplier=None,
        reel_order=0,
        base=False,
    ):
        self.cue = cue
        self.content = content
        self.start_us = int(start_us)
        self.end_us = int(end_us)
        self.supplier = supplier
        self.reel_order = int(reel_order)
        self.base = base

    def sort_key(self):
        supplier_key = ("base",) if self.base else ("fill", self.supplier)
        return (
            self.start_us,
            self.end_us,
            supplier_key,
            self.reel_order,
        )

    def shifted(self, offset, index):
        shift = 0 if self.base else offset
        return srt.Subtitle(
            index=index,
            start=us_to_timedelta(self.start_us + shift),
            end=us_to_timedelta(self.end_us + shift),
            content=self.content,
            proprietary=str(self.cue),
        )


def supplement(cue, content, start_us, end_us, supplier, reel_order):
    """Build a supplement entry."""
    return Entry(cue, content, start_us, end_us, supplier, reel_order)


def base(cue, content, start_us, end_us, reel_order):
    """Build a base transcript entry."""
    return Entry(cue, content, start_us, end_us, reel_order=reel_order, base=True)


class Package(object):
    """A base transcript and its supplements, sharing one calibration offset."""

    def __init__(self, entries):
        self.entries = list(entries)
        seen = set()
        for entry in self.entries:
            if entry.cue in seen:
                raise PackageError("duplicate cue: %r" % (entry.cue,))
            seen.add(entry.cue)
        # The relative order never changes: supplements all move together.
        self._sorted_entries = sorted_entries(self.entries)

    def calibrated_subtitles(self, offset):
        """Sorted, skipped, continuously numbered subtitles before writing."""
        subs = [
            entry.shifted(offset, position)
            for position, entry in enumerate(self._sorted_entries, start=1)
        ]
        return list(srt.sort_and_reindex(subs, in_place=True))

    def write_srt(self, offset):
        """Return the real written SRT text for *offset*."""
        return srt.compose(
            self.calibrated_subtitles(offset), reindex=False
        )

    def written(self, offset):
        """Calibrate, write, and read the written millisecond lines back."""
        return written_from_srt(self.write_srt(offset))

    def ledger(self, offset):
        """Return the real play-out after writing and reading *offset*."""
        return play_ledger(self.written(offset))


def written_from_srt(text):
    """Read the written, millisecond file exactly as a player sees it."""
    result = []
    for sub in list(srt.parse(text)):
        try:
            cue = int(sub.proprietary)
        except (TypeError, ValueError):
            raise PackageError(
                "written SRT lost its cue tag: %r" % (sub.proprietary,)
            )
        result.append(
            Written(
                index=sub.index,
                start=timedelta_to_us(sub.start),
                end=timedelta_to_us(sub.end),
                content=sub.content,
                cue=cue,
            )
        )
    return result


def entry_shift(entry, offset):
    """Return an entry's integer microsecond ``(start, end)`` after shifting."""
    if entry.base:
        return entry.start_us, entry.end_us
    return entry.start_us + offset, entry.end_us + offset


def sorted_entries(entries):
    """Sort once; the relative order is fixed because supplements move together."""
    return sorted(entries, key=lambda entry: entry.sort_key())


def fast_written(entries, offset):
    """The written millisecond lines without rendering and re-parsing SRT.

    This mirrors :meth:`Package.written` exactly: the same sorting, the same
    skips, and truncation to the millisecond grid.  It is used to scan many
    candidate offsets; representative offsets are then rendered as real SRT
    and checked against this model.
    """
    ordered = entries if isinstance(entries, list) else sorted_entries(entries)
    survivors = []
    for entry in ordered:
        start, end = entry_shift(entry, offset)
        if start < 0 or end <= start or not entry.content.strip():
            continue
        survivors.append((start, end, entry))

    survivors.sort(key=lambda item: (item[0], item[1]))
    result = []
    for index, (start, end, entry) in enumerate(survivors, start=1):
        result.append(
            Written(
                index=index,
                start=(start // MICROSECONDS_PER_MILLISECOND)
                * MICROSECONDS_PER_MILLISECOND,
                end=(end // MICROSECONDS_PER_MILLISECOND)
                * MICROSECONDS_PER_MILLISECOND,
                content=entry.content,
                cue=entry.cue,
            )
        )
    return result


def play_ledger(written_subs):
    """Return the real play-out as :class:`PlaySegment` tuples.

    A zero-length written line is never displayed.  At each instant the
    greatest written index that covers that instant is the one on screen.
    Processing the lines in descending index order lets a lower-index line
    claim only the parts not already claimed by a higher-index one.
    """
    playable = [sub for sub in written_subs if sub.end > sub.start]
    if not playable:
        return []

    # Claimed intervals, kept sorted.  Because we go from the greatest index
    # downwards, the first claim for any instant is the winner there.
    claimed = []
    for sub in sorted(playable, key=lambda item: -item.index):
        for start, end in _unclaimed(claimed, sub.start, sub.end):
            claimed.append((start, end, sub.index, sub.cue))
    claimed.sort(key=lambda item: (item[0], item[1]))

    segments = []
    for start, end, index, cue in claimed:
        if segments and segments[-1].end == start and segments[-1].index == index:
            segments[-1] = PlaySegment(segments[-1].start, end, index, cue)
        else:
            segments.append(PlaySegment(start, end, index, cue))
    return segments


def _unclaimed(claimed, start, end):
    """Yield the sub-intervals of ``[start, end)`` not already claimed.

    ``claimed`` is a small sorted list of ``(start, end, index, cue)`` tuples
    for higher-index lines; it is small because each reel has few overlaps.
    """
    pieces = [(start, end)]
    for other_start, other_end, _, _ in claimed:
        if other_end <= start or other_start >= end:
            continue
        next_pieces = []
        for piece_start, piece_end in pieces:
            if other_end <= piece_start or other_start >= piece_end:
                next_pieces.append((piece_start, piece_end))
                continue
            if piece_start < other_start:
                next_pieces.append((piece_start, min(other_start, piece_end)))
            if piece_end > other_end:
                next_pieces.append((max(other_end, piece_start), piece_end))
        pieces = next_pieces
        if not pieces:
            break
    return pieces



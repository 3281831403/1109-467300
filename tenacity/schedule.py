# Copyright 2026 the tenacity authors.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
# http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Windowed retry scheduling.

Sometimes a retry is not allowed to run at an arbitrary time: the upstream
provider only permits calls inside licensed collection windows, a review shift
has to be on duty, and the whole operation has a deadline. A plain wait
strategy (exponential backoff, fixed delay, ...) cannot express any of those
constraints.

This module provides :class:`retry_schedule`, a *scheduling* strategy that is
orthogonal to a :mod:`tenacity.wait` strategy. The wait strategy keeps doing
its normal backoff math; the schedule decides when that backoff is actually
allowed to end in a real attempt. A scheduled sleep that wakes up too late
(because the worker was descheduled) is simply rebooked into a later window,
and rebooking never counts as an attempt.

All times are read from a single clock, defaulting to :func:`time.monotonic`,
so the whole mechanism can be driven deterministically with a fake clock in
tests.
"""

import bisect
import time
import typing

from tenacity._utils import override

Window = tuple[float, float]


class WindowUnavailable(Exception):
    """Raised when no scheduled window can host another attempt.

    Either every window is already in the past, or none of them starts before
    the configured deadline. The exception is internal to the retry loop: the
    last real attempt error is preserved and surfaced to the caller instead.
    """


def _validate_windows(windows: typing.Sequence[Window]) -> None:
    if not windows:
        raise ValueError("retry_schedule requires at least one window")
    previous_end = float("-inf")
    for index, (start, end) in enumerate(windows):
        if start > end:
            raise ValueError(f"window {index} has start ({start}) after end ({end})")
        if start < previous_end:
            raise ValueError(
                "retry_schedule windows must be ordered and non-overlapping; "
                f"window {index} ({start}, {end}) overlaps a previous window"
            )
        previous_end = end


def intersect_windows(*window_sets: typing.Sequence[Window]) -> tuple[Window, ...]:
    """Intersect several sets of half-open windows.

    Each input set must be ordered and non-overlapping (touching windows are
    fine). The result contains only the intervals covered by *every* input
    set. An intersection with zero width, including two windows that merely
    touch at a boundary, is dropped: a single instant is not a legal slot.
    """
    if not window_sets:
        raise ValueError("intersect_windows requires at least one window set")
    common: list[Window] = list(window_sets[0])
    for windows in window_sets[1:]:
        common = _intersect_two(common, windows)
    return tuple(common)


def _intersect_two(
    left: typing.Sequence[Window], right: typing.Sequence[Window]
) -> list[Window]:
    result: list[Window] = []
    li = ri = 0
    while li < len(left) and ri < len(right):
        left_start, left_end = left[li]
        right_start, right_end = right[ri]
        start = max(left_start, right_start)
        end = min(left_end, right_end)
        # Half-open intervals: require a strictly positive width, so touching
        # windows never produce a zero-width "slot".
        if start < end:
            result.append((start, end))
        if left_end < right_end:
            li += 1
        else:
            ri += 1
    return result


class retry_schedule:
    """Schedule retries so they only start inside allowed time windows.

    A window is a half-open ``(start, end)`` pair: ``start`` is a legal
    attempt time, ``end`` is not. Windows may touch (the end of one equals the
    start of another) but must not overlap; an intersection with zero width
    never counts as a legal slot.

    :param windows: allowed ``(start, end)`` intervals on the configured clock.
    :param deadline: latest time at which an attempt may start. ``None`` means
        no deadline. A window starting exactly at the deadline is rejected.
    :param clock: zero-argument callable returning the current time, defaulting
        to :func:`time.monotonic`.
    """

    def __init__(
        self,
        windows: typing.Sequence[Window],
        deadline: float | None = None,
        clock: typing.Callable[[], float] = time.monotonic,
    ) -> None:
        _validate_windows(windows)
        self.windows: tuple[Window, ...] = tuple(windows)
        self.deadline = deadline
        self.clock = clock
        self._starts = tuple(start for start, _end in self.windows)

    @override
    def __repr__(self) -> str:
        return f"retry_schedule(windows={self.windows!r}, deadline={self.deadline!r})"

    def is_legal_now(self, now: float) -> bool:
        """Return whether an attempt may start immediately at ``now``."""
        index = bisect.bisect_right(self._starts, now) - 1
        if index < 0:
            return False
        _start, end = self.windows[index]
        return now < end and (self.deadline is None or now < self.deadline)

    def next_start(self, now: float) -> float:
        """Return the earliest legal attempt time at or after ``now``.

        Raises :class:`WindowUnavailable` when no window can host an attempt
        at or after ``now`` before the deadline.
        """
        # Last window whose start has already begun. `bisect_left` would point
        # at the next window and skip a window currently open.
        index = max(bisect.bisect_right(self._starts, now) - 1, 0)
        if now >= self._starts[0]:
            _start, end = self.windows[index]
            # Half-open interval: `now == end` is already outside, and the
            # start has to remain strictly before the deadline.
            if now < end and (self.deadline is None or now < self.deadline):
                return now
            index += 1
        while index < len(self.windows):
            start, _end = self.windows[index]
            if self.deadline is None or start < self.deadline:
                return start
            index += 1
        raise WindowUnavailable

    def __call__(self, now: float | None = None) -> float:
        if now is None:
            now = self.clock()
        return self.next_start(now)


__all__ = ["WindowUnavailable", "intersect_windows", "retry_schedule"]

# -*- coding: utf-8 -*-
"""64-bit half-open interval set algebra for slot review.

All intervals are ``[lo, hi)`` with plain Python ints, so 64-bit physical
ranges are handled exactly (no per-address enumeration).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Iterator, List, Sequence, Tuple

Interval = Tuple[int, int]


def iv(lo: int, hi: int) -> Interval:
    """Build a half-open interval, rejecting empty/inverted ranges."""
    if hi < lo:
        raise ValueError("invalid interval [0x%x, 0x%x)" % (lo, hi))
    return (lo, hi)


def length(interval: Interval) -> int:
    return interval[1] - interval[0]


def contains(interval: Interval, address: int) -> bool:
    lo, hi = interval
    return lo <= address < hi


def disjoint(a: Interval, b: Interval) -> bool:
    """True when two half-open intervals share no byte."""
    return a[1] <= b[0] or b[1] <= a[0]


def normalize(intervals: Iterable[Interval]) -> List[Interval]:
    """Merge overlapping (and adjacent) intervals into a sorted union."""
    ordered = sorted((lo, hi) for lo, hi in intervals if hi > lo)
    merged: List[Interval] = []
    for lo, hi in ordered:
        if merged and lo <= merged[-1][1]:
            prev_lo, prev_hi = merged[-1]
            if hi > prev_hi:
                merged[-1] = (prev_lo, hi)
        else:
            merged.append((lo, hi))
    return merged


def subtract_one(intervals: Iterable[Interval], cut: Interval) -> List[Interval]:
    """Return the union ``intervals \\ cut`` (cut is one interval)."""
    cut_lo, cut_hi = cut
    result: List[Interval] = []
    for lo, hi in normalize(intervals):
        if cut_hi <= lo or cut_lo >= hi:
            result.append((lo, hi))
            continue
        if cut_lo > lo:
            result.append((lo, min(cut_lo, hi)))
        if cut_hi < hi:
            result.append((max(cut_hi, lo), hi))
    return normalize(result)


def subtract(intervals: Iterable[Interval], cuts: Iterable[Interval]) -> List[Interval]:
    result = normalize(intervals)
    for cut in normalize(cuts):
        result = subtract_one(result, cut)
    return result


def intersect_sets(left: Iterable[Interval],
                   right: Iterable[Interval]) -> List[Interval]:
    """Intersection of two normalized-or-not interval unions."""
    a = normalize(left)
    b = normalize(right)
    out: List[Interval] = []
    i = j = 0
    while i < len(a) and j < len(b):
        lo = max(a[i][0], b[j][0])
        hi = min(a[i][1], b[j][1])
        if lo < hi:
            out.append((lo, hi))
        if a[i][1] < b[j][1]:
            i += 1
        else:
            j += 1
    return normalize(out)


def complement(domain: Interval, occupied: Iterable[Interval]) -> List[Interval]:
    """Free windows inside ``domain`` after removing ``occupied``."""
    return subtract([domain], occupied)


def ceil_aligned(address: int, align: int) -> int:
    """Smallest ``start >= address`` with ``start % align == 0``."""
    if align <= 0:
        raise ValueError("alignment must be positive")
    return ((address + align - 1) // align) * align


@dataclass(frozen=True)
class SlotProgression:
    """Arithmetic progression of aligned candidate starts inside a window.

    Candidate ``k`` is ``first + k * step`` for ``0 <= k < count``.
    The progression is computed from endpoints only, so a 64-bit window
    with billions of slots never requires touching every address.
    """

    first: int
    step: int
    count: int

    def start_at(self, index: int) -> int:
        if not 0 <= index < self.count:
            raise IndexError(index)
        return self.first + index * self.step

    def __iter__(self) -> Iterator[int]:
        for index in range(self.count):
            yield self.start_at(index)


def slot_progressions(window: Interval, size: int, align: int) -> List[SlotProgression]:
    """All aligned starts ``s`` with ``s >= window.lo`` and ``s + size <= window.hi``."""
    lo, hi = window
    if size <= 0:
        raise ValueError("size must be positive")
    first = ceil_aligned(lo, align)
    last_start = hi - size
    if first > last_start:
        return []
    count = (last_start - first) // align + 1
    return [SlotProgression(first=first, step=align, count=count)]


def candidate_starts(allowed: Iterable[Interval],
                     free_windows: Iterable[Interval],
                     size: int,
                     align: int) -> List[SlotProgression]:
    """Aligned candidate progressions for a request.

    A placement must fit both the request's allowed permission domain and
    the state's currently free windows; the intersection is taken first.
    """
    windows = intersect_sets(allowed, free_windows)
    progressions: List[SlotProgression] = []
    for window in windows:
        progressions.extend(slot_progressions(window, size, align))
    return progressions


def count_candidates(progressions: Sequence[SlotProgression]) -> int:
    return sum(p.count for p in progressions)


def iter_candidates(progressions: Sequence[SlotProgression]) -> Iterator[int]:
    for progression in progressions:
        yield from progression


def format_iv(interval: Interval) -> str:
    return "[0x%x, 0x%x)" % interval


def format_hex(value: int, width: int = 4) -> str:
    return "0x%0*x" % (width, value)

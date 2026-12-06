"""半开整数时间区间 ``[start, end)`` 工具。

台架时间以 VCD 时间戳（tick）为整数单位；所有碰撞区间、已录区间、
停录缺口都按半开区间表示，避免端点重复计数。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, List, Optional, Sequence, Tuple


@dataclass(frozen=True, order=True)
class Span:
    """半开区间 ``[start, end)``，端点为整数 tick。"""

    start: int
    end: int

    def __post_init__(self) -> None:
        if self.end < self.start:
            raise ValueError(f"非法区间: [{self.start}, {self.end})")

    @property
    def length(self) -> int:
        """区间覆盖的 tick（拍）数。"""
        return self.end - self.start

    def contains_tick(self, t: int) -> bool:
        """tick ``t`` 对应的拍 ``[t, t+1)`` 是否落在区间内。"""
        return self.start <= t < self.end

    def contains_beat(self, beat_start: int) -> bool:
        return self.start <= beat_start and beat_start + 1 <= self.end

    def intersects(self, other: "Span") -> bool:
        return self.start < other.end and other.start < self.end

    def intersection(self, other: "Span") -> Optional["Span"]:
        lo = max(self.start, other.start)
        hi = min(self.end, other.end)
        if lo < hi:
            return Span(lo, hi)
        return None

    def clamp(self, window: "Span") -> Optional["Span"]:
        return self.intersection(window)

    def to_dict(self) -> dict:
        return {"start": self.start, "end": self.end, "length": self.length}

    @classmethod
    def from_dict(cls, data: Sequence[int] | dict) -> "Span":
        if isinstance(data, dict):
            return cls(int(data["start"]), int(data["end"]))
        return cls(int(data[0]), int(data[1]))

    def __str__(self) -> str:
        return f"[{self.start}, {self.end})"


def merge_spans(spans: Iterable[Span]) -> List[Span]:
    """合并相交或首尾相接的区间，返回按起点排序的不相交区间。"""
    ordered = sorted(spans, key=lambda s: (s.start, s.end))
    merged: List[Span] = []
    for span in ordered:
        if not merged or span.start > merged[-1].end:
            merged.append(Span(span.start, span.end))
        else:
            last = merged[-1]
            merged[-1] = Span(last.start, max(last.end, span.end))
    return merged


def subtract_spans(outer: Span, holes: Iterable[Span]) -> List[Span]:
    """从 ``outer`` 中挖掉 ``holes``，返回剩余的有序区间列表。"""
    remaining = [outer]
    for hole in merge_spans(holes):
        hole = hole.clamp(outer)
        if hole is None:
            continue
        next_remaining: List[Span] = []
        for piece in remaining:
            overlap = piece.intersection(hole)
            if overlap is None:
                next_remaining.append(piece)
                continue
            if piece.start < overlap.start:
                next_remaining.append(Span(piece.start, overlap.start))
            if overlap.end < piece.end:
                next_remaining.append(Span(overlap.end, piece.end))
        remaining = merge_spans(next_remaining)
    return remaining


def spans_from_pairs(pairs: Iterable[Sequence[int]]) -> List[Span]:
    return [Span(int(a), int(b)) for a, b in pairs]


def describe_range(start: int, end: int) -> str:
    """统一的区间文本，例如 ``[10, 14)``。"""
    return f"[{start}, {end})"


def inclusive_instants(start: int, end: int) -> List[int]:
    """闭区间整数时刻列表（用于可能首报时刻集合）。"""
    return list(range(start, end + 1))


def boundary_set(window: Span, *groups: Iterable[int]) -> List[int]:
    """收集区间驱动分析所需的全部边界时刻并排序去重。

    边界包括窗口端点、录制/缺口端点以及各波形信号的变化时刻；
    相邻边界之间状态恒定，因此无需逐 tick 铺格。
    """
    boundaries = {window.start, window.end}
    for group in groups:
        for t in group:
            t = int(t)
            if window.start <= t <= window.end:
                boundaries.add(t)
    return sorted(boundaries)

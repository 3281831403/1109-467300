"""录制台账与封存段（seal）装载。

台账把每个核查段绑定到：

* 一个主 VCD（``vcd``，相对 ``fixtures/`` 目录）；
* 分析窗口 ``window`` 与按实际时间段给出的 ``recorded`` / ``gaps``；
* 该段使用的接线工单版本（``wiring_version``）与表计、门槛；
* 可选的缺录补片（``supplement``）及其覆盖区间。

铁律：**整个封存段只会装一版工单**。``seals`` 中任何同时挂多个
版本的封存尝试都会被判定为同装冲突。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

from .intervals import Span, merge_spans, spans_from_pairs


@dataclass
class SupplementSpec:
    vcd: str
    covers: List[Span]


@dataclass
class SegmentSpec:
    segment_id: str
    kind: str
    vcd: str
    window: Span
    recorded: List[Span]
    gaps: List[Span]
    meter: Optional[str] = None
    wiring_version: Optional[str] = None
    threshold_ticks: Optional[int] = None
    driver_sources: List[str] = field(default_factory=list)
    annotated_events: List[dict] = field(default_factory=list)
    supplement: Optional[SupplementSpec] = None
    note: str = ""

    def __post_init__(self) -> None:
        self.recorded = merge_spans(self.recorded)
        self.gaps = merge_spans(self.gaps)
        if self.supplement is not None:
            self.supplement.covers = merge_spans(self.supplement.covers)

    @property
    def vcd_path(self) -> Path:
        return Path(self.vcd)

    def coverage_at(self, beat_start: int) -> str:
        """返回拍 ``[t,t+1)`` 的录制覆盖状态。

        ``known``：被已录区间完整覆盖；
        ``gap`` ：落在停录缺口内（补片覆盖与否由
        :meth:`supplement_covers_beat` 另判）；
        ``out`` ：窗口内但台账未声明（不参与核查）。
        """
        if any(span.contains_beat(beat_start) for span in self.recorded):
            return "known"
        if any(span.contains_beat(beat_start) for span in self.gaps):
            return "gap"
        return "out"

    def supplement_covers_beat(self, beat_start: int) -> bool:
        if self.supplement is None:
            return False
        return any(span.contains_beat(beat_start) for span in self.supplement.covers)


@dataclass
class SealSpec:
    seal_id: str
    segment_id: str
    receipt_ids: List[str]
    wiring_version: Optional[str] = None
    wiring_versions: List[str] = field(default_factory=list)
    note: str = ""

    @property
    def has_version_conflict(self) -> bool:
        return len(self.wiring_versions) > 1 or (
            bool(self.wiring_versions) and self.wiring_version is not None
        )


class RecordingManifest:
    def __init__(self, base_dir: Path, data: dict):
        self.base_dir = base_dir
        self.data = data
        self.segments: Dict[str, SegmentSpec] = {}
        for raw in data.get("segments", []):
            supp = raw.get("supplement")
            segment = SegmentSpec(
                segment_id=raw["segment_id"],
                kind=raw.get("kind", ""),
                vcd=raw["vcd"],
                window=Span.from_dict(raw["window"]),
                recorded=spans_from_pairs(raw.get("recorded", [])),
                gaps=spans_from_pairs(raw.get("gaps", [])),
                meter=raw.get("meter"),
                wiring_version=raw.get("wiring_version"),
                threshold_ticks=raw.get("threshold_ticks"),
                driver_sources=list(raw.get("driver_sources", [])),
                annotated_events=list(raw.get("annotated_events", [])),
                supplement=(
                    SupplementSpec(
                        vcd=supp["vcd"],
                        covers=spans_from_pairs(supp.get("covers", [])),
                    )
                    if supp
                    else None
                ),
                note=raw.get("note", ""),
            )
            self.segments[segment.segment_id] = segment
        self.seals: Dict[str, SealSpec] = {}
        for raw in data.get("seals", []):
            seal = SealSpec(
                seal_id=raw["seal_id"],
                segment_id=raw["segment_id"],
                receipt_ids=list(raw.get("receipt_ids", [])),
                wiring_version=raw.get("wiring_version"),
                wiring_versions=list(raw.get("wiring_versions", [])),
                note=raw.get("note", ""),
            )
            self.seals[seal.seal_id] = seal

    @classmethod
    def load(cls, manifest_path: str | Path) -> "RecordingManifest":
        path = Path(manifest_path)
        data = json.loads(path.read_text(encoding="utf-8"))
        return cls(path.parent, data)

    def resolve_vcd(self, relative: str) -> Path:
        return (self.base_dir / relative).resolve()

    def segment(self, segment_id: str) -> SegmentSpec:
        if segment_id not in self.segments:
            raise KeyError(f"台账中没有封存段: {segment_id}")
        return self.segments[segment_id]

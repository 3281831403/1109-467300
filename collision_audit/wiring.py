"""接线工单：视图引用原位、位段方向与取反。

工单 JSON 的每个版本（``WO-V1`` / ``WO-V2`` / ...）声明若干表计，
每个表计有若干驱动路径（path）。每条路径必须写清：

* ``vcd_reference``：VCD 中 ``$var`` 的完整人类可读引用，含位段，
  例如 ``bench.B[3:0]``（与 vcdvcd ``references_to_ids`` 的键一致）；
* ``in_place_bit``：视图引用的**原位**，即位段内的逻辑位序号
  （``[3:0]`` 中 ``0`` 指 LSB）；标量信号为 ``null``；
* ``segment``：VCD 声明的位段文本，如 ``"[3:0]"``；
* ``direction``：位段方向——
  - ``"desc"``： dump 二进制串字符顺序对应声明位段从高到低
    （``[3:0]`` 时字符 i 对应位 ``3-i``，Icarus/常规 Verilog dump）；
  - ``"asc"``：字符顺序对应声明位段从低到高（``[0:3]`` 时字符 i
    对应位 ``0+i``）；
* ``invert``：该路径在工单接线中是否取反（第二版 T 路为 ``true``）。

高阻 ``z`` / 未知 ``x`` 不是有效驱动，取反只作用于稳定的 ``0/1``。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

VALID_DRIVE_VALUES = ("0", "1")
INVALID_DRIVE_VALUES = ("z", "Z", "x", "X")

_RANGE_RE = re.compile(r"\[\s*(-?\d+)\s*:\s*(-?\d+)\s*\]")


class WorkOrderError(ValueError):
    """工单结构或引用非法。"""


@dataclass(frozen=True)
class PathMapping:
    """一条驱动路径的接线映射。"""

    path_id: str
    role: str
    view_ref: str
    vcd_reference: str
    in_place_bit: Optional[int]
    segment: Optional[str]
    direction: Optional[str]
    invert: bool
    note: str = ""

    @property
    def is_vector_tap(self) -> bool:
        return self.in_place_bit is not None

    def char_index(self, value_width: int) -> int:
        """把原位逻辑位号换算成 vcdvcd 向量值字符串中的字符下标。"""
        if self.in_place_bit is None:
            return 0
        if not self.segment or not self.direction:
            raise WorkOrderError(
                f"路径 {self.path_id} 声明了原位 bit={self.in_place_bit}，"
                "却缺少 segment/direction"
            )
        match = _RANGE_RE.search(self.segment)
        if not match:
            raise WorkOrderError(f"路径 {self.path_id} 的位段无法解析: {self.segment!r}")
        left, right = int(match.group(1)), int(match.group(2))
        if self.direction == "desc":
            high, low = max(left, right), min(left, right)
            if not (low <= self.in_place_bit <= high):
                raise WorkOrderError(
                    f"路径 {self.path_id} 原位 {self.in_place_bit} "
                    f"越出位段 {self.segment}"
                )
            return high - self.in_place_bit
        if self.direction == "asc":
            low, high = min(left, right), max(left, right)
            if not (low <= self.in_place_bit <= high):
                raise WorkOrderError(
                    f"路径 {self.path_id} 原位 {self.in_place_bit} "
                    f"越出位段 {self.segment}"
                )
            return self.in_place_bit - low
        raise WorkOrderError(
            f"路径 {self.path_id} 的位段方向非法: {self.direction!r} "
            "（只支持 desc/asc）"
        )

    def extract_raw_bit(self, raw_value: str) -> str:
        """从 vcdvcd 读到的原始值字符串中取出本路径原位的原始电平。

        向量值不带 ``b`` 前缀（vcdvcd 已剥掉），可能含 ``0/1/x/z``。
        """
        if raw_value is None or raw_value == "":
            return "x"
        if not self.is_vector_tap:
            bit = raw_value[0]
        else:
            idx = self.char_index(len(raw_value))
            if idx >= len(raw_value):
                raise WorkOrderError(
                    f"路径 {self.path_id} 原位映射字符下标 {idx} 超出值 "
                    f"{raw_value!r}（宽度 {len(raw_value)}）"
                )
            bit = raw_value[idx]
        if bit == "Z":
            bit = "z"
        if bit == "X":
            bit = "x"
        return bit

    def map_value(self, raw_value: str) -> str:
        """取位 + 按工单取反后的有效驱动值（``0/1/z/x``）。"""
        bit = self.extract_raw_bit(raw_value)
        if self.invert and bit in VALID_DRIVE_VALUES:
            return "1" if bit == "0" else "0"
        return bit

    def to_dict(self) -> dict:
        return {
            "path_id": self.path_id,
            "role": self.role,
            "view_ref": self.view_ref,
            "vcd_reference": self.vcd_reference,
            "in_place_bit": self.in_place_bit,
            "segment": self.segment,
            "direction": self.direction,
            "invert": self.invert,
            "note": self.note,
        }


@dataclass
class MeterWiring:
    meter_id: str
    bus_id: str
    paths: List[PathMapping] = field(default_factory=list)
    threshold_ticks: Optional[int] = None

    def path(self, path_id: str) -> PathMapping:
        for p in self.paths:
            if p.path_id == path_id:
                return p
        raise KeyError(f"工单中找不到路径 {path_id}（表 {self.meter_id}）")

    def to_dict(self) -> dict:
        return {
            "meter_id": self.meter_id,
            "bus_id": self.bus_id,
            "threshold_ticks": self.threshold_ticks,
            "paths": [p.to_dict() for p in self.paths],
        }


@dataclass
class WorkOrderVersion:
    version_id: str
    meters: Dict[str, MeterWiring] = field(default_factory=dict)
    issued_for: str = ""

    def meter(self, meter_id: str) -> MeterWiring:
        if meter_id not in self.meters:
            raise KeyError(f"工单版本 {self.version_id} 不含表计 {meter_id}")
        return self.meters[meter_id]

    def to_dict(self) -> dict:
        return {
            "version_id": self.version_id,
            "issued_for": self.issued_for,
            "meters": {mid: m.to_dict() for mid, m in self.meters.items()},
        }


class WorkOrderBook:
    """全部接线工单版本。"""

    def __init__(self, versions: Dict[str, WorkOrderVersion], source_path: Optional[Path] = None):
        self.versions = versions
        self.source_path = source_path

    @classmethod
    def load(cls, path: str | Path) -> "WorkOrderBook":
        path = Path(path)
        data = json.loads(path.read_text(encoding="utf-8"))
        versions: Dict[str, WorkOrderVersion] = {}
        for version_id, vdata in data["versions"].items():
            meters: Dict[str, MeterWiring] = {}
            for meter_id, mdata in vdata["meters"].items():
                paths = [
                    PathMapping(
                        path_id=p["path_id"],
                        role=p.get("role", ""),
                        view_ref=p["view_ref"],
                        vcd_reference=p["vcd_reference"],
                        in_place_bit=p.get("in_place_bit"),
                        segment=p.get("segment"),
                        direction=p.get("direction"),
                        invert=bool(p.get("invert", False)),
                        note=p.get("note", ""),
                    )
                    for p in mdata["paths"]
                ]
                meters[meter_id] = MeterWiring(
                    meter_id=meter_id,
                    bus_id=mdata["bus_id"],
                    paths=paths,
                    threshold_ticks=mdata.get("threshold_ticks"),
                )
            versions[version_id] = WorkOrderVersion(
                version_id=version_id,
                meters=meters,
                issued_for=vdata.get("issued_for", ""),
            )
        return cls(versions, source_path=path)

    def version(self, version_id: str) -> WorkOrderVersion:
        if version_id not in self.versions:
            raise KeyError(f"接线工单版本不存在: {version_id}")
        return self.versions[version_id]

    def validate_references(self, known_refs: set[str]) -> List[str]:
        """核对工单引用的 VCD 引用都能在波形中找到，返回问题列表。"""
        problems: List[str] = []
        for v in self.versions.values():
            for meter in v.meters.values():
                for p in meter.paths:
                    if p.vcd_reference not in known_refs:
                        problems.append(
                            f"[{v.version_id}/{meter.meter_id}/{p.path_id}] "
                            f"VCD 引用不存在: {p.vcd_reference}"
                        )
        return problems

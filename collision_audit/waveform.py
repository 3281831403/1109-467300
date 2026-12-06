"""波形读取层：用 vcdvcd 解析 VCD，并支持缺录补片。

主记录与补片都是标准 VCD。补片只覆盖台账声明的缺口区间；
取数仍走 vcdvcd 的 ``Signal[time]`` 保持语义（``#t`` 事件落定后
的值在 ``t`` 时刻生效，区间 ``[t, t+1)`` 持该值）。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional

from vcdvcd import VCDVCD

from .wiring import PathMapping


@dataclass
class RawSample:
    raw_value: Optional[str]
    source: str  # "primary" 或补片文件名
    vcd_file: str


class WaveformBundle:
    """一个封存段主波形 + 若干缺录补片。"""

    def __init__(self, primary_path: str | Path, supplement_paths: Optional[List[str | Path]] = None):
        self.primary_path = Path(primary_path)
        self.primary = VCDVCD(str(self.primary_path))
        self.supplements: Dict[str, VCDVCD] = {}
        self.supplement_paths: Dict[str, Path] = {}
        for sp in supplement_paths or []:
            path = Path(sp)
            self.supplements[str(path)] = VCDVCD(str(path))
            self.supplement_paths[str(path)] = path

    @property
    def known_references(self) -> set[str]:
        return set(self.primary.references_to_ids.keys())

    def signal_tv_times(self, reference: str, source: str = "primary") -> List[int]:
        vcd = self.primary if source == "primary" else self.supplements[source]
        return [t for t, _v in vcd[reference].tv]

    def sample(self, mapping: PathMapping, t: int, source: str = "primary") -> RawSample:
        """在 tick ``t``（该拍起点、事件已落定）取路径原始值。

        ``source`` 为 ``"primary"`` 或补片在 ``supplements`` 中的键
        （补片 VCD 的绝对路径字符串）。
        """
        if source == "primary":
            vcd = self.primary
            file_name = self.primary_path.name
            label = "primary"
        else:
            if source not in self.supplements:
                raise KeyError(f"未知补片来源: {source}")
            vcd = self.supplements[source]
            file_name = self.supplement_paths[source].name
            label = f"supplement:{file_name}"
        signal = vcd[mapping.vcd_reference]
        return RawSample(raw_value=signal[t], source=label, vcd_file=file_name)

    def map_at(self, mapping: PathMapping, t: int, source: str = "primary"):
        sample = self.sample(mapping, t, source)
        return sample, mapping.map_value(sample.raw_value or "x")

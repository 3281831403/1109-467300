#!/usr/bin/env python3
"""按题面时间段生成核查用 VCD 夹具（确定性、可重复）。

生成的波形不是“另一个答案”，而是把题面明确给出的时间段编码成
vcdvcd 可解析的标准 VCD，用于端到端核验本包的判定规则：

* ``stable_b0.vcd``                  回执稳定段：B[3:0]=b1010 稳定，
                                     工单引用原位 bit0 = 0；ZERO 恒 0；
* ``case_switch.vcd``                碰撞 [10,12)+[12,14)，t=12 换
                                     DRV_A→DRV_B 但总线不解除，门槛 3；
* ``case_highz.vcd``                 [12,13) 被引用原位明确高阻，解除；
* ``case_gap.vcd``                   [12,13) 缺录（文件中无 #12），
                                     前段 [10,12)、后段 [13,15) 撞；
* ``case_gap_supplement_highz.vcd``  缺拍补片：[12,13) 明确高阻。

运行：``.venv/bin/python tools/build_fixtures.py``
"""

from __future__ import annotations

from pathlib import Path
from typing import Dict, List, Sequence, Tuple

ROOT = Path(__file__).resolve().parent.parent
WAVE_DIR = ROOT / "fixtures" / "waveforms"

HEADER = """$date
\t2026-12-07 GSB1109-PERSONAL-62807 fixture generator
$end
$version
\tcollision-audit-fixtures 1.0
$end
$timescale
\t1s
$end
$scope module bench $end
"""

FOOTER_SCOPE = """$upscope $end
$enddefinitions $end
"""


def write_vcd(
    filename: str,
    signals: Sequence[Tuple[str, str, int, str]],
    initial: Dict[str, str],
    events: Sequence[Tuple[int, Dict[str, str]]],
) -> Path:
    """写一个最小合法 VCD。

    signals: (identifier_code, var_type, size, reference_name_with_range)
    initial/events 的值：向量给裸二进制串（如 ``"01"``、``"0z"``），
    标量给 ``"0"/"1"/"z"``。
    """
    lines: List[str] = [HEADER.rstrip("\n")]
    for code, var_type, size, name in signals:
        lines.append(f"$var wire {size} {code} {name} $end")
    lines.append(FOOTER_SCOPE.rstrip("\n"))
    lines.append("#0")
    lines.append("$dumpvars")
    for code, _vtype, size, _name in signals:
        value = initial[code]
        if size > 1:
            lines.append(f"b{value} {code}")
        else:
            lines.append(f"{value}{code}")
    lines.append("$end")
    for t, changes in sorted(events, key=lambda e: e[0]):
        lines.append(f"#{t}")
        for code, value in changes.items():
            size = next(s[2] for s in signals if s[0] == code)
            if size > 1:
                lines.append(f"b{value} {code}")
            else:
                lines.append(f"{value}{code}")
    path = WAVE_DIR / filename
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


# 回执稳定段：B[3:0] 恒为 b1010（bit3=1,bit2=0,bit1=1,bit0=0），
# 工单按 [3:0] desc 取原位 bit0（最右字符）=> 稳定 0。
STABLE_SIGNALS = [
    ("!", "wire", 4, "B [3:0]"),
    ('"', "wire", 1, "ZERO"),
]


def build_stable() -> Path:
    return write_vcd(
        "stable_b0.vcd",
        STABLE_SIGNALS,
        initial={"!": "1010", '"': "0"},
        events=[(24, {})],  # 仅给一个结束时间戳，状态全程稳定
    )


# 时长判例共用信号：
#   ! = X[1:0] 活动总线视图（工单取原位 bit0，[1:0] desc => 最右字符）
#   " = ZERO    固定 0 路
#   # = DRV_A   实际驱动线 A
#   $ = DRV_B   实际驱动线 B
CASE_SIGNALS = [
    ("!", "wire", 2, "X [1:0]"),
    ('"', "wire", 1, "ZERO"),
    ("#", "wire", 1, "DRV_A"),
    ("$", "wire", 1, "DRV_B"),
]

CASE_INITIAL = {"!": "00", '"': "0", "#": "z", "$": "z"}


def build_switch() -> Path:
    """碰撞 [10,12) 与 [12,14)，12 换驱动线但总线不解除。"""
    events = [
        (10, {"!": "01", "#": "1"}),       # X 原位 bit0=1；A 驱动
        (12, {"#": "z", "$": "1"}),        # 12 换线：A 释放、B 顶住；X 仍 01
        (14, {"!": "00", "$": "z"}),       # 14 真正解除
    ]
    return write_vcd("case_switch.vcd", CASE_SIGNALS, CASE_INITIAL, events)


def build_highz() -> Path:
    """[12,13) 明确高阻解除；其后 [13,14) 短碰撞。"""
    events = [
        (10, {"!": "01", "#": "1"}),
        (12, {"!": "0z", "#": "z"}),       # 被引用原位 bit0 = z（高阻）
        (13, {"!": "01", "$": "1"}),       # 13 恢复碰撞，B 驱动
        (14, {"!": "00", "$": "z"}),       # 14 解除
    ]
    return write_vcd("case_highz.vcd", CASE_SIGNALS, CASE_INITIAL, events)


def build_gap() -> Path:
    """[12,13) 缺录：文件中没有 #12；13 恢复录制时后段碰撞 [13,15)。"""
    events = [
        (10, {"!": "01", "#": "1"}),       # 已证前段 [10,12)
        # 注意：刻意没有 #12 —— 这一拍停录
        (13, {"!": "01", "#": "z", "$": "1"}),  # 恢复录制：后段 [13,15)
        (15, {"!": "00", "$": "z"}),       # 15 解除，后段恰为两拍
    ]
    return write_vcd("case_gap.vcd", CASE_SIGNALS, CASE_INITIAL, events)


def build_gap_supplement() -> Path:
    """缺拍补片：覆盖 [12,13)，证明该拍明确高阻。"""
    events = [
        (12, {"!": "0z", "#": "z"}),       # 补录到的高阻拍
        (13, {"!": "01", "$": "1"}),       # 与主记录 13 之后状态衔接
    ]
    return write_vcd(
        "case_gap_supplement_highz.vcd",
        CASE_SIGNALS,
        CASE_INITIAL,
        events,
    )


def main() -> None:
    paths = [
        build_stable(),
        build_switch(),
        build_highz(),
        build_gap(),
        build_gap_supplement(),
    ]
    for p in paths:
        print(f"wrote {p.relative_to(ROOT)} ({p.stat().st_size} bytes)")

    try:
        from vcdvcd import VCDVCD
    except ImportError:
        print("vcdvcd 未安装，跳过解析自检（用 .venv/bin/python 运行可自检）")
        return
    for p in paths:
        vcd = VCDVCD(str(p))
        print(
            f"check {p.name}: refs={len(vcd.references_to_ids)} "
            f"endtime={vcd.endtime} sigs={vcd.signals}"
        )


if __name__ == "__main__":
    main()

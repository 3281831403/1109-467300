"""Canonical worked case for GSB1109-PERSONAL-62762.

This is the "本机模拟设置、控制调用和物理发送的小例" requested by the brief.
It encodes a deterministic weighing-link incident whose structure matches every
anchor in the question:

* two outbound stalls -- one from a host control call (TCOOFF) and one from a
  peer XOFF(0x13) while ``xonxoff=True`` (IXON);
* one PySerial settings change (``xonxoff: True -> False``) with a modification
  receipt; ``TCSANOW`` does not flush queues;
* a short command/poll batch whose bytes sit in the host send buffer across the
  settings/pause gap (the "几个字刚好分在这个空档");
* the old program's resume (TCOON) racing a still-active peer pause latch;
* the registered WS-720 rule that resets the device RX FIFO when the new link
  configuration is applied -- an invisible-to-the-wire sink that creates the
  irreducible two-timeline ambiguity (clear hits the in-flight trailing frame
  versus the FIFO already drained it).

The candidate schedules enumerate the legal relative orderings of the gap
events.  The reconciler filters them against the archived wire record at the
resolution of the explicit sampling windows.
"""

from __future__ import annotations

import itertools
from pathlib import Path

from .model import Archive, Fragment, SampleWindow, Settings, Direction

CASE_ID = "GSB1109-PERSONAL-62762"
REGISTRY_ID = "WS-720"
HORIZON = 260
CONFIG_FRAGMENT_IDS = {"SEG-CFG-A", "SEG-CFG-B"}

# Sampling rounds with explicit start/end points.  GAP is the marker-bounded
# operational interval between R2-END (tick 88) and R3-START (tick 140) where
# the settings change and the control calls happen.
WINDOWS = [
    SampleWindow("R1", 0, 40, "采样第一轮（正常出仓）", "round"),
    SampleWindow("R2", 40, 88, "采样第二轮（对端 XOFF 暂停）", "round"),
    SampleWindow("GAP", 88, 140, "设置/暂停空档（R2 止点—R3 起点之间）", "gap"),
    SampleWindow("R3", 140, 188, "采样第三轮（延迟字节在下一采样轮出线）", "round"),
    SampleWindow("R4", 188, 236, "采样第四轮（恢复后正常）", "round"),
]

ORIGINAL_SETTINGS = Settings(
    port="/dev/tty.usbserial-WS720",
    baudrate=9600,
    bytesize=8,
    parity="N",
    stopbits=1,
    timeout=1.0,
    write_timeout=None,
    xonxoff=True,
    rtscts=False,
    dsrdtr=False,
)

# Fixed write / device-send schedule.  ``write_returned`` is exactly what the
# collection program logged from PySerial's write() return value; in blocking
# mode PySerial returns the full byte count handed to os.write, which is the
# kernel queue acceptance -- not the wire count.
FRAGMENTS = [
    Fragment("SEG-Q1", Direction.H2D, b"Q1\r\n", written_tick=2, write_returned=4, kind="poll"),
    Fragment("RDG-1", Direction.D2H, b"W,00012.34,kg,ST\r\n", written_tick=6, kind="reading"),
    Fragment("SEG-Q2", Direction.H2D, b"Q2\r\n", written_tick=42, write_returned=4, kind="poll"),
    Fragment("RDG-2", Direction.D2H, b"W,00018.72,kg,ST\r\n", written_tick=46, kind="reading"),
    # Configuration command split by the program into two original write
    # chunks; together they form "SET FLOW XOFF=0\r\n".
    Fragment("SEG-CFG-A", Direction.H2D, b"SET FLOW", written_tick=70, write_returned=8, kind="command"),
    Fragment("SEG-CFG-B", Direction.H2D, b" XOFF=0\r\n", written_tick=74, write_returned=9, kind="command"),
    # Next poll submitted while the batch is still queued; its four bytes
    # trail the config command and straddle the GAP/R3 sample boundary.
    Fragment("SEG-Q3", Direction.H2D, b"Q3\r\n", written_tick=78, write_returned=4, kind="poll"),
    Fragment("RDG-3", Direction.D2H, b"W,00024.05,kg,ST\r\n", written_tick=142, kind="reading"),
    Fragment("SEG-Q4", Direction.H2D, b"Q4\r\n", written_tick=192, write_returned=4, kind="poll"),
    Fragment("RDG-4", Direction.D2H, b"W,00031.90,kg,ST\r\n", written_tick=196, kind="reading"),
]

# Anchors whose timing is pinned by the retained logs.
FIXED_OPS = [
    {"tick": 66, "kind": "dev_xoff", "order": 0, "anchor": "peer_pause",
     "note": "R2 内收到对端暂停指令 XOFF(0x13)，xonxoff=True 时由 IXON 挂起主机出站"},
    {"tick": 96, "kind": "host_tcooff", "order": 0, "anchor": "local_pause",
     "note": "GAP 内本机控制调用 set_output_flow_control(False)->TCOOFF"},
]

# The three host/link gap events are placed at three ordered byte-slot points;
# a permutation decides which event occupies which point.  Fixed anchors
# (peer XOFF @66, local TCOOFF @96) precede all of them.
GAP_SLOT_TICKS = (106, 122, 138)
HOST_GAP_EVENTS = [
    {"key": "peer_xon", "kind": "dev_xon",
     "desc": "对端 XON(0x11) 恢复指令（若此刻 xonxoff 仍为 True 则被 IXON 截获）"},
    {"key": "host_resume", "kind": "host_tcoon",
     "desc": "旧程序调用恢复 TCOON（只清本机锁存，可能仍被对端锁存）"},
    {"key": "settings_change", "kind": "host_reconfigure",
     "changes": {"xonxoff": False}, "receipt_id": "CFG-RCPT-01",
     "call": "ser.xonxoff=False -> xonxoff setter -> SerialBase._reconfigure_port -> termios.tcsetattr(TCSANOW)",
     "wall_ts": "2026-12-06T03:07:11.418Z",
     "desc": "一次更改设置：xonxoff True->False，留 PySerial 修改回执，TCSANOW 不清队列"},
]

# Device apply/clear placements.  Both are legal after the config frame has
# crossed; they differ in whether the registered RX-FIFO reset catches the
# trailing Q3 frame while it is still partially queued.  Under the reference
# host ordering Q3's four bytes cross at ticks 139..142.
APPLY_VARIANTS = [
    {"key": "apply_clear_hit", "tick": 142,
     "label": "设备应用配置即刻清缓：复位命中在途 Q3 的前 3 字节",
     "note": "CFG 帧 130-138 收齐并被协议任务挂起；Q3 的 Q/3/CR 于 139-141 到达、LF 于 142 才到；142 拍先执行清缓，Q3[0:3] 被 CLR-DEV-RX-ON-CFG-APPLY 丢弃，仅 LF 随后到达"},
    {"key": "apply_clear_miss", "tick": 146,
     "label": "设备清缓滞后：Q3 完整帧已被协议任务取走",
     "note": "Q3 完整帧于 142 收齐并在当拍被设备协议任务消费；146 应用配置时 RX FIFO 无普通残留，登记清缓不丢任何字节"},
]

# The host ordering that materialises the retained archive (the order the
# records are consistent with at sample resolution).
REFERENCE_HOST_PERMUTATION = ("peer_xon", "host_resume", "settings_change")
REFERENCE_APPLY = "apply_clear_miss"


def build_archive() -> Archive:
    return Archive(
        case_id=CASE_ID,
        title="称重机两停与设置空档：真正出线读数段核对",
        registry_id=REGISTRY_ID,
        settings_original=ORIGINAL_SETTINGS,
        windows=WINDOWS,
        fragments=FRAGMENTS,
        notes=[
            "盘上串口记录为物理线路抽丝记录，含 H→D 与 D→H 两个方向的实际字节及 R1..R4 明确采样起止点。",
            "采集程序只登记每次 write() 的返回个数（write_audit），等于内核队列接受数，不代表字节已出线或被设备应答。",
            "PySerial 原设置 xonxoff=True；空档内一次修改为 xonxoff=False，回执 CFG-RCPT-01 显示 TCSANOW 且未清队列。",
            "XON(0x11)/XOFF(0x13) 在 xonxoff=True 段被行规程截获；xonxoff=False 段同样字节按普通数据处理。",
        ],
    )


def _host_ops(permutation: tuple[str, ...]) -> list[dict]:
    """Place the three host gap events at ordered slots per permutation."""
    event_by_key = {event["key"]: event for event in HOST_GAP_EVENTS}
    ops = [dict(op) for op in FIXED_OPS]
    for position, key in enumerate(permutation):
        event = event_by_key[key]
        tick = GAP_SLOT_TICKS[position]
        op = {"tick": tick, "kind": event["kind"], "order": position,
              "gap_key": key, "desc": event["desc"]}
        if "changes" in event:
            op["changes"] = event["changes"]
            op["receipt_id"] = event["receipt_id"]
            op["call"] = event["call"]
            op["wall_ts"] = event["wall_ts"]
        ops.append(op)
    ops.sort(key=lambda op: (op["tick"], op.get("order", 0)))
    return ops


def candidate_schedules() -> list[dict]:
    """Every legal candidate: 6 host gap orderings x 2 device clear placements."""
    candidates: list[dict] = []
    keys = [event["key"] for event in HOST_GAP_EVENTS]
    for perm in itertools.permutations(keys):
        host_ops = _host_ops(perm)
        host_ticks = {op["gap_key"]: op["tick"] for op in host_ops if op.get("gap_key")}
        for variant in APPLY_VARIANTS:
            ops = host_ops + [{
                "tick": variant["tick"], "kind": "dev_apply_cfg", "order": 9,
                "gap_key": "device_apply_cfg", "apply_variant": variant["key"],
                "desc": variant["label"],
            }]
            ops.sort(key=lambda op: (op["tick"], op.get("order", 0)))
            timeline_id = f"ORD-{'-'.join(k[:4] for k in perm)}__{variant['key']}"
            candidates.append({
                "timeline_id": timeline_id,
                "host_permutation": list(perm),
                "apply_variant": variant["key"],
                "apply_tick": variant["tick"],
                "ops": ops,
                "host_ticks": host_ticks,
                "apply_label": variant["label"],
                "apply_note": variant["note"],
                "legal": True,
            })
    return candidates


def reference_candidate() -> dict:
    for candidate in candidate_schedules():
        if (tuple(candidate["host_permutation"]) == REFERENCE_HOST_PERMUTATION
                and candidate["apply_variant"] == REFERENCE_APPLY):
            return candidate
    raise RuntimeError("reference candidate missing")


def case_data_dir() -> Path:
    return Path(__file__).resolve().parent.parent / "case_data"

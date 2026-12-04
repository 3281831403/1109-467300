"""Construct 读取 / 写入 / 校验入口的薄封装。

规划器负责“每个物理字节来自哪里”，本模块只做三件事：
1. 用普通 Construct Struct 解析规划产物，确认是标准可 parse 字节；
2. 从解析得到的 Container 再 build 一次，确认 Construct 写入路径复现同一字节；
3. 走 Checksum 的校验入口，并核对每个指针引用与顺读位置。
"""

from dataclasses import dataclass
from typing import List, Optional

from construct import ChecksumError

from .errors import RebuildError
from .model import Plan
from .planner import materialize


@dataclass
class ReferenceCheck:
    pointer: str
    slot_offset: int
    expected_target: int
    actual_target: int
    ok: bool


@dataclass
class RebuildResult:
    data: bytes
    parsed: object
    rebuilt: bytes
    roundtrip_equal: bool
    checksum_ok: bool
    checksum_digest: Optional[bytes]
    references: List[ReferenceCheck]
    inline_positions: dict
    pending: List[str]
    plan: Plan


def _check_reference(plan: Plan, parsed, pointer_name: str, slot_lookup) -> ReferenceCheck:
    slot_offset = slot_lookup[pointer_name]
    actual = getattr(parsed, pointer_name)
    expected = plan.pointer_values[pointer_name]
    return ReferenceCheck(
        pointer=pointer_name,
        slot_offset=slot_offset,
        expected_target=expected,
        actual_target=actual,
        ok=actual == expected,
    )


def rebuild_record(spec, fmt, plan: Plan, slot_lookup: dict,
                   inline_names=(), checksum_name: Optional[str] = None) -> RebuildResult:
    """完整重建入口：规划产物 -> Construct parse -> Construct build -> 校验。"""
    data = bytearray(materialize(plan))

    # 0. 共享物理字节全部确定后，才计算真实校验和并写入其固定字段。
    if spec.checksum is not None:
        cs = spec.checksum
        digest = cs.hashfunc(bytes(data[cs.hashed_range.start:cs.hashed_range.end]))
        if len(digest) != cs.field_range.length:
            raise RebuildError(
                "校验和摘要长度 %d 与字段长度 %d 不符"
                % (len(digest), cs.field_range.length)
            )
        data[cs.field_range.start:cs.field_range.end] = digest
        checksum_digest = digest
    else:
        checksum_digest = None
    data = bytes(data)

    # 1. Construct 读取入口（Checksum 在 parse 内部即完成校验）。
    parsed = fmt.parse(data)

    # 2. Construct 写入入口：从解析容器重新 build，必须逐字节复现。
    rebuilt = fmt.build(parsed)
    if rebuilt != data:
        mismatch = [
            index for index, (a, b) in enumerate(zip(data, rebuilt)) if a != b
        ]
        raise RebuildError(
            "Construct 重建字节与规划产物不一致，差异偏移 %r" % mismatch
        )

    # 3. 再 parse 一次成品，确认写入结果同样通过 Checksum 校验入口。
    checksum_ok = True
    checksum_digest = None
    try:
        reparsed = fmt.parse(rebuilt)
    except ChecksumError:
        checksum_ok = False
        reparsed = None
    if checksum_name is not None and reparsed is not None:
        checksum_digest = getattr(reparsed, checksum_name)

    references = [
        _check_reference(plan, parsed, name, slot_lookup)
        for name in plan.pointer_values
    ]
    bad = [item for item in references if not item.ok]
    if bad:
        raise RebuildError("指针引用核对失败: %r" % bad)

    inline_positions = {
        name: (plan.placement_of(name).range.start,
               plan.placement_of(name).encoded)
        for name in inline_names
    }

    return RebuildResult(
        data=data,
        parsed=parsed,
        rebuilt=rebuilt,
        roundtrip_equal=rebuilt == data,
        checksum_ok=checksum_ok,
        checksum_digest=checksum_digest,
        references=references,
        inline_positions=inline_positions,
        pending=list(plan.pending),
        plan=plan,
    )

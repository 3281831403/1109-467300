"""物理布局规划器。

核心原则：
- 先落已签固定位置字段，再按批准顺序搜索可重定位目标节点；
- 节点内按批准目标区间顺序尝试，后序节点无解时回滚前序选择，
  绝不“各节点独立 build 后按顺序把另一个覆盖”；
- 共享只能发生在物理字节逐字节相同（实际编码字节比对）之后；
- 未用区间只能由明确许可的填充覆盖；
- 材料未给足的字段标记待核，绝不从原始卷暗取缺字；
- 每次批准区间尝试都保留证据，含回滚分支与无解时的冲突明细。
"""

from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional

from .errors import LayoutConflictError, PendingFieldError, RebuildError
from .model import (
    Attempt,
    ByteRange,
    FillGrant,
    Placement,
    Plan,
    PointerField,
    PointerTarget,
    SignedField,
)


def encode_int(value: int, length: int, endian: str) -> bytes:
    order = "little" if endian in ("le", "ul", "little") else "big"
    return int(value).to_bytes(length, order)


@dataclass
class InlineField:
    """顺读位置固定的头内字段（如批号），偏移不可移动。"""

    name: str
    offset: int
    encoded: bytes
    note: str = ""

    @property
    def range(self):
        return ByteRange(self.offset, len(self.encoded))


@dataclass
class ChecksumSpec:
    holder: str
    field_range: ByteRange
    hashed_range: ByteRange
    hashfunc: Callable[[bytes], bytes]
    digest_size: int


@dataclass
class RebuildSpec:
    record_length: int
    signed_fields: List[SignedField] = field(default_factory=list)
    inline_fields: List[InlineField] = field(default_factory=list)
    pointer_fields: List[PointerField] = field(default_factory=list)
    targets: List[PointerTarget] = field(default_factory=list)
    fill_grants: List[FillGrant] = field(default_factory=list)
    checksum: Optional[ChecksumSpec] = None
    pending_fields: List[str] = field(default_factory=list)


class _Coverage:
    def __init__(self, length):
        self._owner: List[Optional[str]] = [None] * length
        self._byte: List[Optional[int]] = [None] * length
        self.length = length

    def owners_of(self, target_range: ByteRange):
        return sorted({
            self._owner[i]
            for i in range(target_range.start, target_range.end)
            if self._owner[i] is not None
        })

    def conflicts(self, target_range: ByteRange, encoded: bytes):
        out = []
        for delta, offset in enumerate(range(target_range.start, target_range.end)):
            current = self._byte[offset]
            if current is not None and current != encoded[delta]:
                out.append((offset, self._owner[offset], current, encoded[delta]))
        return out

    def shared_detail(self, target_range: ByteRange, encoded: bytes):
        detail = []
        for delta, offset in enumerate(range(target_range.start, target_range.end)):
            if self._byte[offset] is not None:
                detail.append((offset, encoded[delta], self._owner[offset]))
        return detail

    def place(self, owner: str, target_range: ByteRange, encoded: bytes):
        touched = []
        for delta, offset in enumerate(range(target_range.start, target_range.end)):
            touched.append((offset, self._owner[offset], self._byte[offset]))
            self._owner[offset] = owner
            self._byte[offset] = encoded[delta]
        return touched

    def restore(self, touched):
        for offset, owner, value in touched:
            self._owner[offset] = owner
            self._byte[offset] = value

    def claim(self, owner: str, target_range: ByteRange):
        touched = []
        for offset in range(target_range.start, target_range.end):
            touched.append((offset, self._owner[offset], self._byte[offset]))
            self._owner[offset] = owner
        return touched

    def empty_cells(self, target_range: ByteRange):
        return [
            offset
            for offset in range(target_range.start, target_range.end)
            if self._byte[offset] is None
        ]

    def uncovered(self):
        return [i for i, value in enumerate(self._byte) if value is None]

    def owners_map(self):
        return dict(enumerate(self._owner))


def _check_bounds(spec: RebuildSpec, target_range: ByteRange, owner: str):
    if target_range.start < 0 or target_range.end > spec.record_length:
        raise RebuildError(
            "字段 %s 的区间 [%d,%d) 超出记录长度 %d"
            % (owner, target_range.start, target_range.end, spec.record_length)
        )


def plan_layout(spec: RebuildSpec) -> Plan:
    coverage = _Coverage(spec.record_length)
    placements: List[Placement] = []
    attempts: List[Attempt] = []
    decisions: List[str] = []
    pointer_values: Dict[str, int] = {}

    pending = list(spec.pending_fields)
    for signed in spec.signed_fields:
        if not signed.encoded:
            pending.append(signed.name)
    for target in spec.targets:
        if not target.encoded:
            pending.append(target.name)
    if pending:
        raise PendingFieldError(
            "字段材料未给足，禁止从原始卷暗取缺字", pending=sorted(set(pending))
        )

    # 1. 已签固定位置字段（如 R，原偏移 16 已签必须保留）。
    for signed in spec.signed_fields:
        target_range = signed.range
        _check_bounds(spec, target_range, signed.name)
        if (
            signed.original_bytes is not None
            and signed.original_bytes != signed.encoded
        ):
            raise RebuildError(
                "字段 %s 的签字编码 %r 与固定位置原字节 %r 不一致"
                % (signed.name, signed.encoded, signed.original_bytes)
            )
        conflicts = coverage.conflicts(target_range, signed.encoded)
        if conflicts:
            raise LayoutConflictError(
                "已签字段 %s 原位置 [%d,%d) 与既有字节冲突"
                % (signed.name, target_range.start, target_range.end),
                attempts=[
                    Attempt(signed.name, target_range.start, 0, False,
                            "已签原位置不可移动", tuple(conflicts))
                ],
            )
        shared = coverage.shared_detail(target_range, signed.encoded)
        coverage.place(signed.name, target_range, signed.encoded)
        for reference in signed.references:
            pointer_values[reference] = signed.original_offset
        placements.append(
            Placement(
                kind="signed",
                owner=signed.name,
                range=target_range,
                encoded=signed.encoded,
                reason="原偏移 %d 已签，固定位置必须保留；%s"
                       % (signed.original_offset, signed.note or "签字取材"),
                shared_with=tuple(sorted({item[2] for item in shared})),
                references=tuple(signed.references),
            )
        )
        decisions.append(
            "signed %s -> [%d,%d) 原位置保留%s"
            % (signed.name, target_range.start, target_range.end,
               "，与 %s 共用相同字节" % ",".join(sorted({item[2] for item in shared}))
               if shared else "")
        )

    # 2. 头内顺读固定字段（批号等，仍在头内原位置）。
    for inline in spec.inline_fields:
        target_range = inline.range
        _check_bounds(spec, target_range, inline.name)
        conflicts = coverage.conflicts(target_range, inline.encoded)
        if conflicts:
            raise LayoutConflictError(
                "顺读字段 %s 固定位置 [%d,%d) 冲突"
                % (inline.name, target_range.start, target_range.end),
                attempts=[
                    Attempt(inline.name, target_range.start, 0, False,
                            "头内顺读位置固定", tuple(conflicts))
                ],
            )
        shared = coverage.shared_detail(target_range, inline.encoded)
        coverage.place(inline.name, target_range, inline.encoded)
        placements.append(
            Placement(
                kind="inline",
                owner=inline.name,
                range=target_range,
                encoded=inline.encoded,
                reason="头内顺读原位置 %d 保留；%s"
                       % (inline.offset, inline.note or "签字取材"),
                shared_with=tuple(sorted({item[2] for item in shared})),
            )
        )

    # 3. 可重定位目标节点：按给定顺序、节点内按批准顺序回溯搜索。
    def search(index: int) -> bool:
        if index == len(spec.targets):
            return True
        target = spec.targets[index]

        if target.reuse_key is not None and not target.targets:
            reused = next(
                (placement for placement in placements
                 if placement.kind == "pointer_target"
                 and placement.owner == target.reuse_key),
                None,
            )
            if reused is None:
                attempts.append(
                    Attempt(target.name, -1, 0, False,
                            "复用键 %s 尚无已落位节点" % target.reuse_key)
                )
                return False
            if reused.encoded != target.encoded:
                raise RebuildError(
                    "节点 %s 声明复用 %s，但实际编码字节不同 %r != %r"
                    % (target.name, target.reuse_key,
                       target.encoded, reused.encoded)
                )
            target_range = reused.range
            conflicts = coverage.conflicts(target_range, target.encoded)
            shared = coverage.shared_detail(target_range, target.encoded)
            if conflicts:
                attempts.append(
                    Attempt(target.name, target_range.start, 0, False,
                            "复用区间出现不同字节 %r" % (conflicts,),
                            conflicts=tuple(conflicts))
                )
                return False
            placement = Placement(
                kind="pointer_target",
                owner=target.name,
                range=target_range,
                encoded=target.encoded,
                reason="复用节点 %s 的物理区间 [%d,%d)，不独立 build、不覆盖"
                       % (reused.owner, target_range.start, target_range.end),
                shared_with=(reused.owner,),
                references=tuple(target.references),
            )
            placements.append(placement)
            for reference in target.references:
                pointer_values[reference] = target_range.start
            attempts.append(
                Attempt(target.name, target_range.start, 0, True,
                        placement.reason, shared_bytes=tuple(shared))
            )
            decisions.append(
                "target %s 复用 %s -> [%d,%d)，引用 %s 同指 %d"
                % (target.name, reused.owner, target_range.start,
                   target_range.end, ",".join(target.references),
                   target_range.start)
            )
            if search(index + 1):
                return True
            placements.pop()
            for reference in target.references:
                pointer_values.pop(reference, None)
            return False

        node_attempts: List[Attempt] = []
        for rank, offset in enumerate(target.targets):
            target_range = ByteRange(offset, target.length)
            _check_bounds(spec, target_range, target.name)
            conflicts = coverage.conflicts(target_range, target.encoded)
            shared = coverage.shared_detail(target_range, target.encoded)
            if conflicts:
                reason = "区间 [%d,%d) 存在不同字节，不能覆盖也不能共用" % (
                    target_range.start, target_range.end)
                node_attempts.append(
                    Attempt(target.name, offset, rank, False, reason,
                            conflicts=tuple(conflicts),
                            shared_bytes=tuple(shared))
                )
                decisions.append(
                    "target %s 尝试批准位置 %d（第%d选择）失败：%s 冲突=%r"
                    % (target.name, offset, rank, reason, conflicts)
                )
                continue
            owners = coverage.owners_of(target_range)
            reason = (
                "区间 [%d,%d) 与 %s 重叠，实际编码逐字节相同，允许共用"
                % (target_range.start, target_range.end, ",".join(owners))
                if owners else
                "区间 [%d,%d) 空闲，直接落位" % (target_range.start, target_range.end)
            )
            touched = coverage.place(target.name, target_range, target.encoded)
            placement = Placement(
                kind="pointer_target",
                owner=target.name,
                range=target_range,
                encoded=target.encoded,
                reason=reason,
                shared_with=tuple(owners),
                references=tuple(target.references),
            )
            placements.append(placement)
            saved_values = {
                reference: pointer_values.get(reference)
                for reference in target.references
            }
            for reference in target.references:
                pointer_values[reference] = offset
            node_attempts.append(
                Attempt(target.name, offset, rank, True, reason,
                        shared_bytes=tuple(shared))
            )
            decisions.append(
                "target %s 暂定 [%d,%d)（批准第%d选择），引用 %s 指向 %d%s"
                % (target.name, target_range.start, target_range.end, rank,
                   ",".join(target.references), offset,
                   "；共用 %s" % ",".join(owners) if owners else "")
            )
            if search(index + 1):
                attempts.extend(node_attempts)
                return True
            coverage.restore(touched)
            placements.pop()
            for reference, old_value in saved_values.items():
                if old_value is None:
                    pointer_values.pop(reference, None)
                else:
                    pointer_values[reference] = old_value
            node_attempts[-1] = Attempt(
                target.name, offset, rank, False,
                reason + "；后续节点无解，回滚该选择",
                conflicts=node_attempts[-1].conflicts,
                shared_bytes=node_attempts[-1].shared_bytes,
            )
            decisions.append(
                "target %s 回滚 [%d,%d)：后续节点在剩余批准区间无解"
                % (target.name, target_range.start, target_range.end)
            )
        attempts.extend(node_attempts)
        return False

    if not search(0):
        raise LayoutConflictError(
            "目标节点存在无可行布局的批准组合，见全部尝试证据",
            attempts=attempts,
        )

    # 4. 头内指针槽位：目标落位后回填批准偏移，槽位本身固定不可移动。
    for pointer in spec.pointer_fields:
        if pointer.name not in pointer_values:
            raise RebuildError(
                "指针 %s 没有任何已落位目标提供偏移值" % pointer.name
            )
        encoded = encode_int(
            pointer_values[pointer.name], pointer.length, pointer.endian
        )
        target_range = pointer.range
        _check_bounds(spec, target_range, pointer.name)
        conflicts = coverage.conflicts(target_range, encoded)
        if conflicts:
            raise LayoutConflictError(
                "指针槽位 %s 固定位置 [%d,%d) 与既有字节冲突: %r"
                % (pointer.name, target_range.start, target_range.end, conflicts),
                attempts=[
                    Attempt(pointer.name, target_range.start, 0, False,
                            "指针槽位已签固定", tuple(conflicts))
                ],
            )
        shared = coverage.shared_detail(target_range, encoded)
        coverage.place(pointer.name, target_range, encoded)
        placements.append(
            Placement(
                kind="pointer",
                owner=pointer.name,
                range=target_range,
                encoded=encoded,
                reason="槽位 %d 已签固定；回填指向 %d（%s）"
                       % (pointer.slot_offset,
                          pointer_values[pointer.name],
                          pointer.note or "目标落位结果"),
                shared_with=tuple(sorted({item[2] for item in shared})),
            )
        )
        decisions.append(
            "pointer %s 槽位[%d,%d) 写入 %r 指向 %d"
            % (pointer.name, target_range.start, target_range.end,
               encoded, pointer_values[pointer.name])
        )

    # 5. 校验和占位：只登记属主，真实摘要在所有共享物理字节确定后计算。
    checksum_range = None
    if spec.checksum is not None:
        checksum_range = spec.checksum.field_range
        _check_bounds(spec, checksum_range, spec.checksum.holder)
        blocked = [
            (offset, coverage._owner[offset])
            for offset in range(checksum_range.start, checksum_range.end)
            if coverage._owner[offset] is not None
        ]
        if blocked:
            raise LayoutConflictError(
                "校验和字段 %s 区间 [%d,%d) 已被占用: %r"
                % (spec.checksum.holder, checksum_range.start,
                   checksum_range.end, blocked)
            )
        coverage.claim(spec.checksum.holder, checksum_range)
        placements.append(
            Placement(
                kind="checksum",
                owner=spec.checksum.holder,
                range=checksum_range,
                encoded=b"",
                reason="校验和字段占位，构建末尾由 Checksum 依据共享后的完整物理字节计算",
            )
        )

    # 6. 明确许可的填充，只允许写入仍无属主的字节；按连续空闲段分别落点。
    for grant in spec.fill_grants:
        _check_bounds(spec, grant.range, "fill")
        blocked = []
        runs = []
        cursor = grant.range.start
        while cursor < grant.range.end:
            if coverage._owner[cursor] is not None:
                blocked.append((cursor, coverage._owner[cursor]))
                cursor += 1
                continue
            start = cursor
            while (cursor < grant.range.end
                   and coverage._owner[cursor] is None):
                cursor += 1
            runs.append(ByteRange(start, cursor - start))
        for run_range in runs:
            encoded = bytes([grant.fill_byte]) * run_range.length
            for offset in range(run_range.start, run_range.end):
                coverage._owner[offset] = "fill:%s" % grant.reason
                coverage._byte[offset] = grant.fill_byte
            placements.append(
                Placement(
                    kind="fill",
                    owner="fill@%d" % run_range.start,
                    range=run_range,
                    encoded=encoded,
                    reason="独立许可填充[%d,%d) byte=0x%02x（%s）；"
                           "许可内已占用跳过 %r"
                           % (run_range.start, run_range.end,
                              grant.fill_byte, grant.reason, blocked),
                    grants=(grant,),
                )
            )
        decisions.append(
            "fill 许可[%d,%d) 0x%02x；空闲段 %r；跳过已占用 %r"
            % (grant.range.start, grant.range.end, grant.fill_byte,
               [(r.start, r.length) for r in runs], blocked)
        )

    uncovered = [
        offset for offset in coverage.uncovered()
        if coverage._owner[offset] is None
    ]
    if uncovered:
        raise RebuildError(
            "物理字节 %r 无任何字段或填充许可覆盖，不能凭空出件" % uncovered
        )

    return Plan(
        record_length=spec.record_length,
        placements=placements,
        attempts=attempts,
        pointer_values=dict(pointer_values),
        coverage=coverage.owners_map(),
        fill_grants=list(spec.fill_grants),
        checksum_range=checksum_range,
        checksum_holder=spec.checksum.holder if spec.checksum else None,
        pending=sorted(set(pending)),
        decisions=decisions,
    )


def materialize(plan: Plan) -> bytes:
    """按规划把每个物理字节写出一次，校验和字节留待 Construct 计算。"""
    buffer = bytearray(plan.record_length)
    written = [False] * plan.record_length
    for placement in plan.placements:
        if placement.kind == "checksum":
            continue
        for delta, offset in enumerate(
            range(placement.range.start, placement.range.end)
        ):
            if written[offset]:
                existing = buffer[offset]
                if existing != placement.encoded[delta]:
                    raise RebuildError(
                        "物理字节 %d 被写入不同值 0x%02x != 0x%02x"
                        % (offset, existing, placement.encoded[delta])
                    )
                continue
            buffer[offset] = placement.encoded[delta]
            written[offset] = True
    missing = [i for i, flag in enumerate(written) if not flag]
    if plan.checksum_range is not None:
        checksum_cells = set(
            range(plan.checksum_range.start, plan.checksum_range.end)
        )
        missing = [i for i in missing if i not in checksum_cells]
    if missing:
        raise RebuildError("存在未写出字节: %r" % missing)
    return bytes(buffer)

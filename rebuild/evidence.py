"""把规划证据渲染成验收台可直接审阅的文本。"""


def _hex(data: bytes) -> str:
    return data.hex(" ") if data else "(空)"


def evidence_report(plan, result=None) -> str:
    lines = []
    lines.append("记录长度: %d 字节" % plan.record_length)
    lines.append("")
    lines.append("== 物理字节属主 ==")
    for offset in range(plan.record_length):
        owner = plan.coverage[offset]
        lines.append("  [%2d] %s" % (offset, owner))
    lines.append("")
    lines.append("== 落点与取材证据 ==")
    for placement in plan.placements:
        lines.append(
            "- %s [%d,%d) owner=%s bytes=%s"
            % (placement.kind, placement.range.start, placement.range.end,
               placement.owner, _hex(placement.encoded))
        )
        lines.append("    理由: %s" % placement.reason)
        if placement.shared_with:
            lines.append("    共用: %s" % ", ".join(placement.shared_with))
        if placement.references:
            lines.append("    引用: %s" % ", ".join(placement.references))
    lines.append("")
    lines.append("== 批准区间尝试（含回滚/无解证据） ==")
    for attempt in plan.attempts:
        flag = "可行" if attempt.feasible else "不可行"
        lines.append(
            "- %s 目标=%d 批准序=%d %s: %s"
            % (attempt.owner, attempt.target, attempt.approved_rank, flag,
               attempt.reason)
        )
        if attempt.conflicts:
            for offset, owner, current, wanted in attempt.conflicts:
                lines.append(
                    "    冲突 @%d 属主=%s 现有=0x%02x 申请=0x%02x"
                    % (offset, owner, current, wanted)
                )
        if attempt.shared_bytes:
            for offset, wanted, owner in attempt.shared_bytes:
                lines.append(
                    "    重叠 @%d 申请字节=0x%02x 现属主=%s（逐字节核对后才允许共用）"
                    % (offset, wanted, owner)
                )
    lines.append("")
    lines.append("== 指针回填 ==")
    for name, offset in sorted(plan.pointer_values.items()):
        lines.append("  %s -> %d" % (name, offset))
    if plan.checksum_range is not None:
        lines.append("")
        lines.append(
            "== 校验和字段 [%d,%d) holder=%s（共享物理字节全部确定后计算） =="
            % (plan.checksum_range.start, plan.checksum_range.end,
               plan.checksum_holder)
        )
    if result is not None:
        lines.append("")
        lines.append("== Construct 入口核对 ==")
        lines.append("  parse/build 往返一致: %s" % result.roundtrip_equal)
        lines.append("  Checksum 校验通过: %s" % result.checksum_ok)
        if result.checksum_digest is not None:
            lines.append("  摘要: %s" % _hex(result.checksum_digest))
        for reference in result.references:
            lines.append(
                "  引用 %s 槽位%d 期望->%d 实读->%d %s"
                % (reference.pointer, reference.slot_offset,
                   reference.expected_target, reference.actual_target,
                   "OK" if reference.ok else "FAIL")
            )
        for name, (offset, encoded) in sorted(result.inline_positions.items()):
            lines.append(
                "  顺读 %s 仍在头内原位置 %d, 字节=%s"
                % (name, offset, _hex(encoded))
            )
    if plan.pending:
        lines.append("")
        lines.append("== 待核字段（材料未给足，未从原卷暗取） ==")
        for name in plan.pending:
            lines.append("  - %s" % name)
    return "\n".join(lines)

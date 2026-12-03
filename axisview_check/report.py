"""Human-readable text / Markdown rendering of check results."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .manifest import ManifestResult
from .npy_header import NpyHeader


def render_header_info(header: NpyHeader) -> str:
    order = "Fortran" if header.fortran_order else "C"
    growth = "last axis (-1)" if header.fortran_order else "axis 0"
    lines = [
        f"file            : {header.path}",
        f"NPY version     : {header.version[0]}.{header.version[1]}",
        f"shape           : {header.shape}",
        f"fortran_order   : {header.fortran_order} ({order})",
        f"dtype           : {header.dtype.str} (itemsize={header.itemsize})",
        f"header length   : {header.header_length_field} bytes "
        f"(data offset {header.data_offset})",
        f"append growth   : {growth} (npy-append-array contract)",
    ]
    return "\n".join(lines)


def _fmt_witness(w: Any, indent: str = "  ") -> list[str]:
    if w is None:
        return [f"{indent}no address conflict found"]
    names = ", ".join(f"{k}={v}" for k, v in w.coord_names.items())
    lines = [
        f"{indent}first conflict @stage {w.stage_id} [{w.scope}]: "
        f"coord {w.coord} ({names})",
        f"{indent}  canonical map -> element {w.canonical_element}, "
        f"payload byte {w.canonical_payload_byte}"
        + (
            f", file offset {w.canonical_file_offset} "
            f"value={w.canonical_value!r}"
            if w.canonical_file_offset is not None
            else ""
        ),
        f"{indent}  view map      -> element {w.view_element}, "
        f"payload byte {w.view_payload_byte}"
        + (
            f", file offset {w.view_file_offset} "
            f"value now at mapped offset={w.view_value_at_mapped_offset!r}"
            if w.view_file_offset is not None
            else ""
        ),
    ]
    if w.detail:
        lines.append(f"{indent}  note: {w.detail}")
    return lines


def render_result_text(result: ManifestResult) -> str:
    out: list[str] = []
    out.append(f"== manifest: {result.name} ==")
    if result.resolved_npy_path:
        out.append(f"canonical NPY : {result.resolved_npy_path}")
    if result.header:
        out.append(
            f"real header   : shape={tuple(result.header['shape'])} "
            f"order={'F' if result.header['fortran_order'] else 'C'} "
            f"dtype={result.dtype_token} data_offset={result.data_offset}"
        )
    out.append(
        f"axes          : {result.axis_names} | canonical order="
        f"{'F' if result.canonical_fortran_order else 'C'}"
    )
    out.append("stages        : " + ", ".join(
        f"{s.stage_id}={tuple(s.shape)}" for s in result.stages
    ))
    for contract in result.contracts:
        out.append(
            f"contract {contract.batch_id}: "
            f"{'LEGAL' if contract.legal else 'VIOLATION'} "
            f"current={contract.current_shape} batch={contract.batch_shape}"
        )
    for vc in result.moment_value_checks:
        if vc.in_file and vc.values_ok is not None:
            out.append(
                f"byte check {vc.moment_id}: "
                f"{'OK' if vc.values_ok else 'MISMATCH'} "
                f"({vc.checked} values)"
            )
    out.append("")
    for v in result.views:
        mark = "PASS" if v.passed else "FAIL"
        exp = ""
        if v.expectation_met is not None:
            exp = f" [expect {v.expect}: {'met' if v.expectation_met else 'NOT MET'}]"
        out.append(
            f"[{mark}] {v.view_id} {v.label} :: "
            f"order={v.order_char} perm={list(v.axis_order_names)}{exp}"
        )
        out.append(
            f"       new header shape by stage: {[list(s) for s in v.view_shapes]}"
        )
        out.append(f"       formula: {v.element_formula}")
        if v.failure_reasons:
            for reason in v.failure_reasons:
                out.append(f"       reason: {reason}")
        if v.first_conflict:
            out.extend(_fmt_witness(v.first_conflict))
    for vs in result.view_sets:
        mark = "COMPATIBLE" if vs.compatible else "INCOMPATIBLE"
        out.append(
            f"[set {vs.set_id}] {mark} members={vs.member_ids} "
            f"growth axes={vs.distinct_native_growth_axes} "
            f"growth_order_conflict={vs.growth_order_conflict}"
        )
    if result.illegal_growth_witness:
        w = result.illegal_growth_witness
        out.append(
            f"[illegal growth] {w.batch_id}: {w.prev_shape} -> {w.bad_shape}; "
            f"forced header {w.forced_reheader_shape}; conflict coord "
            f"{w.first_conflict_names}: stored elem {w.stored_element} "
            f"vs forced elem {w.forced_header_element}"
        )
    if result.errors:
        out.append("ERRORS: " + "; ".join(result.errors))
    out.append(f"expectations_met={result.expectations_met}")
    return "\n".join(out)


def _display_path(result: ManifestResult) -> str:
    if not result.resolved_npy_path:
        return ""
    try:
        return str(Path(result.resolved_npy_path).relative_to(result.base_dir))
    except ValueError:
        return result.resolved_npy_path


def _axis_map_table(v: Any) -> list[str]:
    lines = [
        "",
        "轴映射（可逐行复核：新头轴位 → 规范轴；步长为元素数，乘 itemsize 得字节）：",
        "",
        "| 新头轴位 | 新头轴名 | 对应规范轴(索引) | 末阶段维度 | 新头元素步长 | 规范档元素步长 | 标记 |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for row in v.axis_map:
        marks = []
        if row["is_native_growth_position"]:
            marks.append("新头原生增长位")
        if row["is_canonical_growth_axis"]:
            marks.append("规范实际增长轴")
        lines.append(
            f"| {row['view_position']} | `{row['view_axis_name']}` | "
            f"{row['canonical_axis_index']} (`{row['view_axis_name']}`) | "
            f"{row['view_dimension_at_final_stage']} | {row['view_element_stride']} | "
            f"{row['canonical_element_stride']} | {'、'.join(marks) or '—'} |"
        )
    return lines


def _matrix_table(verdicts: list[ViewVerdict]) -> list[str]:
    lines = [
        "| # | 新头轴置换（按新头轴位） | order | 首片可行 | 原格跨批保持 | 全域一致 | 增长轴映射 | 判定 | 首个冲突坐标 | 地址(canonical→view element) |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for i, v in enumerate(verdicts, 1):
        conflict = ""
        addr = ""
        if v.first_conflict:
            w = v.first_conflict
            names = "/".join(f"{k}={val}" for k, val in w.coord_names.items())
            conflict = names
            addr = f"{w.canonical_element}→{w.view_element}"
        growth = (
            f"{v.axis_order_names[v.native_growth_position]}"
            f"@pos{v.native_growth_position}"
        )
        lines.append(
            f"| {i} | ({', '.join(v.axis_order_names)}) | {v.order_char} | "
            f"{'是' if v.first_slice_feasible else '否'} | "
            f"{'是' if v.original_alias_ok else '否'} | "
            f"{'是' if v.whole_domain_alias_ok else '否'} | "
            f"{growth} {'✓' if v.growth_axis_matches else '✗'} | "
            f"**{'PASS' if v.passed else 'FAIL'}** | {conflict} | {addr} |"
        )
    return lines


def render_result_markdown(result: ManifestResult, *, matrix: bool = True) -> str:
    r = result
    lines: list[str] = []
    lines.append(f"### 清单 `{r.name}`")
    if r.description:
        lines.append("")
        lines.append(r.description)
    lines.append("")
    if r.resolved_npy_path:
        lines.append(f"- 真实 NPY：`{_display_path(r)}`")
    if r.header:
        lines.append(
            f"- 真实头：shape `{tuple(r.header['shape'])}`，"
            f"fortran_order=`{r.header['fortran_order']}`，"
            f"dtype `{r.dtype_token}`，data_offset=`{r.data_offset}`"
        )
    lines.append(
        f"- 规范轴名：`{r.axis_names}`；设备档顺序："
        f"{'Fortran' if r.canonical_fortran_order else 'C'}"
    )
    lines.append(
        "- 阶段 shape："
        + "；".join(f"`{s.stage_id}`={tuple(s.shape)}" for s in r.stages)
    )
    lines.append("")
    lines.append("**批次契约（npy-append-array 规则：C 沿轴 0、F 沿末轴）**")
    lines.append("")
    lines.append("| 批次 | current shape | batch shape | 非增长轴要求 | 判定 |")
    lines.append("| --- | --- | --- | --- | --- |")
    for c in r.contracts + r.future_contracts:
        lines.append(
            f"| {c.batch_id} | {c.current_shape} | {c.batch_shape} | "
            f"{c.expected_non_growth_shape} | "
            f"{'LEGAL' if c.legal else 'VIOLATION'} |"
        )
    lines.append("")
    lines.append("**候选视图判定**")
    lines.append("")
    for v in r.views:
        lines.append(
            f"#### `{v.view_id}` — {v.label} — 总体 **{'PASS' if v.passed else 'FAIL'}**"
        )
        lines.append("")
        lines.append(
            f"- 新头：axis_order=`{list(v.axis_order_names)}`，"
            f"fortran_order=`{v.fortran_order}`（order `{v.order_char}`）"
        )
        lines.extend(_axis_map_table(v))
        lines.append(f"- 各阶段新头应读出 shape：{[list(s) for s in v.view_shapes]}")
        lines.append(f"- 地址公式（末阶段系数）：`{v.element_formula}`")
        if r.data_offset is not None:
            lines.append(f"- 相对原文件绝对偏移：`{v.byte_formula}`")
        lines.append(
            f"- 原生追加轴：新头位置 {v.native_growth_position} → "
            f"`{v.axis_order_names[v.native_growth_position]}`；"
            f"实际增长轴 `{r.axis_names[v.canonical_growth_axis]}`；"
            f"轴映射{'一致' if v.growth_axis_matches else '**冲突**'}；"
            f"增长步长 {v.growth_stride_elements} 元素 vs 单批 slab "
            f"{v.canonical_slab_elements} 元素"
        )
        lines.append(
            f"- 首片（仅第一个时刻）可读回：{'是' if v.first_slice_feasible else '否'}；"
            f"首时刻原格跨批保持：{'是' if v.original_alias_ok else '否'}；"
            f"全域一致：{'是' if v.whole_domain_alias_ok else '否'}"
        )
        if v.allowed_next_batches:
            lines.append("- 允许的下一批形状：")
            for e in v.allowed_next_batches:
                lines.append(
                    f"  - `{e['batch_id']}`：规范 payload "
                    f"`{e['canonical_payload_shape']}` → 新头坐标序 "
                    f"`{e['view_header_payload_shape']}`（{e['byte_order_of_payload_flatten']} "
                    f"展平，增长轴 {e['view_growth_axis_name']}，contract_ok={e['contract_ok']}）"
                )
        if v.required_growth_in_view_order:
            rg = v.required_growth_in_view_order
            lines.append(
                f"- 增长次序要求冲突：该候选若作为追加头，将沿 "
                f"`{rg['required_growth_axis']}` 增长，"
                f"下一批在新头序应为 `{rg['next_payload_shape_in_view_order']}`；"
                f"{rg['note']}"
            )
        if v.failure_reasons:
            lines.append("- 拒收理由：")
            for reason in v.failure_reasons:
                lines.append(f"  - {reason}")
        if v.first_conflict:
            lines.append("- 拒收见证（两个不同物理地址）：")
            lines.extend(_fmt_witness(v.first_conflict, indent="  "))
        lines.append("")
    if matrix and r.matrix:
        lines.append("**全轴置换 × C/F 判定矩阵（每个已批/候选置换与 order）**")
        lines.append("")
        lines.extend(_matrix_table([v for v in r.matrix]))
        lines.append("")
    for vs in r.view_sets:
        lines.append(
            f"**双视图集合 `{vs.set_id}`：{'兼容' if vs.compatible else '不兼容'}** "
            f"（成员 {vs.member_ids}；各自增长轴 {vs.distinct_native_growth_axes}；"
            f"增长次序冲突={vs.growth_order_conflict}）"
        )
        lines.append("")
        for m in vs.members:
            lines.append(
                f"- `{m['view_id']}` {m.get('label','')}: "
                f"{'PASS' if m['passed'] else 'FAIL'}，"
                f"首片可行={m['first_slice_feasible']}，"
                f"增长轴={m['native_growth_axis']}"
            )
        lines.append("")
    if r.illegal_growth_witness:
        w = r.illegal_growth_witness
        lines.append("**明确不相容用例：非增长轴 1→2**")
        lines.append("")
        lines.append(f"- {w.detail}")
        lines.append(
            f"- 原存储映射首个冲突坐标 `{w.first_conflict_names}`："
            f"实际元素 `{w.stored_element}`"
            + (f"（文件偏移 `{w.stored_file_offset}`，读到 {w.stored_value_at_conflict!r}）"
               if w.stored_file_offset is not None else "")
        )
        lines.append(
            f"- 强制改头 `{w.forced_reheader_shape}` 后同一坐标指向元素 "
            f"`{w.forced_header_element}`"
            + (f"（文件偏移 `{w.forced_header_file_offset}`，该处为 {w.forced_offset_value!r}）"
               if w.forced_header_file_offset is not None else "")
        )
        lines.append(
            f"- 坏批次新轴单元 `{w.new_axis_cell_local_coord}` 若按尾部裸写将落在 "
            f"元素 `{w.new_axis_cell_naive_element}`"
            + (f"（偏移 `{w.new_axis_cell_naive_file_offset}`）"
               if w.new_axis_cell_naive_file_offset is not None else "")
        )
        lines.append("")
    return "\n".join(lines)

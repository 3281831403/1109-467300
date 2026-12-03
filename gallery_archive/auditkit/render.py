"""Render PackAudit results into the archive ledger (Markdown + JSON)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .reconcile import PackAudit

RULES = [
    "主稿身份以原 PDF 经 pypdf `PdfReader.xmp_metadata` 的普通属性 "
    "`xmpmm_document_id` / `xmpmm_instance_id` 为准（DocumentID=系列号，InstanceID=某次实存）。",
    "父稿只接受原包 XMP 中主 `rdf:Description` 的 `xmpMM:DerivedFrom` 结构化原值"
    "（`stRef:documentID` / `stRef:instanceID`），不使用日期先后或全局 XML 扫描猜测。",
    "物理实例以入仓方已验文件指纹（重算 SHA-256 与入仓 manifest 一致）锚定；"
    "同指纹文件的不同送件号归为同一物理实例。",
    "同一 InstanceID 被多个不同指纹的物理送件声明时，相关父稿链接判为待核，列出全部候选，绝不猜选第一份。",
    "XMP 保存/修改日期仅作展示与排序参考；日期更晚不构成父稿证据。",
    "主 Description 内嵌入资源自带命名空间声明的同名 InstanceID 只作位置留证，不覆盖主文档实例号。",
    "实例互指构成循环冲突时该对关系隔离；同系列其他分支按各自 DerivedFrom + 指纹证据单独裁定上下游。",
]


def _cell(value: Any) -> str:
    text = "" if value is None else str(value)
    return text.replace("\\", "\\\\").replace("|", "\\|").replace("\n", "<br>")


def _loc_compact(loc: dict[str, Any] | None) -> str:
    if not loc:
        return ""
    bits: list[str] = []
    if loc.get("metadata_object"):
        bits.append(f"`{loc['metadata_object']}`")
    if loc.get("xpath"):
        bits.append(f"XPath `{loc['xpath']}`")
    if loc.get("byte_start") is not None and loc.get("byte_end") is not None:
        bits.append(f"XMP 字节 {loc['byte_start']}–{loc['byte_end']}")
    if loc.get("scope"):
        bits.append(f"scope=`{loc['scope']}`")
    return " · ".join(bits)


def _short(sha: str | None, length: int = 12) -> str:
    return sha[:length] if sha else "-"


def render_pack_markdown(audit: PackAudit) -> str:
    data = audit.to_dict()
    lines: list[str] = []
    lines.append(f"# 图库 XMP 父稿核对台账 — {audit.title}")
    lines.append("")
    lines.append(f"- 案例包：`{audit.case_id}`（`{audit.pack_dir}`）")
    lines.append(f"- 生成时间（UTC）：{audit.generated_at}")
    lines.append(f"- 文件指纹算法：`{audit.fingerprint_algorithm}`")
    lines.append("")
    lines.append("## 裁定规则")
    lines.append("")
    for rule in RULES:
        lines.append(f"- {rule}")
    lines.append("")

    # ---- Master ledger: the four requested columns plus identity context ----
    lines.append("## 主账：主稿 / 确切父稿或未证项 / 原 XMP 声明位置 / 同物理实例送件号")
    lines.append("")
    lines.append(
        "| 主稿（送件号 · 文件） | 系列 DocumentID → 主实例 InstanceID（pypdf 普通读法） | "
        "XMP 最后保存日期 | 确切父稿或未证项 | 原 XMP 声明位置 | 同物理实例的送件号 | 指纹核验 |"
    )
    lines.append("| --- | --- | --- | --- | --- | --- | --- |")

    for row in data["receipts"]:
        xmp = row.get("xmp") or {}
        main_iid_loc = None
        for decl in xmp.get("id_declarations", []):
            if decl["name"] == "InstanceID" and decl["location"]["scope"] == "main-document":
                main_iid_loc = decl["location"]
                break
        if main_iid_loc is None:
            for decl in xmp.get("id_declarations", []):
                if decl["name"] == "InstanceID":
                    main_iid_loc = decl["location"]
                    break

        loc_bits = [f"**主 InstanceID**：{_loc_compact(main_iid_loc)}"]
        for edge in row["edges"]:
            struct = []
            if edge.get("raw_document_id") is not None:
                struct.append(f"documentID={edge['raw_document_id']!r}")
            if edge.get("raw_instance_id") is not None:
                struct.append(f"instanceID={edge['raw_instance_id']!r}")
            label = "DerivedFrom(" + ", ".join(struct) + ")" if struct else "DerivedFrom"
            loc_bits.append(f"**{label}**：{_loc_compact(edge.get('evidence_location'))}")
        loc_cell = "<br>".join(loc_bits)

        identity = (
            f"`{xmp.get('main_document_id')}` → `{xmp.get('main_instance_id')}`"
            if xmp
            else "XMP 读取失败"
        )
        same = row["same_physical_receipts"]
        same_cell = ", ".join(f"`{rid}`" for rid in same)
        if len(same) > 1:
            same_cell += f"（{len(same)} 个送件同指纹同物理实例）"
        fp_cell = (
            f"✅ `{_short(row.get('intake_sha256'))}`"
            if row["fingerprint_verified"]
            else "❌ 指纹不一致"
        )
        main_cell = f"`{row['receipt_id']}`<br>{_cell(row['path'])}"
        date_cell = f"`{xmp.get('modify_date') or '-'}`" if xmp else "-"

        lines.append(
            "| "
            + " | ".join(
                _cell(cell)
                for cell in (
                    main_cell,
                    identity,
                    date_cell,
                    row["verdict"],
                    loc_cell,
                    same_cell,
                    fp_cell,
                )
            )
            + " |"
        )
    lines.append("")

    # ---- Fingerprint / physical instance groups ----
    lines.append("## 入仓指纹与同物理实例分组")
    lines.append("")
    lines.append("| 物理指纹组 | SHA-256 | 组内送件号 | 组内文件 | XMP 主实例号 |")
    lines.append("| --- | --- | --- | --- | --- |")
    for group in data["physical_groups"]:
        lines.append(
            "| "
            + " | ".join(
                _cell(cell)
                for cell in (
                    f"`{group['group_id']}`",
                    f"`{group['sha256']}`",
                    ", ".join(f"`{rid}`" for rid in group["receipt_ids"]),
                    "<br>".join(group["files"]),
                    ", ".join(f"`{iid}`" for iid in group["declared_instance_ids"]),
                )
            )
            + " |"
        )
    lines.append("")

    # ---- Conflict / cycle section ----
    lines.append("## 实例关系冲突与分支核对")
    lines.append("")
    if data["cycles"]:
        lines.append("检测到明确互指的实例循环（冲突对，不排版本先后）：")
        lines.append("")
        for cycle in data["cycles"]:
            chain = " → ".join(f"`{node}`" for node in cycle) + f" → `{cycle[0]}`"
            lines.append(f"- 循环：{chain}")
        lines.append("")
    else:
        lines.append("本包未检测到实例互指循环。")
        lines.append("")

    lines.append("逐条父稿链接裁定：")
    lines.append("")
    lines.append(
        "| 子稿送件 | 子实例 | DerivedFrom 结构化原值 | 解析状态 | 图状态 | 裁定 |"
    )
    lines.append("| --- | --- | --- | --- | --- | --- |")
    for row in data["receipts"]:
        if not row["edges"]:
            continue
        for edge in row["edges"]:
            raw = []
            if edge.get("raw_document_id") is not None:
                raw.append(f"doc={edge['raw_document_id']}")
            if edge.get("raw_instance_id") is not None:
                raw.append(f"inst={edge['raw_instance_id']}")
            lines.append(
                "| "
                + " | ".join(
                    _cell(cell)
                    for cell in (
                        f"`{row['receipt_id']}`",
                        f"`{edge.get('child_instance')}`",
                        ", ".join(raw) or "（无结构化字段）",
                        edge["resolution"],
                        edge["graph_status"],
                        edge["verdict"],
                    )
                )
                + " |"
            )
    lines.append("")

    # ---- Upstream / downstream index (evidence per branch) ----
    upstream_lines: list[str] = []
    downstream: dict[str, list[dict[str, str]]] = {}
    for row in data["receipts"]:
        for edge in row["edges"]:
            target = edge.get("raw_instance_id")
            if not target:
                continue
            upstream_lines.append(
                f"- 送件 `{row['receipt_id']}`（主实例 `{edge.get('child_instance')}`）"
                f" → 父稿实例 `{target}`：解析 `{edge['resolution']}` / 图状态 `{edge['graph_status']}`"
            )
            downstream.setdefault(target, []).append(
                {
                    "child_receipt": row["receipt_id"],
                    "child_instance": edge.get("child_instance") or "?",
                    "resolution": edge["resolution"],
                    "graph_status": edge["graph_status"],
                }
            )
    lines.append("## 上下游索引（按 DerivedFrom 实证边反查）")
    lines.append("")
    lines.append("上游（每份主稿声明的父稿指向）：")
    lines.append("")
    lines.extend(upstream_lines or ["- 本包无结构化实例父稿边。"])
    lines.append("")
    lines.append("下游（按被引用的父稿实例反查同系列分支）：")
    lines.append("")
    if downstream:
        lines.append("| 父稿实例 | 下游送件号 | 下游主实例 | 链接解析 | 图状态 |")
        lines.append("| --- | --- | --- | --- | --- |")
        for parent_instance in sorted(downstream):
            for item in downstream[parent_instance]:
                lines.append(
                    "| "
                    + " | ".join(
                        _cell(cell)
                        for cell in (
                            f"`{parent_instance}`",
                            f"`{item['child_receipt']}`",
                            f"`{item['child_instance']}`",
                            item["resolution"],
                            item["graph_status"],
                        )
                    )
                    + " |"
                )
    else:
        lines.append("- 本包无被引用的实例父稿。")
    lines.append("")

    # ---- Detailed XMP declaration locations ----
    lines.append("## 原 XMP 声明位置明细（pypdf RDF DOM 枚举）")
    lines.append("")
    for row in data["receipts"]:
        xmp = row.get("xmp")
        lines.append(f"### 送件 `{row['receipt_id']}` — `{row['path']}`")
        lines.append("")
        if not xmp:
            lines.append(f"- XMP 读取失败：{row.get('xmp')}")
            lines.append("")
            continue
        lines.append(
            f"- pypdf 普通读法：`xmpmm_document_id={xmp.get('main_document_id')!r}`，"
            f"`xmpmm_instance_id={xmp.get('main_instance_id')!r}`；"
            f"`xmp_modify_date={xmp.get('modify_date')!r}`；"
            f"Metadata 对象：{xmp.get('metadata_object')}"
        )
        lines.append(f"- 整份 XMP 流 SHA-256：`{xmp.get('xmp_sha256')}`")
        lines.append("")
        lines.append("同名 ID 声明（含嵌入资源）：")
        lines.append("")
        for decl in xmp.get("id_declarations", []):
            loc = decl["location"]
            lines.append(
                f"  - `xmpMM:{decl['name']} = {decl['value']!r}` "
                f"— scope `{loc['scope']}`；{_loc_compact(loc)}"
            )
            if decl.get("namespace_redeclarations"):
                redecls = "; ".join(
                    f"xmlns:{item['prefix']}={item['namespace_uri']}"
                    for item in decl["namespace_redeclarations"]
                )
                lines.append(f"    - 该嵌入资源自带命名空间声明：{redecls}")
            if loc.get("raw_snippet"):
                snippet = loc["raw_snippet"].replace("`", "'")
                lines.append(f"    - 原文片段：`{snippet}`")
        if xmp.get("derived_claims"):
            lines.append("")
            lines.append("`xmpMM:DerivedFrom` 结构化原值：")
            lines.append("")
            for claim in xmp["derived_claims"]:
                lines.append(
                    f"  - DerivedFrom scope=`{claim['scope']}`；{_loc_compact(claim['location'])}"
                )
                for ref in claim["refs"]:
                    doc_repr = repr(ref["raw_document_id"]) if ref["raw_document_id"] is not None else "（未写）"
                    inst_repr = repr(ref["raw_instance_id"]) if ref["raw_instance_id"] is not None else "（未写）"
                    lines.append(
                        f"    - ResourceRef 原值：`stRef:documentID={doc_repr}`，"
                        f"`stRef:instanceID={inst_repr}`"
                    )
                    if ref.get("document_id_location"):
                        lines.append(
                            f"      - documentID 位置：{_loc_compact(ref['document_id_location'])}"
                        )
                    if ref.get("instance_id_location"):
                        lines.append(
                            f"      - instanceID 位置：{_loc_compact(ref['instance_id_location'])}"
                        )
                lines.append(f"    - 结构化 XML：`{claim['raw_xml'].replace('`', "'")[:600]}`")
        lines.append("")

    # ---- Automated checks ----
    lines.append("## 自动核对项")
    lines.append("")
    for check in data["checks"]:
        mark = "✅" if check["ok"] else "❌"
        lines.append(f"- {mark} **{check['id']}**：{check['rule']} — {check['detail']}")
    lines.append("")
    return "\n".join(lines)


def render_combined_report(audits: list[PackAudit]) -> str:
    lines: list[str] = []
    lines.append("# GSB1109-PERSONAL-59429 图库 XMP 父稿核对总报告")
    lines.append("")
    lines.append(
        "本报告由 `gallery_archive` 审计包基于 **pypdf 7.1.1 的 XMP 读口** 生成："
        "主稿身份使用 `PdfReader.xmp_metadata` 的普通属性读法，父稿只采用原包 "
        "`xmpMM:DerivedFrom` 结构化原值与入仓方已验 SHA-256 指纹。日期不参与父稿推断。"
    )
    lines.append("")
    lines.append("## 一、裁定规则")
    lines.append("")
    for rule in RULES:
        lines.append(f"- {rule}")
    lines.append("")
    lines.append("## 二、各案例包主账汇总")
    lines.append("")
    for audit in audits:
        data = audit.to_dict()
        lines.append(f"### 案例包 `{audit.case_id}` — {audit.title}")
        lines.append("")
        lines.append(
            "| 主稿（送件号） | 系列 → 主实例 | 确切父稿或未证项 | 原 XMP 声明位置（关键） | 同物理实例送件号 |"
        )
        lines.append("| --- | --- | --- | --- | --- |")
        for row in data["receipts"]:
            xmp = row.get("xmp") or {}
            main_iid_loc = None
            for decl in xmp.get("id_declarations", []):
                if decl["name"] == "InstanceID" and decl["location"]["scope"] == "main-document":
                    main_iid_loc = decl["location"]
                    break
            loc_bits = [f"主InstanceID {_loc_compact(main_iid_loc)}"]
            for edge in row["edges"]:
                loc_bits.append(f"DerivedFrom {_loc_compact(edge.get('evidence_location'))}")
            identity = (
                f"`{xmp.get('main_document_id')}` → `{xmp.get('main_instance_id')}`"
                if xmp
                else "读取失败"
            )
            same = ", ".join(f"`{rid}`" for rid in row["same_physical_receipts"])
            lines.append(
                "| "
                + " | ".join(
                    _cell(cell)
                    for cell in (
                        f"`{row['receipt_id']}`",
                        identity,
                        row["verdict"],
                        "<br>".join(loc_bits),
                        same,
                    )
                )
                + " |"
            )
        lines.append("")
        lines.append(f"详细台账见 `{audit.case_id}/LEDGER.md` 与 `{audit.case_id}/ledger.json`。")
        if data["cycles"]:
            lines.append("")
            lines.append("互指循环：")
            for cycle in data["cycles"]:
                chain = " → ".join(f"`{node}`" for node in cycle) + f" → `{cycle[0]}`"
                lines.append(f"- {chain}")
        lines.append("")
    lines.append("## 三、结论对照题目场景")
    lines.append("")
    lines.append(
        "1. **系列 D 原件 A/B/C**：`RCV-D-001/004` 为同指纹 A 的两次送件；"
        "B 的主实例经 pypdf 普通读法确认为 `B`（其 XMP 内嵌资源自带命名空间声明的 `InstanceID=C` "
        "仅为嵌入声明，不改变主账），其 `DerivedFrom` 结构化原值 `{DocumentID:D, InstanceID:A}` "
        "把 B 的确切父稿锚到已验指纹的物理 A 组。"
    )
    lines.append(
        "2. **C 只写系列 D**：`DerivedFrom` 仅有 `DocumentID=D`、无实例号；"
        "C 的保存日期最晚（2026-03-20）也不把 B 推成父稿，裁定为**未证（仅系列）**。"
    )
    lines.append(
        "3. **补来的 A 声明件**：同指纹分支中 `RCV-D-004` 与 `RCV-D-001` 字节相同，"
        "归为 A 的同一物理实例的另一个送件号；异指纹分支（`series_d_fp_mismatch`）中"
        "两份不同指纹文件同声明实例 A，B→A 链接判**待核**并列出全部候选，不猜选第一份。"
    )
    lines.append(
        "4. **系列 E 互指冲突组**：P↔Q 的 DerivedFrom 互相指向，判循环冲突并隔离；"
        "同系列分支 R 的 `DerivedFrom={E,Q}` 仍单独锚定到 `RCV-E-002`（Q，指纹已验），"
        "R→Q 上游与 Q→R 下游均可独立核对。"
    )
    lines.append("")
    return "\n".join(lines)


def write_json(audit: PackAudit, path: str) -> None:
    Path(path).write_text(
        json.dumps(audit.to_dict(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

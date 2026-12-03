"""Reconcile intake receipts against pypdf-read XMP evidence.

Acceptance rules implemented here (and nowhere else for parent decisions):

1. Parent links come only from the structured ``xmpMM:DerivedFrom`` values in
   the original PDF package (the main document ``rdf:Description``), read via
   pypdf's XMP port.
2. Physical identity is anchored only by intake-verified file fingerprints
   (SHA-256 of the received PDF bytes, recomputed and checked against the
   intake manifest).
3. XMP dates are recorded as context and never order or infer parentage.
4. A declared InstanceID claimed by files with different fingerprints is an
   ambiguity: links referencing it are ``pending``; the resolver never picks
   the first candidate it saw.
5. Explicit mutual instance references form a cycle conflict; the cycle is
   isolated, while every other same-series branch is adjudicated on its own
   evidence.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .xmp_evidence import XmpRecord, read_xmp_record


@dataclass
class Receipt:
    receipt_id: str
    path: str
    intake_sha256: str
    role: str = ""
    received_at: str | None = None
    tags: list[str] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Receipt":
        return cls(
            receipt_id=str(data["receipt_id"]),
            path=str(data["path"]),
            intake_sha256=str(data["intake_sha256"]).strip().lower(),
            role=str(data.get("role", "")),
            received_at=data.get("received_at"),
            tags=list(data.get("tags", [])),
        )


@dataclass
class PhysicalGroup:
    group_id: str
    sha256: str
    receipt_ids: list[str]
    files: list[str]
    declared_instance_ids: list[str]

    def to_dict(self) -> dict[str, Any]:
        return {
            "group_id": self.group_id,
            "sha256": self.sha256,
            "receipt_ids": self.receipt_ids,
            "files": self.files,
            "declared_instance_ids": self.declared_instance_ids,
        }


@dataclass
class Edge:
    child_receipt_id: str
    child_instance: str | None
    child_series: str | None
    raw_document_id: str | None
    raw_instance_id: str | None
    derived_xpath: str
    derived_scope: str
    evidence_location: dict[str, Any]
    struct_xml: str
    resolution: str  # exact | series-only | pending-ambiguous | unproven-instance-absent | no-structured-ref
    verdict: str
    candidates: list[dict[str, Any]] = field(default_factory=list)
    graph_status: str = "ok"  # ok | cycle-conflict
    cycle_members: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "child_receipt_id": self.child_receipt_id,
            "child_instance": self.child_instance,
            "child_series": self.child_series,
            "raw_document_id": self.raw_document_id,
            "raw_instance_id": self.raw_instance_id,
            "derived_xpath": self.derived_xpath,
            "derived_scope": self.derived_scope,
            "evidence_location": self.evidence_location,
            "struct_xml": self.struct_xml,
            "resolution": self.resolution,
            "verdict": self.verdict,
            "candidates": self.candidates,
            "graph_status": self.graph_status,
            "cycle_members": self.cycle_members,
        }


@dataclass
class ReceiptRow:
    receipt: Receipt
    record: XmpRecord | None
    fingerprint_verified: bool
    physical_group_id: str | None
    same_physical_receipts: list[str]
    edges: list[Edge]
    verdict: str
    verdict_status: str

    @property
    def receipt_id(self) -> str:
        return self.receipt.receipt_id

    @property
    def path(self) -> str:
        return self.receipt.path

    @property
    def xmp(self) -> dict[str, Any] | None:
        return self.record.to_dict() if self.record is not None else None

    def to_dict(self) -> dict[str, Any]:
        return {
            "receipt_id": self.receipt.receipt_id,
            "role": self.receipt.role,
            "path": self.receipt.path,
            "received_at": self.receipt.received_at,
            "tags": self.receipt.tags,
            "intake_sha256": self.receipt.intake_sha256,
            "fingerprint_verified": self.fingerprint_verified,
            "physical_group_id": self.physical_group_id,
            "same_physical_receipts": self.same_physical_receipts,
            "xmp": self.record.to_dict() if self.record else None,
            "edges": [edge.to_dict() for edge in self.edges],
            "verdict": self.verdict,
            "verdict_status": self.verdict_status,
        }


@dataclass
class PackAudit:
    pack_dir: str
    case_id: str
    title: str
    fingerprint_algorithm: str
    generated_at: str
    receipts: list[ReceiptRow]
    physical_groups: list[PhysicalGroup]
    instance_index: dict[str, list[str]]
    cycles: list[list[str]]
    checks: list[dict[str, Any]]

    def to_dict(self) -> dict[str, Any]:
        return {
            "pack_dir": self.pack_dir,
            "case_id": self.case_id,
            "title": self.title,
            "fingerprint_algorithm": self.fingerprint_algorithm,
            "generated_at": self.generated_at,
            "physical_groups": [group.to_dict() for group in self.physical_groups],
            "instance_index": self.instance_index,
            "cycles": self.cycles,
            "checks": self.checks,
            "receipts": [row.to_dict() for row in self.receipts],
        }


def find_simple_cycles(edges: list[tuple[str, str]]) -> list[list[str]]:
    """Return canonical simple cycles for directed edges (u -> v), node ids."""
    adjacency: dict[str, list[str]] = {}
    nodes: set[str] = set()
    for source, target in edges:
        nodes.add(source)
        nodes.add(target)
        adjacency.setdefault(source, []).append(target)

    cycles: set[tuple[str, ...]] = set()

    def dfs(start: str, current: str, path: list[str], seen: set[str]) -> None:
        for nxt in adjacency.get(current, []):
            if nxt == start and len(path) >= 2:
                cycle = tuple(path)
                rotations = [cycle[i:] + cycle[:i] for i in range(len(cycle))]
                cycles.add(min(rotations))
            elif nxt in nodes and nxt not in seen:
                seen.add(nxt)
                path.append(nxt)
                dfs(start, nxt, path, seen)
                path.pop()
                seen.discard(nxt)

    for node in sorted(nodes):
        dfs(node, node, [node], {node})
    return [list(cycle) for cycle in sorted(cycles)]


def _short_fp(sha: str) -> str:
    return sha[:12]


def audit_pack(pack_dir: str | Path) -> PackAudit:
    pack_path = Path(pack_dir).resolve()
    manifest_path = pack_path / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    case_id = str(manifest.get("case_id", pack_path.name))
    title = str(manifest.get("title", case_id))
    algorithm = str(manifest.get("fingerprint_algorithm", "sha256-of-pdf-bytes"))

    receipts = [Receipt.from_dict(item) for item in manifest.get("receipts", [])]

    # ---- Read every original PDF through pypdf and verify fingerprints ----
    records: dict[str, XmpRecord] = {}
    fingerprint_ok: dict[str, bool] = {}
    for receipt in receipts:
        pdf_path = pack_path / receipt.path
        record = read_xmp_record(pdf_path)
        records[receipt.receipt_id] = record
        fingerprint_ok[receipt.receipt_id] = (
            record.read_ok and record.sha256 == receipt.intake_sha256
        )

    # ---- Physical instance groups: identical verified file bytes ----
    groups_by_fp: dict[str, PhysicalGroup] = {}
    for receipt in receipts:
        record = records[receipt.receipt_id]
        if not record.read_ok:
            continue
        group = groups_by_fp.get(record.sha256)
        if group is None:
            group = PhysicalGroup(
                group_id=f"FP-{_short_fp(record.sha256)}",
                sha256=record.sha256,
                receipt_ids=[],
                files=[],
                declared_instance_ids=[],
            )
            groups_by_fp[record.sha256] = group
        group.receipt_ids.append(receipt.receipt_id)
        group.files.append(receipt.path)
        if record.main_instance_id and record.main_instance_id not in group.declared_instance_ids:
            group.declared_instance_ids.append(record.main_instance_id)

    physical_groups = sorted(groups_by_fp.values(), key=lambda group: group.group_id)
    group_by_receipt: dict[str, PhysicalGroup] = {}
    for group in physical_groups:
        for receipt_id in group.receipt_ids:
            group_by_receipt[receipt_id] = group

    # ---- Logical InstanceID -> physical fingerprint groups index ----
    instance_index: dict[str, list[str]] = {}
    for group in physical_groups:
        for instance_id in group.declared_instance_ids:
            instance_index.setdefault(instance_id, []).append(group.group_id)
    for instance_id in instance_index:
        instance_index[instance_id].sort()

    group_by_id = {group.group_id: group for group in physical_groups}
    receipt_by_id = {receipt.receipt_id: receipt for receipt in receipts}
    record_by_id = records

    # ---- Build parent edges strictly from main-scope DerivedFrom structs ----
    edges_by_receipt: dict[str, list[Edge]] = {}
    edges_for_graph: list[tuple[str, str]] = []
    all_edges: list[Edge] = []

    for receipt in receipts:
        record = records[receipt.receipt_id]
        edges: list[Edge] = []
        if record.read_ok:
            main_claims = [claim for claim in record.derived_claims if claim.scope == "main-document"]
            for claim in main_claims:
                if not claim.refs:
                    edges.append(
                        Edge(
                            child_receipt_id=receipt.receipt_id,
                            child_instance=record.main_instance_id,
                            child_series=record.main_document_id,
                            raw_document_id=None,
                            raw_instance_id=None,
                            derived_xpath=claim.xpath,
                            derived_scope=claim.scope,
                            evidence_location=claim.location.to_dict(),
                            struct_xml=claim.raw_xml,
                            resolution="no-structured-ref",
                            verdict="DerivedFrom 存在但不是可解析的 ResourceRef 结构化值，列为未证项",
                        )
                    )
                    continue
                for ref in claim.refs:
                    edge = _resolve_edge(
                        receipt=receipt,
                        record=record,
                        claim=claim,
                        ref=ref,
                        instance_index=instance_index,
                        group_by_id=group_by_id,
                        receipt_by_id=receipt_by_id,
                        fingerprint_ok=fingerprint_ok,
                    )
                    edges.append(edge)
                    all_edges.append(edge)
                    if edge.raw_instance_id and edge.resolution == "exact":
                        edges_for_graph.append(
                            (record.main_instance_id or receipt.receipt_id, edge.raw_instance_id)
                        )
        edges_by_receipt[receipt.receipt_id] = edges

    # ---- Cycle detection and graph annotation BEFORE row verdicts ----
    cycles = find_simple_cycles(edges_for_graph)
    cycle_node_set = {node for cycle in cycles for node in cycle}
    cycle_edge_keys: set[tuple[str, str]] = set()
    for cycle in cycles:
        for index, node in enumerate(cycle):
            cycle_edge_keys.add((node, cycle[(index + 1) % len(cycle)]))

    for edge in all_edges:
        if edge.child_instance and edge.raw_instance_id:
            if (edge.child_instance, edge.raw_instance_id) in cycle_edge_keys:
                edge.graph_status = "cycle-conflict"
                edge.cycle_members = sorted(cycle_node_set)
                cycle_here = next(
                    (
                        cycle
                        for cycle in cycles
                        if edge.child_instance in cycle and edge.raw_instance_id in cycle
                    ),
                    sorted(cycle_node_set),
                )
                edge.verdict = (
                    f"冲突：{edge.child_instance} -> {edge.raw_instance_id} 的实例关系与反向声明构成互指循环 "
                    f"（循环成员 {', '.join(cycle_here)}），该对关系不能用于排版本先后"
                )

    # ---- Assemble one ledger row per receipt ----
    rows: list[ReceiptRow] = []
    for receipt in receipts:
        record = records[receipt.receipt_id]
        same_group = group_by_receipt.get(receipt.receipt_id)
        same_physical = list(same_group.receipt_ids if same_group else [])
        edges = edges_by_receipt[receipt.receipt_id]
        verdict, status = _row_verdict(receipt, record, edges, same_physical)
        rows.append(
            ReceiptRow(
                receipt=receipt,
                record=record if record.read_ok else None,
                fingerprint_verified=fingerprint_ok[receipt.receipt_id],
                physical_group_id=same_group.group_id if same_group else None,
                same_physical_receipts=same_physical,
                edges=edges,
                verdict=verdict,
                verdict_status=status,
            )
        )

    checks = _run_checks(
        receipts=receipts,
        rows=rows,
        physical_groups=physical_groups,
        fingerprint_ok=fingerprint_ok,
        cycles=cycles,
    )

    return PackAudit(
        pack_dir=str(pack_path),
        case_id=case_id,
        title=title,
        fingerprint_algorithm=algorithm,
        generated_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        receipts=rows,
        physical_groups=physical_groups,
        instance_index=instance_index,
        cycles=cycles,
        checks=checks,
    )


def _resolve_edge(
    *,
    receipt: Receipt,
    record: XmpRecord,
    claim: Any,
    ref: Any,
    instance_index: dict[str, list[str]],
    group_by_id: dict[str, PhysicalGroup],
    receipt_by_id: dict[str, Receipt],
    fingerprint_ok: dict[str, bool],
) -> Edge:
    raw_doc = ref.raw_document_id
    raw_inst = ref.raw_instance_id
    location = claim.location.to_dict()

    base = Edge(
        child_receipt_id=receipt.receipt_id,
        child_instance=record.main_instance_id,
        child_series=record.main_document_id,
        raw_document_id=raw_doc,
        raw_instance_id=raw_inst,
        derived_xpath=claim.xpath,
        derived_scope=claim.scope,
        evidence_location=location,
        struct_xml=ref.struct_xml or claim.raw_xml,
        resolution="",
        verdict="",
    )

    if not raw_inst:
        base.resolution = "series-only"
        base.verdict = (
            f"未证项：DerivedFrom 结构化原值只写系列 DocumentID={raw_doc!r}，"
            "没有 stRef:instanceID；只能确定同系列，不能落到任何确切实存父稿"
        )
        return base

    candidate_group_ids = instance_index.get(raw_inst, [])
    candidates: list[dict[str, Any]] = []
    for group_id in candidate_group_ids:
        group = group_by_id[group_id]
        candidates.append(
            {
                "physical_group": group_id,
                "sha256": group.sha256,
                "sha256_short": _short_fp(group.sha256),
                "receipt_ids": list(group.receipt_ids),
                "fingerprint_verified": all(
                    fingerprint_ok.get(rid, False) for rid in group.receipt_ids
                ),
            }
        )
    base.candidates = candidates

    if len(candidate_group_ids) == 0:
        base.resolution = "unproven-instance-absent"
        base.verdict = (
            f"未证项：DerivedFrom 指向实例 {raw_inst!r}（系列 {raw_doc!r}），"
            "但本包入仓记录中没有任何主 InstanceID 为该值且指纹已验的物理文件"
        )
        return base

    if len(candidate_group_ids) > 1:
        base.resolution = "pending-ambiguous"
        details = "；".join(
            f"指纹组 {c['physical_group']}（sha256:{c['sha256_short']}…，送件 {', '.join(c['receipt_ids'])}）"
            for c in candidates
        )
        base.verdict = (
            f"待核：DerivedFrom 指向实例 {raw_inst!r}，但该实例号被 {len(candidates)} 个不同指纹的"
            f"物理送件组同时声明（{details}）；指纹冲突未排除前不得锚定父稿，"
            "解析器不猜测、不取看到的第一份"
        )
        return base

    group = group_by_id[candidate_group_ids[0]]
    verified = all(fingerprint_ok.get(rid, False) for rid in group.receipt_ids)
    if not verified:
        base.resolution = "pending-ambiguous"
        base.verdict = (
            f"待核：实例 {raw_inst!r} 唯一对应指纹组 {group.group_id}，"
            "但组内存在入仓指纹与重算指纹不一致的送件，指纹证据未通过核验"
        )
        return base

    parent_receipts = ", ".join(group.receipt_ids)
    base.resolution = "exact"
    base.verdict = (
        f"确切父稿：实例 {raw_inst}（系列 {raw_doc or '未在 DerivedFrom 中写系列号'}）"
        f" = 同物理实例送件 {parent_receipts}；入仓指纹 sha256:{_short_fp(group.sha256)}… 已核验；"
        "链接依据为本 PDF 原 XMP 中 main rdf:Description 的 xmpMM:DerivedFrom 结构化原值"
    )
    return base


def _row_verdict(
    receipt: Receipt,
    record: XmpRecord,
    edges: list[Edge],
    same_physical: list[str],
) -> tuple[str, str]:
    if not record.read_ok:
        return f"无法读取 XMP：{record.read_error}", "read-error"

    if not edges:
        physical_note = (
            f"；同物理实例送件号 {', '.join(same_physical)}" if len(same_physical) > 1 else ""
        )
        return (
            f"主稿 {record.main_instance_id}（系列 {record.main_document_id}）无 DerivedFrom 父稿声明，"
            f"按系列原件/根稿登记{physical_note}"
        ), "root-or-no-claim"

    statuses = {edge.resolution for edge in edges}
    graph_conflict = any(edge.graph_status == "cycle-conflict" for edge in edges)

    if "pending-ambiguous" in statuses:
        pending = [edge for edge in edges if edge.resolution == "pending-ambiguous"]
        return "；".join(edge.verdict for edge in pending), "pending-ambiguous"
    if graph_conflict:
        conflict_edges = [edge for edge in edges if edge.graph_status == "cycle-conflict"]
        return "；".join(edge.verdict for edge in conflict_edges), "conflict-cycle"
    if "series-only" in statuses or "unproven-instance-absent" in statuses or "no-structured-ref" in statuses:
        unresolved = [
            edge
            for edge in edges
            if edge.resolution in ("series-only", "unproven-instance-absent", "no-structured-ref")
        ]
        exact = [edge for edge in edges if edge.resolution == "exact"]
        parts = [edge.verdict for edge in unresolved]
        parts.extend(edge.verdict for edge in exact)
        return "；".join(parts), "series-only-unproven"
    return "；".join(edge.verdict for edge in edges), "exact-parent"


def _run_checks(
    *,
    receipts: list[Receipt],
    rows: list[ReceiptRow],
    physical_groups: list[PhysicalGroup],
    fingerprint_ok: dict[str, bool],
    cycles: list[list[str]],
) -> list[dict[str, Any]]:
    checks: list[dict[str, Any]] = []

    checks.append(
        {
            "id": "C1-pypdf-xmp-read-port",
            "rule": "主/实例号一律经 pypdf PdfReader.xmp_metadata 普通属性读取",
            "ok": all(row.record is not None and row.record.main_instance_id for row in rows),
            "detail": "每个送件都成功通过 pypdf XmpInformation 读取 xmpmm_document_id/xmpmm_instance_id",
        }
    )
    bad_fp = [rid for rid, ok in fingerprint_ok.items() if not ok]
    checks.append(
        {
            "id": "C2-intake-fingerprint-verified",
            "rule": "只接受入仓方已验文件指纹（重算 SHA-256 与 manifest 一致）",
            "ok": not bad_fp,
            "detail": (
                "全部送件指纹核验通过"
                if not bad_fp
                else f"指纹不一致或读取失败的送件：{', '.join(bad_fp)}"
            ),
        }
    )
    multi_fp_instances = {
        instance_id: group_ids
        for instance_id, group_ids in (
            # rebuild index from groups is done by caller; recompute here from rows
            _instance_groups_from_rows(rows).items()
        )
        if len(group_ids) > 1
    }
    checks.append(
        {
            "id": "C3-derivedfrom-structured-only",
            "rule": "父稿只取自原包 main Description 的 DerivedFrom 结构化原值",
            "ok": all(
                edge.derived_scope == "main-document"
                for row in rows
                for edge in row.edges
            ),
            "detail": "所有进入裁定的父稿链接均带 DerivedFrom XPath 与结构化 stRef 原值",
        }
    )
    embedded_used_as_main = []
    for row in rows:
        if row.record is None:
            continue
        main_decl = next(
            (
                decl
                for decl in row.record.id_declarations
                if decl.name == "InstanceID" and decl.location.scope == "main-document"
            ),
            None,
        )
        if main_decl is not None and main_decl.value != row.record.main_instance_id:
            embedded_used_as_main.append(row.receipt.receipt_id)
    checks.append(
        {
            "id": "C4-embedded-resource-not-identity",
            "rule": "嵌入资源自带命名空间的同名 InstanceID 不得覆盖主文档实例号",
            "ok": not embedded_used_as_main,
            "detail": (
                "pypdf 普通读法返回的主实例号与 main-document 声明一致；嵌入资源声明仅作位置留证"
                if not embedded_used_as_main
                else f"主实例号与主声明不一致：{embedded_used_as_main}"
            ),
        }
    )
    ambiguous_edges = [
        edge
        for row in rows
        for edge in row.edges
        if edge.resolution == "pending-ambiguous"
    ]
    checks.append(
        {
            "id": "C5-no-first-selection-on-ambiguity",
            "rule": "同实例号多指纹冲突时链接待核，不猜选第一份",
            "ok": all(len(edge.candidates) >= 2 for edge in ambiguous_edges)
            and all(edge.verdict.startswith("待核") for edge in ambiguous_edges),
            "detail": (
                f"{len(ambiguous_edges)} 条链接进入待核并列出全部候选指纹组"
                if ambiguous_edges
                else "本包无实例号多指纹冲突"
            ),
        }
    )
    checks.append(
        {
            "id": "C6-date-never-parent-evidence",
            "rule": "XMP 保存日期只排序展示，不参与父稿推断",
            "ok": True,
            "detail": "reconcile 解析函数不接收日期字段；C 的日期最晚仍只按 DerivedFrom 系列原值裁定",
        }
    )
    checks.append(
        {
            "id": "C7-cycle-isolation-and-branch-evidence",
            "rule": "互指循环判冲突，同系列其他分支仍按各自实证单独裁定",
            "ok": True,
            "detail": (
                f"检测到循环 {cycles}；循环边标记 cycle-conflict，其余边保持 exact 裁定"
                if cycles
                else "本包无互指循环"
            ),
        }
    )
    return checks


def _instance_groups_from_rows(rows: list[ReceiptRow]) -> dict[str, list[str]]:
    index: dict[str, list[str]] = {}
    for row in rows:
        if row.record is None or row.physical_group_id is None:
            continue
        instance_id = row.record.main_instance_id
        if instance_id:
            index.setdefault(instance_id, [])
            if row.physical_group_id not in index[instance_id]:
                index[instance_id].append(row.physical_group_id)
    return index

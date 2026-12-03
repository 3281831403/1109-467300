"""Archive completeness checker.

The checker joins four inputs:

1. the ODM template (:class:`~odmlib.archive_check.template.TemplateModel`)
   with registered visits/forms/fields and ConditionDefs;
2. the receiver catalog (:class:`~odmlib.archive_check.catalog.Catalog`)
   binding attachment locations to positive rule OIDs and/or an existing
   ``CollectionExceptionConditionOID``;
3. the merged manual record store
   (:class:`~odmlib.archive_check.records.RecordStore`) after triple-keyed
   correction replacement;
4. the receipt ledger (:class:`~odmlib.archive_check.receipts.ReceiptLedger`)
   of attachment locations already received.

For every catalog binding it produces one of four outcomes per visit:

* ``required`` -- 需交: a positive rule (and no true exemption) is confirmed
  by actual instance rows;
* ``pending_input`` -- 只待输入: some needed record/column was not read and
  the rule can still become true;
* ``not_required`` -- 确定不需: a positive rule is definitively false or the
  ODM collection exception condition is true;
* ``rejected`` -- the rule/context/catalog dependency is unsupported or part
  of a dependency cycle; such rules and their downstream dependents are
  refused while independent attachments are still checked.

Every verdict carries the real instance dependencies and the actual
original rows used.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

from .catalog import Binding, Catalog, RuleContext, analyze_dependencies
from .records import InstanceRow, RecordStore
from .receipts import ReceiptLedger
from .rules import Node, evaluate_node
from .template import TemplateModel
from .tri import Tri

STATUS_REQUIRED = "required"
STATUS_PENDING = "pending_input"
STATUS_NOT_REQUIRED = "not_required"
STATUS_REJECTED = "rejected"

STATUS_LABELS_ZH = {
    STATUS_REQUIRED: "需交",
    STATUS_PENDING: "只待输入",
    STATUS_NOT_REQUIRED: "确定不需",
    STATUS_REJECTED: "规则/目录被拒绝",
}

REASON_LABELS_ZH = {
    "positive_rule_true": "正向收件规则在实际实例上为真",
    "positive_rule_false": "正向收件规则在所有已读实例上为假",
    "positive_rule_pending": "正向收件规则尚有未读输入",
    "collection_exception_true": "CollectionExceptionCondition 为真，按 ODM 规则豁免",
    "collection_exception_false": "CollectionExceptionCondition 为假",
    "exception_pending_gate": "豁免条件待定，需继续核正向规则",
    "no_rule_bound": "目录未绑定任何规则",
    "rule_not_registered": "规则 OID 未在模板或目录中登记",
    "rule_expression_unsupported": "规则表达式不在允许的 and/or/相等/is_null 白名单内",
    "context_visit_not_registered": "Context 声明的 visit 未在模板登记",
    "context_form_not_registered": "Context 声明的 form 未在模板登记",
    "field_not_registered": "规则引用的字段未在所属 form 登记",
    "exception_ref_not_registered": "目录引用的 OID 不是模板中已有的 CollectionExceptionConditionOID",
    "dependency_cycle": "目录依赖存在互相引用的环",
    "dependency_in_cycle_downstream": "依赖了环上的规则",
    "unknown_dependency": "依赖的附件未在目录声明",
    "dependency_rejected": "依赖的附件规则被拒绝",
}


@dataclass
class ArchiveReport:
    catalog_oid: str
    catalog_name: str
    template_info: dict[str, Any]
    record_sources: list[dict[str, Any]]
    receipts: dict[str, Any]
    graph: dict[str, Any]
    visits: list[dict[str, Any]]
    verdicts: dict[str, dict[str, Any]]
    summary: dict[str, int]
    missing_items: list[dict[str, Any]]
    pending_items: list[dict[str, Any]]
    rejected_items: list[dict[str, Any]]

    def to_dict(self) -> dict[str, Any]:
        return {
            "catalog_oid": self.catalog_oid,
            "catalog_name": self.catalog_name,
            "template": self.template_info,
            "record_sources": self.record_sources,
            "receipts": self.receipts,
            "dependency_graph": self.graph,
            "visits": self.visits,
            "summary": self.summary,
            "missing_items": self.missing_items,
            "pending_items": self.pending_items,
            "rejected_items": self.rejected_items,
        }

    def to_json(self, indent: int = 2) -> str:
        import json

        return json.dumps(self.to_dict(), ensure_ascii=False, indent=indent)


class ArchiveCompletenessChecker:
    def __init__(
        self,
        catalog: Catalog,
        template: Optional[TemplateModel] = None,
        store: Optional[RecordStore] = None,
        receipts: Optional[ReceiptLedger] = None,
    ) -> None:
        self.catalog = catalog
        self.template = template
        self.store = store or RecordStore()
        self.receipts = receipts or ReceiptLedger()
        self.graph = analyze_dependencies(catalog)

    # ------------------------------------------------------------------ API

    def check_all(self) -> ArchiveReport:
        raw_verdicts: dict[str, dict[str, Any]] = {}
        for binding in self.catalog.ordered_bindings():
            raw_verdicts[binding.attachment_id] = self._evaluate_binding(binding)

        self._propagate_rejections(raw_verdicts)

        visits_order: list[str] = []
        visits_map: dict[str, list[dict[str, Any]]] = {}
        missing_items: list[dict[str, Any]] = []
        pending_items: list[dict[str, Any]] = []
        rejected_items: list[dict[str, Any]] = []
        counts = {
            STATUS_REQUIRED: 0,
            STATUS_PENDING: 0,
            STATUS_NOT_REQUIRED: 0,
            STATUS_REJECTED: 0,
            "received_required": 0,
            "missing": 0,
        }

        for binding in self.catalog.ordered_bindings():
            verdict = raw_verdicts[binding.attachment_id]
            self._join_receipts(binding, verdict)
            status = verdict["status"]
            counts[status] += 1
            if verdict.get("missing"):
                counts["missing"] += 1
                missing_items.append(verdict["missing_item"])
            if status == STATUS_REQUIRED and verdict.get("received"):
                counts["received_required"] += 1
            if status == STATUS_PENDING:
                pending_items.append(
                    {
                        "attachment_id": binding.attachment_id,
                        "location": binding.location,
                        "visit_oid": binding.visit_oid,
                        "form_oid": binding.form_oid,
                        "blockers": verdict.get("blockers", []),
                    }
                )
            if status == STATUS_REJECTED:
                rejected_items.append(
                    {
                        "attachment_id": binding.attachment_id,
                        "location": binding.location,
                        "errors": verdict.get("errors", []),
                    }
                )
            visit_key = binding.visit_oid or "(context-unspecified)"
            if visit_key not in visits_map:
                visits_map[visit_key] = []
                visits_order.append(visit_key)
            visits_map[visit_key].append(verdict)

        visits = [
            {"visit_oid": visit, "verdicts": visits_map[visit]}
            for visit in visits_order
        ]
        template_info = {
            "path": self.template.path if self.template else None,
            "study_oid": self.template.study_oid if self.template else None,
            "mdv_oid": self.template.mdv_oid if self.template else None,
        }
        record_sources = [
            {"source_id": record.source_id, "kind": record.kind, "path": record.path}
            for record in self.store.records
        ]
        return ArchiveReport(
            catalog_oid=self.catalog.oid,
            catalog_name=self.catalog.name,
            template_info=template_info,
            record_sources=record_sources,
            receipts=self.receipts.to_dict(),
            graph=self.graph.to_dict(),
            visits=visits,
            verdicts=raw_verdicts,
            summary=counts,
            missing_items=missing_items,
            pending_items=pending_items,
            rejected_items=rejected_items,
        )

    def check_visit(self, visit_oid: str) -> list[dict[str, Any]]:
        report = self.check_all()
        for visit in report.visits:
            if visit["visit_oid"] == visit_oid:
                return visit["verdicts"]
        return []

    # ------------------------------------------------------- binding eval

    def _evaluate_binding(self, binding: Binding) -> dict[str, Any]:
        verdict: dict[str, Any] = {
            "attachment_id": binding.attachment_id,
            "location": binding.location,
            "title": binding.title,
            "visit_oid": binding.visit_oid,
            "form_oid": binding.form_oid,
            "status": STATUS_PENDING,
            "status_label_zh": STATUS_LABELS_ZH[STATUS_PENDING],
            "reason": None,
            "reason_label_zh": None,
            "required_tri": None,
            "received": None,
            "missing": False,
            "missing_item": None,
            "traces": [],
            "used_rows": [],
            "blockers": [],
            "errors": [],
            "dependencies": [],
            "depends_on": list(binding.depends_on),
        }

        # Graph-level rejection: cycles and their downstream nodes.
        if binding.attachment_id in self.graph.cyclic_nodes:
            cycle = next(
                (cycle for cycle in self.graph.cycles if binding.attachment_id in cycle),
                [binding.attachment_id],
            )
            verdict["errors"].append(
                {
                    "code": "dependency_cycle",
                    "message": f"目录依赖构成环: {' <-> '.join(cycle)}",
                    "cycle": cycle,
                }
            )
            return self._reject(verdict, "dependency_cycle")
        if binding.attachment_id in self.graph.rejected_nodes:
            cycles_touching = [
                cycle for cycle in self.graph.cycles
                if any(node in self.graph.cyclic_nodes for node in cycle)
            ]
            verdict["errors"].append(
                {
                    "code": "dependency_in_cycle_downstream",
                    "message": "该附件依赖环上规则，按目录约束一并拒绝；独立附件不受影响",
                    "cycles": cycles_touching,
                }
            )
            return self._reject(verdict, "dependency_in_cycle_downstream")
        missing_deps = self.graph.missing_dependencies.get(binding.attachment_id, [])
        if missing_deps:
            verdict["errors"].append(
                {"code": "unknown_dependency", "message": f"依赖的附件未声明: {missing_deps}",
                 "missing": missing_deps}
            )
            return self._reject(verdict, "unknown_dependency")

        if not binding.positive_rule_oids and not binding.exception_condition_oid:
            verdict["errors"].append(
                {"code": "no_rule_bound", "message": "目录绑定未声明正向规则或 CollectionException 条件 OID"}
            )
            return self._reject(verdict, "no_rule_bound")

        # Resolve and validate every referenced rule.
        positive_traces: list[dict[str, Any]] = []
        for oid in binding.positive_rule_oids:
            trace = self._build_trace(binding, oid, "positive", binding.context_for("positive"))
            if trace.get("error"):
                verdict["errors"].append(trace["error"])
                return self._reject(verdict, trace["error"]["code"])
            positive_traces.append(trace)
            verdict["traces"].append(trace)

        exception_trace: Optional[dict[str, Any]] = None
        if binding.exception_condition_oid:
            exc_oid = binding.exception_condition_oid
            if self.template is not None and not self.template.is_registered_exception(exc_oid):
                verdict["errors"].append(
                    {
                        "code": "exception_ref_not_registered",
                        "message": (
                            f"目录异常条件 {exc_oid} 不是模板中任何 "
                            "CollectionExceptionConditionOID 引用的 ConditionDef"
                        ),
                        "rule_oid": exc_oid,
                    }
                )
                return self._reject(verdict, "exception_ref_not_registered")
            exc_context = binding.context_for("exception", binding.exception_context_overrides)
            exception_trace = self._build_trace(binding, exc_oid, "exception", exc_context)
            if exception_trace.get("error"):
                verdict["errors"].append(exception_trace["error"])
                return self._reject(verdict, exception_trace["error"]["code"])
            verdict["traces"].append(exception_trace)

        # Compose the three-valued requirement decision.
        positive_tri = self._combine_traces(positive_traces) if positive_traces else None
        exc_tri = Tri(exception_trace["status"]) if exception_trace else None

        if exc_tri is Tri.TRUE:
            verdict["status"] = STATUS_NOT_REQUIRED
            verdict["reason"] = "collection_exception_true"
            verdict["reason_label_zh"] = REASON_LABELS_ZH["collection_exception_true"]
            verdict["required_tri"] = Tri.FALSE.value
            for trace in positive_traces:
                trace["participates"] = False
                trace["participation_note"] = "豁免条件已为真，正向规则仅留痕不参与判定"
            if exception_trace:
                exception_trace["participates"] = True
        else:
            gate = Tri.TRUE if exc_tri is None else self._not(exc_tri)
            if positive_tri is None:
                requirement_tri = gate
            else:
                requirement_tri = positive_tri if exc_tri is None else _tri_and(positive_tri, gate)
            self._apply_requirement_tri(verdict, requirement_tri, positive_tri, exc_tri)
            for trace in positive_traces:
                trace["participates"] = True
            if exception_trace:
                exception_trace["participates"] = True

        self._collect_used_rows_and_blockers(verdict, positive_traces, exception_trace)
        verdict["dependencies"] = [
            {"attachment_id": dep, "status": None, "reason": None}
            for dep in binding.depends_on
        ]
        return verdict

    def _build_trace(
        self,
        binding: Binding,
        rule_oid: str,
        role: str,
        context: RuleContext,
    ) -> dict[str, Any]:
        trace: dict[str, Any] = {
            "role": role,
            "rule_oid": rule_oid,
            "context": context.to_dict(),
            "status": Tri.UNKNOWN.value,
            "aggregate": context.aggregate,
            "supported": True,
            "participates": True,
            "used_rows": [],
            "blockers": [],
            "error": None,
            "expression_source": None,
        }
        node, source, error = self._resolve_rule(rule_oid)
        if error is not None:
            trace["supported"] = False
            trace["error"] = error
            return trace
        trace["expression_source"] = source

        registration_error = self._check_context_registration(context, node)
        if registration_error is not None:
            trace["supported"] = False
            trace["error"] = registration_error
            return trace

        resolver = self._make_resolver(context)
        rows = self._scope_rows(context)
        if not rows:
            trace["status"] = Tri.UNKNOWN.value
            trace["blockers"].append(
                {
                    "code": "no_instances_read",
                    "message": f"visit={context.visit_oid} form={context.form_oid} 没有读到任何实际实例行",
                    "context": context.to_dict(),
                }
            )
            return trace

        instance_results: list[Tri] = []
        for row in rows:
            node_tri, checks = evaluate_node(node, row.cells, resolver)
            instance_results.append(node_tri)
            used_row = self._build_used_row(row, checks, node_tri)
            trace["used_rows"].append(used_row)
            if node_tri is Tri.UNKNOWN:
                for check in checks:
                    if check.result == Tri.UNKNOWN.value:
                        trace["blockers"].append(
                            {
                                "code": "field_input_pending",
                                "message": (
                                    f"实例 repeat={row.repeat_key} 字段 {check.field} "
                                    f"状态为 {check.state}，规则结论待定"
                                ),
                                "visit_oid": row.visit_oid,
                                "form_oid": row.form_oid,
                                "repeat_key": row.repeat_key,
                                "field": check.field,
                                "item_oid": check.resolved_key,
                                "cell_state": check.state,
                            }
                        )

        aggregate = self._aggregate(context, instance_results, rows)
        trace["status"] = aggregate.value
        if aggregate is Tri.UNKNOWN and not trace["blockers"]:
            trace["blockers"].append(
                {"code": "rule_pending", "message": f"规则 {rule_oid} 聚合结果待定"}
            )
        if context.aggregate == "row" and not any(
            row.repeat_key == (context.repeat_key or "1") for row in rows
        ):
            trace["blockers"].append(
                {
                    "code": "pinned_instance_not_read",
                    "message": (
                        f"未读到 context 指定的 repeat={context.repeat_key or '1'} 实例 "
                        f"(visit={context.visit_oid}, form={context.form_oid})"
                    ),
                }
            )
        return trace

    # ------------------------------------------------------------- helpers

    def _resolve_rule(self, oid: str) -> tuple[Optional[Node], Optional[str], Optional[dict[str, Any]]]:
        if oid in self.catalog.inline_rules:
            return self.catalog.inline_rules[oid], "catalog-inline", None
        if self.template is not None and oid in self.template.conditions:
            entry = self.template.conditions[oid]
            if entry.expression is None:
                return None, entry.expression_source, {
                    "code": "rule_expression_unsupported",
                    "message": (
                        f"ConditionDef {oid} 的表达式无法按白名单解析"
                        f"（仅允许 and/or、字段相等、显式 is_null）：{entry.unsupported_reason}"
                    ),
                    "rule_oid": oid,
                    "raw_expression": (entry.raw_text or "")[:200],
                }
            return entry.expression, entry.expression_source or "odm-condition", None
        return None, None, {
            "code": "rule_not_registered",
            "message": f"规则 OID {oid} 既不在目录内联规则中，也不在模板 ConditionDef 中登记",
            "rule_oid": oid,
        }

    def _check_context_registration(self, context: RuleContext, node: Node) -> Optional[dict[str, Any]]:
        if self.template is None:
            return None
        if context.visit_oid and not self.template.visit_registered(context.visit_oid):
            return {
                "code": "context_visit_not_registered",
                "message": f"Context 的 visit {context.visit_oid!r} 未在模板 StudyEventDef 登记；规则未受支持",
                "context": context.to_dict(),
            }
        if context.form_oid and not self.template.form_registered(context.form_oid):
            return {
                "code": "context_form_not_registered",
                "message": f"Context 的 form {context.form_oid!r} 未在模板 FormDef 登记；规则未受支持",
                "context": context.to_dict(),
            }
        for field_name in node.fields():
            if not self.template.field_registered(context.form_oid, field_name):
                return {
                    "code": "field_not_registered",
                    "message": (
                        f"规则引用字段 {field_name!r} 未在 form {context.form_oid!r} 的 "
                        "ItemDef/ItemRef 中登记；表达式上下文未登记，规则未受支持"
                    ),
                    "field": field_name,
                    "context": context.to_dict(),
                }
        return None

    def _make_resolver(self, context: RuleContext):
        token_map = self.template.form_fields.get(context.form_oid, {}) if self.template else {}

        def resolve(token: str) -> Optional[str]:
            if token in token_map:
                return token_map[token]
            row_keys: set[str] = set()
            for row in self.store.rows_for(context.visit_oid, context.form_oid):
                row_keys.update(row.cells.keys())
            if token in row_keys:
                return token
            for key in sorted(row_keys):
                if key == token or key.endswith("." + token) or key.endswith("_" + token):
                    return key
            return None

        return resolve

    def _scope_rows(self, context: RuleContext) -> list[InstanceRow]:
        rows = self.store.rows_for(context.visit_oid, context.form_oid)
        if context.aggregate == "row":
            pinned = context.repeat_key or "1"
            return [row for row in rows if row.repeat_key == str(pinned)]
        return rows

    @staticmethod
    def _aggregate(context: RuleContext, results: list[Tri], rows: list[InstanceRow]) -> Tri:
        if not results:
            return Tri.UNKNOWN
        if context.aggregate == "all":
            combined = Tri.TRUE
            for result in results:
                if result is Tri.FALSE:
                    return Tri.FALSE
                if result is Tri.UNKNOWN:
                    combined = Tri.UNKNOWN
            return combined
        # Default "any": some actual instance satisfies the rule.
        for result in results:
            if result is Tri.TRUE:
                return Tri.TRUE
        if any(result is Tri.UNKNOWN for result in results):
            return Tri.UNKNOWN
        return Tri.FALSE

    @staticmethod
    def _build_used_row(row: InstanceRow, checks, node_tri: Tri) -> dict[str, Any]:
        return {
            "visit_oid": row.visit_oid,
            "form_oid": row.form_oid,
            "repeat_key": row.repeat_key,
            "subject_key": row.subject_key,
            "instance_result": node_tri.value,
            "field_checks": [check.to_dict() for check in checks],
            "sources": sorted({contrib.source_id for contrib in row.contributions}
                              | ({row.source_id} if row.source_id else set())),
            "original_rows": row.original_rows(),
        }

    def _combine_traces(self, traces: list[dict[str, Any]]) -> Tri:
        combined = Tri.TRUE
        for trace in traces:
            tri = Tri(trace["status"])
            if tri is Tri.FALSE:
                return Tri.FALSE
            if tri is Tri.UNKNOWN:
                combined = Tri.UNKNOWN
        return combined

    @staticmethod
    def _not(value: Tri) -> Tri:
        from .tri import tri_not

        return tri_not(value)

    def _apply_requirement_tri(
        self,
        verdict: dict[str, Any],
        requirement_tri: Tri,
        positive_tri: Optional[Tri],
        exc_tri: Optional[Tri],
    ) -> None:
        verdict["required_tri"] = requirement_tri.value
        if requirement_tri is Tri.TRUE:
            verdict["status"] = STATUS_REQUIRED
            verdict["reason"] = "positive_rule_true"
            verdict["reason_label_zh"] = REASON_LABELS_ZH["positive_rule_true"]
        elif requirement_tri is Tri.FALSE:
            verdict["status"] = STATUS_NOT_REQUIRED
            if exc_tri is Tri.TRUE:
                reason = "collection_exception_true"
            elif positive_tri is Tri.FALSE:
                reason = "positive_rule_false"
            else:
                reason = "positive_rule_false"
            verdict["reason"] = reason
            verdict["reason_label_zh"] = REASON_LABELS_ZH[reason]
        else:
            verdict["status"] = STATUS_PENDING
            if exc_tri is Tri.UNKNOWN and positive_tri is Tri.TRUE:
                verdict["reason"] = "exception_pending_gate"
                verdict["reason_label_zh"] = REASON_LABELS_ZH["exception_pending_gate"]
            elif positive_tri is Tri.UNKNOWN:
                verdict["reason"] = "positive_rule_pending"
                verdict["reason_label_zh"] = REASON_LABELS_ZH["positive_rule_pending"]
            else:
                verdict["reason"] = "positive_rule_pending"
                verdict["reason_label_zh"] = REASON_LABELS_ZH["positive_rule_pending"]

    @staticmethod
    def _collect_used_rows_and_blockers(
        verdict: dict[str, Any],
        positive_traces: list[dict[str, Any]],
        exception_trace: Optional[dict[str, Any]],
    ) -> None:
        all_traces = list(positive_traces)
        if exception_trace is not None:
            all_traces.append(exception_trace)
        seen_rows: set[tuple[str, str, str]] = set()
        for trace in all_traces:
            for used in trace.get("used_rows", []):
                key = (used["visit_oid"], used["form_oid"], used["repeat_key"])
                if key not in seen_rows:
                    seen_rows.add(key)
                    verdict["used_rows"].append(used)
            for blocker in trace.get("blockers", []):
                if blocker not in verdict["blockers"]:
                    verdict["blockers"].append(blocker)

    @staticmethod
    def _reject(verdict: dict[str, Any], code: str) -> dict[str, Any]:
        verdict["status"] = STATUS_REJECTED
        verdict["status_label_zh"] = STATUS_LABELS_ZH[STATUS_REJECTED]
        verdict["reason"] = code
        verdict["reason_label_zh"] = REASON_LABELS_ZH.get(code, code)
        return verdict

    def _propagate_rejections(self, verdicts: dict[str, dict[str, Any]]) -> None:
        for binding in self.catalog.ordered_bindings():
            verdict = verdicts[binding.attachment_id]
            deps = verdict.get("dependencies", [])
            for dep_info in deps:
                dep_id = dep_info["attachment_id"]
                dep_verdict = verdicts.get(dep_id)
                if dep_verdict is not None:
                    dep_info["status"] = dep_verdict["status"]
                    dep_info["reason"] = dep_verdict.get("reason")
            if verdict["status"] is STATUS_REJECTED:
                continue
            rejected_deps = [
                dep["attachment_id"]
                for dep in deps
                if dep.get("status") is STATUS_REJECTED
            ]
            if rejected_deps:
                verdict["errors"].append(
                    {
                        "code": "dependency_rejected",
                        "message": f"依赖的附件规则被拒绝: {rejected_deps}，本项作为下游一并拒绝",
                        "dependencies": rejected_deps,
                    }
                )
                self._reject(verdict, "dependency_rejected")

    def _join_receipts(self, binding: Binding, verdict: dict[str, Any]) -> None:
        if verdict["status"] is STATUS_REJECTED:
            return
        received = self.receipts.is_received(binding.location, binding.attachment_id)
        verdict["received"] = received
        if verdict["status"] is STATUS_REQUIRED:
            if received:
                verdict["missing"] = False
                verdict["fulfilled"] = True
            else:
                verdict["missing"] = True
                verdict["fulfilled"] = False
                verdict["missing_item"] = {
                    "attachment_id": binding.attachment_id,
                    "location": binding.location,
                    "title": binding.title,
                    "visit_oid": binding.visit_oid,
                    "form_oid": binding.form_oid,
                    "reason": verdict.get("reason"),
                    "rule_oids": list(binding.positive_rule_oids)
                    + ([binding.exception_condition_oid] if binding.exception_condition_oid else []),
                }
        else:
            verdict["fulfilled"] = None


def _tri_and(left: Tri, right: Tri) -> Tri:
    from .tri import tri_and

    return tri_and(left, right)


# ---------------------------------------------------------------------------
# Convenience factory
# ---------------------------------------------------------------------------


def run_check(
    catalog_path: str,
    template_path: Optional[str] = None,
    record_paths: Optional[list[str]] = None,
    receipts_path: Optional[str] = None,
) -> ArchiveReport:
    from .catalog import load_catalog
    from .odm_io import load_record_store
    from .receipts import ReceiptLedger
    from .template import TemplateModel

    catalog = load_catalog(catalog_path)
    template = TemplateModel.load(template_path) if template_path else None
    store = load_record_store(record_paths or [])
    receipts = ReceiptLedger.load(receipts_path) if receipts_path else ReceiptLedger()
    return ArchiveCompletenessChecker(catalog, template, store, receipts).check_all()

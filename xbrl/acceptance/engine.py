"""Evaluation engine: turn a source document + hand-off into fact routing views."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import InvalidOperation
from typing import Any

from xbrl.acceptance.extractor import extract_ixbrl_file, extract_xbrl_file, interpret_decimal
from xbrl.acceptance.handoff import AcceptanceRow, HandoffCatalog
from xbrl.acceptance.model import SUPPORTED_TYPED_KINDS, ContextView, DimensionMember, FactOccurrence, SourceDocument


@dataclass
class ProhibitionHit:
    prohibition_row_id: str
    condition_type: str
    axis: str
    dimension: str
    lexical: str
    resolved: str
    target: str
    shadowed: bool
    binding_chain: list[dict[str, Any]]
    member_path: str

    @property
    def truly_points_to_target(self) -> bool:
        return self.resolved == self.target

    def to_dict(self) -> dict[str, Any]:
        return {
            "prohibition_row": self.prohibition_row_id,
            "condition_type": self.condition_type,
            "axis": self.axis,
            "dimension": self.dimension,
            "lexical": self.lexical,
            "resolved": self.resolved,
            "target": self.target,
            "truly_points_to_target": self.truly_points_to_target,
            "shadowed_prefix": self.shadowed,
            "binding_chain": self.binding_chain,
            "member_path": self.member_path,
        }


@dataclass
class RowDecision:
    row_id: str
    order: int
    table: str
    table_label: str
    kind: str
    axis: str
    optional: bool
    checks_passed: bool = False
    route_allowed: bool = False
    adopted: bool = False
    matched_dimensions: list[dict[str, Any]] = field(default_factory=list)
    effective_dimensions: list[dict[str, Any]] = field(default_factory=list)
    applied_defaults: list[dict[str, Any]] = field(default_factory=list)
    missing_dimensions: list[str] = field(default_factory=list)
    extra_dimensions: list[dict[str, Any]] = field(default_factory=list)
    failure_reasons: list[str] = field(default_factory=list)
    prohibition_checks: list[dict[str, Any]] = field(default_factory=list)
    prohibition_hit: ProhibitionHit | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "row_id": self.row_id,
            "order": self.order,
            "table": self.table,
            "table_label": self.table_label,
            "kind": self.kind,
            "axis": self.axis,
            "optional_route": self.optional,
            "checks_passed": self.checks_passed,
            "route_allowed": self.route_allowed,
            "adopted": self.adopted,
            "matched_dimensions": self.matched_dimensions,
            "effective_dimensions": self.effective_dimensions,
            "applied_defaults": self.applied_defaults,
            "missing_dimensions": self.missing_dimensions,
            "extra_dimensions": self.extra_dimensions,
            "failure_reasons": self.failure_reasons,
            "prohibition_checks": self.prohibition_checks,
            "active_prohibition": self.prohibition_hit.to_dict() if self.prohibition_hit else None,
        }


@dataclass
class Assignment:
    occurrence_id: str
    fact_order: int
    concept_lexical: str
    concept_resolved: str
    context_id: str
    table: str
    table_label: str
    row_id: str
    row_order: int
    optional_row: bool
    basis: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "occurrence_id": self.occurrence_id,
            "fact_order": self.fact_order,
            "concept": self.concept_lexical,
            "concept_resolved": self.concept_resolved,
            "context_id": self.context_id,
            "table": self.table,
            "table_label": self.table_label,
            "adopted_row": self.row_id,
            "row_order": self.row_order,
            "optional_row": self.optional_row,
            "basis": self.basis,
        }


@dataclass
class FactView:
    fact: FactOccurrence
    context: ContextView | None
    catalog_concept: str | None
    row_decisions: list[RowDecision] = field(default_factory=list)
    assignments: list[Assignment] = field(default_factory=list)
    prohibition_hits: list[ProhibitionHit] = field(default_factory=list)
    missing_dimensions: list[str] = field(default_factory=list)
    blocked_tables: list[dict[str, Any]] = field(default_factory=list)
    status: str = "unevaluated"

    def to_dict(self) -> dict[str, Any]:
        return {
            "fact": self.fact.to_dict(),
            "context": self.context.to_dict() if self.context else None,
            "catalog_concept": self.catalog_concept,
            "status": self.status,
            "actual_subtables": [
                {
                    "table": assignment.table,
                    "table_label": assignment.table_label,
                    "adopted_row": assignment.row_id,
                    "row_order": assignment.row_order,
                    "basis": assignment.basis,
                }
                for assignment in self.assignments
            ],
            "adopted_acceptance_rows": [
                {
                    "table": decision.table,
                    "row_id": decision.row_id,
                    "order": decision.order,
                    "optional": decision.optional,
                }
                for decision in self.row_decisions
                if decision.adopted
            ],
            "active_prohibitions": [hit.to_dict() for hit in self.prohibition_hits],
            "missing_dimensions": self.missing_dimensions,
            "blocked_tables": self.blocked_tables,
            "row_decisions": [decision.to_dict() for decision in self.row_decisions],
        }


@dataclass
class EvaluationResult:
    source: SourceDocument
    catalog: HandoffCatalog
    views: list[FactView]

    def view_for(self, occurrence_id: str) -> FactView | None:
        for view in self.views:
            if view.fact.occurrence_id == occurrence_id:
                return view
        return None

    def assignments(self) -> list[Assignment]:
        return [assignment for view in self.views for assignment in view.assignments]

    def prohibition_hits(self) -> list[ProhibitionHit]:
        return [hit for view in self.views for hit in view.prohibition_hits]

    def assignment_map(self) -> dict[str, dict[str, Assignment]]:
        result: dict[str, dict[str, Assignment]] = {}
        for view in self.views:
            result[view.fact.occurrence_id] = {assignment.table: assignment for assignment in view.assignments}
        return result

    def counts(self) -> dict[str, int]:
        return {
            "distinct_original_occurrences": len(self.views),
            "assignment_bases": len(self.assignments()),
            "quarantined_facts": sum(1 for view in self.views if view.status == "quarantined"),
            "incomplete_facts": sum(1 for view in self.views if view.status == "incomplete"),
            "released_facts": sum(1 for view in self.views if view.status == "released"),
            "prohibition_hits": len(self.prohibition_hits()),
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": self.source.to_dict(),
            "handoff": {"handoff_id": self.catalog.handoff_id, "version": self.catalog.version},
            "counts": self.counts(),
            "facts": [view.to_dict() for view in self.views],
        }


def _catalog_concept_index(catalog: HandoffCatalog) -> dict[str, str]:
    index: dict[str, str] = {}
    for concept_lexical in catalog.concepts:
        index[catalog.clark(concept_lexical)] = concept_lexical
    return index


def _members_for_axis(context: ContextView, axis: str, dimension_clark: str) -> list[DimensionMember]:
    axes = ("segment", "scenario") if axis == "any" else (axis,)
    return [
        member for member in context.members if member.axis in axes and member.dimension.resolved == dimension_clark
    ]


def _present_dimensions(context: ContextView, axis: str) -> set[str]:
    axes = ("segment", "scenario") if axis == "any" else (axis,)
    return {member.dimension.resolved for member in context.members if member.axis in axes}


def _describe_actual_member(member: DimensionMember, catalog: HandoffCatalog, spec: dict[str, Any]) -> dict[str, Any]:
    if member.kind == "explicit":
        return {
            "source": "explicit",
            "member_kind": "explicit",
            "raw": member.raw_text,
            "member_qname": member.member.to_dict() if member.member else None,
            "value": member.member.resolved if member.member else member.raw_text,
        }

    kind = catalog.typed_kind_for(
        # The dimension lexical is supplied by the caller via spec linkage;
        # typed_domains lookup happens in the caller and passes kind here.
        str(spec.get("_dimension_lexical", "")),
        spec,
    )
    if kind not in SUPPORTED_TYPED_KINDS:
        return {
            "source": "typed",
            "member_kind": "typed",
            "typed_kind": kind,
            "raw": member.raw_text,
            "unsupported": True,
        }
    if kind == "qname":
        return {
            "source": "typed",
            "member_kind": "typed",
            "typed_kind": "qname",
            "raw": member.raw_text,
            "qname": member.qname.to_dict() if member.qname else None,
            "value": member.qname.resolved if member.qname else None,
        }
    if kind == "decimal":
        decimal_text: str | None = None
        parse_error: str | None = None
        try:
            decimal_text = str(interpret_decimal(member.raw_text))
        except (InvalidOperation, ValueError):
            parse_error = f"invalid_decimal:{member.raw_text!r}"
        return {
            "source": "typed",
            "member_kind": "typed",
            "typed_kind": "decimal",
            "raw": member.raw_text,
            "decimal": decimal_text,
            "parse_error": parse_error,
            "value": decimal_text,
        }
    return {
        "source": "typed",
        "member_kind": "typed",
        "typed_kind": "text",
        "raw": member.raw_text,
        "text": member.text_value if member.text_value is not None else member.raw_text,
        "value": member.text_value if member.text_value is not None else member.raw_text,
    }


def _evaluate_prohibition(row: AcceptanceRow, context: ContextView) -> ProhibitionHit | None:
    condition = row.condition or {}
    axis = str(condition.get("axis", "scenario"))
    dimension_lexical = str(condition["dimension"])
    target_namespace = str(condition["target_namespace"])
    target_local = str(condition["target_local"])
    target = f"{{{target_namespace}}}{target_local}"
    # Prohibition conditions are expressed with hand-off prefixes; the caller
    # resolves the dimension against the catalog and passes the clark via the
    # row's resolved condition cache attached by the engine.
    dimension_clark = condition.get("_dimension_clark", dimension_lexical)

    for member in context.members:
        if member.axis != axis or member.dimension.resolved != dimension_clark:
            continue
        if member.kind != "typed" or member.qname is None:
            continue
        qname = member.qname
        if not qname.matches(target_namespace, target_local):
            continue
        chain = [item.to_dict() for item in qname.chain]
        shadowed = len(qname.chain) > 1 and any(
            declaration.namespace != qname.chain[0].namespace for declaration in qname.chain[1:]
        )
        return ProhibitionHit(
            prohibition_row_id=row.row_id,
            condition_type=str(condition.get("type", "typed_qname_resolves_to")),
            axis=axis,
            dimension=dimension_lexical,
            lexical=qname.lexical,
            resolved=qname.resolved,
            target=target,
            shadowed=shadowed,
            binding_chain=chain,
            member_path=member.path,
        )
    return None


def _evaluate_positive_row(
    row: AcceptanceRow, fact: FactOccurrence, context: ContextView, catalog: HandoffCatalog
) -> RowDecision:
    decision = RowDecision(
        row_id=row.row_id,
        order=row.order,
        table=row.table,
        table_label=row.table_label,
        kind=row.kind,
        axis=row.axis,
        optional=row.optional,
    )

    check_by_dimension: dict[str, dict[str, Any]] = {}
    for check in row.checks:
        dimension = str(check.get("dimension", ""))
        if dimension:
            check_by_dimension[dimension] = check

    # Ordered dimension specs: required dimensions first (in hand-off order),
    # then check-only dimensions.
    dimension_lexicals: list[str] = []
    for lexical in row.required_dimensions:
        if lexical not in dimension_lexicals:
            dimension_lexicals.append(lexical)
    for check in row.checks:
        lexical = str(check.get("dimension", ""))
        if lexical and lexical not in dimension_lexicals:
            dimension_lexicals.append(lexical)

    known_clarks: set[str] = set()
    for lexical in dimension_lexicals:
        known_clarks.add(catalog.clark(lexical))
    for default_lexical in row.defaults:
        known_clarks.add(catalog.clark(default_lexical))

    for dimension_lexical in dimension_lexicals:
        dimension_clark = catalog.clark(dimension_lexical)
        spec = dict(check_by_dimension.get(dimension_lexical, {}))
        spec["_dimension_lexical"] = dimension_lexical
        members = _members_for_axis(context, row.axis, dimension_clark)

        if members:
            member = members[0]
            if spec.get("member_kind") and member.kind != spec["member_kind"]:
                decision.failure_reasons.append(
                    f"dimension_kind_mismatch:{dimension_lexical}:expected={spec['member_kind']},actual={member.kind}"
                )
            described = _describe_actual_member(member, catalog, spec)
            if described.get("unsupported"):
                decision.failure_reasons.append(f"unsupported_typed_kind:{dimension_lexical}:{described['typed_kind']}")
            if described.get("parse_error"):
                decision.failure_reasons.append(described["parse_error"])
            if spec.get("expect_member"):
                expected = catalog.resolve(str(spec["expect_member"]))
                actual = member.member.resolved if member.member else None
                if actual != expected.resolved:
                    decision.failure_reasons.append(
                        f"unexpected_member:{dimension_lexical}:expected={expected.resolved},actual={actual}"
                    )
            decision.matched_dimensions.append(
                {"dimension": dimension_lexical, "resolved_dimension": dimension_clark, **described}
            )
            decision.effective_dimensions.append(
                {
                    "dimension": dimension_lexical,
                    "resolved_dimension": dimension_clark,
                    "source": described["source"],
                    "value": described.get("value"),
                    "representation": described,
                }
            )
            continue

        default = row.defaults.get(dimension_lexical)
        if default is not None:
            default_record = {
                "dimension": dimension_lexical,
                "value": default.get("value"),
                "member": default.get("member"),
                "member_resolved": (catalog.clark(str(default["member"])) if default.get("member") else None),
                "source": "concept-caliber-default",
                "row_id": row.row_id,
            }
            decision.applied_defaults.append(default_record)
            decision.matched_dimensions.append(
                {
                    "dimension": dimension_lexical,
                    "resolved_dimension": dimension_clark,
                    "source": "default",
                    "value": default.get("value"),
                    "member_qname": default.get("member"),
                }
            )
            decision.effective_dimensions.append(
                {
                    "dimension": dimension_lexical,
                    "resolved_dimension": dimension_clark,
                    "source": "default",
                    "value": default.get("value"),
                    "member": default.get("member"),
                    "member_resolved": default_record["member_resolved"],
                    "default_row": row.row_id,
                }
            )
            continue

        decision.missing_dimensions.append(dimension_lexical)

    present = _present_dimensions(context, row.axis)
    for present_clark in sorted(present - known_clarks):
        # Find the document-side QName for a readable label.
        label = present_clark
        for member in context.members:
            if member.dimension.resolved == present_clark:
                label = member.dimension.lexical
                break
        extra_record = {"dimension": label, "resolved_dimension": present_clark}
        decision.extra_dimensions.append(extra_record)
        if not row.allow_extra_dimensions:
            decision.failure_reasons.append(f"extra_dimension_not_allowed:{label}")

    decision.checks_passed = not decision.missing_dimensions and not decision.failure_reasons
    decision.route_allowed = decision.checks_passed
    return decision


def evaluate_document(document: SourceDocument, catalog: HandoffCatalog) -> EvaluationResult:
    concept_index = _catalog_concept_index(catalog)
    views: list[FactView] = []

    for fact in document.facts:
        context = document.context(fact.context_ref)
        catalog_concept = concept_index.get(fact.concept.resolved)
        view = FactView(fact=fact, context=context, catalog_concept=catalog_concept)

        if context is None:
            view.status = "context-missing"
            views.append(view)
            continue
        if catalog_concept is None:
            view.status = "no-handoff-row"
            views.append(view)
            continue

        rows = catalog.concept_rows(catalog_concept)
        positive_rows = [row for row in rows if row.is_positive]
        prohibition_rows = [row for row in rows if row.is_prohibition]

        decisions: dict[str, RowDecision] = {}
        for row in positive_rows:
            decision = _evaluate_positive_row(row, fact, context, catalog)
            decisions[row.row_id] = decision
            view.row_decisions.append(decision)

        # Resolve prohibition condition dimension clarks against the catalog.
        for prohibition in prohibition_rows:
            condition = dict(prohibition.condition or {})
            condition["_dimension_clark"] = catalog.clark(str(condition["dimension"]))
            enriched = AcceptanceRow(
                row_id=prohibition.row_id,
                order=prohibition.order,
                table=prohibition.table,
                kind=prohibition.kind,
                axis=prohibition.axis,
                required_dimensions=prohibition.required_dimensions,
                checks=prohibition.checks,
                defaults=prohibition.defaults,
                allow_extra_dimensions=prohibition.allow_extra_dimensions,
                optional=prohibition.optional,
                linked_row=prohibition.linked_row,
                condition=condition,
                table_label=prohibition.table_label,
                description=prohibition.description,
            )
            hit = _evaluate_prohibition(enriched, context)
            linked = decisions.get(prohibition.linked_row or "")
            check_record: dict[str, Any] = {
                "prohibition_row": prohibition.row_id,
                "linked_positive_row": prohibition.linked_row,
                "fired": hit is not None,
            }
            if hit is not None:
                check_record["hit"] = hit.to_dict()
                view.prohibition_hits.append(hit)
                if linked is not None:
                    linked.prohibition_hit = hit
                    linked.prohibition_checks.append(check_record)
                    linked.route_allowed = False
                    view.blocked_tables.append(
                        {
                            "table": linked.table,
                            "table_label": linked.table_label,
                            "positive_row": linked.row_id,
                            "prohibition_row": prohibition.row_id,
                            "hit": hit.to_dict(),
                        }
                    )
            elif linked is not None:
                linked.prohibition_checks.append(check_record)

        # Choose the adopted (first ordered, route-allowed) row per table and
        # emit one assignment basis per accepted sub-table.
        adopted_by_table: dict[str, RowDecision] = {}
        for decision in sorted(view.row_decisions, key=lambda item: item.order):
            if decision.kind != "positive" or not decision.route_allowed:
                continue
            adopted_by_table.setdefault(decision.table, decision)
        for table, decision in adopted_by_table.items():
            decision.adopted = True
            candidate_rows = [
                item.row_id
                for item in sorted(view.row_decisions, key=lambda d: d.order)
                if item.kind == "positive" and item.table == table and item.route_allowed
            ]
            basis = {
                "adopted_row": decision.row_id,
                "ordered_candidate_rows": candidate_rows,
                "row_order": decision.order,
                "axis": decision.axis,
                "effective_dimensions": decision.effective_dimensions,
                "applied_defaults": decision.applied_defaults,
                "matched_dimensions": decision.matched_dimensions,
                "extra_dimensions": decision.extra_dimensions,
                "prohibition_checks": decision.prohibition_checks,
            }
            view.assignments.append(
                Assignment(
                    occurrence_id=fact.occurrence_id,
                    fact_order=fact.ordinal,
                    concept_lexical=catalog_concept,
                    concept_resolved=fact.concept.resolved,
                    context_id=fact.context_ref,
                    table=table,
                    table_label=decision.table_label,
                    row_id=decision.row_id,
                    row_order=decision.order,
                    optional_row=decision.optional,
                    basis=basis,
                )
            )

        missing: list[str] = []
        for decision in view.row_decisions:
            for dimension in decision.missing_dimensions:
                if dimension not in missing:
                    missing.append(dimension)
        view.missing_dimensions = missing

        if view.assignments:
            view.status = "released"
        elif view.prohibition_hits:
            view.status = "quarantined"
        elif missing:
            view.status = "incomplete"
        else:
            view.status = "rejected"

        views.append(view)

    return EvaluationResult(source=document, catalog=catalog, views=views)


def evaluate_source(
    source_kind: str, path: str, catalog: HandoffCatalog, *, source_id: str | None = None
) -> EvaluationResult:
    if source_kind == "xbrl":
        document = extract_xbrl_file(path, source_id=source_id)
    elif source_kind == "ixbrl":
        document = extract_ixbrl_file(path, source_id=source_id)
    else:
        raise ValueError(f"unsupported source kind {source_kind!r}")
    return evaluate_document(document, catalog)

"""Loading and resolving the ordered per-concept acceptance hand-off."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from xbrl.acceptance.model import SUPPORTED_TYPED_KINDS, QNameRef


class HandoffError(ValueError):
    """Raised when a hand-off specification is malformed."""


@dataclass(frozen=True)
class AcceptanceRow:
    row_id: str
    order: int
    table: str
    kind: str  # "positive" | "prohibition"
    axis: str  # "segment" | "scenario" | "any"
    required_dimensions: tuple[str, ...]
    checks: tuple[dict[str, Any], ...]
    defaults: dict[str, dict[str, Any]]
    allow_extra_dimensions: bool
    optional: bool
    linked_row: str | None
    condition: dict[str, Any] | None
    table_label: str = ""
    description: str = ""

    @property
    def is_prohibition(self) -> bool:
        return self.kind == "prohibition"

    @property
    def is_positive(self) -> bool:
        return self.kind == "positive"

    def to_dict(self) -> dict[str, Any]:
        return {
            "row_id": self.row_id,
            "order": self.order,
            "table": self.table,
            "table_label": self.table_label,
            "kind": self.kind,
            "axis": self.axis,
            "required_dimensions": list(self.required_dimensions),
            "checks": list(self.checks),
            "defaults": self.defaults,
            "allow_extra_dimensions": self.allow_extra_dimensions,
            "optional": self.optional,
            "linked_row": self.linked_row,
            "condition": self.condition,
            "description": self.description,
        }


@dataclass
class HandoffCatalog:
    handoff_id: str
    version: str
    namespaces: dict[str, str]
    typed_domains: dict[str, str]
    concepts: dict[str, dict[str, Any]]
    path: str | None = None

    def resolve(self, lexical: str) -> QNameRef:
        """Resolve a hand-off QName lexical using the catalog prefix map."""
        raw = (lexical or "").strip()
        if ":" in raw:
            prefix, local = raw.split(":", 1)
            namespace = self.namespaces.get(prefix)
            chain = ()
            if namespace is not None:
                from xbrl.acceptance.model import BindingDeclaration

                chain = (
                    BindingDeclaration(node_path=f"handoff:{self.handoff_id}", prefix=prefix, namespace=namespace),
                )
            return QNameRef(
                lexical=raw,
                prefix=prefix,
                local=local,
                namespace=namespace,
                binding_layer="handoff-namespace-map",
                chain=chain,
            )
        return QNameRef(
            lexical=raw,
            prefix=None,
            local=raw,
            namespace=self.namespaces.get(None),
            binding_layer="handoff-default-namespace",
        )

    def clark(self, lexical: str) -> str:
        ref = self.resolve(lexical)
        return ref.resolved

    def typed_kind_for(self, dimension_lexical: str, check: dict[str, Any] | None = None) -> str | None:
        if check and check.get("value_kind"):
            return str(check["value_kind"])
        return self.typed_domains.get(dimension_lexical)

    def concept_rows(self, concept_lexical: str) -> list[AcceptanceRow]:
        entry = self.concepts.get(concept_lexical)
        if entry is None:
            return []
        rows = [_parse_row(raw_row, index) for index, raw_row in enumerate(entry.get("rows", []))]
        # Stable sort preserves hand-off document order for equal orders.
        rows.sort(key=lambda row: row.order)
        return rows

    def concept_label(self, concept_lexical: str) -> str:
        entry = self.concepts.get(concept_lexical)
        return str(entry.get("label", "")) if entry else ""

    def validate_supported_typed_kinds(self) -> list[str]:
        """Return hand-off typed kinds outside the explicitly supported set."""
        unsupported: list[str] = []
        for dimension, kind in self.typed_domains.items():
            if kind not in SUPPORTED_TYPED_KINDS and kind not in unsupported:
                unsupported.append(f"{dimension}:{kind}")
        for concept in self.concepts.values():
            for raw_row in concept.get("rows", []):
                for check in raw_row.get("dimension_checks", []):
                    kind = check.get("value_kind")
                    if kind and kind not in SUPPORTED_TYPED_KINDS and f"check:{kind}" not in unsupported:
                        unsupported.append(f"check:{kind}")
        return unsupported

    def to_dict(self) -> dict[str, Any]:
        return {
            "handoff_id": self.handoff_id,
            "version": self.version,
            "namespaces": self.namespaces,
            "typed_domains": self.typed_domains,
            "concepts": self.concepts,
            "path": self.path,
        }


def _parse_row(raw: dict[str, Any], fallback_order: int) -> AcceptanceRow:
    try:
        kind = str(raw.get("kind", "positive"))
        if kind not in ("positive", "prohibition"):
            raise HandoffError(f"unknown row kind {kind!r}")
        order = int(raw.get("order", fallback_order + 1))
        required = tuple(str(item) for item in raw.get("required_dimensions", []))
        checks = tuple(raw.get("dimension_checks", []) or [])
        defaults = dict(raw.get("defaults", {}) or {})
        row = AcceptanceRow(
            row_id=str(raw["row_id"]),
            order=order,
            table=str(raw.get("table", "")),
            table_label=str(raw.get("table_label", "")),
            kind=kind,
            axis=str(raw.get("axis", "any")),
            required_dimensions=required,
            checks=checks,
            defaults=defaults,
            allow_extra_dimensions=bool(raw.get("allow_extra_dimensions", True)),
            optional=bool(raw.get("optional", False)),
            linked_row=raw.get("linked_row"),
            condition=raw.get("condition"),
            description=str(raw.get("description", "")),
        )
    except KeyError as exc:
        raise HandoffError(f"acceptance row is missing {exc}") from exc
    _validate_row(row)
    return row


def _validate_row(row: AcceptanceRow) -> None:
    if not row.row_id:
        raise HandoffError("acceptance row requires row_id")
    if row.is_prohibition:
        condition = row.condition or {}
        if condition.get("type") != "typed_qname_resolves_to":
            raise HandoffError(f"prohibition row {row.row_id} has unsupported condition {condition.get('type')!r}")
        for key in ("axis", "dimension", "target_namespace", "target_local"):
            if not condition.get(key):
                raise HandoffError(f"prohibition row {row.row_id} condition requires {key}")
        if not row.linked_row:
            raise HandoffError(f"prohibition row {row.row_id} must link to a positive row")
    else:
        if not row.table:
            raise HandoffError(f"positive row {row.row_id} requires a target table")
        if row.axis not in ("segment", "scenario", "any"):
            raise HandoffError(f"row {row.row_id} has invalid axis {row.axis!r}")
        for dimension, default in row.defaults.items():
            if not isinstance(default, dict) or "value" not in default:
                raise HandoffError(f"row {row.row_id} default for {dimension} must contain 'value'")


def load_handoff(path: str | Path) -> HandoffCatalog:
    file_path = Path(path)
    payload = json.loads(file_path.read_text(encoding="utf-8"))
    return catalog_from_dict(payload, path=str(file_path))


def catalog_from_dict(payload: dict[str, Any], *, path: str | None = None) -> HandoffCatalog:
    if "handoff_id" not in payload or "concepts" not in payload:
        raise HandoffError("handoff document requires handoff_id and concepts")
    catalog = HandoffCatalog(
        handoff_id=str(payload["handoff_id"]),
        version=str(payload.get("version", "1")),
        namespaces=dict(payload.get("namespaces", {})),
        typed_domains=dict(payload.get("typed_domains", {})),
        concepts=dict(payload["concepts"]),
        path=path,
    )
    # Parse every row eagerly so malformed hand-offs fail at load time.
    for concept_lexical, entry in catalog.concepts.items():
        for raw_row in entry.get("rows", []):
            _parse_row(raw_row, 0)
    return catalog


def load_json(path: str | Path) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))

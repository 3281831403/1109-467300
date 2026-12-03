"""Data structures shared by the extractor, hand-off catalog and engine."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

#: Typed-value sub-domains that the hand-off explicitly supports. Anything
#: else (dates, booleans, ...) is reported as an unsupported typed kind rather
#: than guessed.
SUPPORTED_TYPED_KINDS: tuple[str, ...] = ("qname", "decimal", "text")

XBRLI_NS = "http://www.xbrl.org/2003/instance"
XBRDI_NS = "http://xbrl.org/2006/xbrldi"
IX_NS = "http://www.xbrl.org/2013/inlineXBRL"


def json_default(value: Any) -> Any:
    if isinstance(value, Decimal):
        return str(value)
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


def dumps_json(payload: Any, *, indent: int = 2) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=indent, default=json_default)


@dataclass(frozen=True)
class BindingDeclaration:
    """One ``xmlns:prefix`` (or default ``xmlns``) declaration on a node."""

    node_path: str
    prefix: str | None
    namespace: str

    def to_dict(self) -> dict[str, Any]:
        return {"node": self.node_path, "prefix": self.prefix, "namespace": self.namespace}


@dataclass(frozen=True)
class QNameRef:
    """A QName lexical form together with its namespace resolution.

    ``lexical`` is preserved verbatim (for example ``t:Bay``); ``namespace``
    is the result of resolving the prefix with the bindings in scope at the
    location where the QName text occurs. ``chain`` lists the nearest-first
    prefix declarations that could bind the prefix, which makes prefix
    shadowing auditable.
    """

    lexical: str
    prefix: str | None
    local: str
    namespace: str | None
    binding_layer: str | None = None
    chain: tuple[BindingDeclaration, ...] = ()

    @property
    def resolved(self) -> str:
        if self.namespace:
            return f"{{{self.namespace}}}{self.local}"
        return self.local

    def matches(self, namespace: str, local: str) -> bool:
        return self.namespace == namespace and self.local == local

    def to_dict(self) -> dict[str, Any]:
        return {
            "lexical": self.lexical,
            "prefix": self.prefix,
            "local": self.local,
            "namespace": self.namespace,
            "resolved": self.resolved,
            "binding_layer": self.binding_layer,
            "binding_chain": [item.to_dict() for item in self.chain],
        }


@dataclass
class DimensionMember:
    """One explicit or typed dimension member found in a segment or scenario."""

    axis: str  # "segment" | "scenario"
    kind: str  # "explicit" | "typed"
    dimension: QNameRef
    path: str
    member: QNameRef | None = None
    typed_kind: str | None = None
    raw_text: str | None = None
    qname: QNameRef | None = None
    decimal_value: Decimal | None = None
    text_value: str | None = None
    parse_error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "axis": self.axis,
            "kind": self.kind,
            "dimension": self.dimension.to_dict(),
            "path": self.path,
            "member": self.member.to_dict() if self.member else None,
            "typed_kind": self.typed_kind,
            "raw_text": self.raw_text,
            "qname": self.qname.to_dict() if self.qname else None,
            "decimal_value": str(self.decimal_value) if self.decimal_value is not None else None,
            "text_value": self.text_value,
            "parse_error": self.parse_error,
        }


@dataclass
class ContextView:
    context_id: str
    path: str
    entity_scheme: str | None = None
    entity_identifier: str | None = None
    period: dict[str, str] = field(default_factory=dict)
    members: list[DimensionMember] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "context_id": self.context_id,
            "path": self.path,
            "entity_scheme": self.entity_scheme,
            "entity_identifier": self.entity_identifier,
            "period": self.period,
            "members": [member.to_dict() for member in self.members],
        }


@dataclass
class FactOccurrence:
    """A single fact occurrence in document order.

    ``occurrence_id`` is stable across evaluation rounds for the same source
    document, which is what lets a correction reference the original
    occurrence instead of creating a new in-period fact.
    """

    ordinal: int
    occurrence_id: str
    concept: QNameRef
    context_ref: str
    value_text: str | None
    value_kind: str  # "numeric" | "text"
    path: str
    source_kind: str  # "xbrl" | "ixbrl"
    unit_ref: str | None = None
    decimals: str | None = None
    ix_format: str | None = None
    hidden: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "ordinal": self.ordinal,
            "occurrence_id": self.occurrence_id,
            "concept": self.concept.to_dict(),
            "context_ref": self.context_ref,
            "value_text": self.value_text,
            "value_kind": self.value_kind,
            "path": self.path,
            "source_kind": self.source_kind,
            "unit_ref": self.unit_ref,
            "decimals": self.decimals,
            "ix_format": self.ix_format,
            "hidden": self.hidden,
        }


@dataclass
class SourceDocument:
    source_id: str
    source_kind: str
    path: str
    root_prefixes: dict[str, str]
    contexts: dict[str, ContextView]
    facts: list[FactOccurrence]

    def context(self, context_ref: str) -> ContextView | None:
        return self.contexts.get(context_ref)

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_id": self.source_id,
            "source_kind": self.source_kind,
            "path": self.path,
            "root_prefixes": dict(sorted(self.root_prefixes.items())),
            "contexts": {key: value.to_dict() for key, value in self.contexts.items()},
            "facts": [fact.to_dict() for fact in self.facts],
        }

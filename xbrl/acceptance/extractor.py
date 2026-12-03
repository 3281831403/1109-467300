"""Extract normalized contexts and facts from ordinary XBRL and iXBRL documents.

The extractor uses :mod:`xml.parsers.expat` with XML namespace processing
turned *off* on purpose: raw qualified names (``t:Bay``) and every
``xmlns:prefix`` declaration stay visible.  QName *values* carried by
attributes (``dimension="ex:PortDim"``), explicit member text and typed
member text are then resolved against the bindings in scope at the exact
node that owns the text.  A declaration on a inner node therefore shadows an
outer binding exactly as XML Namespaces require, and the full declaration
chain is retained for the audit report.
"""

from __future__ import annotations

import xml.parsers.expat
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Iterator

from xbrl.acceptance.model import (
    IX_NS,
    XBRDI_NS,
    XBRLI_NS,
    BindingDeclaration,
    ContextView,
    DimensionMember,
    FactOccurrence,
    QNameRef,
    SourceDocument,
)


@dataclass
class _Node:
    tag: str
    attrs: dict[str, str]
    path: str
    parent: "_Node | None" = None
    children: list["_Node"] = field(default_factory=list)
    text_parts: list[str] = field(default_factory=list)
    own_bindings: dict[str | None, str] = field(default_factory=dict)
    ns_scope: dict[str | None, str] = field(default_factory=dict)

    @property
    def prefix(self) -> str | None:
        if ":" in self.tag:
            return self.tag.split(":", 1)[0]
        return None

    @property
    def local(self) -> str:
        return self.tag.split(":", 1)[1] if ":" in self.tag else self.tag

    @property
    def text(self) -> str:
        return "".join(self.text_parts)

    def namespace(self) -> str | None:
        return self.ns_scope.get(self.prefix)

    def qname(self) -> QNameRef:
        return resolve_qname(self, self.tag)

    def iter_descendants(self) -> Iterator["_Node"]:
        for child in self.children:
            yield child
            yield from child.iter_descendants()


def _split_qname(lexical: str) -> tuple[str | None, str]:
    raw = lexical.strip()
    if ":" in raw:
        prefix, local = raw.split(":", 1)
        return prefix, local
    return None, raw


def resolve_qname(node: _Node, lexical: str | None) -> QNameRef:
    """Resolve a QName lexical form using the scope at ``node``.

    The returned chain lists every ``xmlns`` declaration for the prefix from
    the nearest node upwards, so callers can prove which binding actually
    won when an inner declaration shadows an outer one.
    """
    if lexical is None:
        return QNameRef(lexical="", prefix=None, local="", namespace=None)
    raw = lexical.strip()
    prefix, local = _split_qname(raw)

    chain: list[BindingDeclaration] = []
    current: _Node | None = node
    while current is not None:
        if prefix in current.own_bindings:
            chain.append(
                BindingDeclaration(node_path=current.path, prefix=prefix, namespace=current.own_bindings[prefix])
            )
        current = current.parent

    if chain:
        winning = chain[0]
        namespace = winning.namespace
        layer = "element-local" if winning.node_path == node.path else f"ancestor:{winning.node_path}"
    else:
        namespace = node.ns_scope.get(prefix)
        layer = "default-scope" if namespace is not None else "unbound"

    return QNameRef(
        lexical=raw, prefix=prefix, local=local, namespace=namespace, binding_layer=layer, chain=tuple(chain)
    )


class _TreeBuilder:
    def __init__(self) -> None:
        self.root: _Node | None = None
        self.stack: list[_Node] = []
        self._tag_counts: dict[int, dict[str, int]] = {}

    def start_element(self, tag: str, attrs: dict[str, str]) -> None:
        parent = self.stack[-1] if self.stack else None
        parent_key = id(parent) if parent is not None else 0
        counts = self._tag_counts.setdefault(parent_key, {})
        occurrence = counts.get(tag, 0) + 1
        counts[tag] = occurrence
        path = f"{parent.path}/{tag}[{occurrence}]" if parent is not None else f"/{tag}[{occurrence}]"

        own_bindings: dict[str | None, str] = {}
        for attr_name, attr_value in attrs.items():
            if attr_name == "xmlns":
                own_bindings[None] = attr_value
            elif attr_name.startswith("xmlns:"):
                own_bindings[attr_name[len("xmlns:") :]] = attr_value

        scope: dict[str | None, str] = dict(parent.ns_scope) if parent is not None else {}
        scope.update(own_bindings)

        node = _Node(tag=tag, attrs=dict(attrs), path=path, parent=parent, own_bindings=own_bindings, ns_scope=scope)
        if parent is None:
            self.root = node
        else:
            parent.children.append(node)
        self.stack.append(node)

    def end_element(self, tag: str) -> None:
        self.stack.pop()

    def characters(self, data: str) -> None:
        if self.stack:
            self.stack[-1].text_parts.append(data)


def build_tree(content: str) -> _Node:
    """Parse XML/HTML-ish content into a namespace-aware lightweight tree."""
    parser = xml.parsers.expat.ParserCreate()
    builder = _TreeBuilder()
    parser.StartElementHandler = builder.start_element  # type: ignore[assignment]
    parser.EndElementHandler = builder.end_element  # type: ignore[assignment]
    parser.CharacterDataHandler = builder.characters  # type: ignore[assignment]
    parser.Parse(content, True)
    if builder.root is None:
        raise ValueError("Document contains no root element")
    return builder.root


def _direct_children(node: _Node, namespace: str, local: str) -> list[_Node]:
    return [child for child in node.children if child.local == local and child.namespace() == namespace]


def _first_child(node: _Node, namespace: str, local: str) -> _Node | None:
    matches = _direct_children(node, namespace, local)
    return matches[0] if matches else None


def _extract_period(context_node: _Node) -> dict[str, str]:
    period_node = _first_child(context_node, XBRLI_NS, "period")
    if period_node is None:
        return {}
    period: dict[str, str] = {}
    for child in period_node.children:
        if child.namespace() != XBRLI_NS:
            continue
        if child.local == "instant":
            return {"type": "instant", "value": child.text.strip()}
        if child.local in ("startDate", "endDate"):
            period["type"] = "duration"
            period[child.local] = child.text.strip()
    return period


def _extract_member(member_node: _Node, axis: str) -> DimensionMember:
    dimension = resolve_qname(member_node, member_node.attrs.get("dimension"))
    if member_node.local == "explicitMember":
        member_qname = resolve_qname(member_node, member_node.text)
        return DimensionMember(
            axis=axis,
            kind="explicit",
            dimension=dimension,
            path=member_node.path,
            member=member_qname,
            raw_text=member_node.text.strip(),
        )

    # typedMember: exactly one typed-value carrier child.
    carrier = member_node.children[0] if member_node.children else member_node
    raw_text = carrier.text.strip()
    qname_candidate = resolve_qname(carrier, raw_text) if raw_text else None
    return DimensionMember(
        axis=axis, kind="typed", dimension=dimension, path=member_node.path, raw_text=raw_text, qname=qname_candidate
    )


def _extract_context(context_node: _Node) -> ContextView:
    context_id = context_node.attrs.get("id", "")
    view = ContextView(context_id=context_id, path=context_node.path)

    entity = _first_child(context_node, XBRLI_NS, "entity")
    if entity is not None:
        identifier = _first_child(entity, XBRLI_NS, "identifier")
        if identifier is not None:
            view.entity_scheme = identifier.attrs.get("scheme")
            view.entity_identifier = identifier.text.strip() or None
        segment = _first_child(entity, XBRLI_NS, "segment")
        if segment is not None:
            for child in segment.children:
                if child.namespace() == XBRDI_NS and child.local in ("explicitMember", "typedMember"):
                    view.members.append(_extract_member(child, "segment"))

    scenario = _first_child(context_node, XBRLI_NS, "scenario")
    if scenario is not None:
        for child in scenario.children:
            if child.namespace() == XBRDI_NS and child.local in ("explicitMember", "typedMember"):
                view.members.append(_extract_member(child, "scenario"))

    view.period = _extract_period(context_node)
    return view


def _is_inside_ix_hidden(node: _Node) -> bool:
    current: _Node | None = node.parent
    while current is not None:
        if current.namespace() == IX_NS and current.local == "hidden":
            return True
        current = current.parent
    return False


def extract_document_text(content: str, *, source_kind: str, source_id: str, path: str = "<string>") -> SourceDocument:
    """Extract a normalized :class:`SourceDocument` from XML or iXBRL text."""
    root = build_tree(content)

    contexts: dict[str, ContextView] = {}
    for node in _iter_all(root):
        if node.namespace() == XBRLI_NS and node.local == "context":
            context_view = _extract_context(node)
            contexts[context_view.context_id] = context_view

    facts: list[FactOccurrence] = []
    ordinal = 0
    for node in _iter_all(root):
        context_ref = node.attrs.get("contextRef")
        if context_ref is None:
            continue
        # Context/unit definitions never carry contextRef; this also keeps the
        # selector future-proof for other XBRL container elements.
        ordinal += 1
        if source_kind == "ixbrl" and node.attrs.get("name"):
            # Inline facts identify the disclosure concept via the QName in the
            # ix:nonFraction/ix:nonNumeric @name attribute.
            concept = resolve_qname(node, node.attrs["name"])
        else:
            concept = node.qname()
        if source_kind == "ixbrl":
            value_kind = "numeric" if node.local == "nonFraction" else "text"
        else:
            value_kind = "numeric" if "unitRef" in node.attrs else "text"
        occurrence_id = f"{source_id}#{ordinal:02d}#{context_ref}#{concept.lexical or node.local}"
        facts.append(
            FactOccurrence(
                ordinal=ordinal,
                occurrence_id=occurrence_id,
                concept=concept,
                context_ref=context_ref,
                value_text=node.text.strip(),
                value_kind=value_kind,
                path=node.path,
                source_kind=source_kind,
                unit_ref=node.attrs.get("unitRef"),
                decimals=node.attrs.get("decimals"),
                ix_format=node.attrs.get("format"),
                hidden=_is_inside_ix_hidden(node),
            )
        )

    root_prefixes = {prefix: uri for prefix, uri in root.own_bindings.items() if prefix is not None}
    return SourceDocument(
        source_id=source_id,
        source_kind=source_kind,
        path=path,
        root_prefixes=root_prefixes,
        contexts=contexts,
        facts=facts,
    )


def _iter_all(node: _Node) -> Iterator[_Node]:
    yield node
    yield from node.iter_descendants()


def extract_xbrl_file(path: str | Path, *, source_id: str | None = None) -> SourceDocument:
    """Extract an ordinary XBRL instance document."""
    file_path = Path(path)
    content = file_path.read_text(encoding="utf-8")
    return extract_document_text(
        content, source_kind="xbrl", source_id=source_id or f"xbrl:{file_path.name}", path=str(file_path)
    )


def extract_ixbrl_file(path: str | Path, *, source_id: str | None = None) -> SourceDocument:
    """Extract an inline XBRL (iXBRL) HTML document."""
    file_path = Path(path)
    content = file_path.read_text(encoding="utf-8")
    return extract_document_text(
        content, source_kind="ixbrl", source_id=source_id or f"ixbrl:{file_path.name}", path=str(file_path)
    )


def extract_xbrl_text(content: str, *, source_id: str = "xbrl-text") -> SourceDocument:
    return extract_document_text(content, source_kind="xbrl", source_id=source_id)


def extract_ixbrl_text(content: str, *, source_id: str = "ixbrl-text") -> SourceDocument:
    return extract_document_text(content, source_kind="ixbrl", source_id=source_id)


def interpret_decimal(raw: str | None) -> Decimal:
    if raw is None or not raw.strip():
        raise InvalidOperation("empty decimal value")
    return Decimal(raw.strip())

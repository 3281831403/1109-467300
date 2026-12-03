"""Archive catalog: attachment locations bound to condition OIDs.

The catalog is the receiver-side configuration that decides which archive
attachments must be checked at each visit.  Every binding explicitly pairs an
attachment *location* with condition OIDs in two non-interchangeable roles:

* ``exception_condition_oid`` -- an ODM ``CollectionExceptionConditionOID``
  already registered in the template.  Per ODM semantics, when the condition
  is true the attachment is **not required** (exemption);
* ``positive_rules`` -- explicit positive receipt rules.  The attachment is
  required only when these evaluate true.

Bindings may declare ``depends_on`` other attachment ids (receipt-status
dependencies).  The dependency graph must be acyclic for normal evaluation;
:func:`analyze_dependencies` isolates cyclic rules and every binding
downstream of a cycle while leaving independent bindings verifiable.
"""

from __future__ import annotations

import json
import os
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Any, Optional

from .rules import (
    And,
    Eq,
    IsNull,
    Node,
    Or,
    RuleParseError,
    expression_from_dict,
)


class CatalogError(ValueError):
    """Raised when the catalog document is structurally invalid."""


@dataclass(frozen=True)
class RuleContext:
    """Evaluation scope declared for a rule invocation.

    ``attachment_id`` is the catalog attachment whose requirement is being
    decided; ``visit_oid`` and ``form_oid`` pin the same visit + form
    instance scope so repeated rows and reused condition OIDs in other
    visits can never leak in.  ``repeat_key`` pins one repeat instance and
    ``aggregate`` selects ``any`` (some actual instance), ``all`` or
    ``row`` (the pinned repeat only).
    """

    attachment_id: str
    visit_oid: str
    form_oid: str
    repeat_key: Optional[str] = None
    aggregate: str = "any"

    def to_dict(self) -> dict[str, Any]:
        return {
            "attachment_id": self.attachment_id,
            "visit_oid": self.visit_oid,
            "form_oid": self.form_oid,
            "repeat_key": self.repeat_key,
            "aggregate": self.aggregate,
        }


@dataclass
class Binding:
    attachment_id: str
    location: str
    title: str = ""
    visit_oid: str = ""
    form_oid: str = ""
    repeat_key: Optional[str] = None
    aggregate: str = "any"
    positive_rule_oids: tuple[str, ...] = ()
    exception_condition_oid: Optional[str] = None
    exception_context_overrides: dict[str, Any] = field(default_factory=dict)
    depends_on: tuple[str, ...] = ()

    _CONTEXT_KEY_ALIASES = {
        "visit_oid": "visit_oid",
        "VisitOID": "visit_oid",
        "visit": "visit_oid",
        "form_oid": "form_oid",
        "FormOID": "form_oid",
        "form": "form_oid",
        "repeat_key": "repeat_key",
        "RepeatKey": "repeat_key",
        "repeat": "repeat_key",
        "aggregate": "aggregate",
        "Aggregate": "aggregate",
    }

    def context_for(
        self,
        role: str,
        overrides: Optional[dict[str, Any]] = None,
    ) -> RuleContext:
        merged: dict[str, Any] = {
            "visit_oid": self.visit_oid,
            "form_oid": self.form_oid,
            "repeat_key": self.repeat_key,
            "aggregate": self.aggregate,
        }

        def _merge(raw: Optional[dict[str, Any]]) -> None:
            if not raw:
                return
            for key, value in raw.items():
                canonical = self._CONTEXT_KEY_ALIASES.get(str(key))
                if canonical is not None and value is not None:
                    merged[canonical] = value

        if role == "exception":
            _merge(self.exception_context_overrides)
        _merge(overrides)
        return RuleContext(
            attachment_id=self.attachment_id,
            visit_oid=str(merged.get("visit_oid") or ""),
            form_oid=str(merged.get("form_oid") or ""),
            repeat_key=(str(merged["repeat_key"]) if merged.get("repeat_key") is not None else None),
            aggregate=str(merged.get("aggregate") or "any"),
        )


@dataclass
class Catalog:
    oid: str
    bindings: dict[str, Binding] = field(default_factory=dict)
    inline_rules: dict[str, Node] = field(default_factory=dict)
    name: str = ""
    source_path: Optional[str] = None
    source_format: str = "json"

    def ordered_bindings(self) -> list[Binding]:
        return list(self.bindings.values())

    def to_dict(self) -> dict[str, Any]:
        return {
            "catalog_oid": self.oid,
            "name": self.name,
            "bindings": [
                {
                    "attachment_id": b.attachment_id,
                    "location": b.location,
                    "title": b.title,
                    "visit_oid": b.visit_oid,
                    "form_oid": b.form_oid,
                    "repeat_key": b.repeat_key,
                    "aggregate": b.aggregate,
                    "positive_rules": list(b.positive_rule_oids),
                    "exception_condition_oid": b.exception_condition_oid,
                    "exception_context": b.exception_context_overrides or None,
                    "depends_on": list(b.depends_on),
                }
                for b in self.bindings.values()
            ],
            "rules": [
                {"oid": oid, "expression": node.to_dict()}
                for oid, node in self.inline_rules.items()
            ],
        }


# ---------------------------------------------------------------------------
# JSON loading
# ---------------------------------------------------------------------------


def catalog_from_dict(data: dict[str, Any], source_path: Optional[str] = None) -> Catalog:
    if not isinstance(data, dict):
        raise CatalogError("catalog must be a JSON object")
    catalog = Catalog(
        oid=str(data.get("catalog_oid") or data.get("OID") or "CATALOG.UNNAMED"),
        name=str(data.get("name") or ""),
        source_path=source_path,
        source_format="json",
    )
    for rule_data in data.get("rules", []) or []:
        oid = rule_data.get("oid") or rule_data.get("OID")
        if not oid:
            raise CatalogError("inline rule missing oid")
        expr_spec = rule_data.get("expression", rule_data.get("expr"))
        if expr_spec is None:
            raise CatalogError(f"inline rule {oid!r} missing expression")
        try:
            catalog.inline_rules[str(oid)] = expression_from_dict(expr_spec)
        except RuleParseError as exc:
            raise CatalogError(f"inline rule {oid!r} is not a supported rule: {exc}") from exc
    for index, binding_data in enumerate(data.get("bindings", []) or []):
        binding = _binding_from_dict(binding_data, index)
        if binding.attachment_id in catalog.bindings:
            raise CatalogError(f"duplicate attachment_id {binding.attachment_id!r} in catalog")
        catalog.bindings[binding.attachment_id] = binding
    return catalog


def _binding_from_dict(data: dict[str, Any], index: int) -> Binding:
    if not isinstance(data, dict):
        raise CatalogError(f"binding #{index} must be an object")
    attachment_id = data.get("attachment_id") or data.get("AttachmentID")
    location = data.get("location") or data.get("Location")
    if not attachment_id:
        raise CatalogError(f"binding #{index} missing attachment_id")
    if not location:
        raise CatalogError(f"binding {attachment_id!r} missing attachment location")
    positive = data.get("positive_rules") or data.get("positive") or []
    if isinstance(positive, str):
        positive = [positive]
    positive_oids: list[str] = []
    for item in positive:
        if isinstance(item, str):
            positive_oids.append(item)
        elif isinstance(item, dict) and item.get("rule_oid"):
            positive_oids.append(str(item["rule_oid"]))
        else:
            raise CatalogError(f"binding {attachment_id!r} has invalid positive rule reference {item!r}")
    exception_ctx = data.get("exception_context") or {}
    if not isinstance(exception_ctx, dict):
        raise CatalogError(f"binding {attachment_id!r} exception_context must be an object")
    depends_on = data.get("depends_on") or []
    if isinstance(depends_on, str):
        depends_on = [depends_on]
    return Binding(
        attachment_id=str(attachment_id),
        location=str(location),
        title=str(data.get("title") or data.get("Title") or ""),
        visit_oid=str(data.get("visit_oid") or data.get("VisitOID") or ""),
        form_oid=str(data.get("form_oid") or data.get("FormOID") or ""),
        repeat_key=_optional_str(data.get("repeat_key") or data.get("RepeatKey")),
        aggregate=str(data.get("aggregate") or data.get("Aggregate") or "any"),
        positive_rule_oids=tuple(str(oid) for oid in positive_oids),
        exception_condition_oid=_optional_str(
            data.get("exception_condition_oid") or data.get("ExceptionConditionOID")
        ),
        exception_context_overrides={
            k: v
            for k, v in exception_ctx.items()
            if k in {"visit_oid", "form_oid", "repeat_key", "aggregate",
                     "VisitOID", "FormOID", "RepeatKey", "Aggregate"}
        },
        depends_on=tuple(str(dep) for dep in depends_on),
    )


def _optional_str(value: Any) -> Optional[str]:
    if value is None or value == "":
        return None
    return str(value)


# ---------------------------------------------------------------------------
# XML loading and serialization
# ---------------------------------------------------------------------------

_EXPR_CHILD_TAGS = {
    "And": "and",
    "All": "and",
    "Or": "or",
    "Any": "or",
    "Eq": "eq",
    "Equals": "eq",
    "IsNull": "is_null",
}


def expression_from_xml(element: ET.Element) -> Node:
    tag = element.tag.rsplit("}", 1)[-1]
    kind = _EXPR_CHILD_TAGS.get(tag)
    if kind in {"and", "or"}:
        children = [child for child in list(element) if not _is_whitespace_only(child)]
        if not children:
            raise CatalogError(f"<{tag}> requires at least one child expression")
        terms = tuple(expression_from_xml(child) for child in children)
        return And(terms) if kind == "and" else Or(terms)
    if kind == "eq":
        field_name = element.attrib.get("Field") or element.attrib.get("field")
        value = element.attrib.get("Value", element.attrib.get("value"))
        if value is None and element.text is not None and element.text.strip():
            value = element.text.strip()
        if not field_name or value is None:
            raise CatalogError("<Eq> requires Field and Value attributes")
        return Eq(field=field_name, value=_coerce_xml_literal(value))
    if kind == "is_null":
        field_name = element.attrib.get("Field") or element.attrib.get("field")
        if not field_name:
            raise CatalogError("<IsNull> requires a Field attribute")
        return IsNull(field=field_name)
    raise CatalogError(
        f"unsupported catalog expression element <{tag}>; only And/Or/Eq/IsNull are allowed"
    )


def _is_whitespace_only(element: ET.Element) -> bool:
    return len(element) == 0 and (element.text is None or not element.text.strip())


def _coerce_xml_literal(value: str) -> Any:
    if re_fullmatch_int(value):
        return int(value)
    try:
        return float(value)
    except ValueError:
        return value


def re_fullmatch_int(value: str) -> bool:
    import re

    return bool(re.fullmatch(r"-?\d+", value.strip()))


def catalog_from_xml_string(xml_text: str, source_path: Optional[str] = None) -> Catalog:
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise CatalogError(f"invalid catalog XML: {exc}") from exc
    root_tag = root.tag.rsplit("}", 1)[-1]
    if root_tag != "ArchiveCatalog":
        raise CatalogError(f"catalog XML root must be <ArchiveCatalog>, got <{root_tag}>")
    catalog = Catalog(
        oid=str(root.attrib.get("OID") or root.attrib.get("catalog_oid") or "CATALOG.UNNAMED"),
        name=str(root.attrib.get("Name") or ""),
        source_path=source_path,
        source_format="xml",
    )
    rules_container = root.find("Rules")
    if rules_container is not None:
        for rule_el in rules_container.findall("Rule"):
            oid = rule_el.attrib.get("OID")
            if not oid:
                raise CatalogError("<Rule> missing OID")
            expr_children = [child for child in list(rule_el) if child.tag.rsplit("}", 1)[-1] in _EXPR_CHILD_TAGS]
            if len(expr_children) != 1:
                raise CatalogError(f"rule {oid!r} must contain exactly one expression element")
            catalog.inline_rules[oid] = expression_from_xml(expr_children[0])
    for binding_el in root.findall("Binding"):
        attachment_id = binding_el.attrib.get("AttachmentID")
        location = binding_el.attrib.get("Location")
        if not attachment_id or not location:
            raise CatalogError("every <Binding> requires AttachmentID and Location")
        positive_oids: list[str] = []
        for ref in binding_el.findall("PositiveRule"):
            oid = ref.attrib.get("OID")
            if not oid:
                raise CatalogError(f"PositiveRule under {attachment_id!r} missing OID")
            positive_oids.append(oid)
        exception_oid = binding_el.attrib.get("ExceptionConditionOID")
        if exception_oid is None:
            exc_ref = binding_el.find("ExceptionCondition")
            exception_oid = exc_ref.attrib.get("OID") if exc_ref is not None else None
        exc_ctx_el = binding_el.find("ExceptionContext")
        exception_context: dict[str, Any] = {}
        if exc_ctx_el is not None:
            mapping = {
                "VisitOID": "visit_oid",
                "FormOID": "form_oid",
                "RepeatKey": "repeat_key",
                "Aggregate": "aggregate",
            }
            for xml_key, py_key in mapping.items():
                if xml_key in exc_ctx_el.attrib:
                    exception_context[py_key] = exc_ctx_el.attrib[xml_key]
        depends_on = [
            dep.attrib.get("AttachmentID")
            for dep in binding_el.findall("DependsOn")
            if dep.attrib.get("AttachmentID")
        ]
        binding = Binding(
            attachment_id=attachment_id,
            location=location,
            title=binding_el.attrib.get("Title", ""),
            visit_oid=binding_el.attrib.get("VisitOID", ""),
            form_oid=binding_el.attrib.get("FormOID", ""),
            repeat_key=binding_el.attrib.get("RepeatKey"),
            aggregate=binding_el.attrib.get("Aggregate", "any"),
            positive_rule_oids=tuple(positive_oids),
            exception_condition_oid=exception_oid,
            exception_context_overrides=exception_context,
            depends_on=tuple(depends_on),
        )
        if attachment_id in catalog.bindings:
            raise CatalogError(f"duplicate AttachmentID {attachment_id!r}")
        catalog.bindings[attachment_id] = binding
    return catalog


def load_catalog(path: str) -> Catalog:
    suffix = os.path.splitext(path)[1].lower()
    with open(path, encoding="utf-8-sig") as handle:
        text = handle.read()
    if suffix == ".json":
        return catalog_from_dict(json.loads(text), source_path=path)
    if suffix in {".xml", ".catalog"}:
        return catalog_from_xml_string(text, source_path=path)
    raise CatalogError(f"unsupported catalog format {path!r} (expected .json or .xml)")


# ---------------------------------------------------------------------------
# XML serialization (used to produce/verify XML catalog twins)
# ---------------------------------------------------------------------------


def _expr_to_xml(node: Node, parent: ET.Element) -> None:
    if isinstance(node, And):
        container = ET.SubElement(parent, "And")
        for term in node.terms:
            _expr_to_xml(term, container)
    elif isinstance(node, Or):
        container = ET.SubElement(parent, "Or")
        for term in node.terms:
            _expr_to_xml(term, container)
    elif isinstance(node, Eq):
        ET.SubElement(parent, "Eq", {"Field": node.field, "Value": str(node.value)})
    elif isinstance(node, IsNull):
        ET.SubElement(parent, "IsNull", {"Field": node.field})
    else:  # pragma: no cover
        raise CatalogError(f"cannot serialize unsupported node {type(node)!r}")


def catalog_to_xml_element(catalog: Catalog) -> ET.Element:
    root = ET.Element("ArchiveCatalog", {"OID": catalog.oid, "Name": catalog.name})
    if catalog.inline_rules:
        rules = ET.SubElement(root, "Rules")
        for oid, node in catalog.inline_rules.items():
            rule_el = ET.SubElement(rules, "Rule", {"OID": oid})
            _expr_to_xml(node, rule_el)
    for binding in catalog.ordered_bindings():
        attrs: dict[str, str] = {
            "AttachmentID": binding.attachment_id,
            "Location": binding.location,
        }
        if binding.title:
            attrs["Title"] = binding.title
        if binding.visit_oid:
            attrs["VisitOID"] = binding.visit_oid
        if binding.form_oid:
            attrs["FormOID"] = binding.form_oid
        if binding.repeat_key is not None:
            attrs["RepeatKey"] = binding.repeat_key
        if binding.aggregate != "any":
            attrs["Aggregate"] = binding.aggregate
        b_el = ET.SubElement(root, "Binding", attrs)
        for oid in binding.positive_rule_oids:
            ET.SubElement(b_el, "PositiveRule", {"OID": oid})
        if binding.exception_condition_oid:
            ET.SubElement(b_el, "ExceptionCondition", {"OID": binding.exception_condition_oid})
        if binding.exception_context_overrides:
            ctx_attrs = {}
            mapping = {
                "visit_oid": "VisitOID",
                "form_oid": "FormOID",
                "repeat_key": "RepeatKey",
                "aggregate": "Aggregate",
            }
            for py_key, xml_key in mapping.items():
                value = binding.exception_context_overrides.get(py_key)
                if value is not None:
                    ctx_attrs[xml_key] = str(value)
            if ctx_attrs:
                ET.SubElement(b_el, "ExceptionContext", ctx_attrs)
        for dep in binding.depends_on:
            ET.SubElement(b_el, "DependsOn", {"AttachmentID": dep})
    return root


def catalog_to_xml_string(catalog: Catalog, xml_declaration: bool = True) -> str:
    element = catalog_to_xml_element(catalog)
    ET.indent(element, space="  ")
    body = ET.tostring(element, encoding="unicode")
    if xml_declaration:
        return '<?xml version="1.0" encoding="UTF-8"?>\n' + body
    return body


# ---------------------------------------------------------------------------
# Dependency graph and cycle isolation
# ---------------------------------------------------------------------------


@dataclass
class DependencyGraph:
    edges: dict[str, set[str]]
    cycles: list[list[str]]
    cyclic_nodes: set[str]
    rejected_nodes: set[str]
    missing_dependencies: dict[str, list[str]]

    def to_dict(self) -> dict[str, Any]:
        return {
            "edges": {node: sorted(deps) for node, deps in sorted(self.edges.items())},
            "cycles": self.cycles,
            "cyclic_nodes": sorted(self.cyclic_nodes),
            "rejected_nodes": sorted(self.rejected_nodes),
            "missing_dependencies": {k: v for k, v in sorted(self.missing_dependencies.items()) if v},
        }


def analyze_dependencies(catalog: Catalog) -> DependencyGraph:
    """Build the binding dependency graph and isolate cycle-affected nodes.

    Edge direction is ``binding -> dependency`` (the binding depends on the
    other attachment's receipt state).  ``rejected_nodes`` contains every
    node in a cycle SCC plus every binding that transitively depends on a
    cyclic node (the downstream dependents).
    """
    ids = set(catalog.bindings)
    edges: dict[str, set[str]] = {aid: set(b.depends_on) for aid, b in catalog.bindings.items()}
    missing = {aid: sorted(dep for dep in deps if dep not in ids) for aid, deps in edges.items()}

    graph: dict[str, list[str]] = {aid: sorted(deps & ids) for aid, deps in edges.items()}
    cycles = _find_cycles(graph)
    cyclic: set[str] = set()
    for cycle in cycles:
        cyclic.update(cycle)

    reverse: dict[str, set[str]] = {aid: set() for aid in ids}
    for aid, deps in graph.items():
        for dep in deps:
            reverse.setdefault(dep, set()).add(aid)

    rejected = set(cyclic)
    stack = list(cyclic)
    while stack:
        node = stack.pop()
        for dependent in reverse.get(node, ()):
            if dependent not in rejected:
                rejected.add(dependent)
                stack.append(dependent)

    return DependencyGraph(
        edges=edges,
        cycles=cycles,
        cyclic_nodes=cyclic,
        rejected_nodes=rejected,
        missing_dependencies=missing,
    )


def _find_cycles(graph: dict[str, list[str]]) -> list[list[str]]:
    """Return simple cycles (one per cyclic SCC, represented as member list)."""
    index = 0
    indices: dict[str, int] = {}
    lowlink: dict[str, int] = {}
    on_stack: set[str] = set()
    stack: list[str] = []
    cycles: list[list[str]] = []

    def strong_connect(node: str) -> None:
        nonlocal index
        indices[node] = index
        lowlink[node] = index
        index += 1
        stack.append(node)
        on_stack.add(node)
        for neighbor in graph.get(node, []):
            if neighbor not in indices:
                strong_connect(neighbor)
                lowlink[node] = min(lowlink[node], lowlink[neighbor])
            elif neighbor in on_stack:
                lowlink[node] = min(lowlink[node], indices[neighbor])
        if lowlink[node] == indices[node]:
            component: list[str] = []
            while True:
                member = stack.pop()
                on_stack.discard(member)
                component.append(member)
                if member == node:
                    break
            if len(component) > 1 or node in graph.get(node, []):
                cycles.append(sorted(component))

    for node in sorted(graph):
        if node not in indices:
            strong_connect(node)
    cycles.sort(key=lambda cycle: cycle[0])
    return cycles

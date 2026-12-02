"""Temperature card export tool for TTP acceptance templates.

The outsourcing factory only needs the *temperature card* group from the
on-site acceptance master template, delivered as one self-contained TTP
template that can be parsed with a plain ``ttp`` run against newly arrived
originals.  This module implements the one-off export step:

* expands the template's built-in ``<extend>`` tags (top-level name filters
  and nested group-only extends) with the same selection semantics as
  ``ttp.ttp._template_class.handle_extend`` / ``filter_extend``;
* selects one named group (the temperature card) together with every
  subgroup introduced under it, including nested extends;
* computes the closure of static ``<vars>`` declarations and formally
  referenced ``<lookup>`` tables, recording exact usage sites (group path,
  template line and expression);
* gates every required declaration id against an approval table;
* refuses the delivery when a required segment cannot be selected, when an
  approved declaration is missing, or when the card depends on external
  custom macros/functions that cannot be carried as template text;
* on success emits a single standalone template with all required vars and
  lookup data unfolded inline.  Same-named lookup tables coming from
  different named sub-templates are disambiguated by giving the exported
  table a unique name and rewriting the references in the card lines.

The module only depends on the Python standard library.  TTP itself is used
by the verification script to prove result parity; function-name
classification optionally consults the installed TTP plugin registry and
falls back to a bundled built-in list.
"""

from __future__ import annotations

import argparse
import copy
import fnmatch
import json
import os
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple
import xml.etree.ElementTree as ET

PACKAGE_DIR = Path(__file__).resolve().parent

CARD_SCHEMA = "ttp-temperature-card-export/1"

GROUP_TAGS = {"g", "grp", "group"}
VARS_TAGS = {"v", "vars", "variables"}
LOOKUP_TAGS = {"lookup"}
MACRO_TAGS = {"macro"}
DECL_TAGS = GROUP_TAGS | VARS_TAGS | LOOKUP_TAGS | MACRO_TAGS

LOOKUP_FUNCTIONS = {"lookup", "rlookup", "gpvlookup"}
CHAIN_FUNCTIONS = {"chain"}
SET_FUNCTIONS = {"set"}

# Built-in TTP match/group/variable functions (collected from the ttp
# package plugin registry) plus Python string methods that the parser
# falls back to for pipe tokens such as ``upper`` or ``split``.
BUILTIN_FUNCTION_NAMES = {
    # match scope
    "append", "cidr_match", "contains", "contains_re", "copy", "count",
    "dns", "endswith_re", "equal", "exclude", "exclude_re", "geoip_lookup",
    "gpvlookup", "greaterthan", "ip_info", "is_ip", "isdigit", "item",
    "join", "joinmatches", "lessthan", "let", "lookup", "mac_eui", "macro",
    "notdigit", "notendswith_re", "notequal", "notstartswith_re", "prepend",
    "print", "raise", "rdns", "record", "replaceall", "resub", "resuball",
    "rlookup", "set", "sformat", "startswith_re", "to_cidr", "to_float",
    "to_int", "to_ip", "to_list", "to_net", "to_str", "to_unicode",
    "truncate", "unrange", "uptimeparse", "void",
    # group scope
    "cerberus", "contains_val", "containsall", "del", "exclude_val",
    "excludeall", "expand", "itemize", "items2dict", "validate",
    # variable getters
    "get_date", "get_time", "get_time_ns", "get_timestamp",
    "get_timestamp_iso", "get_timestamp_ms", "getfilename", "gethostname",
    # input / output scopes commonly reached from templates
    "extract_commands", "test", "deepdiff", "dict_to_list", "is_equal",
    "traverse", "validate_yangson",
}
BUILTIN_FUNCTION_NAMES.update(name for name in dir(str) if not name.startswith("__"))

_LAZY_BUILTINS_LOADED = False


def _load_ttp_builtin_names() -> None:
    """Augment the built-in name set from the installed TTP registry."""
    global _LAZY_BUILTINS_LOADED
    if _LAZY_BUILTINS_LOADED:
        return
    _LAZY_BUILTINS_LOADED = True
    try:
        from ttp.ttp import lazy_import_functions

        registry = lazy_import_functions()
        for category in ("match", "group", "variable", "input", "output"):
            for name in registry.get(category, {}).keys():
                BUILTIN_FUNCTION_NAMES.add(name)
    except Exception:
        # The exporter must keep working with the bundled list when TTP
        # is not importable from the current interpreter.
        pass


# ---------------------------------------------------------------------------
# XML / expression helpers
# ---------------------------------------------------------------------------


def parse_template_xml(text: str) -> ET.Element:
    """Parse TTP template text the same way as ``construct_etree``.

    A document whose top tag is not ``<template>`` or which has several
    top-level tags is wrapped in a synthetic ``<template>`` root.
    """
    try:
        root = ET.fromstring(text)
        if root.tag.lower() != "template":
            root = ET.fromstring("<template>\n" + text + "\n</template>")
        return root
    except ET.ParseError:
        return ET.fromstring("<template>\n" + text + "\n</template>")


def _split_pipe_chain(chain: str) -> List[str]:
    """Split a pipe chain on ``|`` ignoring pipes inside quoted strings."""
    items: List[str] = []
    buf: List[str] = []
    quote: Optional[str] = None
    for ch in chain:
        if quote:
            buf.append(ch)
            if ch == quote:
                quote = None
        elif ch in ("'", '"'):
            quote = ch
            buf.append(ch)
        elif ch == "|":
            item = "".join(buf).strip()
            if item:
                items.append(item)
            buf = []
        else:
            buf.append(ch)
    item = "".join(buf).strip()
    if item:
        items.append(item)
    return items


def _split_top_level_commas(args: str) -> List[str]:
    parts: List[str] = []
    buf: List[str] = []
    depth = 0
    quote: Optional[str] = None
    for ch in args:
        if quote:
            buf.append(ch)
            if ch == quote:
                quote = None
        elif ch in ("'", '"'):
            quote = ch
            buf.append(ch)
        elif ch in "([{":
            depth += 1
            buf.append(ch)
        elif ch in ")]}":
            depth -= 1
            buf.append(ch)
        elif ch == "," and depth == 0:
            parts.append("".join(buf).strip())
            buf = []
        else:
            buf.append(ch)
    if "".join(buf).strip():
        parts.append("".join(buf).strip())
    return parts


def _parse_literal(token: str) -> Any:
    token = token.strip()
    if len(token) >= 2 and token[0] in ("'", '"') and token[-1] == token[0]:
        return token[1:-1]
    low = token.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    if low in ("none", "null"):
        return None
    try:
        return int(token)
    except ValueError:
        pass
    try:
        return float(token)
    except ValueError:
        pass
    # TTP evaluates bare identifiers with _UndefSubst which returns the
    # identifier name itself for unknown names.
    return token


@dataclass
class Call:
    name: str
    args: List[Any] = field(default_factory=list)
    kwargs: Dict[str, Any] = field(default_factory=dict)
    raw: str = ""

    def first_string_arg(self) -> Optional[str]:
        if self.args:
            value = self.args[0]
            return value if isinstance(value, str) else None
        return None


def parse_pipe_item(item: str) -> Optional[Call]:
    item = item.strip()
    if not item:
        return None
    match = re.match(r"^(?P<name>[A-Za-z_][\w.]*)\s*(?:\((?P<args>.*)\))?$", item, re.S)
    if not match:
        return Call(name=item, raw=item)
    name = match.group("name")
    args_text = match.group("args")
    call = Call(name=name, raw=item)
    if args_text is not None and args_text.strip():
        for part in _split_top_level_commas(args_text):
            if "=" in part and re.match(r"^[A-Za-z_]\w*\s*=", part.split("=", 1)[0]):
                key, value = part.split("=", 1)
                call.kwargs[key.strip()] = _parse_literal(value.strip())
            else:
                call.args.append(_parse_literal(part))
    return call


def parse_chain(chain: str) -> List[Call]:
    return [call for item in _split_pipe_chain(chain) if (call := parse_pipe_item(item))]


TEMPLATE_EXPR_RE = re.compile(r"\{\{([\s\S]+?)\}\}")
LOOKUP_CALL_RE = re.compile(
    r"\b(?P<call>lookup|rlookup|gpvlookup)\s*\(\s*"
    r"(?P<quote>['\"]?)(?P<name>[A-Za-z_][\w.]*)(?:\.(?P<rest>[A-Za-z_][\w.]*))*"
    r"(?P=quote)"
)


def rewrite_lookup_names(xml_text: str, aliases: Dict[str, str]) -> Tuple[str, List[Tuple[str, str]]]:
    """Rewrite the table-name first argument of lookup calls.

    ``aliases`` maps the original top-level table name to the exported,
    collision-free name.  Dotted paths (``locations.cities``) keep their
    remaining path components.
    """

    rewritten: List[Tuple[str, str]] = []

    def repl(match: re.Match) -> str:
        original = match.group("name")
        if original not in aliases:
            return match.group(0)
        new_name = aliases[original]
        rewritten.append((original, new_name))
        quote = match.group("quote") or '"'
        rest = match.group("rest")
        suffix = "." + rest if rest else ""
        return "{call}({quote}{new}{suffix}{quote}".format(
            call=match.group("call"), quote=quote, new=new_name, suffix=suffix
        )

    return LOOKUP_CALL_RE.sub(repl, xml_text), rewritten


# ---------------------------------------------------------------------------
# Provenance-aware extend expansion
# ---------------------------------------------------------------------------


class ExportError(Exception):
    """Base class for export analysis failures."""


class ExtendLoadError(ExportError):
    def __init__(self, path: str, used_at: str):
        super().__init__("cannot load extend template {} used at {}".format(path, used_at))
        self.path = path
        self.used_at = used_at


@dataclass
class Decl:
    kind: str
    name: Optional[str]
    element: ET.Element
    source_file: Path
    occurrence: int
    decl_id: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.decl_id,
            "kind": self.kind,
            "name": self.name,
            "source_file": str(self.source_file),
            "occurrence": self.occurrence,
        }


@dataclass
class GroupNode:
    name_attr: Optional[str]
    path: List[str]
    element: ET.Element
    source_file: Path
    group_id: str

    @property
    def name(self) -> str:
        return ".".join(self.path)


@dataclass
class UsageSite:
    kind: str
    group_path: str
    line: str
    expression: str
    ref_name: str
    source_file: str
    detail: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "kind": self.kind,
            "group_path": self.group_path,
            "line": self.line,
            "expression": self.expression,
            "ref_name": self.ref_name,
            "source_file": self.source_file,
            "detail": self.detail,
        }


@dataclass
class Namespace:
    name: str
    root: ET.Element
    source_file: Path
    child_namespaces: List["Namespace"] = field(default_factory=list)
    extend_edges: List[Dict[str, Any]] = field(default_factory=list)


class TemplateProject:
    """Tracked expansion of a root acceptance template.

    Mirrors TTP's extend handling closely enough for export selection; the
    verification harness proves the emitted template parses identically.
    """

    def __init__(self, root_path: Path, base_dir: Path):
        self.root_path = root_path
        self.base_dir = base_dir
        self.origin: Dict[int, Path] = {}
        self.namespaces: List[Namespace] = []
        self.missing_extends: List[Dict[str, str]] = []
        self._build()

    # -- path / file helpers ------------------------------------------------

    def _mark_origin(self, element: ET.Element, source: Path) -> None:
        for node in element.iter():
            self.origin[id(node)] = source

    def _resolve_extend_path(self, spec: str, current_file: Path) -> Path:
        spec = spec.strip()
        if spec.startswith("ttp://"):
            raise ExtendLoadError(spec, str(current_file))
        candidates = [
            (current_file.parent / spec).resolve(),
            (Path.cwd() / spec).resolve(),
            (self.base_dir / spec).resolve(),
        ]
        env_dir = os.environ.get("TTP_TEMPLATES_DIR")
        if env_dir:
            candidates.append((Path(env_dir) / spec).resolve())
        for candidate in candidates:
            if candidate.is_file():
                return candidate
        raise ExtendLoadError(spec, str(current_file))

    def _read_xml(self, path: Path) -> ET.Element:
        text = path.read_text(encoding="utf-8")
        root = parse_template_xml(text)
        self._mark_origin(root, path)
        return root

    def rel_id_path(self, path: Path) -> str:
        try:
            return str(path.resolve().relative_to(self.base_dir.resolve()))
        except ValueError:
            try:
                return str(path.resolve().relative_to(self.root_path.parent.resolve()))
            except ValueError:
                return str(path)

    def origin_of(self, element: ET.Element, fallback: Path) -> Path:
        return self.origin.get(id(element), fallback)

    # -- expansion ----------------------------------------------------------

    def _build(self) -> None:
        root_el = self._read_xml(self.root_path)
        root_name = root_el.attrib.get("name") or self.root_path.stem or "_root_template_"
        root_ns = Namespace(name=root_name, root=root_el, source_file=self.root_path)
        self.namespaces.append(root_ns)
        self._expand_namespace_body(root_ns)

    def _expand_namespace_body(self, ns: Namespace) -> None:
        # A file may carry several top-level named <template> blocks; TTP
        # loads each as an isolated template object/namespace.
        for child in list(ns.root):
            if child.tag == "template" and child.attrib.get("name"):
                child_ns = Namespace(
                    name=child.attrib["name"], root=child, source_file=self.origin_of(child, ns.source_file)
                )
                ns.child_namespaces.append(child_ns)
                self.namespaces.append(child_ns)
                self._expand_namespace_body(child_ns)
        # Expand extends directly under the namespace root (top context).
        self._expand_children(ns.root, ns, top=True)

    def _expand_children(self, parent: ET.Element, ns: Namespace, top: bool) -> None:
        """Expand extend tags that are direct children of ``parent``."""
        index = 0
        children = list(parent)
        while index < len(list(parent)):
            child = list(parent)[index]
            if child.tag == "extend":
                try:
                    replacements = self._handle_extend(child, ns, top=top)
                except ExtendLoadError as exc:
                    self.missing_extends.append(
                        {
                            "template": exc.path,
                            "used_at": exc.used_at,
                            "namespace": ns.name,
                        }
                    )
                    # Leave the extend in place so analysis can report it.
                    index += 1
                    continue
                parent[index : index + 1] = replacements
                index += len(replacements)
            else:
                # TTP recurses into group tags looking for nested extends;
                # recurse into all container elements for completeness.
                self._expand_children(child, ns, top=False)
                index += 1

    def _handle_extend(self, ext_el: ET.Element, ns: Namespace, top: bool) -> List[ET.Element]:
        spec = ext_el.attrib.get("template", "")
        current_file = self.origin_of(ext_el, ns.source_file)
        target = self._resolve_extend_path(spec, current_file)
        ext_root = self._read_xml(target)
        ns.extend_edges.append(
            {
                "template": spec,
                "resolved": str(target),
                "filters": {k: v for k, v in ext_el.attrib.items() if k != "template"},
                "top": top,
                "source_file": self.rel_id_path(current_file),
            }
        )
        macro_name = ext_el.attrib.get("macro")
        if macro_name:
            # Recorded for dependency analysis; inline <macro> blocks are
            # handled by the closure scan, external macros block export.
            ext_el.attrib["_export_macro_ref"] = macro_name

        named = top and ext_root.tag == "template" and ext_root.attrib.get("name")
        if named:
            # TTP splices the named template element itself into the parent
            # and later parses it as an isolated template namespace.
            child_ns = Namespace(
                name=ext_root.attrib["name"], root=ext_root, source_file=target
            )
            ns.child_namespaces.append(child_ns)
            if child_ns not in self.namespaces:
                self.namespaces.append(child_ns)
            self._expand_namespace_body(child_ns)
            return [ext_root]

        filtered = self._filter_extend_children(list(ext_root), ext_el.attrib, top=top)
        # TTP recurses with top=False over the filtered nodes.
        expanded: List[ET.Element] = []
        for node in filtered:
            if node.tag == "extend":
                try:
                    expanded.extend(self._handle_extend(node, ns, top=False))
                except ExtendLoadError as exc:
                    self.missing_extends.append(
                        {"template": exc.path, "used_at": exc.used_at, "namespace": ns.name}
                    )
                    expanded.append(node)
            else:
                self._expand_children(node, ns, top=False)
                expanded.append(node)
        return expanded

    @staticmethod
    def _filter_extend_children(
        children: Sequence[ET.Element], attrib: Dict[str, str], top: bool
    ) -> List[ET.Element]:
        """Port of ``_template_class.filter_extend`` name/index filters."""
        if top and len(attrib) == 1:
            return list(children)
        ret: List[ET.Element] = []
        grp_index = 0
        groups = [i.strip() for i in attrib.get("groups", "").split(",") if i.strip()]
        if top:
            inputs = [i.strip() for i in attrib.get("inputs", "").split(",") if i.strip()]
            tvars = [i.strip() for i in attrib.get("vars", "").split(",") if i.strip()]
            lookups = [i.strip() for i in attrib.get("lookups", "").split(",") if i.strip()]
            outputs = [i.strip() for i in attrib.get("outputs", "").split(",") if i.strip()]
            for t in children:
                tag_name = t.attrib.get("name")
                if inputs and t.tag in {"i", "in", "input"}:
                    if tag_name in inputs:
                        ret.append(t)
                elif tvars and t.tag in VARS_TAGS:
                    if tag_name in tvars:
                        ret.append(t)
                elif groups and t.tag in GROUP_TAGS:
                    if tag_name in groups or str(grp_index) in groups:
                        ret.append(t)
                    grp_index += 1
                elif lookups and t.tag in LOOKUP_TAGS:
                    if tag_name in lookups:
                        ret.append(t)
                elif outputs and t.tag in {"o", "out", "output"}:
                    if tag_name in outputs:
                        ret.append(t)
                else:
                    ret.append(t)
        else:
            for t in children:
                tag_name = t.attrib.get("name")
                if t.tag in GROUP_TAGS:
                    if groups:
                        if tag_name in groups or str(grp_index) in groups:
                            ret.append(t)
                        grp_index += 1
                    else:
                        ret.append(t)
                elif t.tag == "extend":
                    ret.append(t)
        return ret

    # -- declaration / group indexing ---------------------------------------

    def index_namespace(self, ns: Namespace) -> Tuple[List[Decl], List[GroupNode]]:
        decls: List[Decl] = []
        groups: List[GroupNode] = []
        occurrence: Dict[Tuple[str, str], int] = {}

        for element in list(ns.root):
            if element.tag in VARS_TAGS:
                kind = "vars"
                name = element.attrib.get("name")
                occ_key = (kind, name or "#")
                occ = occurrence.get(occ_key, 0)
                occurrence[occ_key] = occ + 1
                qualifier = "{}".format(name) if name else "#{}".format(occ)
                source = self.origin_of(element, ns.source_file)
                decl_id = "{}#vars[{}]".format(self.rel_id_path(source), qualifier)
                decls.append(Decl(kind, name, element, source, occ, decl_id))
            elif element.tag in LOOKUP_TAGS:
                name = element.attrib.get("name")
                occ_key = ("lookup", name or "#")
                occ = occurrence.get(occ_key, 0)
                occurrence[occ_key] = occ + 1
                qualifier = name if name else "#{}".format(occ)
                source = self.origin_of(element, ns.source_file)
                decl_id = "{}#lookup[{}]".format(self.rel_id_path(source), qualifier)
                decls.append(Decl("lookup", name, element, source, occ, decl_id))
            elif element.tag in MACRO_TAGS:
                occ_key = ("macro", "#")
                occ = occurrence.get(occ_key, 0)
                occurrence[occ_key] = occ + 1
                source = self.origin_of(element, ns.source_file)
                decl_id = "{}#macro[#{}]".format(self.rel_id_path(source), occ)
                decls.append(Decl("macro", None, element, source, occ, decl_id))

        self._collect_groups(ns.root, ns, [], groups)
        return decls, groups

    def _collect_groups(
        self,
        element: ET.Element,
        ns: Namespace,
        path: List[str],
        groups: List[GroupNode],
    ) -> None:
        for child in list(element):
            if child.tag in GROUP_TAGS:
                name_attr = child.attrib.get("name")
                child_path = list(path)
                if name_attr:
                    if name_attr.startswith("/"):
                        child_path = name_attr.lstrip("/").split(".")
                    else:
                        child_path = child_path + name_attr.split(".")
                else:
                    child_path = child_path + ["_anonymous_"]
                source = self.origin_of(child, ns.source_file)
                groups.append(
                    GroupNode(name_attr, child_path, child, source,
                              "{}#group[{}]".format(
                                  self.rel_id_path(source),
                                  name_attr if name_attr else "#anonymous",
                              ))
                )
                self._collect_groups(child, ns, child_path, groups)

    def find_card(self, group_name: str) -> Tuple[Optional[Namespace], Optional[GroupNode], List[str]]:
        available: List[str] = []
        for ns in self.namespaces:
            _, groups = self.index_namespace(ns)
            for group in groups:
                if group.path and group.path[0] == group_name and len(group.path) == 1:
                    return ns, group, available
                if group.name_attr == group_name:
                    return ns, group, available
            for group in groups:
                available.append("{} :: {}".format(ns.name, group.name))
        return None, None, available


# ---------------------------------------------------------------------------
# Closure analysis
# ---------------------------------------------------------------------------


@dataclass
class Analysis:
    target: GroupNode
    namespace: Namespace
    decls: List[Decl]
    groups: List[GroupNode]
    required_decl_ids: List[str] = field(default_factory=list)
    required_groups: List[GroupNode] = field(default_factory=list)
    usage_sites: List[UsageSite] = field(default_factory=list)
    external_dependencies: List[Dict[str, Any]] = field(default_factory=list)
    lookup_aliases: Dict[str, str] = field(default_factory=dict)
    same_name_tables: List[Dict[str, Any]] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    followed_var_chains: List[str] = field(default_factory=list)


def _iter_text_lines(element: ET.Element) -> Iterable[Tuple[str, str]]:
    """Yield (line, text_owner_element) for every template line in a subtree."""
    chunks: List[Tuple[ET.Element, str]] = []
    if element.text:
        chunks.append((element, element.text))
    for child in element.iter():
        if child is element:
            continue
        if child.text:
            chunks.append((child, child.text))
        if child.tail:
            chunks.append((child, child.tail))
    for owner, text in chunks:
        for raw_line in text.splitlines():
            if raw_line.strip():
                yield raw_line, owner


def analyze_card(project: TemplateProject, target: GroupNode, ns: Namespace) -> Analysis:
    _load_ttp_builtin_names()
    decls, all_groups = project.index_namespace(ns)
    decl_by_id = {d.decl_id: d for d in decls}
    lookup_decls_by_name: Dict[str, List[Decl]] = {}
    vars_decls_by_key: Dict[str, List[Decl]] = {}
    for decl in decls:
        if decl.kind == "lookup" and decl.name:
            lookup_decls_by_name.setdefault(decl.name, []).append(decl)
        if decl.kind == "vars":
            for key in _vars_block_keys(decl.element):
                vars_decls_by_key.setdefault(key, []).append(decl)

    # All groups in the selected subtree are shipped as part of the card.
    subtree_groups = [target]
    subtree_elements = {id(target.element)}
    for group in all_groups:
        if group.element is target.element:
            continue
        if _is_descendant(target.element, group.element):
            subtree_groups.append(group)
            subtree_elements.add(id(group.element))

    analysis = Analysis(
        target=target,
        namespace=ns,
        decls=decls,
        groups=subtree_groups,
        required_groups=subtree_groups,
    )

    required_ids: List[str] = []
    seen_ids = set()

    def require_decl(decl: Decl) -> None:
        if decl.decl_id not in seen_ids:
            seen_ids.add(decl.decl_id)
            required_ids.append(decl.decl_id)

    def add_site(site: UsageSite) -> None:
        analysis.usage_sites.append(site)

    def report_external(kind: str, name: str, site: UsageSite, reason: str) -> None:
        analysis.external_dependencies.append(
            {
                "kind": kind,
                "name": name,
                "reason": reason,
                "used_at": site.to_dict(),
            }
        )

    # Cross-namespace same-name lookup inventory (the two "map" tables).
    all_lookup_decls: Dict[str, List[Decl]] = {}
    for other_ns in project.namespaces:
        other_decls, _ = project.index_namespace(other_ns)
        for decl in other_decls:
            if decl.kind == "lookup" and decl.name:
                all_lookup_decls.setdefault(decl.name, []).append(decl)
    for table_name, table_decls in all_lookup_decls.items():
        if len(table_decls) > 1:
            analysis.same_name_tables.append(
                {
                    "name": table_name,
                    "declarations": [d.to_dict() for d in table_decls],
                    "resolved_in_selected_namespace": [
                        d.decl_id for d in lookup_decls_by_name.get(table_name, [])
                    ],
                }
            )

    followed_vars: set = set()

    def follow_var_key(key: str, site: UsageSite, as_chain: bool = False) -> None:
        """Resolve a template variable key to its <vars> declaration.

        ``as_chain`` is True only for ``chain="key"`` / ``chain('key')``
        references, where the variable value is a function-chain definition
        that must be scanned for further references.  Plain ``set("key")``
        references consume the variable as data (or as a built-in getter
        result) and do not turn its value into a chain.
        """
        owners = vars_decls_by_key.get(key, [])
        if not owners:
            # Could be supplied via ttp(vars=...) / add_vars at runtime.
            report_external(
                "runtime_var",
                key,
                site,
                "变量键 {!r} 由运行时 vars 注入，模板内没有静态 <vars> 声明，"
                "无法随模板文本独立交付。".format(key),
            )
            return
        for decl in owners:
            require_decl(decl)
        if not as_chain or key in followed_vars:
            return
        followed_vars.add(key)
        for decl in owners:
            chain_value = _vars_block_value(decl.element, key)
            if isinstance(chain_value, (list, tuple)):
                chains = [str(item) for item in chain_value]
            elif isinstance(chain_value, str) and (
                _looks_like_chain(chain_value) or chain_value not in BUILTIN_FUNCTION_NAMES
            ):
                chains = [chain_value]
            else:
                # A bare built-in variable getter such as gethostname.
                continue
            for chain in chains:
                analysis.followed_var_chains.append("{} <- {}".format(key, chain))
                chain_site = UsageSite(
                    kind="var_chain",
                    group_path=site.group_path,
                    line='<vars key="{}">'.format(key),
                    expression=chain,
                    ref_name=key,
                    source_file=str(decl.source_file),
                    detail="chain referenced by variable {!r}".format(key),
                )
                analyze_chain_calls(parse_chain(chain), chain_site)

    def analyze_chain_calls(calls: List[Call], site: UsageSite) -> None:
        for call in calls:
            if call.name in LOOKUP_FUNCTIONS:
                table = call.first_string_arg()
                if not table:
                    report_external(
                        "lookup", call.name, site,
                        "lookup 调用缺少可静态识别的表名参数。",
                    )
                    continue
                top_name = table.split(".")[0]
                ref_site = UsageSite(
                    kind="lookup_ref",
                    group_path=site.group_path,
                    line=site.line,
                    expression=site.expression or call.raw,
                    ref_name=top_name,
                    source_file=site.source_file,
                    detail='{}("{}")'.format(call.name, table),
                )
                add_site(ref_site)
                owners = lookup_decls_by_name.get(top_name, [])
                if not owners:
                    report_external(
                        "external_lookup",
                        top_name,
                        ref_site,
                        "lookup 表 {!r} 在温度卡所在命名空间内没有 <lookup> 声明，"
                        "可能由 add_lookup/运行时提供，无法按模板文本独立交件。".format(top_name),
                    )
                else:
                    # TTP dict assignment means the last same-name tag wins
                    # inside one namespace; record that resolution.
                    chosen = owners[-1]
                    require_decl(chosen)
                    if len(owners) > 1:
                        analysis.warnings.append(
                            "命名空间 {} 内 lookup 名 {} 重复 {} 次，按 TTP 后声明覆盖前声明解析为 {}".format(
                                ns.name, top_name, len(owners), chosen.decl_id
                            )
                        )
                    analysis.lookup_aliases[top_name] = "{}_{}".format(
                        target.name.split(".")[0], top_name
                    )
            elif call.name in SET_FUNCTIONS:
                if call.args and isinstance(call.args[0], str):
                    key = call.args[0]
                    if key in vars_decls_by_key or _is_bare_var_ref(key):
                        set_site = UsageSite(
                            kind="var_ref",
                            group_path=site.group_path,
                            line=site.line,
                            expression=site.expression or call.raw,
                            ref_name=key,
                            source_file=site.source_file,
                            detail='set("{}")'.format(key),
                        )
                        add_site(set_site)
                        follow_var_key(key, set_site, as_chain=False)
            elif call.name in CHAIN_FUNCTIONS:
                key = call.first_string_arg()
                if key:
                    chain_site = UsageSite(
                        kind="var_ref",
                        group_path=site.group_path,
                        line=site.line,
                        expression=site.expression or call.raw,
                        ref_name=key,
                        source_file=site.source_file,
                        detail='chain("{}")'.format(key),
                    )
                    add_site(chain_site)
                    follow_var_key(key, chain_site, as_chain=True)
            elif call.name == "macro":
                macro_name = call.first_string_arg()
                macro_site = UsageSite(
                    kind="macro_ref",
                    group_path=site.group_path,
                    line=site.line,
                    expression=site.expression or call.raw,
                    ref_name=macro_name or call.raw,
                    source_file=site.source_file,
                    detail='macro("{}")'.format(macro_name),
                )
                add_site(macro_site)
                _check_macro_availability(macro_name, macro_site)
            else:
                _check_custom_function(call.name, site)

    def _check_custom_function(name: str, site: UsageSite) -> None:
        if name in BUILTIN_FUNCTION_NAMES:
            return
        # Dotted attribute calls on captured data are Python methods; the
        # parser falls back to getattr(data, name).
        if "." in name and name.split(".")[-1] in BUILTIN_FUNCTION_NAMES:
            return
        report_external(
            "custom_function",
            name,
            site,
            "管道函数 {!r} 不是 TTP 内置 match/group 函数，也不是字符串方法；"
            "它来自现场通过 add_function/插件注册的外部自定义宏，导出的纯模板文本"
            "在外包厂本机无法获得该函数，这一块不能按本办法独立交件。".format(name),
        )

    def _check_macro_availability(macro_name: Optional[str], site: UsageSite) -> None:
        if not macro_name:
            report_external("macro", "<unknown>", site, "macro 调用缺少宏名。")
            return
        inline = [
            decl for decl in decls
            if decl.kind == "macro" and _macro_block_defines(decl.element, macro_name)
        ]
        if inline:
            for decl in inline:
                require_decl(decl)
        else:
            report_external(
                "external_macro",
                macro_name,
                site,
                '宏 {!r} 不在模板内联 <macro> 块中，应由现场运行时（add_function(scope="macro")'
                " 或自定义宏文件）提供；该依赖无法随导出模板独立交付。".format(macro_name),
            )

    # -- scan template lines inside the selected group subtree --------------
    for group in subtree_groups:
        group_label = group.name
        for raw_line, owner in _iter_text_lines(group.element):
            source = str(project.origin_of(owner, group.source_file))
            for expr_match in TEMPLATE_EXPR_RE.finditer(raw_line):
                body = expr_match.group(1)
                expr = "{{" + body + "}}"
                calls = parse_chain(body)
                site = UsageSite(
                    kind="expression",
                    group_path=group_label,
                    line=raw_line.strip(),
                    expression=expr,
                    ref_name="",
                    source_file=source,
                )
                # The first pipe item is the captured match variable name
                # (TTP pops attributes[0]); only later items are functions.
                analyze_chain_calls(calls[1:], site)

    # -- scan group attributes: chain= / unknown function attributes --------
    for group in subtree_groups:
        for attr_name, attr_value in group.element.attrib.items():
            if attr_name.startswith("_export_"):
                continue
            source = str(group.source_file)
            if attr_name in ("chain", "functions"):
                chain_site = UsageSite(
                    kind="group_chain",
                    group_path=group.name,
                    line='{}="{}"'.format(attr_name, attr_value),
                    expression=attr_value,
                    ref_name=attr_value,
                    source_file=source,
                    detail="group {} attribute".format(attr_name),
                )
                add_site(chain_site)
                if attr_value in vars_decls_by_key:
                    follow_var_key(attr_value, chain_site, as_chain=True)
                else:
                    analyze_chain_calls(parse_chain(attr_value), chain_site)
            elif attr_name in {"name", "input", "output", "method", "default",
                               "load", "groups", "template", "macro"}:
                if attr_name == "macro" and attr_value:
                    macro_site = UsageSite(
                        kind="macro_ref",
                        group_path=group.name,
                        line='macro="{}"'.format(attr_value),
                        expression=attr_value,
                        ref_name=attr_value,
                        source_file=source,
                        detail="group macro attribute",
                    )
                    add_site(macro_site)
                    _check_macro_availability(attr_value, macro_site)
                continue
            else:
                # Unknown group attributes are turned into group functions,
                # e.g. myFun="upper=True".
                calls = parse_chain("{}({})".format(attr_name, attr_value))
                attr_site = UsageSite(
                    kind="group_function",
                    group_path=group.name,
                    line='{}="{}"'.format(attr_name, attr_value),
                    expression='{}({})'.format(attr_name, attr_value),
                    ref_name=attr_name,
                    source_file=source,
                    detail="unknown group attribute treated as group function",
                )
                analyze_chain_calls(calls, attr_site)

    # The selected group segments themselves are required content.
    for group in subtree_groups:
        if group.group_id not in seen_ids:
            seen_ids.add(group.group_id)
            required_ids.append(group.group_id)

    analysis.required_decl_ids = required_ids
    return analysis


def _is_descendant(ancestor: ET.Element, candidate: ET.Element) -> bool:
    for node in ancestor.iter():
        if node is candidate and node is not ancestor:
            return True
    return False


def _is_bare_var_ref(token: str) -> bool:
    return bool(re.match(r"^[A-Za-z_]\w*$", token))


def _looks_like_chain(value: str) -> bool:
    return "|" in value or "(" in value


def _vars_block_keys(element: ET.Element) -> List[str]:
    """Return top-level variable keys defined by a <vars> block.

    Uses the same Python loader convention as TTP for the default python
    loader; only static ``key = value`` lines are needed for closure.
    """
    text = element.text or ""
    load = element.attrib.get("load", "python").lower()
    keys: List[str] = []
    if load in ("python", ""):
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            match = re.match(r"^([A-Za-z_]\w*)\s*=", line)
            if match:
                keys.append(match.group(1))
    elif load == "json":
        try:
            data = json.loads(text)
            if isinstance(data, dict):
                keys.extend(str(k) for k in data.keys())
        except Exception:
            pass
    return keys


def _vars_block_value(element: ET.Element, key: str) -> Any:
    text = element.text or ""
    load = element.attrib.get("load", "python").lower()
    if load == "json":
        try:
            return json.loads(text).get(key)
        except Exception:
            return None
    for line in text.splitlines():
        stripped = line.strip()
        match = re.match(r"^([A-Za-z_]\w*)\s*=\s*(.*)$", stripped)
        if match and match.group(1) == key:
            rhs = match.group(2).rstrip()
            try:
                return eval(rhs, {"__builtins__": {}}, {})  # noqa: S307 - local template data
            except Exception:
                return rhs
    return None


def _macro_block_defines(element: ET.Element, macro_name: str) -> bool:
    text = element.text or ""
    return bool(re.search(r"^\s*def\s+{}\s*\(".format(re.escape(macro_name)), text, re.M))


# ---------------------------------------------------------------------------
# Approval gating and emission
# ---------------------------------------------------------------------------


def load_approval_grants(approval_path: Optional[Path]) -> Optional[List[str]]:
    if approval_path is None:
        return None
    data = json.loads(approval_path.read_text(encoding="utf-8"))
    grants = data.get("granted", data if isinstance(data, list) else [])
    normalized: List[str] = []
    for item in grants:
        if isinstance(item, str):
            normalized.append(item)
        elif isinstance(item, dict) and item.get("approved", True):
            normalized.append(str(item.get("id")))
    return normalized


def grant_matches(decl_id: str, grants: Sequence[str]) -> bool:
    for grant in grants:
        if grant == decl_id:
            return True
        if any(ch in grant for ch in "*?[") and fnmatch.fnmatchcase(decl_id, grant):
            return True
    return False


def _emit_decl_xml(decl: Decl, rename: Optional[str] = None) -> str:
    element = copy.deepcopy(decl.element)
    include = element.attrib.get("include")
    if include and not (element.text or "").strip():
        include_path = (decl.source_file.parent / include).resolve()
        if include_path.is_file():
            element.text = include_path.read_text(encoding="utf-8")
        else:
            raise ExportError("lookup/vars include file not found: {}".format(include_path))
    if rename is not None:
        element.set("name", rename)
    return ET.tostring(element, encoding="unicode")


def build_export_text(
    target: GroupNode,
    analysis: Analysis,
    required_decls: Sequence[Decl],
    export_name: str,
) -> str:
    parts: List[str] = []
    parts.append('<template name="{}_outsource_delivery">'.format(export_name))
    map_notes = []
    for decl in required_decls:
        if decl.kind == "lookup":
            new_name = analysis.lookup_aliases.get(decl.name or "", decl.name)
            map_notes.append(
                "源 lookup {orig}（声明 {decl_id}）在本交件中命名为 {new}".format(
                    orig=decl.name, decl_id=decl.decl_id, new=new_name
                )
            )
    parts.append(
        "<doc>\n"
        "本文件由 TTP 温度卡导出工具从验收大模板一次性导出，仅包含温度卡 "
        "（组 {card}）解析所必需的组、静态 vars 与 lookup，且所有 extend 已展开、"
        "所有外部文件内容已内联。\n"
        "外包厂可使用本机相同版本的 TTP 以普通 ttp(data=..., template=本文件).parse() "
        "独立解析新到原件，不依赖原模板目录或任何 extend 路径。\n"
        "{map_notes}；它与机柜归档子模板里同名的 map 是两张不同的表，导出时已按命名空间分开。\n"
        "</doc>".format(card=target.name, map_notes="；".join(map_notes) or "无 lookup")
    )
    for decl in required_decls:
        if decl.kind == "vars":
            parts.append(_emit_decl_xml(decl))
        elif decl.kind == "macro":
            parts.append(_emit_decl_xml(decl))
    for decl in required_decls:
        if decl.kind == "lookup":
            original = decl.name or ""
            rename = analysis.lookup_aliases.get(original)
            parts.append(_emit_decl_xml(decl, rename=rename))

    group_xml = ET.tostring(target.element, encoding="unicode")
    group_xml, _rewritten = rewrite_lookup_names(group_xml, analysis.lookup_aliases)
    parts.append(group_xml)
    parts.append("</template>")
    return "\n".join(parts) + "\n"


# ---------------------------------------------------------------------------
# Top-level export API
# ---------------------------------------------------------------------------


def run_export(
    root_template: Path | str,
    group_name: str,
    approval_path: Optional[Path | str] = None,
    out_path: Optional[Path | str] = None,
    report_path: Optional[Path | str] = None,
    base_dir: Optional[Path | str] = None,
    write_artifact: bool = True,
) -> Dict[str, Any]:
    """Run the export and return a structured report dictionary.

    The export file is written only when the decision is ``ok``.  Policy
    failures return a report with ``status`` set instead of raising.
    """
    root_path = Path(root_template).resolve()
    base = Path(base_dir).resolve() if base_dir else PACKAGE_DIR
    approval = Path(approval_path).resolve() if approval_path else None
    out = Path(out_path).resolve() if out_path else None
    report_file = Path(report_path).resolve() if report_path else None

    report: Dict[str, Any] = {
        "schema": CARD_SCHEMA,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "root_template": str(root_path),
        "base_dir": str(base),
        "target_group": group_name,
        "approval_file": str(approval) if approval else None,
        "export_path": str(out) if out else None,
        "status": "error",
        "required_declarations": [],
        "usage_sites": [],
        "rejections": [],
        "external_dependencies": [],
        "unselectable": [],
        "same_name_tables": [],
        "lookup_aliases": {},
        "warnings": [],
        "summary_zh": "",
    }

    if not root_path.is_file():
        report["status"] = "blocked_unselectable"
        report["unselectable"].append(
            {"reason": "root template not found", "path": str(root_path)}
        )
        report["summary_zh"] = "根模板不存在：{}".format(root_path)
        _write_report(report_file, report, write_artifact)
        return report

    project = TemplateProject(root_path, base)
    ns, target, available = project.find_card(group_name)
    if target is None or ns is None:
        report["status"] = "blocked_unselectable"
        report["unselectable"].append(
            {
                "reason": "未在根模板的任何命名空间中找到名为 {} 的顶层组".format(group_name),
                "available_groups": available,
            }
        )
        if project.missing_extends:
            report["unselectable"].extend(
                {"reason": "extend target cannot be loaded", **item}
                for item in project.missing_extends
            )
        report["summary_zh"] = (
            "无法选择温度卡组 {!r}：根模板展开后没有该组。可用组见报告 "
            "unselectable.available_groups。".format(group_name)
        )
        _write_report(report_file, report, write_artifact)
        return report

    analysis = analyze_card(project, target, ns)

    report["selected_namespace"] = ns.name
    report["selected_group_path"] = target.name
    report["usage_sites"] = [site.to_dict() for site in analysis.usage_sites]
    report["external_dependencies"] = analysis.external_dependencies
    report["same_name_tables"] = analysis.same_name_tables
    report["lookup_aliases"] = analysis.lookup_aliases
    report["warnings"] = analysis.warnings
    report["missing_extends"] = project.missing_extends

    decl_by_id = {d.decl_id: d for d in analysis.decls}
    required_decls: List[Decl] = []
    for decl_id in analysis.required_decl_ids:
        if decl_id in decl_by_id:
            required_decls.append(decl_by_id[decl_id])
        elif any(g.group_id == decl_id for g in analysis.required_groups):
            continue  # group ids are emitted from the selected element
    report["required_declarations"] = []
    for decl in required_decls:
        item = decl.to_dict()
        sites = _sites_for_decl_id(
            analysis, decl.decl_id, required_decls, analysis.required_groups
        )
        item["usage"] = [
            site.to_dict() if isinstance(site, UsageSite) else site for site in sites
        ]
        report["required_declarations"].append(item)
    for group in analysis.required_groups:
        report["required_declarations"].append(
            {
                "id": group.group_id,
                "kind": "group",
                "name": group.name_attr,
                "source_file": str(group.source_file),
                "usage": _sites_for_group(analysis, group),
            }
        )

    # A missing extend target inside the selected closure is unselectable.
    if project.missing_extends:
        report["status"] = "blocked_unselectable"
        report["unselectable"] = [
            {"reason": "温度卡依赖的 extend 整段无法加载", **item}
            for item in project.missing_extends
        ]
        report["summary_zh"] = (
            "温度卡选择段中存在无法加载的 extend 目标，不能生成交件；"
            "详见 unselectable。"
        )
        _write_report(report_file, report, write_artifact)
        return report

    if analysis.external_dependencies:
        report["status"] = "blocked_external_dependency"
        names = sorted({dep["name"] for dep in analysis.external_dependencies})
        locations = []
        for dep in analysis.external_dependencies:
            used = dep.get("used_at", {})
            locations.append(
                "组 {} 第「{}」行用了 {} {}".format(
                    used.get("group_path", "?"),
                    used.get("line", "?"),
                    dep["kind"],
                    dep["name"],
                )
            )
        report["summary_zh"] = (
            "温度卡依赖外部自定义宏/运行时函数（{}），这些 Python 代码不属于模板文本，"
            "无法用本办法随单独立交付。使用位置：{}。需要把函数源码与注册方式"
            "（ttp.add_function）作为单独的代码件一并交付，或改用 TTP 内置函数。".format(
                "、".join(names), "；".join(locations)
            )
        )
        _write_report(report_file, report, write_artifact)
        return report

    grants = load_approval_grants(approval)
    if grants is not None:
        rejections: List[Dict[str, Any]] = []
        for decl_id in analysis.required_decl_ids:
            if grant_matches(decl_id, grants):
                continue
            kind = "group" if "#group[" in decl_id else (
                "lookup" if "#lookup[" in decl_id else (
                    "vars" if "#vars[" in decl_id else "macro"
                )
            )
            sites = _sites_for_decl_id(analysis, decl_id, required_decls, analysis.required_groups)
            rejections.append(
                {
                    "declaration_id": decl_id,
                    "kind": kind,
                    "usage_sites": [site.to_dict() if isinstance(site, UsageSite) else site for site in sites],
                }
            )
        if rejections:
            report["status"] = "rejected_unapproved"
            report["rejections"] = rejections
            lines = []
            for rej in rejections:
                where = "；".join(
                    "组 {gp} 行「{line}」({expr})".format(
                        gp=s.get("group_path", "?"),
                        line=s.get("line", "?"),
                        expr=s.get("expression", ""),
                    )
                    for s in rej["usage_sites"]
                ) or "（选中的温度卡组段）"
                lines.append(
                    "声明 {}（{}）未在获准表中，但温度卡在此使用：{}".format(
                        rej["declaration_id"], rej["kind"], where
                    )
                )
            report["summary_zh"] = (
                "导出被拒绝：{} 条温度卡仍在使用的声明未获许可。\n".format(len(rejections))
                + "\n".join(lines)
                + "\n请把对应声明加入获准表后重新导出；工具不会生成交件文本。"
            )
            _write_report(report_file, report, write_artifact)
            return report

    export_text = build_export_text(
        target, analysis, required_decls, export_name=group_name
    )
    report["status"] = "ok"
    report["export_bytes"] = len(export_text.encode("utf-8"))
    report["summary_zh"] = (
        "导出成功：温度卡 {card} 已展开为自包含模板（{bytes} 字节），"
        "包含 {vars_n} 个 vars 声明、{lookup_n} 个 lookup 声明、{groups_n} 个组段；"
        "同名 map 已按命名空间解析为 {alias} 并改写引用。".format(
            card=target.name,
            bytes=report["export_bytes"],
            vars_n=sum(1 for d in required_decls if d.kind == "vars"),
            lookup_n=sum(1 for d in required_decls if d.kind == "lookup"),
            groups_n=len(analysis.required_groups),
            alias=", ".join(
                "{} -> {}".format(k, v) for k, v in analysis.lookup_aliases.items()
            ) or "无",
        )
    )
    if write_artifact and out is not None:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(export_text, encoding="utf-8")
    report["export_text"] = export_text if write_artifact else None
    _write_report(report_file, report, write_artifact)
    return report


def _sites_for_group(analysis: Analysis, group: GroupNode) -> List[Dict[str, Any]]:
    return [
        site.to_dict()
        for site in analysis.usage_sites
        if site.group_path == group.name
    ]


def _sites_for_decl_id(
    analysis: Analysis,
    decl_id: str,
    required_decls: Sequence[Decl],
    required_groups: Sequence[GroupNode],
) -> List[Any]:
    decl = next((d for d in required_decls if d.decl_id == decl_id), None)
    if decl is not None:
        return [
            site for site in analysis.usage_sites
            if (
                (decl.kind == "lookup" and site.kind == "lookup_ref" and site.ref_name == decl.name)
                or (decl.kind == "vars" and site.kind in ("var_ref", "var_chain", "group_chain") and site.ref_name in _vars_keys(decl))
                or (decl.kind == "macro" and site.kind == "macro_ref" and site.ref_name == decl.name)
            )
        ]
    group = next((g for g in required_groups if g.group_id == decl_id), None)
    if group is not None:
        return [site for site in analysis.usage_sites if site.group_path == group.name]
    return []


def _vars_keys(decl: Decl) -> List[str]:
    return _vars_block_keys(decl.element)


def _write_report(report_file: Optional[Path], report: Dict[str, Any], write_artifact: bool) -> None:
    if report_file is None or not write_artifact:
        return
    report_file.parent.mkdir(parents=True, exist_ok=True)
    on_disk = {k: v for k, v in report.items() if k != "export_text"}
    report_file.write_text(
        json.dumps(on_disk, ensure_ascii=False, indent=2, sort_keys=False) + "\n",
        encoding="utf-8",
    )


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Export one approved TTP temperature-card group as a standalone template."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    export = sub.add_parser("export", help="Run the temperature card export.")
    export.add_argument("--root", required=True, help="Path to the on-site acceptance root template.")
    export.add_argument("--group", required=True, help="Name of the temperature card top-level group.")
    export.add_argument("--approval", help="JSON approval table of granted declaration ids.")
    export.add_argument("--out", help="Path for the standalone exported template.")
    export.add_argument("--report", help="Path for the JSON export report.")
    export.add_argument("--base-dir", help="Base directory for declaration id relative paths.")
    export.add_argument(
        "--print-text",
        action="store_true",
        help="Print the exported template text to stdout on success.",
    )

    args = parser.parse_args(argv)
    if args.command == "export":
        report = run_export(
            root_template=args.root,
            group_name=args.group,
            approval_path=args.approval,
            out_path=args.out,
            report_path=args.report,
            base_dir=args.base_dir,
        )
        print(report["summary_zh"])
        if report["status"] == "ok":
            if args.print_text and report.get("export_text"):
                print("\n" + report["export_text"])
            return 0
        return 2
    return 1


if __name__ == "__main__":
    sys.exit(main())

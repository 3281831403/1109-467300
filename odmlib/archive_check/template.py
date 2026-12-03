"""ODM template metadata used by the archive completeness checker.

The template is an ODM 1.3.2 document loaded with odmlib.  It provides:

* the registered visits (``StudyEventDef``) and forms (``FormDef``);
* the registered fields of each form (``ItemDef`` reached through
  ``FormDef -> ItemGroupRef -> ItemGroupDef -> ItemRef``), keyed by both
  Item OID and Item Name so rule tokens such as ``STATUS`` resolve;
* the ``ConditionDef`` library.  Structured archive rules are carried in a
  ``FormalExpression`` with Context ``archive-rule-ast`` as a JSON AST (or
  any FormalExpression body written in the restricted safe grammar);
* the index of Condition OIDs actually used as
  ``CollectionExceptionConditionOID`` on protocol/form/item-group/item refs.

A ConditionDef whose expression cannot be reduced to the whitelisted AST is
kept with ``expression=None`` and an ``unsupported_reason``; referencing it
makes the binding report *rule unsupported* instead of executing the text.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

from .odm_io import load_odm_root
from .rules import (
    ARCHIVE_RULE_CONTEXT,
    Node,
    RuleParseError,
    parse_expression_any,
)


@dataclass
class RefLocation:
    """Where a CollectionExceptionConditionOID is referenced."""

    owner_kind: str
    owner_oid: str
    condition_oid: str


@dataclass
class ConditionEntry:
    oid: str
    name: str
    expression: Optional[Node] = None
    raw_text: Optional[str] = None
    expression_source: Optional[str] = None
    unsupported_reason: Optional[str] = None
    default_context: Optional[dict[str, Any]] = None


@dataclass
class TemplateModel:
    path: Optional[str] = None
    root: Any = None
    study_oid: Optional[str] = None
    mdv_oid: Optional[str] = None
    events: dict[str, Any] = field(default_factory=dict)
    forms: dict[str, Any] = field(default_factory=dict)
    item_defs: dict[str, Any] = field(default_factory=dict)
    #: form_oid -> {field token (Item OID or Item Name) -> canonical Item OID}
    form_fields: dict[str, dict[str, str]] = field(default_factory=dict)
    conditions: dict[str, ConditionEntry] = field(default_factory=dict)
    exception_refs: dict[str, list[RefLocation]] = field(default_factory=dict)

    @classmethod
    def load(cls, path: str) -> "TemplateModel":
        root = load_odm_root(path)
        model = cls(path=path, root=root)
        model._build()
        return model

    @classmethod
    def from_root(cls, root: Any, path: Optional[str] = None) -> "TemplateModel":
        model = cls(path=path, root=root)
        model._build()
        return model

    def first_mdv(self) -> Any:
        study = self.root.Study[0] if getattr(self.root, "Study", None) else None
        if study is None:
            return None
        self.study_oid = getattr(study, "OID", None)
        mdv = study.MetaDataVersion[0] if getattr(study, "MetaDataVersion", None) else None
        if mdv is not None:
            self.mdv_oid = getattr(mdv, "OID", None)
        return mdv

    def _build(self) -> None:
        mdv = self.first_mdv()
        if mdv is None:
            return
        for event in getattr(mdv, "StudyEventDef", None) or []:
            self.events[event.OID] = event
        for form in getattr(mdv, "FormDef", None) or []:
            self.forms[form.OID] = form
        for item in getattr(mdv, "ItemDef", None) or []:
            self.item_defs[item.OID] = item
        groups = {group.OID: group for group in getattr(mdv, "ItemGroupDef", None) or []}
        for form in self.forms.values():
            token_map: dict[str, str] = {}
            for group_ref in getattr(form, "ItemGroupRef", None) or []:
                group = groups.get(group_ref.ItemGroupOID)
                if group is None:
                    continue
                for item_ref in getattr(group, "ItemRef", None) or []:
                    item_oid = item_ref.ItemOID
                    token_map[item_oid] = item_oid
                    item_def = self.item_defs.get(item_oid)
                    name = getattr(item_def, "Name", None) if item_def is not None else None
                    if name:
                        token_map.setdefault(name, item_oid)
            self.form_fields[form.OID] = token_map
        self._build_conditions(mdv)
        self._build_exception_index(mdv)

    def _build_conditions(self, mdv: Any) -> None:
        for cond in getattr(mdv, "ConditionDef", None) or []:
            entry = ConditionEntry(oid=cond.OID, name=getattr(cond, "Name", cond.OID))
            expressions = getattr(cond, "FormalExpression", None) or []
            archive_expr = None
            fallback_text = None
            for fex in expressions:
                context = getattr(fex, "Context", None) or ""
                text = getattr(fex, "_content", None)
                if text is None:
                    continue
                if ARCHIVE_RULE_CONTEXT in context:
                    archive_expr = text
                    break
                if fallback_text is None and text.strip():
                    fallback_text = text
            candidates: list[tuple[str, str]] = []
            if archive_expr is not None:
                candidates.append(("archive-rule-json", archive_expr))
            if fallback_text is not None:
                candidates.append(("formal-expression", fallback_text))
            for source, text in candidates:
                try:
                    node = parse_expression_any(text)
                except RuleParseError as exc:
                    entry.unsupported_reason = str(exc)
                    entry.raw_text = text
                    continue
                entry.expression = node
                entry.expression_source = source
                entry.raw_text = text
                entry.unsupported_reason = None
                break
            if entry.expression is None and entry.unsupported_reason is None:
                entry.unsupported_reason = "ConditionDef has no FormalExpression rule body"
            self.conditions[cond.OID] = entry

    def _add_exception_ref(self, condition_oid: Any, owner_kind: str, owner_oid: Any) -> None:
        if not condition_oid:
            return
        self.exception_refs.setdefault(str(condition_oid), []).append(
            RefLocation(owner_kind=owner_kind, owner_oid=str(owner_oid), condition_oid=str(condition_oid))
        )

    def _build_exception_index(self, mdv: Any) -> None:
        protocol = getattr(mdv, "Protocol", None)
        if protocol is not None:
            for ref in getattr(protocol, "StudyEventRef", None) or []:
                self._add_exception_ref(
                    getattr(ref, "CollectionExceptionConditionOID", None),
                    "StudyEventRef",
                    getattr(ref, "StudyEventOID", "?"),
                )
        for event in self.events.values():
            for ref in getattr(event, "FormRef", None) or []:
                self._add_exception_ref(
                    getattr(ref, "CollectionExceptionConditionOID", None),
                    "FormRef",
                    getattr(ref, "FormOID", "?"),
                )
        groups = {group.OID: group for group in getattr(mdv, "ItemGroupDef", None) or []}
        for group in groups.values():
            for ref in getattr(group, "ItemRef", None) or []:
                self._add_exception_ref(
                    getattr(ref, "CollectionExceptionConditionOID", None),
                    "ItemRef",
                    getattr(ref, "ItemOID", "?"),
                )
        for form in self.forms.values():
            for layout in getattr(form, "ArchiveLayout", None) or []:
                # ArchiveLayout does not carry exception conditions today.
                _ = layout

    def is_registered_exception(self, condition_oid: str) -> bool:
        return condition_oid in self.exception_refs

    def resolve_field(self, form_oid: str, token: str) -> Optional[str]:
        """Resolve a rule field token to a canonical Item OID within a form."""
        token_map = self.form_fields.get(form_oid, {})
        if token in token_map:
            return token_map[token]
        return None

    def field_registered(self, form_oid: str, token: str) -> bool:
        return self.resolve_field(form_oid, token) is not None

    def visit_registered(self, visit_oid: str) -> bool:
        return visit_oid in self.events

    def form_registered(self, form_oid: str) -> bool:
        return form_oid in self.forms


def load_template(path: str) -> TemplateModel:
    return TemplateModel.load(path)

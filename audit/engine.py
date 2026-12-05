"""Reconstruction engine for the synthetic collection audit.

The engine replays a chain of ODM 1.3.2 (Snapshot or Transactional) documents
in publication order and answers two questions for every form and governed
field of every visit occurrence that ever existed:

1. *As entered* - could the form/field be filled when the visit or form was
   signed or closed, judged with the controlling values that were current at
   that moment?
2. *Current preview* - what would a freshly opened session show after every
   later correction in the chain has been replayed?

Every judgment carries the metadata it was based on (the ConditionDef and its
FormalExpression) or the action that changed the data (the AuditRecord or
Signature with its DateTimeStamp).  The source ODM objects are read-only
inputs; the engine keeps its own ledgers and never writes back to them.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any, Optional

import odmlib.loader as LD
import odmlib.odm_loader as OL

ODM_NS_URI = "http://www.cdisc.org/ns/odm/v1.3"

# Transaction types defined by the ODM 1.3.2 value set.
_INSERTING = ("Insert", "Upsert")


class DisplayStatus(str, Enum):
    """Result of evaluating a collection exception condition."""

    DISPLAYABLE = "displayable"
    """The condition was false, so the form/field was eligible for entry."""

    HIDDEN = "hidden"
    """The collection exception condition was true, so it was skipped."""

    UNPROVABLE = "unprovable"
    """The record cannot prove what was on screen (missing node or value)."""


@dataclass
class Evidence:
    """One piece of support for a judgment: a metadata definition or an action."""

    kind: str
    """``"definition"``, ``"action"`` or ``"publication"``."""

    detail: str
    timestamp: Optional[str] = None
    ref: Optional[str] = None


@dataclass
class AuditFinding:
    """One audited form/field on one visit occurrence, with both points of view."""

    subject_key: str
    study_event_oid: str
    study_event_repeat_key: Optional[str]
    scope: str
    """``"Form"`` or ``"Item"``."""

    form_oid: str
    form_repeat_key: Optional[str]
    item_group_oid: Optional[str] = None
    item_group_repeat_key: Optional[str] = None
    item_oid: Optional[str] = None
    condition_oid: Optional[str] = None
    condition_expression: Optional[str] = None
    controller_item_oid: Optional[str] = None
    as_entered_controller_value: Optional[str] = None
    current_controller_value: Optional[str] = None
    as_entered_status: DisplayStatus = DisplayStatus.UNPROVABLE
    current_status: DisplayStatus = DisplayStatus.UNPROVABLE
    as_entered_evaluated_at: Optional[str] = None
    as_entered_reference_file: Optional[str] = None
    form_ever_present: bool = False
    form_currently_present: bool = False
    evidence: list[Evidence] = field(default_factory=list)

    @property
    def occurrence_key(self) -> str:
        return "|".join(
            [
                self.subject_key,
                self.study_event_oid,
                self.study_event_repeat_key or "",
                self.form_oid,
                self.form_repeat_key or "",
            ]
        )


@dataclass
class PublishedState:
    """One ODM record (file) in the replay chain."""

    file_oid: str
    prior_file_oid: Optional[str]
    creation_datetime: Optional[str]
    as_of_datetime: Optional[str]
    file_type: Optional[str]
    transaction_count: int
    notes: list[str] = field(default_factory=list)


@dataclass
class UnprovableRow:
    """A form whose on-screen display cannot be proven for an actual visit.

    The row keeps the full occurrence path (so the same FormOID and repeat
    keys on another visit can never be confused with this one) and the
    condition result computed for every published ODM record.
    """

    subject_key: str
    study_event_oid: str
    study_event_repeat_key: Optional[str]
    form_oid: str
    form_repeat_key: Optional[str]
    condition_oid: Optional[str]
    condition_expression: Optional[str]
    reason: str
    published_state_results: list[dict[str, Any]] = field(default_factory=list)
    evidence: list[Evidence] = field(default_factory=list)


@dataclass
class Reconstruction:
    """Everything the audit derived from the ODM chain."""

    findings: list[AuditFinding] = field(default_factory=list)
    unprovable_rows: list[UnprovableRow] = field(default_factory=list)
    published_states: list[PublishedState] = field(default_factory=list)
    anomalies: list[str] = field(default_factory=list)


def load_odm(path: str | Path) -> Any:
    """Load an ODM 1.3.2 XML file read-only through the standard odmlib loader."""
    loader = LD.ODMLoader(
        OL.XMLODMLoader(model_package="odm_1_3_2", ns_uri=ODM_NS_URI)
    )
    loader.open_odm_document(str(path))
    return loader.root()


def _children(element: Any, attr: str) -> list[Any]:
    """Return a descriptor value as a list.

    ODM list descriptors return a list, but single-object descriptors
    (e.g. FormData.Signature) return one element or None; normalize both.
    """
    value = getattr(element, attr, None)
    if value is None:
        return []
    if isinstance(value, list):
        return list(value)
    return [value]


def _parse_dt(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# Tiny expression evaluator for ConditionDef/FormalExpression content.
# Dialect: IT.OID == 'literal' / != 'literal', joined by flat "and"/"or".
# Anything outside the dialect returns None so the caller marks it unprovable
# instead of guessing.
# ---------------------------------------------------------------------------
_COMPARISON_RE = re.compile(r"^\s*([A-Za-z0-9_.]+)\s*(==|!=)\s*'([^']*)'\s*$")


def evaluate_condition(expression: str, values: dict[str, str]) -> Optional[bool]:
    text = expression.strip()
    has_and = " and " in text
    has_or = " or " in text
    if has_and and has_or:
        return None
    connector = " and " if has_and else (" or " if has_or else None)
    parts = text.split(connector) if connector else [text]
    results: list[bool] = []
    for part in parts:
        match = _COMPARISON_RE.match(part)
        if not match:
            return None
        item_oid, operator, literal = match.groups()
        if item_oid not in values:
            return None
        actual = values[item_oid]
        if actual is None:
            return None
        results.append(actual == literal if operator == "==" else actual != literal)
    if connector is None:
        return results[0]
    return all(results) if connector == " and " else any(results)


class _NodeState:
    """Common bookkeeping for every replayed clinical-data node."""

    def __init__(self) -> None:
        # AuditRecords and Signatures, each merged with the publishing file context.
        self.audit: list[dict[str, Any]] = []


class _ItemState(_NodeState):
    def __init__(self) -> None:
        super().__init__()
        self.value: Optional[str] = None


class _GroupState(_NodeState):
    def __init__(self) -> None:
        super().__init__()
        self.items: dict[str, _ItemState] = {}


class _FormState(_NodeState):
    def __init__(self) -> None:
        super().__init__()
        self.groups: dict[tuple[str, Optional[str]], _GroupState] = {}


class _EventState(_NodeState):
    def __init__(self) -> None:
        super().__init__()
        self.forms: dict[tuple[str, Optional[str]], _FormState] = {}


class _SubjectState:
    def __init__(self) -> None:
        self.events: dict[tuple[str, Optional[str]], _EventState] = {}


class CollectionAuditor:
    """Replays an ordered chain of ODM roots and builds the audit reconstruction."""

    def __init__(self, odm_roots: list[Any]) -> None:
        ordered = self._order_roots(list(odm_roots))
        self.roots = ordered
        self.anomalies: list[str] = []
        self.published_states: list[PublishedState] = []
        self.state: dict[str, _SubjectState] = {}
        # Full-path occurrence ledgers, keyed by tuples of the ODM business keys.
        self.event_existence: dict[tuple, list[dict[str, Any]]] = {}
        self.form_existence: dict[tuple, list[dict[str, Any]]] = {}
        self.item_value_ledger: dict[tuple, list[dict[str, Any]]] = {}
        self.item_action_ledger: dict[tuple, list[dict[str, Any]]] = {}
        self.metadata = self._build_metadata(ordered[0]) if ordered else {}

    # ------------------------------------------------------------------ setup
    @staticmethod
    def _order_roots(roots: list[Any]) -> list[Any]:
        """Order by the PriorFileOID chain when present, else CreationDateTime."""
        oid_set = {root.FileOID for root in roots}
        # A chain head has no PriorFileOID or points at a file outside this set.
        starters = [
            root
            for root in roots
            if not getattr(root, "PriorFileOID", None)
            or root.PriorFileOID not in oid_set
        ]
        starters.sort(key=lambda r: _parse_dt(r.CreationDateTime) or datetime.min)
        chained: list[Any] = []
        seen: set[str] = set()
        queue = list(starters)
        while queue:
            root = queue.pop(0)
            if root.FileOID in seen:
                continue
            seen.add(root.FileOID)
            chained.append(root)
            children = [
                candidate
                for candidate in roots
                if candidate.FileOID not in seen
                and getattr(candidate, "PriorFileOID", None) == root.FileOID
            ]
            children.sort(key=lambda r: _parse_dt(r.CreationDateTime) or datetime.min)
            queue.extend(children)
        leftover = [root for root in roots if root.FileOID not in seen]
        leftover.sort(key=lambda r: _parse_dt(r.CreationDateTime) or datetime.min)
        chained.extend(leftover)
        return chained

    def _build_metadata(self, root: Any) -> dict[str, Any]:
        study = next(
            (
                candidate
                for candidate in _children(root, "Study")
                for clinical in _children(root, "ClinicalData")
                if candidate.OID == clinical.StudyOID
            ),
            None,
        )
        if study is None and _children(root, "Study"):
            study = _children(root, "Study")[0]
        if study is None:
            return {}
        mdv = _children(study, "MetaDataVersion")[0]
        metadata: dict[str, Any] = {
            "study_oid": study.OID,
            "mdv_oid": mdv.OID,
            "events": {d.OID: d for d in _children(mdv, "StudyEventDef")},
            "forms": {d.OID: d for d in _children(mdv, "FormDef")},
            "groups": {d.OID: d for d in _children(mdv, "ItemGroupDef")},
            "items": {d.OID: d for d in _children(mdv, "ItemDef")},
            "conditions": {d.OID: d for d in _children(mdv, "ConditionDef")},
        }
        return metadata

    # ------------------------------------------------------------------ replay
    def replay(self) -> None:
        """Apply every ClinicalData block of every ODM root in order."""
        for root in self.roots:
            transaction_count = 0
            for clinical in _children(root, "ClinicalData"):
                for subject in _children(clinical, "SubjectData"):
                    transaction_count += self._apply_subject(subject, root)
            self.published_states.append(
                PublishedState(
                    file_oid=root.FileOID,
                    prior_file_oid=getattr(root, "PriorFileOID", None),
                    creation_datetime=getattr(root, "CreationDateTime", None),
                    as_of_datetime=getattr(root, "AsOfDateTime", None),
                    file_type=getattr(root, "FileType", None),
                    transaction_count=transaction_count,
                )
            )

    def _file_context(self, root: Any) -> dict[str, Any]:
        return {
            "file_oid": root.FileOID,
            "creation_datetime": getattr(root, "CreationDateTime", None),
        }

    @staticmethod
    def _audit_records(node: Any) -> list[dict[str, Any]]:
        records = []
        audit = getattr(node, "AuditRecord", None)
        # An unset single-object descriptor still yields an empty instance;
        # only treat it as a real action when it carries a DateTimeStamp.
        if audit is not None and getattr(audit, "DateTimeStamp", None) is not None:
            stamp = audit.DateTimeStamp._content
            reason = getattr(audit.ReasonForChange, "_content", None)
            records.append(
                {
                    "datetime": stamp,
                    "edit_point": getattr(audit, "EditPoint", None),
                    "reason": reason,
                    "source_id": getattr(getattr(audit, "SourceID", None), "_content", None),
                    "audit_id": getattr(audit, "ID", None),
                }
            )
        for signature in _children(node, "Signature"):
            stamp = getattr(signature.DateTimeStamp, "_content", None)
            records.append(
                {
                    "datetime": stamp,
                    "edit_point": "Signature",
                    "reason": None,
                    "source_id": None,
                    "audit_id": getattr(signature, "ID", None),
                    "signature_oid": getattr(
                        getattr(signature, "SignatureRef", None), "SignatureOID", None
                    ),
                    "user_oid": getattr(
                        getattr(signature, "UserRef", None), "UserOID", None
                    ),
                }
            )
        return records

    def _apply_subject(self, subject: Any, root: Any) -> int:
        key = subject.SubjectKey
        subject_state = self.state.setdefault(key, _SubjectState())
        context = self._file_context(root)
        count = 0
        for event in _children(subject, "StudyEventData"):
            count += self._apply_event(event, subject_state, key, context)
        return count

    def _apply_event(
        self,
        event: Any,
        subject_state: _SubjectState,
        subject_key: str,
        context: dict[str, Any],
    ) -> int:
        key = (event.StudyEventOID, getattr(event, "StudyEventRepeatKey", None))
        txn = getattr(event, "TransactionType", None) or "Insert"
        count = 1
        event_state = subject_state.events.get(key)
        if txn == "Remove":
            self._record_existence(
                self.event_existence, (subject_key, *key), "removed", event, context
            )
            subject_state.events.pop(key, None)
            return count
        if txn in _INSERTING or event_state is None:
            if event_state is None:
                event_state = _EventState()
                subject_state.events[key] = event_state
                self._record_existence(
                    self.event_existence, (subject_key, *key), "opened", event, context
                )
        elif txn in ("Update", "Context"):
            self._anomaly_if_missing(event_state is None, "StudyEventData", key, context)
        for record in self._audit_records(event):
            event_state.audit.append({**context, **record})
        for form in _children(event, "FormData"):
            count += self._apply_form(form, event_state, subject_key, key, context)
        return count

    def _apply_form(
        self,
        form: Any,
        event_state: _EventState,
        subject_key: str,
        event_key: tuple,
        context: dict[str, Any],
    ) -> int:
        key = (form.FormOID, getattr(form, "FormRepeatKey", None))
        txn = getattr(form, "TransactionType", None) or "Insert"
        count = 1
        form_state = event_state.forms.get(key)
        if txn == "Remove":
            self._record_existence(
                self.form_existence,
                (subject_key, *event_key, *key),
                "removed",
                form,
                context,
            )
            event_state.forms.pop(key, None)
            return count
        if txn in _INSERTING or form_state is None:
            if form_state is None:
                form_state = _FormState()
                event_state.forms[key] = form_state
                self._record_existence(
                    self.form_existence,
                    (subject_key, *event_key, *key),
                    "opened",
                    form,
                    context,
                )
        elif txn in ("Update", "Context"):
            self._anomaly_if_missing(form_state is None, "FormData", key, context)
        for record in self._audit_records(form):
            form_state.audit.append({**context, **record})
        for group in _children(form, "ItemGroupData"):
            count += self._apply_group(group, form_state, subject_key, event_key, key, context)
        return count

    def _apply_group(
        self,
        group: Any,
        form_state: _FormState,
        subject_key: str,
        event_key: tuple,
        form_key: tuple,
        context: dict[str, Any],
    ) -> int:
        key = (group.ItemGroupOID, getattr(group, "ItemGroupRepeatKey", None))
        txn = getattr(group, "TransactionType", None) or "Insert"
        count = 1
        group_state = form_state.groups.get(key)
        if txn == "Remove":
            form_state.groups.pop(key, None)
            return count
        if group_state is None:
            group_state = _GroupState()
            form_state.groups[key] = group_state
        for item in _children(group, "ItemData"):
            count += self._apply_item(
                item, group_state, subject_key, event_key, form_key, key, context
            )
        return count

    def _apply_item(
        self,
        item: Any,
        group_state: _GroupState,
        subject_key: str,
        event_key: tuple,
        form_key: tuple,
        group_key: tuple,
        context: dict[str, Any],
    ) -> int:
        item_oid = item.ItemOID
        txn = getattr(item, "TransactionType", None) or "Insert"
        ledger_key = (subject_key, *event_key, *form_key, *group_key, item_oid)
        item_state = group_state.items.get(item_oid)
        if txn == "Remove":
            group_state.items.pop(item_oid, None)
            self.item_value_ledger.setdefault(ledger_key, []).append(
                {**context, "datetime": self._item_datetime(item), "value": None, "action": "removed"}
            )
            return 1
        if item_state is None:
            item_state = _ItemState()
            group_state.items[item_oid] = item_state
        new_value = None if getattr(item, "IsNull", None) == "Yes" else getattr(item, "Value", None)
        old_value = item_state.value
        item_state.value = new_value
        stamp = self._item_datetime(item)
        self.item_value_ledger.setdefault(ledger_key, []).append(
            {
                **context,
                "datetime": stamp,
                "value": new_value,
                "action": txn,
                "old_value": old_value,
            }
        )
        for record in self._audit_records(item):
            self.item_action_ledger.setdefault(ledger_key, []).append(
                {**context, **record, "transaction_type": txn, "value": new_value}
            )
        return 1

    def _item_datetime(self, item: Any) -> Optional[str]:
        audit = getattr(item, "AuditRecord", None)
        if audit is not None and getattr(audit, "DateTimeStamp", None) is not None:
            return audit.DateTimeStamp._content
        return None

    def _record_existence(
        self,
        ledger: dict[tuple, list[dict[str, Any]]],
        path_key: tuple,
        action: str,
        node: Any,
        context: dict[str, Any],
    ) -> None:
        stamp = None
        audit = getattr(node, "AuditRecord", None)
        if audit is not None and getattr(audit, "DateTimeStamp", None) is not None:
            stamp = audit.DateTimeStamp._content
        ledger.setdefault(path_key, []).append({**context, "datetime": stamp, "action": action})

    def _anomaly_if_missing(
        self, missing: bool, node_type: str, key: tuple, context: dict[str, Any]
    ) -> None:
        if missing:
            self.anomalies.append(
                f"{context['file_oid']}: {node_type} {key} carried an Update/Context "
                "transaction without a surviving prior Insert"
            )

    # ------------------------------------------------------------- evaluation
    def _latest_entry(
        self, entries: list[dict[str, Any]], as_of: Optional[datetime]
    ) -> Optional[dict[str, Any]]:
        best: Optional[dict[str, Any]] = None
        for entry in entries:
            stamp = _parse_dt(entry["datetime"])
            if as_of is not None and stamp is not None and stamp > as_of:
                continue
            if best is None or self._entry_order(entry, best) >= 0:
                best = entry
        return best

    @staticmethod
    def _entry_order(entry: dict[str, Any], other: dict[str, Any]) -> int:
        left = _parse_dt(entry["datetime"]) or datetime.min
        right = _parse_dt(other["datetime"]) or datetime.min
        if left == right:
            return 0
        return 1 if left > right else -1

    def _controller_values(
        self, subject_key: str, event_key: tuple, as_of: Optional[datetime]
    ) -> dict[str, str]:
        """All item values visible inside one visit occurrence at *as_of*."""
        values: dict[str, str] = {}
        prefix_base = (subject_key, *event_key)
        for path_key, entries in self.item_value_ledger.items():
            if tuple(path_key[:3]) != prefix_base:
                continue
            best = self._latest_entry(entries, as_of)
            if best is not None and best["value"] is not None:
                values[path_key[-1]] = best["value"]
        return values

    def _item_entries(
        self, subject_key: str, event_key: tuple, item_oid: str
    ) -> list[tuple[tuple, list[dict[str, Any]]]]:
        """All value-ledger entries for one item anywhere inside a visit occurrence."""
        prefix_base = (subject_key, *event_key)
        return [
            (path_key, entries)
            for path_key, entries in self.item_value_ledger.items()
            if tuple(path_key[:3]) == prefix_base and path_key[-1] == item_oid
        ]

    def _item_action_entries(
        self, subject_key: str, event_key: tuple, item_oid: str
    ) -> list[dict[str, Any]]:
        prefix_base = (subject_key, *event_key)
        actions: list[dict[str, Any]] = []
        for path_key, records in self.item_action_ledger.items():
            if tuple(path_key[:3]) == prefix_base and path_key[-1] == item_oid:
                actions.extend(records)
        return actions

    def _condition_text(self, condition_oid: Optional[str]) -> Optional[str]:
        if not condition_oid:
            return None
        condition = self.metadata.get("conditions", {}).get(condition_oid)
        if condition is None:
            return None
        expressions = _children(condition, "FormalExpression")
        if not expressions:
            return None
        expression = expressions[0]
        return f"{expression.Context}: {expression._content}"

    def _condition_expression(self, condition_oid: Optional[str]) -> Optional[str]:
        if not condition_oid:
            return None
        condition = self.metadata.get("conditions", {}).get(condition_oid)
        expressions = _children(condition, "FormalExpression") if condition else []
        return expressions[0]._content if expressions else None

    def _condition_controllers(self, condition_oid: Optional[str]) -> list[str]:
        expression = self._condition_expression(condition_oid)
        if not expression:
            return []
        controllers = []
        for part in expression.replace(" or ", " and ").split(" and "):
            match = _COMPARISON_RE.match(part)
            if match:
                controllers.append(match.group(1))
        return controllers

    def _resolve_status(
        self, condition_oid: Optional[str], values: dict[str, str]
    ) -> tuple[DisplayStatus, Optional[bool], Optional[str]]:
        if not condition_oid:
            return DisplayStatus.DISPLAYABLE, None, None
        expression = self._condition_expression(condition_oid)
        if expression is None:
            return DisplayStatus.UNPROVABLE, None, None
        result = evaluate_condition(expression, values)
        if result is None:
            return DisplayStatus.UNPROVABLE, None, expression
        # CollectionExceptionConditionOID: true means the target is skipped.
        return (DisplayStatus.HIDDEN if result else DisplayStatus.DISPLAYABLE), result, expression

    def _occurrence_reference_time(
        self, subject_key: str, event_key: tuple, form_key: tuple
    ) -> tuple[Optional[datetime], Optional[str], Optional[str]]:
        """Signing/closing instant that fixes the as-entered point of view."""
        stamps: list[tuple[datetime, str, str]] = []
        subject_state = self.state.get(subject_key)
        event_state = subject_state.events.get(event_key) if subject_state else None
        form_state = event_state.forms.get(form_key) if event_state else None
        candidate_records: list[dict[str, Any]] = []
        if form_state is not None:
            candidate_records.extend(form_state.audit)
        if event_state is not None:
            candidate_records.extend(event_state.audit)
        for record in candidate_records:
            stamp = _parse_dt(record.get("datetime"))
            if stamp is not None:
                stamps.append(
                    (
                        stamp,
                        record.get("datetime"),
                        record.get("file_oid") or record.get("audit_id") or "",
                    )
                )
        # Signatures/audit on the current node state carry their publishing
        # file oid; fall back first to item-level activity in the occurrence,
        # then to the form existence ledger when no node action exists.
        if not stamps:
            for path_key, records in self.item_action_ledger.items():
                if tuple(path_key[:3]) != (subject_key, *event_key):
                    continue
                for record in records:
                    stamp = _parse_dt(record.get("datetime"))
                    if stamp is not None:
                        stamps.append(
                            (
                                stamp,
                                record.get("datetime"),
                                record.get("file_oid") or record.get("audit_id") or "",
                            )
                        )
        if not stamps:
            for entry in self.form_existence.get(
                (subject_key, *event_key, *form_key), []
            ):
                stamp = _parse_dt(entry["datetime"])
                if stamp is not None:
                    stamps.append((stamp, entry["datetime"], entry["file_oid"]))
        if not stamps:
            return None, None, None
        stamps.sort(key=lambda item: item[0])
        return stamps[-1]

    def _form_ever_present(
        self, subject_key: str, event_key: tuple, form_key: tuple
    ) -> bool:
        return bool(
            self.form_existence.get((subject_key, *event_key, *form_key))
        )

    def _form_currently_present(
        self, subject_key: str, event_key: tuple, form_key: tuple
    ) -> bool:
        subject_state = self.state.get(subject_key)
        event_state = subject_state.events.get(event_key) if subject_state else None
        return event_state is not None and form_key in event_state.forms

    def _definition_evidence(
        self,
        condition_oid: Optional[str],
        expression: Optional[str],
        as_entered_result: Optional[bool],
        current_result: Optional[bool],
    ) -> Evidence:
        condition = self.metadata.get("conditions", {}).get(condition_oid)
        name = getattr(condition, "Name", None) if condition else None
        detail = (
            f"Definition {condition_oid} ({name}) FormalExpression \"{expression}\"; "
            f"as-entered evaluated to {as_entered_result}, "
            f"current-preview evaluated to {current_result}; "
            "true means the target is skipped (CollectionExceptionConditionOID)"
        )
        return Evidence(kind="definition", detail=detail, ref=condition_oid)

    def audit(self) -> Reconstruction:
        """Run replay and produce findings, unprovable rows and published states."""
        self.replay()
        reconstruction = Reconstruction(
            published_states=list(self.published_states),
            anomalies=list(self.anomalies),
        )
        occurrences = self._occurrence_keys()
        for subject_key, event_key in occurrences:
            event_def = self.metadata.get("events", {}).get(event_key[0])
            governed_forms = self._governed_form_refs(event_def)
            actual_form_keys = self._actual_form_keys(subject_key, event_key)
            actual_oids = {form_key[0] for form_key in actual_form_keys}
            # One finding per form instance that actually exists (now or in the
            # past); the metadata condition is keyed by FormOID alone.
            for form_key in sorted(actual_form_keys, key=lambda item: (item[0], item[1] or "")):
                condition_oid = governed_forms.get((form_key[0], None))
                reconstruction.findings.append(
                    self._build_form_finding(
                        subject_key, event_key, form_key, condition_oid
                    )
                )
                reconstruction.findings.extend(
                    self._build_item_findings(subject_key, event_key, form_key)
                )
            # A governed form that was never instantiated in this visit is a
            # display candidate only; it cannot be shown to have existed.
            for form_key, condition_oid in sorted(governed_forms.items()):
                if form_key[0] in actual_oids:
                    continue
                reconstruction.findings.append(
                    self._build_form_finding(
                        subject_key, event_key, form_key, condition_oid
                    )
                )
        reconstruction.unprovable_rows = self._build_unprovable_rows(reconstruction.findings)
        return reconstruction

    def _occurrence_keys(self) -> list[tuple[str, tuple[str, Optional[str]]]]:
        keys = {
            (subject_key, event_key)
            for subject_key, subject_state in self.state.items()
            for event_key in subject_state.events
        }
        for path_key in self.event_existence:
            keys.add((path_key[0], (path_key[1], path_key[2])))
        return sorted(keys, key=lambda item: (item[0], item[1][0], item[1][1] or ""))

    def _governed_form_refs(self, event_def: Any) -> dict[tuple[str, Optional[str]], Optional[str]]:
        refs: dict[tuple[str, Optional[str]], Optional[str]] = {}
        for form_ref in _children(event_def, "FormRef") if event_def else []:
            refs[(form_ref.FormOID, None)] = getattr(
                form_ref, "CollectionExceptionConditionOID", None
            )
        return refs

    def _actual_form_keys(
        self, subject_key: str, event_key: tuple
    ) -> dict[tuple[str, Optional[str]], Optional[str]]:
        subject_state = self.state.get(subject_key)
        event_state = subject_state.events.get(event_key) if subject_state else None
        keys: dict[tuple[str, Optional[str]], Optional[str]] = {}
        if event_state is not None:
            for form_key in event_state.forms:
                keys[form_key] = None
        for path_key in self.form_existence:
            if (subject_key, *event_key) == tuple(path_key[:3]):
                keys[(path_key[3], path_key[4])] = None
        return keys

    def _build_form_finding(
        self,
        subject_key: str,
        event_key: tuple,
        form_key: tuple,
        condition_oid: Optional[str],
    ) -> AuditFinding:
        finding = AuditFinding(
            subject_key=subject_key,
            study_event_oid=event_key[0],
            study_event_repeat_key=event_key[1],
            scope="Form",
            form_oid=form_key[0],
            form_repeat_key=form_key[1],
            condition_oid=condition_oid,
            condition_expression=self._condition_text(condition_oid),
            controller_item_oid=", ".join(self._condition_controllers(condition_oid)) or None,
            form_ever_present=self._form_ever_present(subject_key, event_key, form_key),
            form_currently_present=self._form_currently_present(
                subject_key, event_key, form_key
            ),
        )
        self._populate_judgment(finding, subject_key, event_key, form_key, condition_oid)
        return finding

    def _build_item_findings(
        self, subject_key: str, event_key: tuple, form_key: tuple
    ) -> list[AuditFinding]:
        form_def = self.metadata.get("forms", {}).get(form_key[0])
        findings: list[AuditFinding] = []
        if form_def is None:
            return findings
        for group_ref in _children(form_def, "ItemGroupRef"):
            group_def = self.metadata.get("groups", {}).get(group_ref.ItemGroupOID)
            for item_ref in _children(group_def, "ItemRef") if group_def else []:
                condition_oid = getattr(item_ref, "CollectionExceptionConditionOID", None)
                if not condition_oid:
                    continue
                finding = AuditFinding(
                    subject_key=subject_key,
                    study_event_oid=event_key[0],
                    study_event_repeat_key=event_key[1],
                    scope="Item",
                    form_oid=form_key[0],
                    form_repeat_key=form_key[1],
                    item_group_oid=group_ref.ItemGroupOID,
                    item_oid=item_ref.ItemOID,
                    condition_oid=condition_oid,
                    condition_expression=self._condition_text(condition_oid),
                    controller_item_oid=", ".join(
                        self._condition_controllers(condition_oid)
                    ) or None,
                    form_ever_present=self._form_ever_present(subject_key, event_key, form_key),
                    form_currently_present=self._form_currently_present(
                        subject_key, event_key, form_key
                    ),
                )
                self._populate_judgment(finding, subject_key, event_key, form_key, condition_oid)
                findings.append(finding)
        return findings

    def _populate_judgment(
        self,
        finding: AuditFinding,
        subject_key: str,
        event_key: tuple,
        form_key: tuple,
        condition_oid: Optional[str],
    ) -> None:
        controllers = self._condition_controllers(condition_oid)
        # Current preview: values after the whole chain has been replayed.
        current_values = self._controller_values(subject_key, event_key, None)
        current_status, current_result, current_expr = self._resolve_status(
            condition_oid, current_values
        )
        # As entered: values at the form/event signing or closing instant.
        ref_dt, ref_stamp, ref_file = self._occurrence_reference_time(
            subject_key, event_key, form_key
        )
        as_entered_values = self._controller_values(subject_key, event_key, ref_dt)
        as_entered_status, as_entered_result, _ = self._resolve_status(
            condition_oid, as_entered_values
        )
        if finding.form_ever_present is False and ref_dt is None:
            # No FormData node and no signing/closing instant: nothing in the
            # records can prove the form was ever displayed.
            as_entered_status = DisplayStatus.UNPROVABLE
            as_entered_result = None
        if finding.scope == "Item" and finding.form_currently_present is False:
            # A field cannot be on screen when its form itself is gone.
            current_status = DisplayStatus.HIDDEN
        finding.current_status = current_status
        finding.as_entered_status = as_entered_status
        finding.as_entered_evaluated_at = ref_stamp
        finding.as_entered_reference_file = ref_file
        if controllers:
            finding.controller_item_oid = ", ".join(controllers)
            finding.as_entered_controller_value = ", ".join(
                f"{oid}={as_entered_values.get(oid)!r}" for oid in controllers
            )
            finding.current_controller_value = ", ".join(
                f"{oid}={current_values.get(oid)!r}" for oid in controllers
            )
        if condition_oid:
            finding.evidence.append(
                self._definition_evidence(
                    condition_oid, current_expr, as_entered_result, current_result
                )
            )
        else:
            finding.evidence.append(
                Evidence(
                    kind="definition",
                    detail="No CollectionExceptionConditionOID on the metadata reference; "
                    "the target is collectible whenever its visit occurrence exists.",
                )
            )
        for controller in controllers:
            for _, entries in self._item_entries(subject_key, event_key, controller):
                for entry in entries:
                    finding.evidence.append(
                        Evidence(
                            kind="action",
                            timestamp=entry["datetime"],
                            ref=entry["file_oid"],
                            detail=(
                                f"ItemData {controller} {entry['action']}: "
                                f"{entry.get('old_value')!r} -> {entry['value']!r}"
                            ),
                        )
                    )
            for record in self._item_action_entries(subject_key, event_key, controller):
                finding.evidence.append(
                    Evidence(
                        kind="action",
                        timestamp=record["datetime"],
                        ref=record.get("audit_id") or record["file_oid"],
                        detail=(
                            f"AuditRecord EditPoint={record.get('edit_point')} "
                            f"ReasonForChange={record.get('reason')!r} "
                            f"TransactionType={record.get('transaction_type')}"
                        ),
                    )
                )
        if finding.scope == "Item" and finding.item_oid:
            # The governed field's own value history shows post-close backfills.
            for _, entries in self._item_entries(
                subject_key, event_key, finding.item_oid
            ):
                for entry in entries:
                    finding.evidence.append(
                        Evidence(
                            kind="action",
                            timestamp=entry["datetime"],
                            ref=entry["file_oid"],
                            detail=(
                                f"Target ItemData {finding.item_oid} {entry['action']}: "
                                f"{entry.get('old_value')!r} -> {entry['value']!r}"
                            ),
                        )
                    )
        for record in self._occurrence_actions(subject_key, event_key):
            finding.evidence.append(
                Evidence(
                    kind="action",
                    timestamp=record.get("datetime"),
                    ref=record.get("file_oid"),
                    detail=(
                        f"StudyEventData action EditPoint={record.get('edit_point')} "
                        f"audit_id={record.get('audit_id')} "
                        f"signature_oid={record.get('signature_oid')}"
                    ),
                )
            )
        for entry in self.form_existence.get((subject_key, *event_key, *form_key), []):
            finding.evidence.append(
                Evidence(
                    kind="action",
                    timestamp=entry["datetime"],
                    ref=entry["file_oid"],
                    detail=f"FormData existence {entry['action']}",
                )
            )
        for state in self.published_states:
            values_at_publication = self._controller_values(
                subject_key, event_key, _parse_dt(state.creation_datetime)
            )
            status, result, _ = self._resolve_status(condition_oid, values_at_publication)
            finding.evidence.append(
                Evidence(
                    kind="publication",
                    timestamp=state.creation_datetime,
                    ref=state.file_oid,
                    detail=f"Published state {state.file_oid} condition result={result} "
                    f"status={status.value}",
                )
            )

    def _occurrence_actions(self, subject_key: str, event_key: tuple) -> list[dict[str, Any]]:
        """Event-level audit and signature actions that opened or closed a visit."""
        subject_state = self.state.get(subject_key)
        event_state = subject_state.events.get(event_key) if subject_state else None
        if event_state is None:
            return []
        return list(event_state.audit)

    def _build_unprovable_rows(self, findings: list[AuditFinding]) -> list[UnprovableRow]:
        rows: list[UnprovableRow] = []
        for finding in findings:
            if finding.scope != "Form":
                continue
            if finding.form_ever_present:
                continue
            if not finding.condition_oid:
                # The unprovable ledger is about conditionally opened forms;
                # an ungoverned form's absence is not a skip-logic question.
                continue
            reason = (
                "No FormData node exists in any replayed ODM record for this visit "
                "occurrence; the current condition could open the form but the display "
                "cannot be proven historically and no form may be materialized."
            )
            row = UnprovableRow(
                subject_key=finding.subject_key,
                study_event_oid=finding.study_event_oid,
                study_event_repeat_key=finding.study_event_repeat_key,
                form_oid=finding.form_oid,
                form_repeat_key=finding.form_repeat_key,
                condition_oid=finding.condition_oid,
                condition_expression=finding.condition_expression,
                reason=reason,
                evidence=[
                    evidence
                    for evidence in finding.evidence
                    if evidence.kind in ("definition", "publication")
                ],
            )
            for state in self.published_states:
                values = self._controller_values(
                    finding.subject_key,
                    (finding.study_event_oid, finding.study_event_repeat_key),
                    _parse_dt(state.creation_datetime),
                )
                status, result, _ = self._resolve_status(finding.condition_oid, values)
                row.published_state_results.append(
                    {
                        "file_oid": state.file_oid,
                        "creation_datetime": state.creation_datetime,
                        "condition_result": result,
                        "status": status.value,
                    }
                )
            rows.append(row)
        return rows

# SPDX-License-Identifier: MIT

"""Verified rejection counter-examples (the audit sheet) for Drain3 clusters.

A rejection example is a raw log line that has been manually verified as a
*bad* member of a designated published group (a normal-template cluster).
Rejection examples are hard constraints only:

* they are never fed back into training and never create or widen a cluster;
* they do not contribute to cluster sizes ("heat") or candidate counts;
* when a training row would widen a candidate template so that one of the
  cluster's rejection originals becomes fully covered by the widened template,
  that candidate update is rejected and the miner continues with the next
  ranked candidate.

The module also defines the structured per-candidate training report used by
``TemplateMiner.add_log_message`` so that every old candidate can be classified
as ``not_similar``, ``rejection_blocked`` or ``accepted`` (with the template
change flag telling whether new content was actually learned).
"""

import json
import os
from typing import Any, Dict, List, Mapping, NamedTuple, Optional, Sequence, Tuple, Union


# Decision codes for a single candidate during rejection-aware training.
DECISION_ACCEPTED = "accepted"
DECISION_NOT_SIMILAR = "not_similar"
DECISION_REJECTION_BLOCKED = "rejection_blocked"

# Backwards/alias codes that some callers may prefer.
DECISION_MATCHED = DECISION_ACCEPTED
DECISION_DISSIMILAR = DECISION_NOT_SIMILAR
DECISION_BLOCKED = DECISION_REJECTION_BLOCKED

# Change types reported by the Drain engine.
CHANGE_CREATED = "cluster_created"
CHANGE_TEMPLATE_CHANGED = "cluster_template_changed"
CHANGE_NONE = "none"

DECISION_LABELS_ZH: Dict[str, str] = {
    DECISION_ACCEPTED: "已选中并训练",
    DECISION_NOT_SIMILAR: "不相似（未达原阈值）",
    DECISION_REJECTION_BLOCKED: "被拒收证据拦下",
}


class CandidateReport(NamedTuple):
    """Decision for one ranked candidate cluster while training one row."""

    cluster_id: int
    rank: int
    similarity: float
    param_count: int
    threshold: float
    threshold_met: bool
    decision: str
    change_type: Optional[str]
    template_before: Tuple[str, ...]
    template_after: Tuple[str, ...]
    proposed_template: str
    blocking_examples: Tuple[str, ...]
    reason: str

    def to_dict(self) -> Dict[str, Any]:
        learned = self.change_type == CHANGE_TEMPLATE_CHANGED
        return {
            "cluster_id": self.cluster_id,
            "rank": self.rank,
            "similarity": self.similarity,
            "param_count": self.param_count,
            "threshold": self.threshold,
            "threshold_met": self.threshold_met,
            "decision": self.decision,
            "status": self.decision,
            "state": self.decision,
            "decision_label": DECISION_LABELS_ZH.get(self.decision, self.decision),
            "change_type": self.change_type,
            "learned_new_content": learned,
            "template_before": " ".join(self.template_before),
            "template_after": " ".join(self.template_after),
            "template_mined": " ".join(self.template_after) if self.template_after else self.proposed_template,
            "proposed_template": self.proposed_template,
            "blocking_rejection_examples": list(self.blocking_examples),
            "blocked_rejection_examples": list(self.blocking_examples),
            "rejection_examples": list(self.blocking_examples),
            "reason": self.reason,
        }


class TrainingReport(NamedTuple):
    """Full rejection-aware training outcome for one incoming log row."""

    cluster: Any
    change_type: str
    cluster_id: int
    cluster_size: int
    template_mined: str
    cluster_count: int
    created: bool
    selected_cluster_id: Optional[int]
    candidates: Tuple[CandidateReport, ...]
    blocking_examples: Tuple[str, ...]
    blocked_candidate_ids: Tuple[int, ...]
    rejection_guard_active: bool
    tokens: Tuple[str, ...]

    def candidate(self, cluster_id: int) -> Optional[CandidateReport]:
        for candidate in self.candidates:
            if candidate.cluster_id == cluster_id:
                return candidate
        return None

    def to_dict(self) -> Dict[str, Any]:
        candidate_dicts = [candidate.to_dict() for candidate in self.candidates]
        rejection_blocks: List[Dict[str, Any]] = []
        for candidate in self.candidates:
            if candidate.decision != DECISION_REJECTION_BLOCKED:
                continue
            for example in candidate.blocking_examples:
                rejection_blocks.append({
                    "cluster_id": candidate.cluster_id,
                    "candidate_rank": candidate.rank,
                    "rejection_example": example,
                    "blocking_rejection_example": example,
                    "proposed_template": candidate.proposed_template,
                    "reason": candidate.reason,
                })

        if self.change_type == CHANGE_CREATED:
            outcome = CHANGE_CREATED
        elif self.change_type == CHANGE_TEMPLATE_CHANGED:
            outcome = CHANGE_TEMPLATE_CHANGED
        else:
            outcome = CHANGE_NONE

        return {
            "outcome": outcome,
            "change_type": self.change_type,
            "cluster_id": self.cluster_id,
            "cluster_size": self.cluster_size,
            "template_mined": self.template_mined,
            "cluster_count": self.cluster_count,
            "created": self.created,
            "selected_cluster_id": self.selected_cluster_id,
            "candidates": candidate_dicts,
            "candidate_reports": candidate_dicts,
            "candidate_decisions": candidate_dicts,
            "candidate_summary": [
                {
                    "cluster_id": c.cluster_id,
                    "decision": c.decision,
                    "similarity": c.similarity,
                    "threshold_met": c.threshold_met,
                    "learned_new_content": c.change_type == CHANGE_TEMPLATE_CHANGED,
                    "blocking_rejection_examples": list(c.blocking_examples),
                }
                for c in self.candidates
            ],
            "rejection_blocks": rejection_blocks,
            "blocking_rejection_examples": list(self.blocking_examples),
            "blocked_rejection_examples": list(self.blocking_examples),
            "blocked_candidate_ids": list(self.blocked_candidate_ids),
            "rejection_guard_active": self.rejection_guard_active,
            "tokens": list(self.tokens),
        }


class RejectionSheet:
    """Mapping of designated cluster ids to their verified rejection originals.

    The sheet is the in-memory representation of the "稽核单" (audit sheet).
    It is purely declarative evidence; registering examples never trains
    anything and never changes cluster sizes.
    """

    def __init__(self, entries: Optional[Mapping[Any, Sequence[str]]] = None) -> None:
        self._examples: Dict[int, List[str]] = {}
        if entries is not None:
            for cluster_id, examples in entries.items():
                self.add_many(cluster_id, examples)

    def add(self, cluster_id: Any, message: str) -> "RejectionSheet":
        cid = int(cluster_id)
        text = str(message)
        bucket = self._examples.setdefault(cid, [])
        if text not in bucket:
            bucket.append(text)
        return self

    def add_many(self, cluster_id: Any, messages: Sequence[str]) -> "RejectionSheet":
        cid = int(cluster_id)
        # Materialize the bucket even when empty so that an explicit "this group
        # has no rejection restrictions" entry is preserved by the sheet.
        self._examples.setdefault(cid, [])
        for message in messages:
            self.add(cid, message)
        return self

    def examples_for(self, cluster_id: Any) -> Tuple[str, ...]:
        return tuple(self._examples.get(int(cluster_id), ()))

    def mapping(self) -> Dict[int, Tuple[str, ...]]:
        return {cid: tuple(messages) for cid, messages in self._examples.items()}

    def cluster_ids(self) -> Tuple[int, ...]:
        return tuple(sorted(self._examples))

    def merge(self, other: "RejectionSheet") -> "RejectionSheet":
        for cid, messages in other.mapping().items():
            self.add_many(cid, messages)
        return self

    def __contains__(self, cluster_id: Any) -> bool:
        return int(cluster_id) in self._examples

    def __len__(self) -> int:
        return sum(len(messages) for messages in self._examples.values())

    def __iter__(self):
        return iter(self.mapping().items())

    def to_dict(self) -> Dict[str, List[str]]:
        return {str(cid): list(messages) for cid, messages in self._examples.items()}

    def to_json(self, indent: Optional[int] = 2, ensure_ascii: bool = False) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=ensure_ascii, indent=indent)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "RejectionSheet":
        sheet = cls()
        if not isinstance(data, Mapping):
            raise TypeError(f"RejectionSheet data must be a mapping, got {type(data)!r}")

        # Rich audit sheet: {"clusters": [{"cluster_id": 1,
        #   "template": "...", "size": 1,
        #   "rejection_examples": ["..."]}, ...]}
        clusters = data.get("clusters")
        if isinstance(clusters, Sequence) and not isinstance(clusters, (str, bytes)):
            for spec in clusters:
                if not isinstance(spec, Mapping):
                    continue
                cid = spec.get("cluster_id", spec.get("id", spec.get("cluster", None)))
                if cid is None:
                    continue
                messages = (spec.get("rejection_examples")
                            or spec.get("rejected_examples")
                            or spec.get("rejection_messages")
                            or spec.get("rejections")
                            or spec.get("counter_examples")
                            or [])
                sheet.add_many(cid, messages)

        # Wrapped mappings: {"rejection_examples": {1: [...]}} /
        # {"rejections": {...}} / {"audit_sheet": {...}}
        for wrapper_key in ("rejection_examples", "rejections", "rejected",
                            "counter_examples", "audit_sheet", "sheet"):
            wrapped = data.get(wrapper_key)
            if isinstance(wrapped, Mapping):
                _add_plain_mapping(sheet, wrapped)

        # Plain {cluster_id: [messages]} mapping (keys may be ints/strings).
        _add_plain_mapping(sheet, data, skip_keys={"clusters", "rejection_examples",
                                                   "rejections", "rejected",
                                                   "counter_examples", "audit_sheet",
                                                   "sheet"})
        return sheet

    @classmethod
    def from_json(cls, text: str) -> "RejectionSheet":
        return cls.from_dict(json.loads(text))

    @classmethod
    def load(cls, path: str) -> "RejectionSheet":
        with open(path, "r", encoding="utf-8") as handle:
            return cls.from_dict(json.load(handle))

    def save(self, path: str) -> None:
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(self.to_dict(), handle, ensure_ascii=False, indent=2)


def _add_plain_mapping(sheet: RejectionSheet, data: Mapping[Any, Any],
                       skip_keys: Optional[set] = None) -> None:
    skip = skip_keys or set()
    for key, value in data.items():
        if key in skip:
            continue
        if isinstance(value, Mapping):
            # e.g. {"1": {"rejection_examples": [...]}}
            messages = value.get("rejection_examples") or value.get("rejections") or []
            try:
                sheet.add_many(int(key), messages)
            except (TypeError, ValueError):
                continue
        elif isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
            try:
                sheet.add_many(int(key), value)
            except (TypeError, ValueError):
                continue


def coerce_rejection_sheet(sheet: Union[RejectionSheet, Mapping[str, Any], str, None]
                           ) -> RejectionSheet:
    """Normalize any supported audit-sheet input into a ``RejectionSheet``.

    Accepts a ``RejectionSheet``, a plain ``{cluster_id: [raw messages]}``
    mapping, a rich audit-sheet mapping, a JSON string, or a path to a JSON
    file. ``None`` yields an empty sheet.
    """
    if sheet is None:
        return RejectionSheet()
    if isinstance(sheet, RejectionSheet):
        return sheet
    if isinstance(sheet, Mapping):
        return RejectionSheet.from_dict(sheet)
    if isinstance(sheet, str):
        if os.path.isfile(sheet):
            return RejectionSheet.load(sheet)
        stripped = sheet.strip()
        if stripped.startswith("{") or stripped.startswith("["):
            return RejectionSheet.from_json(stripped)
        raise FileNotFoundError(
            f"Audit/rejection sheet path does not exist and the string is not JSON: {sheet!r}")
    raise TypeError(f"Unsupported rejection sheet input type: {type(sheet)!r}")


def extract_audit_cluster_specs(data: Any) -> List[Dict[str, Any]]:
    """Extract ready-made cluster specs from a rich audit sheet payload.

    Each returned spec is a plain dict with at least ``cluster_id`` and may
    contain ``template``, ``size``/``count``/``heat`` and rejection lists.
    Returns an empty list for plain rejection mappings.
    """
    if isinstance(data, RejectionSheet):
        return [{"cluster_id": cid, "rejection_examples": list(msgs)}
                for cid, msgs in data.mapping().items()]
    if isinstance(data, str):
        if os.path.isfile(data):
            with open(data, "r", encoding="utf-8") as handle:
                data = json.load(handle)
        else:
            data = json.loads(data)
    if not isinstance(data, Mapping):
        return []
    clusters = data.get("clusters")
    if not isinstance(clusters, Sequence) or isinstance(clusters, (str, bytes)):
        return []
    specs: List[Dict[str, Any]] = []
    for spec in clusters:
        if isinstance(spec, Mapping):
            specs.append(dict(spec))
    return specs

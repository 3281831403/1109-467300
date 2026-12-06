"""
Selection tracing (选集留痕) for TinyDB.

This module adds an auditable layer on top of TinyDB's query engine.  While
:meth:`tinydb.table.Table.search` only returns the matching documents and uses
an order-insensitive query cache, the tracing facilities here record *how* a
logical query was checked against every original row:

- atomic field conditions are evaluated in the order the writing was written;
- conditions never reached because of ``and``/``or`` short-circuiting are
  recorded as skipped instead of being read;
- the first error (for example ``None > 0`` on an explicitly null field) is
  reported together with the exact original row and condition where the scan
  truly stopped;
- a :class:`TableContract` fingerprints the exact table material and row order
  a selection was produced from;
- selections are shared between different query writings only when the same
  contract proves that both the hit set and the first error are identical;
  every writing keeps its own verification trail;
- :class:`CorrectionReceipt` applies several original-row/field/new-value
  changes as one confirmed whole-sheet version, keyed by original row id rather
  than the paper order of the receipt;
- traces and receipts can be persisted (for example in a TinyDB table) so an
  old receipt can be reopened together with its old selection and the
  conditions actually traversed at the time.

The scenario encoded by ``GSB1109-PERSONAL-62802`` exercises every rule:

>>> from tinydb import TinyDB, Query
>>> from tinydb.storages import MemoryStorage
>>> db = TinyDB(storage=MemoryStorage)
>>> table = db.table('warehouse')
>>> table.insert_multiple([
...     {'doc_id': 8, 'approved': True, 'quantity': 0},
... ])
>>> # Traced ordered writings are built from explicit predicates:
>>> from tinydb.trace import Writing, Predicate, OR
>>> approval_first = Writing('approval_first', OR(
...     Predicate('approved', 'truthy', label='approved'),
...     Predicate('quantity', '>', 0, label='quantity_gt_0'),
... ))
>>> trace = table.trace_search(approval_first, receipt_id='R1')
>>> trace.selection
[8]
>>> trace.status
'completed'
"""

from __future__ import annotations

import hashlib
import json
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import (
    Any,
    Dict,
    Iterable,
    List,
    Mapping,
    Optional,
    Sequence,
    Tuple,
    Union,
)

from .queries import QueryInstance, _trace_recorder

__all__ = (
    "ErrorInfo",
    "TraceStep",
    "SkippedStep",
    "DocumentTrace",
    "FirstError",
    "TableContract",
    "SelectionTrace",
    "SelectionRecord",
    "SelectionShare",
    "Predicate",
    "OrderedOr",
    "OrderedAnd",
    "Writing",
    "OR",
    "AND",
    "ReceiptChange",
    "CorrectionReceipt",
    "AppliedChange",
    "ReceiptApplication",
    "ReceiptValidationError",
    "MissingOriginalRow",
    "NullNotAllowed",
    "apply_receipt",
    "SelectionLedger",
    "TraceStore",
    "TinyDBTraceStore",
    "SelectionTracer",
    "AuditWarehouse",
    "trace_search",
    "traced_search",
)

MISSING = object()


# ---------------------------------------------------------------------------
# JSON helpers
# ---------------------------------------------------------------------------


def json_safe(value: Any) -> Any:
    """Convert TinyDB/query values into JSON-serializable plain data."""
    if isinstance(value, Mapping):
        return {str(key): json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_safe(item) for item in value]
    if isinstance(value, (set, frozenset)):
        return [json_safe(item) for item in sorted(value, key=repr)]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return repr(value)


def _json_default(value: Any) -> Any:
    return json_safe(value)


def _hash_to_json(hashval: Any) -> Any:
    """Make a QueryInstance ``_hash`` descriptor JSON-safe."""
    if isinstance(hashval, tuple):
        return [_hash_to_json(item) for item in hashval]
    if isinstance(hashval, frozenset):
        return {"__frozenset__": [_hash_to_json(item) for item in hashval]}
    if callable(hashval):
        return "<callable:{}>".format(getattr(hashval, "__name__", "?"))
    return json_safe(hashval)


# ---------------------------------------------------------------------------
# Trace data model
# ---------------------------------------------------------------------------


@dataclass
class ErrorInfo:
    """An error raised while evaluating one atomic condition."""

    type: str
    message: str

    @classmethod
    def from_exc(cls, exc: BaseException) -> "ErrorInfo":
        return cls(type=type(exc).__name__, message=str(exc))

    def key(self) -> Tuple[str, str]:
        return (self.type, self.message)

    def to_dict(self) -> Dict[str, Any]:
        return {"type": self.type, "message": self.message}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ErrorInfo":
        return cls(type=data["type"], message=data.get("message", ""))


@dataclass
class TraceStep:
    """One atomic field condition that was actually evaluated."""

    seq: int
    doc_id: int
    field: List[str]
    operator: str
    rhs: Any = None
    actual: Any = None
    present: bool = True
    result: Optional[bool] = None
    label: Optional[str] = None
    error: Optional[ErrorInfo] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "seq": self.seq,
            "doc_id": self.doc_id,
            "field": list(self.field),
            "operator": self.operator,
            "rhs": json_safe(self.rhs),
            "actual": json_safe(self.actual),
            "present": self.present,
            "result": self.result,
            "label": self.label,
            "error": self.error.to_dict() if self.error else None,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "TraceStep":
        error = data.get("error")
        return cls(
            seq=int(data["seq"]),
            doc_id=int(data["doc_id"]),
            field=list(data.get("field") or []),
            operator=data["operator"],
            rhs=data.get("rhs"),
            actual=data.get("actual"),
            present=bool(data.get("present", True)),
            result=data.get("result"),
            label=data.get("label"),
            error=ErrorInfo.from_dict(error) if error else None,
        )


@dataclass
class SkippedStep:
    """An atomic condition that was not read because of short-circuiting."""

    field: List[str]
    operator: str
    rhs: Any = None
    label: Optional[str] = None
    reason: str = "short_circuit"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "field": list(self.field),
            "operator": self.operator,
            "rhs": json_safe(self.rhs),
            "label": self.label,
            "reason": self.reason,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "SkippedStep":
        return cls(
            field=list(data.get("field") or []),
            operator=data["operator"],
            rhs=data.get("rhs"),
            label=data.get("label"),
            reason=data.get("reason", "short_circuit"),
        )


@dataclass
class DocumentTrace:
    """The complete verification passage for one original row."""

    doc_id: int
    matched: Optional[bool]
    steps: List[TraceStep] = field(default_factory=list)
    skipped: List[SkippedStep] = field(default_factory=list)
    error: Optional[ErrorInfo] = None
    stopped: bool = False

    def read_fields(self) -> List[Tuple[str, ...]]:
        """Fields actually read, in evaluation order."""
        return [tuple(step.field) for step in self.steps]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "doc_id": self.doc_id,
            "matched": self.matched,
            "stopped": self.stopped,
            "error": self.error.to_dict() if self.error else None,
            "steps": [step.to_dict() for step in self.steps],
            "skipped": [item.to_dict() for item in self.skipped],
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "DocumentTrace":
        error = data.get("error")
        return cls(
            doc_id=int(data["doc_id"]),
            matched=data.get("matched"),
            stopped=bool(data.get("stopped", False)),
            error=ErrorInfo.from_dict(error) if error else None,
            steps=[
                TraceStep.from_dict(item) for item in data.get("steps", [])
            ],
            skipped=[
                SkippedStep.from_dict(item) for item in data.get("skipped", [])
            ],
        )


@dataclass
class FirstError:
    """The first error encountered while scanning the table in true order."""

    doc_id: int
    seq: int
    field: List[str]
    operator: str
    error: ErrorInfo

    def to_dict(self) -> Dict[str, Any]:
        return {
            "doc_id": self.doc_id,
            "seq": self.seq,
            "field": list(self.field),
            "operator": self.operator,
            "error": self.error.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "FirstError":
        return cls(
            doc_id=int(data["doc_id"]),
            seq=int(data.get("seq", 0)),
            field=list(data.get("field") or []),
            operator=data.get("operator", ""),
            error=ErrorInfo.from_dict(data["error"]),
        )

    def outcome_key(self) -> Tuple[Any, ...]:
        return (
            self.doc_id,
            tuple(self.field),
            self.operator,
            self.error.type,
            self.error.message,
        )


@dataclass(frozen=True)
class TableContract:
    """
    A contract proving which table material and row order a selection refers
    to.  The fingerprint is a sha256 over the ordered original rows, so two
    traces only share a contract when they were evaluated against exactly the
    same rows, values and iteration order.
    """

    table: str
    fingerprint: str
    row_order: Tuple[int, ...]
    null_policy: str = "explicit"

    @classmethod
    def for_table(
        cls, table: Any, null_policy: str = "explicit"
    ) -> "TableContract":
        raw_table = table._read_table()
        payload = [
            {"doc_id": int(doc_id), "doc": dict(document)}
            for doc_id, document in raw_table.items()
        ]
        blob = json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            default=_json_default,
        )
        fingerprint = hashlib.sha256(blob.encode("utf-8")).hexdigest()
        row_order = tuple(int(doc_id) for doc_id in raw_table.keys())
        return cls(
            table=table.name,
            fingerprint=fingerprint,
            row_order=row_order,
            null_policy=null_policy,
        )

    def key(self) -> Tuple[str, str, str]:
        return (self.table, self.fingerprint, self.null_policy)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "table": self.table,
            "fingerprint": self.fingerprint,
            "row_order": list(self.row_order),
            "null_policy": self.null_policy,
            "key": list(self.key()),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "TableContract":
        return cls(
            table=data["table"],
            fingerprint=data["fingerprint"],
            row_order=tuple(int(item) for item in data.get("row_order", [])),
            null_policy=data.get("null_policy", "explicit"),
        )


@dataclass
class SelectionRecord:
    """A shared selection (选集) artifact."""

    selection_id: str
    contract_key: List[str]
    selection: List[int]
    first_error: Optional[Dict[str, Any]]
    canonical_trace_id: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "selection_id": self.selection_id,
            "contract_key": list(self.contract_key),
            "selection": list(self.selection),
            "first_error": self.first_error,
            "canonical_trace_id": self.canonical_trace_id,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "SelectionRecord":
        return cls(
            selection_id=data["selection_id"],
            contract_key=list(data.get("contract_key", [])),
            selection=[int(item) for item in data.get("selection", [])],
            first_error=data.get("first_error"),
            canonical_trace_id=data["canonical_trace_id"],
        )


@dataclass
class SelectionShare:
    """Decision describing whether a writing reused a shared selection."""

    shared: bool
    selection_id: str
    canonical_trace_id: str
    reason: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "shared": self.shared,
            "selection_id": self.selection_id,
            "canonical_trace_id": self.canonical_trace_id,
            "reason": self.reason,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "SelectionShare":
        return cls(
            shared=bool(data.get("shared", False)),
            selection_id=data["selection_id"],
            canonical_trace_id=data["canonical_trace_id"],
            reason=data.get("reason", ""),
        )


@dataclass
class SelectionTrace:
    """
    The complete留痕 record of one query writing against one table version.

    ``selection`` holds the matched original row ids in true table order.  For
    an erroring scan it is the prefix of hits collected before the scan
    stopped; ``status`` and ``first_error`` describe the true stopping point.
    """

    trace_id: str
    writing_id: str
    writing: Dict[str, Any]
    table: str
    contract: TableContract
    status: str
    selection: List[int]
    documents: List[DocumentTrace]
    first_error: Optional[FirstError] = None
    receipt_id: Optional[str] = None
    kind: str = "plan"
    selection_id: Optional[str] = None
    share: Optional[SelectionShare] = None

    @property
    def completed(self) -> bool:
        return self.status == "completed"

    def document(self, doc_id: int) -> Optional[DocumentTrace]:
        for document_trace in self.documents:
            if document_trace.doc_id == doc_id:
                return document_trace
        return None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "trace_id": self.trace_id,
            "writing_id": self.writing_id,
            "kind": self.kind,
            "receipt_id": self.receipt_id,
            "table": self.table,
            "contract": self.contract.to_dict(),
            "status": self.status,
            "selection": list(self.selection),
            "first_error": self.first_error.to_dict()
            if self.first_error
            else None,
            "selection_id": self.selection_id,
            "share": self.share.to_dict() if self.share else None,
            "writing": json_safe(self.writing),
            "documents": [document.to_dict() for document in self.documents],
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "SelectionTrace":
        first_error = data.get("first_error")
        share = data.get("share")
        return cls(
            trace_id=data["trace_id"],
            writing_id=data["writing_id"],
            writing=data.get("writing", {}),
            table=data["table"],
            contract=TableContract.from_dict(data["contract"]),
            status=data["status"],
            selection=[int(item) for item in data.get("selection", [])],
            documents=[
                DocumentTrace.from_dict(item)
                for item in data.get("documents", [])
            ],
            first_error=FirstError.from_dict(first_error)
            if first_error
            else None,
            receipt_id=data.get("receipt_id"),
            kind=data.get("kind", "plan"),
            selection_id=data.get("selection_id"),
            share=SelectionShare.from_dict(share) if share else None,
        )


# ---------------------------------------------------------------------------
# Ordered query-writing plan DSL
# ---------------------------------------------------------------------------


def normalize_field(
    field: Union[str, Sequence[str], Tuple[str, ...]],
) -> Tuple[str, ...]:
    if isinstance(field, str):
        return (field,)
    return tuple(field)


@dataclass(frozen=True)
class Predicate:
    """
    One atomic field condition, written in a fixed position of a writing.

    ``operator`` is one of ``truthy``, ``exists``, ``==``, ``!=``, ``<``,
    ``<=``, ``>`` or ``>=``.
    """

    field: Union[str, Sequence[str]]
    operator: str = "truthy"
    rhs: Any = None
    label: Optional[str] = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "field", normalize_field(self.field))

    @property
    def field_path(self) -> Tuple[str, ...]:
        return tuple(self.field)

    def plan_dict(self) -> Dict[str, Any]:
        return {
            "node": "predicate",
            "field": list(self.field),
            "operator": self.operator,
            "rhs": json_safe(self.rhs),
            "label": self.label,
        }


@dataclass(frozen=True)
class OrderedOr:
    """Ordered logical OR.

    Branches are checked in written order with short-circuiting.
    """

    branches: Tuple[Any, ...]

    def plan_dict(self) -> Dict[str, Any]:
        return {
            "node": "or",
            "branches": [branch.plan_dict() for branch in self.branches],
        }


@dataclass(frozen=True)
class OrderedAnd:
    """Ordered logical AND.

    Branches are checked in written order with short-circuiting.
    """

    branches: Tuple[Any, ...]

    def plan_dict(self) -> Dict[str, Any]:
        return {
            "node": "and",
            "branches": [branch.plan_dict() for branch in self.branches],
        }


def OR(*branches: Any) -> OrderedOr:
    return OrderedOr(tuple(branches))


def AND(*branches: Any) -> OrderedAnd:
    return OrderedAnd(tuple(branches))


@dataclass(frozen=True)
class Writing:
    """A query writing: an id plus an explicitly ordered logical plan."""

    writing_id: str
    root: Any
    description: str = ""

    def plan_dict(self) -> Dict[str, Any]:
        return {
            "writing_id": self.writing_id,
            "description": self.description,
            "root": self.root.plan_dict(),
        }


def iter_predicates(node: Any) -> Iterable[Predicate]:
    if isinstance(node, Predicate):
        yield node
    elif isinstance(node, (OrderedOr, OrderedAnd)):
        for branch in node.branches:
            yield from iter_predicates(branch)


# ---------------------------------------------------------------------------
# Field resolution and operator evaluation
# ---------------------------------------------------------------------------


def resolve_field(
    document: Mapping[str, Any], path: Tuple[str, ...]
) -> Tuple[bool, Any]:
    current: Any = document
    try:
        for part in path:
            current = current[part]
    except (KeyError, TypeError):
        return False, None
    return True, current


def apply_operator(operator: str, actual: Any, rhs: Any) -> Any:
    if operator == "truthy":
        return bool(actual)
    if operator == "exists":
        return True
    if operator == "==":
        return actual == rhs
    if operator == "!=":
        return actual != rhs
    if operator == "<":
        return actual < rhs
    if operator == "<=":
        return actual <= rhs
    if operator == ">":
        return actual > rhs
    if operator == ">=":
        return actual >= rhs
    raise ValueError("Unsupported traced operator: {!r}".format(operator))


def evaluate_predicate(
    predicate: Predicate,
    document: Mapping[str, Any],
    doc_id: int,
    steps: List[TraceStep],
) -> bool:
    present, actual = resolve_field(document, predicate.field_path)
    step = TraceStep(
        seq=len(steps),
        doc_id=doc_id,
        field=list(predicate.field_path),
        operator=predicate.operator,
        rhs=predicate.rhs,
        actual=actual if present else None,
        present=present,
        label=predicate.label,
    )
    steps.append(step)

    # Mirror TinyDB's path runner: an unresolvable path makes the atomic
    # condition false without invoking the comparison (so a missing field
    # never raises).  An explicit null is present and reaches the operator.
    if not present:
        step.result = False
        return False

    try:
        result = apply_operator(predicate.operator, actual, predicate.rhs)
    except Exception as exc:
        step.error = ErrorInfo.from_exc(exc)
        raise

    step.result = bool(result)
    return bool(result)


def mark_skipped(
    branches: Sequence[Any],
    skipped: List[SkippedStep],
    reason: str,
) -> None:
    for branch in branches:
        for predicate in iter_predicates(branch):
            skipped.append(
                SkippedStep(
                    field=list(predicate.field_path),
                    operator=predicate.operator,
                    rhs=predicate.rhs,
                    label=predicate.label,
                    reason=reason,
                )
            )


def evaluate_plan_node(
    node: Any,
    document: Mapping[str, Any],
    doc_id: int,
    steps: List[TraceStep],
    skipped: List[SkippedStep],
) -> bool:
    if isinstance(node, Predicate):
        return evaluate_predicate(node, document, doc_id, steps)

    if isinstance(node, OrderedOr):
        for index, branch in enumerate(node.branches):
            outcome = evaluate_plan_node(
                branch, document, doc_id, steps, skipped
            )
            if outcome:
                mark_skipped(
                    node.branches[index + 1:],
                    skipped,
                    "or_short_circuit",
                )
                return True
        return False

    if isinstance(node, OrderedAnd):
        for index, branch in enumerate(node.branches):
            outcome = evaluate_plan_node(
                branch, document, doc_id, steps, skipped
            )
            if not outcome:
                mark_skipped(
                    node.branches[index + 1:],
                    skipped,
                    "and_short_circuit",
                )
                return False
        return True

    raise TypeError("Unsupported tracing plan node: {!r}".format(node))


# ---------------------------------------------------------------------------
# Recorder bridging ordinary TinyDB QueryInstance evaluations
# ---------------------------------------------------------------------------

_LEAF_HASH_KINDS = {
    "==",
    "!=",
    "<",
    "<=",
    ">",
    ">=",
    "exists",
    "matches",
    "search",
    "test",
    "any",
    "all",
    "one_of",
}


class QueryTraceRecorder:
    """
    Records atomic leaf evaluations performed by a stock TinyDB query while
    the recorder is active in :data:`tinydb.queries._trace_recorder`.

    Nested combinator calls (``and``/``or``/``not``) drive further
    ``QueryInstance.__call__`` invocations, so the recorded leaf order is
    exactly the order in which actual fields were read; short-circuited
    siblings are simply never called and therefore never recorded.
    """

    def __init__(self) -> None:
        self.doc_id: Optional[int] = None
        self.steps: List[TraceStep] = []

    def begin_document(self, doc_id: int) -> None:
        self.doc_id = doc_id
        self.steps = []

    def record_query(
        self, instance: QueryInstance, document: Mapping[str, Any]
    ) -> Any:
        hashval = getattr(instance, "_hash", None)
        if not isinstance(hashval, tuple):
            return instance._test(document)
        kind = hashval[0] if hashval else None

        if kind in _LEAF_HASH_KINDS and self.doc_id is not None:
            field_path = (
                tuple(hashval[1])
                if len(hashval) > 1 and isinstance(hashval[1], tuple)
                else ()
            )
            rhs = hashval[2] if len(hashval) > 2 else None
            if kind == "test":
                label = (
                    getattr(hashval[2], "__name__", None)
                    if len(hashval) > 2
                    else None
                )
                rhs = hashval[3] if len(hashval) > 3 else None
            else:
                label = None

            present, actual = resolve_field(document, field_path)
            step = TraceStep(
                seq=len(self.steps),
                doc_id=self.doc_id,
                field=list(field_path),
                operator=kind,
                rhs=rhs,
                actual=actual if present else None,
                present=present,
                label=label,
            )
            self.steps.append(step)
            try:
                result = instance._test(document)
            except Exception as exc:
                step.error = ErrorInfo.from_exc(exc)
                raise
            step.result = None if result is None else bool(result)
            return result

        return instance._test(document)


# ---------------------------------------------------------------------------
# Receipts (更正回单)
# ---------------------------------------------------------------------------


class ReceiptValidationError(ValueError):
    """Base class for receipt validation failures."""


class MissingOriginalRow(ReceiptValidationError):
    """A receipt references an original row id that is not in the material."""


class NullNotAllowed(ReceiptValidationError):
    """A receipt writes an explicit null although it does not allow nulls."""


@dataclass(frozen=True)
class ReceiptChange:
    """One paper line: update ``row``'s ``field`` to ``value``."""

    row: int
    field: str
    value: Any
    paper_order: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "row": self.row,
            "field": self.field,
            "value": json_safe(self.value),
            "paper_order": self.paper_order,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ReceiptChange":
        return cls(
            row=int(data["row"]),
            field=str(data["field"]),
            value=data.get("value"),
            paper_order=int(data.get("paper_order", 0)),
        )


@dataclass
class CorrectionReceipt:
    """
    A correction receipt (更正回单).

    ``changes`` are stored in the order written on paper, which may be reversed
    relative to the true table order.  Application is keyed by original row id
    and every change is committed in one whole-sheet update.
    """

    receipt_id: str
    changes: List[ReceiptChange]
    allow_explicit_null: bool = False
    version: Optional[str] = None
    title: str = ""

    @classmethod
    def create(
        cls,
        receipt_id: str,
        changes: Sequence[Tuple[int, str, Any]],
        *,
        allow_explicit_null: bool = False,
        version: Optional[str] = None,
        title: str = "",
    ) -> "CorrectionReceipt":
        receipt_changes = [
            ReceiptChange(
                row=int(row), field=str(field), value=value, paper_order=index
            )
            for index, (row, field, value) in enumerate(changes)
        ]
        return cls(
            receipt_id=receipt_id,
            changes=receipt_changes,
            allow_explicit_null=allow_explicit_null,
            version=version,
            title=title,
        )

    def paper_row_order(self) -> List[int]:
        return [change.row for change in self.changes]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "receipt_id": self.receipt_id,
            "allow_explicit_null": self.allow_explicit_null,
            "version": self.version,
            "title": self.title,
            "paper_row_order": self.paper_row_order(),
            "changes": [change.to_dict() for change in self.changes],
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "CorrectionReceipt":
        return cls(
            receipt_id=data["receipt_id"],
            changes=[
                ReceiptChange.from_dict(item)
                for item in data.get("changes", [])
            ],
            allow_explicit_null=bool(data.get("allow_explicit_null", False)),
            version=data.get("version"),
            title=data.get("title", ""),
        )


@dataclass
class AppliedChange:
    """Recorded effect of one receipt line after whole-sheet application."""

    row: int
    field: str
    old_value: Any
    new_value: Any
    paper_order: int
    table_order: int

    def to_dict(self) -> Dict[str, Any]:
        return {
            "row": self.row,
            "field": self.field,
            "old_value": json_safe(self.old_value),
            "new_value": json_safe(self.new_value),
            "paper_order": self.paper_order,
            "table_order": self.table_order,
        }


@dataclass
class ReceiptApplication:
    """Result of applying a receipt as one confirmed whole-sheet version."""

    receipt_id: str
    paper_rows: List[int]
    applied: List[AppliedChange]
    contract: TableContract

    def rows_in_table_order(self) -> List[int]:
        return [
            item.row
            for item in sorted(self.applied, key=lambda item: item.table_order)
        ]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "receipt_id": self.receipt_id,
            "paper_rows": list(self.paper_rows),
            "rows_in_table_order": self.rows_in_table_order(),
            "applied": [item.to_dict() for item in self.applied],
            "contract": self.contract.to_dict(),
        }


def apply_receipt(
    table: Any, receipt: CorrectionReceipt
) -> ReceiptApplication:
    """
    Apply all changes of ``receipt`` to ``table`` in a single atomic table
    update.

    Every line is addressed by its original row id and original column; rows
    not mentioned by the receipt are never mutated or re-fetched.  Validation
    runs before any write so an invalid receipt cannot leave an intermediate
    partially-corrected version behind.
    """

    current = table._read_table()

    for change in receipt.changes:
        if int(change.row) not in current:
            raise MissingOriginalRow(
                "Receipt {rid} references unknown original row {row} "
                "in table {table}".format(
                    rid=receipt.receipt_id,
                    row=change.row,
                    table=table.name,
                )
            )
        if change.value is None and not receipt.allow_explicit_null:
            raise NullNotAllowed(
                "Receipt {rid} writes explicit null to row {row} "
                "field {field} without null permission".format(
                    rid=receipt.receipt_id,
                    row=change.row,
                    field=change.field,
                )
            )

    applied_paper: List[AppliedChange] = []

    def updater(raw_table: Dict[int, Dict[str, Any]]) -> None:
        for paper_order, change in enumerate(receipt.changes):
            row = int(change.row)
            document = raw_table[row]
            old_value = document.get(change.field, MISSING)
            document[change.field] = change.value
            applied_paper.append(
                AppliedChange(
                    row=row,
                    field=change.field,
                    old_value=None if old_value is MISSING else old_value,
                    new_value=change.value,
                    paper_order=paper_order,
                    table_order=-1,
                )
            )

    table._update_table(updater)

    order = [int(doc_id) for doc_id in table._read_table().keys()]
    for applied in applied_paper:
        applied.table_order = order.index(applied.row)

    applied_table_order = sorted(
        applied_paper, key=lambda item: item.table_order
    )
    contract = TableContract.for_table(table)

    return ReceiptApplication(
        receipt_id=receipt.receipt_id,
        paper_rows=receipt.paper_row_order(),
        applied=applied_table_order,
        contract=contract,
    )


# ---------------------------------------------------------------------------
# Trace execution
# ---------------------------------------------------------------------------


def _make_trace_id(receipt_id: Optional[str], writing_id: str) -> str:
    if receipt_id:
        return "{}:{}".format(receipt_id, writing_id)
    return writing_id


def run_writing(
    table: Any,
    writing: Writing,
    *,
    receipt_id: Optional[str] = None,
    contract: Optional[TableContract] = None,
    trace_id: Optional[str] = None,
) -> SelectionTrace:
    """Evaluate an ordered :class:`Writing` with full selection tracing."""

    contract = contract or TableContract.for_table(table)
    trace_id = trace_id or _make_trace_id(receipt_id, writing.writing_id)

    document_traces: List[DocumentTrace] = []
    selection: List[int] = []
    first_error: Optional[FirstError] = None
    status = "completed"

    for doc_id_raw, raw_document in table._read_table().items():
        doc_id = int(doc_id_raw)
        document = table.document_class(dict(raw_document), doc_id)
        steps: List[TraceStep] = []
        skipped: List[SkippedStep] = []

        try:
            matched = evaluate_plan_node(
                writing.root, document, doc_id, steps, skipped
            )
        except Exception as exc:
            failing_step = steps[-1] if steps else None
            document_trace = DocumentTrace(
                doc_id=doc_id,
                matched=None,
                steps=steps,
                skipped=skipped,
                error=ErrorInfo.from_exc(exc),
                stopped=True,
            )
            document_traces.append(document_trace)
            first_error = FirstError(
                doc_id=doc_id,
                seq=failing_step.seq if failing_step else 0,
                field=list(failing_step.field) if failing_step else [],
                operator=failing_step.operator if failing_step else "",
                error=ErrorInfo.from_exc(exc),
            )
            status = "error"
            break

        document_trace = DocumentTrace(
            doc_id=doc_id,
            matched=bool(matched),
            steps=steps,
            skipped=skipped,
        )
        document_traces.append(document_trace)
        if matched:
            selection.append(doc_id)

    return SelectionTrace(
        trace_id=trace_id,
        writing_id=writing.writing_id,
        writing=writing.plan_dict(),
        table=table.name,
        contract=contract,
        status=status,
        selection=selection,
        documents=document_traces,
        first_error=first_error,
        receipt_id=receipt_id,
        kind="plan",
    )


def run_query(
    table: Any,
    cond: QueryInstance,
    *,
    writing_id: Optional[str] = None,
    receipt_id: Optional[str] = None,
    contract: Optional[TableContract] = None,
    trace_id: Optional[str] = None,
) -> SelectionTrace:
    """Trace an ordinary TinyDB ``QueryInstance`` in true table order."""

    contract = contract or TableContract.for_table(table)
    writing_id = writing_id or "query"
    trace_id = trace_id or _make_trace_id(receipt_id, writing_id)

    recorder = QueryTraceRecorder()
    token = _trace_recorder.set(recorder)
    document_traces: List[DocumentTrace] = []
    selection: List[int] = []
    first_error: Optional[FirstError] = None
    status = "completed"

    try:
        for doc_id_raw, raw_document in table._read_table().items():
            doc_id = int(doc_id_raw)
            document = table.document_class(dict(raw_document), doc_id)
            recorder.begin_document(doc_id)

            try:
                matched = cond(document)
            except Exception as exc:
                steps = list(recorder.steps)
                failing_step = steps[-1] if steps else None
                document_traces.append(
                    DocumentTrace(
                        doc_id=doc_id,
                        matched=None,
                        steps=steps,
                        skipped=[],
                        error=ErrorInfo.from_exc(exc),
                        stopped=True,
                    )
                )
                first_error = FirstError(
                    doc_id=doc_id,
                    seq=failing_step.seq if failing_step else 0,
                    field=list(failing_step.field) if failing_step else [],
                    operator=failing_step.operator if failing_step else "",
                    error=ErrorInfo.from_exc(exc),
                )
                status = "error"
                break

            document_traces.append(
                DocumentTrace(
                    doc_id=doc_id,
                    matched=bool(matched),
                    steps=list(recorder.steps),
                    skipped=[],
                )
            )
            if matched:
                selection.append(doc_id)
    finally:
        _trace_recorder.reset(token)

    writing_descriptor = {
        "kind": "tinydb_query",
        "repr": repr(cond),
        "hash": _hash_to_json(getattr(cond, "_hash", None)),
    }

    return SelectionTrace(
        trace_id=trace_id,
        writing_id=writing_id,
        writing=writing_descriptor,
        table=table.name,
        contract=contract,
        status=status,
        selection=selection,
        documents=document_traces,
        first_error=first_error,
        receipt_id=receipt_id,
        kind="query",
    )


def trace_search(
    table: Any,
    spec: Union[Writing, QueryInstance],
    *,
    writing_id: Optional[str] = None,
    receipt_id: Optional[str] = None,
    contract: Optional[TableContract] = None,
    trace_id: Optional[str] = None,
    ledger: Optional["SelectionLedger"] = None,
    store: Optional["TraceStore"] = None,
) -> SelectionTrace:
    """
    Trace a search against ``table``.

    ``spec`` is either an ordered :class:`Writing` plan or a stock TinyDB
    :class:`~tinydb.queries.QueryInstance`.  When ``ledger`` is given the
    trace is registered for selection sharing; when ``store`` is given the
    finished trace is persisted.
    """

    if isinstance(spec, Writing):
        trace = run_writing(
            table,
            spec,
            receipt_id=receipt_id,
            contract=contract,
            trace_id=trace_id,
        )
    elif isinstance(spec, QueryInstance):
        trace = run_query(
            table,
            spec,
            writing_id=writing_id or "query",
            receipt_id=receipt_id,
            contract=contract,
            trace_id=trace_id,
        )
    else:
        raise TypeError(
            "trace_search expects a Writing or QueryInstance, got {!r}".format(
                type(spec)
            ),
        )

    if ledger is not None:
        ledger.register(trace)
    if store is not None:
        store.save_trace(trace)

    return trace


traced_search = trace_search


# ---------------------------------------------------------------------------
# Sharing ledger
# ---------------------------------------------------------------------------


def trace_outcome_key(trace: SelectionTrace) -> Tuple[Any, ...]:
    first_error_key = (
        trace.first_error.outcome_key() if trace.first_error else None
    )
    return (
        tuple(trace.contract.key()),
        tuple(trace.selection),
        first_error_key,
    )


class SelectionLedger:
    """
    Coordinates selection sharing (共用选集) for one audit session.

    A selection is shared only when the outcome key -- same table contract,
    same hit id list and same first error -- already has a canonical trace.
    Every registered trace keeps its own :class:`DocumentTrace` verification
    passages.
    """

    def __init__(self) -> None:
        self.traces: Dict[str, SelectionTrace] = {}
        self.selections: Dict[str, SelectionRecord] = {}
        self._outcome_index: Dict[Tuple[Any, ...], str] = {}
        self._receipt_index: Dict[str, List[str]] = {}

    def register(self, trace: SelectionTrace) -> SelectionShare:
        outcome_key = trace_outcome_key(trace)
        canonical_selection_id = self._outcome_index.get(outcome_key)

        if canonical_selection_id is None:
            selection_id = "selection-{}".format(trace.trace_id)
            record = SelectionRecord(
                selection_id=selection_id,
                contract_key=list(trace.contract.key()),
                selection=list(trace.selection),
                first_error=trace.first_error.to_dict()
                if trace.first_error
                else None,
                canonical_trace_id=trace.trace_id,
            )
            self.selections[selection_id] = record
            self._outcome_index[outcome_key] = selection_id
            trace.selection_id = selection_id
            share = SelectionShare(
                shared=False,
                selection_id=selection_id,
                canonical_trace_id=trace.trace_id,
                reason="canonical_selection_for_contract_hits_and_first_error",
            )
        else:
            record = self.selections[canonical_selection_id]
            trace.selection_id = record.selection_id
            share = SelectionShare(
                shared=True,
                selection_id=record.selection_id,
                canonical_trace_id=record.canonical_trace_id,
                reason="same_table_contract_proves_equal_hits_and_first_error",
            )

        trace.share = share
        self.traces[trace.trace_id] = trace
        receipt_key = trace.receipt_id or "_"
        receipt_traces = self._receipt_index.setdefault(receipt_key, [])
        if trace.trace_id not in receipt_traces:
            receipt_traces.append(trace.trace_id)

        return share

    def get_trace(self, trace_id: str) -> Optional[SelectionTrace]:
        return self.traces.get(trace_id)

    def for_receipt(self, receipt_id: str) -> List[SelectionTrace]:
        return [
            self.traces[trace_id]
            for trace_id in self._receipt_index.get(receipt_id, [])
            if trace_id in self.traces
        ]

    def shared_traces(self) -> List[SelectionTrace]:
        return [
            trace
            for trace in self.traces.values()
            if trace.share and trace.share.shared
        ]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "traces": [trace.to_dict() for trace in self.traces.values()],
            "selections": [
                record.to_dict() for record in self.selections.values()
            ],
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "SelectionLedger":
        ledger = cls()
        for trace_data in data.get("traces", []):
            trace = SelectionTrace.from_dict(trace_data)
            ledger.traces[trace.trace_id] = trace
            receipt_key = trace.receipt_id or "_"
            receipt_traces = ledger._receipt_index.setdefault(receipt_key, [])
            if trace.trace_id not in receipt_traces:
                receipt_traces.append(trace.trace_id)
            if trace.selection_id is not None:
                outcome_key = trace_outcome_key(trace)
                ledger._outcome_index[outcome_key] = trace.selection_id

        for selection_data in data.get("selections", []):
            record = SelectionRecord.from_dict(selection_data)
            ledger.selections[record.selection_id] = record

        return ledger


# ---------------------------------------------------------------------------
# Persistence (留痕 archive)
# ---------------------------------------------------------------------------


class TraceStore(ABC):
    """Persistent archive for receipts and selection traces."""

    @abstractmethod
    def save_receipt(self, receipt: CorrectionReceipt) -> None:
        raise NotImplementedError

    @abstractmethod
    def get_receipt(self, receipt_id: str) -> Optional[CorrectionReceipt]:
        raise NotImplementedError

    @abstractmethod
    def save_trace(self, trace: SelectionTrace) -> None:
        raise NotImplementedError

    @abstractmethod
    def traces_for_receipt(self, receipt_id: str) -> List[SelectionTrace]:
        raise NotImplementedError


class TinyDBTraceStore(TraceStore):
    """
    Store receipts and traces in TinyDB tables, so reopening the archive with
    a fresh ``TinyDB`` instance brings back the old selections and the exact
    conditions traversed at the time.
    """

    receipt_table_name = "_gsb_receipts"
    trace_table_name = "_gsb_selection_traces"

    def __init__(self, db: Any) -> None:
        self._db = db
        self.receipts = db.table(self.receipt_table_name)
        self.traces = db.table(self.trace_table_name)

    def save_receipt(self, receipt: CorrectionReceipt) -> None:
        from .queries import Query

        existing = self.receipts.search(
            Query().receipt_id == receipt.receipt_id
        )
        payload = receipt.to_dict()
        if existing:
            self.receipts.update(
                payload, doc_ids=[doc.doc_id for doc in existing]
            )
        else:
            self.receipts.insert(payload)

    def get_receipt(self, receipt_id: str) -> Optional[CorrectionReceipt]:
        from .queries import Query

        docs = self.receipts.search(Query().receipt_id == receipt_id)
        if not docs:
            return None
        return CorrectionReceipt.from_dict(dict(docs[0]))

    def save_trace(self, trace: SelectionTrace) -> None:
        from .queries import Query

        payload = trace.to_dict()
        existing = self.traces.search(Query().trace_id == trace.trace_id)
        if existing:
            self.traces.update(
                payload, doc_ids=[doc.doc_id for doc in existing]
            )
        else:
            self.traces.insert(payload)

    def traces_for_receipt(self, receipt_id: str) -> List[SelectionTrace]:
        from .queries import Query

        docs = self.traces.search(Query().receipt_id == receipt_id)
        traces = [SelectionTrace.from_dict(dict(doc)) for doc in docs]
        traces.sort(key=lambda item: item.trace_id)
        return traces

    def all_traces(self) -> List[SelectionTrace]:
        return [
            SelectionTrace.from_dict(dict(doc)) for doc in self.traces.all()
        ]


# ---------------------------------------------------------------------------
# High-level facade
# ---------------------------------------------------------------------------


class SelectionTracer:
    """Bind a material table to a sharing ledger and optional archive store."""

    def __init__(
        self,
        table: Any,
        ledger: Optional[SelectionLedger] = None,
        store: Optional[TraceStore] = None,
        null_policy: str = "explicit",
    ) -> None:
        self.table = table
        self.ledger = ledger or SelectionLedger()
        self.store = store
        self.null_policy = null_policy

    def run(
        self,
        spec: Union[Writing, QueryInstance],
        *,
        writing_id: Optional[str] = None,
        receipt_id: Optional[str] = None,
        contract: Optional[TableContract] = None,
        trace_id: Optional[str] = None,
    ) -> SelectionTrace:
        return trace_search(
            self.table,
            spec,
            writing_id=writing_id,
            receipt_id=receipt_id,
            contract=contract,
            trace_id=trace_id,
            ledger=self.ledger,
            store=self.store,
        )

    def search(
        self,
        spec: Union[Writing, QueryInstance],
        **kwargs: Any,
    ) -> SelectionTrace:
        """Alias for :meth:`run`."""
        return self.run(spec, **kwargs)


@dataclass
class ReceiptRun:
    """The confirmed whole-sheet application plus every writing's trace."""

    application: ReceiptApplication
    traces: List[SelectionTrace]


@dataclass
class ReopenedReceipt:
    receipt: Optional[CorrectionReceipt]
    traces: List[SelectionTrace]


class AuditWarehouse:
    """
    The 核仓 facade: process correction receipts atomically, run every query
    writing with its own trail, coordinate selection sharing and reopen old
    receipts from the archive.
    """

    def __init__(
        self,
        table: Any,
        store: Optional[TraceStore] = None,
        ledger: Optional[SelectionLedger] = None,
        null_policy: str = "explicit",
    ) -> None:
        self.table = table
        self.store = store
        self.ledger = ledger or SelectionLedger()
        self.tracer = SelectionTracer(table, self.ledger, store, null_policy)
        self.null_policy = null_policy

    def run_writing(
        self,
        writing: Writing,
        *,
        receipt_id: Optional[str] = None,
        contract: Optional[TableContract] = None,
    ) -> SelectionTrace:
        return self.tracer.run(
            writing,
            writing_id=writing.writing_id,
            receipt_id=receipt_id,
            contract=contract,
        )

    def run_query(
        self,
        cond: QueryInstance,
        *,
        writing_id: Optional[str] = None,
        receipt_id: Optional[str] = None,
        contract: Optional[TableContract] = None,
    ) -> SelectionTrace:
        return self.tracer.run(
            cond,
            writing_id=writing_id,
            receipt_id=receipt_id,
            contract=contract,
        )

    def process_receipt(
        self,
        receipt: CorrectionReceipt,
        writings: Sequence[Writing],
    ) -> ReceiptRun:
        application = apply_receipt(self.table, receipt)
        if self.store is not None:
            self.store.save_receipt(receipt)

        traces: List[SelectionTrace] = []
        for writing in writings:
            traces.append(
                self.run_writing(
                    writing,
                    receipt_id=receipt.receipt_id,
                    contract=application.contract,
                )
            )
        return ReceiptRun(application=application, traces=traces)

    def check_material(
        self,
        writings: Sequence[Writing],
        *,
        receipt_id: Optional[str] = None,
    ) -> List[SelectionTrace]:
        contract = TableContract.for_table(self.table, self.null_policy)
        return [
            self.run_writing(writing, receipt_id=receipt_id, contract=contract)
            for writing in writings
        ]

    def reopen_receipt(self, receipt_id: str) -> ReopenedReceipt:
        if self.store is not None:
            receipt = self.store.get_receipt(receipt_id)
            traces = self.store.traces_for_receipt(receipt_id)
            return ReopenedReceipt(receipt=receipt, traces=traces)
        return ReopenedReceipt(
            receipt=None,
            traces=self.ledger.for_receipt(receipt_id),
        )

#
# Copyright Robert Yokota
#
# Licensed under the Apache License, Version 2.0 (the "License")
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#    http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#

"""Presence tracing for JSONata evaluations.

The shipping schedule is produced by an ordinary :class:`jsonata.Jsonata`
expression whose results follow the standard JSONata rules: undefined values
disappear, singleton sequences collapse and arrays get flattened.  The
warehouse platform additionally needs to know the *presence state* of selected
columns, where the following are distinct:

* ``undefined``  - the path never matched a key on a source object;
* ``null``       - the path matched an explicit JSON ``null`` (represented
  internally by :data:`Utils.NULL_VALUE` while the expression runs);
* ``empty``      - the path matched an empty array/object;
* ``value``      - the path matched a real value, including a ``null`` item
  carried inside an array.

This module observes a *single* real evaluation through the engine's own
entry/exit callbacks (``__evaluate_entry`` / ``__evaluate_exit``).  It never
re-interprets the expression against the input dictionary: every recorded
shape comes from a node the engine actually evaluated, and a source that fails
a filter predicate is never counted as a missing field because its output
field nodes are simply never entered.

Ordinary :meth:`Jsonata.evaluate` behavior is untouched; tracing is opt-in via
:meth:`Jsonata.evaluate_traced`.
"""

import threading
from dataclasses import dataclass, field
from typing import Any, Optional

from jsonata.parser import Parser
from jsonata.utils import Utils


# Presence states (see module docstring).
PRESENCE_UNDEFINED = "undefined"
PRESENCE_NULL = "null"
PRESENCE_EMPTY = "empty"
PRESENCE_VALUE = "value"


def describe_value(value: Any) -> dict:
    """Describe the runtime shape of a value without altering it.

    The returned dictionary only keeps primitive shape facts (including the
    sequence flags that protect singleton arrays), never the mutable engine
    sequences themselves, so it stays valid after the evaluation finishes.
    """
    if value is None:
        return {"kind": "undefined", "is_null": False, "length": None}
    if value is Utils.NULL_VALUE:
        return {"kind": "null", "is_null": True, "length": None}
    if isinstance(value, Utils.JList):
        return {
            "kind": "sequence",
            "is_null": False,
            "length": len(value),
            "sequence": value.sequence,
            "constructed": value.cons,
            "keep_singleton": value.keep_singleton,
            "outer_wrapper": value.outer_wrapper,
            "tuple_stream": value.tuple_stream,
            "null_items": sum(1 for item in value if item is None),
        }
    if isinstance(value, list):
        return {
            "kind": "array",
            "is_null": False,
            "length": len(value),
            "null_items": sum(1 for item in value if item is None),
        }
    if isinstance(value, dict):
        return {"kind": "object", "is_null": False, "length": len(value)}
    return {"kind": type(value).__name__, "is_null": False, "length": None}


def classify(value: Any) -> str:
    """Reduce a runtime value to one of the four presence states."""
    if value is None:
        return PRESENCE_UNDEFINED
    if value is Utils.NULL_VALUE:
        return PRESENCE_NULL
    if isinstance(value, (list, dict)) and len(value) == 0:
        return PRESENCE_EMPTY
    return PRESENCE_VALUE


@dataclass
class TraceRecord:
    """One observed field value, tied to its source and result nesting."""

    field: str
    presence: str
    source_path: str
    source_index: Optional[int]
    result_path: str
    value_shape: dict
    origin: str = "primary"
    predicate_paths: list = field(default_factory=list)
    fallback_node: Optional[str] = None

    def to_dict(self) -> dict:
        return {
            "field": self.field,
            "presence": self.presence,
            "origin": self.origin,
            "source_path": self.source_path,
            "source_index": self.source_index,
            "result_path": self.result_path,
            "predicate_paths": list(self.predicate_paths),
            "fallback_node": self.fallback_node,
            "value_shape": dict(self.value_shape),
        }


@dataclass
class _Scope:
    node: Parser.Symbol
    node_id: int
    label: str
    source_path: Optional[str]
    source_index: Optional[int]
    parent: Optional["_Scope"]
    fallback_depth: int = 0
    construction_id: Optional[int] = None
    is_constructor: bool = False
    is_root_constructor: bool = False


class TraceRecorder:
    """Collects presence records while one expression evaluation runs.

    A recorder is bound to a single evaluation.  Install it with
    :meth:`Jsonata.evaluate_traced` and read the companion records after the
    ordinary evaluated result comes back.
    """

    CURRENT = threading.local()

    def __init__(self) -> None:
        self.records: list[TraceRecord] = []
        self.evaluated_nodes: set[int] = set()
        self.predicate_evaluations: list[dict] = []
        self.object_constructions: list[dict] = []
        self.array_constructions: list[dict] = []
        self._scopes: list[_Scope] = []
        self._fallback_nodes: set[int] = set()
        self._node_labels: dict[int, str] = {}
        self._root_index: dict[int, int] = {}
        self._construction_ordinals: dict[int, int] = {}
        self._construction_pair_keys: dict[int, dict[int, str]] = {}
        self._array_ordinals: dict[int, int] = {}
        self._seen_field_keys: set = set()
        self._filter_stack: list[dict] = []

    # -- registration -------------------------------------------------------

    def register_fallback(self, node: Parser.Symbol) -> None:
        """Mark ``node`` (and its subtree) as a validated backup rule.

        Records generated underneath it are flagged ``origin="fallback"``
        only for evaluations the engine actually performs.
        """
        self._fallback_nodes.add(id(node))
        self._node_labels[id(node)] = self.node_label(node)

    def set_root_data(self, data: Any) -> None:
        """Index the top-level source objects so field records can cite the
        position of the source record they came from."""
        self._root_index = {}
        if isinstance(data, list):
            for index, item in enumerate(data):
                self._root_index.setdefault(id(item), index)
        elif data is not None:
            self._root_index[id(data)] = 0

    # -- engine callbacks ----------------------------------------------------

    def install(self, frame) -> None:
        frame.set_evaluate_entry_callback(self._on_entry)
        frame.set_evaluate_exit_callback(self._on_exit)
        # Frame binding (not just thread state) so a nested traced evaluation
        # cannot clobber the recorder an enclosing evaluate_filter resolves.
        frame.bind("__trace_recorder", self)
        TraceRecorder.CURRENT.recorder = self

    def reset_thread_state(self) -> None:
        if getattr(TraceRecorder.CURRENT, "recorder", None) is self:
            TraceRecorder.CURRENT.recorder = None

    @staticmethod
    def resolve(environment) -> Optional["TraceRecorder"]:
        if environment is None:
            return None
        recorder = environment.lookup("__trace_recorder")
        return recorder if isinstance(recorder, TraceRecorder) else None

    def _on_entry(self, expr: Parser.Symbol, input_value: Any, environment) -> None:
        node_id = id(expr)
        self.evaluated_nodes.add(node_id)
        self._node_labels.setdefault(node_id, self.node_label(expr))

        parent = self._scopes[-1] if self._scopes else None
        source_path, source_index = self._source_location(parent, expr, input_value)
        scope = _Scope(
            node=expr,
            node_id=node_id,
            label=self._node_labels[node_id],
            source_path=source_path,
            source_index=source_index,
            parent=parent,
        )
        if node_id in self._fallback_nodes:
            scope.fallback_depth = 1 + (parent.fallback_depth if parent else 0)
        elif parent is not None:
            scope.fallback_depth = parent.fallback_depth
        if parent is not None:
            scope.construction_id = parent.construction_id

        if expr.type == "unary" and str(expr.value) == "{":
            self._construction_ordinals.setdefault(node_id, 0)
            self._construction_pair_keys[node_id] = self._pair_key_map(expr)
            scope.construction_id = node_id
            scope.is_constructor = True
            if self._enclosing_construction_scope(scope) is None:
                scope.is_root_constructor = True
        elif expr.type == "unary" and str(expr.value) == "[":
            self._array_ordinals.setdefault(node_id, 0)

        self._scopes.append(scope)

    def _on_exit(self, expr: Parser.Symbol, input_value: Any, environment, result: Any) -> None:
        scope = self._scopes.pop()

        if expr.type == "unary" and str(expr.value) == "{":
            self._record_construction(scope, result)
            return

        if expr.type == "unary" and str(expr.value) == "[":
            self._record_array_construction(scope, result)
            return

        if self._filter_stack:
            # Names/paths evaluated to decide a predicate are filter internals,
            # not output column arrivals.
            return

        if expr.type == "name":
            self._record_name(scope, expr, result)
        elif expr.type == "variable" and scope.fallback_depth > 0:
            self._record_fallback_variable(scope, expr, result)

    # -- filter hook (driven by Jsonata.evaluate_filter) --------------------

    def filter_start(self, predicate: Parser.Symbol, input_value: Any) -> None:
        self._filter_stack.append({
            "node": "$[" + self.node_label(predicate) + "]",
            "items": self._index_input(input_value),
        })

    def filter_end(self, predicate: Parser.Symbol, input_value: Any, result: Any) -> None:
        try:
            context = self._filter_stack[-1] if self._filter_stack else {
                "node": "$[" + self.node_label(predicate) + "]",
                "items": self._index_input(input_value),
            }
            kept = {item["source_index"] for item in self._index_input(result)}
            entries = []
            for item in context["items"]:
                entry = dict(item)
                entry["passed"] = item["source_index"] in kept
                entries.append(entry)
            self.predicate_evaluations.append({
                "node": context["node"],
                "evaluated_count": len(entries),
                "matched_count": len(kept),
                "items": entries,
            })
        finally:
            if self._filter_stack:
                self._filter_stack.pop()

    # -- record construction -------------------------------------------------

    def _record_name(self, scope: _Scope, expr: Parser.Symbol, result: Any) -> None:
        name = str(expr.value)
        parent = scope.parent
        source_path = self._join(
            parent.source_path if parent is not None else None, name
        )
        source_index = scope.source_index
        output_key = self._output_key(scope, expr)
        dedupe_key = (output_key, source_index, self._origin(scope), scope.construction_id)
        if dedupe_key in self._seen_field_keys:
            # The same source field can be visited more than once (e.g. once as
            # the test of a conditional and again in its selected branch); keep
            # one arrival per source object, output column and origin.
            return
        self._seen_field_keys.add(dedupe_key)

        record = TraceRecord(
            field=output_key,
            presence=classify(result),
            source_path=source_path,
            source_index=source_index,
            result_path=self._result_path(scope, output_key),
            value_shape=describe_value(result),
            origin=self._origin(scope),
            predicate_paths=self._passed_predicates(source_index),
            fallback_node=self._active_fallback_label(scope),
        )
        self.records.append(record)

    def _record_fallback_variable(self, scope: _Scope, expr: Parser.Symbol,
                                  result: Any) -> None:
        # The backup variable feeds an output column, so it is filed under the
        # constructor's output key rather than its variable name.
        output_key = self._output_key(scope, expr)
        dedupe_key = (output_key, scope.source_index, "fallback")
        if dedupe_key in self._seen_field_keys:
            return
        self._seen_field_keys.add(dedupe_key)
        self.records.append(TraceRecord(
            field=output_key,
            presence=classify(result),
            source_path="$" + str(expr.value),
            source_index=scope.source_index,
            result_path=self._result_path(scope, output_key),
            value_shape=describe_value(result),
            origin="fallback",
            predicate_paths=self._passed_predicates(scope.source_index),
            fallback_node=self._active_fallback_label(scope),
        ))

    def _record_construction(self, scope: _Scope, result: Any) -> None:
        node_id = scope.node_id
        ordinal = self._construction_ordinals.get(node_id, 0)
        self._construction_ordinals[node_id] = ordinal + 1
        if isinstance(result, dict):
            keys = list(result.keys())
        else:
            keys = []
        self.object_constructions.append({
            "node": scope.label,
            "ordinal": ordinal,
            "source_path": scope.source_path,
            "source_index": scope.source_index,
            "keys": keys,
            "result_shape": describe_value(result),
        })

    def _record_array_construction(self, scope: _Scope, result: Any) -> None:
        node_id = scope.node_id
        ordinal = self._array_ordinals.get(node_id, 0)
        self._array_ordinals[node_id] = ordinal + 1
        shape = describe_value(result)
        # A constructed array carries sequence=False: it is a real array that
        # grouping keeps intact, rather than a flattened JSONata sequence. This
        # is the evidence that the outer wrapper protects the per-row arrays.
        is_array_like = shape["kind"] in ("sequence", "array")
        is_constructed_array = is_array_like and not shape.get("sequence", False)
        self.array_constructions.append({
            "node": "[" + self._array_item_label(scope.node) + "]",
            "ordinal": ordinal,
            "source_path": scope.source_path,
            "source_index": scope.source_index,
            "is_constructed_array": is_constructed_array,
            "result_shape": shape,
        })

    def _array_item_label(self, node: Parser.Symbol) -> str:
        items = getattr(node, "expressions", None) or []
        return ", ".join(self.node_label(item) for item in items)

    # -- locations -----------------------------------------------------------

    def _source_location(self, parent: Optional[_Scope], expr: Parser.Symbol,
                         input_value: Any):
        root_index = self._root_index.get(id(input_value))
        if root_index is not None:
            source_index = root_index
        elif parent is not None:
            source_index = parent.source_index
        else:
            source_index = None

        if parent is None:
            source_path = "$"
        elif expr.type == "name":
            source_path = self._join(parent.source_path, str(expr.value))
        else:
            source_path = parent.source_path
        return source_path, source_index

    def _index_input(self, value: Any) -> list:
        if value is None:
            return []
        if not isinstance(value, list):
            value = [value]
        items = []
        for position, item in enumerate(value):
            context = item
            if isinstance(item, dict) and "@" in item and set(item.keys()) <= {"@"}:
                context = item["@"]
            source_index = self._root_index.get(id(context))
            items.append({
                "position": position,
                "source_index": source_index,
                "identity": self._identity(context),
            })
        return items

    def _passed_predicates(self, source_index: Optional[int]) -> list:
        if source_index is None:
            return []
        paths = []
        for evaluation in self.predicate_evaluations:
            for item in evaluation["items"]:
                if item["source_index"] == source_index and item["passed"]:
                    paths.append(evaluation["node"])
                    break
        return paths

    def _active_fallback_label(self, scope: _Scope) -> Optional[str]:
        if scope.fallback_depth == 0:
            return None
        current = scope
        while current is not None:
            if current.node_id in self._fallback_nodes:
                return self._node_labels.get(current.node_id)
            current = current.parent
        return None

    def _origin(self, scope: _Scope) -> str:
        return "fallback" if scope.fallback_depth > 0 else "primary"

    def _output_key(self, scope: _Scope, expr: Parser.Symbol) -> str:
        """Map a source field node to the output key its constructor assigns.

        The value side of a constructor pair can be an arbitrary subtree (a
        path, a conditional, a function call...). The nearest enclosing
        constructor whose pair value contains this node supplies the key; a
        nested constructor takes precedence over the one wrapping it.
        """
        target_id = id(expr)
        current = scope
        while current is not None:
            construction_id = current.construction_id
            if construction_id is not None:
                pair_keys = self._construction_pair_keys.get(construction_id, {})
                if target_id in pair_keys:
                    return pair_keys[target_id]
            current = current.parent
        return str(expr.value)

    def _pair_key_map(self, constructor: Parser.Symbol) -> dict:
        mapping = {}
        for key_node, value_node in getattr(constructor, "lhs_object", None) or []:
            output_key = str(key_node.value)
            for node_id in self._subtree_node_ids(value_node):
                mapping[node_id] = output_key
        return mapping

    def _subtree_node_ids(self, node: Parser.Symbol) -> list:
        if node is None:
            return []
        ids = [id(node)]
        # A nested object constructor establishes its own output keys, so do
        # not absorb its subtree into the enclosing pair mapping.
        if node.type == "unary" and str(node.value) == "{":
            return ids
        for attr in ("steps", "expressions", "arguments", "predicate",
                     "stages", "lhs_object", "rhs_object"):
            value = getattr(node, attr, None)
            if isinstance(value, list):
                for child in value:
                    if isinstance(child, Parser.Symbol):
                        ids.extend(self._subtree_node_ids(child))
                    elif isinstance(child, (list, tuple)):
                        for nested in child:
                            if isinstance(nested, Parser.Symbol):
                                ids.extend(self._subtree_node_ids(nested))
        for attr in ("condition", "then", "_else", "lhs", "rhs", "procedure",
                     "expr", "pattern", "update", "delete", "group"):
            child = getattr(node, attr, None)
            if isinstance(child, Parser.Symbol):
                ids.extend(self._subtree_node_ids(child))
        return ids

    def _result_path(self, scope: _Scope, output_key: str) -> str:
        # Build the path from the field outwards. Each enclosing object
        # constructor contributes the output key under which the next
        # constructor sits, plus that constructor's row ordinal, so the path
        # reflects the real result-list nesting (e.g. $.rows[1].details).
        # The outermost (root) object constructor carries no list index.
        path = "." + output_key.lstrip("$")
        constructor = self._enclosing_construction_scope(scope)
        while constructor is not None:
            parent_constructor = self._enclosing_construction_scope(constructor)
            ordinal = self._construction_ordinals.get(constructor.construction_id, 0)
            if parent_constructor is None:
                # A top-level constructor that emits a sequence (no wrapping
                # root object) still needs its row ordinal.
                if not constructor.is_root_constructor:
                    path = f"[{ordinal}]" + path
                break
            pair_keys = self._construction_pair_keys.get(
                parent_constructor.construction_id, {})
            container_key = pair_keys.get(constructor.construction_id)
            segment = f".{container_key}[{ordinal}]" if container_key else f"[{ordinal}]"
            path = segment + path
            constructor = parent_constructor
        return "$" + path

    def _enclosing_construction_scope(self, scope: Optional[_Scope]) -> Optional[_Scope]:
        current = scope.parent if scope is not None else None
        while current is not None:
            if current.is_constructor:
                return current
            current = current.parent
        return None

    @staticmethod
    def _join(base: Optional[str], segment: str) -> str:
        if not base:
            return segment
        if base == "$":
            return "$." + segment
        return base + "." + segment

    @staticmethod
    def _identity(value: Any) -> Any:
        if isinstance(value, dict) and "id" in value:
            return value["id"]
        return id(value)

    # -- AST labels ----------------------------------------------------------

    @staticmethod
    def node_label(expr: Optional[Parser.Symbol]) -> str:
        """Stable textual label for an AST node, usable as a JSON path audit."""
        if expr is None:
            return "?"
        if expr.type == "path":
            return ".".join(TraceRecorder._step_label(step) for step in (expr.steps or []))
        if expr.type == "name":
            return str(expr.value)
        if expr.type == "variable":
            return "$" + str(expr.value)
        if expr.type in ("string", "number", "value"):
            return repr(expr.value)
        if expr.type == "filter":
            return "[" + TraceRecorder.node_label(getattr(expr, "expr", None)) + "]"
        if expr.type == "binary":
            return (
                TraceRecorder.node_label(expr.lhs)
                + " " + str(expr.value) + " "
                + TraceRecorder.node_label(expr.rhs)
            )
        if expr.type == "condition":
            label = TraceRecorder.node_label(expr.condition)
            if getattr(expr, "_else", None) is not None:
                label += " ? ... : ..."
            return label
        if expr.type == "unary":
            return "{}" if str(expr.value) == "{" else "[]"
        return expr.type or "?"

    @staticmethod
    def _step_label(step: Parser.Symbol) -> str:
        label = TraceRecorder.node_label(step)
        predicates = getattr(step, "predicate", None) or []
        for predicate in predicates:
            label += "[" + TraceRecorder.node_label(getattr(predicate, "expr", None)) + "]"
        stages = getattr(step, "stages", None) or []
        for stage in stages:
            label += "[" + TraceRecorder.node_label(getattr(stage, "expr", None)) + "]"
        return label

    # -- summaries -----------------------------------------------------------

    def by_field(self, name: str) -> list[TraceRecord]:
        return [record for record in self.records if record.field == name]

    def presence_summary(self) -> dict:
        summary: dict = {}
        for record in self.records:
            bucket = summary.setdefault(record.field, {})
            bucket[record.presence] = bucket.get(record.presence, 0) + 1
        return summary

    def to_dict(self) -> dict:
        return {
            "records": [record.to_dict() for record in self.records],
            "predicates": list(self.predicate_evaluations),
            "constructions": list(self.object_constructions),
            "array_constructions": list(self.array_constructions),
            "evaluated_node_count": len(self.evaluated_nodes),
            "presence_summary": self.presence_summary(),
        }

    @staticmethod
    def current() -> Optional["TraceRecorder"]:
        return getattr(TraceRecorder.CURRENT, "recorder", None)


def trace_evaluation(expression, data: Any, bindings=None):
    """Evaluate ``expression`` against ``data`` and return (result, trace).

    The result is exactly what :meth:`Jsonata.evaluate` would return, including
    the standard flattening and undefined/null handling; the recorder carries
    the companion presence evidence gathered during that same run.
    """
    recorder = TraceRecorder()
    result = expression.evaluate_traced(data, recorder, bindings=bindings)
    return result, recorder

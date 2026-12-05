#
# Contract-scoped reuse of JSONata pricing rules.
#
# The receiving warehouse keeps two pricing rules (an old one and a new one) and
# wants to reduce how often the backup library is asked for the original label.
# Before any expression from the new rule is copied into a receiving contract we
# need to know which expressions are truly portable.
#
# A contract pins down, for every original field, the allowed value domain,
# whether it may be missing, whether it may be an explicit null, which part
# relationships may occur, and which sources a price class may read. Support is
# limited to the slices that need no external service: field selection,
# conditions, function bindings, and same-shape parts up to a bounded depth.
#
# The module is pure apart from evaluation through the engine: it classifies
# outcomes (value / negative reception / undefined / functional error), ranks
# replayed inputs by node count, and reports which binding changed a value's
# source. The two rules are evaluated exactly as written so a diagnosis points
# at a real expression and a real input.
#

import json
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from jsonata import jexception, jsonata, utils
from jsonata.parser import Parser

# Structural key the contract owns; a rule field may not shadow it.
_RESERVED = frozenset(("parts",))

# Function-name prefixes that mean the rule leaves the supported slice.
_EXTERNAL_PREFIXES = (
    "http", "https", "curl", "fetch", "request", "soap", "rpc", "sql", "db",
    "remote", "service", "api", "label", "lookup", "load", "read", "file",
)

SOURCE_OWN = "own"
SOURCE_INHERITED = "inherited"
SOURCE_ARGUMENT = "argument"
SOURCES = (SOURCE_OWN, SOURCE_INHERITED, SOURCE_ARGUMENT)

PART_KINDS = ("assembly", "part", "quoted")

_NULL = utils.Utils.NULL_VALUE


class ReuseError(ValueError):
    """A contract or rule the supported slice cannot reason about."""


class Outcome(str, Enum):
    VALUE = "value"
    NEGATIVE = "negative"
    UNDEFINED = "undefined"
    ERROR = "error"

    @property
    def has_value(self) -> bool:
        return self in (Outcome.VALUE, Outcome.NEGATIVE)


@dataclass(frozen=True)
class FieldSpec:
    """What the receiving contract allows for one original field."""

    values: Tuple[Any, ...] = ()
    missing: bool = False
    explicit_null: bool = False
    sources: Tuple[str, ...] = (SOURCE_OWN,)

    def admits(self, value: Any) -> bool:
        return any(_same(value, candidate) for candidate in self.values)

    def admit_source(self, source: str) -> bool:
        return source in self.sources


@dataclass(frozen=True)
class Contract:
    """A small receiving contract."""

    name: str
    fields: Mapping[str, FieldSpec]
    part_relations: Mapping[str, Tuple[str, ...]]
    price_classes: Mapping[str, Mapping[str, Tuple[str, ...]]]
    max_part_depth: int = 3

    def field(self, name: str) -> Optional[FieldSpec]:
        return self.fields.get(name)

    def allows_child(self, parent_kind: str, child_kind: str) -> bool:
        return child_kind in self.part_relations.get(parent_kind, ())

    def allowed_sources(self, price_class: str, field_name: str) -> Tuple[str, ...]:
        return tuple(self.price_classes.get(price_class, {}).get(field_name, ()))

    def allows_source(self, price_class: str, field_name: str, source: str) -> bool:
        return source in self.allowed_sources(price_class, field_name)

    @classmethod
    def from_dict(cls, spec: Mapping[str, Any]) -> "Contract":
        contract = cls(
            name=str(spec.get("name", "")),
            fields={
                name: FieldSpec(
                    values=tuple(field_spec.get("values", ())),
                    missing=bool(field_spec.get("missing", False)),
                    explicit_null=bool(field_spec.get("explicit_null", False)),
                    sources=tuple(field_spec.get("sources", (SOURCE_OWN,))),
                )
                for name, field_spec in spec.get("fields", {}).items()
            },
            part_relations={parent: tuple(children)
                            for parent, children in spec.get("part_relations", {}).items()},
            price_classes={
                price_class: {name: tuple(sources) for name, sources in classes.items()}
                for price_class, classes in spec.get("price_classes", {}).items()
            },
            max_part_depth=int(spec.get("max_part_depth", 3)),
        )
        contract.validate()
        return contract

    def validate(self) -> None:
        if self.max_part_depth < 0:
            raise ReuseError("max_part_depth must be >= 0")
        if not self.fields:
            raise ReuseError("contract declares no fields")
        for name, spec in self.fields.items():
            if name in _RESERVED:
                raise ReuseError("field %r shadows a structural key" % name)
            if not spec.missing and not spec.explicit_null and not spec.values:
                raise ReuseError("field %r admits no value at all" % name)
            for source in spec.sources:
                if source not in SOURCES:
                    raise ReuseError("field %r has unknown source %r" % (name, source))
        for parent, children in self.part_relations.items():
            if parent not in PART_KINDS:
                raise ReuseError("unknown part kind %r" % parent)
            for child in children:
                if child not in PART_KINDS:
                    raise ReuseError("unknown child part kind %r" % child)
        for price_class, classes in self.price_classes.items():
            if not classes:
                raise ReuseError("price class %r lists no fields" % price_class)
            for name, sources in classes.items():
                if name not in self.fields:
                    raise ReuseError("price class %r reads unknown field %r" % (price_class, name))
                if not sources:
                    raise ReuseError("price class %r allows no source for %r" % (price_class, name))
                for source in sources:
                    if source not in SOURCES:
                        raise ReuseError("price class %r has unknown source %r" % (price_class, source))


def _same(left: Any, right: Any) -> bool:
    if isinstance(left, bool) != isinstance(right, bool):
        return False
    return left == right


def _is_null(value: Any) -> bool:
    return value is None or value is _NULL


# ---------------------------------------------------------------------------
# input nodes
# ---------------------------------------------------------------------------

def count_nodes(value: Any) -> int:
    """Count input nodes: root, each container, scalar and explicit null."""
    if _is_null(value):
        return 1
    if isinstance(value, Mapping):
        return 1 + sum(count_nodes(item) for item in value.values())
    if isinstance(value, (list, tuple)):
        return 1 + sum(count_nodes(item) for item in value)
    return 1


# ---------------------------------------------------------------------------
# evaluation and outcome classification
# ---------------------------------------------------------------------------

def build_rule(rule: Any) -> jsonata.Jsonata:
    """Compile (or reuse) a rule in raw-null mode."""
    if isinstance(rule, jsonata.Jsonata):
        compiled = rule
    elif isinstance(rule, str):
        compiled = jsonata.Jsonata(rule)
    else:
        raise TypeError("rule must be JSONata source or a compiled Jsonata")
    compiled.set_output_convert_nulls(False)
    return compiled


class _Marker:
    def __init__(self, name: str):
        self.name = name

    def __repr__(self) -> str:
        return self.name


_ErrorMarker = _Marker("error")
_UndefinedMarker = _Marker("undefined")


def evaluate_rule(rule: Any, data: Any, observer: Optional[Callable] = None) -> Any:
    """Evaluate and return a raw result with ERROR/UNDEFINED markers.

    An object constructor whose values all evaluate to undefined is reported as
    undefined (the engine collapses it to an empty object).
    """
    compiled = build_rule(rule)
    if observer is not None:
        compiled.set_binding_observer(observer)
    try:
        result = compiled.evaluate(data)
    except Exception:
        return _ErrorMarker
    finally:
        if observer is not None:
            compiled.set_binding_observer(None)
    if result is None:
        return _UndefinedMarker
    if isinstance(result, dict) and not result:
        return _UndefinedMarker
    return result


def _contains_error(value: Any) -> bool:
    """Whether a wildcard ``$error`` was left inside a built object or array."""
    if value is _ErrorMarker:
        return True
    if value is _UndefinedMarker:
        return False
    if _is_null(value) or isinstance(value, (str, int, float, bool)):
        return False
    if isinstance(value, Mapping):
        return any(_contains_error(item) for item in value.values())
    if isinstance(value, (list, tuple)):
        return any(_contains_error(item) for item in value)
    return False


def _deep_convert(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _deep_convert(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)) and not isinstance(value, _Marker):
        return [_deep_convert(item) for item in value]
    if _is_null(value):
        return None
    return value


def classify(result: Any) -> Tuple[Outcome, Any]:
    """Classify a raw evaluation result.

    JSON null (explicit or not) is a value, never "no value"; only an undefined
    path is. A ``$error(...)`` reached on either branch is a functional error,
    distinct from a negative reception (a negative number).
    """
    if result is _ErrorMarker or _contains_error(result):
        return Outcome.ERROR, None
    if result is _UndefinedMarker:
        return Outcome.UNDEFINED, None
    if _is_null(result):
        return Outcome.VALUE, None
    if isinstance(result, bool):
        return (Outcome.VALUE if result else Outcome.NEGATIVE), result
    if isinstance(result, (int, float)):
        return (Outcome.NEGATIVE if result < 0 else Outcome.VALUE), result
    if isinstance(result, (list, tuple)) and not result:
        return Outcome.UNDEFINED, None
    return Outcome.VALUE, _deep_convert(result)


# ---------------------------------------------------------------------------
# AST audit
# ---------------------------------------------------------------------------

@dataclass
class RuleAudit:
    """Whether a rule stays inside the supported, service-free slice."""

    portable: bool = True
    reasons: List[str] = field(default_factory=list)
    external_calls: List[str] = field(default_factory=list)
    ancestor_depth: int = 0
    part_depth: int = 0
    fields_read: List[str] = field(default_factory=list)
    calls: List[str] = field(default_factory=list)


def walk_ast(root: Any) -> Iterable[Parser.Symbol]:
    """Yield every reachable AST node (cycle-safe)."""
    seen = set()
    stack = [root]
    while stack:
        node = stack.pop()
        if node is None or not hasattr(node, "type") or id(node) in seen:
            continue
        seen.add(id(node))
        yield node
        for attr in ("lhs", "rhs", "procedure", "body", "condition", "then", "_else",
                     "expr", "group", "slot"):
            child = getattr(node, attr, None)
            if isinstance(child, Parser.Symbol):
                stack.append(child)
        for attr in ("steps", "expressions", "arguments", "terms", "rhs_terms",
                     "predicate", "stages", "seeking_parent"):
            children = getattr(node, attr, None)
            if isinstance(children, (list, tuple)):
                for child in children:
                    if isinstance(child, Parser.Symbol):
                        stack.append(child)
                    elif hasattr(child, "expr") and isinstance(child.expr, Parser.Symbol):
                        stack.append(child.expr)
        for attr in ("lhs_object", "rhs_object"):
            pairs = getattr(node, attr, None)
            if isinstance(pairs, (list, tuple)):
                for pair in pairs:
                    if isinstance(pair, (list, tuple)):
                        for child in pair:
                            if isinstance(child, Parser.Symbol):
                                stack.append(child)


def _procedure_name(expr: Parser.Symbol) -> str:
    procedure = getattr(expr, "procedure", None)
    if procedure is None:
        return ""
    kind = getattr(procedure, "type", None)
    if kind == "variable":
        return str(procedure.value)
    if kind == "path" and procedure.steps:
        return str(procedure.steps[0].value)
    return ""


def _is_external(name: str) -> bool:
    return name.lower().startswith(_EXTERNAL_PREFIXES)


def _ancestor_depth(ast: Parser.Symbol) -> int:
    """The deepest run of ``%`` steps in any path (``%.%.model`` is depth 2)."""
    depth = 0
    for node in walk_ast(ast):
        if getattr(node, "type", None) != "path":
            continue
        run = 0
        for step in getattr(node, "steps", ()):
            if getattr(step, "type", None) == "parent":
                run += 1
                depth = max(depth, run)
            else:
                run = 0
    return depth


def _part_depth(ast: Parser.Symbol, paths: Sequence[str]) -> int:
    """The deepest run of same-shape part steps in any path."""
    depth = 0
    for node in walk_ast(ast):
        if getattr(node, "type", None) != "path":
            continue
        run = 0
        for step in getattr(node, "steps", ()):
            if getattr(step, "value", None) in paths:
                run += 1
                depth = max(depth, run)
            else:
                run = 0
    return depth


def _eager_parent_reads(ast: Parser.Symbol, contract: Contract, field: str,
                        paths: Sequence[str]) -> List[str]:
    """Find parent reads of a field that happen before the child's own check.

    The new rule may pass the parent's cost code into a local function (a
    function argument is evaluated eagerly at the call site), so even a child
    with its own cost code first reads the parent's. When a price class only
    permits the own source, that eager read is a forbidden early cost code. The
    read is excused only when the same expression also reads the child's own
    field first and guards the parent value behind a miss check.
    """
    findings: List[str] = []
    for node in walk_ast(ast):
        if getattr(node, "type", None) != "function":
            continue
        name = _procedure_name(node)
        if not name or _is_external(name):
            continue
        arguments = list(getattr(node, "arguments", ()) or ())
        if not arguments:
            continue
        for argument in arguments:
            parent_path = _parent_path(argument)
            if parent_path is None or not any(
                    step_type == "parent" for step_type in parent_path):
                continue
            reads_field = any(getattr(step, "type", None) == "name" and step.value == field
                              for step in getattr(argument, "steps", ()))
            if not reads_field:
                continue
            for price_class, sources in contract.price_classes.items():
                allowed = sources.get(field, ())
                if SOURCE_INHERITED in allowed or SOURCE_OWN not in allowed:
                    continue
                if _guarded_by_own_check(ast, field):
                    continue
                findings.append(
                    "rule passes the parent's %s into `%s` before the child's own value, "
                    "but price class %r only allows own" % (field, name, price_class))
    return findings


def _parent_path(argument: Any) -> Optional[str]:
    """The first step of a path argument if it reaches an ancestor, else None."""
    if getattr(argument, "type", None) != "path":
        return None
    steps = list(getattr(argument, "steps", ()))
    if not steps:
        return None
    if getattr(steps[0], "type", None) != "parent":
        return None
    if len(steps) > 1 and getattr(steps[1], "type", None) == "name":
        return [getattr(step, "type", None) for step in steps[:2]]
    return [getattr(steps[0], "type", None)]


def _guarded_by_own_check(ast: Parser.Symbol, field: str) -> bool:
    """Whether some conditional tests the child's own field before using the parent."""
    for node in walk_ast(ast):
        if getattr(node, "type", None) != "condition":
            continue
        condition = getattr(node, "condition", None)
        then = getattr(node, "then", None)
        reads_own = any(getattr(item, "value", None) == field
                        for item in walk_ast(condition))
        if reads_own and _contains_external(then):
            continue
        if reads_own and then is not None:
            return True
    return False


def _contains_external(node: Any) -> bool:
    for item in walk_ast(node):
        if getattr(item, "type", None) == "function" and _is_external(_procedure_name(item)):
            return True
    return False


def audit_rule(rule: Any, contract: Contract, paths: Sequence[str] = ("parts",)) -> RuleAudit:
    """Statically decide whether a rule can be copied into the contract."""
    ast = build_rule(rule).ast
    audit = RuleAudit()
    calls = []
    for node in walk_ast(ast):
        if getattr(node, "type", None) == "function":
            name = _procedure_name(node)
            if name:
                calls.append(name)
                if _is_external(name):
                    audit.external_calls.append(name)
    audit.calls = sorted(set(calls))
    if audit.external_calls:
        audit.portable = False
        audit.reasons.append("rule calls an external service: %s" %
                             ", ".join(sorted(set(audit.external_calls))))
    audit.ancestor_depth = _ancestor_depth(ast)
    if audit.ancestor_depth > contract.max_part_depth:
        audit.portable = False
        audit.reasons.append("ancestor depth %d exceeds contract limit %d" %
                             (audit.ancestor_depth, contract.max_part_depth))
    audit.part_depth = _part_depth(ast, paths)
    if audit.part_depth > contract.max_part_depth:
        audit.portable = False
        audit.reasons.append("part nesting %d exceeds contract limit %d" %
                             (audit.part_depth, contract.max_part_depth))
    reads = sorted({str(node.value) for node in walk_ast(ast)
                    if getattr(node, "type", None) == "name" and node.value in contract.fields})
    audit.fields_read = reads
    eager = []
    for field in reads:
        eager.extend(_eager_parent_reads(ast, contract, field, paths))
    if eager:
        audit.portable = False
        for reason in sorted(set(eager)):
            if reason not in audit.reasons:
                audit.reasons.append(reason)
    return audit


# ---------------------------------------------------------------------------
# source tracking
# ---------------------------------------------------------------------------

@dataclass
class BindingEvent:
    rule: str
    sequence: int
    name: str
    source: str
    value: Any
    position: int
    text: str = ""


@dataclass
class SourceChange:
    """A binding whose assignment changed where its value came from."""

    rule: str
    binding: str
    sequence: int
    before: Optional[str]
    after: str
    input: str
    allowed: Tuple[str, ...]
    approved: bool
    text: str = ""

    def describe(self) -> str:
        origin = "unbound" if self.before is None else self.before
        verdict = "allowed" if self.approved else "not allowed"
        text = ("%s rule, binding $%s (event #%d) changed %s -> %s while replaying %s; %s for this price class"
                % (self.rule, self.binding, self.sequence, origin, self.after, self.input, verdict))
        if self.text:
            text += " [" + self.text + "]"
        return text


_SOURCE_BY_TYPE = {
    "parent": SOURCE_INHERITED,
    "variable": SOURCE_ARGUMENT,
}


def _ast_source(node: Any, environment: Dict[str, str]) -> Optional[str]:
    """Best-effort static source of an expression, or None if unknown.

    ``environment`` maps a bound variable name to the source it was given by an
    earlier binding in the same rule, so a chain such as ``$par := %`` followed
    by ``$x := $par.costCode`` still reads as inherited.
    """
    if node is None:
        return None
    kind = getattr(node, "type", None)
    if kind in _SOURCE_BY_TYPE:
        return _SOURCE_BY_TYPE[kind]
    if kind == "path":
        steps = list(getattr(node, "steps", ()))
        for step in steps:
            if getattr(step, "type", None) == "parent":
                return SOURCE_INHERITED
        if steps and getattr(steps[0], "type", None) == "variable":
            name = str(getattr(steps[0], "value", ""))
            if not name:
                # the context value "$": the current part, i.e. its own value
                return SOURCE_OWN
            if len(steps) > 1 and getattr(steps[1], "type", None) == "name":
                # a field read through a passed-in part
                return environment.get(name, SOURCE_INHERITED)
            return environment.get(name, SOURCE_ARGUMENT)
        return SOURCE_OWN
    if kind in ("function", "apply", "partial"):
        return SOURCE_ARGUMENT
    if kind == "block":
        expressions = list(getattr(node, "expressions", ()))
        local = dict(environment)
        resolved = None
        for expression in expressions:
            if getattr(expression, "type", None) == "bind":
                name = str(getattr(getattr(expression, "lhs", None), "value", ""))
                local[name] = _ast_source(getattr(expression, "rhs", None), local) or SOURCE_OWN
            else:
                resolved = _ast_source(expression, local)
        return resolved
    if kind == "condition":
        then = _ast_source(getattr(node, "then", None), environment)
        otherwise = _ast_source(getattr(node, "_else", None), environment)
        if then and otherwise and then == otherwise:
            return then
        # the branch actually taken is resolved from the bound value afterwards
        return None
    return None


def _render(expr: Any) -> str:
    """Render one bind expression's source text for the report."""
    if expr is None:
        return ""
    source = getattr(getattr(expr, "_outer_instance", None), "source", None)
    if not source:
        return ""
    # The bind node's position is just past ":=". The variable starts two
    # characters before it; the right-hand side starts at the first non-space
    # after ":=".
    end_operator = int(getattr(expr, "position", 0) or 0)
    begin = max(0, end_operator - 1)
    while begin > 0 and source[begin] != "$":
        begin -= 1
    start_rhs = end_operator + 1
    while start_rhs < len(source) and source[start_rhs] in " \t\n\r":
        start_rhs += 1
    end = _expression_end(source, start_rhs)
    text = source[begin:end].strip()
    # collapse runs of whitespace/newlines for a one-line report
    return " ".join(text.split())


def _expression_end(source: str, start: int) -> int:
    """Find the end of the expression that starts at `start`."""
    depth = 0
    quote = ""
    index = start
    while index < len(source):
        char = source[index]
        if quote:
            if char == quote and source[index - 1] != "\\":
                quote = ""
        elif char in "\"'":
            quote = char
        elif char in "([{":
            depth += 1
        elif char in ")]}":
            if depth == 0:
                return index
            depth -= 1
        elif char in ",;" and depth == 0:
            return index
        index += 1
    return index


def _reads_own_name(rhs: Any, name: str) -> bool:
    """Whether the right-hand side reads the variable currently being bound."""
    for node in walk_ast(rhs):
        if getattr(node, "type", None) == "variable" and str(node.value) == name:
            return True
    return False


class SourceTracker:
    """Collects binding events and reports which binding changed a source.

    Install as the engine observer (``Jsonata.set_binding_observer``). Bindings
    are resolved against the rule's own earlier bindings: ``$par := %`` fixes the
    source of ``$par`` to inherited, so a later ``$x := $par.costCode`` is also
    inherited rather than mistaken for an own field. A rule that binds a value
    once and later re-binds the same name from a different place is reported with
    the rule, the binding's order and the before/after sources.
    """

    def __init__(self, contract: Optional[Contract] = None, rule: str = ""):
        self.contract = contract
        self.rule = rule
        self.events: List[BindingEvent] = []
        self.input = ""

    def __call__(self, event: Dict[str, Any]) -> None:
        if event.get("kind") != "bind":
            return
        expr = event.get("expr")
        rhs = getattr(expr, "rhs", None) if expr is not None else None
        value = event.get("value")
        name = str(event.get("name"))
        environment = {past.name: past.source for past in self.events}
        source = _ast_source(rhs, environment)
        if _reads_own_name(rhs, name) and name in environment:
            # the right-hand side conditionally re-reads the very binding it is
            # updating (``$x := cond ? $x : other``): the value it keeps comes
            # from that earlier binding, so its source is unchanged
            source = environment[name]
        if source is None:
            source = self._source_by_value(value)
        self.events.append(BindingEvent(
            rule=self.rule,
            sequence=len(self.events) + 1,
            name=str(event.get("name")),
            source=source or SOURCE_OWN,
            value=value,
            position=int(getattr(expr, "position", 0) or 0),
            text=_render(expr),
        ))

    def _source_by_value(self, value: Any) -> Optional[str]:
        """Resolve an ambiguous branch by the value it actually bound.

        When the right-hand side is a conditional whose branches read from
        different sources, the bound value matching an earlier binding tells
        which source was taken.
        """
        def plain(candidate: Any) -> bool:
            return _is_null(candidate) or isinstance(candidate, (str, int, float, bool, dict, list))

        if not plain(value):
            return None
        matches = [past.source for past in self.events
                   if plain(past.value) and _same_value(past.value, value)]
        if matches and all(source == matches[0] for source in matches):
            return matches[0]
        return None

    def reset(self, input: str = "", rule: Optional[str] = None) -> None:
        if rule is not None:
            self.rule = rule
        self.events = []
        self.input = input

    def changes(self, price_class: Optional[str] = None) -> List[SourceChange]:
        """Report each rebinding that moved a source, plus disallowed first binds.

        The first binding fixes the source; a later binding of the same name
        that draws from a different place is the one "that changed the source".
        A binding that draws from a source the price class does not allow is
        flagged even when it is the first one.
        """
        changes = []
        previous: Dict[str, str] = {}
        for event in self.events:
            before = previous.get(event.name)
            allowed: Tuple[str, ...] = ()
            if self.contract is not None and price_class is not None:
                allowed = self.contract.allowed_sources(price_class, event.name)
            approved = True if not allowed else event.source in allowed
            moved = before is not None and before != event.source
            if moved or (before is None and not approved):
                changes.append(SourceChange(
                    rule=self.rule, binding=event.name, sequence=event.sequence,
                    before=before, after=event.source, input=self.input,
                    allowed=allowed, approved=approved, text=event.text))
            previous[event.name] = event.source
        return changes


# ---------------------------------------------------------------------------
# reuse decision
# ---------------------------------------------------------------------------

@dataclass
class Divergence:
    """One replayed input on which the two rules disagree."""

    input: str
    nodes: int
    old_outcome: Outcome
    new_outcome: Outcome
    old_value: Any
    new_value: Any
    kind: str
    details: List[str] = field(default_factory=list)
    source_changes: List[SourceChange] = field(default_factory=list)
    contract_violation: Optional[str] = None
    old_source_changes: List[SourceChange] = field(default_factory=list)
    new_source_changes: List[SourceChange] = field(default_factory=list)
    quoted: bool = False

    def describe(self) -> str:
        text = ("%s (%d nodes): old=%s, new=%s" %
                (self.input, self.nodes, self.old_outcome.value, self.new_outcome.value))
        if self.details:
            text += "; " + "; ".join(self.details)
        for change in self.source_changes:
            text += "\n  - " + change.describe()
        return text


@dataclass
class ReuseVerdict:
    """The reuse decision for one contract."""

    contract: str
    applicable: bool
    old_audit: RuleAudit
    new_audit: RuleAudit
    equal_on_quoted: bool
    divergences: List[Divergence]
    minimal: Optional[Divergence]
    notes: List[str] = field(default_factory=list)

    def differences(self) -> Dict[str, str]:
        return {divergence.input: divergence.describe() for divergence in self.divergences}


def _distinct_candidate(inputs: Sequence[Tuple[str, Any]]) -> List[Tuple[str, Any]]:
    """Inputs that only look at parts already quoted.

    These are the common baseline: quoted incoming parts whose own labels are
    already present. The old and new rules must agree on them before either one
    can be reused for the trickier unquoted or nested cases.
    """
    selected = []

    def quoted(value: Any) -> bool:
        if isinstance(value, Mapping):
            if value.get("quoted") is False:
                return False
            if value.get("partKind") not in (None, "quoted"):
                return False
            # a part that carries children has moved past the plain baseline
            if value.get("parts"):
                return False
            return all(quoted(item) for key, item in value.items() if key != "parts")
        if isinstance(value, (list, tuple)):
            return all(quoted(item) for item in value)
        return True

    for label, data in inputs:
        if quoted(data):
            selected.append((label, data))
    return selected


def _parse_inputs(inputs: Any) -> List[Tuple[str, Any]]:
    """Accept a sequence of (label, data) or a mapping label -> data."""
    if isinstance(inputs, Mapping):
        return [(str(label), data) for label, data in inputs.items()]
    parsed = []
    for index, item in enumerate(inputs):
        if isinstance(item, (list, tuple)) and len(item) == 2:
            parsed.append((str(item[0]), item[1]))
        elif isinstance(item, Mapping) and "data" in item:
            parsed.append((str(item.get("label", "input-%d" % index)), item["data"]))
        else:
            parsed.append(("input-%d" % index, item))
    return parsed


def decide_reuse(old_rule: Any, new_rule: Any, contract: Contract,
                 inputs: Any, paths: Sequence[str] = ("parts",)) -> ReuseVerdict:
    """Decide whether the new rule's expressions can be copied into the contract.

    Both rules are audited, replayed on the candidate inputs, and compared. If a
    replay triggers a different tier or an unapproved value, the input with the
    fewest nodes is selected (the root, every container, scalar and explicit null
    each count one node); ties keep the first in the given order. Each divergence
    carries the binding that changed a value's source.
    """
    contract.validate()
    candidates = _parse_inputs(inputs)

    old_audit = audit_rule(old_rule, contract, paths)
    new_audit = audit_rule(new_rule, contract, paths)

    tracker = SourceTracker(contract)
    divergences: List[Divergence] = []
    quoted_labels = {label for label, _ in _distinct_candidate(candidates)}

    for label, data in candidates:
        price_class = data.get("priceClass") if isinstance(data, Mapping) else None
        # replay the old rule alone for its source changes, then the new rule
        tracker.reset(label, "old")
        old_raw = evaluate_rule(old_rule, data, observer=tracker)
        old_outcome, old_value = classify(old_raw)
        old_changes = tracker.changes(price_class)
        tracker.reset(label, "new")
        new_raw = evaluate_rule(new_rule, data, observer=tracker)
        new_outcome, new_value = classify(new_raw)
        new_changes = tracker.changes(price_class)

        differ = _diff(old_outcome, old_value, new_outcome, new_value)
        violation = _contract_violation(new_value, contract, price_class)
        if violation is not None:
            differ = (differ + [violation]) if differ else [violation]
        tier = _tier_change(old_value, new_value, contract)
        if tier is not None:
            differ = differ + [tier]
        if not differ:
            continue
        # the binding that changed the source is attributed to the rule whose
        # own result moved: the new rule unless only the old one is unapproved.
        culprit = new_changes
        if not culprit and not old_allowed(old_changes):
            culprit = old_changes
        if not culprit:
            culprit = old_changes
        divergences.append(Divergence(
            input=label,
            nodes=count_nodes(data),
            old_outcome=old_outcome,
            new_outcome=new_outcome,
            old_value=old_value,
            new_value=new_value,
            kind=_kind(old_outcome, new_outcome),
            details=differ,
            source_changes=culprit,
            contract_violation=violation,
            old_source_changes=old_changes,
            new_source_changes=new_changes,
            quoted=label in quoted_labels,
        ))

    minimal = min(divergences, key=lambda divergence: divergence.nodes) if divergences else None

    equal_on_quoted = not any(divergence.quoted for divergence in divergences)

    notes = []
    if not old_audit.portable:
        notes.extend("old rule: " + reason for reason in old_audit.reasons)
    if not new_audit.portable:
        notes.extend("new rule: " + reason for reason in new_audit.reasons)
    if not equal_on_quoted:
        notes.append("rules already differ on inputs that only contain quoted parts")

    return ReuseVerdict(
        contract=contract.name,
        applicable=old_audit.portable and new_audit.portable and not divergences,
        old_audit=old_audit,
        new_audit=new_audit,
        equal_on_quoted=equal_on_quoted,
        divergences=divergences,
        minimal=minimal,
        notes=notes,
    )


def _jsonable(value: Any) -> Any:
    """Convert a value for comparison, mapping JSONata null to Python None."""
    if _is_null(value):
        return None
    if isinstance(value, dict):
        return {key: _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    return value


def _same_value(left: Any, right: Any) -> bool:
    return json.dumps(_jsonable(left), sort_keys=True, ensure_ascii=False) == \
        json.dumps(_jsonable(right), sort_keys=True, ensure_ascii=False)


def _diff(old_outcome: Outcome, old_value: Any,
          new_outcome: Outcome, new_value: Any) -> List[str]:
    """Say what actually differs: outcome, a different tier, or an unapproved value."""
    details = []
    if old_outcome != new_outcome:
        details.append("outcome %s vs %s" % (old_outcome.value, new_outcome.value))
    if old_outcome.has_value and new_outcome.has_value and not _same_value(old_value, new_value):
        details.append("value differs")
    return details


def old_allowed(changes: Sequence[SourceChange]) -> bool:
    """Whether every reported source change stayed inside the price class."""
    return all(change.approved for change in changes)


def _kind(old: Outcome, new: Outcome) -> str:
    if Outcome.ERROR in (old, new):
        other = new if old == Outcome.ERROR else old
        return "error-vs-" + other.value
    if Outcome.UNDEFINED in (old, new):
        other = new if old == Outcome.UNDEFINED else old
        return "undefined-vs-" + other.value
    if Outcome.NEGATIVE in (old, new):
        other = new if old == Outcome.NEGATIVE else old
        return "negative-vs-" + other.value
    return "value-differs"


def _tier_change(old_value: Any, new_value: Any, contract: Contract) -> Optional[str]:
    """Say when the two rules land on different tiers or a pending-tier value."""
    if not isinstance(old_value, Mapping) or not isinstance(new_value, Mapping):
        return None
    for key in ("tier", "priceClass", "code"):
        spec = contract.field(key)
        if spec is None:
            continue
        before, after = old_value.get(key), new_value.get(key)
        if before != after:
            return "%s changed %r -> %r" % (key, before, after)
    return None


def _contract_violation(value: Any, contract: Contract,
                        price_class: Optional[str]) -> Optional[str]:
    """Which contract clause a value violates, if any."""
    if not isinstance(value, Mapping):
        return None
    for key in ("tier", "code", "costCode", "model"):
        spec = contract.field(key)
        if spec is None or _is_null(value.get(key)):
            continue
        if not spec.admits(value[key]):
            return "%s %r is outside the allowed domain %r" % (
                key, value[key], list(spec.values))
    if price_class and price_class not in contract.price_classes:
        return "price class %r is not in the contract" % price_class
    return None

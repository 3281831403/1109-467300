"""Safe, whitelisted rule language for archive receipt conditions.

The only allowed rule constructs are:

* ``and`` / ``or`` boolean composition;
* field-value equality (``field == literal``);
* explicit null tests (``field is_null`` / ``field is null``).

Rules are authored as structured data (JSON-style dictionaries or XML
elements) and parsed into a small AST.  A restricted recursive-descent
parser also accepts the same grammar as plain text inside an ODM
``FormalExpression`` (for example ``STATUS == 'complete' AND TYPE == 'batch'``).
There is deliberately **no** ``eval``/``exec``/compile path: any text that
does not match the grammar raises :class:`RuleParseError` and the referencing
binding is reported as unsupported instead of executing arbitrary strings.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Optional, Sequence

from .tri import Cell, CellKind, Tri, tri_and, tri_or

#: FormalExpression ``Context`` value marking the structured archive rule AST.
ARCHIVE_RULE_CONTEXT = "archive-rule-ast"

_FIELD_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.\-]*$")
_NUMBER_RE = re.compile(r"^-?\d+(?:\.\d+)?$")


class RuleParseError(ValueError):
    """Raised when a rule expression uses anything outside the whitelist."""


# ---------------------------------------------------------------------------
# AST
# ---------------------------------------------------------------------------


class Node:
    """Base class for whitelisted rule nodes."""

    def fields(self) -> tuple[str, ...]:
        return ()

    def to_dict(self) -> dict[str, Any]:  # pragma: no cover - overridden
        raise NotImplementedError


@dataclass(frozen=True)
class And(Node):
    terms: tuple[Node, ...] = field(default_factory=tuple)

    def fields(self) -> tuple[str, ...]:
        return _union_fields(term.fields() for term in self.terms)

    def to_dict(self) -> dict[str, Any]:
        return {"and": [term.to_dict() for term in self.terms]}


@dataclass(frozen=True)
class Or(Node):
    terms: tuple[Node, ...] = field(default_factory=tuple)

    def fields(self) -> tuple[str, ...]:
        return _union_fields(term.fields() for term in self.terms)

    def to_dict(self) -> dict[str, Any]:
        return {"or": [term.to_dict() for term in self.terms]}


@dataclass(frozen=True)
class Eq(Node):
    field: str
    value: Any

    def fields(self) -> tuple[str, ...]:
        return (self.field,)

    def to_dict(self) -> dict[str, Any]:
        return {"eq": {"field": self.field, "value": self.value}}


@dataclass(frozen=True)
class IsNull(Node):
    field: str

    def fields(self) -> tuple[str, ...]:
        return (self.field,)

    def to_dict(self) -> dict[str, Any]:
        return {"is_null": {"field": self.field}}


def _union_fields(groups) -> tuple[str, ...]:
    seen: list[str] = []
    for group in groups:
        for name in group:
            if name not in seen:
                seen.append(name)
    return tuple(seen)


# ---------------------------------------------------------------------------
# Evaluation
# ---------------------------------------------------------------------------

FieldResolver = Callable[[str], Optional[str]]


@dataclass(frozen=True)
class LeafCheck:
    """The observed state of one field leaf while evaluating a rule."""

    field: str
    resolved_key: Optional[str]
    state: str
    value: Optional[str]
    result: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "field": self.field,
            "item_oid": self.resolved_key,
            "state": self.state,
            "value": self.value,
            "result": self.result,
        }


def _cell_for(cells: Mapping[str, Cell], resolved_key: Optional[str]) -> Cell:
    if resolved_key is None:
        return Cell.absent()
    cell = cells.get(resolved_key)
    if cell is None:
        return Cell.absent()
    return cell


def eval_leaf_eq(node: Eq, cells: Mapping[str, Cell], resolve: FieldResolver) -> tuple[Tri, LeafCheck]:
    key = resolve(node.field)
    cell = _cell_for(cells, key)
    if cell.kind is CellKind.ABSENT:
        result = Tri.UNKNOWN
    elif cell.kind is CellKind.NULL:
        # An explicit null never equals a concrete comparison literal.
        result = Tri.FALSE
    else:
        result = Tri.TRUE if str(cell.value) == str(node.value) else Tri.FALSE
    check = LeafCheck(node.field, key, cell.kind.value, cell.value, result.value)
    return result, check


def eval_leaf_is_null(node: IsNull, cells: Mapping[str, Cell], resolve: FieldResolver) -> tuple[Tri, LeafCheck]:
    key = resolve(node.field)
    cell = _cell_for(cells, key)
    if cell.kind is CellKind.ABSENT:
        # A record/column that was never read stays pending.
        result = Tri.UNKNOWN
    elif cell.kind is CellKind.NULL:
        result = Tri.TRUE
    else:
        result = Tri.FALSE
    check = LeafCheck(node.field, key, cell.kind.value, cell.value, result.value)
    return result, check


def evaluate_node(
    node: Node,
    cells: Mapping[str, Cell],
    resolve: FieldResolver,
) -> tuple[Tri, list[LeafCheck]]:
    """Evaluate an AST against one instance row's cells.

    Returns the three-valued result and a flat list of leaf observations
    used for the audit trail.
    """
    if isinstance(node, Eq):
        tri, check = eval_leaf_eq(node, cells, resolve)
        return tri, [check]
    if isinstance(node, IsNull):
        tri, check = eval_leaf_is_null(node, cells, resolve)
        return tri, [check]
    if isinstance(node, And):
        checks: list[LeafCheck] = []
        values: list[Tri] = []
        for term in node.terms:
            sub, sub_checks = evaluate_node(term, cells, resolve)
            values.append(sub)
            checks.extend(sub_checks)
        return tri_and(*values), checks
    if isinstance(node, Or):
        checks = []
        values = []
        for term in node.terms:
            sub, sub_checks = evaluate_node(term, cells, resolve)
            values.append(sub)
            checks.extend(sub_checks)
        return tri_or(*values), checks
    raise RuleParseError(f"unsupported rule node: {type(node).__name__}")  # pragma: no cover


# ---------------------------------------------------------------------------
# Structured dictionary parsing (catalog JSON / embedded FormalExpression JSON)
# ---------------------------------------------------------------------------

_BOOL_KEYS = {
    "and": "and",
    "all": "and",
    "AND": "and",
    "And": "and",
    "or": "or",
    "any": "or",
    "OR": "or",
    "Or": "or",
}
_NULL_KEYS = {"is_null", "isNull", "isnull", "IsNull"}
_EQ_KEYS = {"eq", "equals", "equal"}


def _validate_field_name(name: Any) -> str:
    if not isinstance(name, str) or not _FIELD_RE.match(name):
        raise RuleParseError(f"invalid or unregistered field reference: {name!r}")
    return name


def expression_from_dict(spec: Any) -> Node:
    """Build an AST from a whitelisted JSON-style expression dictionary."""
    if isinstance(spec, Node):
        return spec
    if not isinstance(spec, dict):
        raise RuleParseError(f"expression must be an object, got {type(spec).__name__}")
    if len(spec) != 1:
        raise RuleParseError(
            f"expression node must declare exactly one operator, got keys {sorted(spec)!r}"
        )
    (key, payload), = spec.items()
    if key in _BOOL_KEYS:
        if not isinstance(payload, list) or not payload:
            raise RuleParseError(f"'{key}' requires a non-empty list of sub-expressions")
        terms = tuple(expression_from_dict(item) for item in payload)
        return And(terms) if _BOOL_KEYS[key] == "and" else Or(terms)
    if key in _NULL_KEYS:
        field_name = _payload_field(payload, key)
        return IsNull(field=_validate_field_name(field_name))
    if key in _EQ_KEYS:
        if not isinstance(payload, dict):
            raise RuleParseError(f"'{key}' requires an object with 'field' and 'value'")
        field_name = _validate_field_name(payload.get("field"))
        if "value" not in payload:
            raise RuleParseError("equality rule requires 'value'")
        value = payload["value"]
        if value is None:
            raise RuleParseError("equality with null is not allowed; use an explicit is_null rule")
        if isinstance(value, (dict, list)):
            raise RuleParseError("equality value must be a scalar literal")
        return Eq(field=field_name, value=value)
    raise RuleParseError(
        f"unsupported expression operator {key!r}; only and/or, field equality and is_null are allowed"
    )


def _payload_field(payload: Any, operator: str) -> Any:
    if isinstance(payload, str):
        return payload
    if isinstance(payload, dict):
        return payload.get("field")
    raise RuleParseError(f"'{operator}' requires a field name or {{'field': ...}} object")


def expression_from_json_text(text: str) -> Optional[Node]:
    """Parse a JSON AST payload embedded in a FormalExpression.

    Returns ``None`` when the text is not JSON or is a JSON envelope that
    does not contain an expression.
    """
    import json

    try:
        payload = json.loads(text)
    except (ValueError, TypeError):
        return None
    if isinstance(payload, dict) and ("expression" in payload or "expr" in payload):
        inner = payload.get("expression", payload.get("expr"))
        return expression_from_dict(inner)
    if isinstance(payload, dict) and any(
        k in payload for k in set(_BOOL_KEYS) | _NULL_KEYS | _EQ_KEYS
    ):
        return expression_from_dict(payload)
    return None


def expression_to_dict(node: Node) -> dict[str, Any]:
    return node.to_dict()


# ---------------------------------------------------------------------------
# Restricted text parser (safe alternative for FormalExpression text)
# ---------------------------------------------------------------------------

_TOKEN_RE = re.compile(
    r"""
    \s*(?:
        (?P<lparen>\() | (?P<rparen>\)) |
        (?P<op>==|=) |
        (?P<string>'(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*") |
        (?P<number>-?\d+(?:\.\d+)?) |
        (?P<word>[A-Za-z_][A-Za-z0-9_.\-]*)
    )
    """,
    re.VERBOSE,
)


@dataclass
class _Token:
    kind: str
    text: str
    pos: int


def _tokenize_rule_text(text: str) -> list[_Token]:
    tokens: list[_Token] = []
    pos = 0
    while pos < len(text):
        match = _TOKEN_RE.match(text, pos)
        if not match:
            snippet = text[pos : pos + 20]
            raise RuleParseError(f"unsupported syntax near {snippet!r}; only and/or, '=', 'is null' and parentheses are allowed")
        if match.end() == pos:
            raise RuleParseError("empty token while parsing rule")
        kind = match.lastgroup or "word"
        raw = match.group(kind)
        tokens.append(_Token(kind=kind, text=raw, pos=pos))
        pos = match.end()
    return tokens


class _SafeRuleParser:
    """Recursive-descent parser producing the whitelisted AST.

    The grammar is intentionally tiny::

        expr     := or_expr
        or_expr  := and_expr ('or' and_expr)*
        and_expr := unary ('and' unary)*
        unary    := '(' expr ')' | predicate
        predicate := WORD ('is' 'null' | '=' literal)
        literal  := STRING | NUMBER | WORD
    """

    def __init__(self, text: str) -> None:
        self.tokens = _tokenize_rule_text(text)
        self.index = 0

    def parse(self) -> Node:
        if not self.tokens:
            raise RuleParseError("empty rule expression")
        node = self._parse_or()
        if self.index != len(self.tokens):
            leftover = self.tokens[self.index]
            raise RuleParseError(f"unexpected trailing token {leftover.text!r} in rule")
        return node

    def _peek(self) -> Optional[_Token]:
        return self.tokens[self.index] if self.index < len(self.tokens) else None

    def _next(self) -> _Token:
        token = self._peek()
        if token is None:
            raise RuleParseError("unexpected end of rule expression")
        self.index += 1
        return token

    @staticmethod
    def _is_word(token: Optional[_Token], value: str) -> bool:
        return token is not None and token.kind == "word" and token.text.lower() == value

    def _parse_or(self) -> Node:
        terms = [self._parse_and()]
        while self._is_word(self._peek(), "or"):
            self._next()
            terms.append(self._parse_and())
        return terms[0] if len(terms) == 1 else Or(tuple(terms))

    def _parse_and(self) -> Node:
        terms = [self._parse_unary()]
        while self._is_word(self._peek(), "and"):
            self._next()
            terms.append(self._parse_unary())
        return terms[0] if len(terms) == 1 else And(tuple(terms))

    def _parse_unary(self) -> Node:
        token = self._peek()
        if token is not None and token.kind == "lparen":
            self._next()
            node = self._parse_or()
            closing = self._next()
            if closing.kind != "rparen":
                raise RuleParseError("missing closing parenthesis in rule")
            return node
        return self._parse_predicate()

    def _parse_predicate(self) -> Node:
        field_token = self._next()
        if field_token.kind != "word" or field_token.text.lower() in {"and", "or", "is", "null"}:
            raise RuleParseError(f"expected a field name, got {field_token.text!r}")
        field_name = _validate_field_name(field_token.text)
        lookahead = self._peek()
        if self._is_word(lookahead, "is"):
            self._next()
            null_token = self._next()
            if not self._is_word(null_token, "null"):
                raise RuleParseError("only 'is null' is supported after a field name")
            return IsNull(field=field_name)
        if lookahead is not None and lookahead.kind == "op":
            self._next()
            literal = self._next()
            value = self._literal_value(literal)
            return Eq(field=field_name, value=value)
        raise RuleParseError(
            f"field {field_name!r} must be followed by '=' literal or 'is null'; "
            "other operators are not supported"
        )

    @staticmethod
    def _literal_value(token: _Token) -> Any:
        if token.kind == "string":
            text = token.text[1:-1]
            return text.replace("\\'", "'").replace('\\"', '"').replace("\\\\", "\\")
        if token.kind == "number":
            return float(token.text) if "." in token.text else int(token.text)
        if token.kind == "word":
            if token.text.lower() == "null":
                raise RuleParseError("use an explicit 'is null' test instead of equality with null")
            if token.text.lower() in {"true", "false"}:
                return token.text.lower() == "true"
            return token.text
        raise RuleParseError(f"unsupported literal {token.text!r}")


def parse_rule_text(text: str) -> Node:
    """Parse a restricted plain-text rule into the safe AST.

    Raises :class:`RuleParseError` for anything outside the whitelist.
    """
    return _SafeRuleParser(text).parse()


def parse_expression_any(text: str) -> Node:
    """Parse a FormalExpression body: structured JSON first, then safe text."""
    node = expression_from_json_text(text)
    if node is not None:
        return node
    stripped = text.strip()
    if not stripped:
        raise RuleParseError("empty rule expression")
    return parse_rule_text(stripped)


def collect_fields(nodes: Sequence[Node]) -> tuple[str, ...]:
    seen: list[str] = []
    for node in nodes:
        for name in node.fields():
            if name not in seen:
                seen.append(name)
    return tuple(seen)

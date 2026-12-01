"""Safe interpretation of the small predicate subset used in switch/run.

The preview never executes pipeline steps. It does, however, need to reason
about declarative condition expressions such as the ``case`` of a switch or a
step's ``run``/``skip`` decorator.

Real pipelines express these either as ordinary substitution keys
(``run: '{my_flag}'``) or as ``!py`` expressions
(``case: !py kind == 'local'``). Only a tightly whitelisted, side-effect free
subset of python expression syntax is interpreted here:

- names (resolved from context)
- constants
- comparisons: ``==``, ``!=``, ``in``, ``not in`` and the ordering operators
- boolean operators: ``and``, ``or``, ``not``
- constant subscripts such as ``mydict['key']``

Anything else - calls, attribute access, comprehensions and so on - is refused
and reported as an expression that cannot be analyzed. No ``eval``/``exec``
ever runs.
"""
from __future__ import annotations

import ast

# tri-state logic sentinels
TRUE = True
FALSE = False
UNKNOWN = None

_ALLOWED_COMPARE_OPS = (ast.Eq, ast.NotEq, ast.In, ast.NotIn,
                        ast.Lt, ast.LtE, ast.Gt, ast.GtE)


class UnanalyzableExpression(Exception):
    """Raised when an expression uses syntax outside the safe subset."""


class SafePredicate:
    """A parsed, whitelist-checked predicate expression.

    Evaluates against concrete assignments with three-valued logic (True,
    False or UNKNOWN when a referenced name has no determinate value).
    """

    def __init__(self, expression: str):
        """Parse and validate expression.

        Args:
            expression: python expression source, e.g. "kind == 'local'".
        """
        self.expression = expression
        try:
            parsed = ast.parse(expression, mode='eval')
        except SyntaxError as err:
            raise UnanalyzableExpression(
                f"could not parse expression {expression!r}: {err}") from err

        self._validate(parsed.body)
        self._tree = parsed.body

    def _validate(self, node):
        if isinstance(node, ast.BoolOp):
            for value in node.values:
                self._validate(value)
        elif isinstance(node, ast.UnaryOp):
            if not isinstance(node.op, ast.Not):
                raise UnanalyzableExpression(
                    f"only 'not' unary operators are allowed in "
                    f"{self.expression!r}")
            self._validate(node.operand)
        elif isinstance(node, ast.Compare):
            if not all(isinstance(op, _ALLOWED_COMPARE_OPS)
                       for op in node.ops):
                raise UnanalyzableExpression(
                    f"unsupported comparison operator in {self.expression!r}")
            self._validate(node.left)
            for comparator in node.comparators:
                self._validate(comparator)
        elif isinstance(node, ast.Name):
            return
        elif isinstance(node, ast.Constant):
            return
        elif isinstance(node, ast.Subscript):
            # only constant indexes are safe - no dynamic expressions
            self._validate(node.value)
            slice_node = node.slice
            if isinstance(slice_node, ast.Index):  # pragma: no cover py<3.9
                slice_node = slice_node.value
            if not isinstance(slice_node, ast.Constant):
                raise UnanalyzableExpression(
                    f"only constant subscripts are allowed in "
                    f"{self.expression!r}")
        elif isinstance(node, (ast.List, ast.Tuple, ast.Set)):
            # constant collections are safe, e.g. `x in ['a', 'b']`
            for element in node.elts:
                self._validate(element)
        else:
            raise UnanalyzableExpression(
                f"expression {self.expression!r} uses unsupported syntax "
                f"{type(node).__name__}; the preview does not execute code.")

    def evaluate(self, assignment):
        """Evaluate the predicate against a concrete assignment.

        Args:
            assignment: mapping of context name to concrete python value.

        Returns:
            True, False or UNKNOWN (None) if a name is missing.
        """
        return self._eval_node(self._tree, assignment)

    def _eval_node(self, node, assignment):
        if isinstance(node, ast.BoolOp):
            values = [self._eval_node(v, assignment) for v in node.values]
            if isinstance(node.op, ast.And):
                if any(v is FALSE for v in values):
                    return FALSE
                return UNKNOWN if any(v is UNKNOWN for v in values) else TRUE
            # Or
            if any(v is TRUE for v in values):
                return TRUE
            return UNKNOWN if any(v is UNKNOWN for v in values) else FALSE

        if isinstance(node, ast.UnaryOp):
            operand = self._eval_node(node.operand, assignment)
            if operand is UNKNOWN:
                return UNKNOWN
            return not operand

        if isinstance(node, ast.Compare):
            left = self._eval_node(node.left, assignment)
            current = left
            for op, comparator_node in zip(node.ops, node.comparators):
                right = self._eval_node(comparator_node, assignment)
                if current is UNKNOWN or right is UNKNOWN:
                    return UNKNOWN
                if not self._compare(op, current, right):
                    return FALSE
                current = right
            return TRUE

        if isinstance(node, ast.Name):
            return assignment.get(node.id, UNKNOWN)

        if isinstance(node, ast.Constant):
            return node.value

        if isinstance(node, ast.Subscript):
            target = self._eval_node(node.value, assignment)
            if target is UNKNOWN:
                return UNKNOWN
            slice_node = node.slice
            if isinstance(slice_node, ast.Index):  # pragma: no cover py<3.9
                slice_node = slice_node.value
            try:
                return target[slice_node.value]
            except (KeyError, IndexError, TypeError):
                return UNKNOWN

        if isinstance(node, ast.List):
            return [self._eval_node(element, assignment)
                    for element in node.elts]
        if isinstance(node, ast.Tuple):
            return tuple(self._eval_node(element, assignment)
                         for element in node.elts)
        if isinstance(node, ast.Set):
            return {self._eval_node(element, assignment)
                    for element in node.elts}

        # validated at construction, so this is defensive only.
        raise UnanalyzableExpression(
            f"unsupported node {type(node).__name__}")  # pragma: no cover

    @staticmethod
    def _compare(op, left, right):
        if isinstance(op, ast.Eq):
            return left == right
        if isinstance(op, ast.NotEq):
            return left != right
        if isinstance(op, ast.In):
            try:
                return left in right
            except TypeError:
                return FALSE
        if isinstance(op, ast.NotIn):
            try:
                return left not in right
            except TypeError:
                return TRUE
        try:
            if isinstance(op, ast.Lt):
                return left < right
            if isinstance(op, ast.LtE):
                return left <= right
            if isinstance(op, ast.Gt):
                return left > right
            if isinstance(op, ast.GtE):
                return left >= right
        except TypeError:
            return FALSE
        raise UnanalyzableExpression(
            f"unsupported comparison {type(op).__name__}")  # pragma: no cover

    def names(self):
        """Return the set of context names referenced by the expression."""
        return {node.id for node in ast.walk(self._tree)
                if isinstance(node, ast.Name)}

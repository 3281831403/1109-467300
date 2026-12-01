"""Symbolic conditions and the constraint solver used by the preview.

A path through the pipeline accumulates a conjunction of clauses. Each clause
pairs a predicate with the boolean result it must evaluate to. Predicates come
from switch ``case`` expressions and step ``run``/``skip`` decorators.

The solver turns a clause conjunction into one concrete assignment that
satisfies it - the "witness" configuration proving a conditional read really is
reachable. It never executes pipeline steps and it only searches the small set
of names that the clauses actually mention, rather than enumerating every
combination of the dozens of line flags a work order may carry.
"""
from __future__ import annotations

from dataclasses import dataclass
from string import Formatter

from pypyr.utils.types import cast_to_bool

from pypyr.preview.safepy import (FALSE,
                                  SafePredicate,
                                  TRUE,
                                  UNKNOWN,
                                  UnanalyzableExpression)


class Predicate:
    """A condition expression evaluated against a concrete assignment."""

    def evaluate(self, assignment):
        """Return TRUE, FALSE or UNKNOWN for the assignment."""
        raise NotImplementedError  # pragma: no cover

    def names(self):
        """Return the context names the predicate depends on."""
        raise NotImplementedError  # pragma: no cover

    def describe(self):
        """Return a human readable rendering of the predicate."""
        raise NotImplementedError  # pragma: no cover


class PyPredicate(Predicate):
    """Wraps a whitelist-checked ``!py`` expression."""

    def __init__(self, expression):
        """Parse expression with the safe predicate parser."""
        self._predicate = SafePredicate(expression)
        self.expression = expression

    def evaluate(self, assignment):
        return self._predicate.evaluate(assignment)

    def names(self):
        return self._predicate.names()

    def describe(self):
        return f'!py {self.expression}'


class FormatPredicate(Predicate):
    """A substitution-key predicate such as ``'{route_open}'``."""

    def __init__(self, template):
        """Remember the raw formatting template and its field names."""
        self.template = template
        self._fields = tuple(
            field_name for _, field_name, _, _ in Formatter().parse(template)
            if field_name)

    def evaluate(self, assignment):
        if any(name not in assignment for name in self._fields):
            return UNKNOWN
        try:
            formatted = _format_template(self.template, assignment)
        except KeyError:
            return UNKNOWN
        return cast_to_bool(formatted)

    def names(self):
        return set(self._fields)

    def describe(self):
        return self.template


def make_predicate(raw_expression):
    """Build a Predicate from a raw switch/run expression.

    A ruamel PyString (``!py``) is recognized by its yaml tag; plain strings
    are treated as substitution-key predicates. Anything else is returned as
    a constant truthy/falsy predicate.
    """
    tag = getattr(raw_expression, 'yaml_tag', None)
    if tag == '!py':
        return PyPredicate(str(raw_expression))
    if isinstance(raw_expression, str):
        if not _has_fields(raw_expression):
            return ConstantPredicate(cast_to_bool(raw_expression))
        return FormatPredicate(raw_expression)
    if isinstance(raw_expression, bool):
        return ConstantPredicate(raw_expression)
    return ConstantPredicate(bool(raw_expression))


class ConstantPredicate(Predicate):
    """A predicate with a fixed known result."""

    def __init__(self, value):
        """Store the constant result."""
        self.value = value

    def evaluate(self, assignment):
        return self.value

    def names(self):
        return set()

    def describe(self):
        return str(self.value)


def _has_fields(template):
    return any(field_name is not None
               for _, field_name, _, _ in Formatter().parse(template))


def _format_template(template, assignment):
    """Minimal substitution mirroring pypyr's keep-type single-token rule."""
    parts = list(Formatter().parse(template))
    is_single_token = (len(parts) == 1 and parts[0][1] is not None
                       and parts[0][0] == '' and parts[0][2] == '')
    if is_single_token:
        return assignment[parts[0][1]]
    output = []
    for literal, field_name, _, _ in parts:
        output.append(literal)
        if field_name is not None:
            output.append(str(assignment[field_name]))
    return ''.join(output)


@dataclass(frozen=True)
class Clause:
    """A predicate constrained to a single expected boolean result."""

    predicate: Predicate
    expected: bool

    def evaluate(self, assignment):
        """Evaluate the underlying predicate."""
        return self.predicate.evaluate(assignment)

    def names(self):
        """Return the context names this clause references."""
        return self.predicate.names()

    def describe(self):
        """Render the clause, negating the text when expected is False."""
        text = self.predicate.describe()
        return text if self.expected else f'not ({text})'


def condition_text(clauses):
    """Render a conjunction of clauses as a readable condition string."""
    return ' AND '.join(clause.describe() for clause in clauses)


def solve(clauses, domains, base_assignment, constraints=None):
    """Find a concrete assignment satisfying every clause.

    Args:
        clauses: iterable of Clause that the witness must satisfy.
        domains: mapping of context name to the finite options a dispatcher
                 supplied.
        base_assignment: values already fixed on the path (batch number,
                         approved fixed assignments...).
        constraints: optional declarative flag relationships:

            {'together': [('a', 'b')],    # flags share a truthy state
             'mutex': [('north', 'south')]}  # flags never both truthy

    Returns:
        A dict assignment including the base plus values for every name the
        clauses mention, or None when the clauses are unsatisfiable.
    """
    constraints = constraints or {}
    clauses = tuple(clauses)
    names = []
    for clause in clauses:
        for name in clause.names():
            if name not in names:
                names.append(name)

    assignment = dict(base_assignment)
    unresolved = [name for name in names if name not in assignment]
    candidate_table = {name: _candidates_for(name, clauses, domains)
                       for name in unresolved}

    return _backtrack(unresolved, candidate_table, assignment, clauses,
                      0, constraints)


def _backtrack(names, candidate_table, assignment, clauses, index,
               constraints):
    if index == len(names):
        if all(clause.evaluate(assignment) == clause.expected
               for clause in clauses):
            return dict(assignment)
        return None

    name = names[index]
    for candidate in candidate_table[name]:
        assignment[name] = candidate
        if not _clauses_definitely_violated(clauses, assignment) and \
                _constraints_hold(constraints, assignment):
            result = _backtrack(names, candidate_table, assignment,
                                clauses, index + 1, constraints)
            if result is not None:
                return result
    del assignment[name]
    return None


def _constraints_hold(constraints, assignment):
    for left, right in constraints.get('together', ()):  # share truthy state
        if left in assignment and right in assignment:
            if bool(assignment[left]) != bool(assignment[right]):
                return False
    for left, right in constraints.get('mutex', ()):  # never both truthy
        if left in assignment and right in assignment:
            if bool(assignment[left]) and bool(assignment[right]):
                return False
    return True


def _clauses_definitely_violated(clauses, assignment):
    """True only when a clause already evaluates to the wrong value."""
    for clause in clauses:
        if clause.evaluate(assignment) is (not clause.expected):
            return True
    return False


def _candidates_for(name, clauses, domains):
    if name in domains:
        return list(domains[name])

    inferred = []
    for clause in clauses:
        for value in _constants_compared_to(name, clause.predicate):
            if value not in inferred:
                inferred.append(value)

    # fall back options for bare truthy checks and != comparisons
    for fallback in (TRUE, FALSE):
        if fallback not in inferred:
            inferred.append(fallback)
    return inferred


def _constants_compared_to(name, predicate):
    if not isinstance(predicate, PyPredicate):
        return []
    import ast  # local import keeps the module light for non-py predicates

    constants = []
    for node in ast.walk(predicate._predicate._tree):
        if isinstance(node, ast.Compare) and isinstance(node.left, ast.Name) \
                and node.left.id == name:
            for comparator in node.comparators:
                if isinstance(comparator, ast.Constant):
                    constants.append(comparator.value)
                elif isinstance(comparator, (ast.List, ast.Tuple, ast.Set)):
                    # `name in ['a', 'b']`: every element is a viable option
                    for element in comparator.elts:
                        if isinstance(element, ast.Constant):
                            constants.append(element.value)
    return constants


__all__ = ['Clause', 'ConstantPredicate', 'FormatPredicate', 'PyPredicate',
           'TRUE', 'FALSE', 'UNKNOWN', 'UnanalyzableExpression',
           'condition_text', 'make_predicate', 'solve']

"""conditions.py unit tests - predicates, clauses and the solver."""
import pytest

from pypyr.preview.conditions import (Clause,
                                      ConstantPredicate,
                                      FormatPredicate,
                                      PyPredicate,
                                      condition_text,
                                      make_predicate,
                                      solve)
from pypyr.preview.safepy import FALSE, TRUE, UNKNOWN, UnanalyzableExpression


def test_make_predicate_from_pystring_and_plain_text():
    """!py tags become py predicates; substitution text becomes format ones."""
    from pypyr.dsl import PyString, SicString

    py_predicate = make_predicate(PyString("kind == 'local'"))
    assert isinstance(py_predicate, PyPredicate)
    assert py_predicate.evaluate({'kind': 'local'}) is TRUE

    format_predicate = make_predicate('{route_open}')
    assert isinstance(format_predicate, FormatPredicate)
    assert format_predicate.evaluate({'route_open': True}) is TRUE
    assert format_predicate.evaluate({}) is UNKNOWN

    assert isinstance(make_predicate(True), ConstantPredicate)
    assert isinstance(make_predicate('plain'), ConstantPredicate)
    # sic strings have no substitution tokens and compare as constant text
    assert isinstance(make_predicate(SicString('{literal}')),
                      ConstantPredicate)


def test_format_predicate_bool_casting():
    """Substitution keys use pypyr's string-to-bool rules."""
    predicate = FormatPredicate('{flag}')
    assert predicate.evaluate({'flag': 'True'}) is TRUE
    assert predicate.evaluate({'flag': 'false'}) is FALSE
    assert predicate.names() == {'flag'}


def test_solve_picks_from_domains():
    """The witness only uses dispatcher options and satisfies all clauses."""
    clauses = (Clause(PyPredicate("kind == 'remote'"), True),)
    witness = solve(clauses, {'kind': ['local', 'remote']}, {'batch': 'B1'})
    assert witness == {'batch': 'B1', 'kind': 'remote'}


def test_solve_infers_constants_without_domain():
    """Equality literals give the solver viable candidates on their own."""
    clauses = (Clause(PyPredicate("kind == 'remote'"), True),)
    witness = solve(clauses, {}, {})
    assert witness['kind'] == 'remote'


def test_solve_unsatisfiable_returns_none():
    """Contradictory clauses have no witness."""
    clauses = (
        Clause(PyPredicate("kind == 'local'"), True),
        Clause(PyPredicate("kind == 'remote'"), True),
    )
    assert solve(clauses, {'kind': ['local', 'remote']}, {}) is None


def test_solve_respects_mutex_and_together():
    """Flag relationships prune candidate assignments during backtracking."""
    domains = {'north': [True, False], 'south': [True, False]}

    # north=True is allowed because the mutex partner can still be False;
    # the solver never assigns a value that contradicts a relationship.
    mutex = solve((Clause(PyPredicate("north"), True),), domains, {},
                  constraints={'mutex': [('north', 'south')]})
    assert mutex['north'] is True

    together = solve(
        (Clause(PyPredicate("platform_a"), True),),
        {'platform_a': [True, False], 'platform_b': [True, False]},
        {}, constraints={'together': [('platform_a', 'platform_b')]})
    assert together['platform_a'] is True


def test_solve_mutex_makes_both_true_unsatisfiable():
    """Two mutex flags both required True has no satisfying assignment."""
    clauses = (
        Clause(PyPredicate("north"), True),
        Clause(PyPredicate("south"), True),
    )
    domains = {'north': [True, False], 'south': [True, False]}
    assert solve(clauses, domains, {},
                 constraints={'mutex': [('north', 'south')]}) is None


def test_solve_together_keeps_flags_aligned():
    """Together forbids one flag True while the other is False."""
    clauses = (
        Clause(PyPredicate("platform_a"), True),
        Clause(PyPredicate("platform_b"), False),
    )
    domains = {'platform_a': [True, False], 'platform_b': [True, False]}
    assert solve(clauses, domains, {},
                 constraints={'together': [
                     ('platform_a', 'platform_b')]}) is None


def test_condition_text_renders_conjunction():
    """Clauses render in order, negating False expectations."""
    clauses = (
        Clause(PyPredicate("kind == 'local'"), True),
        Clause(PyPredicate("kind == 'remote'"), False),
    )
    text = condition_text(clauses)
    assert text == ("!py kind == 'local' AND "
                    "not (!py kind == 'remote')")


def test_unsafe_expression_propagates():
    """An unanalyzable py expression surfaces from the predicate builder."""
    from pypyr.dsl import PyString

    with pytest.raises(UnanalyzableExpression):
        make_predicate(PyString("open('x')"))

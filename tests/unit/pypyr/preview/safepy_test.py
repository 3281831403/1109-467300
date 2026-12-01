"""safepy.py unit tests - the whitelist predicate interpreter."""
import pytest

from pypyr.preview.safepy import (FALSE,
                                  SafePredicate,
                                  TRUE,
                                  UNKNOWN,
                                  UnanalyzableExpression)


def test_equality_and_membership():
    """Comparisons used by switch cases evaluate against assignments."""
    kind_eq = SafePredicate("kind == 'local'")
    assert kind_eq.evaluate({'kind': 'local'}) is TRUE
    assert kind_eq.evaluate({'kind': 'remote'}) is FALSE
    assert kind_eq.evaluate({}) is UNKNOWN
    assert kind_eq.names() == {'kind'}

    membership = SafePredicate("kind in ['local', 'remote']")
    assert membership.evaluate({'kind': 'remote'}) is TRUE
    assert membership.evaluate({'kind': 'nope'}) is FALSE


def test_boolean_operators_are_three_valued():
    """and/or/not propagate UNKNOWN rather than guessing."""
    both = SafePredicate("kind == 'local' and flag")
    assert both.evaluate({'kind': 'local', 'flag': True}) is TRUE
    assert both.evaluate({'kind': 'remote', 'flag': True}) is FALSE
    assert both.evaluate({'kind': 'local'}) is UNKNOWN

    either = SafePredicate("kind == 'local' or kind == 'remote'")
    assert either.evaluate({'kind': 'remote'}) is TRUE
    assert either.evaluate({'kind': 'x'}) is FALSE

    negated = SafePredicate("not flag")
    assert negated.evaluate({'flag': False}) is TRUE
    assert negated.evaluate({}) is UNKNOWN


def test_constant_subscript():
    """Constant dictionary indexes are allowed and missing keys are unknown."""
    predicate = SafePredicate("data['mode'] == 'x'")
    assert predicate.evaluate({'data': {'mode': 'x'}}) is TRUE
    assert predicate.evaluate({'data': {'mode': 'y'}}) is FALSE
    assert predicate.evaluate({'data': {}}) is UNKNOWN


def test_calls_and_attributes_are_refused():
    """Anything that could execute code raises instead of running."""
    with pytest.raises(UnanalyzableExpression):
        SafePredicate("__import__('os')")
    with pytest.raises(UnanalyzableExpression):
        SafePredicate("obj.method()")
    with pytest.raises(UnanalyzableExpression):
        SafePredicate("[x for x in range(3)]")
    with pytest.raises(UnanalyzableExpression):
        SafePredicate("lambda: 1")
    with pytest.raises(UnanalyzableExpression):
        SafePredicate("a + b")


def test_dynamic_subscript_is_refused():
    """Only constant indexes keep the interpreter side-effect free."""
    with pytest.raises(UnanalyzableExpression):
        SafePredicate("data[key]")


def test_bad_syntax_raises():
    """Unparseable text is reported, never evaluated."""
    with pytest.raises(UnanalyzableExpression):
        SafePredicate("kind ==")

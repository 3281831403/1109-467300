"""两阶段单纯形的基础性质测试。"""

from fractions import Fraction as F

import pytest

from cpu_audit.simplex import LPInfeasible, linprog


def test_equality_and_upper_bounds_pick_minimum():
    value, x = linprog(
        {0: 1, 1: 1},
        [
            ({0: 1, 1: 1}, "=", 2),
            ({0: 1}, "<=", F(5, 4)),
            ({1: 1}, "<=", 2),
        ],
    )
    assert value == 2
    assert sum(x) == 2
    assert x[0] <= F(5, 4)


def test_maximization_via_negative_objective():
    value, x = linprog(
        {0: -1, 1: 1},
        [({0: 1, 1: 1}, "=", 2), ({0: 1}, "<=", F(5, 4))],
    )
    assert x[0] == F(5, 4)
    assert value == -F(1, 2)


def test_lower_bound_constraint():
    value, x = linprog({0: 1}, [({0: 1}, ">=", 1), ({0: 1}, "<=", 3)])
    assert value == 1
    assert x[0] == 1


def test_infeasible_is_detected():
    with pytest.raises(LPInfeasible):
        linprog({0: 1}, [({0: 1}, ">=", 2), ({0: 1}, "<=", 1)])


def test_negative_rhs_is_normalized():
    value, x = linprog({0: 1}, [({0: -1}, "<=", -2), ({0: 1}, "<=", 5)])
    assert value == 2
    assert x[0] == 2


def test_saturated_shared_capacity_corner():
    # x+y=4, x<=2, y<=2：唯一可行点 (2,2)
    value, x = linprog(
        {0: -1, 1: -1},
        [({0: 1, 1: 1}, "=", 4), ({0: 1}, "<=", 2), ({1: 1}, "<=", 2)],
    )
    assert value == -4
    assert x == [2, 2]


def test_decimal_string_input_is_exact():
    value, _ = linprog({0: 1}, [({0: 1}, ">=", "1.25"), ({0: 1}, "<=", "5.25")])
    assert value == F(5, 4)

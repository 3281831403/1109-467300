import math

import numpy as np
import pytest
from kneed import KneeLocator

from capacity_receipt import (
    BOUNDARY_LEDGER,
    REGION_CREDENTIALS,
    S,
    X,
    boundary_report,
    check_pair,
    classify,
    curve_points,
    locate_knee_exact,
    main,
    validate_coefficients,
)

from fractions import Fraction as F


def _float_knee(p, q):
    y = [0, 5 - p, 7 + q, 8 + p, 9 + 3 * p]
    return KneeLocator(
        X,
        y,
        S=S,
        curve="concave",
        direction="increasing",
        interp_method="interp1d",
        online=False,
    ).knee


def test_anchor_gear1_before_p_one_fifth():
    for p in ("0", "0.05", "0.1", "0.19"):
        assert classify(p, "0") == 1
        assert locate_knee_exact(p, "0") == 1
    assert classify("0.2", "0") is None
    assert locate_knee_exact("0.2", "0") is None
    assert classify("0.21", "0") is None


def test_anchor_plateau_tie_resolved_to_gear2():
    report = check_pair("0", "0.25")
    assert report["gear"] == 2
    assert report["knee_x"] == 2
    assert report["inequalities"]["p+4q>=1"] is True
    assert report["boundary_flags"]["on_L2_p+4q=1"] is True


def test_registered_decimal_exact_value_on_L2():
    # 0.1 与 0.225 恰好满足 p+4q=1：按登记确切值应判档位 2
    assert locate_knee_exact("0.1", "0.225") == 2
    assert classify("0.1", "0.225") == 2
    # 同一数值走 float 会被二进制 ULP 判反，这正是入口禁用 float 的原因
    assert _float_knee(0.1, 0.225) == 1
    with pytest.raises(TypeError):
        locate_knee_exact(0.1, "0.225")


def test_exhaustive_rational_grid_closed_form_matches_engine():
    points = set()
    for k in range(41):
        for m in range(-20, 21):
            points.add((F(k, 40), F(m, 40)))
    # 三条界线及其交点上的精确点
    for p in (F(0), F(1, 10), F(1, 5), F(3, 10), F(1, 3), F(1, 2), F(1)):
        points.add((p, F(-1, 2)))
        points.add((p, F(1, 2)))
        points.add((p, (1 - p) / 4))
        points.add((p, (9 * p - 1) / 4))
    for p, q in points:
        if not (F(0) <= p <= 1 and F(-1, 2) <= q <= F(1, 2)):
            continue
        y = curve_points(p, q)
        # 题设保证：非降且首尾不同
        assert all(b >= a for a, b in zip(y, y[1:]))
        assert y[0] != y[-1]
        assert classify(p, q) == locate_knee_exact(p, q)


def test_engine_matches_real_knee_locator_on_binary_safe_grid():
    # 1/16 网格在二进制下精确表示，等号界线不会被 ULP 污染
    for k in range(17):
        for m in range(-8, 9):
            p, q = F(k, 16), F(m, 16)
            assert classify(p, q) == _float_knee(float(p), float(q))


@pytest.mark.parametrize("item", REGION_CREDENTIALS)
def test_region_credentials_witnesses(item):
    p, q = item["witness"]
    assert validate_coefficients(p, q) == (p, q)
    assert locate_knee_exact(p, q) == item["knee_x"]
    assert classify(p, q) == item["conclusion"]
    assert check_pair(p, q)["gear"] == item["conclusion"]


def test_all_three_conclusions_have_credentials():
    conclusions = {item["conclusion"] for item in REGION_CREDENTIALS}
    assert conclusions == {1, 2, None}


def test_L1_boundary_neighbors():
    for q in (F(-1, 2), F(0), F(1, 10), F(1, 5), F(3, 10), F(1, 2)):
        on = classify(F(1, 5), q)
        west = classify(F(1, 5) - F(1, 1000), q)
        east = classify(F(1, 5) + F(1, 1000), q)
        if q <= F(1, 5):
            assert (west, on, east) == (1, None, None)
        else:
            assert (west, on, east) == (2, 2, 2)


def test_L2_boundary_neighbors():
    for p in (F(0), F(1, 20), F(1, 10), F(19, 100)):
        q_on = (1 - p) / 4
        on = classify(p, q_on)
        below = classify(p, q_on - F(1, 1000))
        above = classify(p, q_on + F(1, 1000))
        assert (below, on, above) == (1, 2, 2)
    # L2 与 L1 交点本身无拐点
    assert classify(F(1, 5), F(1, 5)) is None


def test_L3_boundary_neighbors():
    for p in (F(1, 5), F(1, 4), F(3, 10), F(1, 3)):
        q_on = (9 * p - 1) / 4
        on = classify(p, q_on)
        below = classify(p, q_on - F(1, 1000))
        assert on is None and below is None
        # p=1/3 时 L3 顶到外边界 q=1/2，上方不再属于许可区
        if q_on < F(1, 2):
            assert classify(p, q_on + F(1, 1000)) == 2


def test_outer_edges():
    for k in range(21):
        p = F(k, 20)
        q_edge = classify(p, F(-1, 2))
        assert q_edge == (1 if p < F(1, 5) else None)
        if p < F(1, 3):
            assert classify(p, F(1, 2)) == 2
        else:
            assert classify(p, F(1, 2)) is None
    for m in range(-10, 11):
        q = F(m, 20)
        assert classify(F(0), q) == (1 if q < F(1, 4) else 2)
        assert classify(F(1), q) is None


def test_boundary_ledger_complete_and_consistent():
    lines = {item["line"] for item in boundary_report()}
    assert {"L1: p=1/5", "L2: p+4q=1", "L3: 4q=9p-1"} <= lines
    assert len(boundary_report()) == len(BOUNDARY_LEDGER)


def test_invalid_coefficients_rejected():
    with pytest.raises(ValueError):
        validate_coefficients(F(-1, 10), 0)
    with pytest.raises(ValueError):
        validate_coefficients(1, F(3, 5))
    with pytest.raises(ValueError):
        classify("1.0001", "0")


def test_cli_point_and_registry(capsys):
    main(["0", "0"])
    out = capsys.readouterr().out
    assert "档位=1" in out and "拐点 x=1" in out
    main([])
    out = capsys.readouterr().out
    assert "结论=1" in out and "结论=2" in out and "结论=None" in out
    assert "L1: p=1/5" in out and "L3: 4q=9p-1" in out

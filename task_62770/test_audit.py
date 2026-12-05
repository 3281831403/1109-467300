"""Assertions for the GSB1109-PERSONAL-62770 modularity audit.

Run: .venv/bin/pytest task_62770/test_audit.py -q
"""

from __future__ import annotations

import subprocess
import sys
from fractions import Fraction
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
WORKSPACE = HERE.parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
if str(WORKSPACE) not in sys.path:
    sys.path.insert(0, str(WORKSPACE))

import networkx as nx  # noqa: E402
import community as louvain  # noqa: E402

import modularity_audit as ma  # noqa: E402


def test_pinned_python_louvain_is_used() -> None:
    assert Path(louvain.__file__).resolve() == (WORKSPACE / "community" / "__init__.py").resolve()
    assert callable(louvain.modularity)


@pytest.mark.parametrize("scenario", ma.SCENARIOS)
def test_native_modularity_matches_exact_ledger(scenario: ma.Scenario) -> None:
    result = ma.evaluate_scenario(scenario)
    assert result["native_matches_exact"] is True
    graph = ma.build_graph(scenario.entries, scenario.wx)
    assert louvain.modularity(ma.P_V1, graph) == pytest.approx(result["Q_V1_native"], abs=1e-15)
    assert louvain.modularity(ma.P_V2, graph) == pytest.approx(result["Q_V2_native"], abs=1e-15)


def test_both_partitions_score_on_same_graph_allocation() -> None:
    for scenario in ma.SCENARIOS:
        graph = ma.build_graph(scenario.entries, scenario.wx)
        q1 = louvain.modularity(ma.P_V1, graph)
        q2 = louvain.modularity(ma.P_V2, graph)
        result = ma.evaluate_scenario(scenario)
        assert q1 == result["Q_V1_native"]
        assert q2 == result["Q_V2_native"]


def test_ledger_contains_self_loops_and_loop_accounting() -> None:
    loops = [e for e in ma.ARCHIVED if e.is_loop]
    assert {(e.u, e.v, e.count) for e in loops} == {("D1", "D1", 6), ("D6", "D6", 5)}

    graph = ma.build_graph(tuple(ma.ARCHIVED), None)
    assert graph.has_edge("D1", "D1") and graph.has_edge("D6", "D6")
    assert graph.size(weight="weight") == 55.0
    # A self-loop contributes its weight once to size but twice to weighted degree.
    assert graph.degree("D1", weight="weight") == 2 * 6 + 15 + 3
    assert graph.degree("D6", weight="weight") == 2 * 5 + 8 + 13 + 3
    total_degree = sum(graph.degree(n, weight="weight") for n in ma.NODES)
    assert total_degree == 2 * graph.size(weight="weight")


def test_aggregated_count_is_one_weighted_edge_not_itemized() -> None:
    first_guess = ma.build_graph(ma.CANONICAL_FIXED, None)
    assert first_guess.number_of_edges() == len(ma.CANONICAL_FIXED) == 10
    assert first_guess.size(weight="weight") == 63.0
    assert first_guess["D1"]["D2"]["weight"] == 6.0
    assert first_guess["D4"]["D5"]["weight"] == 2.0

    final = ma.build_graph(ma.CANONICAL_FIXED, 28)
    assert final.number_of_edges() == 11
    assert final["D3"]["D4"]["weight"] == 28.0
    assert final.size(weight="weight") == 91.0


def test_first_guess_ranks_v1_ahead() -> None:
    q1 = ma.q_exact(ma.CANONICAL_FIXED, None, ma.P_V1)
    q2 = ma.q_exact(ma.CANONICAL_FIXED, None, ma.P_V2)
    assert q1 > q2
    assert ma.evaluate_scenario(next(s for s in ma.SCENARIOS if s.sid == "S1"))["winner"] == "V1-yesterday"


def test_exact_crossover_sequence_12_17_18_19_28() -> None:
    fixed = ma.CANONICAL_FIXED

    assert ma.q_exact(fixed, 12, ma.P_V1) - ma.q_exact(fixed, 12, ma.P_V2) == Fraction(2, 25)
    assert ma.q_exact(fixed, 17, ma.P_V1) > ma.q_exact(fixed, 17, ma.P_V2)

    tie1 = ma.q_exact(fixed, 18, ma.P_V1)
    tie2 = ma.q_exact(fixed, 18, ma.P_V2)
    assert tie1 == tie2 == Fraction(1174, 6561)

    assert ma.q_exact(fixed, 19, ma.P_V2) > ma.q_exact(fixed, 19, ma.P_V1)
    delta_final = ma.q_exact(fixed, 28, ma.P_V2) - ma.q_exact(fixed, 28, ma.P_V1)
    assert delta_final == Fraction(830, 8281)
    assert delta_final > 0


def test_scenario_winners_follow_the_flip() -> None:
    by_sid = {r["sid"]: r for r in (ma.evaluate_scenario(s) for s in ma.SCENARIOS)}
    assert by_sid["S3"]["winner"] == "V1-yesterday"   # first late total x=12
    assert by_sid["S7"]["winner"] == "V1-yesterday"   # x=17
    assert by_sid["S4"]["winner"] == "TIE"            # exact x=18
    assert by_sid["S8"]["winner"] == "V2-later"       # x=19
    assert by_sid["S5"]["winner"] == "V2-later"       # last total x=28 reverses
    assert by_sid["S6"]["winner"] == "V2-later"       # reversal survives station alternative


def test_range_from_two_late_totals_brackets_root() -> None:
    assert ma.LATE_TOTAL_FIRST == 12 and ma.LATE_TOTAL_LAST == 28
    assert 12 < 18 < 28
    quad = ma.exact_quadratic_root(ma.CANONICAL_FIXED)
    assert "18" in quad["roots_exact"]
    assert abs(ma.find_root_bisection(ma.CANONICAL_FIXED) - 18.0) < 1e-6
    assert abs(ma.find_root_bisection(ma.ALT_FIXED) - 23.267103) < 1e-3


def test_final_reversal_holds_under_alternative_station_confirmation() -> None:
    q1 = ma.q_exact(ma.ALT_FIXED, 28, ma.P_V1)
    q2 = ma.q_exact(ma.ALT_FIXED, 28, ma.P_V2)
    assert q2 > q1
    q1_no_x = ma.q_exact(ma.ALT_FIXED, None, ma.P_V1)
    q2_no_x = ma.q_exact(ma.ALT_FIXED, None, ma.P_V2)
    assert q1_no_x > q2_no_x


def test_naive_increment_shortcut_is_wrong() -> None:
    naive_q1 = ma.naive_frozen_denominator_q(ma.CANONICAL_FIXED, 28, ma.P_V1)
    true_q1 = ma.q_exact(ma.CANONICAL_FIXED, 28, ma.P_V1)
    assert naive_q1 != true_q1
    assert abs(float(naive_q1 - true_q1)) > 0.1
    assert 14.0 < ma._naive_root(ma.CANONICAL_FIXED) < 16.0


def test_run_audit_writes_reproducible_artifacts() -> None:
    results = ma.run_audit()
    assert (ma.OUTPUT_DIR / "edge_ledgers.md").exists()
    assert (ma.OUTPUT_DIR / "results.json").exists()
    assert len(results["scenarios"]) == 9
    winners = {r["sid"]: r["winner"] for r in results["scenarios"]}
    assert winners["S1"] == "V1-yesterday"
    assert winners["S4"] == "TIE"
    assert winners["S5"] == "V2-later"
    assert all(r["native_matches_exact"] for r in results["scenarios"])


def test_script_runs_as_subprocess() -> None:
    proc = subprocess.run(
        [sys.executable, str(HERE / "modularity_audit.py")],
        capture_output=True, text=True, check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "wrote" in proc.stdout

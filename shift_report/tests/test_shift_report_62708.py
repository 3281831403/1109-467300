"""Regression tests for GSB1109-PERSONAL-62708 shift-report weighting.

These tests lock the worked instance from the task statement:

* three roots with marginal 1/2 each;
* every pair jointly archived with probability 1/4;
* all-three joint probability under a signed upper bound 1/5;
* entry E1: 12 h collected when ANY root is archived;
* entry E2: 3 h collected when EXACTLY two roots are archived;
* both entries share ONE sampling distribution.

The tight joint range is W in [13 + 4*sqrt(3), 620/19]
(approximately [19.92820323, 32.63157895]).
"""

import json
import math
import os
import sys
from fractions import Fraction as F

import pytest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from shift_report.bounds import solve_pool, solve_report  # noqa: E402
from shift_report.cli import main as cli_main  # noqa: E402
from shift_report.lp import LPInfeasible, lp_minimize  # noqa: E402
from shift_report.model import (  # noqa: E402
    Condition,
    Constraint,
    Entry,
    PoolSpec,
    condition_mask,
    load_spec,
)
from shift_report.trace_link import (  # noqa: E402
    load_records_jsonl,
    parse_traceparent,
    parse_tracestate_es,
    resolve_root_records,
)

SPEC_PATH = os.path.join(REPO_ROOT, "shift_report", "data", "shift_62708.json")
RECORDS_PATH = os.path.join(REPO_ROOT, "shift_report", "data", "records_62708.jsonl")

SQRT3 = math.sqrt(3)
T_MIN_EXACT = 13 + 4 * SQRT3          # 19.9282032302755...
T_MAX_EXACT = F(620, 19)              # 32.6315789473684...
A_STAR_EXACT = (15 - 8 * SQRT3) / 44  # interior minimizer parameter


@pytest.fixture(scope="module")
def report_result():
    spec = load_spec(SPEC_PATH)
    return solve_report(spec)


@pytest.fixture(scope="module")
def pool_result(report_result):
    return report_result.pools[0]


def test_spec_loads_and_is_feasible(report_result, pool_result):
    assert report_result.feasible
    assert pool_result.feasible
    assert pool_result.method == "exact_1d_interval+derivative"
    assert [c.label for c in pool_result.pool.constraints][:3] == [
        "每个 root 自己被选的概率：P(r1 入档)=1/2",
        "每个 root 自己被选的概率：P(r2 入档)=1/2",
        "每个 root 自己被选的概率：P(r3 入档)=1/2",
    ]


def test_total_range_matches_analytic_joint_bounds(report_result, pool_result):
    low_d, high_d, low_e, high_e = report_result.total_range()
    assert low_e is None  # interior radical optimum is numeric in the engine
    assert high_e == "620/19"
    assert abs(low_d - T_MIN_EXACT) < 1e-9
    assert abs(high_d - float(T_MAX_EXACT)) < 1e-12
    assert pool_result.low.weight_decimal == pytest.approx(T_MIN_EXACT, abs=1e-9)
    assert pool_result.high.weight_exact == "620/19"
    assert pool_result.high.weight_decimal == pytest.approx(float(T_MAX_EXACT), abs=1e-12)


def test_max_endpoint_distribution_is_exact_cap_vertex(pool_result):
    high = pool_result.high
    assert high.endpoint == "maximum"
    table = {item["outcome"]: item["probability_exact"] for item in high.distribution}
    # Parameter a = P(123) = 1/5:
    # triple and every singleton = 1/5; every exact pair and empty = 1/20.
    assert table["∅"] == "1/20"
    for single in ("{r1}", "{r2}", "{r3}", "{r1,r2,r3}"):
        assert table[single] == "1/5"
    for pair in ("{r1,r2}", "{r1,r3}", "{r2,r3}"):
        assert table[pair] == "1/20"
    probs = [F(item["probability_exact"]) for item in high.distribution]
    assert sum(probs) == 1
    # All retained statistics are satisfied by this one distribution.
    assert sum(p for m, p in enumerate(probs) if m & 1) == F(1, 2)  # P(r1)
    assert sum(p for m, p in enumerate(probs) if m & 2) == F(1, 2)  # P(r2)
    assert sum(p for m, p in enumerate(probs) if m & 4) == F(1, 2)  # P(r3)
    assert probs[3] + probs[7] == F(1, 4)  # P(r12)
    assert probs[5] + probs[7] == F(1, 4)  # P(r13)
    assert probs[6] + probs[7] == F(1, 4)  # P(r23)
    assert probs[7] == F(1, 5)              # triple cap binding


def test_either_endpoint_recomputes_whole_report(pool_result):
    for endpoint, expected_w in (
        (pool_result.low, T_MIN_EXACT),
        (pool_result.high, float(T_MAX_EXACT)),
    ):
        dist = {item["outcome_mask"]: item["probability_decimal"] for item in endpoint.distribution}
        assert abs(sum(dist.values()) - 1.0) < 1e-12
        p_any = sum(p for m, p in dist.items() if m != 0)
        p_exact2 = sum(p for m, p in dist.items() if bin(m).count("1") == 2)
        w = 12.0 / p_any + 3.0 / p_exact2
        assert w == pytest.approx(endpoint.weight_decimal, abs=1e-12)
        assert w == pytest.approx(expected_w, abs=1e-9)
        # Per-entry contributions recorded on the endpoint agree.
        assert endpoint.inclusion["E1"]["inclusion_probability_decimal"] == pytest.approx(p_any, abs=1e-12)
        assert endpoint.inclusion["E2"]["inclusion_probability_decimal"] == pytest.approx(p_exact2, abs=1e-12)


def test_min_endpoint_parameter_matches_radical_optimum(pool_result):
    t_star = pool_result.low.parameter["t_decimal"]
    assert t_star == pytest.approx(A_STAR_EXACT, abs=1e-12)
    # Exact radical endpoint distribution: a*=(15-8√3)/44,
    # exact-pair and empty mass b=(2√3-1)/11, singleton/triple mass a*.
    a = A_STAR_EXACT
    b = (2 * SQRT3 - 1) / 11
    dist = {item["outcome_mask"]: item["probability_decimal"] for item in pool_result.low.distribution}
    assert dist[7] == pytest.approx(a, abs=1e-12)   # {r123}
    assert dist[1] == pytest.approx(a, abs=1e-12)   # {r1}
    assert dist[3] == pytest.approx(b, abs=1e-12)   # {r12} exactly
    assert dist[0] == pytest.approx(b, abs=1e-12)   # ∅
    p_any = 1 - dist[0]
    p_exact2 = 3 * b
    assert 12 / p_any + 3 / p_exact2 == pytest.approx(T_MIN_EXACT, abs=1e-12)


def test_joint_range_is_tighter_than_independent_item_ranges(pool_result):
    # Wrong approach: optimize each entry's probability separately over the
    # pool.  Term ranges are E1 contribution [240/19, 16] and E2 [4, 20],
    # giving the loose envelope [316/19, 36] = [16.6316, 36].
    naive_low = 12 / (19 / 20) + 3 / (3 / 4)
    naive_high = 12 / (3 / 4) + 3 / (3 / 20)
    assert pool_result.low.weight_decimal > naive_low + 1.0
    assert pool_result.high.weight_decimal < naive_high - 1.0
    assert naive_low == pytest.approx(316 / 19, abs=1e-9)
    assert naive_high == pytest.approx(36.0, abs=1e-9)
    # The two task statements about single-event LP ranges are still exact.
    assert pool_result.per_entry_bounds["E1"] == {"inclusion_min": "3/4", "inclusion_max": "19/20"}
    assert pool_result.per_entry_bounds["E2"] == {"inclusion_min": "3/20", "inclusion_max": "3/4"}


def test_incompatible_statistics_name_the_conflicting_rows():
    roots = ("r1", "r2")
    n = 2
    masks = 1 << n
    m1 = tuple(1 if m & 1 else 0 for m in range(masks))
    m2 = tuple(1 if m & 2 else 0 for m in range(masks))
    p12 = tuple(1 if (m & 1 and m & 2) else 0 for m in range(masks))
    constraints = [
        Constraint("留存表 A：P(r1)=0.9", m1, "eq", F(9, 10)),
        Constraint("留存表 B：P(r2)=0.9", m2, "eq", F(9, 10)),
        Constraint("留存表 C：P(r12)=0.1", p12, "eq", F(1, 10)),
    ]
    row = condition_mask(Condition(type="any", roots=roots), {r: i for i, r in enumerate(roots)}, n)
    entry = Entry(id="X1", hours=F(5), condition=Condition(type="any", roots=roots), event_row=row)
    result = solve_pool(PoolSpec("bad", list(roots), constraints, [entry]), load_trace=False)
    assert not result.feasible
    assert result.method == "infeasible"
    assert len(result.conflicts) == 1
    names = [c.label for c in result.conflicts[0].constraints]
    assert names == ["留存表 A：P(r1)=0.9", "留存表 B：P(r2)=0.9", "留存表 C：P(r12)=0.1"]
    message = result.conflicts[0].message()
    assert "留存表 A" in message and "留存表 B" in message and "留存表 C" in message


def test_unreachable_entry_floor_points_at_cap_statistic():
    spec = load_spec(SPEC_PATH)
    pool = spec.pools[0]
    triple_row = condition_mask(
        Condition(type="all", roots=("r1", "r2", "r3")), pool.root_index, len(pool.roots)
    )
    floor_entry = Entry(
        id="E3",
        hours=F(1),
        condition=Condition(type="all", roots=("r1", "r2", "r3")),
        event_row=triple_row,
        min_probability=F(3, 10),  # max attainable P(123) is the 1/5 cap
    )
    pool.entries.append(floor_entry)
    result = solve_pool(pool, load_trace=False)
    assert result.feasible  # the retained stats themselves are consistent
    floor_conflicts = [c for c in result.conflicts if "E3" in c.reason]
    assert len(floor_conflicts) == 1
    stat_names = [c.label for c in floor_conflicts[0].constraints]
    assert any("签收上限" in name for name in stat_names)
    assert any("E3" in name for name in stat_names)


def test_traceparent_tracestate_and_links_resolve_root_identity():
    info = parse_traceparent("00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01")
    assert info is not None
    assert info.trace_id == "4bf92f3577b34da6a3ce929d0e0e4736"
    assert info.span_id == "00f067aa0ba902b7"
    assert info.recorded is True
    assert parse_traceparent("garbage") is None
    assert parse_tracestate_es("es=s:0.5,othervendor=opaque") == {"s": "0.5"}

    records = load_records_jsonl(RECORDS_PATH)
    root_map = {
        "r1": "4bf92f3577b34da6a3ce929d0e0e4736",
        "r2": "a1b2c3d4e5f60718293a4b5c6d7e8f90",
        "r3": "f0e1d2c3b4a5968778695a4b3c2d1e0f",
    }
    resolution = resolve_root_records(records, root_map)
    # True inheritance: both subtasks share the r1 trace id and count as r1.
    assert resolution.inheritance_groups["r1"] == ["R1-root", "R1-subtask-a", "R1-subtask-b"]
    assert resolution.inheritance_groups["r3"] == ["R3-root", "R3-subtask-a"]
    assert resolution.row_root["R1-subtask-a"] == "r1"
    # Pure links keep row relationships but do not merge roots.
    restart = next(rel for rel in resolution.link_relations if rel.source_row == "LINK-restart-1")
    assert restart.linked_trace_id == "4bf92f3577b34da6a3ce929d0e0e4736"
    assert restart.same_root_as_source is False
    assert resolution.row_root["LINK-restart-1"].startswith("trace:9c8d7e6f")
    cross = next(rel for rel in resolution.link_relations if rel.source_row == "LINK-cross-trace-2")
    assert cross.linked_trace_id == "a1b2c3d4e5f60718293a4b5c6d7e8f90"
    assert cross.same_root_as_source is False


def test_cli_report_writes_recomputable_json(tmp_path, capsys):
    out = tmp_path / "result.json"
    exit_code = cli_main(["report", SPEC_PATH, "-o", str(out), "--no-traces"])
    assert exit_code == 0
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["report_id"] == "GSB1109-PERSONAL-62708"
    rng = payload["total_weighted_hours_range"]
    assert rng["high_exact"] == "620/19"
    assert rng["low_decimal"] == pytest.approx(T_MIN_EXACT, abs=1e-9)
    assert "620/19" in capsys.readouterr().out


def test_cli_incompatible_spec_exits_nonzero(tmp_path):
    spec = {
        "report_id": "bad",
        "title": "bad",
        "pools": [
            {
                "name": "p",
                "roots": ["r1", "r2"],
                "constraints": [
                    {"label": "m1", "kind": "marginal", "root": "r1", "value": "0.9"},
                    {"label": "m2", "kind": "marginal", "root": "r2", "value": "0.9"},
                    {"label": "pair", "kind": "joint", "roots": ["r1", "r2"], "value": "0.1"},
                ],
                "entries": [
                    {"id": "E1", "hours": 10, "condition": {"type": "any", "roots": ["r1", "r2"]}}
                ],
            }
        ],
    }
    spec_path = tmp_path / "bad.json"
    spec_path.write_text(json.dumps(spec), encoding="utf-8")
    exit_code = cli_main(["report", str(spec_path), "--no-traces"])
    assert exit_code == 2


def test_rational_simplex_basic_cases():
    result = lp_minimize([F(-1)], ub_rows=[[F(1)]], ub_rhs=[F(1)], n_vars=1)
    assert result.value == F(-1) and result.x[0] == F(1)
    with pytest.raises(LPInfeasible):
        lp_minimize(
            [F(0)],
            eq_rows=[[F(1)], [F(1)]],
            eq_rhs=[F(1), F(2)],
            n_vars=1,
        )

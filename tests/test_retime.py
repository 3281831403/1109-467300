"""Tests for the 1 ns -> 10 ns VCD re-timing work order flow."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from vcd.reader import TokenKind, tokenize
from vcd.retime import (
    Constraint,
    Edge,
    EdgeId,
    InfeasibleWorkOrder,
    Relation,
    Ticket,
    WorkOrder,
    parse_edge_id,
    parse_waveform,
    solve,
    verify_roll,
    write_roll,
)
from vcd.retime.cli import main as cli_main
from vcd.retime.io import apply_json_work_order, manifest
from vcd.retime.model import GRID_NS

ORIGINAL_VCD = """$date build $end
$timescale 1 ns $end
$scope module top $end
$var wire 1 ! ready $end
$var wire 1 " sample $end
$var wire 1 # probe $end
$upscope $end
$enddefinitions $end
#0
$dumpvars
0!
0"
0#
$end
#11
1!
#14
0!
#18
1"
#15
1#
"""


def _write(tmp_path: Path, name: str, content: str) -> Path:
    path = tmp_path / name
    path.write_text(content)
    return path


def _order(tmp_path: Path, tickets: list[dict], constraints: list[dict]):
    vcd_path = _write(tmp_path, "original.vcd", ORIGINAL_VCD)
    parsed = parse_waveform(vcd_path)
    # Edges not named in the work order get a broad default ticket.
    for edge in parsed.order.edges:
        index = parsed.order.edge_index(edge.edge_id)
        parsed.order.edges[index] = Edge(
            edge_id=edge.edge_id,
            ticket=Ticket(0, 100),
            value=edge.value,
            var_type=edge.var_type,
            size=edge.size,
            scope=edge.scope,
            bit_index=edge.bit_index,
        )
    spec = {"tickets": tickets, "constraints": constraints}
    return parsed, apply_json_work_order(parsed, spec)


@pytest.fixture(params=["python", "scipy"])
def backend(request: pytest.FixtureRequest) -> str:
    if request.param == "scipy":
        pytest.importorskip("scipy")
    return request.param


def test_ticket_grid_snapping() -> None:
    assert Ticket(9, 20).lo_tick == 1
    assert Ticket(9, 20).hi_tick == 2
    assert Ticket(10, 20).lo_tick == 1
    assert Ticket(1, 9).feasible() is False
    assert Ticket(10, 10).feasible() is True


def test_edge_id_roundtrip() -> None:
    edge_id = parse_edge_id("ready@11ns#0")
    assert edge_id == EdgeId("ready", 11, 0)
    assert str(edge_id) == "ready@11ns#0"


def test_main_work_order(backend: str, tmp_path: Path) -> None:
    tickets = [
        {"signal": "ready", "original_ns": 11, "ordinal": 0, "lo": 9, "hi": 20},
        {"signal": "ready", "original_ns": 14, "ordinal": 0, "lo": 10, "hi": 20},
        {"signal": "sample", "original_ns": 18, "ordinal": 0, "lo": 10, "hi": 20},
        {"signal": "probe", "original_ns": 15, "ordinal": 0, "lo": 10, "hi": 20},
    ]
    constraints = [
        {
            "relation": "ordered",
            "a": "ready@11ns#0",
            "b": "ready@14ns#0",
        },
        {
            "relation": "same_tick",
            "a": "sample@18ns#0",
            "b": "ready@14ns#0",
        },
    ]
    parsed, order = _order(tmp_path, tickets, constraints)
    roll = solve(order, backend=backend)

    by_id = {item.edge.edge_id: item for item in roll.placements}
    assert by_id[EdgeId("ready", 11, 0)].actual_ns == 10
    assert by_id[EdgeId("ready", 14, 0)].actual_ns == 20
    assert by_id[EdgeId("sample", 18, 0)].actual_ns == 20
    # Total: 1 + 6 + 2 + 5 = 14 ns.
    assert roll.total_movement_ns == 14

    out = tmp_path / "roll.vcd"
    write_roll(out, parsed, roll)
    observed = verify_roll(out, roll)
    # Same-tick edges keep the original submission order (ready fall was
    # filed before the sample edge).
    same_tick = [(signal, value) for tick, signal, value in observed if tick == 2]
    assert same_tick == [("ready", "0"), ("sample", "1")]


def _parsed_order(tmp_path: Path, content: str):
    vcd_path = _write(tmp_path, "wave.vcd", content)
    parsed = parse_waveform(vcd_path)
    for edge in parsed.order.edges:
        index = parsed.order.edge_index(edge.edge_id)
        parsed.order.edges[index] = Edge(
            edge_id=edge.edge_id,
            ticket=Ticket(0, 100),
            value=edge.value,
            var_type=edge.var_type,
            size=edge.size,
            scope=edge.scope,
            bit_index=edge.bit_index,
        )
    return parsed


def _reticket(order, signal: str, original_ns: int, lo: int, hi: int) -> None:
    edge_id = EdgeId(signal, original_ns, 0)
    index = order.edge_index(edge_id)
    edge = order.edges[index]
    order.edges[index] = Edge(
        edge_id=edge.edge_id,
        ticket=Ticket(lo, hi),
        value=edge.value,
        var_type=edge.var_type,
        size=edge.size,
        scope=edge.scope,
        bit_index=edge.bit_index,
    )


def test_naive_nearest_violates_pulse(backend: str, tmp_path: Path) -> None:
    content = """$timescale 1 ns $end
$scope module top $end
$var wire 1 ! ready $end
$upscope $end
$enddefinitions $end
#0
$dumpvars
0!
$end
#11
1!
#14
0!
"""
    parsed = _parsed_order(tmp_path, content)
    order = parsed.order
    _reticket(order, "ready", 11, 9, 20)
    _reticket(order, "ready", 14, 10, 20)

    # Without the ordered signature the nearest grid point collapses the
    # ready pulse onto one tick.
    roll = solve(order, backend=backend)
    by_id = {item.edge.edge_id: item for item in roll.placements}
    assert by_id[EdgeId("ready", 11, 0)].actual_ns == 10
    assert by_id[EdgeId("ready", 14, 0)].actual_ns == 10

    # The signature forces at least one output tick between the edges.
    order.constraints.append(
        Constraint(
            Relation.ORDERED,
            EdgeId("ready", 11, 0),
            EdgeId("ready", 14, 0),
        )
    )
    roll = solve(order, backend=backend)
    by_id = {item.edge.edge_id: item for item in roll.placements}
    assert by_id[EdgeId("ready", 11, 0)].actual_ns == 10
    assert by_id[EdgeId("ready", 14, 0)].actual_ns == 20


def test_narrowed_sample_window_is_infeasible(backend: str, tmp_path: Path) -> None:
    tickets = [
        {"signal": "ready", "original_ns": 11, "ordinal": 0, "lo": 9, "hi": 20},
        {"signal": "ready", "original_ns": 14, "ordinal": 0, "lo": 10, "hi": 20},
        {"signal": "sample", "original_ns": 18, "ordinal": 0, "lo": 10, "hi": 10},
    ]
    constraints = [
        {"relation": "ordered", "a": "ready@11ns#0", "b": "ready@14ns#0"},
        {"relation": "same_tick", "a": "sample@18ns#0", "b": "ready@14ns#0"},
    ]
    _, order = _order(tmp_path, tickets, constraints)
    with pytest.raises(InfeasibleWorkOrder) as exc_info:
        solve(order, backend=backend)
    names = {edge.signal for edge in exc_info.value.edges}
    assert {"ready", "sample"} <= names


def test_unrelated_signals_may_share_tick(backend: str, tmp_path: Path) -> None:
    content = """$timescale 1 ns $end
$scope module top $end
$var wire 1 ! ready $end
$var wire 1 " sample $end
$upscope $end
$enddefinitions $end
#0
$dumpvars
0!
0"
$end
#15
1!
#15
1"
"""
    parsed = _parsed_order(tmp_path, content)
    order = parsed.order
    _reticket(order, "ready", 15, 10, 20)
    _reticket(order, "sample", 15, 10, 20)

    roll = solve(order, backend=backend)
    ticks = {item.edge.edge_id.signal: item.actual_ns for item in roll.placements}
    assert ticks == {"ready": 10, "sample": 10}

    out = tmp_path / "shared.vcd"
    write_roll(out, parsed, roll)
    observed = verify_roll(out, roll)
    assert [signal for _, signal, _ in observed] == ["ready", "sample"]


def test_same_timestamp_edges_keep_ordinal_and_order(
    backend: str, tmp_path: Path
) -> None:
    content = """$timescale 1 ns $end
$scope module top $end
$var wire 1 ! w $end
$upscope $end
$enddefinitions $end
#0
$dumpvars
0!
$end
#15
1!
#15
0!
"""
    parsed = _parsed_order(tmp_path, content)
    order = parsed.order
    assert [edge.edge_id for edge in order.edges] == [
        EdgeId("w", 15, 0),
        EdgeId("w", 15, 1),
    ]
    for edge in order.edges:
        index = order.edge_index(edge.edge_id)
        order.edges[index] = Edge(
            edge_id=edge.edge_id,
            ticket=Ticket(10, 20),
            value=edge.value,
            var_type=edge.var_type,
            size=edge.size,
            scope=edge.scope,
            bit_index=edge.bit_index,
        )

    roll = solve(order, backend=backend)
    # The weak same-signal ordering permits both edges on one tick, and the
    # same-time ordinal keeps the known 1 -> 0 sequence inside that tick.
    assert [item.actual_ns for item in roll.placements] == [10, 10]

    out = tmp_path / "ordinal.vcd"
    write_roll(out, parsed, roll)
    observed = verify_roll(out, roll)
    assert [(tick, value) for tick, _, value in observed] == [(1, "1"), (1, "0")]


def test_tie_break_prefers_earlier_filed_edge(backend: str, tmp_path: Path) -> None:
    content = """$timescale 1 ns $end
$scope module top $end
$var wire 1 ! ready $end
$var wire 1 " sample $end
$upscope $end
$enddefinitions $end
#0
$dumpvars
0!
0"
$end
#15
1!
#25
1"
"""
    parsed = _parsed_order(tmp_path, content)
    order = parsed.order
    # Each edge has two equally costly ticks (5 ns either way).
    _reticket(order, "ready", 15, 10, 20)
    _reticket(order, "sample", 25, 20, 30)

    roll = solve(order, backend=backend)
    ready, sample = roll.placements
    assert ready.actual_ns == 10
    assert sample.actual_ns == 20
    assert roll.total_movement_ns == 10


def test_same_signal_never_reverses(backend: str, tmp_path: Path) -> None:
    content = """$timescale 1 ns $end
$scope module top $end
$var wire 1 ! w $end
$upscope $end
$enddefinitions $end
#0
$dumpvars
0!
$end
#11
1!
#14
0!
"""
    vcd_path = _write(tmp_path, "w.vcd", content)
    parsed = parse_waveform(vcd_path)
    for edge in parsed.order.edges:
        index = parsed.order.edge_index(edge.edge_id)
        parsed.order.edges[index] = edge.__class__(
            edge_id=edge.edge_id,
            ticket=Ticket(10, 20),
            value=edge.value,
            var_type=edge.var_type,
            size=edge.size,
            scope=edge.scope,
            bit_index=edge.bit_index,
        )
    roll = solve(parsed.order, backend=backend)
    first, second = roll.placements
    assert first.actual_ns <= second.actual_ns

    out = tmp_path / "w_roll.vcd"
    write_roll(out, parsed, roll)
    observed = verify_roll(out, roll)
    assert [value for _, _, value in observed] == ["1", "0"]


def test_backends_agree_on_random_orders(tmp_path: Path) -> None:
    scipy = pytest.importorskip("scipy")  # noqa: F841
    import random

    rng = random.Random(20261202)
    signals = ["a", "b", "c", "d"]
    for trial in range(60):
        order = WorkOrder(timescale=(10, "ns"))
        ids: list[EdgeId] = []
        for signal in signals:
            clock = rng.randrange(0, 40)
            for _ in range(rng.randrange(1, 4)):
                clock += rng.randrange(1, 12)
                edge_id = EdgeId(signal, clock, 0)
                lo = rng.choice((0, 10, 20, 30, 40))
                hi = rng.choice((10, 20, 30, 40, 50, 60))
                if lo > hi:
                    lo, hi = hi, lo
                order.add_edge(
                    Edge(
                        edge_id=edge_id,
                        ticket=Ticket(lo, hi),
                        value="1",
                        var_type="wire",
                        size=1,
                        scope=("top",),
                        bit_index=None,
                    )
                )
                ids.append(edge_id)
        for _ in range(rng.randrange(0, 5)):
            left, right = rng.sample(ids, 2)
            relation = rng.choice(
                (Relation.ORDERED, Relation.SAME_TICK, Relation.SAME_TICK)
            )
            order.constraints.append(Constraint(relation, left, right))

        try:
            python_roll = solve(order, backend="python")
        except InfeasibleWorkOrder:
            with pytest.raises(InfeasibleWorkOrder):
                solve(order, backend="scipy")
            continue

        scipy_roll = solve(order, backend="scipy")
        assert scipy_roll.total_movement_ns == python_roll.total_movement_ns, (
            f"trial {trial} objective mismatch"
        )
        python_ticks = tuple(item.actual_ns for item in python_roll.placements)
        scipy_ticks = tuple(item.actual_ns for item in scipy_roll.placements)
        assert python_ticks == scipy_ticks, f"trial {trial} tie-break mismatch"


def test_empty_work_order_is_zero_movement_roll() -> None:
    order = WorkOrder(timescale=(10, "ns"))
    for backend in ("python", "scipy"):
        roll = solve(order, backend=backend)
        assert roll.placements == ()
        assert roll.total_movement_ns == 0


def test_gridless_ticket_reports_conflict(backend: str, tmp_path: Path) -> None:
    tickets = [
        {"signal": "ready", "original_ns": 11, "ordinal": 0, "lo": 1, "hi": 9},
    ]
    _, order = _order(tmp_path, tickets, [])
    with pytest.raises(InfeasibleWorkOrder) as exc_info:
        solve(order, backend=backend)
    assert exc_info.value.edges == (EdgeId("ready", 11, 0),)


def test_manifest_lists_original_actual_and_ticket(
    backend: str, tmp_path: Path
) -> None:
    tickets = [
        {"signal": "ready", "original_ns": 11, "ordinal": 0, "lo": 9, "hi": 20},
    ]
    parsed, order = _order(tmp_path, tickets, [])
    roll = solve(order, backend=backend)
    report = manifest(roll)
    entry = report["placements"][0]
    assert entry["original_ns"] == 11
    assert entry["actual_ns"] == 10
    assert entry["ticket"] == [9, 20]
    assert entry["movement_ns"] == 1
    assert report["grid_ns"] == GRID_NS


def test_output_vcd_header_and_values(tmp_path: Path) -> None:
    content = """$timescale 1 ns $end
$scope module top $end
$var wire 1 ! ready $end
$upscope $end
$enddefinitions $end
#0
$dumpvars
0!
$end
#11
1!
"""
    vcd_path = _write(tmp_path, "single.vcd", content)
    parsed = parse_waveform(vcd_path)
    edge = parsed.order.edges[0]
    parsed.order.edges[0] = Edge(
        edge_id=edge.edge_id,
        ticket=Ticket(9, 20),
        value=edge.value,
        var_type=edge.var_type,
        size=edge.size,
        scope=edge.scope,
        bit_index=edge.bit_index,
    )
    roll = solve(parsed.order, backend="python")
    out = tmp_path / "roll.vcd"
    write_roll(out, parsed, roll)

    timescale_seen = False
    changes: list[tuple[int, str]] = []
    current = 0
    in_dumpvars = False
    with open(out, "rb") as stream:
        for token in tokenize(stream):
            if token.kind is TokenKind.TIMESCALE:
                assert token.timescale.magnitude == 10
                assert token.timescale.unit.value == "ns"
                timescale_seen = True
            elif token.kind is TokenKind.DUMPVARS:
                in_dumpvars = True
            elif token.kind is TokenKind.END and in_dumpvars:
                in_dumpvars = False
            elif token.kind is TokenKind.CHANGE_TIME:
                current = token.time_change
            elif token.kind is TokenKind.CHANGE_SCALAR and not in_dumpvars:
                changes.append((current, token.scalar_change.value))
    assert timescale_seen
    assert changes == [(1, "1")]


def test_cli_end_to_end(tmp_path: Path) -> None:
    vcd_path = _write(tmp_path, "original.vcd", ORIGINAL_VCD)
    spec = {
        "tickets": [
            {"signal": "ready", "original_ns": 11, "ordinal": 0, "lo": 9, "hi": 20},
            {"signal": "ready", "original_ns": 14, "ordinal": 0, "lo": 10, "hi": 20},
            {"signal": "sample", "original_ns": 18, "ordinal": 0, "lo": 10, "hi": 20},
            {"signal": "probe", "original_ns": 15, "ordinal": 0, "lo": 10, "hi": 20},
        ],
        "constraints": [
            {"relation": "ordered", "a": "ready@11ns#0", "b": "ready@14ns#0"},
            {"relation": "same_tick", "a": "sample@18ns#0", "b": "ready@14ns#0"},
        ],
    }
    spec_path = tmp_path / "order.json"
    spec_path.write_text(json.dumps(spec))
    out = tmp_path / "roll.vcd"
    report = tmp_path / "manifest.json"
    code = cli_main(
        [
            str(vcd_path),
            str(spec_path),
            str(out),
            "--manifest",
            str(report),
            "--backend",
            "python",
        ]
    )
    assert code == 0
    assert out.exists()
    payload = json.loads(report.read_text())
    assert payload["total_movement_ns"] == 14


def test_cli_reports_infeasible_edges(tmp_path: Path) -> None:
    vcd_path = _write(tmp_path, "original.vcd", ORIGINAL_VCD)
    spec = {
        "tickets": [
            {"signal": "ready", "original_ns": 11, "ordinal": 0, "lo": 9, "hi": 20},
            {"signal": "ready", "original_ns": 14, "ordinal": 0, "lo": 10, "hi": 20},
            {"signal": "sample", "original_ns": 18, "ordinal": 0, "lo": 10, "hi": 10},
            {"signal": "probe", "original_ns": 15, "ordinal": 0, "lo": 0, "hi": 100},
        ],
        "constraints": [
            {"relation": "ordered", "a": "ready@11ns#0", "b": "ready@14ns#0"},
            {"relation": "same_tick", "a": "sample@18ns#0", "b": "ready@14ns#0"},
        ],
    }
    spec_path = tmp_path / "order.json"
    spec_path.write_text(json.dumps(spec))
    code = cli_main(
        [
            str(vcd_path),
            str(spec_path),
            str(tmp_path / "roll.vcd"),
            "--backend",
            "python",
        ]
    )
    assert code == 2
    assert not (tmp_path / "roll.vcd").exists()

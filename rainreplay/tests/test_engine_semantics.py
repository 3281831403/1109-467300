"""Unit tests for the minute routing engine semantics."""

import pytest

from rainreplay.engine import simulate, state_at_minute
from rainreplay.model import Edge, Graph, Node, SourceInput


def _graph(nodes, edges, duty=None, case_id="unit"):
    return Graph(
        case_id=case_id,
        nodes={node.node_id: node for node in nodes},
        edges=edges,
        duty_order=duty or {},
    )


def test_partial_cap_shares_total_and_forwards_remainder():
    graph = _graph(
        [
            Node("A", "source"), Node("B", "source"),
            Node("O", "port", capacity_per_minute=1.5),
            Node("P", "port", capacity_per_minute=10),
        ],
        [
            Edge("e_AO", "A", "O", minutes=2),
            Edge("e_BO", "B", "O", minutes=2),
            Edge("e_OP", "O", "P", minutes=1),
        ],
        duty={"A": 1, "B": 2},
    )
    result = simulate(graph, [
        SourceInput("A", 1.0, rain_minute=0),
        SourceInput("B", 2.0, rain_minute=0),
    ], issuance="T")

    signs = {(s.source_id, s.port_id, s.minute): s.amount for s in result.signings}
    assert signs[("A", "O", 2)] == pytest.approx(1.0)
    assert signs[("B", "O", 2)] == pytest.approx(0.5)
    assert signs[("B", "P", 3)] == pytest.approx(1.5)
    assert result.conservation["unaccounted"] == 0.0

    op = [h for h in result.handovers if h.edge_id == "e_OP"]
    assert len(op) == 1
    assert op[0].source_id == "B"
    assert op[0].volume == pytest.approx(1.5)
    assert op[0].depart_minute == 2 and op[0].arrive_minute == 3


def test_dinf_fractional_split_uses_proportions_and_edge_minutes():
    graph = _graph(
        [
            Node("S", "source"), Node("J", "junction"),
            Node("R0", "port", capacity_per_minute=100),
            Node("R1", "port", capacity_per_minute=100),
        ],
        [
            Edge("e_SJ", "S", "J", minutes=1),
            Edge("e_JR0", "J", "R0", minutes=2, proportion=0.25),
            Edge("e_JR1", "J", "R1", minutes=3, proportion=0.75),
        ],
        duty={"S": 1},
    )
    result = simulate(graph, [SourceInput("S", 4.0)], issuance="T")
    by_port = {(s.port_id, s.minute): s.amount for s in result.signings}
    assert by_port[("R0", 3)] == pytest.approx(1.0)
    assert by_port[("R1", 4)] == pytest.approx(3.0)
    split_rows = {h.edge_id: h for h in result.handovers if h.edge_id.startswith("e_JR")}
    assert split_rows["e_JR0"].volume == pytest.approx(1.0)
    assert split_rows["e_JR0"].depart_minute == 1
    assert split_rows["e_JR0"].arrive_minute == 3
    assert split_rows["e_JR1"].volume == pytest.approx(3.0)
    assert split_rows["e_JR1"].arrive_minute == 4


def test_zero_capacity_port_does_not_sign_and_forwards_all():
    graph = _graph(
        [
            Node("S", "source"),
            Node("O", "port", capacity_per_minute=0.0),
            Node("P", "port", capacity_per_minute=10),
        ],
        [
            Edge("e_SO", "S", "O", minutes=2),
            Edge("e_OP", "O", "P", minutes=1),
        ],
        duty={"S": 1},
    )
    result = simulate(graph, [SourceInput("S", 1.0)], issuance="T")
    assert not [s for s in result.signings if s.port_id == "O"]
    assert [(s.port_id, s.minute) for s in result.signings] == [("P", 3)]


def test_first_receipt_is_recorded_once_per_fragment():
    graph = _graph(
        [
            Node("S", "source"),
            Node("O", "port", capacity_per_minute=10),
            Node("P", "port", capacity_per_minute=10),
        ],
        [Edge("e_SO", "S", "O", minutes=1), Edge("e_OP", "O", "P", minutes=1)],
        duty={"S": 1},
    )
    result = simulate(graph, [SourceInput("S", 1.0)], issuance="T")
    assert len(result.signings) == 1
    assert result.signings[0].port_id == "O"
    assert not [h for h in result.handovers if h.edge_id == "e_OP"]


def test_cycle_and_bad_proportion_are_rejected():
    with pytest.raises(ValueError, match="cycle"):
        _graph(
            [Node("A", "source"), Node("B", "junction"), Node("C", "junction")],
            [Edge("e1", "A", "B", minutes=1), Edge("e2", "B", "C", minutes=1),
             Edge("e3", "C", "B", minutes=1)],
        ).validate()

    with pytest.raises(ValueError, match="sum"):
        _graph(
            [Node("S", "source"), Node("J", "junction"),
             Node("R0", "port", capacity_per_minute=1), Node("R1", "port", capacity_per_minute=1)],
            [Edge("e_SJ", "S", "J", minutes=1),
             Edge("e_JR0", "J", "R0", minutes=1, proportion=0.4),
             Edge("e_JR1", "J", "R1", minutes=1, proportion=0.4)],
        ).validate()


def test_simulation_is_deterministic():
    graph = _graph(
        [Node("A", "source"), Node("B", "source"),
         Node("O", "port", capacity_per_minute=1), Node("P", "port", capacity_per_minute=1)],
        [Edge("e_AO", "A", "O", minutes=2), Edge("e_BO", "B", "O", minutes=2),
         Edge("e_OP", "O", "P", minutes=1)],
        duty={"A": 1, "B": 2},
    )
    sources = [SourceInput("A", 1.0), SourceInput("B", 1.0)]
    first = simulate(graph, sources, issuance="V1")
    second = simulate(graph, sources, issuance="V1")
    assert first.events == second.events
    assert [s.to_dict() for s in first.signings] == [s.to_dict() for s in second.signings]


def test_state_at_reconciles_each_minute():
    graph = _graph(
        [Node("A", "source"), Node("B", "source"),
         Node("O", "port", capacity_per_minute=1), Node("P", "port", capacity_per_minute=1)],
        [Edge("e_AO", "A", "O", minutes=2), Edge("e_BO", "B", "O", minutes=2),
         Edge("e_OP", "O", "P", minutes=1)],
        duty={"A": 1, "B": 2},
    )
    result = simulate(graph, [SourceInput("A", 1.0), SourceInput("B", 1.0)], issuance="V1")
    for minute in range(0, 5):
        rows = state_at_minute(result, minute)
        for row in rows:
            total = (row["signed_amount"] + row["in_transit_amount"]
                     + row["outlet_amount"] + row["uninjected_amount"])
            assert abs(total - row["effective_amount"]) < 1e-6

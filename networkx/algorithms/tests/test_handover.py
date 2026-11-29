"""Tests for handover receipt checklist checking."""

from fractions import Fraction
from random import Random

import pytest

import networkx as nx
from networkx.algorithms.handover import (
    HandoverChecklist,
    HandoverCheckResult,
    check_handover_checklist,
)

RECV = "recv"
RECHECK = "recheck"
SEND = "send"


def _add_edge(G, u, v, key, station, categories, time_, scale):
    G.add_edge(
        u,
        v,
        key,
        station=station,
        categories=tuple(categories),
        time=Fraction(time_) * scale,
    )


def build_three_handover_graph(
    scale=1, *, with_dual_receipt=False, with_recheck_key=False
):
    """Build the three-handover receipt graph from the scenario description.

    The two supplementary line-2 receipts at the third backup station are
    omitted by default and added independently via the two flags.
    """
    scale = Fraction(scale)
    G = nx.MultiDiGraph()
    line1_stations = ["A1", "B1", "C1", "D1"]
    line2_stations = ["A2", "B2", "C2", "D2"]
    send_l1 = [10, 20, 30]
    send_l2 = [11, 21, 31]
    backup_leads = [(2, 1), (1, 2), (2, 2)]

    for handover in range(3):
        index = handover + 1
        primary = f"P{index}"
        backup = f"B{index}"
        batch = f"batch{index}"
        G.add_node(primary)
        G.add_node(backup)
        G.add_node(batch)
        send_station_l1 = line1_stations[handover]
        recv_station_l1 = line1_stations[handover + 1]
        send_station_l2 = line2_stations[handover]
        recv_station_l2 = line2_stations[handover + 1]
        t_send_l1 = send_l1[handover]
        t_send_l2 = send_l2[handover]

        # Primary workstation: receipts share the send original time.
        _add_edge(
            G,
            primary,
            batch,
            f"p{index}_l1_send",
            send_station_l1,
            [SEND],
            t_send_l1,
            scale,
        )
        _add_edge(
            G,
            primary,
            batch,
            f"p{index}_l1_recv",
            recv_station_l1,
            [RECV],
            t_send_l1,
            scale,
        )
        _add_edge(
            G,
            primary,
            batch,
            f"p{index}_l2_send",
            send_station_l2,
            [SEND],
            t_send_l2,
            scale,
        )
        _add_edge(
            G,
            primary,
            batch,
            f"p{index}_l2_recv",
            recv_station_l2,
            [RECV],
            t_send_l2,
            scale,
        )
        _add_edge(
            G,
            primary,
            batch,
            f"p{index}_l2_recheck",
            recv_station_l2,
            [RECHECK],
            t_send_l2,
            scale,
        )

        lead_l1, lead_l2 = backup_leads[handover]
        _add_edge(
            G,
            backup,
            batch,
            f"b{index}_l1_send",
            send_station_l1,
            [SEND],
            t_send_l1,
            scale,
        )
        _add_edge(
            G,
            backup,
            batch,
            f"b{index}_l1_recv",
            recv_station_l1,
            [RECV],
            t_send_l1 - lead_l1,
            scale,
        )
        _add_edge(
            G,
            backup,
            batch,
            f"b{index}_l2_send",
            send_station_l2,
            [SEND],
            t_send_l2,
            scale,
        )

        if handover < 2:
            _add_edge(
                G,
                backup,
                batch,
                f"b{index}_l2_recv",
                recv_station_l2,
                [RECV],
                t_send_l2 - lead_l2,
                scale,
            )
            _add_edge(
                G,
                backup,
                batch,
                f"b{index}_l2_recheck",
                recv_station_l2,
                [RECHECK],
                t_send_l2 - lead_l2,
                scale,
            )
        else:
            # The third backup station initially lacks line-2 receipts.
            if with_dual_receipt:
                _add_edge(
                    G,
                    backup,
                    batch,
                    "b3_l2_dual",
                    recv_station_l2,
                    [RECV, RECHECK],
                    t_send_l2 - 3,
                    scale,
                )
            if with_recheck_key:
                _add_edge(
                    G,
                    backup,
                    batch,
                    "b3_l2_recheck_extra",
                    recv_station_l2,
                    [RECHECK],
                    t_send_l2 - 3,
                    scale,
                )
    return G


# Every recv/recheck must time-align with the send after correction: the
# backup leads are encoded in the original times, so the corrected delay
# window itself is always the closed point interval [0, 0].


def build_three_handover_checklist(scale=1, *, lines=(1, 2)):
    scale = Fraction(scale)
    roles = {}
    slots = {}
    line1_stations = ["A1", "B1", "C1", "D1"]
    line2_stations = ["A2", "B2", "C2", "D2"]
    stations_per_line = {1: line1_stations, 2: line2_stations}

    for handover in range(3):
        index = handover + 1
        role = f"role{index}"
        roles[role] = (f"P{index}", f"B{index}")
        roles[f"batchrole{index}"] = (f"batch{index}",)
        for line in lines:
            stations = stations_per_line[line]
            send_station = stations[handover]
            recv_station = stations[handover + 1]
            send_slot = f"h{index}_l{line}_send"
            recv_slot = f"h{index}_l{line}_recv"
            slots[send_slot] = (role, f"batchrole{index}", send_station, (SEND,))
            slots[recv_slot] = (role, f"batchrole{index}", recv_station, (RECV,))
            if line == 2:
                recheck_slot = f"h{index}_l{line}_recheck"
                slots[recheck_slot] = (
                    role,
                    f"batchrole{index}",
                    recv_station,
                    (RECHECK,),
                )

    checklist = HandoverChecklist(roles, slots)
    checklist.fix_station_offset("A1", 0 * scale)
    checklist.fix_station_offset("A2", 0 * scale)
    checklist.fix_station_offset("D1", 2 * scale)
    checklist.fix_station_offset("D2", 3 * scale)
    for station in ("B1", "C1", "B2", "C2"):
        checklist.set_station_range(station, -10 * scale, 10 * scale)

    for handover in range(3):
        index = handover + 1
        for line in lines:
            send_slot = f"h{index}_l{line}_send"
            recv_slot = f"h{index}_l{line}_recv"
            checklist.add_time_difference(recv_slot, send_slot, 0, 0)
            if line == 2:
                recheck_slot = f"h{index}_l{line}_recheck"
                checklist.add_time_difference(recheck_slot, send_slot, 0, 0)
    return checklist


def expected_final_mapping():
    return {
        "role1": "P1",
        "role2": "P2",
        "role3": "B3",
        "batchrole1": "batch1",
        "batchrole2": "batch2",
        "batchrole3": "batch3",
    }


def test_single_line_checks_match():
    G = build_three_handover_graph()
    for line in (1, 2):
        checklist = build_three_handover_checklist(lines=(line,))
        result = check_handover_checklist(G, checklist)
        assert result.matched, result
        assert result.attempts <= result.budget


def test_combined_check_rejects_without_supplementary_receipts():
    G = build_three_handover_graph()
    checklist = build_three_handover_checklist()
    result = check_handover_checklist(G, checklist)
    assert result.status == "infeasible"
    assert result.node_mapping == {}
    assert result.edge_mapping == {}


def test_one_dual_category_edge_still_rejected():
    G = build_three_handover_graph(with_dual_receipt=True)
    checklist = build_three_handover_checklist()
    result = check_handover_checklist(G, checklist)
    assert result.status == "infeasible"


def test_combined_check_passes_with_two_supplementary_keys():
    G = build_three_handover_graph(with_dual_receipt=True, with_recheck_key=True)
    checklist = build_three_handover_checklist()
    result = check_handover_checklist(G, checklist)
    assert result.matched, result
    assert result.node_mapping == expected_final_mapping()
    recv_identity = result.edge_mapping["h3_l2_recv"]
    recheck_identity = result.edge_mapping["h3_l2_recheck"]
    assert recv_identity == ("B3", "batch3", "b3_l2_dual")
    assert recheck_identity == ("B3", "batch3", "b3_l2_recheck_extra")
    # Every slot uses a distinct original edge.
    assert len(set(result.edge_mapping.values())) == len(result.edge_mapping)
    # Fixed station offsets are honoured exactly.
    assert result.offsets["A1"] == 0
    assert result.offsets["A2"] == 0
    assert result.offsets["D1"] == 2
    assert result.offsets["D2"] == 3


def test_fractional_scaling_preserves_conclusions_and_keys():
    for scale in (Fraction(1, 4), Fraction(2, 7)):
        G0 = build_three_handover_graph()
        cl0 = build_three_handover_checklist()
        Gs = build_three_handover_graph(
            scale, with_dual_receipt=True, with_recheck_key=True
        )
        cls = build_three_handover_checklist(scale)
        r0 = check_handover_checklist(
            build_three_handover_graph(with_dual_receipt=True, with_recheck_key=True),
            cl0,
        )
        rs = check_handover_checklist(Gs, cls)
        assert r0.status == rs.status == "matched"
        assert rs.node_mapping == expected_final_mapping()
        assert rs.edge_mapping.keys() == r0.edge_mapping.keys()
        for slot, identity in rs.edge_mapping.items():
            assert identity[2] == r0.edge_mapping[slot][2]
        for station, offset in rs.offsets.items():
            assert offset == r0.offsets[station] * scale
        # The incomplete graphs stay infeasible under scaling.
        incomplete = build_three_handover_graph(scale)
        assert (
            check_handover_checklist(
                incomplete, build_three_handover_checklist(scale)
            ).status
            == "infeasible"
        )


def _long_batch_leads(num_handovers):
    """Per-handover clock-offset increments, varying along the chain."""
    primary_l1 = [1 + (handover % 2) for handover in range(num_handovers)]
    backup_l2 = [2 - (handover % 2) for handover in range(num_handovers)]
    return primary_l1, backup_l2


def build_long_batch_graph(num_handovers, *, shuffle=False, seed=0):
    """Cross-warehouse batch with complete records at every workstation.

    Primary stations only advance the line-1 clock and backup stations only
    advance the line-2 clock, so the line-1 end anchor forces primaries
    everywhere while the line-2 anchor forces backups everywhere.  The
    increments differ from handover to handover but stay small enough for the
    wide middle-station ranges.
    """
    rng = Random(seed)
    primary_l1, backup_l2 = _long_batch_leads(num_handovers)
    G = nx.MultiDiGraph()
    l1_stations = [f"L1_{i}" for i in range(num_handovers + 1)]
    l2_stations = [f"L2_{i}" for i in range(num_handovers + 1)]
    triples = []
    for handover in range(num_handovers):
        index = handover + 1
        for workstation, lead_l1, lead_l2 in (
            (f"P{index}", primary_l1[handover], 0),
            (f"B{index}", 0, backup_l2[handover]),
        ):
            batch = f"batch{index}"
            send_l1 = 100 + handover
            send_l2 = 200 + handover
            edges = [
                (
                    workstation,
                    batch,
                    f"{workstation}_l1_send",
                    l1_stations[handover],
                    [SEND],
                    send_l1,
                ),
                (
                    workstation,
                    batch,
                    f"{workstation}_l1_recv",
                    l1_stations[handover + 1],
                    [RECV],
                    send_l1 - lead_l1,
                ),
                (
                    workstation,
                    batch,
                    f"{workstation}_l2_send",
                    l2_stations[handover],
                    [SEND],
                    send_l2,
                ),
                (
                    workstation,
                    batch,
                    f"{workstation}_l2_recv",
                    l2_stations[handover + 1],
                    [RECV],
                    send_l2 - lead_l2,
                ),
                (
                    workstation,
                    batch,
                    f"{workstation}_l2_recheck",
                    l2_stations[handover + 1],
                    [RECHECK],
                    send_l2 - lead_l2,
                ),
            ]
            triples.append(edges)
    if shuffle:
        rng.shuffle(triples)
    for edges in triples:
        if shuffle:
            rng.shuffle(edges)
        for u, v, key, station, categories, time_ in edges:
            G.add_edge(
                u,
                v,
                key,
                station=station,
                categories=tuple(categories),
                time=Fraction(time_),
            )
    return G, l1_stations, l2_stations


def build_long_batch_checklist(
    num_handovers, l1_stations, l2_stations, *, shuffle=False, seed=0
):
    rng = Random(seed + 1)
    roles = {}
    slots = {}
    for handover in range(num_handovers):
        index = handover + 1
        role = f"role{index}"
        roles[role] = (f"P{index}", f"B{index}")
        roles[f"batchrole{index}"] = (f"batch{index}",)
        for line, stations in ((1, l1_stations), (2, l2_stations)):
            send_station = stations[handover]
            recv_station = stations[handover + 1]
            send_slot = f"h{index}_l{line}_send"
            recv_slot = f"h{index}_l{line}_recv"
            slots[send_slot] = (role, f"batchrole{index}", send_station, (SEND,))
            slots[recv_slot] = (role, f"batchrole{index}", recv_station, (RECV,))
            if line == 2:
                recheck_slot = f"h{index}_l{line}_recheck"
                slots[recheck_slot] = (
                    role,
                    f"batchrole{index}",
                    recv_station,
                    (RECHECK,),
                )
    checklist = HandoverChecklist(roles, slots)
    end_l1 = l1_stations[-1]
    end_l2 = l2_stations[-1]
    primary_l1, backup_l2 = _long_batch_leads(num_handovers)
    target_l1 = sum(primary_l1)
    target_l2 = sum(backup_l2)
    checklist.fix_station_offset(l1_stations[0], 0)
    checklist.fix_station_offset(l2_stations[0], 0)
    checklist.fix_station_offset(end_l1, target_l1)
    checklist.fix_station_offset(end_l2, target_l2)
    middle = l1_stations[1:-1] + l2_stations[1:-1]
    for station in middle:
        checklist.set_station_range(station, -100, 100)
    for handover in range(num_handovers):
        index = handover + 1
        for line in (1, 2):
            send_slot = f"h{index}_l{line}_send"
            recv_slot = f"h{index}_l{line}_recv"
            checklist.add_time_difference(recv_slot, send_slot, 0, 0)
            if line == 2:
                recheck_slot = f"h{index}_l{line}_recheck"
                checklist.add_time_difference(recheck_slot, send_slot, 0, 0)
    if shuffle:
        checklist.roles = {
            name: checklist.roles[name]
            for name in rng.sample(list(checklist.roles), len(checklist.roles))
        }
        checklist.slots = {
            name: checklist.slots[name]
            for name in rng.sample(list(checklist.slots), len(checklist.slots))
        }
    return checklist


def test_long_batch_lines_match_individually():
    num_handovers = 20
    G, l1, l2 = build_long_batch_graph(num_handovers)
    full = build_long_batch_checklist(num_handovers, l1, l2)
    for line in (1, 2):
        line_roles = {}
        line_slots = {}
        for name, candidates in full.roles.items():
            line_roles[name] = candidates
        for name, spec in full.slots.items():
            if f"_l{line}_" in name:
                line_slots[name] = spec
        single = HandoverChecklist(line_roles, line_slots)
        for station, (low, high) in full.station_ranges.items():
            single.set_station_range(station, low, high)
        for station, offset in full.fixed_offsets.items():
            if station in single.stations():
                single.fix_station_offset(station, offset)
        for a, b, low, high in full.time_differences:
            if a in line_slots and b in line_slots:
                single.add_time_difference(a, b, low, high)
        result = check_handover_checklist(G, single)
        assert result.matched, result


def test_long_batch_combined_rejects_within_budget():
    num_handovers = 20
    G, l1, l2 = build_long_batch_graph(num_handovers)
    checklist = build_long_batch_checklist(num_handovers, l1, l2)
    result = check_handover_checklist(G, checklist, budget=40000)
    assert result.status == "infeasible"
    assert result.attempts <= 40000


def test_long_batch_budget_and_order_invariance():
    num_handovers = 20
    baseline_graph, l1, l2 = build_long_batch_graph(num_handovers)
    baseline_checklist = build_long_batch_checklist(num_handovers, l1, l2)
    baseline = check_handover_checklist(
        baseline_graph, baseline_checklist, budget=40000
    )
    assert baseline.status == "infeasible"
    assert baseline.attempts <= 40000
    for seed in range(3):
        G, l1, l2 = build_long_batch_graph(num_handovers, shuffle=True, seed=seed)
        checklist = build_long_batch_checklist(
            num_handovers, l1, l2, shuffle=True, seed=seed
        )
        result = check_handover_checklist(G, checklist, budget=40000)
        assert result.status == baseline.status
        # Internal canonical ordering makes the attempt count independent
        # of graph and checklist insertion order.
        assert result.attempts == baseline.attempts

    # A deliberately tiny budget may be inconclusive, but must never claim
    # either a match or a proof of infeasibility.
    G, l1, l2 = build_long_batch_graph(num_handovers)
    checklist = build_long_batch_checklist(num_handovers, l1, l2)
    tiny = check_handover_checklist(G, checklist, budget=2)
    assert tiny.status == "inconclusive"
    assert tiny.exhausted
    assert tiny.node_mapping == {}
    assert tiny.edge_mapping == {}


def test_roles_must_map_to_distinct_nodes():
    G = nx.MultiDiGraph()
    G.add_edge("s", "batch", 0, station="q", categories=("c",), time=0)
    checklist = HandoverChecklist(
        roles={"r1": ("s",), "r2": ("s",), "b": ("batch",)},
        slots={
            "x": ("r1", "b", "q", ("c",)),
            "y": ("r2", "b", "q", ("c",)),
        },
    )
    result = check_handover_checklist(G, checklist)
    assert result.status == "infeasible"


def test_one_edge_cannot_fill_two_slots():
    G = nx.MultiDiGraph()
    G.add_edge("s", "batch", 0, station="q", categories=("a", "b"), time=Fraction(1, 2))
    checklist = HandoverChecklist(
        roles={"r": ("s",), "b": ("batch",)},
        slots={
            "x": ("r", "b", "q", ("a",)),
            "y": ("r", "b", "q", ("b",)),
        },
    )
    result = check_handover_checklist(G, checklist)
    assert result.status == "infeasible"


def test_extra_edges_are_ignored_and_intervals_are_closed():
    G = nx.MultiDiGraph()
    G.add_edge("s", "batch", 0, station="q", categories=("a",), time=1)
    G.add_edge("s", "batch", 1, station="q", categories=("b",), time=2)
    G.add_edge("s", "batch", 2, station="q", categories=("unused",), time=9)
    checklist = HandoverChecklist(
        roles={"r": ("s",), "b": ("batch",)},
        slots={
            "x": ("r", "b", "q", ("a",)),
            "y": ("r", "b", "q", ("b",)),
        },
    )
    # Closed interval hitting the boundary exactly.
    checklist.add_time_difference("y", "x", 1, 1)
    result = check_handover_checklist(G, checklist)
    assert result.matched
    assert result.edge_mapping == {
        "x": ("s", "batch", 0),
        "y": ("s", "batch", 1),
    }


def test_direction_station_and_category_must_all_fit():
    G = nx.MultiDiGraph()
    G.add_edge("s", "batch", 0, station="q", categories=("a",), time=1)
    base_roles = {"r": ("s",), "b": ("batch",)}
    wrong_direction = HandoverChecklist(
        roles=base_roles, slots={"x": ("b", "r", "q", ("a",))}
    )
    assert check_handover_checklist(G, wrong_direction).status == "infeasible"
    wrong_station = HandoverChecklist(
        roles=base_roles, slots={"x": ("r", "b", "other", ("a",))}
    )
    assert check_handover_checklist(G, wrong_station).status == "infeasible"
    wrong_category = HandoverChecklist(
        roles=base_roles, slots={"x": ("r", "b", "q", ("z",))}
    )
    assert check_handover_checklist(G, wrong_category).status == "infeasible"


def test_requires_directed_multigraph():
    with pytest.raises(nx.NetworkXError):
        check_handover_checklist(
            nx.Graph(),
            HandoverChecklist(
                roles={"r": ("s",), "b": ("t",)},
                slots={"x": ("r", "b", "q", ("c",))},
            ),
        )


def test_invalid_checklist_inputs():
    with pytest.raises(ValueError):
        HandoverChecklist(roles={}, slots={})
    with pytest.raises(ValueError):
        HandoverChecklist(roles={"r": ("s",)}, slots={})
    with pytest.raises(ValueError):
        HandoverChecklist(
            roles={"r": ("s",), "b": ("t",)},
            slots={"x": ("r", "unknown", "q", ("c",))},
        )


def test_budget_must_be_positive():
    G = nx.MultiDiGraph()
    G.add_edge("s", "t", 0, station="q", categories=("c",), time=0)
    checklist = HandoverChecklist(
        roles={"r": ("s",), "b": ("t",)},
        slots={"x": ("r", "b", "q", ("c",))},
    )
    with pytest.raises(ValueError):
        check_handover_checklist(G, checklist, budget=0)


def test_result_repr_and_properties():
    result = HandoverCheckResult("matched", {}, {}, {}, 3, 40000)
    assert result.matched
    assert not result.exhausted
    assert "matched" in repr(result)

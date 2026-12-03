#!/usr/bin/env python3
# encoding: utf-8
"""
tests.test_lanechange_intervals
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Directed mileage, authorized lane changes, levels and explicit transfers.

The scenarios below are small maps with straight, parallel lanes.  Distances
are in metres and the graph uses Euclidean (non latitude-longitude) coordinates.

:license: Apache License, Version 2.0, see LICENSE for details.
"""
import logging

import pytest

import leuvenmapmatching as mm
from leuvenmapmatching.map.inmem import InMemMap
from leuvenmapmatching.map.lane import (
    REASON_INTERVALS_TOUCH_ONLY,
    REASON_MISSING_CROSS_LEVEL_TRANSFER,
    REASON_NO_AUTHORIZATION,
    REASON_OPPOSITE_DIRECTION,
    REASON_SOURCE_OUTSIDE_INTERVAL,
    REASON_TARGET_OUTSIDE_INTERVAL,
    REASON_TRANSFER_POINT_OUTSIDE,
)
from leuvenmapmatching.matcher.distance import DistanceMatcher


logger = mm.logger


def make_map(edges, levels=None):
    """Build a straight-lane map from ``label -> (y, x_start, x_end)``."""
    nodes = {}
    graph = {}
    for lane, (y, x0, x1) in edges.items():
        n1 = (lane, "a")
        n2 = (lane, "b")
        nodes[n1] = (y, x0)
        nodes[n2] = (y, x1)
        graph[n1] = (nodes[n1], [n2])
        graph[n2] = (nodes[n2], [])
    m = InMemMap("lanes", graph=graph, use_latlon=False)
    lane_edges = {lane: ((lane, "a"), (lane, "b")) for lane in edges}
    if levels:
        for lane, level in levels.items():
            m.set_lane_level(lane_edges[lane], level)
    return m, lane_edges


def matcher(map_con, **kwargs):
    defaults = dict(obs_noise=0.5, obs_noise_ne=2, dist_noise=0.5,
                    non_emitting_states=True, only_edges=True)
    defaults.update(kwargs)
    return DistanceMatcher(map_con, **defaults)


def test_parallel_tail_origin_interval():
    """B's mileage zero lies at A's station 20.

    The map authorizes A [35,55] -> B [15,35].  The observation projected on
    A30 must not switch to B10, while A45 -> B25 lies in the shared opening.
    """
    m, lane_edges = make_map({
        "A": (0.0, 0, 100),
        "B": (2.0, 20, 120),
    })
    A, B = lane_edges["A"], lane_edges["B"]
    assert m.edge_length(A) == 100
    assert m.edge_length(B) == 100
    m.add_lane_change(A, B, source_interval=(35, 55), target_interval=(15, 35))

    assert not m.check_lane_change(A, B, source_mileage=30, target_mileage=10).allowed
    assert m.check_lane_change(A, B, source_mileage=45, target_mileage=25).allowed

    # The registration is interpreted on a common station axis: B's 0 is A's
    # 20, so both intervals describe the same physical stretch A [35,55].
    assert m._station_origins(A, B) == (0.0, 20.0)


def test_switch_not_possible_just_from_a30_to_b10():
    """The projection on A30 is in the near set, but the change is refused."""
    m, lane_edges = make_map({"A": (0.0, 0, 100), "B": (2.0, 20, 120)})
    A, B = lane_edges["A"], lane_edges["B"]
    m.add_lane_change(A, B, source_interval=(35, 55), target_interval=(15, 35))
    decision = m.check_lane_change(A, B, source_mileage=30, target_mileage=10)
    assert not decision.allowed
    assert decision.reason in (REASON_SOURCE_OUTSIDE_INTERVAL, REASON_TARGET_OUTSIDE_INTERVAL)


def test_switch_possible_a45_to_b25():
    m, lane_edges = make_map({"A": (0.0, 0, 100), "B": (2.0, 20, 120)})
    A, B = lane_edges["A"], lane_edges["B"]
    m.add_lane_change(A, B, source_interval=(35, 55), target_interval=(15, 35))
    decision = m.check_lane_change(A, B, source_mileage=45, target_mileage=25)
    assert decision.allowed
    assert decision.source_interval == (35.0, 55.0)
    assert decision.target_interval == (15.0, 35.0)
    assert decision.source_mileage == 45
    assert decision.target_mileage == 25


def test_switch_possible_a45_to_b25_from_full_projection():
    """The matcher validates the projected points, not a pre-signed edge name."""
    m, lane_edges = make_map({"A": (0.0, 0, 100), "B": (2.0, 20, 120)})
    A, B = lane_edges["A"], lane_edges["B"]
    m.add_lane_change(A, B, source_interval=(35, 55), target_interval=(15, 35))

    decision = m.check_lane_change(A, B,
                                   source_projection=(0.0, 45.0),
                                   target_projection=(2.0, 45.0))
    assert decision.allowed
    assert decision.target_mileage == pytest.approx(25.0)

    # The same target edge name is refused when the projection is A30.
    decision = m.check_lane_change(A, B,
                                   source_projection=(0.0, 30.0),
                                   target_projection=(2.0, 30.0))
    assert not decision.allowed


def test_interval_is_registered_per_projection_not_whole_edge():
    """A sign on the whole parallel pair would allow A0 -> B0; it must not."""
    m, lane_edges = make_map({"A": (0.0, 0, 100), "B": (2.0, 20, 120)})
    A, B = lane_edges["A"], lane_edges["B"]
    m.add_lane_change(A, B, source_interval=(35, 55), target_interval=(15, 35))
    for sm, tm in [(0.0, 0.0), (20.0, 0.0), (80.0, 60.0), (100.0, 80.0)]:
        assert not m.check_lane_change(A, B, source_mileage=sm, target_mileage=tm).allowed


def test_reregistered_origin_converts_back_from_both_sides():
    """The same shared region is found from A's side and from B's side."""
    m, lane_edges = make_map({"A": (0.0, 0, 100), "B": (2.0, 20, 120)})
    A, B = lane_edges["A"], lane_edges["B"]
    m.add_lane_change(A, B, source_interval=(35, 55), target_interval=(15, 35))
    first = m.check_lane_change(A, B, source_mileage=45, target_mileage=25)
    assert first.allowed
    a_stations = (first.source_interval[0] + 0.0, first.source_interval[1] + 0.0)
    b_stations = (first.target_interval[0] + 20.0, first.target_interval[1] + 20.0)
    assert a_stations == b_stations == (35.0, 55.0)

    # Register from the target side only; the source interval is derived.
    m.add_lane_change(A, B, target_interval=(15, 35))
    auth = m.lane_change_authorizations[0]
    assert auth.source_interval == (35.0, 55.0)
    assert auth.target_interval == (15.0, 35.0)
    assert m.check_lane_change(A, B, source_mileage=45, target_mileage=25).allowed


def test_reregistered_target_touching_is_not_bridgeable():
    """B's authorized segment is re-registered as [35,45] in B's own mileage.

    On the shared station axis that is A [55,65], so it only touches A's
    [35,55].  Contact is not an opening; a one-metre tolerance may not be used
    to bridge the gap.
    """
    m, lane_edges = make_map({"A": (0.0, 0, 100), "B": (2.0, 20, 120)})
    A, B = lane_edges["A"], lane_edges["B"]
    m.add_lane_change(A, B, source_interval=(35, 55), target_interval=(15, 35))
    m.add_lane_change(A, B, source_interval=(35, 55), target_interval=(35, 45))

    decision = m.check_lane_change(A, B, source_mileage=55, target_mileage=35)
    assert not decision.allowed
    assert decision.reason == REASON_INTERVALS_TOUCH_ONLY

    # Even a projection 1 m inside neither interval must not help.
    decision = m.check_lane_change(A, B, source_mileage=55, target_mileage=34)
    assert not decision.allowed
    assert decision.reason == REASON_INTERVALS_TOUCH_ONLY


def test_touching_intervals_with_explicit_transfer_point():
    m, lane_edges = make_map({"A": (0.0, 0, 100), "B": (2.0, 20, 120)})
    A, B = lane_edges["A"], lane_edges["B"]
    m.add_lane_change(A, B, source_interval=(35, 55), target_interval=(35, 45),
                      transfer_point=(2.0, 55.0),
                      transfer_source_mileage=55, transfer_target_mileage=35)
    assert m.check_lane_change(A, B, source_mileage=55, target_mileage=35).allowed
    assert not m.check_lane_change(A, B, source_mileage=54, target_mileage=34).allowed


def test_same_region_reversible_from_both_sides():
    """The same region can be expressed from either side and still match."""
    m, lane_edges = make_map({"A": (0.0, 0, 100), "B": (2.0, 20, 120)})
    A, B = lane_edges["A"], lane_edges["B"]
    # Register from B's own mileage: B [15,35] is A [35,55].
    m.add_lane_change(A, B, target_interval=(15, 35), source_interval=None)
    sources = m.lane_change_authorizations[0]
    assert sources.source_interval == (35.0, 55.0)
    # The reverse direction is not authorized; it is an opposite direction
    # candidate only if explicitly registered.
    assert not m.check_lane_change(B, A, source_mileage=25, target_mileage=45).allowed
    assert m.check_lane_change(B, A, source_mileage=25, target_mileage=45).reason == \
        REASON_NO_AUTHORIZATION


def test_opposite_direction_reported():
    m, lane_edges = make_map({"A": (0.0, 0, 100), "R": (0.0, 100, 0)})
    A, R = lane_edges["A"], lane_edges["R"]
    m.add_lane_change(A, R, source_interval=(35, 55), target_interval=(45, 65))
    decision = m.check_lane_change(A, R, source_mileage=45, target_mileage=45)
    assert not decision.allowed
    assert decision.reason == REASON_OPPOSITE_DIRECTION


def test_cross_level_requires_explicit_transfer():
    m, lane_edges = make_map({
        "A": (0.0, 0, 100),
        "B": (2.0, 20, 120),
    }, levels={"A": 0, "B": 1})
    A, B = lane_edges["A"], lane_edges["B"]
    m.add_lane_change(A, B, source_interval=(35, 55), target_interval=(15, 35))
    decision = m.check_lane_change(A, B, source_mileage=45, target_mileage=25)
    assert not decision.allowed
    assert decision.reason == REASON_MISSING_CROSS_LEVEL_TRANSFER
    assert decision.source_level == 0 and decision.target_level == 1

    m.add_level_transfer(A, B, point=(1.0, 45.0),
                         source_station=45.0, target_station=25.0,
                         level_from=0, level_to=1, tolerance=0.0)
    decision = m.check_lane_change(A, B, source_mileage=45, target_mileage=25)
    assert decision.allowed

    decision = m.check_lane_change(A, B, source_mileage=40, target_mileage=20)
    assert not decision.allowed
    assert decision.reason == REASON_TRANSFER_POINT_OUTSIDE


def test_map_version_and_snapshot_are_stable():
    m, lane_edges = make_map({"A": (0.0, 0, 100), "B": (2.0, 20, 120)})
    A, B = lane_edges["A"], lane_edges["B"]
    m.add_lane_change(A, B, source_interval=(35, 55), target_interval=(15, 35))
    version = m.map_version
    snapshot = m.lane_change_snapshot()
    assert snapshot["map_version"] == version
    assert len(snapshot["authorizations"]) == 1

    # Changing the map later does not alter the stored snapshot.
    m.add_lane_change(A, B, source_interval=(35, 45), target_interval=(15, 25))
    assert m.map_version > version
    exposed = m.lane_change_snapshot()
    assert exposed["map_version"] != version
    assert snapshot["authorizations"][0]["source_interval"] == (35.0, 55.0)

    # A fresh match takes the new version.
    mt = matcher(m, max_dist=None, max_dist_init=None)
    mt.match([(0.0, 45.0), (0.0, 50.0)])
    assert mt.lane_change_snapshot_data["map_version"] == m.map_version


def test_full_match_uses_projection_and_reports_interval():
    """An authorized change is only made at the projected positions."""
    m, lane_edges = make_map({
        "A": (0.0, 0, 100),
        "B": (0.6, 20, 120),
    })
    A, B = lane_edges["A"], lane_edges["B"]
    m.set_lane_level(A, 0)
    m.set_lane_level(B, 0)
    m.add_lane_change(A, B, source_interval=(35, 55), target_interval=(15, 35))

    path = [(0.0, 30.0), (0.0, 35.0), (0.0, 40.0), (0.6, 45.0),
            (0.6, 60.0), (0.6, 80.0)]
    mt = matcher(m, max_dist=None, max_dist_init=None)
    states, _ = mt.match(path)

    # At A30 the switch to B10 must not be in the best chain.
    decision = m.check_lane_change(A, B, source_projection=(0.0, 30.0),
                                   target_projection=(0.6, 10.0))
    assert not decision.allowed

    # The full match did make the change and reports the interval, the two
    # edges and the two projected points.
    used = mt.lane_change_report()
    assert len(used) >= 1
    record = used[0]
    assert record.source == A and record.target == B
    assert record.source_interval == (35.0, 55.0)
    assert record.target_interval == (15.0, 35.0)
    assert record.source_projection is not None
    assert record.target_projection is not None
    assert record.map_version == m.map_version


def test_matching_keeps_connected_a_to_c_and_does_not_commit_to_b_too_early():
    """A45 may go to B25, but B dead-ends before the final observation.

    The first observation is 0.1 m from B and 0.5 m from A.  The second
    observation can only be matched to C60, which is reachable through the
    independent A55 -> C50 opening.  The matcher must keep the candidate that
    connects end-to-end, not prune A because B was slightly closer first.
    """
    m, lane_edges = make_map({
        "A": (0.0, 0, 100),
        "B": (0.6, 20, 80),
        "C": (1.5, 5, 105),
    })
    A, B, C = lane_edges["A"], lane_edges["B"], lane_edges["C"]
    for edge in (A, B, C):
        m.set_lane_level(edge, 0)
    m.add_lane_change(A, B, source_interval=(44, 46), target_interval=(24, 26))
    m.add_lane_change(A, C, source_interval=(54, 56), target_interval=(49, 51))

    assert m.check_lane_change(A, B, source_mileage=45, target_mileage=25).allowed
    assert m.check_lane_change(A, C, source_mileage=55, target_mileage=50).allowed
    assert not m.check_lane_change(B, C, source_mileage=25, target_mileage=50).allowed
    assert m.check_lane_change(B, C, source_mileage=25, target_mileage=50).reason == \
        REASON_NO_AUTHORIZATION

    path = [(0.5, 45.0), (1.4, 65.0)]
    for width in (None, 1, 2):
        mt = matcher(m, max_dist=None, max_dist_init=None, max_lattice_width=width)
        states, _ = mt.match(path)
        assert states[-1] == C, (width, states)
        used = mt.lane_change_report()
        assert any(u.source == A and u.target == C for u in used), (width, used)


def test_first_observation_keeps_a_and_b_candidates():
    """At the first measurement both lane candidates remain in the lattice."""
    m, lane_edges = make_map({
        "A": (0.0, 0, 100),
        "B": (0.6, 20, 80),
        "C": (1.5, 5, 105),
    })
    A, B, C = lane_edges["A"], lane_edges["B"], lane_edges["C"]
    for edge in (A, B, C):
        m.set_lane_level(edge, 0)
    m.add_lane_change(A, B, source_interval=(44, 46), target_interval=(24, 26))
    m.add_lane_change(A, C, source_interval=(54, 56), target_interval=(49, 51))

    # First measurement is 0.1 m from B and 0.5 m from A.
    point = (0.5, 45.0)
    assert m.distance_point_to_segment(point, *[m.node_coordinates(n) for n in A])[0] == pytest.approx(0.5)
    assert m.distance_point_to_segment(point, *[m.node_coordinates(n) for n in B])[0] == pytest.approx(0.1)

    mt = matcher(m, max_dist=None, max_dist_init=None)
    mt.match([point, (1.4, 65.0)])
    first = {(x.edge_m.l1, x.edge_m.l2) for x in mt.lattice[0].values(0) if not x.stop}
    assert A in first
    assert B in first
    # The A candidate is kept for its later A -> C opening; B is kept because
    # it is the closest projection at this measurement.
    assert not mt.lattice[0].o[0][(A[0], A[1], 0, 0)].stop
    assert not mt.lattice[0].o[0][(B[0], B[1], 0, 0)].stop


def test_straight_lane_shared_node_turn_not_restricted():
    """The normal turn through a shared node is not a lane change."""
    graph = {
        "A1": ((0.0, 0.0), ["A2"]),
        "A2": ((0.0, 100.0), ["B1"]),
        "B1": ((0.0, 100.0), ["B2"]),
        "B2": ((0.0, 200.0), []),
    }
    m = InMemMap("lanes", graph=graph, use_latlon=False)
    A = ("A1", "A2")
    B = ("B1", "B2")
    # No authorization at all: the shared-node turn must still work.
    mt = matcher(m, max_dist=200, max_dist_init=200)
    states, _ = mt.match([(0.0, 50.0), (0.0, 150.0)])
    assert states[0] == A and states[-1] == B


def test_per_observation_candidates_keep_rejections():
    """Rejected candidates are retained per observation with a reason."""
    m, lane_edges = make_map({"A": (0.0, 0, 100), "B": (2.0, 20, 120)})
    A, B = lane_edges["A"], lane_edges["B"]
    m.add_lane_change(A, B, source_interval=(35, 55), target_interval=(15, 35))

    # Both observations project A30 and B10: the change A30 -> B10 is
    # geometrically nearby but lies outside the authorized opening.
    mt = matcher(m, max_dist=None, max_dist_init=None)
    mt.match([(0.0, 30.0), (0.0, 30.0)])
    decisions = mt.lane_change_candidates_at(1)
    assert decisions
    rejected = [d for d in decisions if not d.allowed]
    assert rejected
    for decision in rejected:
        assert decision.reason is not None
        assert decision.source_mileage == pytest.approx(30.0)
        assert decision.target_mileage == pytest.approx(10.0)


def test_old_report_still_uses_old_interval_after_map_update():
    """A stored report keeps its snapshot; a full rematch uses the new map."""
    m, lane_edges = make_map({"A": (0.0, 0, 100), "B": (3.0, 0, 100)})
    A, B = lane_edges["A"], lane_edges["B"]
    for edge in (A, B):
        m.set_lane_level(edge, 0)
    m.add_lane_change(A, B, source_interval=(35, 55), target_interval=(35, 55))

    path = [(0.1, 40.0), (2.9, 45.0), (2.9, 55.0), (2.9, 70.0)]
    mt = matcher(m, max_dist=None, max_dist_init=None)
    states, _ = mt.match(path)
    old_report = mt.lane_change_report()
    assert old_report, states
    old_interval = (old_report[0].source_interval, old_report[0].target_interval)
    old_version = old_report[0].map_version
    assert old_interval == ((35.0, 55.0), (35.0, 55.0))

    # Update the map's registration.  The stored report must not change.
    m.add_lane_change(A, B, source_interval=(40, 50), target_interval=(40, 50))
    assert m.map_version > old_version
    assert (old_report[0].source_interval, old_report[0].target_interval) == old_interval
    assert old_report[0].map_version == old_version

    # A new full recomputation uses the new snapshot.
    mt2 = matcher(m, max_dist=None, max_dist_init=None)
    mt2.match(path)
    assert mt2.lane_change_snapshot_data["map_version"] == m.map_version


def test_best_path_reports_interval_and_projections():
    """The report contains both projections of the observation that changed."""
    m, lane_edges = make_map({"A": (0.0, 0, 100), "B": (3.0, 0, 100)})
    A, B = lane_edges["A"], lane_edges["B"]
    for edge in (A, B):
        m.set_lane_level(edge, 0)
    m.add_lane_change(A, B, source_interval=(35, 55), target_interval=(35, 55))

    path = [(0.1, 40.0), (2.9, 45.0), (2.9, 55.0), (2.9, 70.0)]
    mt = matcher(m, max_dist=None, max_dist_init=None)
    states, _ = mt.match(path)
    used = mt.lane_change_report()
    assert len(used) == 1
    use = used[0]
    assert use.source == A and use.target == B
    assert use.source_interval == (35.0, 55.0)
    assert use.target_interval == (35.0, 55.0)
    assert use.source_projection is not None
    assert use.target_projection is not None
    assert use.source_mileage is not None and use.target_mileage is not None
    assert states[0] == A and states[1] == B



def test_expand_refuses_to_mix_map_versions():
    """A continued lattice may not be expanded after the map was updated."""
    m, lane_edges = make_map({"A": (0.0, 0, 100), "B": (0.6, 0, 100)})
    A, B = lane_edges["A"], lane_edges["B"]
    m.add_lane_change(A, B, source_interval=(35, 55), target_interval=(35, 55))

    mt = matcher(m, max_dist=None, max_dist_init=None)
    mt.match([(0.1, 40.0), (0.6, 45.0)])
    assert mt.lane_change_snapshot_data["map_version"] == m.map_version

    m.add_lane_change(A, B, source_interval=(40, 50), target_interval=(40, 50))
    with pytest.raises(Exception, match="changed"):
        mt.match([(0.1, 40.0), (0.6, 45.0), (0.6, 60.0)], expand=True)


def test_expand_after_map_change_recomputes_when_no_metadata():
    """Without lane-change metadata the incremental behavior is unchanged."""
    graph = {
        "A1": ((0.0, 0.0), ["A2"]),
        "A2": ((0.0, 100.0), ["B1"]),
        "B1": ((0.0, 100.0), ["B2"]),
        "B2": ((0.0, 200.0), []),
    }
    m = InMemMap("lanes", graph=graph, use_latlon=False)
    mt = matcher(m, max_dist=200, max_dist_init=200)
    mt.match([(0.0, 50.0)])
    mt.match([(0.0, 50.0), (0.0, 150.0)], expand=True)
    assert mt.path == [(0.0, 50.0), (0.0, 150.0)]


if __name__ == "__main__":
    logger.setLevel(logging.DEBUG)
    logger.addHandler(logging.StreamHandler())
    pytest.main([__file__, "-v"])

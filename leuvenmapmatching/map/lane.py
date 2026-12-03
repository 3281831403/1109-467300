# encoding: utf-8
"""
leuvenmapmatching.map.lane
~~~~~~~~~~~~~~~~~~~~~~~~~~

Directed mileage and explicitly authorized lane changes.

A lane change is only possible on the part of two directed edges for which an
authorization was registered.  The authorization stores the interval on both
edges using the directed mileage of each edge (the distance from the start
node of the directed edge).  Parallel lanes often use a different origin for
their mileage, so the two intervals are first converted to a common station
coordinate before their overlap is computed.

The registry deliberately does not infer a connection from proximity alone:

- a barrier is represented by an interval that does not cover that mileage,
- two edges at a different confirmed level are never connected without an
  explicit cross-level transfer point,
- an edge in the opposite direction is never a lane-change candidate,
- two intervals that only touch are not a traversable region, unless an
  explicit transfer point was registered at that station.

:author: Wannes Meert
:copyright: Copyright 2015-2022 DTAI, KU Leuven and Sirris.
:license: Apache License, Version 2.0, see LICENSE for details.
"""

from __future__ import print_function

import math

MYPY = False
if MYPY:
    from typing import Any, Dict, List, Optional, Sequence, Tuple

    EdgeType = Tuple[Any, Any]
    PointType = Tuple[float, float]


EPSILON = 1e-09
PARALLEL_ANGLE = math.pi / 180.0  # one degree, same convention as lines_parallel

# Reasons a lane change can be rejected.  They are stable strings so they can
# be reported and asserted on by callers.
REASON_NOT_A_LANE_CHANGE = "not_a_lane_change"
REASON_NO_AUTHORIZATION = "no_lane_change_authorization"
REASON_NOT_PARALLEL = "not_parallel"
REASON_OPPOSITE_DIRECTION = "opposite_direction"
REASON_MISSING_CROSS_LEVEL_TRANSFER = "missing_cross_level_transfer"
REASON_TRANSFER_POINT_OUTSIDE = "transfer_point_outside_interval"
REASON_INTERVALS_DISJOINT = "intervals_disjoint"
REASON_INTERVALS_TOUCH_ONLY = "intervals_touch_only"
REASON_SOURCE_OUTSIDE_INTERVAL = "source_outside_interval"
REASON_TARGET_OUTSIDE_INTERVAL = "target_outside_interval"
REASON_SOURCE_MILEAGE_REQUIRED = "source_mileage_required"
REASON_TARGET_MILEAGE_REQUIRED = "target_mileage_required"
REASON_PREVIOUS_LANE_CHANGE_NOT_CONNECTED = "previous_lane_change_not_connected"


def _as_edge(edge):
    """Normalize an edge specification to a tuple of two node labels."""
    if isinstance(edge, tuple) and len(edge) == 2:
        return edge
    return edge


def _interval_tuple(value):
    if value is None:
        return None
    if isinstance(value, dict):
        lo = value.get("start", value.get("from", value.get("lo")))
        hi = value.get("end", value.get("to", value.get("hi")))
        if lo is None or hi is None:
            raise ValueError(f"Interval needs a start and an end: {value}")
        return (float(lo), float(hi))
    if not isinstance(value, (tuple, list)) or len(value) != 2:
        raise ValueError(f"Interval must be a (start, end) pair: {value}")
    return (float(value[0]), float(value[1]))


def _point(value):
    if value is None:
        return None
    return tuple(value[:2])


class LaneChangeAuthorization(object):
    """An authorized lane-change interval between two directed edges."""

    __slots__ = ["source", "target",
                 "source_interval", "target_interval",
                 "transfer_point", "transfer_source_mileage", "transfer_target_mileage",
                 "source_level", "target_level", "note", "version"]

    def __init__(self, source, target,
                 source_interval=None, target_interval=None,
                 transfer_point=None, transfer_source_mileage=None, transfer_target_mileage=None,
                 source_level=None, target_level=None, note=None, version=0):
        self.source = _as_edge(source)
        self.target = _as_edge(target)
        self.source_interval = _interval_tuple(source_interval)
        self.target_interval = _interval_tuple(target_interval)
        self.transfer_point = _point(transfer_point)
        self.transfer_source_mileage = transfer_source_mileage
        self.transfer_target_mileage = transfer_target_mileage
        self.source_level = source_level
        self.target_level = target_level
        self.note = note
        self.version = version

    def __repr__(self):
        return (f"LaneChangeAuthorization({self.source!r} {self.source_interval} -> "
                f"{self.target!r} {self.target_interval}, v={self.version})")

    def to_dict(self):
        return {
            "source": self.source,
            "target": self.target,
            "source_interval": self.source_interval,
            "target_interval": self.target_interval,
            "transfer_point": self.transfer_point,
            "transfer_source_mileage": self.transfer_source_mileage,
            "transfer_target_mileage": self.transfer_target_mileage,
            "source_level": self.source_level,
            "target_level": self.target_level,
            "note": self.note,
            "version": self.version,
        }


class LaneChangeDecision(object):
    """Result of checking whether a projected point may change lanes."""

    __slots__ = ["allowed", "reason", "source", "target",
                 "source_mileage", "target_mileage",
                 "source_projection", "target_projection",
                 "authorization", "source_interval", "target_interval", "common_interval",
                 "source_level", "target_level", "direction_angle", "obs", "obs_ne",
                 "previous_lane_change"]

    def __init__(self, allowed, reason, source=None, target=None,
                 source_mileage=None, target_mileage=None,
                 source_projection=None, target_projection=None,
                 authorization=None, source_interval=None, target_interval=None,
                 common_interval=None, source_level=None, target_level=None,
                 direction_angle=None, obs=None, obs_ne=0, previous_lane_change=False):
        self.allowed = allowed
        self.reason = reason
        self.source = source
        self.target = target
        self.source_mileage = source_mileage
        self.target_mileage = target_mileage
        self.source_projection = _point(source_projection)
        self.target_projection = _point(target_projection)
        self.authorization = authorization
        self.source_interval = source_interval
        self.target_interval = target_interval
        self.common_interval = common_interval
        self.source_level = source_level
        self.target_level = target_level
        self.direction_angle = direction_angle
        self.obs = obs
        self.obs_ne = obs_ne
        self.previous_lane_change = previous_lane_change

    def __repr__(self):
        return (f"LaneChangeDecision(allowed={self.allowed}, reason={self.reason!r}, "
                f"{self.source}@{self.source_mileage} -> {self.target}@{self.target_mileage})")

    def to_dict(self):
        return {
            "allowed": self.allowed,
            "reason": self.reason,
            "source": self.source,
            "target": self.target,
            "source_mileage": self.source_mileage,
            "target_mileage": self.target_mileage,
            "source_projection": self.source_projection,
            "target_projection": self.target_projection,
            "source_interval": self.source_interval,
            "target_interval": self.target_interval,
            "common_interval": self.common_interval,
            "source_level": self.source_level,
            "target_level": self.target_level,
            "direction_angle": self.direction_angle,
            "obs": self.obs,
            "obs_ne": self.obs_ne,
            "previous_lane_change": self.previous_lane_change,
            "authorization": None if self.authorization is None else self.authorization.to_dict(),
        }


class LaneChangeUse(object):
    """A lane change that was actually used by the best matched path.

    The record keeps a snapshot of the authorization, so an old trajectory
    report can still be explained after the map has been updated.
    """

    __slots__ = ["source", "target", "source_mileage", "target_mileage",
                 "source_projection", "target_projection",
                 "source_interval", "target_interval", "common_interval",
                 "authorization", "map_version", "source_obs", "target_obs",
                 "source_level", "target_level"]

    def __init__(self, source, target, source_mileage, target_mileage,
                 source_projection, target_projection,
                 source_interval, target_interval, common_interval,
                 authorization=None, map_version=None,
                 source_obs=None, target_obs=None,
                 source_level=None, target_level=None):
        self.source = source
        self.target = target
        self.source_mileage = source_mileage
        self.target_mileage = target_mileage
        self.source_projection = _point(source_projection)
        self.target_projection = _point(target_projection)
        self.source_interval = source_interval
        self.target_interval = target_interval
        self.common_interval = common_interval
        self.authorization = authorization
        self.map_version = map_version
        self.source_obs = source_obs
        self.target_obs = target_obs
        self.source_level = source_level
        self.target_level = target_level

    def __repr__(self):
        return (f"LaneChangeUse({self.source}@{self.source_mileage} -> "
                f"{self.target}@{self.target_mileage}, {self.source_interval}->{self.target_interval})")

    def to_dict(self):
        return {
            "source": self.source,
            "target": self.target,
            "source_mileage": self.source_mileage,
            "target_mileage": self.target_mileage,
            "source_projection": self.source_projection,
            "target_projection": self.target_projection,
            "source_interval": self.source_interval,
            "target_interval": self.target_interval,
            "common_interval": self.common_interval,
            "source_level": self.source_level,
            "target_level": self.target_level,
            "source_obs": self.source_obs,
            "target_obs": self.target_obs,
            "map_version": self.map_version,
            "authorization": None if self.authorization is None else self.authorization.to_dict(),
        }


class LaneChangeRegistry(object):
    """Registry for directed mileage, levels, transfers and authorizations.

    This object is mixed into :class:`BaseMap`.  It only uses the map's
    ``node_coordinates`` and ``distance`` methods.
    """

    def __init__(self):
        self.lane_change_authorizations = []
        self.lane_levels = {}
        self.lane_station_origins = {}
        self.lane_lengths = {}
        self.level_transfers = []
        self.lane_edges = {}
        self.lane_change_history = []
        self.map_version = 0
        self.lane_transfer_tolerance = 0.0

    # -- directed mileage -------------------------------------------------

    def bump_map_version(self):
        self.map_version = int(self.map_version) + 1
        return self.map_version

    @property
    def version(self):
        return self.map_version

    def _edge_key(self, edge):
        edge = _as_edge(edge)
        if isinstance(edge, tuple):
            return edge
        if edge in self.lane_edges:
            return self.lane_edges[edge]
        return edge

    def set_edge_mileage(self, edge, origin=0.0, length=None, **kwargs):
        """Register the directed mileage origin (and optionally length).

        ``origin`` is the station coordinate of the start node of the directed
        edge.  Two lanes that measure their mileage from a different start
        node can thus still be compared on the same station axis.  When no
        explicit origin is given, the geometric alignment is used.
        """
        if "offset" in kwargs:
            origin = kwargs["offset"]
        if "start" in kwargs:
            origin = kwargs["start"]
        edge = self._edge_key(edge)
        self.lane_station_origins[edge] = float(origin)
        if length is not None:
            self.lane_lengths[edge] = float(length)
        self.bump_map_version()
        return self

    set_lane_origin = set_edge_mileage
    set_directed_mileage = set_edge_mileage
    add_edge_mileage = set_edge_mileage

    def edge_station_origin(self, edge):
        edge = self._edge_key(edge)
        return self.lane_station_origins.get(edge)

    def edge_length(self, edge):
        edge = self._edge_key(edge)
        if edge in self.lane_lengths:
            return self.lane_lengths[edge]
        p1 = self.node_coordinates(edge[0])
        p2 = self.node_coordinates(edge[1])
        return self.distance(p1, p2)

    def point_mileage(self, edge, point):
        """Directed mileage of a projected point on an edge.

        The mileage is the distance from the first node of the directed edge.
        The projection is allowed to lie just outside the edge so that the
        callers can distinguish a projection before/after the edge from an
        exact on-edge projection.  ``edge_length`` remains authoritative.
        """
        edge = self._edge_key(edge)
        if point is None:
            return None
        p1 = self.node_coordinates(edge[0])
        p2 = self.node_coordinates(edge[1])
        dx = p2[0] - p1[0]
        dy = p2[1] - p1[1]
        l2 = dx * dx + dy * dy
        if l2 == 0:
            return 0.0
        t = ((point[0] - p1[0]) * dx + (point[1] - p1[1]) * dy) / l2
        return t * self.distance(p1, p2)

    edge_mileage = point_mileage

    def _alignment(self, source, target):
        """Mileage on source of target's start, using directed geometry."""
        source = self._edge_key(source)
        target = self._edge_key(target)
        p1 = self.node_coordinates(source[0])
        p2 = self.node_coordinates(source[1])
        q1 = self.node_coordinates(target[0])
        dx = p2[0] - p1[0]
        dy = p2[1] - p1[1]
        l2 = dx * dx + dy * dy
        if l2 == 0:
            return 0.0
        t = ((q1[0] - p1[0]) * dx + (q1[1] - p1[1]) * dy) / l2
        return t * self.distance(p1, p2)

    def _station_origins(self, source, target):
        """Return station origins for source and target on a common axis.

        The station axis is the directed mileage of the source edge unless an
        explicit origin was registered.  ``align`` is the geometric mileage
        on the source edge of the target's start node.  It captures the case
        where the two lanes measure their mileage from longitudinally shifted
        start nodes (e.g. target kilometer 0 at source kilometer 20).

        When only one explicit origin is registered, the other one is
        positioned relative to it using the geometric alignment.  This keeps
        the conversion consistently reversible from both sides.
        """
        source = self._edge_key(source)
        target = self._edge_key(target)
        align = self._alignment(source, target)
        source_origin = self.lane_station_origins.get(source)
        target_origin = self.lane_station_origins.get(target)
        if source_origin is not None and target_origin is not None:
            return source_origin, target_origin
        if source_origin is not None:
            return source_origin, source_origin + align
        if target_origin is not None:
            return target_origin - align, target_origin
        return 0.0, align

    def _station_interval(self, interval, origin):
        return (origin + interval[0], origin + interval[1])

    def edge_orientation(self, edge):
        edge = self._edge_key(edge)
        p1 = self.node_coordinates(edge[0])
        p2 = self.node_coordinates(edge[1])
        dx = p2[0] - p1[0]
        dy = p2[1] - p1[1]
        length = math.sqrt(dx * dx + dy * dy)
        if length == 0:
            return (0.0, 0.0), 0.0
        return (dx / length, dy / length), length

    def direction_angle(self, source, target):
        source = self._edge_key(source)
        target = self._edge_key(target)
        v1, _ = self.edge_orientation(source)
        v2, _ = self.edge_orientation(target)
        dot = max(-1.0, min(1.0, v1[0] * v2[0] + v1[1] * v2[1]))
        return math.acos(dot)

    def direction_relation(self, source, target):
        angle = self.direction_angle(source, target)
        if angle <= PARALLEL_ANGLE:
            return "same_direction", angle
        if angle >= math.pi - PARALLEL_ANGLE:
            return "opposite_direction", angle
        return "not_parallel", angle

    # -- levels and explicit transfers ------------------------------------

    def set_lane_level(self, lane, level=None, edges=None, **kwargs):
        """Register a confirmed level for a lane (or for a list of edges).

        ``lane`` can be an directed edge tuple, a lane label that was
        registered with :meth:`add_lane` (or :meth:`set_lane_edges`), or a
        plain dictionary of lane -> level.
        """
        if level is None and isinstance(lane, dict):
            for key, value in lane.items():
                self.set_lane_level(key, value)
            return self
        if edges is None:
            edge = self._edge_key(lane)
            if isinstance(edge, tuple):
                self.lane_levels[edge] = level
                self.lane_levels[lane] = level
            else:
                self.lane_levels[lane] = level
        else:
            self.lane_edges[lane] = tuple(edges) if len(edges) == 2 and not isinstance(edges[0], tuple) else edges
            for edge in edges:
                self.lane_levels[self._edge_key(edge)] = level
                self.lane_levels[lane] = level
        self.bump_map_version()
        return self

    set_level = set_lane_level
    add_lane_level = set_lane_level
    register_lane_level = set_lane_level

    def set_lane_edges(self, lane, edges):
        self.lane_edges[lane] = edges
        self.bump_map_version()
        return self

    add_lane = set_lane_edges

    def lane_level(self, edge):
        """Confirmed level for an edge, or None if it was not registered."""
        edge = self._edge_key(edge)
        if isinstance(edge, tuple):
            if edge in self.lane_levels:
                return self.lane_levels[edge]
            return None
        return self.lane_levels.get(edge)

    def has_confirmed_same_level(self, source, target):
        source = self._edge_key(source)
        target = self._edge_key(target)
        source_level = self.lane_level(source)
        target_level = self.lane_level(target)
        if source_level is None and target_level is None:
            return True
        if source_level is None or target_level is None:
            return False
        return source_level == target_level

    def confirmed_level(self, edge):
        """Alias for :meth:`lane_level`."""
        return self.lane_level(edge)

    def add_level_transfer(self, source=None, target=None,
                           source_station=None, target_station=None, point=None,
                           source_mileage=None, target_mileage=None,
                           level_from=None, level_to=None, tolerance=None, **kwargs):
        """Register an explicit cross-level transfer point.

        The point is only usable at the registered station/mileage; it is not
        inferred from a two-dimensional projection.  ``tolerance`` defaults to
        ``lane_transfer_tolerance`` (which is zero unless configured).

        A transfer is a bridge, not an opening: even when it bridges a gap
        between two intervals that only touch, it is only valid exactly at the
        registered station unless a tolerance was explicitly configured.
        """
        if point is not None and source_station is None and target_station is None:
            source = self._edge_key(source) if source is not None else None
            target = self._edge_key(target) if target is not None else None
            source_station = self.point_mileage(source, point) if source is not None else None
            target_station = self.point_mileage(target, point) if target is not None else None
        if source is not None:
            source = self._edge_key(source)
        if target is not None:
            target = self._edge_key(target)
        if source_mileage is not None:
            source_station = source_mileage
        if target_mileage is not None:
            target_station = target_mileage
        transfer = {
            "source": _as_edge(source) if source is not None else None,
            "target": _as_edge(target) if target is not None else None,
            "source_station": source_station,
            "target_station": target_station,
            "point": _point(point),
            "level_from": level_from,
            "level_to": level_to,
            "tolerance": self.lane_transfer_tolerance if tolerance is None else float(tolerance),
            "version": self.map_version + 1,
        }
        self.level_transfers.append(transfer)
        self.bump_map_version()
        return transfer

    register_level_transfer = add_level_transfer
    add_cross_level_transfer = add_level_transfer
    register_cross_level_transfer = add_level_transfer

    def level_transfer(self, source, target):
        source = self._edge_key(source)
        target = self._edge_key(target)
        for transfer in reversed(self.level_transfers):
            if transfer["source"] == source and transfer["target"] == target:
                return transfer
        return None

    # -- authorizations ---------------------------------------------------

    def lane_change_history_snapshot(self, index=-1):
        """Return a previously remembered snapshot (most recent by default)."""
        history = getattr(self, "lane_change_history", [])
        if not history:
            return None
        return history[index]

    def add_lane_change(self, source, target,
                        source_interval=None, target_interval=None,
                        interval=None, common_interval=None,
                        transfer_point=None, transfer_source_mileage=None, transfer_target_mileage=None,
                        append=False, note=None, **kwargs):
        """Register an authorized lane-change interval.

        ``source_interval`` and ``target_interval`` are directed mileages on
        their own edge.  ``common_interval`` is expressed on the shared station
        axis and is converted to each side using the registered origins.  When
        only one of the two sides is given, the other side is derived from the
        alignment.  By default an existing authorization for the same directed
        pair is replaced; use ``append=True`` to keep several openings.
        """
        if source_interval is None:
            source_interval = kwargs.pop("source_range", kwargs.pop("src_interval", None))
        if target_interval is None:
            target_interval = kwargs.pop("target_range", kwargs.pop("dst_interval", None))
        source = self._edge_key(source)
        target = self._edge_key(target)
        if source_interval is None:
            source_interval = interval
        if target_interval is None:
            target_interval = interval
        if common_interval is not None:
            common_interval = _interval_tuple(common_interval)
            src_origin, tgt_origin = self._station_origins(source, target)
            if source_interval is None:
                source_interval = (common_interval[0] - src_origin,
                                   common_interval[1] - src_origin)
            if target_interval is None:
                target_interval = (common_interval[0] - tgt_origin,
                                   common_interval[1] - tgt_origin)
        if source_interval is None and target_interval is None:
            source_interval = (0.0, self.edge_length(source))
            target_interval = (0.0, self.edge_length(target))
        if source_interval is None:
            target_interval = _interval_tuple(target_interval)
            src_origin, tgt_origin = self._station_origins(source, target)
            common = (tgt_origin + target_interval[0], tgt_origin + target_interval[1])
            source_interval = (common[0] - src_origin, common[1] - src_origin)
        if target_interval is None:
            source_interval = _interval_tuple(source_interval)
            src_origin, tgt_origin = self._station_origins(source, target)
            common = (src_origin + source_interval[0], src_origin + source_interval[1])
            target_interval = (common[0] - tgt_origin, common[1] - tgt_origin)

        source_level = self.lane_level(source)
        target_level = self.lane_level(target)
        auth = LaneChangeAuthorization(
            source, target,
            source_interval=_interval_tuple(source_interval),
            target_interval=_interval_tuple(target_interval),
            transfer_point=transfer_point,
            transfer_source_mileage=transfer_source_mileage,
            transfer_target_mileage=transfer_target_mileage,
            source_level=source_level,
            target_level=target_level,
            note=note,
            version=self.map_version + 1,
        )
        if not append:
            self.lane_change_authorizations = [a for a in self.lane_change_authorizations
                                               if not (a.source == source and a.target == target)]
        self.lane_change_authorizations.append(auth)
        self.bump_map_version()
        return auth

    register_lane_change = add_lane_change
    register_lane_change_interval = add_lane_change
    add_lane_change_interval = add_lane_change
    add_lane_change_authorization = add_lane_change
    authorize_lane_change = add_lane_change
    add_lane_connection = add_lane_change
    connect_lanes = add_lane_change
    link_lanes = add_lane_change
    add_lane_link = add_lane_change
    set_lane_change = add_lane_change

    def update_lane_change(self, source, target, **kwargs):
        """Replace an authorization for a directed pair."""
        kwargs.setdefault("append", False)
        return self.add_lane_change(source, target, **kwargs)

    def clear_lane_changes(self):
        self.lane_change_authorizations = []
        self.level_transfers = []
        self.bump_map_version()

    def remember_lane_changes(self, snapshot=None):
        """Freeze a lane-change snapshot for later reporting.

        A trajectory is explained with the snapshot that was active when it
        was matched.  Updating the map afterwards does not modify that stored
        explanation; a new full recomputation takes a new snapshot.
        """
        if snapshot is None:
            snapshot = self.lane_change_snapshot()
        self.lane_change_history = getattr(self, "lane_change_history", [])
        self.lane_change_history.append(snapshot)
        return snapshot

    def lane_change_snapshot(self):
        map_version = self.map_version
        items = [a.to_dict() for a in self.lane_change_authorizations]
        return {"map_version": map_version,
                "authorizations": items,
                "levels": {k: v for k, v in self.lane_levels.items() if isinstance(k, tuple)},
                "transfers": list(self.level_transfers)}

    @property
    def lane_changes(self):
        """All registered authorizations (alias)."""
        return self.lane_change_authorizations

    @property
    def lane_change_intervals(self):
        """All registered authorizations (alias)."""
        return self.lane_change_authorizations

    @property
    def authorized_lane_changes(self):
        """All registered authorizations (alias)."""
        return self.lane_change_authorizations

    def has_lane_change_metadata(self):
        """Whether any explicit lane-change information was registered."""
        return bool(self.lane_change_authorizations or self.level_transfers or
                    self.lane_levels or self.lane_station_origins or
                    self.lane_lengths)

    def has_lane_change_intervals(self):
        """Whether explicit lane-change intervals were registered."""
        return bool(self.lane_change_authorizations)

    def register_lane(self, lane, edges=None, level=None, origin=None, length=None,
                      source_interval=None, target_interval=None, target=None, **kwargs):
        """Convenience method to register a lane and its metadata at once."""
        if edges is None and isinstance(lane, tuple):
            edges = [lane]
            lane_edge = lane
        else:
            lane_edge = self._edge_key(lane)
            if isinstance(edges, tuple) and len(edges) == 2 and not isinstance(edges[0], tuple):
                edges = [edges]
        if edges is not None:
            self.set_lane_edges(lane, edges)
        if level is not None:
            self.set_lane_level(lane if isinstance(lane_edge, tuple) else lane_edge, level)
        if isinstance(lane_edge, tuple) and origin is not None:
            self.set_edge_mileage(lane_edge, origin, length=length)
        if target is not None:
            self.add_lane_change(lane_edge, target,
                                 source_interval=source_interval,
                                 target_interval=target_interval, **kwargs)
        return self

    def load_lane_changes(self, authorizations=None, levels=None, transfers=None,
                          origins=None, lengths=None, lane_edges=None, **kwargs):
        """Bulk-load lane-change metadata.

        This accepts the same structures that are used by the store and by
        :meth:`serialize`, which makes it easy to attach a map's lane
        information when the map is built by an application.
        """
        if origins:
            for edge, origin in origins.items():
                self.set_edge_mileage(edge, origin)
        if lengths:
            for edge, length in lengths.items():
                self.set_edge_mileage(edge, self.lane_station_origins.get(edge, 0.0), length=length)
        if lane_edges:
            for lane, edges in lane_edges.items():
                self.set_lane_edges(lane, edges)
        if levels:
            if isinstance(levels, dict):
                for key, level in levels.items():
                    self.set_lane_level(key, level)
            else:
                for key, level in levels:
                    self.set_lane_level(key, level)
        if transfers:
            for transfer in transfers:
                if isinstance(transfer, dict):
                    self.add_level_transfer(**transfer)
                else:
                    self.add_level_transfer(*transfer)
        if authorizations:
            if isinstance(authorizations, dict):
                items = authorizations.items()
                for key, value in items:
                    if isinstance(value, dict):
                        self.add_lane_change(key[0], key[1], **value)
                    else:
                        self.add_lane_change(key[0], key[1], *value)
            else:
                for authorization in authorizations:
                    if isinstance(authorization, dict):
                        self.add_lane_change(**authorization)
                    else:
                        self.add_lane_change(*authorization)
        return self

    def lane_change_candidates(self, source):
        """All registered authorizations and transfers that start at an edge.

        These are candidates only; whether a candidate is usable at a
        projected point is decided by :meth:`check_lane_change`.
        """
        return self.lane_change_candidates_for(source)

    def lane_change_targets(self, source):
        source = self._edge_key(source)
        targets = set()
        for auth in self.lane_change_authorizations:
            if auth.source == source:
                targets.add(auth.target)
        for transfer in self.level_transfers:
            if transfer["source"] == source and transfer["target"] is not None:
                targets.add(transfer["target"])
        return targets

    def lane_change_candidates_for(self, source):
        """All authorizations and transfers that start at the given edge."""
        source = self._edge_key(source)
        result = [a for a in self.lane_change_authorizations if a.source == source]
        result.extend(t for t in self.level_transfers if t["source"] == source)
        return result

    def lane_change_source_edges(self):
        """All edges that are the source of at least one authorized change."""
        sources = set()
        for auth in self.lane_change_authorizations:
            sources.add(auth.source)
        for transfer in self.level_transfers:
            if transfer["source"] is not None:
                sources.add(transfer["source"])
        return sources

    def lane_change_edge_pairs(self):
        """All directed pairs that have a registered authorization/transfer."""
        pairs = set()
        for auth in self.lane_change_authorizations:
            pairs.add((auth.source, auth.target))
        for transfer in self.level_transfers:
            if transfer["source"] is not None and transfer["target"] is not None:
                pairs.add((transfer["source"], transfer["target"]))
        return pairs

    def lane_change_neighbors(self, source):
        """Targets of authorized lane changes as edge neighbor tuples.

        The map classes append these to ``edges_nbrto`` so that the matcher
        can consider the candidates at all.  Whether a candidate is actually
        usable is decided per projection by :meth:`check_lane_change`.
        """
        source = self._edge_key(source)
        result = []
        seen = set()
        for target in self.lane_change_targets(source):
            target = self._edge_key(target)
            if target in seen:
                continue
            seen.add(target)
            try:
                p1 = self.node_coordinates(target[0])
                p2 = self.node_coordinates(target[1])
            except KeyError:
                continue
            result.append((target[0], p1, target[1], p2))
        return result

    def _authorizations(self, source, target, include_reverse=False):
        source = self._edge_key(source)
        target = self._edge_key(target)
        result = [a for a in self.lane_change_authorizations
                  if a.source == source and a.target == target]
        if include_reverse:
            result.extend(a for a in self.lane_change_authorizations
                          if a.source == target and a.target == source)
        return result

    def check_lane_change(self, source, target, source_mileage=None, target_mileage=None,
                          source_projection=None, target_projection=None,
                          obs=None, obs_ne=0, previous_lane_change=False, **_kwargs):
        """Check whether a lane change is allowed at the projected positions.

        ``source_mileage``/``target_mileage`` are directed mileages on the
        respective edges.  If only projection points are given, the mileage
        is derived from them.  The result is a :class:`LaneChangeDecision`
        that always contains a reason when the change is rejected.

        A cross-level change always needs an explicit transfer point.  An
        edge in the opposite direction is never a candidate.  When the
        authorized intervals of the two edges only touch, the change is not
        possible either: touching is contact, not an opening.  The projections
        at which the change is made have to fall inside the shared, non-empty
        part of the two authorized intervals.
        """
        source = self._edge_key(source)
        target = self._edge_key(target)
        if source_mileage is None and source_projection is not None:
            source_mileage = self.point_mileage(source, source_projection)
        if target_mileage is None and target_projection is not None:
            target_mileage = self.point_mileage(target, target_projection)
        if source == target:
            return LaneChangeDecision(False, REASON_NOT_A_LANE_CHANGE,
                                      source=source, target=target,
                                      source_mileage=source_mileage, target_mileage=target_mileage,
                                      source_projection=source_projection,
                                      target_projection=target_projection,
                                      obs=obs, obs_ne=obs_ne,
                                      previous_lane_change=previous_lane_change)
        reverse = (source[1], source[0]) if isinstance(source, tuple) else None
        if target == reverse:
            return LaneChangeDecision(False, REASON_OPPOSITE_DIRECTION,
                                      source=source, target=target,
                                      source_mileage=source_mileage, target_mileage=target_mileage,
                                      source_projection=source_projection,
                                      target_projection=target_projection,
                                      source_level=self.lane_level(source),
                                      target_level=self.lane_level(target),
                                      direction_angle=math.pi, obs=obs, obs_ne=obs_ne,
                                      previous_lane_change=previous_lane_change)

        relation, angle = self.direction_relation(source, target)
        if relation == "opposite_direction":
            return LaneChangeDecision(False, REASON_OPPOSITE_DIRECTION,
                                      source=source, target=target,
                                      source_mileage=source_mileage,
                                      target_mileage=target_mileage,
                                      source_projection=source_projection,
                                      target_projection=target_projection,
                                      source_level=self.lane_level(source),
                                      target_level=self.lane_level(target),
                                      direction_angle=angle, obs=obs, obs_ne=obs_ne)
        if relation != "same_direction":
            return LaneChangeDecision(False, REASON_NOT_PARALLEL,
                                      source=source, target=target,
                                      source_mileage=source_mileage,
                                      target_mileage=target_mileage,
                                      source_projection=source_projection,
                                      target_projection=target_projection,
                                      source_level=self.lane_level(source),
                                      target_level=self.lane_level(target),
                                      direction_angle=angle, obs=obs, obs_ne=obs_ne)

        source_level = self.lane_level(source)
        target_level = self.lane_level(target)
        transfer = self.level_transfer(source, target)
        cross_level = (source_level is not None and target_level is not None and
                       source_level != target_level)
        if cross_level and transfer is None:
            # Two confirmed different levels are only connected through an
            # explicitly registered transfer point, never through the 2D
            # proximity that made the two edges parallel candidates.
            return LaneChangeDecision(False, REASON_MISSING_CROSS_LEVEL_TRANSFER,
                                      source=source, target=target,
                                      source_mileage=source_mileage,
                                      target_mileage=target_mileage,
                                      source_projection=source_projection,
                                      target_projection=target_projection,
                                      source_level=source_level, target_level=target_level,
                                      direction_angle=angle, obs=obs, obs_ne=obs_ne,
                                      previous_lane_change=previous_lane_change)

        authorizations = self._authorizations(source, target)

        # An explicit cross-level transfer point may authorize the change
        # even when no interval was registered.  It is only usable at the
        # registered point (within its tolerance).
        if cross_level and transfer is not None:
            tolerance = transfer.get("tolerance", 0.0)
            src_station = transfer.get("source_station")
            tgt_station = transfer.get("target_station")
            if src_station is None and transfer.get("point") is not None:
                src_station = self.point_mileage(source, transfer["point"])
            if tgt_station is None and transfer.get("point") is not None:
                tgt_station = self.point_mileage(target, transfer["point"])
            ok_source = source_mileage is not None and src_station is not None and \
                abs(source_mileage - src_station) <= tolerance + EPSILON
            ok_target = target_mileage is not None and tgt_station is not None and \
                abs(target_mileage - tgt_station) <= tolerance + EPSILON
            if ok_source and ok_target:
                intervals = (src_station, tgt_station)
                return LaneChangeDecision(True, None,
                                          source=source, target=target,
                                          source_mileage=source_mileage,
                                          target_mileage=target_mileage,
                                          source_projection=source_projection,
                                          target_projection=target_projection,
                                          authorization=None,
                                          source_interval=(src_station, src_station),
                                          target_interval=(tgt_station, tgt_station),
                                          common_interval=intervals,
                                          source_level=source_level,
                                          target_level=target_level,
                                          direction_angle=angle,
                                          obs=obs, obs_ne=obs_ne)
            return LaneChangeDecision(False, REASON_TRANSFER_POINT_OUTSIDE,
                                      source=source, target=target,
                                      source_mileage=source_mileage,
                                      target_mileage=target_mileage,
                                      source_projection=source_projection,
                                      target_projection=target_projection,
                                      source_level=source_level, target_level=target_level,
                                      direction_angle=angle, obs=obs, obs_ne=obs_ne)

        if not authorizations:
            return LaneChangeDecision(False, REASON_NO_AUTHORIZATION,
                                      source=source, target=target,
                                      source_mileage=source_mileage,
                                      target_mileage=target_mileage,
                                      source_projection=source_projection,
                                      target_projection=target_projection,
                                      source_level=source_level, target_level=target_level,
                                      direction_angle=angle, obs=obs, obs_ne=obs_ne)

        src_origin, tgt_origin = self._station_origins(source, target)
        reason = None
        for auth in authorizations:
            if source_mileage is None or target_mileage is None:
                reason = REASON_SOURCE_MILEAGE_REQUIRED if source_mileage is None \
                    else REASON_TARGET_MILEAGE_REQUIRED
                continue
            src_interval = self._station_interval(auth.source_interval, src_origin)
            tgt_interval = self._station_interval(auth.target_interval, tgt_origin)
            lo = max(src_interval[0], tgt_interval[0])
            hi = min(src_interval[1], tgt_interval[1])
            width = hi - lo
            if width < -EPSILON:
                reason = REASON_INTERVALS_DISJOINT
                continue
            if width <= EPSILON:
                # A single traversable station is only valid when both sides
                # describe exactly that station (two coincident point
                # intervals) or when an explicit transfer point was
                # registered there.  Two intervals that merely touch at an
                # endpoint are contact, not an opening, and may not be
                # bridged with any projection tolerance.
                pair_src = self._station_interval(auth.source_interval, src_origin)
                pair_tgt = self._station_interval(auth.target_interval, tgt_origin)
                point_interval = abs(pair_src[0] - pair_src[1]) <= EPSILON and \
                    abs(pair_tgt[0] - pair_tgt[1]) <= EPSILON and \
                    abs(pair_src[0] - pair_tgt[0]) <= EPSILON
                transfer_source = None
                transfer_target = None
                transfer_tolerance = 0.0
                if auth.transfer_point is not None:
                    transfer_point = auth.transfer_point
                    transfer_source = auth.transfer_source_mileage
                    transfer_target = auth.transfer_target_mileage
                    if transfer_source is None:
                        transfer_source = self.point_mileage(source, transfer_point)
                    if transfer_target is None:
                        transfer_target = self.point_mileage(target, transfer_point)
                elif transfer is not None:
                    transfer_source = transfer.get("source_station")
                    transfer_target = transfer.get("target_station")
                    transfer_tolerance = transfer.get("tolerance", 0.0)
                    if transfer_source is None and transfer.get("point") is not None:
                        transfer_source = self.point_mileage(source, transfer["point"])
                    if transfer_target is None and transfer.get("point") is not None:
                        transfer_target = self.point_mileage(target, transfer["point"])
                if point_interval:
                    lo = hi = pair_src[0]
                elif transfer_source is not None and transfer_target is not None:
                    if transfer_tolerance is None:
                        transfer_tolerance = 0.0
                    if abs(source_mileage - transfer_source) > transfer_tolerance + EPSILON:
                        reason = REASON_INTERVALS_TOUCH_ONLY
                        continue
                    if abs(target_mileage - transfer_target) > transfer_tolerance + EPSILON:
                        reason = REASON_INTERVALS_TOUCH_ONLY
                        continue
                    lo = hi = src_origin + transfer_source
                else:
                    reason = REASON_INTERVALS_TOUCH_ONLY
                    continue

            # A projection on the source lane may lie before the opening: the
            # vehicle can still drive forward to it.  It may not lie past the
            # opening.  The crossing station is therefore the opening start
            # when the source projection is earlier, else the source
            # projection itself.
            source_station = src_origin + source_mileage
            target_station = tgt_origin + target_mileage
            src_lo = src_origin + auth.source_interval[0]
            src_hi = src_origin + auth.source_interval[1]
            if source_station > src_hi + EPSILON:
                reason = REASON_SOURCE_OUTSIDE_INTERVAL
                continue
            crossing = max(source_station, lo)
            # After the change the trajectory continues forward on the target
            # lane, so the target projection must be at or after the crossing
            # station.  This is what distinguishes A45 -> B25 from A30 -> B10
            # when B's mileage zero is aligned with A's 20 (B10 is at station
            # 30, i.e. before the shared opening that starts at station 35).
            if target_station < crossing - EPSILON:
                reason = REASON_TARGET_OUTSIDE_INTERVAL
                continue
            return LaneChangeDecision(True, None,
                                      source=source, target=target,
                                      source_mileage=source_mileage,
                                      target_mileage=target_mileage,
                                      source_projection=source_projection,
                                      target_projection=target_projection,
                                      authorization=auth,
                                      source_interval=auth.source_interval,
                                      target_interval=auth.target_interval,
                                      common_interval=(lo, hi),
                                      source_level=source_level,
                                      target_level=target_level,
                                      direction_angle=angle,
                                      obs=obs, obs_ne=obs_ne)
        return LaneChangeDecision(False, self._unconnected_reason(reason, previous_lane_change),
                                  source=source, target=target,
                                  source_mileage=source_mileage,
                                  target_mileage=target_mileage,
                                  source_projection=source_projection,
                                  target_projection=target_projection,
                                  source_level=source_level, target_level=target_level,
                                  direction_angle=angle, obs=obs, obs_ne=obs_ne,
                                  previous_lane_change=previous_lane_change)

    @staticmethod
    def _unconnected_reason(reason, previous_lane_change):
        """Prefer the previous-lane-change explanation when nothing else applies.

        When the previous step already performed a lane change, a missing
        authorization for the next step means the earlier lateral move cannot
        be continued.  More specific level/direction/interval reasons are
        kept because they explain the actual obstruction.
        """
        if previous_lane_change and reason in (None, REASON_NO_AUTHORIZATION):
            return REASON_PREVIOUS_LANE_CHANGE_NOT_CONNECTED
        if reason is None:
            return REASON_NO_AUTHORIZATION
        return reason

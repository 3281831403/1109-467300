Lane changes
============

Parallel roads are visible in a two-dimensional projection even when they
cannot be crossed: a barrier may separate them along most of their length,
or they may lie on different levels.  This package therefore does not switch
to a parallel edge merely because the edge is nearby.  A lane change is only
possible on an explicitly authorized interval, at the actual projected
positions.

Directed mileage
----------------

Each edge has a directed mileage: the distance from the start node of the
directed edge ``(l1, l2)``.  Parallel lanes often use different start nodes
for their mileage (for instance ``B``'s kilometre 0 can lie at ``A``'s
kilometre 20).  When an interval is registered on one side it is converted to
a common station axis using the geometry before it is compared with the
other side, so the same physical opening can be expressed from both sides:

.. code-block:: python

    from leuvenmapmatching.map.inmem import InMemMap

    map_con = InMemMap("lanes", graph={
        1: ((0, 1), [2]),
        2: ((0, 101), []),
        3: ((2, 21), [4]),
        4: ((2, 121), []),
    }, use_latlon=False)

    A, B = (1, 2), (3, 4)
    # A is 100 m long and measures from station 0; B measures from station 20.
    map_con.set_edge_mileage(B, origin=20)
    # A [35, 55] can be entered at B [15, 35]; both are the same stretch.
    map_con.add_lane_change(A, B, source_interval=(35, 55),
                                   target_interval=(15, 35))

A registration with only ``source_interval`` or only ``target_interval``
derives the missing side using the alignment.  Passing a ``common_interval``
uses the same interval on both sides.

Intervals
---------

The authorized interval is an opening: the shared, non-empty part of the
interval on the source lane and the interval on the target lane.  Two
intervals that only touch are not an opening.  A tolerance may not be used
to bridge a gap that is caused by such contact; an explicitly registered
transfer point is required instead (see below).

.. code-block:: python

    # Only touching: contact is not a traversable region.
    map_con.add_lane_change(A, B, source_interval=(35, 55),
                                   target_interval=(35, 45))
    assert not map_con.check_lane_change(A, B, source_mileage=55,
                                         target_mileage=35).allowed

    # The same contact, now with an explicit transfer point at station 55.
    map_con.add_lane_change(A, B, source_interval=(35, 55),
                                   target_interval=(35, 45),
                                   transfer_point=(1, 55),
                                   transfer_source_mileage=55,
                                   transfer_target_mileage=35)

The source projection may lie before the opening: the vehicle can still drive
forward to it.  The target projection must be at or after the crossing
station, because the trajectory continues forward after the change.  A
projection that is behind the opening on the target lane is rejected.

Direction and level
-------------------

An edge in the opposite direction is never a lane-change candidate.  When a
lane has a confirmed level (``set_lane_level``) and the two levels differ,
the change is only possible at an explicit cross-level transfer point:

.. code-block:: python

    map_con.set_lane_level(A, 0)
    map_con.set_lane_level(B, 1)
    # Without a registered transfer: rejected (missing_cross_level_transfer).
    map_con.add_level_transfer(A, B, point=(1, 45),
                                      source_station=45,
                                      target_station=25,
                                      level_from=0, level_to=1)

The map does not infer a cross-level connection from the 2D projection when
no transfer point was registered.  Sharing a node between two edges is an
ordinary road-graph turn and is not limited by these registrations.

Candidates and matching
-----------------------

Registered targets are added to the neighbours that the matcher can consider,
but the matcher validates every candidate transition with
:meth:`check_lane_change` after the projection.  A rejected candidate is kept
in the per-observation decision log with a reason, so it can explain why a
lane was left out at a particular measurement.

When a limited ``max_lattice_width`` is used, the authorized source of a
lane change is protected from pruning.  Otherwise a slightly closer parallel
state could push it out of the lattice and make a later observation
unreachable.

Reporting
---------

After a match, :meth:`lane_change_report` returns the authorized intervals
that were actually used by the best path.  Each record contains the directed
edges, the authorized interval on both sides, the two projected observation
points and the map version.

.. code-block:: python

    states, last_idx = matcher.match(path)
    for use in matcher.lane_change_report():
        print(use.source, use.source_mileage, use.source_projection)
        print(use.target, use.target_mileage, use.target_projection)
        print(use.source_interval, "->", use.target_interval)

The matcher stores the lane-change snapshot that was active when the match
started.  Changing the map later does not alter a stored report.  A new
full recomputation takes a new snapshot and uses the new map version; this is
the intended way to re-explain the same observations after an updated
registration.  A continued lattice (``matcher.match(path, expand=True)``)
is refused when the map version changed, because it would mix two versions.
Only a full recomputation ``matcher.match(path)`` is valid then.

Rejected candidates can be inspected per observation
(``lane_change_candidates_at(obs, allowed=False)``); their ``reason`` is a
stable string such as ``opposite_direction``,
``missing_cross_level_transfer``, ``intervals_touch_only`` or
``source_outside_interval``.

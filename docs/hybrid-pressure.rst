Hybrid half-level pressure calibration
======================================

GRIB messages on a ``hybrid`` level (``typeOfLevel == "hybrid"``, GRIB2
surface type ``105``) only carry the integer half-level number ``h`` of the
hybrid sigma-pressure coordinate.  The physical pressure of that half-level is

.. math::

    P(h) = A(h) + B(h) \cdot P_s

where ``A(h)`` and ``B(h)`` are the hybrid coordinate coefficients confirmed
by the coefficient messages of the *same* ensemble member and forecast run,
and ``P_s`` is the surface pressure confirmed by that member's own surface
pressure message.  Two ensemble members can report the same ``h`` while their
``A``/``B`` tables and their ``P_s`` values differ, so equal level numbers in
the plain ``cfgrib`` array view (side by side along the ``number`` dimension)
do not imply equal physical pressure.

The :mod:`cfgrib.hybrid` module provides an archive-side calibration ledger
that keeps the member/run/level evidence, shard revision and ordering, and
reports structured evidence gaps instead of borrowing values across members,
runs or half-levels.

Quick start
-----------

.. code-block:: python

    from cfgrib.hybrid import HybridArchive

    archive = HybridArchive()
    archive.add_grib("members-rev1.grib2", shard_id="members", revision=1, order=1)
    archive.add_grib("ps-yi-rev2.grib2", shard_id="ps-delta", revision=2, order=2, kind="delta")

    reading = archive.query(member=2, level=5)
    print(reading.status, reading.pressure, reading.pressure_units)
    # ok 650.0 Pa  (乙: A=200, B=0.5, Ps=900 from the revision-2 delta)

    if not reading.valid:
        for gap in reading.gaps:
            print(gap.code, gap.message)

Every :class:`~cfgrib.hybrid.PressureReading` exposes the used half-level
(``level``), the original units of ``A``/``B``/``Ps`` (``a_units``,
``b_units``, ``ps_units``), the exact coefficient table identity
(``coefficient_table_id`` / ``coefficient_fingerprint``), the full evidence
locations (``coefficient_evidence`` and ``surface_evidence`` with file path,
message index and byte offset), and the contributing shard revisions and
orders (``shards``).  ``reading.to_dict()`` / ``reading.to_json()`` deliver the
whole validity ledger with the data.

Strict numeric access uses :meth:`HybridArchive.pressure`, which raises
:class:`~cfgrib.hybrid.EvidenceMissingError` carrying the structured gaps when
evidence is incomplete.

Shard revisions and ordering
----------------------------

Each ingested shard is described by a :class:`~cfgrib.hybrid.ShardRef` with
``revision`` (改版号) and ``order`` (先后 sequence).  Evidence is folded with
precedence ``(order, revision)``: a later delivery overrides earlier
confirmations for the same member/run/level/role while every winning evidence
keeps its own shard and message location.  ``archive.query(..., revision=1)``
restricts the resolution to one revision.  Revision metadata can also be
provided through a ``<grib>.shard.json`` sidecar with keys
``shard_id``, ``revision``, ``order``, ``kind`` and optional
``member_labels``.

Exact coefficient sharing
-------------------------

Coefficient state is shared only between tables whose fingerprint is identical
over the half-level labels and the exact decoded ``A``/``B`` values and units
(:class:`~cfgrib.hybrid.CoefficientTable`,
:class:`~cfgrib.hybrid.CalibrationRegistry`).  Members with exactly identical
coefficient tables share calibration state (``calibration_shared=True`` and
``shared_with``) but still evaluate with their own ``P_s`` and surface
location.  Values that differ even slightly, or units that differ, never share
state.

Evidence gaps
-------------

Missing or unresolvable evidence is reported as
:class:`~cfgrib.hybrid.EvidenceGap` items with codes such as
``missing_coefficient_A``, ``missing_coefficient_B``,
``missing_surface_pressure``, ``missing_level_label``, ``no_evidence_for_run``
and ``ambiguous_run``.  A coefficient component whose half-level label is
missing is reported with its message location and value but is never attached
to the queried level and never replaced by another half-level's coefficients.

GRIB role identification
------------------------

Role classification is driven by :class:`~cfgrib.hybrid.RoleProfile`.  The
default profile recognises:

* ``A``/``B`` coefficient components through name patterns
  (``hybrid_a``/``hybrid_b``, ``A coefficient``/``B coefficient``, ...) and
  the canonical raw GRIB2 parameter codes ``(discipline=0, category=3,
  number=240)`` for A and ``(0, 3, 241)`` for B;
* surface pressure through ``paramId=134`` / code ``(0, 3, 0)`` on the
  ``surface`` level.

Site encodings can be added with a custom profile.  Scanning reads headers for
every message but decodes only the small component messages; forecast fields
are never decoded and queries are in-memory lookups, so an unrelated member or
a whole day of runs never needs to be read.

cfgrib array-view integration
-----------------------------

The plain ``cfgrib.open_dataset(path)`` view is unchanged: equal hybrid level
numbers still line up along the ensemble ``number`` dimension with their
original masks.  :func:`~cfgrib.hybrid.pressure_dataarray` aligns the archive
pressures with that view:

.. code-block:: python

    import cfgrib
    from cfgrib.hybrid import HybridArchive, pressure_dataarray

    dataset = cfgrib.open_dataset("members-rev1.grib2", backend_kwargs={"indexpath": ""})
    archive = HybridArchive()
    archive.add_grib("members-rev1.grib2", revision=1, order=1)
    pressure, readings = pressure_dataarray(dataset, archive)
    print(pressure)  # DataArray dims: (number, hybrid)

Command line
------------

The ``cfgrib`` console script gains a ``hybrid-pressure`` query command:

.. code-block:: bash

    cfgrib hybrid-pressure members-rev1.grib2 --member 2 --level 5 --json
    cfgrib hybrid-pressure legacy.grib2 --member 1 --level 5 --strict

The ``--json`` flag prints the full evidence ledger; ``--strict`` exits with
code 2 when the evidence is incomplete.

The repository also ships ``tests/test_70_hybrid_pressure.py`` (pytest) and
``scripts/hybrid_scenario_demo.py``, which synthesise the two-member scenario,
the revision-2 Ps update and the legacy missing-label GRIB with ecCodes and
assert every requirement above.

API reference
-------------

.. automodule:: cfgrib.hybrid
    :members:
    :undoc-members:

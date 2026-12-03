Antimeridian surveys
====================

``pygbif.antimeridian`` handles study areas that cross the antimeridian.
Longitude ``180`` and ``-180`` are the same meridian: a ring step from
``179`` to ``-179`` is unwrapped to ``179 -> 181``, and edges are interpreted
along the continuous side.

The entry service accepted by GBIF search is intentionally narrow: a
hole-free ``POLYGON`` with at most five closed coordinates (the repeated last
coordinate counts), and the ring must not cross the antimeridian.  A survey
with holes is therefore decomposed into simple vertical-slab WKT patches.
Points are classified against the original survey after collection:

* outer boundary and interior points are final occurrences;
* points on a hole boundary, inside a hole, or outside the survey go to
  ``review``;
* several mutually exclusive actual coordinates for one numeric occurrence
  key are also only listed as ``review``.

Usage
-----

.. code-block:: python

    from pygbif.antimeridian import SurveyCollector

    survey = (
        "POLYGON((179 -10, 179 10, -179 10, -179 -10, 179 -10),"
        "(179.5 -5, -179.5 -5, -179.5 5, 179.5 5, 179.5 -5))"
    )

    collector = SurveyCollector(
        survey,
        page_size=2,
        candidate_keys=[4001, 4002],
        base_url="http://127.0.0.1:8080/v1/",  # optional local stand-in
    ).run()

    report = collector.report()

The report contains:

``query_wkt``
    the exact WKT sent for every shard;
``shards``
    status, next offset and every confirmed page per shard;
``occurrences``
    final records satisfying the boundary/hole rule;
``review``
    conflict, missing-center, hole, outside and failed-lookup cases;
``location_evidence``
    every place a numeric key was seen, including the shard, page and
    raw coordinates.

Resuming
--------

``run()`` records confirmed pages.  If one shard's page fails, its state is
``pending`` and every other shard continues.  ``resume()`` refetches only that
shard's unconfirmed page; confirmed pages are never requested again.  Use
``result_fingerprint(report)`` to verify that the resumed result, progress and
evidence match an uninterrupted run.

Command line
------------

.. code-block:: console

    python -m pygbif.antimeridian --wkt "$WKT" --out survey.json

The bundled tests in ``test/test-antimeridian.py`` run the collector against an
in-process GBIF stand-in, including a single-shard failure and a candidate-key
read failure.

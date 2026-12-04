Recompute reports with revisions and revocations
*************************************************

A statistics portal often receives the same statistical series in several deliveries.
An early release may carry a quarterly observation on a fiscal calendar; a later
release may revise only one month of that quarter; a still later release may revoke
the revision. The :mod:`sdmx.revision` module replays these deliveries and answers
pandas queries for the currently effective observations.

It enforces four rules:

1. Every observation is resolved to a true half-open date interval ``[start, end)``
   using the calendar of the release that carries it. A newer calendar never reaches
   back to reinterpret older observations.
2. A revision only changes the half-open ranges it explicitly declares.
3. For any one series, at most one active source covers any given point in time.
4. Queries are interval based: a long window returns one row per segment, never a daily
   table.

Calendars and releases
======================

Suppose the quarterly label ``2024-Q1`` follows an October-start fiscal year labelled by
its ending year, so it covers ``[2023-10-01, 2024-01-01)``:

.. ipython:: python

    import pandas as pd

    from sdmx.model.common import Key
    from sdmx.model.v21 import Observation
    from sdmx.revision import (
        ObservationCalendar,
        ObservationRelease,
        Replacement,
        RevisionLedger,
        read_observations,
    )

    fiscal = ObservationCalendar(id="FY-OCT", month_start=10, year_by_end=True)
    fiscal.interval("2024-Q1")

A separate series in the same delivery can keep natural calendar quarters through the
per-series ``series_calendars`` argument.

The first release carries the original quarterly observation. The release identifier,
the applicable structure version and the calendar all travel with the source:

.. ipython:: python

    def obs(indicator, time_period, value):
        return Observation(
            dimension=Key(INDICATOR=indicator, TIME_PERIOD=time_period), value=value
        )

    r1 = ObservationRelease(
        release_id="R1",
        structure_version="1.0",
        observations=[obs("FISCAL", "2024-Q1", 100.0)],
        calendar=fiscal,
        received_at="2024-02-01",
    )

A later monthly release is allowed to revise only the December part
``[2023-12-01, 2024-01-01)``. The replacement is declared explicitly, so it cannot
silently change October or November:

.. ipython:: python

    r2 = ObservationRelease(
        release_id="R2",
        structure_version="1.1",
        observations=[obs("FISCAL", "2023-12", 42.0)],
        calendar=ObservationCalendar(id="WORK-M", month_start=10),
        revision_of="R1",
        replaces=[
            Replacement(
                series_key={"INDICATOR": "FISCAL"},
                interval=pd.Interval(
                    pd.Timestamp("2023-12-01"),
                    pd.Timestamp("2024-01-01"),
                    closed="left",
                ),
                release_id="R1",
            )
        ],
        received_at="2024-02-10",
    )
    ledger = RevisionLedger([r1, r2])

Reading effective observations
==============================

:func:`.read_observations` returns, for one series and one half-open window, the
effective value, the original ``TIME_PERIOD`` label, the true effective half-open
boundaries (``valid_start``/``valid_end``), the unclipped boundaries of the original
observation (``obs_start``/``obs_end``), the release identifier, the structure version
and the identifier of any revision that was revoked.

Two reading modes answer the two interpretations of a report window:

.. ipython:: python

    read_observations(
        ledger, {"INDICATOR": "FISCAL"}, ("2023-10-01", "2024-01-01")
    )

With ``mode="intersect"`` (the default), a segment that merely touches a small
cross-year window is still returned, clipped to the window. The old quarter is never
discarded as a whole:

.. ipython:: python

    read_observations(
        ledger, {"INDICATOR": "FISCAL"}, ("2023-10-10", "2023-10-20")
    )

With ``mode="contained"``, only observations whose full coverage lies inside the window
are returned, unclipped:

.. ipython:: python

    read_observations(
        ledger,
        {"INDICATOR": "FISCAL"},
        ("2023-10-10", "2023-10-20"),
        mode="contained",
    )

Revocations and checked-out snapshots
=====================================

A further release may revoke the monthly revision. The old quarter then becomes
effective again over its full interval, and the revoked revision's identifier is
carried in ``revocation_of``:

.. ipython:: python

    r3 = ObservationRelease(
        release_id="R3",
        structure_version="1.2",
        observations=[],
        calendar=ObservationCalendar(id="WORK-M", month_start=10),
        revokes="R2",
        received_at="2024-02-20",
    )
    current = RevisionLedger([r1, r2, r3])
    read_observations(
        current, {"INDICATOR": "FISCAL"}, ("2023-10-01", "2024-01-01")
    )

The report already checked out at an earlier release remains re-queryable:

.. ipython:: python

    snapshot = current.checkout("R2")
    read_observations(
        snapshot, {"INDICATOR": "FISCAL"}, ("2023-10-01", "2024-01-01")
    )

Passing ``as_of`` replays only releases received by a given point in time, so the
latest calendar is never projected backwards.

Checking reports on small pages
===============================

:func:`.validate_report` checks that each date segment has a unique source (no
overlapping half-open intervals), that every key in the report is explained by the
expected keys, that no expected key is missing, and that values match apart from
rounding:

.. ipython:: python

    from sdmx.revision import validate_report

    report = read_observations(
        ledger, {"INDICATOR": "FISCAL"}, ("2023-10-01", "2024-01-01")
    )
    check = validate_report(
        report,
        {
            ("FISCAL", "2024-Q1"): 100.0,
            ("FISCAL", "2023-12"): 42.0 + 1e-12,
        },
    )
    check.ok

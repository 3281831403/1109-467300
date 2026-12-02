.. _grant-modules:

============
grant module
============

Reconcile grant reports against the ``funder`` entries of Crossref works.

A grant query is an institution plus an award number.  Crossref search filters
are record-level: a work can be returned because the award number appears in
another funder entry, or because the funder appears elsewhere on the record.
The reconciler therefore checks each ``funder`` entry separately and only
reports an entry when both the institution and the award number agree.

Institution directories hold the official funder DOI and any approved legacy
identifiers.  Rows keep the identifier and award number exactly as they were
seen in the Crossref record, plus the award number that was queried.

Saved works responses can be merged.  A response without a ``funder`` field
(for example, from a different ``select`` call) does not erase funder entries
already seen for the same DOI.

.. code-block:: python

    from habanero import Crossref, Institution

    directory = [
        Institution("机构甲", doi="10.13039/甲", legacy_ids=["10.13039/旧甲"]),
        Institution("机构乙", doi="10.13039/乙", legacy_ids=["10.13039/旧乙"]),
    ]

    report = Crossref().grant_report(
        grants=[("机构甲", "23"), ("机构乙", "9")],
        institutions=directory,
        select=["DOI", "funder"],
    )

    report.matches   # verified rows
    report.pending   # rows that cannot be verified yet

.. autoclass:: habanero.GrantReport
.. autoclass:: habanero.GrantQuery
.. autoclass:: habanero.Institution
.. autoclass:: habanero.Directory
.. autofunction:: habanero.reconcile_grants

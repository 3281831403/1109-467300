"""rainreplay — sealed-receipt correction replay for rainfall signing tables.

The package implements the workflow described in the GSB1109-PERSONAL-62766
task statement:

* a first issuance reads the complete incoming bundle (original rain pages plus
  the frozen original graph with pysheds D-infinity split proportions and
  per-edge minute travel times);
* a minute-stepped routing engine lets monitoring ports accept at most a capped
  total per minute, ordering arrivals by the original rain source duty order;
* every unit of water is recorded at the port where it is first accepted;
  unaccepted remainder keeps moving along the original outgoing edges;
* the first issuance is sealed together with an immutable receipt ledger
  (``receipts.jsonl``) that explains where water reached, when, and how much
  remains;
* later correction rounds read only correction pages and the previous sealed
  receipts (never the original rain pages again), rebuild the new table and
  report which source destinations and edge handovers changed.
"""

__version__ = "1.0.0"

SCHEMA_VERSION = "1.0"

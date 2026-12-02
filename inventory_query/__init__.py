"""V8 sparse-inventory query endpoint.

This package implements the collection/query side for sparse inventory ledgers
that are exchanged as V8-serialized ``JSArray`` values between two terminals.

The domain rules implemented here are:

* Array subscripts are physical shelf numbers (V8 zero-based indexes).
* A hole inside an increment means "this write did not touch the shelf".
* An explicit JavaScript ``undefined`` is a revocation.
* An explicit ``null`` means "inspected, no stock".
* An administrator whole-array length declaration truncates out-of-range
  shelves when shrinking; expanding again never restores removed shelves.
* Each increment is atomic: all of its cells share one position in the
  cross-terminal order, and writes to shelves disabled at that time do not hold.
"""

from __future__ import annotations

from inventory_query.core import (
    ABSENT_STATE,
    CellState,
    CellStatus,
    DecodedArray,
    Region,
    Span,
    cell_state_from_decoded,
    compressed_regions,
    decode_v8_array,
    jsonable_value,
    state_to_dict,
)
from inventory_query.ledger import (
    DisabledShelfWrite,
    Event,
    Manifest,
    OrderSimulation,
    Pin,
    enumerate_simulations,
    load_manifest,
)
from inventory_query.query import (
    IndexVerdict,
    RangeReport,
    Row,
    build_range_report,
    crosscheck_report,
)

__all__ = [
    "ABSENT_STATE",
    "CellState",
    "CellStatus",
    "DecodedArray",
    "DisabledShelfWrite",
    "Event",
    "IndexVerdict",
    "Manifest",
    "OrderSimulation",
    "Pin",
    "RangeReport",
    "Region",
    "Row",
    "Span",
    "build_range_report",
    "cell_state_from_decoded",
    "compressed_regions",
    "crosscheck_report",
    "decode_v8_array",
    "enumerate_simulations",
    "jsonable_value",
    "load_manifest",
    "state_to_dict",
]

__version__ = "1.0.0"

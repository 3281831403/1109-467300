"""Packaging quantity evidence for inbound X12 receiving.

This package adds a reconciliation layer on top of the raw X12 parser:

* :mod:`x12.inventory.packing` - approved carton specs and packaging versions.
* :mod:`x12.inventory.quantity` - quantities in pallets, boxes and loose pieces.
* :mod:`x12.inventory.evidence` - ticket, group aggregate and void evidence read
  from parsed X12 segments.
* :mod:`x12.inventory.switch` - signed packaging switch boundaries.
* :mod:`x12.inventory.reconcile` - local constraint solver that reports only
  substantiated values.

The raw parser is untouched: control numbers, segment positions and empty element
values stay exactly as they were read.
"""

from x12.inventory.evidence import (
    AggregateObservation,
    QuantityVoid,
    Source,
    Ticket,
    control_number,
    control_numbers,
    iter_segments,
    segment_source,
)
from x12.inventory.packing import (
    ApprovedPackaging,
    CartonSpec,
    PackagingKey,
    PackingVersion,
    coerce_spec,
)
from x12.inventory.quantity import Quantity
from x12.inventory.reconcile import (
    GroupAnswer,
    ReconciliationError,
    Reconciler,
    Resolution,
    Scenario,
    TicketAnswer,
)
from x12.inventory.segments import (
    AggregateRecord,
    Lodgement,
    quantity_from_segment,
    read_aggregate,
    read_tickets,
)
from x12.inventory.switch import PackagingSwitch

__all__ = [
    "AggregateObservation",
    "AggregateRecord",
    "ApprovedPackaging",
    "CartonSpec",
    "GroupAnswer",
    "Lodgement",
    "PackagingKey",
    "PackagingSwitch",
    "PackingVersion",
    "Quantity",
    "QuantityVoid",
    "ReconciliationError",
    "Reconciler",
    "Resolution",
    "Scenario",
    "Source",
    "Ticket",
    "TicketAnswer",
    "coerce_spec",
    "control_number",
    "control_numbers",
    "iter_segments",
    "quantity_from_segment",
    "read_aggregate",
    "read_tickets",
    "segment_source",
]

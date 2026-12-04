"""Read packaging evidence from parsed X12 loops.

This module only reads.  It never rewrites control numbers, never renumbers
segments and never turns an empty element into a value.

Recognized shapes:

* ``QTY*<qualifier>*<pallets>*<boxes>*<pieces>`` - three explicit packaging
  dimensions.  Zero values are kept as zero.
* ``QTY*<unit-code>*<count>`` - one dimension selected by the unit code.  Known
  codes: ``P``/``PL``/``PALLET`` for pallets, ``X``/``BX``/``BOX``/``CASE`` for
  boxes, ``PC``/``EA``/``PIECE`` for loose pieces.
* ``REF*PK*<version>`` - the ticket's packaging version.
* ``REF*<group qualifier>*<group>`` - the ticket's settlement group; the default
  qualifier is ``SET``.

Unrecognized ``QTY`` segments are skipped rather than guessed.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Sequence

from x12.inventory.evidence import (
    AggregateObservation,
    Source,
    Ticket,
    document_segments,
    segment_source,
)
from x12.inventory.quantity import Quantity
from x12.parser.loop import Loop
from x12.parser.segment import Segment

UNIT_CODES = {
    "P": "pallets",
    "PL": "pallets",
    "PALLET": "pallets",
    "X": "boxes",
    "BX": "boxes",
    "BOX": "boxes",
    "CASE": "boxes",
    "PC": "pieces",
    "EA": "pieces",
    "PIECE": "pieces",
}


def parse_amount(text: str) -> int | None:
    """Read a non-negative integer, or ``None`` when absent/not an integer."""

    if text is None or text == "":
        return None
    try:
        value = int(text)
    except (TypeError, ValueError):
        return None
    return value if value >= 0 else None


def quantity_from_segment(
    segment: Segment,
) -> tuple[Quantity, str] | None:
    """Read a packaging quantity from a ``QTY`` segment.

    Returns ``(quantity, shape)`` where ``shape`` is ``"triple"`` or ``"single"``.
    Returns ``None`` when the segment carries no usable packaging quantity.
    """

    if not segment.elements or segment.elements[0] != "QTY":
        return None

    elements = segment.elements
    if len(elements) >= 5:
        amounts = [parse_amount(text) for text in elements[2:5]]
        if all(amount is not None for amount in amounts):
            return (
                Quantity(int(amounts[0]), int(amounts[1]), int(amounts[2])),
                "triple",
            )

    if len(elements) < 3:
        return None
    dimension = UNIT_CODES.get(elements[1].upper())
    amount = parse_amount(elements[2])
    if dimension is None or amount is None:
        return None

    values = {"pallets": 0, "boxes": 0, "pieces": 0}
    values[dimension] = amount
    return Quantity(**values), "single"


@dataclass(frozen=True)
class Lodgement:
    """A ticket read straight from the parsed X12 tree."""

    ticket: Ticket
    quantity_source: Source
    version_source: Source | None = None
    group_source: Source | None = None

    def to_dict(self) -> dict:
        return {
            "ticket": self.ticket.to_dict(),
            "quantity_source": self.quantity_source.to_dict(),
            "version_source": (
                self.version_source.to_dict() if self.version_source else None
            ),
            "group_source": (
                self.group_source.to_dict() if self.group_source else None
            ),
        }


def _ref_value(
    loop: Loop, qualifiers: Sequence[str], segment_id: str = "REF"
) -> tuple[str, Source] | None:
    for holder, index, segment, document_index in document_segments(loop):
        elements = segment.elements
        if (
            elements
            and elements[0] == segment_id
            and len(elements) > 2
            and elements[1] in qualifiers
        ):
            return elements[2], segment_source(holder, index, segment, document_index)
    return None


def read_tickets(
    loop: Loop,
    *,
    ticket_id: str,
    factory: str,
    item: str,
    version: str = "",
    version_qualifiers: Sequence[str] = ("PK",),
    group: str | None = None,
    group_qualifiers: Sequence[str] = ("SET",),
    quantity_segment: str = "QTY",
) -> list[Lodgement]:
    """Read one ticket per usable ``QTY`` segment under ``loop``.

    ``ticket_id`` names only the first quantity segment when a loop carries
    several; later segments get ``<ticket_id>#2`` and so on so the source order
    stays visible.  Empty version or group text stays empty rather than being
    filled from a default.
    """

    lodgements: list[Lodgement] = []
    version_source: Source | None = None
    group_source: Source | None = None

    if version:
        resolved_version = version
    else:
        found = _ref_value(loop, version_qualifiers)
        resolved_version, version_source = found if found else ("", None)

    if group is not None:
        resolved_group = group
    else:
        found = _ref_value(loop, group_qualifiers)
        resolved_group, group_source = found if found else (None, None)

    for holder, index, segment, document_index in document_segments(loop):
        if not segment.elements or segment.elements[0] != quantity_segment:
            continue
        parsed = quantity_from_segment(segment)
        if parsed is None:
            continue
        quantity, _ = parsed
        ordinal = len(lodgements)
        identifier = ticket_id if ordinal == 0 else f"{ticket_id}#{ordinal + 1}"
        source = segment_source(holder, index, segment, document_index)
        lodgements.append(
            Lodgement(
                ticket=Ticket(
                    ticket_id=identifier,
                    factory=factory,
                    item=item,
                    version=resolved_version,
                    quantity=quantity,
                    group=resolved_group,
                    control_number=source.control_number,
                    source=source,
                ),
                quantity_source=source,
                version_source=version_source,
                group_source=group_source,
            )
        )
    return lodgements


def read_aggregate(
    loop: Loop,
    *,
    group: str,
    factory: str | None = None,
    item: str | None = None,
    segment_id: str = "QTY",
    qualifier: str = "SETTLE",
) -> "AggregateRecord | None":
    """Read a group aggregate from an explicit settlement segment.

    The aggregate must use its own qualifier (``SETTLE`` by default) and an exact
    three-element shape, so a per-ticket ``QTY*SET*<pallets>*<boxes>*<pieces>``
    quantity is never mistaken for a total.  It is a group fact and is never
    expanded into per-ticket counts.
    """

    for holder, index, segment, document_index in document_segments(loop):
        elements = segment.elements
        if (
            elements
            and elements[0] == segment_id
            and len(elements) == 3
            and elements[1] == qualifier
        ):
            pieces = parse_amount(elements[2])
            if pieces is None or pieces == 0:
                continue
            source = segment_source(holder, index, segment, document_index)
            return AggregateRecord(
                observation=AggregateObservation(
                    group=group,
                    pieces=pieces,
                    factory=factory,
                    item=item,
                    control_number=source.control_number,
                    source=source,
                    label="Settlement aggregate",
                ),
                source=source,
            )
    return None


@dataclass(frozen=True)
class AggregateRecord:
    """An aggregate observation together with its source segment."""

    observation: object
    source: Source

    def to_dict(self) -> dict:
        return {
            "observation": self.observation.to_dict(),
            "source": self.source.to_dict(),
        }

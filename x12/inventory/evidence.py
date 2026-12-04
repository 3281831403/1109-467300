"""Ticket evidence extracted from parsed X12 segments.

The original parser keeps every segment as raw element strings.  This module
reads only the fields it needs and leaves control numbers, segment positions and
empty element values untouched.

Evidence kinds are deliberately separate:

* :class:`Ticket` carries a per-ticket packaging quantity and, optionally, an
  independently signed per-ticket piece count.
* :class:`AggregateObservation` carries a settlement group's combined received
  pieces.  It constrains the group as a whole and is never copied onto
  individual tickets.
* :class:`QuantityVoid` cancels a separate per-ticket count signature.  It does
  not erase the ticket's packaging quantity or its group membership, so a value
  jointly implied by an aggregate can still be reported.

No rounding or "best effort" conversion happens here.  A packaging quantity
becomes a piece count only through an approved carton specification from
:mod:`x12.inventory.packing`.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Iterable

from x12.inventory.packing import PackagingKey
from x12.inventory.quantity import Quantity
from x12.parser.context import Context
from x12.parser.loop import Loop
from x12.parser.segment import Segment


@dataclass(frozen=True)
class Source:
    """Provenance of evidence, copied from the parsed X12 tree.

    ``segment_index`` is the zero-based position inside the holding loop.
    ``elements`` preserves the raw element list exactly, including empty strings.
    ``control_numbers`` keeps ``ISA13``/``GS06``/``ST02`` as read, with missing
    values left as empty strings.  ``loop_path`` names the enclosing loops from
    the root down.
    """

    segment_id: str = ""
    segment_index: int = 0
    document_index: int = -1
    control_number: str = ""
    elements: tuple[str, ...] = ()
    loop_path: tuple[str, ...] = ()
    control_numbers: tuple[tuple[str, str], ...] = ()

    def number(self, kind: str) -> str:
        """Return a control number by ``"isa"``, ``"gs"`` or ``"st"``."""

        return dict(self.control_numbers).get(kind, "")

    def segment_text(self, context: Context | None = None) -> str:
        """Rebuild the original segment line without normalizing elements."""

        context = context or Context("~", "*", ":")
        return (
            context.element_separator.join(self.elements)
            + context.segment_separator
        )

    def to_dict(self) -> dict:
        return {
            "segment_id": self.segment_id,
            "segment_index": self.segment_index,
            "document_index": self.document_index,
            "control_number": self.control_number,
            "elements": list(self.elements),
            "loop_path": list(self.loop_path),
            "control_numbers": dict(self.control_numbers),
        }


def loop_path(loop: Loop | None) -> tuple[str, ...]:
    """Names of the enclosing loops, root first."""

    names: list[str] = []
    node = loop
    while node is not None:
        names.append(node.schema.loop_name)
        node = node.parent
    return tuple(reversed(names))


def _local_segment(loop: Loop, name: str) -> Segment | None:
    for segment in loop.segments:
        if segment.elements and segment.elements[0] == name:
            return segment
    return None


def first_segment(loop: Loop | None, name: str) -> Segment | None:
    """Nearest segment with the given id, walking up the loop tree."""

    node = loop
    while node is not None:
        found = _local_segment(node, name)
        if found is not None:
            return found
        node = node.parent
    return None


def control_numbers(loop: Loop | None) -> dict[str, str]:
    """Read X12 control numbers from the parsed tree without rewriting them.

    ``ISA13`` is the interchange control number, ``GS06`` the group control
    number and ``ST02`` the transaction set control number.  Missing values are
    returned as empty strings, mirroring the parsed source.
    """

    numbers = {"isa": "", "gs": "", "st": ""}
    node = loop
    while node is not None:
        st = _local_segment(node, "ST")
        if st is not None and len(st.elements) > 2 and not numbers["st"]:
            numbers["st"] = st.elements[2]
        gs = _local_segment(node, "GS")
        if gs is not None and len(gs.elements) > 6 and not numbers["gs"]:
            numbers["gs"] = gs.elements[6]
        isa = _local_segment(node, "ISA")
        if isa is not None and len(isa.elements) > 13 and not numbers["isa"]:
            numbers["isa"] = isa.elements[13]
        node = node.parent
    return numbers


def control_number(loop: Loop | None) -> str:
    """Nearest non-empty control number, transaction set first."""

    numbers = control_numbers(loop)
    return numbers["st"] or numbers["gs"] or numbers["isa"]


def iter_segments(loop: Loop) -> Iterable[tuple[Loop, int, Segment]]:
    """Yield ``(holding_loop, index, segment)`` in source order."""

    for index, segment in enumerate(loop.segments):
        yield loop, index, segment
    for child in loop.loops:
        yield from iter_segments(child)


def document_segments(root: Loop) -> Iterable[tuple[Loop, int, Segment, int]]:
    """Yield segments with both local and document-wide positions.

    Local position ``index`` restarts inside each loop; ``document_index`` counts
    every segment in source order from zero.  Both are recorded so callers can
    report a stable position without renumbering the parsed tree.
    """

    position = 0
    pending: list[tuple[Loop, int, Segment, int]] = []

    def walk(node: Loop) -> None:
        nonlocal position
        for index, segment in enumerate(node.segments):
            pending.append((node, index, segment, position))
            position += 1
        for child in node.loops:
            walk(child)

    walk(root)
    yield from pending


def segment_source(
    holder: Loop, index: int, segment: Segment, document_index: int = -1
) -> Source:
    """Build a :class:`Source` for a segment without normalizing anything."""

    numbers = control_numbers(holder)
    return Source(
        segment_id=segment.elements[0] if segment.elements else "",
        segment_index=index,
        document_index=document_index,
        control_number=numbers["st"] or numbers["gs"] or numbers["isa"],
        elements=tuple(segment.elements),
        loop_path=loop_path(holder),
        control_numbers=tuple(numbers.items()),
    )


@dataclass(frozen=True)
class Ticket:
    """One ticket's packaging quantity, version and optional signed count.

    ``quantity`` is the packaging report (pallets, boxes and loose pieces).
    ``observed_pieces`` is an optional independently signed per-ticket actual
    count.  Leave it ``None`` when only a group aggregate exists: a group total is
    not a per-ticket observation.

    ``group`` links the ticket to an :class:`AggregateObservation`.  Tickets are
    co-versioned when they share ``(factory, item, version)``; that key selects
    one approved carton specification for all of them.
    """

    ticket_id: str
    factory: str
    item: str
    version: str
    quantity: Quantity
    group: str | None = None
    observed_pieces: int | None = None
    control_number: str = ""
    source: Source | None = None

    def __post_init__(self) -> None:
        for name in ("ticket_id", "factory", "item", "version"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value:
                raise ValueError(f"{name} is required")
        if not isinstance(self.quantity, Quantity):
            raise TypeError("quantity must be a Quantity")
        if self.observed_pieces is not None:
            if (
                isinstance(self.observed_pieces, bool)
                or not isinstance(self.observed_pieces, int)
                or self.observed_pieces < 0
            ):
                raise ValueError("observed_pieces must be a non-negative integer")
        if self.source is None:
            object.__setattr__(
                self,
                "source",
                Source(control_number=self.control_number),
            )

    @property
    def key(self) -> PackagingKey:
        """Packaging key ``(factory, item, version)``."""

        return (self.factory, self.item, self.version)

    def with_version(self, version: str) -> "Ticket":
        """Copy of this ticket under another packaging version."""

        return replace(self, version=version)

    def with_observed(self, pieces: int | None) -> "Ticket":
        """Copy of this ticket with a changed per-ticket observation."""

        return replace(self, observed_pieces=pieces)

    def to_dict(self) -> dict:
        return {
            "ticket_id": self.ticket_id,
            "factory": self.factory,
            "item": self.item,
            "version": self.version,
            "group": self.group,
            "quantity": self.quantity.to_dict(),
            "observed_pieces": self.observed_pieces,
            "control_number": self.control_number,
            "source": self.source.to_dict() if self.source else None,
        }


@dataclass(frozen=True)
class AggregateObservation:
    """A signed settlement of a group's combined received pieces.

    ``factory`` and ``item`` optionally restrict membership; when they are
    ``None`` the group spans every ticket carrying ``group``.  The aggregate is
    evidence for the total only, never for one ticket.
    """

    group: str
    pieces: int
    factory: str | None = None
    item: str | None = None
    control_number: str = ""
    source: Source | None = None
    label: str = ""
    signature: str = ""

    def __post_init__(self) -> None:
        if not self.group:
            raise ValueError("group is required")
        if isinstance(self.pieces, bool) or not isinstance(self.pieces, int):
            raise ValueError("pieces must be an integer")
        if self.pieces <= 0:
            raise ValueError("pieces must be a positive integer")

    def contains(self, ticket: Ticket) -> bool:
        """Does this aggregate constrain the given ticket?"""

        if ticket.group != self.group:
            return False
        if self.factory is not None and ticket.factory != self.factory:
            return False
        if self.item is not None and ticket.item != self.item:
            return False
        return True

    def to_dict(self) -> dict:
        return {
            "group": self.group,
            "pieces": self.pieces,
            "factory": self.factory,
            "item": self.item,
            "control_number": self.control_number,
            "source": self.source.to_dict() if self.source else None,
            "label": self.label,
            "signature": self.signature,
        }


@dataclass(frozen=True)
class QuantityVoid:
    """A signed cancellation of a per-ticket count signature.

    A void suppresses the ticket's ``observed_pieces`` only.  The ticket keeps
    its packaging quantity and still contributes to its group aggregate, so
    pieces jointly implied by that aggregate remain reportable.
    """

    ticket_id: str
    control_number: str = ""
    source: Source | None = None
    reason: str = ""
    signature: str = ""

    def __post_init__(self) -> None:
        if not self.ticket_id:
            raise ValueError("ticket_id is required")

    def to_dict(self) -> dict:
        return {
            "ticket_id": self.ticket_id,
            "control_number": self.control_number,
            "source": self.source.to_dict() if self.source else None,
            "reason": self.reason,
            "signature": self.signature,
        }

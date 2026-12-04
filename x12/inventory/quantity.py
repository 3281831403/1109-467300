"""Packaging quantities expressed in pallets, boxes and loose pieces."""

from __future__ import annotations

from dataclasses import dataclass

from x12.inventory.packing import CartonSpec


@dataclass(frozen=True)
class Quantity:
    """A packaging quantity.

    ``pallets`` and ``boxes`` count whole packaging units.  ``pieces`` holds
    loose pieces that do not fill a box.  A quantity alone is never an
    observation of received pieces; it becomes one only through an approved
    :class:`CartonSpec`.

    Missing dimensions stay at zero and are reported with zero, so an omitted
    value is distinguishable from a value that was read as zero only by the
    :class:`~x12.inventory.evidence.Source` element list it came from.
    """

    pallets: int = 0
    boxes: int = 0
    pieces: int = 0

    def __post_init__(self) -> None:
        for name in ("pallets", "boxes", "pieces"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"{name} must be a non-negative integer")

    @property
    def is_empty(self) -> bool:
        """True when no packaging unit or loose piece is reported."""

        return self.pallets == 0 and self.boxes == 0 and self.pieces == 0

    def as_pieces(self, spec: CartonSpec) -> int:
        """Convert to pieces under an approved carton specification."""

        if not isinstance(spec, CartonSpec):
            raise TypeError("spec must be a CartonSpec")
        return spec.pieces(self.pallets, self.boxes, self.pieces)

    def __add__(self, other: "Quantity") -> "Quantity":
        if not isinstance(other, Quantity):
            return NotImplemented
        return Quantity(
            self.pallets + other.pallets,
            self.boxes + other.boxes,
            self.pieces + other.pieces,
        )

    def to_dict(self) -> dict:
        """Serialize the quantity, keeping each dimension explicit."""

        return {
            "pallets": self.pallets,
            "boxes": self.boxes,
            "pieces": self.pieces,
            "text": str(self),
        }

    def __str__(self) -> str:
        parts = []
        if self.pallets:
            parts.append(f"{self.pallets} pallet")
        if self.boxes:
            parts.append(f"{self.boxes} box")
        if self.pieces:
            parts.append(f"{self.pieces} piece")
        return " + ".join(parts) if parts else "0"

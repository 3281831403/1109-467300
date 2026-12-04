"""Signed packaging switch boundaries.

A switch is accepted only at one approved arrival named by ``boundary_ticket``.
Tickets at or before the boundary are on the old version; tickets after it are
on the new version.

``boundary_inclusive`` decides which side the approved arrival itself belongs to:

* ``True`` - the arrival is still on the old version (switch happens after it).
* ``False`` - the arrival is already on the new version (switch happens before it).
* ``None`` - both placements are approved.  The reconciler then keeps both
  outcomes as separate replayable possibilities rather than choosing one.

The boundary position is counted only inside the same factory/item stream, so
unrelated tickets never shift the boundary.
"""

from __future__ import annotations

from dataclasses import dataclass

from x12.inventory.evidence import Source


@dataclass(frozen=True)
class PackagingSwitch:
    """A signed packaging version boundary."""

    factory: str
    item: str
    before_version: str
    after_version: str
    boundary_ticket: str
    boundary_inclusive: bool | None = True
    signature: str = ""
    control_number: str = ""
    source: Source | None = None

    def __post_init__(self) -> None:
        for name in (
            "factory",
            "item",
            "before_version",
            "after_version",
            "boundary_ticket",
        ):
            value = getattr(self, name)
            if not isinstance(value, str) or not value:
                raise ValueError(f"{name} is required")
        if self.before_version == self.after_version:
            raise ValueError("before_version and after_version must differ")
        if self.boundary_inclusive not in (True, False, None):
            raise ValueError("boundary_inclusive must be True, False or None")

    @property
    def key_prefix(self) -> tuple[str, str]:
        return (self.factory, self.item)

    @property
    def placements(self) -> tuple[bool, ...]:
        """Approved placements, each a ``boundary_inclusive`` value."""

        if self.boundary_inclusive is None:
            return (True, False)
        return (self.boundary_inclusive,)

    def version_at(
        self, position: int, boundary_position: int, boundary_inclusive: bool
    ) -> str:
        """Version at a zero-based position relative to the boundary position."""

        if position < boundary_position:
            return self.before_version
        if position == boundary_position:
            return (
                self.before_version if boundary_inclusive else self.after_version
            )
        return self.after_version

    def to_dict(self) -> dict:
        return {
            "factory": self.factory,
            "item": self.item,
            "before_version": self.before_version,
            "after_version": self.after_version,
            "boundary_ticket": self.boundary_ticket,
            "boundary_inclusive": self.boundary_inclusive,
            "signature": self.signature,
            "control_number": self.control_number,
            "source": self.source.to_dict() if self.source else None,
        }

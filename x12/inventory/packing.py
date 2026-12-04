"""Approved carton specifications and packaging versions.

The same ``(factory, item, packaging version)`` key selects the approved carton
specification.  A version may list several approved alternatives; reconciliation
keeps them as candidates until the evidence pins one down.  All tickets that
carry the same key share the chosen specification, which is what makes tickets
"co-versioned".
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Iterator, Sequence, Tuple

PackagingKey = Tuple[str, str, str]


def _positive_int(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{name} must be a positive integer")
    return value


@dataclass(frozen=True, order=True)
class CartonSpec:
    """An approved carton configuration.

    ``pieces_per_box`` and ``boxes_per_pallet`` are the two constrained
    dimensions.  A quantity only becomes a number of pieces when it is converted
    through an approved specification.
    """

    pieces_per_box: int
    boxes_per_pallet: int

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "pieces_per_box",
            _positive_int(self.pieces_per_box, "pieces_per_box"),
        )
        object.__setattr__(
            self,
            "boxes_per_pallet",
            _positive_int(self.boxes_per_pallet, "boxes_per_pallet"),
        )

    @classmethod
    def from_label(cls, label: str) -> "CartonSpec":
        """Build a specification from ``"pieces/box / boxes/pallet"`` text."""

        pieces, boxes = str(label).split("/", 1)
        return cls(int(pieces), int(boxes))

    @property
    def label(self) -> str:
        """Compact ``pieces/box / boxes/pallet`` label, e.g. ``"4/3"``."""

        return f"{self.pieces_per_box}/{self.boxes_per_pallet}"

    @property
    def pieces_per_pallet(self) -> int:
        """Pieces on a full pallet."""

        return self.pieces_per_box * self.boxes_per_pallet

    def pieces(self, pallets: int = 0, boxes: int = 0, loose: int = 0) -> int:
        """Convert a quantity expressed in pallets, boxes and loose pieces."""

        for name, value in (
            ("pallets", pallets),
            ("boxes", boxes),
            ("loose", loose),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"{name} must be a non-negative integer")

        return (
            pallets * self.boxes_per_pallet * self.pieces_per_box
            + boxes * self.pieces_per_box
            + loose
        )

    def to_dict(self) -> dict:
        """Serialize the specification."""

        return {
            "pieces_per_box": self.pieces_per_box,
            "boxes_per_pallet": self.boxes_per_pallet,
            "label": self.label,
            "pieces_per_pallet": self.pieces_per_pallet,
        }

    def __str__(self) -> str:
        return self.label


def coerce_spec(value: object) -> CartonSpec:
    """Accept a :class:`CartonSpec`, a ``(pieces, boxes)`` pair or a label."""

    if isinstance(value, CartonSpec):
        return value
    if isinstance(value, str):
        return CartonSpec.from_label(value)
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        if len(value) != 2:
            raise ValueError("a carton spec pair must contain two values")
        return CartonSpec(int(value[0]), int(value[1]))
    if isinstance(value, dict):
        if "pieces_per_box" in value and "boxes_per_pallet" in value:
            return CartonSpec(
                int(value["pieces_per_box"]), int(value["boxes_per_pallet"])
            )
        if "label" in value:
            return CartonSpec.from_label(str(value["label"]))
    raise TypeError(f"cannot interpret {value!r} as a carton spec")


@dataclass(frozen=True)
class PackingVersion:
    """One packaging version for a factory and item.

    ``specs`` holds the approved alternatives.  A single version can constrain
    more than one carton specification; the reconciliation step retains all of
    them until the evidence narrows the choice.
    """

    factory: str
    item: str
    version: str
    specs: Tuple[CartonSpec, ...]

    def __post_init__(self) -> None:
        for name in ("factory", "item", "version"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value:
                raise ValueError(f"{name} is required")
        object.__setattr__(
            self, "specs", tuple(coerce_spec(spec) for spec in self.specs)
        )
        if not self.specs:
            raise ValueError(f"packaging version {self.version!r} has no carton spec")

    @property
    def key(self) -> PackagingKey:
        """Registry key ``(factory, item, version)``."""

        return (self.factory, self.item, self.version)

    def to_dict(self) -> dict:
        """Serialize the version."""

        return {
            "factory": self.factory,
            "item": self.item,
            "version": self.version,
            "specs": [spec.to_dict() for spec in self.specs],
        }


class ApprovedPackaging:
    """Registry of approved carton specifications.

    The registry is keyed by ``(factory, item, packaging version)``.  Adding the
    same key again merges the approved alternatives instead of replacing them.
    """

    def __init__(self) -> None:
        self._versions: dict[PackagingKey, PackingVersion] = {}

    def add(self, version: PackingVersion) -> "ApprovedPackaging":
        """Add a packaging version, merging duplicate specifications."""

        if not isinstance(version, PackingVersion):
            raise TypeError("version must be a PackingVersion")

        existing = self._versions.get(version.key)
        if existing is None:
            self._versions[version.key] = version
            return self

        merged: list[CartonSpec] = list(existing.specs)
        for spec in version.specs:
            if spec not in merged:
                merged.append(spec)
        self._versions[version.key] = PackingVersion(
            version.factory, version.item, version.version, tuple(merged)
        )
        return self

    def approve(
        self,
        factory: str,
        item: str,
        version: str,
        *specs: object,
    ) -> "ApprovedPackaging":
        """Approve one or more carton specifications for a version."""

        return self.add(
            PackingVersion(factory, item, version, tuple(coerce_spec(s) for s in specs))
        )

    def specs(self, factory: str, item: str, version: str) -> Tuple[CartonSpec, ...]:
        """Return approved specifications, or an empty tuple for unknown keys."""

        found = self._versions.get((factory, item, version))
        return found.specs if found else ()

    def get(
        self, factory: str, item: str, version: str
    ) -> PackingVersion | None:
        """Return a packaging version or ``None``."""

        return self._versions.get((factory, item, version))

    def require(self, factory: str, item: str, version: str) -> Tuple[CartonSpec, ...]:
        """Return approved specifications or raise for an unknown version."""

        specs = self.specs(factory, item, version)
        if not specs:
            raise KeyError(
                f"no approved carton spec for {factory!r}/{item!r}/{version!r}"
            )
        return specs

    def versions(
        self, factory: str | None = None, item: str | None = None
    ) -> Iterator[PackingVersion]:
        """Iterate over registered versions, optionally filtered."""

        for version in self._versions.values():
            if factory is not None and version.factory != factory:
                continue
            if item is not None and version.item != item:
                continue
            yield version

    def keys(self) -> tuple[PackagingKey, ...]:
        """Registered keys in insertion order."""

        return tuple(self._versions.keys())

    def __contains__(self, key: object) -> bool:
        return key in self._versions

    def __len__(self) -> int:
        return len(self._versions)

    def __iter__(self) -> Iterator[PackingVersion]:
        return iter(self._versions.values())

    def extend(self, versions: Iterable[PackingVersion]) -> "ApprovedPackaging":
        """Add several packaging versions."""

        for version in versions:
            self.add(version)
        return self

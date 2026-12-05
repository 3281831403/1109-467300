#  Copyright (c) 2026, Manfred Moitzi
#  License: MIT License
"""Resolve installation numbers for nested block reference instances.

An installation number is not a DXF attribute which is inherited by the DXF
format. The rule belongs to the drawing collection and is resolved by this
module in three steps:

1. Use the ``UNIT`` attribute of the current INSERT if the attribute exists
   and contains text.
2. An existing but empty ``UNIT`` attribute clears the number. Do not look at
   ancestor INSERT entities or at the layer description.
3. If the current INSERT has no ``UNIT`` attribute, use the ``UNIT`` attribute
   of the nearest ancestor INSERT. An existing but empty attribute of an
   ancestor also clears the number.
4. If no INSERT along the instance path has a ``UNIT`` attribute, use the
   description of the effective layer.

The effective layer of an entity is its own layer. If this layer is ``"0"``,
the effective layer is inherited from the nearest ancestor INSERT with a
non-``"0"`` layer. The layer of a child block written on layer ``"0"`` is
therefore the layer where the child block is actually inserted.

The module never changes DXF attributes to store inherited text. A resolved
number is a query result only.

Instance identity is the instance path and not the geometry. Two INSERT
entities with equal geometry are two different instances. Use
:func:`iter_instances` to enumerate instances with their paths.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import TYPE_CHECKING, Iterable, Iterator, Optional, Sequence

from ezdxf.math import NULLVEC, Vec3, UVec

if TYPE_CHECKING:
    from ezdxf.document import Drawing
    from ezdxf.entities import Attrib, DXFEntity, Insert
    from ezdxf.layouts import BaseLayout

__all__ = [
    "NumberSource",
    "UnitResolution",
    "InstanceStep",
    "InstancePath",
    "Instance",
    "ancestors_of",
    "nearest_ancestor_of",
    "effective_layer",
    "instance_path",
    "insertion_point",
    "station_point",
    "resolve_unit",
    "resolve_installation_number",
    "resolve_number",
    "installation_number",
    "get_installation_number",
    "iter_instances",
    "iter_block_references",
]

UNIT_TAG = "UNIT"


class NumberSource(str, Enum):
    """Source of a resolved installation number.

    Attributes:
        CURRENT_ATTRIB: the ``UNIT`` attribute of the current INSERT
        ANCESTOR_ATTRIB: the ``UNIT`` attribute of an ancestor INSERT
        LAYER_DESCRIPTION: the description of the effective layer
        CLEARED: an existing but empty ``UNIT`` attribute cleared the number

    """

    ATTRIB = "attrib"
    ANCESTOR = "ancestor"
    LAYER = "layer"
    CLEARED = "cleared"

    # Descriptive aliases:
    CURRENT_ATTRIB = ATTRIB
    ANCESTOR_ATTRIB = ANCESTOR
    LAYER_DESCRIPTION = LAYER


@dataclass(frozen=True)
class UnitResolution:
    """Result of the installation number query.

    Attributes:
        value: resolved number as string, empty if the number was cleared or
            no number exists
        source: source of the number, see :class:`NumberSource`
        layer: effective layer of the queried INSERT
        attrib: the ``UNIT`` ATTRIB entity which supplied the number, or
            ``None`` for a layer description
        insert: the INSERT entity which supplied the number; for a layer
            description this is the queried INSERT
    """

    value: str
    source: NumberSource
    layer: str
    attrib: Optional["Attrib"] = None
    insert: Optional["Insert"] = None

    @property
    def number(self) -> str:
        """Alias of :attr:`value`."""
        return self.value

    @property
    def unit_attrib(self) -> Optional["Attrib"]:
        """Alias of :attr:`attrib`."""
        return self.attrib

    @property
    def source_insert(self) -> Optional["Insert"]:
        """Alias of :attr:`insert`."""
        return self.insert

    @property
    def is_cleared(self) -> bool:
        """Returns ``True`` if an empty ``UNIT`` attribute cleared the number."""
        return self.source is NumberSource.CLEARED

    @property
    def is_from_attrib(self) -> bool:
        """Returns ``True`` if an INSERT attribute supplied the number."""
        return self.source in (
            NumberSource.CURRENT_ATTRIB,
            NumberSource.ANCESTOR_ATTRIB,
        )

    @property
    def is_from_layer_description(self) -> bool:
        """Returns ``True`` if the layer description supplied the number."""
        return self.source is NumberSource.LAYER_DESCRIPTION


@dataclass(frozen=True)
class InstanceStep:
    """One INSERT entity of an instance path.

    Attributes:
        block_name: name of the referenced block
        handle: DXF handle of the bound INSERT, or the handle of the original
            block definition entity for virtual INSERT entities
        cell: location of a MINSERT grid cell, ``None`` for simple instances
    """

    block_name: str
    handle: Optional[str] = None
    cell: Optional[tuple[float, float, float]] = None


@dataclass(frozen=True)
class InstancePath:
    """Instance path from the root layout to the target INSERT."""

    steps: tuple[InstanceStep, ...]

    @property
    def block_names(self) -> tuple[str, ...]:
        """Block names from root to target."""
        return tuple(step.block_name for step in self.steps)

    @property
    def handles(self) -> tuple[Optional[str], ...]:
        """Handles from root to target."""
        return tuple(step.handle for step in self.steps)

    @property
    def key(self) -> tuple[InstanceStep, ...]:
        """Hashable identity of the instance path.

        Two equal keys describe the same instance. Geometry is not part of the
        identity.
        """
        return self.steps

    def __len__(self) -> int:
        return len(self.steps)

    def __str__(self) -> str:
        def step_str(step: InstanceStep) -> str:
            text = step.block_name
            if step.handle:
                text += f"#{step.handle}"
            if step.cell is not None:
                text += "@({:.6g},{:.6g},{:.6g})".format(*step.cell)
            return text

        return "/".join(step_str(step) for step in self.steps)


@dataclass(frozen=True)
class Instance:
    """A block reference instance with path, location and resolved number.

    Attributes:
        insert: the INSERT entity of this instance; virtual entities are
            yielded when the parent block reference is expanded
        path: instance path from the root layout
        location: actual station point in WCS
        unit: resolved installation number
        ancestors: ancestor INSERT entities, root first
        layers: effective layer per instance path step, root first
    """

    insert: "Insert"
    path: InstancePath
    location: Vec3
    unit: UnitResolution
    ancestors: tuple["Insert", ...] = field(default_factory=tuple)
    layers: tuple[str, ...] = field(default_factory=tuple)

    @property
    def number(self) -> str:
        """Alias of :attr:`unit`.value."""
        return self.unit.value

    @property
    def unit_number(self) -> str:
        """Alias of :attr:`unit`.value."""
        return self.unit.value

    @property
    def station(self) -> Vec3:
        """Alias of :attr:`location`."""
        return self.location

    @property
    def coordinates(self) -> tuple[float, float, float]:
        """Actual station point as ``(x, y, z)`` tuple in WCS."""
        return tuple(self.location)

    @property
    def source(self) -> NumberSource:
        """Alias of :attr:`unit`.source."""
        return self.unit.source

    @property
    def block_name(self) -> str:
        """Name of the referenced block."""
        return self.insert.dxf.name

    @property
    def layer(self) -> str:
        """Effective layer of this instance."""
        return self.unit.layer

    @property
    def effective_layers(self) -> tuple[str, ...]:
        """Effective layer per instance path step, root first."""
        return self.layers


def ancestors_of(insert: "Insert") -> list["Insert"]:
    """Returns ancestor INSERT entities of a virtual INSERT, root first.

    The ancestors are the INSERT entities along the source block reference
    chain of :meth:`Insert.virtual_entities`. The chain does not include the
    queried INSERT itself.

    The function follows the :attr:`~ezdxf.entities.DXFEntity.source_block_reference`
    chain. A bound nested INSERT inside a block definition has no automatic
    parent, because the same block definition can be referenced by many
    instances. Pass the ancestors explicitly to the query functions for such
    entities.
    """
    from ezdxf.entities import Insert

    ancestors: list[Insert] = []
    source = insert.source_block_reference
    while isinstance(source, Insert):
        if source in ancestors:
            break
        ancestors.append(source)
        source = source.source_block_reference
    ancestors.reverse()
    return ancestors


def nearest_ancestor_of(insert: "Insert") -> Optional["Insert"]:
    """Returns the nearest ancestor INSERT of a virtual INSERT or ``None``."""
    ancestors = ancestors_of(insert)
    return ancestors[-1] if ancestors else None


def _normalize_ancestors(
    insert: "DXFEntity", ancestors: Optional[Iterable["Insert"]]
) -> list["Insert"]:
    from ezdxf.entities import Insert

    if ancestors is not None:
        return list(ancestors)
    if isinstance(insert, Insert):
        return ancestors_of(insert)
    blockref = insert.source_block_reference
    if isinstance(blockref, Insert):
        return ancestors_of(blockref) + [blockref]
    return []


def _layer_of(entity: "DXFEntity") -> str:
    layer = entity.dxf.get("layer", "0")
    return layer if layer else "0"


def effective_layer(
    entity: "DXFEntity",
    ancestors: Optional[Iterable["Insert"]] = None,
) -> str:
    """Returns the effective layer of `entity`.

    If the layer of `entity` is ``"0"``, the effective layer is inherited from
    the nearest ancestor INSERT with a non-``"0"`` layer. The function walks
    the source block reference chain if `ancestors` is ``None``.
    """
    from ezdxf.entities import Insert

    if not isinstance(entity, Insert) and entity.source_block_reference is not None:
        entity = entity.source_block_reference
    layer = _layer_of(entity)
    if layer != "0":
        return layer
    for ancestor in reversed(_normalize_ancestors(entity, ancestors)):
        ancestor_layer = _layer_of(ancestor)
        if ancestor_layer != "0":
            return ancestor_layer
    return "0"


def _layer_description(doc: Optional["Drawing"], layer_name: str) -> str:
    if doc is None:
        return ""
    try:
        layer = doc.layers.get(layer_name)
    except (KeyError, ValueError):
        return ""
    try:
        return layer.description
    except AttributeError:
        return ""


def _find_unit_attrib(insert: "Insert", tag: str) -> Optional["Attrib"]:
    try:
        attribs = insert.attribs
    except AttributeError:
        return None
    for attrib in attribs:
        if attrib.dxf.get("tag", "") == tag:
            return attrib
    return None


def resolve_unit(
    insert: "Insert",
    ancestors: Optional[Iterable["Insert"]] = None,
    tag: str = UNIT_TAG,
) -> UnitResolution:
    """Resolve the installation number of the INSERT `insert`.

    Any DXF entity created by a block reference is accepted as well. In that
    case the function resolves the number of the source INSERT entity.

    Args:
        insert: the INSERT instance or a virtual entity of a block reference
        ancestors: ancestor INSERT entities, root first; ``None`` uses the
            automatic source block reference chain of a virtual INSERT
        tag: attribute tag of the installation number

    Returns:
        :class:`UnitResolution` with value, source and effective layer
    """
    from ezdxf.entities import Insert

    insert = _as_insert(insert)
    ancestor_list = _normalize_ancestors(insert, ancestors)
    layer = effective_layer(insert, ancestor_list)

    attrib = _find_unit_attrib(insert, tag)
    if attrib is not None:
        value = attrib.dxf.get("text", "") or ""
        if value and not value.isspace():
            return UnitResolution(
                value, NumberSource.CURRENT_ATTRIB, layer, attrib, insert
            )
        return UnitResolution("", NumberSource.CLEARED, layer, attrib, insert)

    for ancestor in reversed(ancestor_list):
        attrib = _find_unit_attrib(ancestor, tag)
        if attrib is None:
            continue
        value = attrib.dxf.get("text", "") or ""
        if value and not value.isspace():
            return UnitResolution(
                value, NumberSource.ANCESTOR_ATTRIB, layer, attrib, ancestor
            )
        return UnitResolution("", NumberSource.CLEARED, layer, attrib, ancestor)

    return UnitResolution(
        _layer_description(insert.doc, layer),
        NumberSource.LAYER_DESCRIPTION,
        layer,
        None,
        insert,
    )


def _as_insert(entity: "DXFEntity") -> "Insert":
    """Returns the INSERT entity itself or its source block reference."""
    from ezdxf.entities import Insert

    if isinstance(entity, Insert):
        return entity
    blockref = entity.source_block_reference
    if isinstance(blockref, Insert):
        return blockref
    raise TypeError("expected an INSERT entity or a virtual block reference entity")


def resolve_installation_number(
    insert: "Insert",
    ancestors: Optional[Iterable["Insert"]] = None,
    tag: str = UNIT_TAG,
) -> UnitResolution:
    """Alias of :func:`resolve_unit`."""
    return resolve_unit(insert, ancestors, tag)


def installation_number(
    insert: "Insert",
    ancestors: Optional[Iterable["Insert"]] = None,
    tag: str = UNIT_TAG,
) -> str:
    """Returns the resolved installation number as string.

    This is a shortcut for ``resolve_unit(...).value``.
    """
    return resolve_unit(insert, ancestors, tag).value


resolve_number = resolve_unit
get_installation_number = installation_number


def _origin_insert(insert: "Insert") -> Optional["Insert"]:
    from ezdxf.entities import Insert

    if insert.dxf.get("handle") is not None:
        return None
    origin = insert.origin_of_copy
    return origin if isinstance(origin, Insert) else None


def _cell_token(insert: "Insert") -> Optional[tuple[float, float, float]]:
    """Returns a stable token for a virtual MINSERT grid cell."""
    origin = _origin_insert(insert)
    if (origin is not None and origin.mcount > 1) or insert.mcount > 1:
        point = insert.dxf.get("insert", NULLVEC)
        return (
            round(float(point.x), 9),
            round(float(point.y), 9),
            round(float(point.z), 9),
        )
    return None


def _instance_step(insert: "Insert") -> InstanceStep:
    handle = insert.dxf.get("handle")
    cell: Optional[tuple[float, float, float]] = None
    if handle is None:
        origin = _origin_insert(insert)
        if origin is not None:
            handle = origin.dxf.get("handle")
            cell = _cell_token(insert)
        elif insert.source_block_reference is not None:
            cell = _cell_token(insert)
    return InstanceStep(insert.dxf.get("name", ""), handle, cell)


def instance_path(
    insert: "Insert", ancestors: Optional[Iterable["Insert"]] = None
) -> InstancePath:
    """Returns the instance path from the root layout to `insert`.

    Any DXF entity created by a block reference is accepted as well. In that
    case the path ends at the source INSERT entity.

    The path identity uses DXF handles and MINSERT cell locations, not the
    geometry.
    """
    insert = _as_insert(insert)
    ancestor_list = _normalize_ancestors(insert, ancestors)
    return InstancePath(
        tuple(_instance_step(node) for node in ancestor_list)
        + (_instance_step(insert),)
    )


def insertion_point(
    insert: "Insert",
    ancestors: Optional[Iterable["Insert"]] = None,
    *,
    in_wcs: Optional[bool] = None,
) -> Vec3:
    """Returns the actual station point of `insert` in WCS.

    Alias of :func:`station_point`.

    Args:
        insert: INSERT entity or a virtual entity of a block reference
        ancestors: ancestor INSERT entities, root first
        in_wcs: set to ``True`` if `insert` is already in WCS, ``False`` if it
            is in block coordinates; ``None`` uses ``insert.is_virtual``
    """
    return station_point(insert, ancestors, in_wcs=in_wcs)


def station_point(
    insert: "Insert",
    ancestors: Optional[Iterable["Insert"]] = None,
    *,
    in_wcs: Optional[bool] = None,
    position: Optional[UVec] = None,
) -> Vec3:
    """Returns the actual station point of `insert` in WCS.

    A virtual INSERT returned by :meth:`Insert.virtual_entities` is already
    transformed into WCS, therefore its own transformation matrix is used. A
    bound INSERT inside a block definition requires the `ancestors` to compose
    the transformation from the block coordinate system into WCS.

    Args:
        insert: INSERT entity
        ancestors: ancestor INSERT entities, root first
        in_wcs: set to ``True`` if `insert` is already in WCS, ``False`` if it
            is in block coordinates; ``None`` uses ``insert.is_virtual``
        position: block reference position in block coordinates; ``None``
            uses the zero vector
    """
    insert = _as_insert(insert)
    if in_wcs is None:
        in_wcs = insert.is_virtual
    matrix = insert.matrix44()
    if in_wcs:
        return matrix.transform(NULLVEC if position is None else position)
    for ancestor in reversed(list(ancestors or ())):
        matrix = matrix @ ancestor.matrix44()
    return matrix.transform(NULLVEC if position is None else position)


def _iter_child_inserts(insert: "Insert") -> Iterator["Insert"]:
    from ezdxf.entities import Insert

    for entity in insert.virtual_entities():
        if isinstance(entity, Insert):
            yield entity


def _layer_chain(
    insert: "Insert", ancestors_root_first: Sequence["Insert"]
) -> tuple[str, ...]:
    chain = list(ancestors_root_first) + [insert]
    layers = []
    for index, node in enumerate(chain):
        layers.append(effective_layer(node, chain[:index]))
    return tuple(layers)


def _walk_instance(
    insert: "Insert",
    ancestors: list["Insert"],
    in_wcs: bool,
    depth: int,
) -> Iterator[Instance]:
    from ezdxf.entities import Insert

    if depth > 64:
        return

    if insert.mcount > 1:
        for cell in insert.multi_insert():
            step = InstanceStep(
                insert.dxf.get("name", ""),
                insert.dxf.get("handle"),
                (
                    round(float(cell.dxf.insert.x), 9),
                    round(float(cell.dxf.insert.y), 9),
                    round(float(cell.dxf.insert.z), 9),
                ),
            )
            path = InstancePath(
                tuple(_instance_step(node) for node in ancestors) + (step,)
            )
            yield Instance(
                insert=cell,
                path=path,
                location=insertion_point(cell, ancestors, in_wcs=in_wcs),
                unit=resolve_unit(cell, ancestors),
                ancestors=tuple(ancestors),
                layers=_layer_chain(cell, ancestors),
            )
            for child in _iter_child_inserts(cell):
                yield from _walk_instance(
                    child, ancestors + [cell], in_wcs, depth + 1
                )
        return

    path = InstancePath(
        tuple(_instance_step(node) for node in ancestors)
        + (_instance_step(insert),)
    )
    yield Instance(
        insert=insert,
        path=path,
        location=insertion_point(insert, ancestors, in_wcs=in_wcs),
        unit=resolve_unit(insert, ancestors),
        ancestors=tuple(ancestors),
        layers=_layer_chain(insert, ancestors),
    )

    for child in _iter_child_inserts(insert):
        yield from _walk_instance(
            child, ancestors + [insert], in_wcs, depth + 1
        )


def iter_instances(
    layout: "BaseLayout", ancestors: Optional[Iterable["Insert"]] = None
) -> Iterator[Instance]:
    """Yields all block reference instances of `layout` with path, WCS
    location and resolved installation number.

    The traversal expands block references level by level and yields each
    INSERT entity as an instance. MINSERT grid cells are separate instances.
    Equal geometry does not merge instances: the instance path is the identity.

    The optional `ancestors` argument are INSERT entities surrounding the
    content of `layout`, root first. Pass the root instance to read the content
    of a block definition in the context of an existing instance.
    """
    from ezdxf.entities import Insert
    from ezdxf.layouts import Paperspace
    from ezdxf.layouts.blocklayout import BlockLayout

    ancestor_list = list(ancestors or ())
    top_level_in_wcs = isinstance(layout, Paperspace) or not isinstance(
        layout, BlockLayout
    )
    for entity in layout:
        if isinstance(entity, Insert):
            yield from _walk_instance(
                entity, ancestor_list, top_level_in_wcs, 0
            )


def iter_block_references(
    layout: "BaseLayout", ancestors: Optional[Iterable["Insert"]] = None
) -> Iterator[Instance]:
    """Alias of :func:`iter_instances`."""
    return iter_instances(layout, ancestors)

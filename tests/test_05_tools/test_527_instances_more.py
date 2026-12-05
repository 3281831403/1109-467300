#  Copyright (c) 2026, Manfred Moitzi
#  License: MIT License
import pytest
import ezdxf
from ezdxf import instances


@pytest.fixture
def doc():
    doc = ezdxf.new("R2010")
    doc.layers.add("OUTER_LAYER").description = "OUTER-DESC"
    doc.layers.add("INNER_LAYER").description = "INNER-DESC"
    return doc


def test_nearest_ancestor_wins_over_root(doc):
    leaf = doc.blocks.new("LEAF")
    leaf.add_point((0, 0))
    inner = doc.blocks.new("INNER")
    first = inner.add_blockref(
        "LEAF", (1, 0), dxfattribs={"layer": "INNER_LAYER"}
    )
    first.add_attrib("UNIT", "INNER-1")
    second = inner.add_blockref(
        "LEAF", (2, 0), dxfattribs={"layer": "INNER_LAYER"}
    )
    second.add_attrib("UNIT", "")
    root = doc.modelspace().add_blockref(
        "INNER", (0, 0), dxfattribs={"layer": "OUTER_LAYER"}
    )
    root.add_attrib("UNIT", "ROOT-1")

    children = list(instances.iter_instances(root.block(), ancestors=[root]))
    assert [child.number for child in children] == ["INNER-1", ""]
    assert [child.unit.source for child in children] == [
        instances.NumberSource.CURRENT_ATTRIB,
        instances.NumberSource.CLEARED,
    ]
    assert all(child.layer == "INNER_LAYER" for child in children)

    virtual = [e for e in root.virtual_entities() if e.dxftype() == "INSERT"]
    assert [insert.unit_number() for insert in virtual] == ["INNER-1", ""]
    for point in virtual[0].virtual_entities():
        assert point.unit_number() == "INNER-1"
    for point in virtual[1].virtual_entities():
        assert point.unit_number() == ""


def test_ancestors_root_first_ordering(doc):
    leaf = doc.blocks.new("LEAF")
    leaf.add_point((0, 0))
    inner = doc.blocks.new("INNER")
    inner.add_blockref("LEAF", (1, 0))
    root = doc.modelspace().add_blockref("INNER", (2, 0))
    clone = list(root.virtual_entities())[0]
    ancestors = instances.ancestors_of(clone)
    assert ancestors == [root]
    assert instances.nearest_ancestor_of(clone) is root


def test_path_identity_uses_handles_not_geometry(doc):
    block = doc.blocks.new("B")
    block.add_line((0, 0), (1, 0))
    msp = doc.modelspace()
    first = msp.add_blockref("B", (0, 0))
    second = msp.add_blockref("B", (0, 0))
    paths = [instances.instance_path(insert) for insert in (first, second)]
    assert paths[0].key != paths[1].key
    assert [path.handles for path in paths] == [
        (first.dxf.handle,),
        (second.dxf.handle,),
    ]


def test_bound_insert_has_no_automatic_ancestors(doc):
    block = doc.blocks.new("B")
    block.add_point((0, 0))
    root = doc.modelspace().add_blockref("B", (0, 0))
    other = doc.modelspace().add_blockref("B", (3, 0))
    assert instances.ancestors_of(root) == []
    assert instances.resolve_unit(other).value == ""
    assert instances.instance_path(root).block_names == ("B",)


def test_effective_layer_of_nested_entity(doc):
    leaf = doc.blocks.new("LEAF")
    leaf.add_line((0, 0), (1, 0), dxfattribs={"layer": "0"})
    inner = doc.blocks.new("INNER")
    inner.add_blockref("LEAF", (1, 0), dxfattribs={"layer": "0"})
    root = doc.modelspace().add_blockref(
        "INNER", (0, 0), dxfattribs={"layer": "OUTER_LAYER"}
    )
    virtual_inner = list(root.virtual_entities())[0]
    assert instances.effective_layer(virtual_inner) == "OUTER_LAYER"
    assert virtual_inner.effective_layer() == "OUTER_LAYER"
    point = list(virtual_inner.virtual_entities())[0]
    assert point.effective_layer() == "OUTER_LAYER"
    assert instances.resolve_unit(virtual_inner).value == "OUTER-DESC"


def test_block_walk_location_matches_virtual_expansion(doc):
    doc.layers.get("OUTER_LAYER").description = "OUTER-DESC"
    sensor = doc.blocks.new("SENSOR")
    sensor.add_point((1, 0), dxfattribs={"layer": "0"})
    panel = doc.blocks.new("PANEL")
    inner = panel.add_blockref("SENSOR", (2, 0), dxfattribs={"layer": "0"})
    inner.dxf.rotation = 90
    inner.dxf.xscale = -1
    msp = doc.modelspace()
    root = msp.add_blockref(
        "PANEL", (5, 3), dxfattribs={"layer": "OUTER_LAYER"}
    )
    root.dxf.rotation = 37
    root.dxf.xscale = 2

    walked = list(
        instances.iter_instances(root.block(), ancestors=[root])
    )
    expanded = [
        entity
        for entity in root.virtual_entities()
        if entity.dxftype() == "INSERT"
    ]
    assert len(walked) == len(expanded) == 1
    assert walked[0].number == instances.resolve_unit(expanded[0]).value
    assert walked[0].layer == instances.effective_layer(expanded[0])
    assert walked[0].location.isclose(
        instances.insertion_point(expanded[0]), abs_tol=1e-9
    )



def test_minsert_children_keep_distinct_grid_paths(doc):
    doc.layers.get("OUTER_LAYER").description = "OUTER-DESC"
    leaf = doc.blocks.new("LEAF")
    leaf.add_point((0, 0))
    panel = doc.blocks.new("PANEL")
    panel.add_blockref("LEAF", (1, 0), dxfattribs={"layer": "0"})
    msp = doc.modelspace()
    minsert = msp.add_blockref(
        "PANEL",
        (0, 0),
        dxfattribs={
            "row_count": 2,
            "column_count": 2,
            "row_spacing": 5,
            "column_spacing": 5,
            "layer": "OUTER_LAYER",
        },
    )
    minsert.add_attrib("UNIT", "GRID-1")

    all_instances = list(instances.iter_instances(msp))
    children = [row for row in all_instances if len(row.path) == 2]
    assert len(children) == 4
    assert len({child.path.key for child in children}) == 4
    assert [child.number for child in children] == ["GRID-1"] * 4
    assert all(child.layer == "OUTER_LAYER" for child in children)
    locations = {tuple(round(c, 6) for c in child.location) for child in children}
    assert len(locations) == 4

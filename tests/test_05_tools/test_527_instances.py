#  Copyright (c) 2026, Manfred Moitzi
#  License: MIT License
import pytest
import ezdxf
from ezdxf import instances


@pytest.fixture
def doc():
    doc = ezdxf.new("R2010")
    doc.layers.add("FLOOR_A").description = "A-FLOOR"
    doc.layers.add("FLOOR_B").description = "B-FLOOR"

    sensor = doc.blocks.new("SENSOR")
    sensor.add_point((0, 0))

    panel = doc.blocks.new("PANEL")
    panel.add_blockref("SENSOR", (2, 0))

    return doc


def test_current_attrib_wins(doc):
    msp = doc.modelspace()
    insert = msp.add_blockref("PANEL", (10, 10), dxfattribs={"layer": "FLOOR_A"})
    insert.add_attrib("UNIT", "A-12")
    result = instances.resolve_unit(insert)
    assert result.value == "A-12"
    assert result.source is instances.NumberSource.CURRENT_ATTRIB
    assert result.layer == "FLOOR_A"


def test_empty_current_attrib_clears(doc):
    msp = doc.modelspace()
    insert = msp.add_blockref("PANEL", (10, 10), dxfattribs={"layer": "FLOOR_A"})
    insert.add_attrib("UNIT", "")
    result = instances.resolve_unit(insert)
    assert result.value == ""
    assert result.source is instances.NumberSource.CLEARED


def test_missing_attrib_uses_nearest_ancestor(doc):
    msp = doc.modelspace()
    insert = msp.add_blockref("PANEL", (10, 10), dxfattribs={"layer": "FLOOR_A"})
    insert.add_attrib("UNIT", "A-12")
    child = list(insert.virtual_entities())[0]
    assert child.dxftype() == "INSERT"
    result = instances.resolve_unit(child)
    assert result.value == "A-12"
    assert result.source is instances.NumberSource.ANCESTOR_ATTRIB
    assert result.layer == "FLOOR_A"


def test_layer_zero_uses_effective_layer(doc):
    block = doc.blocks.new("SENSOR_ON_ZERO")
    block.add_point((1, 0), dxfattribs={"layer": "0"})
    msp = doc.modelspace()
    insert = msp.add_blockref("SENSOR_ON_ZERO", (5, 5), dxfattribs={"layer": "FLOOR_A"})
    point = list(insert.virtual_entities())[0]
    assert point.effective_layer() == "FLOOR_A"
    assert instances.effective_layer(point) == "FLOOR_A"
    result = instances.resolve_unit(insert)
    assert result.value == "A-FLOOR"
    assert result.source is instances.NumberSource.LAYER_DESCRIPTION


def test_mirrored_inner_without_attrib_uses_layer_description(doc):
    doc.layers.add("FLOOR_MIRROR").description = "MIRROR-FLOOR"
    inner = doc.blocks.new("SENSOR_MIRROR")
    inner.add_point((1, 0), dxfattribs={"layer": "FLOOR_MIRROR"})
    outer = doc.blocks.new("PANEL_MIRROR")
    outer.add_blockref("SENSOR_MIRROR", (2, 0), dxfattribs={"layer": "0"})
    msp = doc.modelspace()
    root = msp.add_blockref(
        "PANEL_MIRROR", (10, 10), dxfattribs={"layer": "FLOOR_MIRROR"}
    )
    root.dxf.xscale = -1
    root.dxf.rotation = 90
    child = list(root.virtual_entities())[0]
    result = instances.resolve_unit(child)
    assert result.value == "MIRROR-FLOOR"
    assert result.source is instances.NumberSource.LAYER_DESCRIPTION
    assert child.effective_layer() == "FLOOR_MIRROR"
    assert instances.insertion_point(root).isclose((10, 10, 0))
    location = instances.insertion_point(child)
    assert location.isclose(child.matrix44().transform((0, 0, 0)))


def test_empty_outer_attrib_stops_layer_description_fallback(doc):
    doc.layers.get("FLOOR_B").description = "B-FLOOR"
    doc.blocks.get("SENSOR").add_point((1, 0), dxfattribs={"layer": "FLOOR_B"})
    msp = doc.modelspace()
    outer = msp.add_blockref("PANEL", (0, 0), dxfattribs={"layer": "FLOOR_A"})
    outer.add_attrib("UNIT", "")
    child = list(outer.virtual_entities())[0]
    result = instances.resolve_unit(child)
    assert result.value == ""
    assert result.source is instances.NumberSource.CLEARED


def test_equal_geometry_is_not_merged(doc):
    msp = doc.modelspace()
    inserts = [
        msp.add_blockref("PANEL", (0, 0), dxfattribs={"layer": "FLOOR_A"}),
        msp.add_blockref("PANEL", (0, 0), dxfattribs={"layer": "FLOOR_B"}),
    ]
    inserts[0].add_attrib("UNIT", "A-1")
    inserts[1].add_attrib("UNIT", "B-1")
    found = list(instances.iter_instances(msp))
    roots = [instance for instance in found if len(instance.path) == 1]
    assert len(roots) == 2
    assert {instance.number for instance in roots} == {"A-1", "B-1"}
    assert len({instance.path.key for instance in roots}) == 2


def test_instance_path_marks_minsert_cells(doc):
    msp = doc.modelspace()
    insert = msp.add_blockref(
        "PANEL",
        (0, 0),
        dxfattribs={
            "row_count": 2,
            "column_count": 2,
            "row_spacing": 5,
            "column_spacing": 5,
        },
    )
    cells = list(instances.iter_instances(msp))
    paths = [cell.path for cell in cells if len(cell.path) == 1]
    assert len(paths) == 4
    assert len({path.key for path in paths}) == 4


def test_atlas_merge_keeps_numbers_for_each_source_drawing():
    from ezdxf import xref

    def source_doc(name, number, layer):
        source = ezdxf.new("R2010")
        source.layers.add(layer).description = f"{name}-LAYER"
        sensor = source.blocks.new("SENSOR")
        sensor.add_point((0, 0), dxfattribs={"layer": "0"})
        panel = source.blocks.new("PANEL")
        panel.add_blockref("SENSOR", (1, 0), dxfattribs={"layer": "0"})
        insert = source.modelspace().add_blockref(
            "PANEL", (5, 0), dxfattribs={"layer": layer}
        )
        insert.add_attrib("UNIT", number)
        return source

    atlas = ezdxf.new("R2010")
    xref.load_modelspace(
        source_doc("A", "A-7", "FLOOR_A"),
        atlas,
        conflict_policy=xref.ConflictPolicy.NUM_PREFIX,
    )
    xref.load_modelspace(
        source_doc("B", "B-7", "FLOOR_B"),
        atlas,
        conflict_policy=xref.ConflictPolicy.NUM_PREFIX,
    )
    roots = [
        instance
        for instance in instances.iter_instances(atlas.modelspace())
        if len(instance.path) == 1
    ]
    assert len(roots) == 2
    numbers = {root.block_name: root.number for root in roots}
    assert numbers["PANEL"] == "A-7"
    assert numbers["$0$PANEL"] == "B-7"

    blocks = {root.block_name: root.insert.block() for root in roots}
    assert blocks["PANEL"].name == "PANEL"
    assert blocks["$0$PANEL"].name == "$0$PANEL"
    assert blocks["PANEL"].query("INSERT")[0].dxf.name == "SENSOR"
    assert blocks["$0$PANEL"].query("INSERT")[0].dxf.name == "$0$SENSOR"

    for root in roots:
        children = list(
            instances.iter_instances(root.insert.block(), ancestors=[root.insert])
        )
        assert [child.number for child in children] == [root.number]
        assert children[0].path.block_names[-1] == blocks[
            root.block_name
        ].query("INSERT")[0].dxf.name


def test_expand_one_level_matches_root_walk():
    doc = ezdxf.new("R2010")
    doc.layers.add("FLOOR_C").description = "C-3"
    sensor = doc.blocks.new("SENSOR")
    sensor.add_point((0, 0), dxfattribs={"layer": "0"})
    panel = doc.blocks.new("PANEL")
    panel.add_blockref("SENSOR", (1, 0), dxfattribs={"layer": "0"})
    root = doc.modelspace().add_blockref(
        "PANEL", (3, 0), dxfattribs={"layer": "FLOOR_C"}
    )

    walked = [
        child
        for child in instances.iter_instances(
            root.block(), ancestors=[root]
        )
    ]
    expanded = [
        instances.resolve_unit(entity).value
        for entity in root.virtual_entities()
        if entity.dxftype() == "INSERT"
    ]
    assert walked[0].number == expanded[0] == "C-3"

from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Union

import pytest

from dacite import Config, Plugin, PluginBindingError, from_dict

from tests.core.plugin_models import (
    Child,
    EastChildV1,
    EastChildV2,
    EastNodeV1,
    EastNodeV2,
    Manifest,
    Marker,
    WestChild,
    WestNode,
)


def _east_manifest(prefix: str) -> Dict[str, Any]:
    return {
        "marker": {"tag": f"{prefix}-marker"},
        "by_route": {
            "N7": [
                {"code": f"{prefix}-1", "children": [{"name": f"{prefix}-child"}]},
                {"note": "manual entry without code"},
            ],
            "N8": [{"code": f"{prefix}-2"}],
        },
    }


def _west_manifest() -> Dict[str, Any]:
    return {
        "marker": {"tag": "west-marker"},
        "by_route": {
            "W1": [
                {"code": "W-1", "children": [{"name": "west-child"}]},
                {"note": "west manual entry"},
            ],
        },
    }


def test_plugin_publishes_name_bindings_per_version_and_pins_one_from_dict_call():
    east = Plugin("east")
    east.publish(1, {"Node": EastNodeV1, "Child": EastChildV1})

    preview_holder = {}

    def marker_hook(value):
        east.publish(2, {"Node": EastNodeV2, "Child": EastChildV2})
        preview_holder["manifest"] = from_dict(Manifest, _east_manifest("preview"), Config(plugin=east))
        return value

    first_manifest = _east_manifest("first")
    result = from_dict(Manifest, first_manifest, Config(plugin=east, type_hooks={Marker: marker_hook}))

    preview = preview_holder["manifest"]
    preview_node = preview.by_route["N7"][0]
    assert type(preview_node) is EastNodeV2
    assert type(preview_node.children[0]) is EastChildV2

    first_node = result.by_route["N7"][0]
    assert type(first_node) is EastNodeV1
    assert type(first_node.children[0]) is EastChildV1
    assert result.by_route["N7"][1] == {"note": "manual entry without code"}

    west = Plugin("west")
    west.publish(1, {"Node": WestNode, "Child": WestChild})

    west_result = from_dict(Manifest, _west_manifest(), Config(plugin=west))
    west_node = west_result.by_route["W1"][0]
    assert type(west_node) is WestNode
    assert type(west_node.children[0]) is WestChild
    assert west_result.by_route["W1"][1] == {"note": "west manual entry"}


def test_withdrawn_binding_reports_configuration_error_at_children_path():
    east = Plugin("east")
    east.publish(1, {"Node": EastNodeV1, "Child": EastChildV1})
    east.publish(2, {"Node": EastNodeV2, "Child": EastChildV2})
    east.publish(3, {"Node": EastNodeV2})

    with pytest.raises(PluginBindingError) as exception_info:
        from_dict(Manifest, _east_manifest("v3"), Config(plugin=east))

    error = exception_info.value
    assert error.field_path == "by_route.N7.0.children"
    assert error.name == "Child"
    assert error.version.version == 3
    assert Child is not EastChildV2

    east.publish(4, {"Node": EastNodeV2, "Child": EastChildV2})
    result = from_dict(Manifest, _east_manifest("v4"), Config(plugin=east))

    node = result.by_route["N7"][0]
    assert type(node) is EastNodeV2
    assert type(node.children[0]) is EastChildV2
    assert result.by_route["N7"][1] == {"note": "manual entry without code"}


def test_manual_dict_without_required_code_is_kept_when_bindings_complete():
    east = Plugin("east")
    east.publish(1, {"Node": EastNodeV1, "Child": EastChildV1})

    data = {
        "marker": {"tag": "mixed"},
        "by_route": {
            "N7": [
                {"note": "no code at all, only for manual re-entry"},
                {"code": "E-1"},
            ],
        },
    }

    result = from_dict(Manifest, data, Config(plugin=east))

    assert result.by_route["N7"][0] == {"note": "no code at all, only for manual re-entry"}
    assert type(result.by_route["N7"][1]) is EastNodeV1


def test_forward_references_config_still_works_without_plugin():
    @dataclass
    class LocalChild:
        name: str

    @dataclass
    class LocalNode:
        code: str
        children: Optional[List["LocalChild"]] = None

    @dataclass
    class LocalManifest:
        nodes: List["LocalNode"]

    result = from_dict(
        LocalManifest,
        {"nodes": [{"code": "n1", "children": [{"name": "c1"}]}]},
        Config(forward_references={"LocalNode": LocalNode, "LocalChild": LocalChild}),
    )

    assert result == LocalManifest(nodes=[LocalNode(code="n1", children=[LocalChild(name="c1")])])


def test_union_dict_branch_does_not_hide_binding_configuration_error():
    east = Plugin("east")
    east.publish(1, {"Node": EastNodeV1, "Child": EastChildV1})
    east.publish(2, {"Node": EastNodeV2})

    data = _east_manifest("broken")

    with pytest.raises(PluginBindingError) as exception_info:
        from_dict(Manifest, data, Config(plugin=east))

    assert exception_info.value.field_path == "by_route.N7.0.children"

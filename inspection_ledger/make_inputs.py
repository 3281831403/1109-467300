"""Generate the two TopoJSON inputs for GSB1109-PERSONAL-59494.

The scenario (same planar coordinate system for both files, but each TopoJSON
picks its own quantization grid):

* inspection_arcs.topojson
    One directed patrol arc (0, 1) -> (8, 1), stored as a single TopoJSON arc
    on grid scale [0.5, 0.5].  Two geometry references share that arc:
      - ARC-01      arcs [0]   -> forward reference, (0,1) -> (8,1)
      - ARC-01-REV  arcs [-1]  -> TopoJSON bitwise-complement reference (~0),
                                  i.e. the same arc traversed in reverse
                                  (8,1) -> (0,1)
* inspection_zones.topojson
    Patrol zones on an independent grid scale [0.125, 0.25]:
      - ZONE-A  outer frame [0,8] x [0,4] (ring A-OUT, CCW)
                hole       [2,6] x [1,3] (ring A-H1, CW)
      - ZONE-B  rectangle   [4,7] x [0,1]  (ring B-OUT, CCW)

Every vertex is an exact multiple of the chosen grid cell, so dequantization
recovers the stated coordinates exactly while the two grids remain distinct.

Run:  .venv/bin/python inspection_ledger/make_inputs.py
"""

from __future__ import annotations

import json
from pathlib import Path

HERE = Path(__file__).resolve().parent


def delta_arc(
    points: list[tuple[float, float]], scale: tuple[float, float]
) -> list[list[int]]:
    """Encode absolute planar points as TopoJSON delta integers on a grid."""
    sx, sy = scale
    quantized = [(round(x / sx), round(y / sy)) for x, y in points]
    deltas: list[list[int]] = []
    prev_x = prev_y = 0
    for qx, qy in quantized:
        deltas.append([qx - prev_x, qy - prev_y])
        prev_x, prev_y = qx, qy
    return deltas


def write_json(path: Path, payload: dict) -> None:
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(f"wrote {path.relative_to(HERE.parent)} ({path.stat().st_size} bytes)")


def build_arc_topology() -> dict:
    arc_scale = (0.5, 0.5)
    # The single shared directed arc: (0,1) -> (8,1), closed? No: open LineString.
    arc_points = [(0.0, 1.0), (8.0, 1.0)]
    arcs = [delta_arc(arc_points, arc_scale)]
    return {
        "type": "Topology",
        "transform": {"scale": list(arc_scale), "translate": [0.0, 0.0]},
        "arcs": arcs,
        "objects": {
            "routes": {
                "type": "GeometryCollection",
                "geometries": [
                    {
                        "type": "LineString",
                        "id": "ARC-01",
                        "properties": {
                            "code": "X-01",
                            "name": "1号管网巡查弧（原引用方向）",
                            "direction": "forward",
                            "traversal": "(0,1) -> (8,1)",
                        },
                        "arcs": [0],
                    },
                    {
                        "type": "LineString",
                        "id": "ARC-01-REV",
                        "properties": {
                            "code": "X-01-R",
                            "name": "1号管网巡查弧（同一弧的反向引用）",
                            "direction": "reverse",
                            "reverse_reference_of": "ARC-01",
                            "traversal": "(8,1) -> (0,1)",
                        },
                        "arcs": [-1],
                    },
                ],
            }
        },
    }


def build_zone_topology() -> dict:
    zone_scale = (0.125, 0.25)

    # Rings are closed (last point == first). Orientation follows GeoJSON
    # convention: exterior CCW (positive shoelace), holes CW (negative).
    a_outer = [(0.0, 0.0), (8.0, 0.0), (8.0, 4.0), (0.0, 4.0), (0.0, 0.0)]
    a_hole = [(2.0, 1.0), (2.0, 3.0), (6.0, 3.0), (6.0, 1.0), (2.0, 1.0)]
    b_outer = [(4.0, 0.0), (7.0, 0.0), (7.0, 1.0), (4.0, 1.0), (4.0, 0.0)]

    arcs = [
        delta_arc(a_outer, zone_scale),  # arc 0 -> ring A-OUT
        delta_arc(a_hole, zone_scale),  # arc 1 -> ring A-H1 (hole)
        delta_arc(b_outer, zone_scale),  # arc 2 -> ring B-OUT
    ]

    return {
        "type": "Topology",
        "transform": {"scale": list(zone_scale), "translate": [0.0, 0.0]},
        "arcs": arcs,
        "objects": {
            "zones": {
                "type": "GeometryCollection",
                "geometries": [
                    {
                        "type": "Polygon",
                        "id": "ZONE-A",
                        "properties": {
                            "name": "A区",
                            "responsible_unit": "A负责单位",
                            "frame": "[0,8] x [0,4]",
                            "ring_ids": ["A-OUT", "A-H1"],
                            "ring_roles": ["outer", "hole"],
                            "holes": [
                                {
                                    "id": "A-H1",
                                    "name": "A区巡查洞",
                                    "extent": "[2,6] x [1,3]",
                                }
                            ],
                        },
                        # Polygon rings: first ring is exterior, second is the hole.
                        "arcs": [[0], [1]],
                    },
                    {
                        "type": "Polygon",
                        "id": "ZONE-B",
                        "properties": {
                            "name": "B区",
                            "responsible_unit": "B负责单位",
                            "frame": "[4,7] x [0,1]",
                            "ring_ids": ["B-OUT"],
                            "ring_roles": ["outer"],
                        },
                        "arcs": [[2]],
                    },
                ],
            }
        },
    }


def main() -> None:
    write_json(HERE / "inspection_arcs.topojson", build_arc_topology())
    write_json(HERE / "inspection_zones.topojson", build_zone_topology())


if __name__ == "__main__":
    main()

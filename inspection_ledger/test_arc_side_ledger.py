"""Tests for the directed-arc left/right attribution ledger.

Run from the repository root:
    .venv/bin/pytest inspection_ledger/test_arc_side_ledger.py -v
"""

from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest
from arc_side_ledger import (
    ArcReference,
    Ring,
    Zone,
    analyze_reference,
    build_ledger,
    decode_arcs,
    load_topology,
    signed_area,
    write_ledger_files,
)
from shapely.geometry import Polygon

HERE = Path(__file__).resolve().parent
ARCS_TOPO = HERE / "inspection_arcs.topojson"
ZONES_TOPO = HERE / "inspection_zones.topojson"


@pytest.fixture(scope="module")
def ledger() -> dict:
    return build_ledger(ARCS_TOPO, ZONES_TOPO)


def _query(ledger: dict, ref_id: str) -> dict:
    return next(q for q in ledger["queries"] if q["reference_id"] == ref_id)


def _segment_by_span(query: dict, x0: float, x1: float) -> dict:
    matches = [
        seg
        for seg in query["segments"]
        if abs(seg["x_start"] - x0) < 1e-9 and abs(seg["x_end"] - x1) < 1e-9
    ]
    assert len(matches) == 1, f"segment {x0}->{x1} not unique: {matches}"
    return matches[0]


# ---------------------------------------------------------------------------
# Input TopoJSON: independent quantization grids, exact common coordinates
# ---------------------------------------------------------------------------


def test_two_topologies_use_independent_quantization_grids() -> None:
    arcs_topo = load_topology(ARCS_TOPO)
    zones_topo = load_topology(ZONES_TOPO)
    assert arcs_topo["transform"]["scale"] != zones_topo["transform"]["scale"]

    arcs = decode_arcs(arcs_topo)
    assert arcs[0] == [(0.0, 1.0), (8.0, 1.0)]

    zones = decode_arcs(zones_topo)
    assert zones[0] == [(0.0, 0.0), (8.0, 0.0), (8.0, 4.0), (0.0, 4.0), (0.0, 0.0)]
    assert zones[1] == [(2.0, 1.0), (2.0, 3.0), (6.0, 3.0), (6.0, 1.0), (2.0, 1.0)]
    assert zones[2] == [(4.0, 0.0), (7.0, 0.0), (7.0, 1.0), (4.0, 1.0), (4.0, 0.0)]

    raw_arc = json.loads(ARCS_TOPO.read_text(encoding="utf-8"))
    assert raw_arc["objects"]["routes"]["geometries"][1]["arcs"] == [-1]


# ---------------------------------------------------------------------------
# Canonical scenario, forward reference ARC-01: (0,1) -> (8,1)
# ---------------------------------------------------------------------------


def test_forward_segment_order_and_exact_breaks(ledger: dict) -> None:
    query = _query(ledger, "ARC-01")
    spans = [(seg["x_start"], seg["x_end"]) for seg in query["segments"]]
    assert spans == [(0, 2), (2, 4), (4, 6), (6, 7), (7, 8)]
    assert [seg["seg_no"] for seg in query["segments"]] == [1, 2, 3, 4, 5]
    assert query["arc_length"] == 8


def test_forward_prompt_cited_intervals(ledger: dict) -> None:
    query = _query(ledger, "ARC-01")

    mid_46 = _segment_by_span(query, 4, 6)
    assert mid_46["left_zone_ids"] == []
    assert mid_46["right_zone_ids"] == ["ZONE-A", "ZONE-B"]
    assert mid_46["left_hole_ids"] == ["A-H1"]
    assert mid_46["right_hole_ids"] == []

    mid_67 = _segment_by_span(query, 6, 7)
    assert mid_67["left_zone_ids"] == ["ZONE-A"]
    assert mid_67["right_zone_ids"] == ["ZONE-A", "ZONE-B"]
    assert mid_67["left_hole_ids"] == []


def test_forward_remaining_intervals(ledger: dict) -> None:
    query = _query(ledger, "ARC-01")

    s02 = _segment_by_span(query, 0, 2)
    assert s02["left_zone_ids"] == ["ZONE-A"]
    assert s02["right_zone_ids"] == ["ZONE-A"]

    s24 = _segment_by_span(query, 2, 4)
    assert s24["left_zone_ids"] == []
    assert s24["right_zone_ids"] == ["ZONE-A"]
    assert s24["left_hole_ids"] == ["A-H1"]

    s78 = _segment_by_span(query, 7, 8)
    assert s78["left_zone_ids"] == ["ZONE-A"]
    assert s78["right_zone_ids"] == ["ZONE-A"]


def test_forward_switch_points_are_exact_and_contacts_only(ledger: dict) -> None:
    query = _query(ledger, "ARC-01")
    points = [(c["x"], c["y"]) for c in query["contacts"]]
    assert points == [(0, 1), (2, 1), (4, 1), (6, 1), (7, 1), (8, 1)]
    assert [c["arc_s"] for c in query["contacts"]] == [0, 2, 4, 6, 7, 8]
    assert all(c["review_required"] for c in query["contacts"])
    # Every contact is a point record; no zero-length coverage segment exists.
    assert all(seg["length"] > 0 for seg in query["segments"])

    at_4 = next(c for c in query["contacts"] if c["x"] == 4)
    assert set(at_4["refs"]) == {"ZONE-B/B-OUT/outer", "ZONE-A/A-H1/hole"}
    at_6 = next(c for c in query["contacts"] if c["x"] == 6)
    assert set(at_6["refs"]) == {"ZONE-A/A-H1/hole", "ZONE-B/B-OUT/outer"}
    at_0 = next(c for c in query["contacts"] if c["x"] == 0)
    assert at_0["refs"] == ["ZONE-A/A-OUT/outer"]
    assert at_0["is_arc_endpoint"] is True


def test_zone_and_hole_catalog_traceable(ledger: dict) -> None:
    catalog = {z["zone_id"]: z for z in ledger["zone_catalog"]}
    assert set(catalog) == {"ZONE-A", "ZONE-B"}
    ring_ids = {
        ring["ring_id"] for zone in ledger["zone_catalog"] for ring in zone["rings"]
    }
    assert ring_ids == {"A-OUT", "A-H1", "B-OUT"}
    hole = next(
        r for z in ledger["zone_catalog"] for r in z["rings"] if r["ring_id"] == "A-H1"
    )
    assert hole["role"] == "hole" and hole["orientation"] == "CW"


# ---------------------------------------------------------------------------
# Reverse reference ARC-01-REV: order and left/right both invert
# ---------------------------------------------------------------------------


def test_reverse_order_and_swapped_sides(ledger: dict) -> None:
    rev = _query(ledger, "ARC-01-REV")
    assert rev["direction"] == "reverse"
    assert [(seg["x_start"], seg["x_end"]) for seg in rev["segments"]] == [
        (8, 7),
        (7, 6),
        (6, 4),
        (4, 2),
        (2, 0),
    ]

    rev_64 = _segment_by_span(rev, 6, 4)
    assert rev_64["left_zone_ids"] == ["ZONE-A", "ZONE-B"]
    assert rev_64["right_zone_ids"] == []
    assert rev_64["right_hole_ids"] == ["A-H1"]

    rev_76 = _segment_by_span(rev, 7, 6)
    assert rev_76["left_zone_ids"] == ["ZONE-A", "ZONE-B"]
    assert rev_76["right_zone_ids"] == ["ZONE-A"]

    rev_42 = _segment_by_span(rev, 4, 2)
    assert rev_42["left_zone_ids"] == ["ZONE-A"]
    assert rev_42["right_zone_ids"] == []
    assert rev_42["right_hole_ids"] == ["A-H1"]

    rev_contacts = [(c["x"], c["arc_s"]) for c in rev["contacts"]]
    assert rev_contacts == [(8, 0), (7, 1), (6, 2), (4, 4), (2, 6), (0, 8)]
    # Same original zone/hole ids remain referenceable from the reverse query.
    refs = {ref for c in rev["contacts"] for ref in c["refs"]}
    assert "ZONE-A/A-H1/hole" in refs and "ZONE-B/B-OUT/outer" in refs


def test_forward_and_reverse_are_exact_mirror(ledger: dict) -> None:
    fwd = _query(ledger, "ARC-01")
    rev = _query(ledger, "ARC-01-REV")
    for fseg, rseg in zip(reversed(fwd["segments"]), rev["segments"]):
        assert rseg["x_start"] == fseg["x_end"]
        assert rseg["x_end"] == fseg["x_start"]
        assert rseg["left_zone_ids"] == fseg["right_zone_ids"]
        assert rseg["right_zone_ids"] == fseg["left_zone_ids"]
        assert rseg["left_hole_ids"] == fseg["right_hole_ids"]
        assert rseg["right_hole_ids"] == fseg["left_hole_ids"]


# ---------------------------------------------------------------------------
# Artifacts
# ---------------------------------------------------------------------------


def test_written_csv_and_json_artifacts(tmp_path: Path, ledger: dict) -> None:
    paths = write_ledger_files(ledger, tmp_path)
    names = {p.name for p in paths}
    assert names == {"ledger.json", "ledger.csv", "contacts.csv", "对照台账.md"}

    with (tmp_path / "ledger.csv").open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 10  # 5 forward + 5 reverse
    assert {row["reference_id"] for row in rows} == {"ARC-01", "ARC-01-REV"}

    with (tmp_path / "contacts.csv").open(encoding="utf-8-sig", newline="") as handle:
        contacts = list(csv.DictReader(handle))
    assert len(contacts) == 12

    payload = json.loads((tmp_path / "ledger.json").read_text(encoding="utf-8"))
    assert len(payload["queries"]) == 2
    md = (tmp_path / "对照台账.md").read_text(encoding="utf-8")
    assert "(4,1) → (6,1)" in md or "(4, 1) → (6, 1)" in md
    assert "A-H1" in md and "ARC-01-REV" in md


# ---------------------------------------------------------------------------
# Ultra-narrow zones on both sides: orientation-only classification must not
# depend on any fixed-width parallel probe.
# ---------------------------------------------------------------------------


def _zone_from_rect(zone_id: str, x0: float, y0: float, x1: float, y1: float) -> Zone:
    coords = [(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)]
    ring = Ring(f"{zone_id}-OUT", zone_id, "outer", tuple(coords), signed_area(coords))
    return Zone(zone_id, zone_id, "", [ring], Polygon(coords))


@pytest.mark.parametrize("width", [1e-6, 1e-9, 1e-12])
def test_extremely_narrow_side_zones_classified_without_fixed_probe(
    width: float,
) -> None:
    arc = ArcReference("NARROW", {}, [(0.0, 0.0), (10.0, 0.0)], [0], "forward")
    left_strip = _zone_from_rect(
        "NL", 1.0, 0.0, 9.0, width
    )  # shares arc edge, material +y (left)
    right_strip = _zone_from_rect(
        "NR", 1.0, -width, 9.0, 0.0
    )  # shares arc edge, material -y (right)
    through_strip = _zone_from_rect(
        "NT", 0.0, -width / 2, 10.0, width / 2
    )  # arc runs inside

    result = analyze_reference(arc, [left_strip, right_strip, through_strip])
    middle = next(seg for seg in result.segments if seg.x0 == 1 and seg.x1 == 9)
    assert "NL" in middle.left_zone_ids and "NL" not in middle.right_zone_ids
    assert "NR" in middle.right_zone_ids and "NR" not in middle.left_zone_ids
    assert "NT" in middle.left_zone_ids and "NT" in middle.right_zone_ids


def test_narrow_zones_on_reverse_swap_sides() -> None:
    arc = ArcReference("NARROW-R", {}, [(10.0, 0.0), (0.0, 0.0)], [~0], "reverse")
    left_strip = _zone_from_rect("NL", 1.0, 0.0, 9.0, 1e-9)
    right_strip = _zone_from_rect("NR", 1.0, -1e-9, 9.0, 0.0)
    result = analyze_reference(arc, [left_strip, right_strip])
    middle = next(seg for seg in result.segments if seg.x0 == 9 and seg.x1 == 1)
    # Reversing the reference swaps the geometric sides.
    assert "NL" in middle.right_zone_ids
    assert "NR" in middle.left_zone_ids


# ---------------------------------------------------------------------------
# Generic robustness: a transverse crossing splits the arc and both zones are
# attributed by interior membership on the traversed spans.
# ---------------------------------------------------------------------------


def test_transverse_crossing_creates_extra_switch() -> None:
    arc = ArcReference("CROSS", {}, [(0.0, 0.0), (10.0, 0.0)], [0], "forward")
    square = _zone_from_rect("SQ", 4.0, -1.0, 6.0, 1.0)
    result = analyze_reference(arc, [square])
    spans = [(seg.x0, seg.x1) for seg in result.segments]
    assert spans == [(0, 4), (4, 6), (6, 10)]
    outside = result.segments[0]
    inside = result.segments[1]
    assert outside.left_zone_ids == [] and outside.right_zone_ids == []
    assert inside.left_zone_ids == ["SQ"] and inside.right_zone_ids == ["SQ"]

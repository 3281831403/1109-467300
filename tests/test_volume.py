"""Tests for the offline volume/shared-boundary audit."""

import json
import os

import pytest

from cjio import cityjson, volume


TOPO = [
    [[0, 1, 2, 3]],
    [[4, 5, 6, 7]],
    [[0, 3, 5, 4]],
    [[3, 2, 6, 5]],
    [[2, 1, 7, 6]],
    [[1, 0, 4, 7]],
]  # fmt: skip


def box(x0, y0, z0, x1, y1, z1):
    return [
        [x0, y0, z0],
        [x0, y1, z0],
        [x1, y1, z0],
        [x1, y0, z0],
        [x0, y0, z1],
        [x1, y0, z1],
        [x1, y1, z1],
        [x0, y1, z1],
    ]


def make_cm(coid, vertices, boundaries, scale=0.001):
    """Create an in-memory CityJSON with integer coordinates."""
    vertices_mm = [
        [int(round(c * 1000)) for c in p] for p in vertices
    ]
    j = {
        "type": "CityJSON",
        "version": "2.0",
        "transform": {
            "scale": [scale, scale, scale],
            "translate": [0, 0, 0],
        },
        "CityObjects": {
            coid: {
                "type": "Building",
                "geometry": [
                    {"type": "Solid", "lod": "2", "boundaries": boundaries}
                ],
            }
        },
        "vertices": vertices_mm,
    }
    return cityjson.CityJSON(j=j)


def solid(offset=0, extra_shell=None):
    boundaries = [
        [[[i + offset for i in ring[0]]] for ring in TOPO]
    ]
    if extra_shell is not None:
        boundaries.append(extra_shell)
    return boundaries


def empty_workorder(**kwargs):
    wo = {
        "models": [],
        "boundaries": [],
        "withdrawn": [],
        "duplicates": [],
        "tolerance": 0.001,
        "known_model_ids": set(),
        "path": None,
    }
    wo.update(kwargs)
    return wo


def audit(cm, wo):
    return volume.audit_volume({"P1": cm}, wo)


def test_cube_volume():
    cm = make_cm("c1", box(0, 0, 0, 2, 2, 2), solid())
    assert volume.calculate_solid_volume(cm) == {"input/c1/0": pytest.approx(8.0)}


def test_inner_shell_is_subtracted():
    vertices = box(0, 0, 0, 2, 2, 2) + box(0.5, 0.5, 0.5, 1.5, 1.5, 1.5)
    inner = [[[i + 8 for i in ring[0]]] for ring in TOPO]
    cm = make_cm("s1", vertices, solid(extra_shell=inner))
    assert volume.calculate_solid_volume(cm) == {"input/s1/0": pytest.approx(7.0)}

    report = audit(cm, empty_workorder())
    result = report["solids"][0]
    assert result["outer_volume"] == pytest.approx(8.0)
    assert result["inner_volume"] == pytest.approx(1.0)
    assert result["volume"] == pytest.approx(7.0)
    assert result["status"] == "approved"


def test_open_shell_is_pending_not_ignored():
    # Remove one face: the shell is no longer closed and the volume must not
    # be approved.
    broken = solid()
    broken[0].pop()
    cm = make_cm("b1", box(0, 0, 0, 2, 2, 2), broken)
    report = audit(cm, empty_workorder())
    result = report["solids"][0]
    assert result["volume"] is None
    assert result["closed"] is False
    assert result["status"] == "pending"
    assert "not provably closed" in result["reason"]


def test_shared_wall_removed_once():
    v1 = box(10, 10, 0, 12, 12, 2)
    v2 = box(12, 10, 0, 14, 12, 2)
    cm1 = make_cm("P1", v1, solid())
    cm2 = make_cm("P2", v2, solid())
    wo = empty_workorder(
        boundaries=[
            {
                "id": "B1",
                "faces": [
                    {"model": "P1", "cityobject": "P1", "geometry": 0, "shell": 0, "face": 3},
                    {"model": "P2", "cityobject": "P2", "geometry": 0, "shell": 0, "face": 5},
                ],
                "approved": True,
            }
        ]
    )
    report = volume.audit_volume({"P1": cm1, "P2": cm2}, wo)
    assert len(report["bodies"]) == 1
    body = report["bodies"][0]
    assert body["volume"] == pytest.approx(16.0)
    assert body["shared_area_removed"] == pytest.approx(4.0)
    # Exterior shell area of two 2x2x2 boxes is 48; both 4 m2 walls are
    # interior, so only 40 remains exterior.
    assert body["exterior_area"] == pytest.approx(40.0)
    assert body["status"] == "approved"


def test_partial_wall_exterior_remainder():
    v1 = box(10, 10, 0, 12, 12, 2)
    v2 = box(12, 10, 0, 14, 12, 2)
    v3 = box(14, 10, 0, 16, 12, 1)
    cm1 = make_cm("P1", v1, solid())
    cm2 = make_cm("P2", v2, solid())
    cm3 = make_cm("P3", v3, solid())
    wo = empty_workorder(
        boundaries=[
            {
                "id": "B1",
                "faces": [
                    {"model": "P1", "cityobject": "P1", "geometry": 0, "shell": 0, "face": 3},
                    {"model": "P2", "cityobject": "P2", "geometry": 0, "shell": 0, "face": 5},
                ],
                "approved": True,
            },
            {
                "id": "B2",
                "faces": [
                    {"model": "P2", "cityobject": "P2", "geometry": 0, "shell": 0, "face": 3},
                    {"model": "P3", "cityobject": "P3", "geometry": 0, "shell": 0, "face": 5},
                ],
                "approved": True,
                "connected_area": 2.0,
                "partial": True,
            },
        ]
    )
    report = volume.audit_volume({"P1": cm1, "P2": cm2, "P3": cm3}, wo)
    body = report["bodies"][0]
    assert body["volume"] == pytest.approx(20.0)
    # 48 + 24 square metres of raw shell, minus 2 * (4 + 2) interior.
    assert body["exterior_area"] == pytest.approx(52.0)
    boundary = [b for b in report["boundaries"] if b["id"] == "B2"][0]
    assert boundary["status"] == "approved-partial"
    p2_face = [f for f in boundary["faces"] if f["model"] == "P2"][0]
    assert p2_face["interior_area"] == pytest.approx(2.0)
    assert p2_face["exterior_area"] == pytest.approx(2.0)
    ledger = [f for f in body["face_ledger"] if f["face_id"] == "P2/P2/0/0/3"][0]
    assert ledger["included_as"] == "interior-shared-partial"
    assert ledger["exterior_area"] == pytest.approx(2.0)


def test_unapproved_boundary_stays_pending():
    v1 = box(10, 10, 0, 12, 12, 2)
    v2 = box(12, 10, 0, 14, 12, 2)
    cm1 = make_cm("P1", v1, solid())
    cm2 = make_cm("P2", v2, solid())
    wo = empty_workorder(
        boundaries=[
            {
                "id": "B1",
                "faces": [
                    {"model": "P1", "cityobject": "P1", "geometry": 0, "shell": 0, "face": 3},
                    {"model": "P2", "cityobject": "P2", "geometry": 0, "shell": 0, "face": 5},
                ],
                "approved": False,
            }
        ]
    )
    report = volume.audit_volume({"P1": cm1, "P2": cm2}, wo)
    assert report["boundaries"][0]["status"] == "pending"
    for body in report["bodies"]:
        assert body["status"] == "pending-boundary"
        assert body["volume"] is None
        assert body["provisional_volume"] == pytest.approx(8.0)


def test_withdrawn_counterpart_keeps_provable_closure():
    v1 = box(10, 10, 0, 12, 12, 2)
    v2 = box(12, 10, 0, 14, 12, 2)
    cm1 = make_cm("P1", v1, solid())
    cm2 = make_cm("P2", v2, solid())
    wo = empty_workorder(
        boundaries=[
            {
                "id": "B1",
                "faces": [
                    {"model": "P1", "cityobject": "P1", "geometry": 0, "shell": 0, "face": 3},
                    {"model": "P2", "cityobject": "P2", "geometry": 0, "shell": 0, "face": 5},
                ],
                "approved": True,
            }
        ],
        withdrawn=["P2"],
    )
    report = volume.audit_volume({"P1": cm1, "P2": cm2}, wo)
    assert report["models"][1]["status"] == "withdrawn"
    assert report["boundaries"][0]["status"] == "pending-withdrawal"
    assert report["bodies"][0]["volume"] == pytest.approx(8.0)
    assert report["bodies"][0]["status"] == "approved"


def test_renumbered_wall_matches():
    """The same wall can have different vertex numbering in two packages."""
    v1 = box(10, 10, 0, 12, 12, 2)
    v2 = box(12, 10, 0, 14, 12, 2)
    # A deliberately different vertex order in the second package.
    permute = [3, 7, 1, 5, 0, 4, 2, 6]
    v2 = [v2[i] for i in permute]
    inv = {old: new for new, old in enumerate(permute)}
    b2 = [[[[inv[i] for i in ring[0]]] for ring in TOPO]]
    cm1 = make_cm("P1", v1, solid())
    cm2 = make_cm("P2", v2, b2)
    assert volume.calculate_solid_volume(cm2) == {"input/P2/0": pytest.approx(8.0)}

    wo = empty_workorder(
        boundaries=[
            {
                "id": "B1",
                "faces": [
                    {"model": "P1", "cityobject": "P1", "geometry": 0, "shell": 0, "face": 3},
                    {"model": "P2", "cityobject": "P2", "geometry": 0, "shell": 0, "face": 5},
                ],
                "approved": True,
            }
        ]
    )
    report = volume.audit_volume({"P1": cm1, "P2": cm2}, wo)
    boundary = report["boundaries"][0]
    assert boundary["vertex_match_ratio"] == pytest.approx(1.0)
    assert boundary["connected_area"] == pytest.approx(4.0)
    body = report["bodies"][0]
    assert body["volume"] == pytest.approx(16.0)
    assert body["shared_area_removed"] == pytest.approx(4.0)


def test_same_area_different_direction_not_paired():
    # Two 4 m2 faces with the same area but perpendicular normals must not be
    # paired merely on area.
    v = box(0, 0, 0, 2, 2, 2)
    b = solid()
    cm = make_cm("P1", v, b)
    # Face 2 is the y=0 wall (normal -y), face 3 is the x=2 wall (normal +x).
    faces = [
        {"model": "P1", "cityobject": "P1", "geometry": 0, "shell": 0, "face": 2},
        {"model": "P1", "cityobject": "P1", "geometry": 0, "shell": 0, "face": 3},
    ]
    wo = empty_workorder(boundaries=[{"id": "B1", "faces": faces, "approved": True}])
    report = audit(cm, wo)
    boundary = report["boundaries"][0]
    assert boundary["connected_area"] == pytest.approx(0.0)
    assert boundary["status"] == "pending"
    assert boundary["connected_area"] == pytest.approx(0.0)
    assert report["bodies"][0]["volume"] == pytest.approx(8.0)


def test_duplicate_model_excluded_and_auto_flag():
    v1 = box(10, 10, 0, 12, 12, 2)
    perm = [5, 0, 6, 2, 7, 3, 4, 1]
    inv = {old: new for new, old in enumerate(perm)}
    v2 = [v1[old] for old in perm]
    b2 = [[[[inv[i] for i in ring[0]]] for ring in TOPO]]
    cm1 = make_cm("P1", v1, solid())
    cm2 = make_cm("DUP", v2, b2)
    wo = empty_workorder(duplicates=[{"model": "DUP", "of": "P1"}])
    report = volume.audit_volume({"P1": cm1, "DUP": cm2}, wo)
    dup = [s for s in report["solids"] if s["model"] == "DUP"][0]
    assert dup["status"] == "duplicate"
    assert dup["volume"] is None
    assert report["totals"]["approved_solid_volume"] == pytest.approx(8.0)
    assert report["totals"]["duplicate_excluded_volume"] == pytest.approx(8.0)
    # The same coordinates are also flagged automatically as a control.
    assert len(report["auto_duplicates"]) == 1
    assert report["auto_duplicates"][0]["model"] == "DUP"


def test_auto_duplicate_not_unioned_without_boundary():
    v1 = box(10, 10, 0, 12, 12, 2)
    perm = [5, 0, 6, 2, 7, 3, 4, 1]
    inv = {old: new for new, old in enumerate(perm)}
    v2 = [v1[old] for old in perm]
    b2 = [[[[inv[i] for i in ring[0]]] for ring in TOPO]]
    cm1 = make_cm("P1", v1, solid())
    cm2 = make_cm("DUP", v2, b2)
    report = volume.audit_volume({"P1": cm1, "DUP": cm2}, empty_workorder())
    assert len(report["bodies"]) == 1
    assert report["totals"]["approved_solid_volume"] == pytest.approx(8.0)
    assert report["totals"]["duplicate_excluded_volume"] == pytest.approx(8.0)


def test_face_record_paths():
    ref = volume.parse_face_ref(
        {"model": "P1", "face_id": "co1/0/3"}
    )
    assert ref["geometry"] == 0
    assert ref["face"] == 3
    ref = volume.parse_face_ref(
        {"model": "P1", "face_id": "co1/0/1/3"}
    )
    assert ref["shell"] == 1
    assert ref["face"] == 3
    ref = volume.parse_face_ref("P1/co1/0/0/1/3")
    assert ref["solid"] == 0
    assert ref["shell"] == 1
    assert ref["face"] == 3
    ref = volume.parse_face_ref(
        {"model": "P1", "cityobject": "co1", "geometry": 0, "shell": 1, "face": 3}
    )
    assert ref["key"] == "P1/co1/0/1/3"


def test_cityjson_scale_and_translate_give_real_volume():
    # 2 m box scaled and translated far away still has 8 m3 volume.
    j = {
        "type": "CityJSON",
        "version": "2.0",
        "transform": {
            "scale": [0.001, 0.001, 0.001],
            "translate": [100000, 200000, 0],
        },
        "CityObjects": {
            "c1": {
                "type": "Building",
                "geometry": [
                    {
                        "type": "Solid",
                        "lod": "2",
                        "boundaries": [
                            [[[i for i in ring[0]]] for ring in TOPO]
                        ],
                    }
                ],
            }
        },
        "vertices": [
            [int(round(c * 1000)) for c in p] for p in box(0, 0, 0, 2, 2, 2)
        ],
    }
    cm = cityjson.CityJSON(j=j)
    assert volume.calculate_solid_volume(cm) == {"input/c1/0": pytest.approx(8.0)}


def test_workorder_json_fixtures(data_dir):
    base = os.path.join(data_dir, "volume")
    wo = volume.load_workorder(os.path.join(base, "workorder.json"))
    assert wo["tolerance"] == 0.001
    assert wo["duplicates"][0]["model"] == "DUP"

    cm1 = cityjson.CityJSON(
        file=open(os.path.join(base, "P1.city.json"), "r")
    )
    cm2 = cityjson.CityJSON(
        file=open(os.path.join(base, "P2.city.json"), "r")
    )
    cm_s = cityjson.CityJSON(
        file=open(os.path.join(base, "S.city.json"), "r")
    )
    cm_dup = cityjson.CityJSON(
        file=open(os.path.join(base, "DUP.city.json"), "r")
    )
    report = volume.audit_volume(
        {"P1": cm1, "P2": cm2, "S": cm_s, "DUP": cm_dup}, wo
    )
    assert report["totals"]["approved_solid_volume"] == pytest.approx(23.0)
    assert report["totals"]["duplicate_excluded_volume"] == pytest.approx(8.0)


def test_workorder_csv_rows(data_dir):
    base = os.path.join(data_dir, "volume")
    wo = volume.load_workorder(os.path.join(base, "workorder.csv"))
    assert wo["tolerance"] is None
    assert wo["boundaries"][0]["connected_area"] == "4.0"
    assert wo["boundaries"][0]["approved"] == "true"

    cm1 = cityjson.CityJSON(file=open(os.path.join(base, "P1.city.json"), "r"))
    cm2 = cityjson.CityJSON(file=open(os.path.join(base, "P2.city.json"), "r"))
    report = volume.audit_volume(
        {"P1": cm1, "P2": cm2}, wo, tolerance=0.001
    )
    assert report["boundaries"][0]["status"] == "approved"
    assert report["bodies"][0]["volume"] == pytest.approx(16.0)
    assert report["bodies"][0]["shared_area_removed"] == pytest.approx(4.0)

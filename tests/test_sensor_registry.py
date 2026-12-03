# -*- coding: utf-8 -*-
"""Verification for the sensor BER re-registration handover tool.

These tests build the canonical cabinet described by the task brief (the same
scenarios shipped under ``examples/sensor-cabinet/``) and assert the
adjudication rules, the python-asn1 original byte boundaries, the dual
interpretation preservation, the conflict report and the one-pass reader.
"""

from __future__ import absolute_import

import io
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _path in (str(ROOT), str(ROOT / "src")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import asn1  # noqa: E402
from asn1.core import Decoder  # noqa: E402

from sensor_registry.builder import (  # noqa: E402
    build_box,
    sensor_record,
    write_example_package,
)
from sensor_registry.cli import main as cli_main  # noqa: E402
from sensor_registry.manifest import load_package  # noqa: E402
from sensor_registry.analyzer import (  # noqa: E402
    DECISION_AMBIGUOUS,
    DECISION_CONFIRMED,
    analyze_package,
    analyze_roll,
)
from sensor_registry.boundary import walk_roll  # noqa: E402
from sensor_registry.oidcodec import decode_oid_arcs, longest_oid_prefix  # noqa: E402
from sensor_registry.report import render_markdown  # noqa: E402


@pytest.fixture()
def package_dir(tmp_path):
    return write_example_package(str(tmp_path / "cabinet"))


@pytest.fixture()
def package(package_dir):
    return load_package(str(package_dir))


@pytest.fixture()
def report(package):
    return analyze_package(package)


def _box(report, box_id):
    for box in report.boxes:
        if box.box_id == box_id:
            return box
    raise KeyError(box_id)


def _roll(package):
    return package.roll_path.read_bytes()


# ---------------------------------------------------------------------------
# OID arc truth (including the multi-byte first-arc-pair case)
# ---------------------------------------------------------------------------

def test_oid_arc_sequences_match_python_asn1():
    assert decode_oid_arcs(bytes.fromhex("2b0601")) == (1, 3, 6, 1)
    assert decode_oid_arcs(bytes.fromhex("2b060b")) == (1, 3, 6, 11)
    # First two arcs 2.88 combine to 168 -> multi-byte base-128 head 81 28.
    assert decode_oid_arcs(bytes.fromhex("81280601")) == (2, 88, 6, 1)
    # Single content byte 0x2a -> sub-identifier 42 -> arcs 1.2.
    assert decode_oid_arcs(bytes.fromhex("2a")) == (1, 2)

    # Cross-check against python-asn1's public Decoder on wrapped TLVs.
    for content, dotted in [("2b0601", "1.3.6.1"), ("2b060b", "1.3.6.11"),
                            ("81280601", "2.88.6.1"), ("2a", "1.2")]:
        tlv = bytes([0x06, len(bytes.fromhex(content))]) + bytes.fromhex(content)
        tag, value = Decoder(tlv).read()
        assert tag.nr == asn1.Numbers.ObjectIdentifier
        assert value == dotted


def test_longest_valid_arc_prefix_wins_and_is_template_scoped():
    prefixes = [
        ((1, 3, 6), "family-136"),
        ((1, 3, 6, 1), "leaf-1361"),
        ((2, 88, 6), "family-2886"),
    ]
    assert longest_oid_prefix((1, 3, 6, 1), prefixes)[1] == "leaf-1361"
    assert longest_oid_prefix((1, 3, 6, 11), prefixes)[1] == "family-136"
    assert longest_oid_prefix((2, 88, 6, 1), prefixes)[1] == "family-2886"
    assert longest_oid_prefix((9, 9), prefixes) is None


# ---------------------------------------------------------------------------
# Whole-cabinet shape
# ---------------------------------------------------------------------------

def test_cabinet_summary_matches_designed_scenarios(report):
    assert report.summary == {
        "boxes_total": 5,
        "boxes_confirmed": 4,
        "boxes_ambiguous": 1,
        "boxes_disputed": 0,
        "records_total": 8,
        "records_registered": 5,
        "records_pending": 2,
        "records_conflict_held": 1,
        "conflicts_total": 1,
        "attestations_total": 6,
    }
    assert report.read_passes == 1
    assert len(report.roll_sha256) == 64


def test_all_record_bodies_survive(report):
    expected_bodies = {
        "BOX-A-SIGNED-SECOND": {1: b"BODY-A1-0001", 2: b"BODY-A2-0002"},
        "BOX-B-UNSIGNED-DUAL": {1: b"BODY-B1-0003", 2: b"BODY-B2-0004"},
        "BOX-C-CONFLICT-VISA": {1: b"BODY-C1-0010", 2: b"BODY-C2-0011"},
        "BOX-D-MULTIBYTE-OID": {1: b"BODY-D1-0020"},
        "BOX-E-PLAIN-INTEGER": {1: b"BODY-E1-0030"},
    }
    for box in report.boxes:
        for record in box.records:
            assert record.body_hex is not None
            assert bytes.fromhex(record.body_hex) == expected_bodies[box.box_id][record.seq]
            body_range = record.body_window["tlv_range"]
            assert record.body_window["tag_hex"] == "04"
            assert body_range["length"] == 2 + len(expected_bodies[box.box_id][record.seq])


# ---------------------------------------------------------------------------
# BOX-A: signature on the second record propagates OID version to both
# ---------------------------------------------------------------------------

def test_box_a_second_signature_adjudicates_whole_box_as_oid(package, report):
    roll = _roll(package)
    box = _box(report, "BOX-A-SIGNED-SECOND")
    assert box.decision == DECISION_CONFIRMED
    assert box.adopted_version == "OID_IMPLICIT"
    assert len(box.decision_basis) == 1
    basis = box.decision_basis[0]
    assert basis["seq"] == 2
    assert basis["signed_object_number"] == "1.3.6.11"
    assert basis["signature_role"] == "explicit_version_control"

    by_seq = {r.seq: r for r in box.records}
    assert set(by_seq) == {1, 2}
    for seq, oid, entry in [
        (1, "1.3.6.1", "REG-OLD-SENSOR-1.3.6.1"),
        (2, "1.3.6.11", "REG-OLD-SENSOR-1.3.6.11"),
    ]:
        record = by_seq[seq]
        assert record.status == "registered"
        assert record.adopted_version == "OID_IMPLICIT"
        assert record.object_number == oid
        assert record.registration.entry_id == entry
        # The integer alternative is still computed and retained in readings.
        assert record.readings["INTEGER"].object_number in ("2819585", "2819595")

    # Exact original tag windows verified against the roll bytes.
    rec1_window = by_seq[1].shared_window["tlv_range"]
    rec2_window = by_seq[2].shared_window["tlv_range"]
    assert (rec1_window["start"], rec1_window["end"]) == (9, 14)
    assert roll[9:14] == bytes.fromhex("87032b0601")
    assert (rec2_window["start"], rec2_window["end"]) == (33, 38)
    assert roll[33:38] == bytes.fromhex("87032b060b")

    # VC sits after the inner EOC and before the outer box EOC.
    inner = box.records_inner_window
    outer = box.outer_window
    assert inner["eoc_range"] == {"start": 52, "end": 54, "length": 2}
    vc_container = box.attestations[0].container_window["tlv_range"]
    assert vc_container["start"] == 54
    assert roll[52:54] == b"\x00\x00"
    assert outer["eoc_range"] == {"start": 66, "end": 68, "length": 2}
    assert roll[66:68] == b"\x00\x00"
    signed_value = box.attestations[0].value_window["tlv_range"]
    assert roll[signed_value["start"]:signed_value["end"]] == bytes.fromhex("06032b060b")


# ---------------------------------------------------------------------------
# BOX-B: no signature -> both interpretations preserved, no version pick
# ---------------------------------------------------------------------------

def test_box_b_preserves_both_true_interpretations(package, report):
    box = _box(report, "BOX-B-UNSIGNED-DUAL")
    assert box.decision == DECISION_AMBIGUOUS
    assert box.adopted_version is None
    assert box.decision_basis == []
    assert box.attestations == []

    by_seq = {r.seq: r for r in box.records}
    expected = {
        1: ("2b0601", "1.3.6.1", "REG-OLD-SENSOR-1.3.6.1", "2819585", "REG-INT-LEGACY-28195"),
        2: ("2b060b", "1.3.6.11", "REG-OLD-SENSOR-1.3.6.11", "2819595", "REG-INT-LEGACY-28195"),
    }
    for seq, (hex_payload, oid, oid_entry, int_text, int_entry) in expected.items():
        record = by_seq[seq]
        assert record.status == "pending_dual_interpretation"
        assert record.adopted_version is None
        assert record.object_number is None
        assert record.content_hex == hex_payload
        oid_reading = record.readings["OID_IMPLICIT"]
        int_reading = record.readings["INTEGER"]
        assert oid_reading.object_number == oid
        assert oid_reading.registration.entry_id == oid_entry
        assert int_reading.object_number == int_text
        assert int_reading.registration.entry_id == int_entry
        # Both windows are the same original tag occurrence.
        assert record.shared_window["tag_hex"] == "87"


def test_engine_never_selects_version_by_registration_hit_count(tmp_path):
    """Even when OID yields far more registration hits, an unsigned box stays
    ambiguous and both readings survive."""
    roll = build_box(
        [
            sensor_record(1, bytes.fromhex("2b0601"), b"BODY-X1"),
            sensor_record(2, bytes.fromhex("2b060b"), b"BODY-X2"),
        ],
        [],
    )
    pkg_dir = tmp_path / "biased"
    pkg_dir.mkdir()
    (pkg_dir / "cabinet.ber").write_bytes(roll)
    manifest = {
        "cabinet_id": "BIASED",
        "roll_file": "cabinet.ber",
        "board_versions": {
            "OID_IMPLICIT": {"label": "oid", "content_kind": "oid",
                             "template": "oid-tpl", "vc_value_kind": "oid"},
            "INTEGER": {"label": "int", "content_kind": "integer",
                        "template": "int-tpl", "vc_value_kind": "integer"},
        },
        "boxes": [{"box_id": "B1", "ordinal": 1,
                   "allowed_versions": ["OID_IMPLICIT", "INTEGER"]}],
        # OID template has a hit for every record (two exact leaf prefixes +
        # a broad prefix); the integer template is intentionally empty.
        "registration": [
            {"template": "oid-tpl", "prefix": [1, 3, 6, 1], "entry_id": "O1"},
            {"template": "oid-tpl", "prefix": [1, 3, 6, 11], "entry_id": "O2"},
            {"template": "oid-tpl", "prefix": [1, 3, 6], "entry_id": "O3"},
        ],
    }
    (pkg_dir / "package.json").write_text(json.dumps(manifest), encoding="utf-8")
    pkg = load_package(str(pkg_dir))
    report = analyze_roll(roll, pkg)
    box = report.boxes[0]
    assert box.decision == DECISION_AMBIGUOUS
    assert box.adopted_version is None
    for record in box.records:
        assert record.readings["OID_IMPLICIT"].registration is not None
        assert record.readings["INTEGER"].registration is None
        assert record.status == "pending_dual_interpretation"


# ---------------------------------------------------------------------------
# BOX-C: conflicting extra visa vs explicit tail VC
# ---------------------------------------------------------------------------

def test_box_c_conflict_reports_original_seq_true_range_sources(package, report):
    roll = _roll(package)
    box = _box(report, "BOX-C-CONFLICT-VISA")
    assert box.decision == DECISION_CONFIRMED
    assert box.adopted_version == "OID_IMPLICIT"  # explicit VC still certifies the version

    assert len(report.conflicts) == 1
    conflict = report.conflicts[0]
    assert conflict.box_id == "BOX-C-CONFLICT-VISA"
    assert conflict.seq == 2
    window = conflict.disputed_record_window["tlv_range"]
    assert (window["start"], window["end"]) == (157, 162)
    assert roll[157:162] == bytes.fromhex("87032b060b")
    assert conflict.content_hex == "2b060b"

    roles = {source.role: source for source in conflict.sources}
    assert set(roles) == {"explicit_version_control", "extra_attestation_visa"}
    explicit = roles["explicit_version_control"]
    visa = roles["extra_attestation_visa"]
    assert explicit.value_text == "1.3.6.11"
    assert visa.value_text == "1.3.6.99"
    assert explicit.signed_hex == "06032b060b"
    assert visa.signed_hex == "06032b0663"
    assert "BOX-C-CONFLICT-VISA" in explicit.source_path
    assert "BOX-C-CONFLICT-VISA" in visa.source_path
    # Source byte windows slice back to the exact signed TLVs in the roll.
    ev = explicit.value_window["tlv_range"]
    vv = visa.value_window["tlv_range"]
    assert roll[ev["start"]:ev["end"]] == bytes.fromhex("06032b060b")
    assert roll[vv["start"]:vv["end"]] == bytes.fromhex("06032b0663")
    assert explicit.container_window["tag_hex"] == "ac"
    assert visa.container_window["tag_hex"] == "ad"

    by_seq = {r.seq: r for r in box.records}
    assert by_seq[1].status == "registered"
    assert by_seq[2].status == "conflict_held"
    assert by_seq[2].dispute_seq == 2


def test_neighbour_boxes_continue_to_register_despite_conflict(report):
    for box_id, adopted in [
        ("BOX-A-SIGNED-SECOND", "OID_IMPLICIT"),
        ("BOX-D-MULTIBYTE-OID", "OID_IMPLICIT"),
        ("BOX-E-PLAIN-INTEGER", "INTEGER"),
    ]:
        box = _box(report, box_id)
        assert box.decision == DECISION_CONFIRMED
        assert box.adopted_version == adopted
        assert all(r.status == "registered" for r in box.records)
    # The ambiguous neighbour is untouched by the conflict.
    assert _box(report, "BOX-B-UNSIGNED-DUAL").decision == DECISION_AMBIGUOUS


# ---------------------------------------------------------------------------
# BOX-D multi-byte OID head + longest prefix; BOX-E ordinary integer
# ---------------------------------------------------------------------------

def test_box_d_multibyte_oid_uses_longest_prefix_and_indefinite_vc(report):
    box = _box(report, "BOX-D-MULTIBYTE-OID")
    assert box.adopted_version == "OID_IMPLICIT"
    record = box.records[0]
    assert record.content_hex == "81280601"
    assert record.object_number == "2.88.6.1"
    assert record.registration.entry_id == "REG-LONGARC-2.88.6.1"
    assert record.registration.match_type == "longest_arc_prefix"
    # The indefinite VC container is bounded by its own EOC.
    vc = box.attestations[0].container_window
    assert vc["indefinite"] is True
    assert vc["eoc_range"] is not None
    assert box.decision_basis[0]["signed_object_number"] == "2.88.6.1"


def test_box_e_plain_integer_adjudicated_by_integer_signature(report):
    box = _box(report, "BOX-E-PLAIN-INTEGER")
    assert box.decision == DECISION_CONFIRMED
    assert box.adopted_version == "INTEGER"
    record = box.records[0]
    assert record.content_hex == "2a"
    assert record.object_number == "42"
    assert record.registration.entry_id == "REG-INT-0042"
    assert record.registration.match_type == "numeric_exact"
    # The same window's OID reading is 1.2 and carries no OID-template entry.
    oid_reading = record.readings["OID_IMPLICIT"]
    assert oid_reading.object_number == "1.2"
    assert oid_reading.registration is None
    assert box.decision_basis[0]["signed_object_number"] == "42"


# ---------------------------------------------------------------------------
# python-asn1 boundary fidelity and single-pass streaming
# ---------------------------------------------------------------------------

def test_walker_reuses_python_asn1_tag_boundaries(package):
    roll = _roll(package)
    walker = walk_roll(roll)
    assert isinstance(walker.decoder, Decoder)
    # The walker's first root tag is exactly what python-asn1's own decoder
    # returns for the first bytes of the roll.
    reference = Decoder(roll)
    reference_tag = reference._decode_tag()
    assert walker.roots[0].tag == reference_tag
    assert walker.roots[0].tag_range.slice(roll).hex() == "e1"


class _CountingStream(io.BytesIO):
    def __init__(self, data):
        super().__init__(data)
        self.seek_calls = 0
        self.bytes_read = 0

    def seek(self, *args, **kwargs):
        self.seek_calls += 1
        return super().seek(*args, **kwargs)

    def read(self, size=-1):
        chunk = super().read(size)
        self.bytes_read += len(chunk or b"")
        return chunk


def test_reader_consumes_roll_once_sequentially_without_seek():
    from sensor_registry.builder import build_cabinet_bytes
    from sensor_registry.boundary import BoundaryWalker
    data = build_cabinet_bytes()
    stream = _CountingStream(data)
    walker = BoundaryWalker(data, stream=stream)
    roots = walker.walk()
    assert len(roots) == 5
    assert stream.seek_calls == 0
    assert stream.bytes_read == len(data)


def test_boundary_tree_matches_python_asn1_full_decode(package):
    """Every shared tag window must be a real TLV that python-asn1 can decode
    through its public API with the expected tag number."""
    roll = _roll(package)
    walker = walk_roll(roll)
    shared_nodes = []
    from sensor_registry.boundary import iter_nodes, tag_matches
    for root in walker.roots:
        for node in iter_nodes(root):
            if node.kind == "tlv" and tag_matches(node.tag, package.grammar["shared_tag"]):
                shared_nodes.append(node)
    assert len(shared_nodes) == 8
    for node in shared_nodes:
        tlv_bytes = node.tlv_range.slice(roll)
        tag, _value = Decoder(tlv_bytes).read()
        assert int(tag.nr) == 7
        assert tag.cls.value == 0x80


# ---------------------------------------------------------------------------
# CLI and report artifact
# ---------------------------------------------------------------------------

def test_cli_demo_analyze_inspect_and_markdown(tmp_path, capsys):
    demo_dir = tmp_path / "demo"
    assert cli_main(["demo", "--out", str(demo_dir)]) == 0
    assert (demo_dir / "cabinet.ber").exists()
    assert (demo_dir / "package.json").exists()
    assert (demo_dir / "report.json").exists()
    assert (demo_dir / "report.md").exists()

    out_dir = tmp_path / "out"
    assert cli_main(["analyze", str(demo_dir), "--out", str(out_dir)]) == 0
    report_json = json.loads((out_dir / "report.json").read_text(encoding="utf-8"))
    assert report_json["summary"]["boxes_total"] == 5

    assert cli_main(["inspect", str(demo_dir / "cabinet.ber")]) == 0
    captured = capsys.readouterr()
    assert "private:1/C" in captured.out

    md = (out_dir / "report.md").read_text(encoding="utf-8")
    for token in [
        "BOX-A-SIGNED-SECOND", "采用版：OID_IMPLICIT", "箱版待证",
        "BOX-C-CONFLICT-VISA", "seq=2",
        "[157,162)", "1.3.6.99", "2.88.6.1", "REG-INT-0042",
        "两种真实解释",
    ]:
        assert token in md


def test_render_markdown_lists_each_box_version_window_and_entry(report):
    md = render_markdown(report)
    assert "每箱" not in md  # sanity: renderer produced the real report
    assert md.count("## BOX-") == 5
    assert "REG-OLD-SENSOR-1.3.6.1" in md
    assert "REG-LONGARC-2.88.6.1" in md
    assert "REG-INT-0042" in md
    assert "冲突汇总" in md

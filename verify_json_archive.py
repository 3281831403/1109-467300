#!/usr/bin/env python3
"""End-to-end verification for the GSB1109-PERSONAL-59377 JSON archive task.

This script is the reproducible acceptance harness for the calibration-bench
JSON parameter archive implemented in ``f90nml/jsonarchive.py``.  It:

1. builds the headline scenario (station 0 = complex ``response``, station 2 =
   real ``[1.0, 0.0]`` array at the same path, station 1 unrecorded) and packs
   it into the new JSON archive;
2. round-trips the archive through JSON and through native namelist export,
   checking the three station cases, the zero first index, and a sparse
   multidimensional complex array with explicit per-axis starts;
3. fabricates the two legacy product batches (plain dict; ``todict``
   complex-pair output with variable-level markers and physical indices) and
   migrates them;
4. runs the pending-evidence (待补证) policy on an archive containing a bare
   ``[1, 0]`` entry with no type evidence, then demonstrates the 补证 decision
   workflow;
5. checks the migrator against the repository's own ``tests/types.json`` and
   ``tests/vector.json`` legacy products;
6. exercises the ``python -m f90nml.jsonarchive`` CLI.

All generated parameters land in ``deliverables/``.  A machine-readable
report is written to ``deliverables/verification_report.json``.  Exit code is
0 only when every check passes.

Run with either::

    .venv/bin/python verify_json_archive.py
    python3 verify_json_archive.py
"""
from __future__ import print_function

import json
import os
import subprocess
import sys
import traceback

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

import f90nml  # noqa: E402
import f90nml.jsonarchive as ja  # noqa: E402

DELIV = os.path.join(ROOT, "deliverables")
LEGACY_DIR = os.path.join(DELIV, "legacy")
REPORT_PATH = os.path.join(DELIV, "verification_report.json")

# ---------------------------------------------------------------------------
# Scenario source: the exact station / multidim-complex case from the task.
# All complex literals use parser-safe positive imaginary parts.
# ---------------------------------------------------------------------------
SCENARIO_NML = """\
&calib
    station(0)%response = (1.0, 0.0)
    station(2)%response = 1.0, 0.0
    cube(-1, 0) = (1.0, 2.0)
    cube(0, 1) = (3.0, 4.0)
    cube(1, 2) = (5.0, 6.0)
    cube(-1, 2) = (7.0, 8.0)
    gain = 2.5
    label = "bench-A"
/
"""

# Expected physical cells of the multidimensional complex cube.
CUBE_START = [-1, 0]
CUBE_EXTENT = [3, 3]
CUBE_CELLS = {
    (-1, 0): (1.0, 2.0),
    (0, 1): (3.0, 4.0),
    (1, 2): (5.0, 6.0),
    (-1, 2): (7.0, 8.0),
}
CUBE_GRID = [
    (CUBE_START[0] + a, CUBE_START[1] + b)
    for a in range(CUBE_EXTENT[0])
    for b in range(CUBE_EXTENT[1])
]
CUBE_UNASSIGNED = sorted(set(CUBE_GRID) - set(CUBE_CELLS))


class Report(object):
    def __init__(self):
        self.checks = []

    def check(self, name, condition, detail=""):
        ok = bool(condition)
        self.checks.append({"name": name, "ok": ok, "detail": str(detail)})
        print("[{0}] {1}{2}".format(
            "PASS" if ok else "FAIL", name,
            (" -- " + str(detail)) if detail and not ok else ""))
        return ok

    def run(self, name, fn):
        try:
            result = fn()
            if result is False:
                self.checks.append({"name": name, "ok": False,
                                    "detail": "check returned False"})
                print("[FAIL] {0}".format(name))
                return False
            self.checks.append({"name": name, "ok": True, "detail": ""})
            print("[PASS] {0}".format(name))
            return True
        except Exception as exc:  # noqa: BLE001
            self.checks.append({
                "name": name, "ok": False,
                "detail": "{0}: {1}\n{2}".format(
                    type(exc).__name__, exc, traceback.format_exc())})
            print("[FAIL] {0}: {1}: {2}".format(name, type(exc).__name__, exc))
            return False

    def write(self):
        passed = sum(1 for c in self.checks if c["ok"])
        report = {
            "task": "GSB1109-PERSONAL-59377",
            "schema": ja.SCHEMA,
            "total": len(self.checks),
            "passed": passed,
            "failed": len(self.checks) - passed,
            "all_passed": passed == len(self.checks),
            "checks": self.checks,
        }
        os.makedirs(DELIV, exist_ok=True)
        with open(REPORT_PATH, "w", encoding="utf-8") as handle:
            json.dump(report, handle, indent=2, ensure_ascii=False)
            handle.write("\n")
        return report


def write_json(path, obj):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(obj, handle, indent=2, ensure_ascii=False)
        handle.write("\n")


def cube_signature(doc, group="calib", var="cube"):
    node = doc["groups"][group]["entries"][var]
    return {
        "start": list(node["start"]),
        "extent": list(node["extent"]),
        "cells": {tuple(cell["i"]): cell["v"] for cell in node["cells"]},
    }


def cube_parts(sig):
    return {
        index: (cell["re"], cell["im"])
        for index, cell in sig["cells"].items()
        if ja.is_envelope(cell, ja.TAG_COMPLEX)
    }


def main():
    report = Report()
    os.makedirs(LEGACY_DIR, exist_ok=True)

    # ------------------------------------------------------------------
    # 1. Pack the headline scenario from f90nml-read namelist text.
    # ------------------------------------------------------------------
    nml_src = f90nml.reads(SCENARIO_NML)
    scenario_nml_path = os.path.join(DELIV, "calib_stations.nml")
    with open(scenario_nml_path, "w", encoding="utf-8") as handle:
        handle.write(SCENARIO_NML)

    doc = ja.nml_to_archive(
        nml_src,
        source={"kind": "f90nml-namelist",
                "file": "calib_stations.nml",
                "task": "GSB1109-PERSONAL-59377"})
    archive_path = os.path.join(DELIV, "calib_archive.json")
    ja.dump_archive(doc, archive_path)

    # The artifact must be ordinary JSON both on disk and after reload.
    with open(archive_path, encoding="utf-8") as handle:
        on_disk = json.load(handle)
    report.check("archive-file-is-plain-json",
                 on_disk.get("schema") == ja.SCHEMA,
                 "calib_archive.json loads with stdlib json")
    report.check("archive-doc-is-json-native",
                 json.loads(json.dumps(doc)) == doc,
                 "all envelopes/values survive json dumps/loads")

    arc = ja.ParamArchive.load(archive_path)

    # ------------------------------------------------------------------
    # 2. Headline station 0 / 1 / 2 three-case preservation.
    # ------------------------------------------------------------------
    station_node = arc.entry_node("calib", "station")
    report.check("station-array-start-index-is-zero",
                  arc.start_index("calib", "station") == [0]
                  and station_node["start"] == [0],
                  "start_index={0} envelope start={1}".format(
                      arc.start_index("calib", "station"),
                      station_node["start"]))

    station_indices = sorted(i for i, _ in arc.cells("calib", "station"))
    report.check("station-records-are-0-and-2-only",
                 station_indices == [(0,), (2,)],
                 "physical station indices={0}".format(station_indices))

    st0_response = arc.cell("calib", "station", 0)["response"]
    report.check(
        "station-0-response-is-complex-1-plus-0i",
        isinstance(st0_response, complex)
        and (st0_response.real, st0_response.imag) == (1.0, 0.0),
        repr(st0_response))

    st2_response = arc.cell("calib", "station", 2)["response"]
    report.check(
        "station-2-response-is-real-array-1-0",
        isinstance(st2_response, list)
        and st2_response == [1.0, 0.0]
        and all(isinstance(v, float) for v in st2_response)
        and not any(isinstance(v, complex) for v in st2_response),
        repr(st2_response))

    missing_station = False
    missing_detail = ""
    try:
        arc.cell("calib", "station", 1)
    except KeyError as exc:
        missing_station = True
        missing_detail = str(exc)
    report.check("station-1-has-no-record", missing_station, missing_detail)

    nml_back = arc.to_nml()
    station_tree = nml_back["calib"]["station"]
    report.check(
        "reconstructed-namelist-keeps-station-hole",
        isinstance(station_tree, list) and len(station_tree) == 3
        and station_tree[0] is not None
        and station_tree[1] is None
        and station_tree[2] is not None
        and isinstance(station_tree[0]["response"], complex)
        and station_tree[2]["response"] == [1.0, 0.0]
        and nml_back["calib"].start_index["station"] == [0],
        "tree={0}".format([
            None if s is None else dict(s) for s in station_tree]))

    groups_roundtrip = ja.nml_to_archive(arc.to_nml())["groups"]
    report.check("archive-decode-encode-groups-lossless",
                 groups_roundtrip == doc["groups"],
                 "archive -> Namelist -> archive group nodes identical")

    # ------------------------------------------------------------------
    # 3. Multidimensional complex array with explicit per-axis starts and
    #    unassigned cells; verify against explicit-cell namelist export and
    #    against f90nml's own writer.
    # ------------------------------------------------------------------
    cube_node = arc.entry_node("calib", "cube")
    report.check(
        "cube-declares-each-real-axis-start",
        cube_node["rank"] == 2 and cube_node["start"] == CUBE_START
        and cube_node["extent"] == CUBE_EXTENT,
        "start={0} extent={1}".format(cube_node["start"],
                                      cube_node["extent"]))

    cube_sig = cube_signature(doc)
    cube_actual = cube_parts(cube_sig)
    report.check("cube-assigned-physical-cells-and-complex-parts",
                 cube_actual == CUBE_CELLS,
                 "recovered={0}".format(cube_actual))

    assigned = set(cube_sig["cells"].keys())
    unassigned = sorted(set(CUBE_GRID) - assigned)
    report.check("cube-unassigned-grid-cells-match",
                 unassigned == CUBE_UNASSIGNED,
                 "unassigned={0}".format(unassigned))

    # 3a. Explicit-cell native namelist export -> f90nml re-read -> archive.
    roundtrip_nml_path = os.path.join(DELIV, "calib_roundtrip.nml")
    arc.write_nml(roundtrip_nml_path)
    with open(roundtrip_nml_path, encoding="utf-8") as handle:
        emitted_text = handle.read()
    report.check("exported-nml-uses-explicit-physical-indices",
                 "cube(-1,0) = (1.0, 2.0)" in emitted_text
                 and "station(0)%response = (1.0, 0.0)" in emitted_text
                 and "station(2)%response = 1.0, 0.0" in emitted_text,
                 "explicit station/cube index lines present")

    nml_rt = f90nml.read(roundtrip_nml_path)
    doc_rt = ja.nml_to_archive(nml_rt)
    rt_cube = cube_signature(doc_rt)
    report.check(
        "explicit-nml-roundtrip-cube-cells-complex-holes",
        cube_parts(rt_cube) == CUBE_CELLS
        and sorted(set(CUBE_GRID) - set(rt_cube["cells"].keys()))
        == CUBE_UNASSIGNED
        and rt_cube["start"] == CUBE_START,
        "rt start={0} parts={1}".format(rt_cube["start"], cube_parts(rt_cube)))

    rt_station = doc_rt["groups"]["calib"]["entries"]["station"]
    rt_station_indices = sorted(tuple(c["i"]) for c in rt_station["cells"])
    rt_st0 = rt_station["cells"][0]["v"]["fields"]["response"]
    rt_st2_cell = [c for c in rt_station["cells"]
                   if tuple(c["i"]) == (2,)][0]["v"]["fields"]["response"]
    rt_st2_pairs = [c["v"] for c in rt_st2_cell["cells"]]
    report.check(
        "explicit-nml-roundtrip-station-three-cases",
        rt_station_indices == [(0,), (2,)]
        and ja.is_envelope(rt_st0, ja.TAG_COMPLEX)
        and (rt_st0["re"], rt_st0["im"]) == (1.0, 0.0)
        and ja.is_envelope(rt_st2_cell, ja.TAG_ARRAY)
        and [n for n in rt_st2_pairs] == [1.0, 0.0],
        "indices={0}".format(rt_station_indices))

    # 3b. f90nml's own Namelist.write path (reconstructed object model).
    f90nml_writer_path = os.path.join(DELIV, "calib_f90nml_writer.nml")
    arc.to_nml().write(f90nml_writer_path, force=True)
    nml_fw = f90nml.read(f90nml_writer_path)
    doc_fw = ja.nml_to_archive(nml_fw)
    fw_cube = cube_signature(doc_fw)
    report.check(
        "f90nml-writer-roundtrip-cube-and-stations",
        cube_parts(fw_cube) == CUBE_CELLS
        and sorted(set(CUBE_GRID) - set(fw_cube["cells"].keys()))
        == CUBE_UNASSIGNED
        and ja.nml_to_archive(f90nml.read(
            f90nml_writer_path))["groups"]["calib"]["start_index"]
        == {"station": [0], "cube": [-1, 0]},
        "f90nml writer preserves cells/holes/starts")

    # ------------------------------------------------------------------
    # 4. Legacy batch A: plain dictionaries (no markers / metadata).
    # ------------------------------------------------------------------
    plain_legacy = {
        "plain_bench": {
            "mode": "calibrate",
            "gain": 3.25,
            "enabled": True,
            "count": 7,
            "zero_based_vec": [10, 20, 30],
            "nested_cfg": {
                "offset": -0.5,
                "channels": [1, 2, 3, 4],
            },
        }
    }
    plain_path = os.path.join(LEGACY_DIR, "legacy_plain_params.json")
    write_json(plain_path, plain_legacy)
    report.check("legacy-plain-dialect-detected",
                 ja.detect_dialect(plain_legacy) == "plain")

    plain_migrated_path = os.path.join(DELIV, "migrated_plain.json")
    plain_pending_path = os.path.join(DELIV, "pending_plain.json")
    plain_archive = ja.migrate_legacy_file(
        plain_path, plain_migrated_path, plain_pending_path)
    par = ja.ParamArchive(plain_archive)
    plain_vec = par.cells("plain_bench", "zero_based_vec")
    plain_cfg = par.value("plain_bench", "nested_cfg")
    report.check(
        "legacy-plain-all-items-recovered-zero-based",
        par.pending == []
        and par.value("plain_bench", "mode") == "calibrate"
        and par.value("plain_bench", "gain") == 3.25
        and par.value("plain_bench", "enabled") is True
        and par.value("plain_bench", "count") == 7
        and [i for i, _ in plain_vec] == [(0,), (1,), (2,)]
        and [v for _, v in plain_vec] == [10, 20, 30]
        and plain_cfg["offset"] == -0.5
        and plain_cfg["channels"] == [1, 2, 3, 4],
        "vec={0} cfg={1}".format(plain_vec, plain_cfg))

    # ------------------------------------------------------------------
    # 5. Legacy batch B: todict(complex_tuple=True) marked pair output with
    #    variable-level _complex markers and original physical indices.
    # ------------------------------------------------------------------
    marked_legacy = {
        "calib": {
            # Same station 0/2 path pattern as the new scenario, in the
            # legacy todict shape: station[0] carries its own _complex marker.
            "station": [
                {"response": [1.0, 0.0], "_complex": ["response"]},
                None,
                {"response": [1.0, 0.0]},
            ],
            # Multidimensional complex array in pair-pair tree form, with
            # the group-level variable marker and per-axis physical starts.
            "cube": [
                [[1.0, 2.0], None, None],
                [None, [3.0, 4.0], None],
                [[7.0, 8.0], None, [5.0, 6.0]],
            ],
            "phase": [0.5, 1.5],
            "indexed_reals": [10, 20],
            "_complex": ["cube", "phase"],
            "_start_index": {
                "station": [0],
                "cube": [-1, 0],
                "indexed_reals": [3],
            },
        }
    }
    marked_path = os.path.join(LEGACY_DIR, "legacy_todict_marked.json")
    write_json(marked_path, marked_legacy)
    report.check("legacy-marked-dialect-detected",
                 ja.detect_dialect(marked_legacy) == "marked")

    marked_migrated_path = os.path.join(DELIV, "migrated_marked.json")
    marked_pending_path = os.path.join(DELIV, "pending_marked.json")
    marked_archive = ja.migrate_legacy_file(
        marked_path, marked_migrated_path, marked_pending_path)
    mar = ja.ParamArchive(marked_archive)

    report.check("legacy-marked-no-pending", mar.pending == [],
                 "pending={0}".format(mar.pending))

    marked_station = marked_archive["groups"]["calib"]["entries"]["station"]
    new_station = doc["groups"]["calib"]["entries"]["station"]
    report.check(
        "legacy-marked-station-migrates-to-same-canonical-node",
        marked_station == new_station,
        "marker+physical indices prove station0 complex / station2 real array")

    marked_cube_sig = cube_signature(marked_archive)
    report.check(
        "legacy-marked-cube-migrates-cells-parts-holes-starts",
        cube_parts(marked_cube_sig) == CUBE_CELLS
        and marked_cube_sig["start"] == CUBE_START
        and sorted(set(CUBE_GRID) - set(marked_cube_sig["cells"].keys()))
        == CUBE_UNASSIGNED,
        "parts={0}".format(cube_parts(marked_cube_sig)))

    report.check(
        "legacy-marked-scalar-complex-and-indexed-reals",
        mar.value("calib", "phase") == complex(0.5, 1.5)
        and mar.cells("calib", "indexed_reals")
        == [((3,), 10), ((4,), 20)]
        and mar.start_index("calib", "indexed_reals") == [3],
        "phase={0} rows={1}".format(
            mar.value("calib", "phase"),
            mar.cells("calib", "indexed_reals")))

    # The migrated marked archive must itself be re-exportable to nml and
    # re-read by f90nml with identical cell semantics.
    marked_nml_path = os.path.join(DELIV, "migrated_marked.nml")
    mar.write_nml(marked_nml_path)
    marked_rt = ja.nml_to_archive(f90nml.read(marked_nml_path))
    report.check(
        "migrated-marked-archive-reexports-to-native-nml",
        cube_parts(cube_signature(marked_rt)) == CUBE_CELLS
        and [i for i, _ in
             ja.ParamArchive(marked_rt).cells("calib", "station")]
        == [(0,), (2,)],
        "legacy -> new archive -> nml -> f90nml verified")

    # ------------------------------------------------------------------
    # 6. Quarantine batch: bare [1, 0] with no type evidence.
    # ------------------------------------------------------------------
    quarantine_legacy = {
        "bench_q": {
            "ok_param": 42,
            "ok_float": 1.5,
            "ok_complex": [1.0, 2.0],
            "ok_array": [1, 2, 3],
            "tag": "q-batch-001",
            "mystery": [1, 0],
            "_complex": ["ok_complex"],
            "_start_index": {"ok_array": [0]},
        }
    }
    quarantine_path = os.path.join(LEGACY_DIR, "legacy_quarantine.json")
    write_json(quarantine_path, quarantine_legacy)

    quarantine_archive_path = os.path.join(DELIV, "migrated_quarantine.json")
    pending_report_path = os.path.join(DELIV, "pending_evidence.json")
    q_archive = ja.migrate_legacy_file(
        quarantine_path, quarantine_archive_path, pending_report_path)
    qar = ja.ParamArchive(q_archive)

    report.check("quarantine-one-pending-record",
                 len(qar.pending) == 1,
                 "pending={0}".format(qar.pending))
    if qar.pending:
        rec = qar.pending[0]
        reason_text = rec["reason"]
        report.check(
            "quarantine-record-identifies-entry-and-reason",
            rec["path"] == ["bench_q", "mystery"]
            and rec["dotted_path"] == "bench_q.mystery"
            and rec["raw"] == [1, 0]
            and rec["candidates"] == ["complex_scalar", "real_array"]
            and ("marker" in reason_text or "evidence" in reason_text)
            and "cannot be proven" in reason_text,
            json.dumps(rec, ensure_ascii=False))
    else:
        report.check("quarantine-record-identifies-entry-and-reason",
                     False, "no pending record")

    recovered = q_archive["groups"]["bench_q"]["entries"]
    report.check(
        "quarantine-preserves-all-other-recoverable-items",
        set(recovered.keys()) == {"ok_param", "ok_float", "ok_complex",
                                  "ok_array", "tag"}
        and qar.value("bench_q", "ok_param") == 42
        and qar.value("bench_q", "ok_float") == 1.5
        and qar.value("bench_q", "ok_complex") == complex(1.0, 2.0)
        and qar.value("bench_q", "ok_array") == [1, 2, 3]
        and qar.value("bench_q", "tag") == "q-batch-001"
        and "mystery" not in recovered,
        "recovered keys={0}".format(sorted(recovered.keys())))

    # 补证 workflow A: re-migrate with an explicit decision (complex).
    resolved_archive = ja.migrate_legacy(
        quarantine_legacy,
        decisions={"bench_q.mystery": "complex"},
        source={"kind": "legacy-migration-decision"})
    resolved_path = os.path.join(DELIV, "migrated_quarantine_resolved.json")
    ja.dump_archive(resolved_archive, resolved_path)
    rar = ja.ParamArchive(resolved_archive)
    report.check(
        "pending-evidence-resolution-as-complex",
        rar.pending == []
        and rar.value("bench_q", "mystery") == complex(1.0, 0.0),
        "mystery={0}".format(rar.value("bench_q", "mystery")))
    resolved_nml_path = os.path.join(DELIV, "quarantine_resolved.nml")
    rar.write_nml(resolved_nml_path)
    q_nml = f90nml.read(resolved_nml_path)
    report.check(
        "resolved-entry-reexports-to-native-nml",
        q_nml["bench_q"]["mystery"] == complex(1.0, 0.0),
        "re-parsed mystery={0!r}".format(q_nml["bench_q"]["mystery"]))

    # 补证 workflow B: post-hoc resolve_pending API as a real-array reading.
    q_post = ja.migrate_legacy(quarantine_legacy)
    pending_id = q_post["pending"][0]["id"]
    ja.resolve_pending(q_post, pending_id, "real_array")
    post_arc = ja.ParamArchive(q_post)
    report.check(
        "resolve-pending-api-as-real-array",
        q_post["pending"] == []
        and post_arc.value("bench_q", "mystery") == [1, 0]
        and post_arc.start_index("bench_q", "mystery") == [0]
        and q_post["resolutions"][0]["decision"] == "real_array",
        "mystery={0}".format(post_arc.value("bench_q", "mystery")))

    # ------------------------------------------------------------------
    # 7. Compatibility with the repository's own shipped legacy JSON products.
    # ------------------------------------------------------------------
    types_json = os.path.join(ROOT, "tests", "types.json")
    vector_json = os.path.join(ROOT, "tests", "vector.json")

    types_arc = ja.migrate_legacy(json.load(open(types_json, encoding="utf-8")))
    ta = ja.ParamArchive(types_arc)
    report.check(
        "upstream-tests-types-json-migrates",
        ta.pending == []
        and ta.value("types_nml", "v_complex") == complex(1.0, 2.0)
        and ta.value("types_nml", "v_integer") == 1
        and ta.value("types_nml", "v_logical") is True
        and ta.value("types_nml", "v_string") == "Hello",
        "v_complex={0}".format(ta.value("types_nml", "v_complex")))

    vector_obj = json.load(open(vector_json, encoding="utf-8"))
    vector_arc = ja.migrate_legacy(vector_obj)
    va = ja.ParamArchive(vector_arc)
    vc_cells = va.cells("vector_nml", "v_complex")
    vector_pending_paths = sorted(rec["dotted_path"]
                                   for rec in vector_arc["pending"])
    write_json(os.path.join(DELIV, "pending_upstream_vector.json"),
               vector_arc["pending"])
    report.check(
        "upstream-tests-vector-json-complex-array-migrates",
        [v for _, v in vc_cells] == [complex(1, 2), complex(3, 4),
                                      complex(5, 6)]
        and va.start_index("vector_nml", "v_start_zero") == [0]
        and va.value("vector_nml", "v_zero_adj") == [1, None, 3, 4],
        "v_complex={0}".format([v for _, v in vc_cells]))
    report.check(
        "upstream-vector-unmarked-pairs-listed-pending",
        vector_pending_paths == [
            "vector_nml.v_explicit_merge",
            "vector_nml.v_implicit_merge"],
        "pending={0}".format(vector_pending_paths))

    # ------------------------------------------------------------------
    # 8. CLI smoke tests (subprocess against the package in this workspace).
    # ------------------------------------------------------------------
    cli_pack_out = os.path.join(DELIV, "cli_pack.json")
    proc = subprocess.run(
        [sys.executable, "-m", "f90nml.jsonarchive", "pack",
         scenario_nml_path, cli_pack_out],
        cwd=ROOT, capture_output=True, text=True)
    report.check("cli-pack-exit-zero", proc.returncode == 0,
                 proc.stderr or proc.stdout)
    if proc.returncode == 0:
        cli_doc = json.load(open(cli_pack_out, encoding="utf-8"))
        report.check("cli-pack-archive-valid",
                     cli_doc.get("schema") == ja.SCHEMA
                     and "calib" in cli_doc["groups"])

    proc = subprocess.run(
        [sys.executable, "-m", "f90nml.jsonarchive", "info",
         archive_path, "--group", "calib", "--var", "cube",
         "--index", "-1,0"],
        cwd=ROOT, capture_output=True, text=True)
    report.check("cli-info-cell-query",
                 proc.returncode == 0
                 and '"re": 1.0' in proc.stdout
                 and '"im": 2.0' in proc.stdout,
                 proc.stderr or proc.stdout[:200])

    cli_migrated = os.path.join(DELIV, "cli_quarantine.json")
    cli_pending = os.path.join(DELIV, "cli_pending.json")
    proc = subprocess.run(
        [sys.executable, "-m", "f90nml.jsonarchive", "migrate",
         quarantine_path, cli_migrated, "--pending", cli_pending,
         "--decision", "bench_q.mystery=complex"],
        cwd=ROOT, capture_output=True, text=True)
    report.check("cli-migrate-with-decision",
                 proc.returncode == 0
                 and json.load(open(cli_migrated, encoding="utf-8"))
                 ["pending"] == []
                 and json.load(open(cli_pending, encoding="utf-8")) == [],
                 proc.stderr or proc.stdout)

    # ------------------------------------------------------------------
    # Report
    # ------------------------------------------------------------------
    report_doc = report.write()
    print("\n==== verification summary: {passed}/{total} passed ====".format(
        **report_doc))
    if not report_doc["all_passed"]:
        failed = [c["name"] for c in report.checks if not c["ok"]]
        print("FAILED checks: {0}".format(", ".join(failed)))
        return 1
    print("All acceptance checks passed. Artifacts under {0}".format(DELIV))
    return 0


if __name__ == "__main__":
    sys.exit(main())

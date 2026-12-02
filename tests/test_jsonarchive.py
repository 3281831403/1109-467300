"""Tests for the f90nml JSON parameter archive (``f90nml.jsonarchive``).

These tests encode the acceptance scenario from GSB1109-PERSONAL-59377:

* stations 0/2 with the same ``response`` path but different types
  (complex scalar vs real two-cell array) and a missing station 1;
* a sparse multidimensional complex array with explicit per-axis starts;
* migration of the two legacy JSON batches (plain dicts and
  ``todict(complex_tuple=True)`` marked pairs);
* pending-evidence quarantine for an untyped bare ``[1, 0]`` entry.
"""
from __future__ import print_function

import contextlib
import json
import os
import shutil
import sys
import tempfile
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO_ROOT)

import f90nml  # noqa: E402
import f90nml.jsonarchive as ja  # noqa: E402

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

CUBE_CELLS = {
    (-1, 0): (1.0, 2.0),
    (0, 1): (3.0, 4.0),
    (1, 2): (5.0, 6.0),
    (-1, 2): (7.0, 8.0),
}
CUBE_GRID = [(-1 + a, 0 + b) for a in range(3) for b in range(3)]
CUBE_UNASSIGNED = sorted(set(CUBE_GRID) - set(CUBE_CELLS))

MARKED_LEGACY = {
    "calib": {
        "station": [
            {"response": [1.0, 0.0], "_complex": ["response"]},
            None,
            {"response": [1.0, 0.0]},
        ],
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

QUARANTINE_LEGACY = {
    "bench_q": {
        "ok_param": 42,
        "ok_complex": [1.0, 2.0],
        "ok_array": [1, 2, 3],
        "tag": "q-batch-001",
        "mystery": [1, 0],
        "_complex": ["ok_complex"],
        "_start_index": {"ok_array": [0]},
    }
}

PLAIN_LEGACY = {
    "plain_bench": {
        "mode": "calibrate",
        "gain": 3.25,
        "enabled": True,
        "zero_based_vec": [10, 20, 30],
        "nested_cfg": {"offset": -0.5, "channels": [1, 2, 3, 4]},
    }
}


class JsonArchiveTest(unittest.TestCase):
    def setUp(self):
        # Keep temp files inside the repository so restricted sandboxes work.
        self.tmp = tempfile.mkdtemp(prefix="jsonarch_test_", dir=REPO_ROOT)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _scenario_archive(self):
        nml = f90nml.reads(SCENARIO_NML)
        doc = ja.nml_to_archive(nml, source={"kind": "test"})
        path = os.path.join(self.tmp, "calib_archive.json")
        ja.dump_archive(doc, path)
        return doc, ja.ParamArchive.load(path), path

    def _cube_signature(self, doc, group="calib", var="cube"):
        node = doc["groups"][group]["entries"][var]
        parts = {
            tuple(cell["i"]): (cell["v"]["re"], cell["v"]["im"])
            for cell in node["cells"]
            if ja.is_envelope(cell["v"], ja.TAG_COMPLEX)
        }
        assigned = {tuple(cell["i"]) for cell in node["cells"]}
        return node["start"], node["extent"], parts, assigned

    # -- Headline station scenario -----------------------------------------

    def test_station_three_cases_survive_json_roundtrip(self):
        doc, arc, _ = self._scenario_archive()

        self.assertEqual(arc.start_index("calib", "station"), [0])
        station_node = arc.entry_node("calib", "station")
        self.assertEqual(station_node["start"], [0])
        self.assertEqual(
            sorted(i for i, _ in arc.cells("calib", "station")),
            [(0,), (2,)])

        st0 = arc.cell("calib", "station", 0)["response"]
        self.assertIsInstance(st0, complex)
        self.assertEqual((st0.real, st0.imag), (1.0, 0.0))

        st2 = arc.cell("calib", "station", 2)["response"]
        self.assertIsInstance(st2, list)
        self.assertEqual(st2, [1.0, 0.0])
        self.assertTrue(all(isinstance(v, float) for v in st2))

        with self.assertRaises(KeyError):
            arc.cell("calib", "station", 1)

        # The reconstructed Namelist keeps the explicit None hole.
        station_tree = arc.to_nml()["calib"]["station"]
        self.assertEqual(len(station_tree), 3)
        self.assertIsNotNone(station_tree[0])
        self.assertIsNone(station_tree[1])
        self.assertIsNotNone(station_tree[2])
        self.assertEqual(station_tree[0]["response"], complex(1.0, 0.0))
        self.assertEqual(station_tree[2]["response"], [1.0, 0.0])
        self.assertEqual(
            arc.to_nml()["calib"].start_index["station"], [0])

        # Archive -> Namelist -> archive is lossless for the groups.
        self.assertEqual(
            ja.nml_to_archive(arc.to_nml())["groups"], doc["groups"])

    def test_archive_document_is_plain_json(self):
        doc, _, path = self._scenario_archive()
        with open(path, encoding="utf-8") as handle:
            text = handle.read()
        reloaded = json.loads(text)
        self.assertEqual(reloaded, json.loads(json.dumps(doc)))
        self.assertEqual(reloaded["schema"], ja.SCHEMA)

    # -- Multidimensional complex array with explicit starts/holes ----------

    def test_cube_complex_starts_and_unassigned_cells(self):
        doc, arc, _ = self._scenario_archive()
        start, extent, parts, assigned = self._cube_signature(doc)
        self.assertEqual((start, extent), ([-1, 0], [3, 3]))
        self.assertEqual(parts, CUBE_CELLS)
        self.assertEqual(
            sorted(set(CUBE_GRID) - assigned), CUBE_UNASSIGNED)

        # Explicit-cell native namelist export, re-read by f90nml.
        nml_path = os.path.join(self.tmp, "roundtrip.nml")
        arc.write_nml(nml_path)
        re_doc = ja.nml_to_archive(f90nml.read(nml_path))
        r_start, _, r_parts, r_assigned = self._cube_signature(re_doc)
        self.assertEqual(r_start, [-1, 0])
        self.assertEqual(r_parts, CUBE_CELLS)
        self.assertEqual(sorted(set(CUBE_GRID) - r_assigned),
                         CUBE_UNASSIGNED)

        # The same three station cases survive the file export hop.
        rt_station = re_doc["groups"]["calib"]["entries"]["station"]
        self.assertEqual(
            sorted(tuple(c["i"]) for c in rt_station["cells"]),
            [(0,), (2,)])

        # f90nml's own writer path also preserves the cube and stations.
        fw_path = os.path.join(self.tmp, "f90nml_writer.nml")
        arc.to_nml().write(fw_path, force=True)
        fw_doc = ja.nml_to_archive(f90nml.read(fw_path))
        _, _, fw_parts, fw_assigned = self._cube_signature(fw_doc)
        self.assertEqual(fw_parts, CUBE_CELLS)
        self.assertEqual(sorted(set(CUBE_GRID) - fw_assigned),
                         CUBE_UNASSIGNED)

    # -- Legacy batches -----------------------------------------------------

    def test_plain_dict_legacy_batch_migrates(self):
        archive = ja.migrate_legacy(PLAIN_LEGACY)
        arc = ja.ParamArchive(archive)
        self.assertEqual(arc.pending, [])
        self.assertEqual(arc.value("plain_bench", "mode"), "calibrate")
        self.assertEqual(arc.value("plain_bench", "gain"), 3.25)
        self.assertTrue(arc.value("plain_bench", "enabled"))
        self.assertEqual(
            [(i, v) for i, v in arc.cells("plain_bench", "zero_based_vec")],
            [((0,), 10), ((1,), 20), ((2,), 30)])
        cfg = arc.value("plain_bench", "nested_cfg")
        self.assertEqual(cfg["offset"], -0.5)
        self.assertEqual(cfg["channels"], [1, 2, 3, 4])

    def test_marked_todict_legacy_batch_migrates_with_evidence(self):
        new_doc, _, _ = self._scenario_archive()
        archive = ja.migrate_legacy(MARKED_LEGACY)
        arc = ja.ParamArchive(archive)
        self.assertEqual(arc.pending, [])

        # The legacy station/cube nodes are canonically identical to the
        # archive produced directly from the f90nml-parsed scenario.
        self.assertEqual(
            archive["groups"]["calib"]["entries"]["station"],
            new_doc["groups"]["calib"]["entries"]["station"])
        self.assertEqual(
            archive["groups"]["calib"]["entries"]["cube"],
            new_doc["groups"]["calib"]["entries"]["cube"])

        self.assertEqual(arc.value("calib", "phase"), complex(0.5, 1.5))
        self.assertEqual(
            arc.cells("calib", "indexed_reals"), [((3,), 10), ((4,), 20)])
        self.assertEqual(arc.start_index("calib", "indexed_reals"), [3])

        # Migrated archive is re-exportable to native namelist.
        nml_path = os.path.join(self.tmp, "migrated_marked.nml")
        arc.write_nml(nml_path)
        re_arc = ja.ParamArchive(ja.nml_to_archive(f90nml.read(nml_path)))
        self.assertEqual(
            [i for i, _ in re_arc.cells("calib", "station")], [(0,), (2,)])

    def test_quarantine_keeps_rest_and_supports_decisions(self):
        archive = ja.migrate_legacy(QUARANTINE_LEGACY)
        arc = ja.ParamArchive(archive)

        self.assertEqual(len(arc.pending), 1)
        record = arc.pending[0]
        self.assertEqual(record["id"], "P001")
        self.assertEqual(record["path"], ["bench_q", "mystery"])
        self.assertEqual(record["raw"], [1, 0])
        self.assertEqual(record["candidates"],
                         ["complex_scalar", "real_array"])

        entries = archive["groups"]["bench_q"]["entries"]
        self.assertEqual(
            set(entries),
            {"ok_param", "ok_complex", "ok_array", "tag"})
        self.assertEqual(arc.value("bench_q", "ok_param"), 42)
        self.assertEqual(arc.value("bench_q", "ok_complex"),
                         complex(1.0, 2.0))
        self.assertEqual(arc.value("bench_q", "ok_array"), [1, 2, 3])
        self.assertEqual(arc.value("bench_q", "tag"), "q-batch-001")

        # Decision during migration: complex reading.
        resolved = ja.migrate_legacy(
            QUARANTINE_LEGACY, decisions={"bench_q.mystery": "complex"})
        rar = ja.ParamArchive(resolved)
        self.assertEqual(rar.pending, [])
        self.assertEqual(rar.value("bench_q", "mystery"), complex(1.0, 0.0))

        # Decision during migration: real-array reading (tail-name key).
        resolved_real = ja.migrate_legacy(
            QUARANTINE_LEGACY, decisions={"mystery": "real_array"})
        rrar = ja.ParamArchive(resolved_real)
        self.assertEqual(rrar.value("bench_q", "mystery"), [1, 0])
        self.assertEqual(rrar.start_index("bench_q", "mystery"), [0])

        # Post-hoc promotion through resolve_pending.
        post = ja.migrate_legacy(QUARANTINE_LEGACY)
        ja.resolve_pending(post, post["pending"][0]["id"], "real_array")
        self.assertEqual(post["pending"], [])
        self.assertEqual(
            ja.ParamArchive(post).value("bench_q", "mystery"), [1, 0])
        self.assertEqual(post["resolutions"][0]["decision"], "real_array")

    def test_shipped_upstream_legacy_fixtures(self):
        types_path = os.path.join(REPO_ROOT, "tests", "types.json")
        vector_path = os.path.join(REPO_ROOT, "tests", "vector.json")

        with open(types_path, encoding="utf-8") as handle:
            types_legacy = json.load(handle)
        types_arc = ja.ParamArchive(ja.migrate_legacy(types_legacy))
        self.assertEqual(types_arc.pending, [])
        self.assertEqual(
            types_arc.value("types_nml", "v_complex"), complex(1.0, 2.0))

        with open(vector_path, encoding="utf-8") as handle:
            vector_legacy = json.load(handle)
        vector_doc = ja.migrate_legacy(vector_legacy)
        vector_arc = ja.ParamArchive(vector_doc)
        self.assertEqual(
            [v for _, v in vector_arc.cells("vector_nml", "v_complex")],
            [complex(1, 2), complex(3, 4), complex(5, 6)])
        self.assertEqual(
            sorted(rec["dotted_path"] for rec in vector_doc["pending"]),
            ["vector_nml.v_explicit_merge", "vector_nml.v_implicit_merge"])

    # -- CLI ----------------------------------------------------------------

    def test_cli_info_cell_query_with_negative_index(self):
        _, arc, path = self._scenario_archive()
        buf = __import__("io").StringIO()
        with contextlib.redirect_stdout(buf):
            rc = ja.main([
                "info", path, "--group", "calib", "--var", "cube",
                "--index", "-1,0"])
        self.assertEqual(rc, 0)
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload, {"@arc": "complex", "re": 1.0, "im": 2.0})

    def test_cli_migrate_writes_archive_and_pending_report(self):
        legacy_path = os.path.join(self.tmp, "q.json")
        out_path = os.path.join(self.tmp, "q_archive.json")
        pending_path = os.path.join(self.tmp, "pending.json")
        with open(legacy_path, "w", encoding="utf-8") as handle:
            json.dump(QUARANTINE_LEGACY, handle)

        buf = __import__("io").StringIO()
        with contextlib.redirect_stdout(buf):
            rc = ja.main([
                "migrate", legacy_path, out_path,
                "--pending", pending_path])
        self.assertEqual(rc, 0)
        with open(out_path, encoding="utf-8") as handle:
            archive = json.load(handle)
        with open(pending_path, encoding="utf-8") as handle:
            pending = json.load(handle)
        self.assertEqual(len(archive["pending"]), 1)
        self.assertEqual(len(pending), 1)
        self.assertNotIn("mystery",
                         archive["groups"]["bench_q"]["entries"])

    def test_argv_normalization(self):
        normalized = ja._normalize_argv(
            ["info", "a.json", "--index", "-1,0"])
        self.assertEqual(normalized[-1], "--index=-1,0")
        self.assertEqual(
            ja._normalize_argv(["--index", "0"]), ["--index", "0"])


if __name__ == "__main__":
    unittest.main()

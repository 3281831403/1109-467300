"""Self-contained checks for axisview_check.

Run with the project venv (no pytest required)::

    .venv/bin/python tests/test_axisview_check.py

If pytest is available the same file is collected as normal tests.
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

import numpy as np

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from axisview_check.layout import (  # noqa: E402
    StageShape,
    ViewSpec,
    all_permutation_specs,
    evaluate_view,
    view_element_index,
    canonical_element_index,
)
from axisview_check.manifest import run_manifest  # noqa: E402
from axisview_check.npy_header import read_npy_header  # noqa: E402
from npy_append_array import NpyAppendArray  # noqa: E402

AXES = ("time", "station", "component")


def _stages(main_shapes=((1, 2, 3), (2, 2, 3))):
    return [
        StageShape(f"s{i}", shape, "moment")
        for i, shape in enumerate(main_shapes)
    ]


def test_candidate_a_is_byte_identical_for_all_t():
    spec_a = ViewSpec("A", (2, 1, 0), True)
    for t_max in (1, 2, 3, 7):
        shape = (t_max, 2, 3)
        for t in range(t_max):
            for s in range(2):
                for c in range(3):
                    coord = (t, s, c)
                    k0 = canonical_element_index(shape, coord, False)
                    ka = view_element_index(spec_a.axis_order, True, shape, coord)
                    assert ka == k0 == 6 * t + 3 * s + c


def test_candidate_b_lucky_at_t1_but_conflicts_at_t2():
    spec_b = ViewSpec("B", (1, 2, 0), False)
    stages = _stages()
    verdict = evaluate_view(
        spec_b, AXES, stages, dtype_itemsize=8,
        dtype_name="i8", canonical_dtype_name="i8", data_offset=128,
    )
    assert verdict.first_slice_feasible is True
    assert verdict.original_alias_ok is False
    assert verdict.passed is False
    w = verdict.first_conflict
    assert w is not None
    assert w.coord == [0, 0, 1]
    assert w.canonical_element == 1
    assert w.view_element == 2
    assert w.canonical_file_offset == 136
    assert w.view_file_offset == 144
    assert verdict.native_growth_axis == 1  # station


def test_matrix_pass_set_is_exactly_identity_c_and_reverse_f():
    stages = _stages()
    passed = []
    for spec in all_permutation_specs(AXES):
        v = evaluate_view(
            spec, AXES, stages, dtype_itemsize=8,
            dtype_name="i8", canonical_dtype_name="i8",
        )
        if v.passed:
            passed.append((spec.axis_order, spec.fortran_order))
    assert passed == [((0, 1, 2), False), ((2, 1, 0), True)]

    # The four singleton-degenerate "lucky" layouts are first-slice feasible
    # but must still be rejected after the T=1 -> T=2 append.
    lucky = [
        ((0, 2, 1), True),
        ((1, 0, 2), False),
        ((1, 2, 0), False),
        ((2, 0, 1), True),
    ]
    for perm, fortran in lucky:
        v = evaluate_view(
            ViewSpec("lucky", perm, fortran), AXES, stages,
            dtype_itemsize=8, dtype_name="i8", canonical_dtype_name="i8",
        )
        assert v.first_slice_feasible is True, (perm, fortran)
        assert v.passed is False, (perm, fortran)
        assert v.first_conflict is not None


def test_header_parser_reads_real_npy_and_npaa_file(tmp_path: Path | None = None):
    own_tmp = tmp_path is None
    tmp = Path(tempfile.mkdtemp() if own_tmp else tmp_path)
    np.save(tmp / "numpy_saved.npy", np.arange(12, dtype=np.int64).reshape(2, 2, 3))
    h = read_npy_header(tmp / "numpy_saved.npy")
    assert h.shape == (2, 2, 3)
    assert h.fortran_order is False
    assert h.dtype.itemsize == 8
    assert h.data_offset == 128 or h.data_offset >= 128

    npaa_path = tmp / "npaa.npy"
    with NpyAppendArray(npaa_path, delete_if_exists=True) as npaa:
        npaa.append(np.arange(6, dtype=np.int64).reshape(1, 2, 3))
        npaa.append(np.arange(6, 12, dtype=np.int64).reshape(1, 2, 3))
    h2 = read_npy_header(npaa_path)
    assert h2.shape == (2, 2, 3)
    assert h2.fortran_order is False
    assert np.load(npaa_path).tolist() == np.arange(12).reshape(2, 2, 3).tolist()
    if own_tmp:
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)


def test_manifest_end_to_end_with_real_bytes():
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        npy_path = tmp / "device.npy"
        with NpyAppendArray(npy_path, delete_if_exists=True) as npaa:
            npaa.append(np.arange(1, 7, dtype=np.int64).reshape(1, 2, 3))
            npaa.append(np.arange(7, 13, dtype=np.int64).reshape(1, 2, 3))

        manifest = {
            "schema": "axisview-check/manifest-v1",
            "name": "unit-e2e",
            "canonical": {
                "path": str(npy_path),
                "axis_names": list(AXES),
                "fortran_order": False,
                "dtype": "int64",
            },
            "moments": [
                {"id": "m1", "shape": [1, 2, 3], "values": list(range(1, 7))},
                {"id": "m2", "shape": [1, 2, 3], "values": list(range(7, 13))},
            ],
            "views": [
                {"id": "V0", "axis_order": [0, 1, 2], "fortran_order": False, "expect": "pass"},
                {"id": "A", "axis_order": ["component", "station", "time"], "fortran_order": True, "expect": "pass"},
                {"id": "B", "axis_order": ["station", "component", "time"], "fortran_order": False, "expect": "fail"},
            ],
            "include_matrix": False,
            "view_sets": [
                {"id": "ok", "members": ["V0", "A"], "expect": "compatible"},
                {"id": "bad", "members": ["V0", "B"], "expect": "incompatible"},
            ],
        }
        result = run_manifest(manifest, manifest_path=tmp / "manifest.json", base_dir=tmp)
        assert result.expectations_met is True
        by_id = {v.view_id: v for v in result.views}
        assert by_id["V0"].passed and by_id["A"].passed and not by_id["B"].passed
        w = by_id["B"].first_conflict
        assert w.canonical_value == 2 and w.view_value_at_mapped_offset == 3
        sets = {s.set_id: s for s in result.view_sets}
        assert sets["ok"].compatible is True
        assert sets["bad"].compatible is False
        assert sets["bad"].growth_order_conflict is True
        assert all(c.values_ok for c in result.moment_value_checks)
        # JSON serialization must work
        json.dumps(result.to_dict(), ensure_ascii=False)


def test_illegal_non_growth_axis_witness():
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        npy_path = tmp / "device_113.npy"
        with NpyAppendArray(npy_path, delete_if_exists=True) as npaa:
            npaa.append(np.array([1, 2, 3], dtype=np.int64).reshape(1, 1, 3))
            npaa.append(np.array([4, 5, 6], dtype=np.int64).reshape(1, 1, 3))

        manifest = {
            "schema": "axisview-check/manifest-v1",
            "name": "unit-illegal",
            "canonical": {"path": str(npy_path), "axis_names": list(AXES), "dtype": "int64"},
            "moments": [
                {"id": "m1", "shape": [1, 1, 3], "values": [1, 2, 3]},
                {"id": "m2", "shape": [1, 1, 3], "values": [4, 5, 6]},
                {"id": "m3", "shape": [1, 2, 3], "values": list(range(7, 13)),
                 "append": False, "expect_contract": "violation"},
            ],
            "views": [
                {"id": "A", "axis_order": ["component", "station", "time"],
                 "fortran_order": True, "expect": "pass"},
            ],
        }
        result = run_manifest(manifest, manifest_path=tmp / "m.json", base_dir=tmp)
        assert result.expectations_met is True
        contract = result.contracts[-1]
        assert contract.legal is False
        assert "only differ on append axis" in contract.library_message
        w = result.illegal_growth_witness
        assert w.forced_reheader_shape == [3, 2, 3]
        assert w.first_conflict_names == {"time": 1, "station": 0, "component": 0}
        assert w.stored_element == 3
        assert w.forced_header_element == 6
        assert w.stored_value_at_conflict == 4


def test_big_header_symbolic_no_data():
    manifest = {
        "schema": "axisview-check/manifest-v1",
        "name": "unit-big",
        "canonical": {"axis_names": list(AXES), "dtype": "int64",
                      "initial_shape": [10**18, 2, 3]},
        "future_batches": [
            {"id": "f1", "shape": [10**9, 2, 3]},
            {"id": "f2", "shape": [2 * 10**9, 2, 3]},
        ],
        "views": [
            {"id": "A", "axis_order": ["component", "station", "time"],
             "fortran_order": True, "expect": "pass"},
            {"id": "B", "axis_order": ["station", "component", "time"],
             "fortran_order": False, "expect": "fail"},
        ],
        "include_matrix": True,
    }
    result = run_manifest(manifest, read_bytes=False)
    assert result.expectations_met is True
    by_id = {v.view_id: v for v in result.views}
    assert by_id["A"].passed is True
    assert by_id["B"].passed is False
    w = by_id["B"].first_conflict
    assert w.canonical_element == 1
    assert w.view_element == 10**18
    # Full matrix still has exactly the two stable layouts.
    assert sum(1 for v in result.matrix if v.passed) == 2


def _run_all() -> int:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    failed = 0
    for test in tests:
        try:
            test()
            print(f"PASS {test.__name__}")
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"FAIL {test.__name__}: {type(exc).__name__}: {exc}")
            import traceback
            traceback.print_exc()
    print(f"\n{len(tests) - failed}/{len(tests)} tests passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(_run_all())

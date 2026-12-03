#!/usr/bin/env python3
"""Build all local evidence for the axis-view layout check.

This script is the reproducible evidence pipeline for the task:

1. creates the small real NPY drafts with the *unmodified*
   ``npy_append_array.NpyAppendArray`` (normal append behavior is used,
   never replaced or monkeypatched);
2. materializes alternate-header view files (separate files, byte copies of
   the tiny payloads) so ``numpy.load`` can prove the view interpretation;
3. verifies first/last original bytes of the two compliant views and pins
   the first incompatible coordinate for candidate B;
4. reproduces the library's refusal for the illegal non-growth axis
   1->2 batch on a scratch copy (the original artifact is untouched);
5. writes the huge header-only legal NPY (no payload retained/read);
6. runs every manifest through :mod:`axisview_check` and writes JSON +
   ``evidence/REPORT.md``.

Run from the repository root with the project venv::

    .venv/bin/python tools/build_evidence.py
"""

from __future__ import annotations

import hashlib
import io
import json
import shutil
import sys
from pathlib import Path

import numpy as np
from numpy.lib import format as np_format

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from axisview_check.manifest import run_manifest  # noqa: E402
from axisview_check.npy_header import read_npy_header, read_raw_bytes_at  # noqa: E402
from axisview_check.report import render_result_markdown  # noqa: E402
from npy_append_array import NpyAppendArray, is_appendable  # noqa: E402
from npy_append_array.format import _write_array_header  # noqa: E402

SCENARIO_FILES = [
    "manifest_tsc_main.json",
    "manifest_control_s1.json",
    "manifest_dual_illegal.json",
    "manifest_big_header.json",
]


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fp:
        for chunk in iter(lambda: fp.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write_view_npy(
    out_path: Path, view_shape: tuple[int, ...], fortran_order: bool,
    dtype: np.dtype, payload: bytes,
) -> int:
    """Write a genuine NPY header for the view followed by copied payload."""

    buffer = io.BytesIO()
    _write_array_header(
        buffer,
        {
            "shape": tuple(view_shape),
            "fortran_order": bool(fortran_order),
            "descr": np_format.dtype_to_descr(dtype),
        },
    )
    header_bytes = buffer.getvalue()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(header_bytes + payload)
    return len(header_bytes)


def build_moment_files(manifests: dict[str, dict]) -> None:
    for name, manifest in manifests.items():
        canonical = manifest.get("canonical", {})
        raw_path = canonical.get("path")
        if not raw_path or not manifest.get("moments"):
            continue
        path = REPO_ROOT / raw_path
        path.parent.mkdir(parents=True, exist_ok=True)
        with NpyAppendArray(path, delete_if_exists=True) as npaa:
            for moment in manifest["moments"]:
                if not moment.get("append", True):
                    continue
                shape = tuple(moment["shape"])
                values = moment["values"]
                arr = np.asarray(values, dtype=np.int64).reshape(shape)
                npaa.append(arr)
        print(f"[build] {name}: wrote {path.relative_to(REPO_ROOT)}")


def build_big_header(manifests: dict[str, dict]) -> dict:
    info: dict[str, dict] = {}
    big = manifests["manifest_big_header.json"]
    raw_path = big["canonical"]["path"]
    path = REPO_ROOT / raw_path
    path.parent.mkdir(parents=True, exist_ok=True)
    shape = tuple(big["canonical"]["initial_shape"])
    buffer = io.BytesIO()
    _write_array_header(
        buffer,
        {
            "shape": shape,
            "fortran_order": False,
            "descr": np_format.dtype_to_descr(np.dtype("int64")),
        },
    )
    header_bytes = buffer.getvalue()
    path.write_bytes(header_bytes)
    parsed = read_npy_header(path)
    library_appendable = is_appendable(str(path))
    info[str(path.relative_to(REPO_ROOT))] = {
        "header_bytes": len(header_bytes),
        "parsed_version": list(parsed.version),
        "parsed_shape": list(parsed.shape),
        "data_offset": parsed.data_offset,
        "payload_bytes_on_disk": path.stat().st_size - parsed.data_offset,
        "declared_payload_bytes": int(np.prod(parsed.shape)) * parsed.itemsize,
        "npy_append_array_is_appendable_header": library_appendable,
        "note": "header-only artifact by design; no payload retained or read",
    }
    print(f"[build] big header: {path.relative_to(REPO_ROOT)} "
          f"shape={parsed.shape} header={len(header_bytes)}B")
    return info


def verify_main_views() -> dict:
    device = REPO_ROOT / "evidence/tsc_main/device_tsc.npy"
    views_dir = REPO_ROOT / "evidence/tsc_main/views"
    views_dir.mkdir(parents=True, exist_ok=True)

    header = read_npy_header(device)
    h = header.data_offset
    dtype = header.dtype
    file_bytes = device.read_bytes()
    data = file_bytes[h:]
    assert len(data) == 12 * dtype.itemsize

    dev = np.load(device, mmap_mode="r")
    dev_full = np.asarray(dev)

    # --- materialize the two candidate view headers over the same bytes
    h_a = write_view_npy(
        views_dir / "view_A_reverse_F_shape_3_2_2.npy",
        (3, 2, 2), True, dtype, data,
    )
    h_b0 = write_view_npy(
        views_dir / "view_B_stage0_shape_2_3_1.npy",
        (2, 3, 1), False, dtype, data[: 6 * dtype.itemsize],
    )
    h_b1 = write_view_npy(
        views_dir / "view_B_stage1_shape_2_3_2.npy",
        (2, 3, 2), False, dtype, data,
    )

    view_a = np.load(views_dir / "view_A_reverse_F_shape_3_2_2.npy")
    view_b0 = np.load(views_dir / "view_B_stage0_shape_2_3_1.npy")
    view_b1 = np.load(views_dir / "view_B_stage1_shape_2_3_2.npy")

    checks: dict = {}

    # First / last original bytes of the canonical view (V0) and view A.
    first_off_dev = h + 0
    last_elem = 11
    last_off_dev = h + last_elem * dtype.itemsize
    first_raw_dev = read_raw_bytes_at(device, first_off_dev, dtype.itemsize)
    last_raw_dev = read_raw_bytes_at(device, last_off_dev, dtype.itemsize)

    header_a = read_npy_header(views_dir / "view_A_reverse_F_shape_3_2_2.npy")
    first_off_a = header_a.data_offset
    last_off_a = header_a.data_offset + last_elem * dtype.itemsize
    first_raw_a = read_raw_bytes_at(
        views_dir / "view_A_reverse_F_shape_3_2_2.npy", first_off_a, dtype.itemsize
    )
    last_raw_a = read_raw_bytes_at(
        views_dir / "view_A_reverse_F_shape_3_2_2.npy", last_off_a, dtype.itemsize
    )

    checks["two_compliant_views_first_last_bytes"] = {
        "canonical_V0": {
            "path": str(device.relative_to(REPO_ROOT)),
            "header_data_offset": h,
            "first_cell_coord": {"time": 0, "station": 0, "component": 0},
            "first_element": 0,
            "first_file_offset": first_off_dev,
            "first_raw_hex": first_raw_dev.hex(),
            "first_value": int(dev_full[0, 0, 0]),
            "last_cell_coord": {"time": 1, "station": 1, "component": 2},
            "last_element": last_elem,
            "last_file_offset": last_off_dev,
            "last_raw_hex": last_raw_dev.hex(),
            "last_value": int(dev_full[1, 1, 2]),
        },
        "view_A_reverse_F": {
            "path": str((views_dir / "view_A_reverse_F_shape_3_2_2.npy").relative_to(REPO_ROOT)),
            "header_data_offset": header_a.data_offset,
            "new_header_shape": list(view_a.shape),
            "fortran_order": True,
            "f_contiguous": bool(view_a.flags.f_contiguous),
            "first_cell_in_view_order": {"component": 0, "station": 0, "time": 0},
            "first_element": 0,
            "first_file_offset": first_off_a,
            "first_raw_hex": first_raw_a.hex(),
            "first_value": int(view_a[0, 0, 0]),
            "last_cell_in_view_order": {"component": 2, "station": 1, "time": 1},
            "last_element": last_elem,
            "last_file_offset": last_off_a,
            "last_raw_hex": last_raw_a.hex(),
            "last_value": int(view_a[-1, -1, -1]),
            "transpose_alias_exact": bool(
                np.array_equal(view_a, dev_full.transpose(2, 1, 0))
            ),
            "payload_bytes_identical_to_device_data_section": bool(
                (views_dir / "view_A_reverse_F_shape_3_2_2.npy").read_bytes()[
                    header_a.data_offset:
                ]
                == data
            ),
            "first_bytes_match_canonical": first_raw_a == first_raw_dev,
            "last_bytes_match_canonical": last_raw_a == last_raw_dev,
        },
    }

    # Candidate B stage 0: the T=1 lucky readback must be exact.
    checks["candidate_B_stage0_lucky_readback"] = {
        "path": str((views_dir / "view_B_stage0_shape_2_3_1.npy").relative_to(REPO_ROOT)),
        "header_data_offset": read_npy_header(
            views_dir / "view_B_stage0_shape_2_3_1.npy"
        ).data_offset,
        "shape": list(view_b0.shape),
        "fortran_order": False,
        "reads_first_slice_exactly": bool(
            np.array_equal(view_b0[:, :, 0], dev_full[0])
        ),
        "values": view_b0[:, :, 0].tolist(),
        "canonical_first_slice_values": dev_full[0].tolist(),
    }

    # Candidate B stage 1: first incompatible coordinate and two addresses.
    conflict_coord = {"time": 0, "station": 0, "component": 1}
    canon_elem = 1  # 6*t + 3*s + c
    view_b_elem = 2  # (S*C+c)*T + t with (s=0,c=1,t=0), T=2 -> 2
    canon_off = h + canon_elem * dtype.itemsize
    view_off = h + view_b_elem * dtype.itemsize
    canon_raw = read_raw_bytes_at(device, canon_off, dtype.itemsize)
    view_off_raw = read_raw_bytes_at(device, view_off, dtype.itemsize)
    checks["candidate_B_first_incompatible_coordinate"] = {
        "coordinate": conflict_coord,
        "candidate_B_header_after_m2": {"shape": [2, 3, 2], "fortran_order": False},
        "B_logical_index": {"station": 0, "component": 1, "time": 0},
        "canonical_element": canon_elem,
        "canonical_file_offset": canon_off,
        "canonical_raw_hex": canon_raw.hex(),
        "canonical_value": int(dev_full[0, 0, 1]),
        "B_mapped_element": view_b_elem,
        "B_mapped_file_offset": view_off,
        "bytes_at_B_mapped_offset_hex": view_off_raw.hex(),
        "B_reads_coordinate_as": int(view_b1[0, 1, 0]),
        "value_physically_at_B_mapped_element": int(dev_full.reshape(-1)[view_b_elem]),
        "addresses_differ": canon_off != view_off,
        "note": (
            "同一原格 (t=0,s=0,c=1)：原 C 档在元素 1（值 2），"
            "B 的新头在 T 扩到 2 后把它映到元素 2（物理上是旧片 "
            "(t=0,s=0,c=2)，值 3）"
        ),
        "B_stage1_full_array": view_b1.tolist(),
    }

    out = REPO_ROOT / "evidence/results/byte_verification.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(checks, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"[verify] byte checks -> {out.relative_to(REPO_ROOT)}")
    return checks


def probe_illegal_library_append(manifests: dict[str, dict]) -> dict:
    manifest = manifests["manifest_dual_illegal.json"]
    probe_cfg = manifest["library_probe"]
    src = REPO_ROOT / manifest["canonical"]["path"]
    scratch = REPO_ROOT / probe_cfg["scratch_copy"]
    scratch.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, scratch)

    before_hash = sha256_of(scratch)
    bad_arr = np.asarray(
        probe_cfg["bad_batch_values"], dtype=np.int64
    ).reshape(tuple(probe_cfg["bad_batch_shape"]))

    probe_result: dict[str, Any] = {
        "source_artifact": str(src.relative_to(REPO_ROOT)),
        "scratch_copy": str(scratch.relative_to(REPO_ROOT)),
        "sha256_before": before_hash,
        "attempted_batch_shape": list(probe_cfg["bad_batch_shape"]),
        "library": "npy_append_array.NpyAppendArray",
        "raised": None,
        "error_type": None,
        "error_message": None,
        "sha256_after": None,
        "scratch_unchanged": None,
        "original_artifact_sha256": sha256_of(src),
    }
    try:
        with NpyAppendArray(scratch) as npaa:
            npaa.append(bad_arr)
        probe_result["raised"] = False
    except ValueError as exc:
        probe_result["raised"] = True
        probe_result["error_type"] = type(exc).__name__
        probe_result["error_message"] = str(exc)
    except Exception as exc:  # noqa: BLE001 - record any refusal
        probe_result["raised"] = True
        probe_result["error_type"] = type(exc).__name__
        probe_result["error_message"] = str(exc)

    after_hash = sha256_of(scratch)
    probe_result["sha256_after"] = after_hash
    probe_result["scratch_unchanged"] = before_hash == after_hash

    # The original legal artifact must remain exactly the m1+m2 draft.
    original_header = read_npy_header(src)
    probe_result["original_header_shape"] = list(original_header.shape)
    probe_result["original_still_loads_m1_m2"] = bool(
        np.array_equal(np.load(src).reshape(-1), np.arange(1, 7, dtype=np.int64))
    )

    out = REPO_ROOT / "evidence/results/library_contract_probe.json"
    out.write_text(json.dumps(probe_result, indent=2, ensure_ascii=False), encoding="utf-8")
    print(
        f"[probe] illegal append raised={probe_result['raised']} "
        f"({probe_result['error_type']}: {probe_result['error_message']}) "
        f"scratch_unchanged={probe_result['scratch_unchanged']}"
    )
    return probe_result


def run_all_manifests(manifests: dict[str, dict]) -> dict[str, dict]:
    results: dict[str, dict] = {}
    results_dir = REPO_ROOT / "evidence/results"
    results_dir.mkdir(parents=True, exist_ok=True)
    for filename, manifest in manifests.items():
        result = run_manifest(
            manifest,
            manifest_path=REPO_ROOT / "scenarios" / filename,
            base_dir=REPO_ROOT,
            read_bytes=True,
        )
        key = manifest["name"]
        results[key] = result.to_dict()
        out = results_dir / f"{Path(filename).stem}.result.json"
        out.write_text(
            json.dumps(result.to_dict(), indent=2, ensure_ascii=False), encoding="utf-8"
        )
        passed_views = [
            f"{v['view_id']}={'PASS' if v['passed'] else 'FAIL'}"
            for v in result.views
        ]
        print(f"[check] {key}: expectations_met={result.expectations_met} :: "
              + ", ".join(passed_views))
    return results


def main() -> int:
    evidence = REPO_ROOT / "evidence"
    (evidence / "results").mkdir(parents=True, exist_ok=True)

    manifests = {
        filename: json.loads((REPO_ROOT / "scenarios" / filename).read_text("utf-8"))
        for filename in SCENARIO_FILES
    }

    build_moment_files(manifests)
    big_info = build_big_header(manifests)
    byte_checks = verify_main_views()
    probe = probe_illegal_library_append(manifests)

    results: dict[str, dict] = {}
    markdown_sections: list[str] = []
    for filename in SCENARIO_FILES:
        manifest = manifests[filename]
        result = run_manifest(
            manifest,
            manifest_path=REPO_ROOT / "scenarios" / filename,
            base_dir=REPO_ROOT,
            read_bytes=True,
        )
        key = manifest["name"]
        results[key] = result.to_dict()
        out = REPO_ROOT / "evidence/results" / f"{Path(filename).stem}.result.json"
        out.write_text(json.dumps(result.to_dict(), indent=2, ensure_ascii=False), "utf-8")
        markdown_sections.append(render_result_markdown(result))
        print(
            f"[check] {key}: expectations_met={result.expectations_met} :: "
            + ", ".join(
                f"{v.view_id}={'PASS' if v.passed else 'FAIL'}" for v in result.views
            )
        )

    combined = {
        "title": "NPY 轴视图布局核对证据汇总",
        "tool": "axisview_check (reusable entry: python -m axisview_check.cli)",
        "contract_source": (
            "npy_append_array/npy_append_array.py NpyAppendArray.append: "
            "C order grows axis 0, Fortran grows last axis; non-growth "
            "shapes must match"
        ),
        "scenario_results": results,
        "byte_verification": byte_checks,
        "big_header_info": big_info,
        "library_contract_probe": probe,
    }
    (evidence / "verdict.json").write_text(
        json.dumps(combined, indent=2, ensure_ascii=False), encoding="utf-8"
    )

    report = render_full_report(combined, markdown_sections)
    (evidence / "REPORT.md").write_text(report, encoding="utf-8")
    print(f"[report] wrote {evidence / 'REPORT.md'}")
    print(f"[report] wrote {evidence / 'verdict.json'}")
    return 0


def render_full_report(combined: dict, sections: list[str]) -> str:
    bc = combined["byte_verification"]["two_compliant_views_first_last_bytes"]
    a = bc["view_A_reverse_F"]
    v0 = bc["canonical_V0"]
    bconf = combined["byte_verification"]["candidate_B_first_incompatible_coordinate"]
    probe = combined["library_contract_probe"]
    big = combined["big_header_info"]

    lines: list[str] = []
    lines.append("# NPY 新轴视图合法性核对报告")
    lines.append("")
    lines.append(
        "问题：设备档以 `(time, station, component)` 顺序写 C-order NPY，"
        "旧报表要求 `(component, station, time)`；库房不重排已有数字。"
        "本报告用 `npy-append-array` 的增长轴布局契约"
        "（`npy_append_array/npy_append_array.py:201` 的形状核对与 "
        "`README.md:3` 的 “0 for C order, -1 for Fortran order”）"
        "核对“只从旧字节创建新轴视图”是否合法，并覆盖后续同方向接数、"
        "双视图、单轴 1 对照、非增长轴 1→2 不相容、超大头与未来 shape。"
    )
    lines.append("")
    lines.append("## 结论")
    lines.append("")
    lines.append(
        "1. **候选 A 合法，可交付**：新头写成 shape `(component=3, station=2, time=T)`、"
        "`fortran_order=True`（F 序）。它与原 C 档 `(T,2,3)` 的字节映射**逐格恒等**，"
        "且 F 序的增长轴是末轴 time（步长 `3*2=6` 元素，正好等于一个 time 片 "
        "`S*C=6` 元素的尾部 slab）。跨任意批次 `T` 增长，首时刻所有原格仍指原字节。"
    )
    lines.append(
        "2. **候选 B 不合法，拒收**：新头 `(station=2, component=3, time=T)` 保持 C 序。"
        "在 `T=1` 时 time 维长度为 1，其步长权重被隐藏，6 个原格恰好全部同址"
        "（首片读回相同数）；第二个时刻把 `T` 改成 2 后，C 序中 component 的步长由 1 "
        "变成 `T=2`、station 步长由 3 变成 `C*T=6`，首时刻原格立即错位。"
        f"第一处不相容坐标为 `{bconf['coordinate']}`：原映射元素 "
        f"{bconf['canonical_element']}（文件偏移 `{bconf['canonical_file_offset']}`，"
        f"值 {bconf['canonical_value']}） vs B 新头映射元素 "
        f"{bconf['B_mapped_element']}（文件偏移 `{bconf['B_mapped_file_offset']}`，"
        f"该处物理值 {bconf['value_physically_at_B_mapped_element']}）——两个不同地址。"
    )
    lines.append(
        "3. **双视图**：`V0=(time,station,component) C` 与 "
        "`A=(component,station,time) F` 是同一 payload 的两个恒等解释，"
        f"小本地 NPY 实测 `view_A` shape={a['new_header_shape']}、F 连续="
        f"{a['f_contiguous']}、与 `dev.transpose(2,1,0)` 完全相等="
        f"{a['transpose_alias_exact']}；两视图首字节十六进制均为 "
        f"`{v0['first_raw_hex']}`/`{a['first_raw_hex']}`，末字节均为 "
        f"`{v0['last_raw_hex']}`/`{a['last_raw_hex']}`。"
        "若把 B 作为第二视图，则 B 的 C 序原生追加轴是其轴 0=station，"
        "与底稿实际增长轴 time 要求冲突，双视图集合必须拒收。"
    )
    lines.append(
        "4. **明确不相容用例**：后一批把非增长轴 station 从 1 改成 2 时，"
        f"真实库在写入前抛出 `{probe['error_type']}: {probe['error_message']}`；"
        f"scratch 副本哈希前后一致={probe['scratch_unchanged']}，原文件未被修改。"
    )
    lines.append(
        "5. **超大合法头**：`evidence/big_header/big_legal_header.npy` 仅含头块 "
        f"（{list(big.values())[0]['header_bytes'] if big else '?'} 字节，"
        f"shape `(10^18, 2, 3)`），未保留/读取全量数据；两个未来 shape "
        "`(1e9,2,3)`、`(2e9,2,3)` 用大整数公式完成同样判定，通过集仍只有 "
        "`identity+C` 与 `reverse+F`。"
    )
    lines.append("")
    ill = combined["scenario_results"][
        "dual-views-and-illegal-axis-1-to-2"
    ]["illegal_growth_witness"]
    lines.append("## 两份后续坐标物理位置冲突的简单例")
    lines.append("")
    lines.append("| 冲突例 | 坐标 | 原映射地址（元素/文件偏移） | 新头/强制改头映射地址 | 读到的字节值 | 结论 |")
    lines.append("| --- | --- | --- | --- | --- | --- |")
    lines.append(
        f"| 例1 候选 B：T 1→2 后首时刻原格错位 | "
        f"`{bconf['coordinate']}` | 元素 {bconf['canonical_element']} / "
        f"偏移 `{bconf['canonical_file_offset']}` | B 头元素 "
        f"{bconf['B_mapped_element']} / 偏移 `{bconf['B_mapped_file_offset']}` | "
        f"原地址={bconf['canonical_value']}（`{bconf['canonical_raw_hex']}`）；"
        f"B 地址={bconf['value_physically_at_B_mapped_element']}"
        f"（`{bconf['bytes_at_B_mapped_offset_hex']}`） | 两地址相差 "
        f"{bconf['B_mapped_file_offset'] - bconf['canonical_file_offset']} 字节，拒收 B |"
    )
    lines.append(
        f"| 例2 非增长轴 station 1→2 的坏批次 | "
        f"`{ill['first_conflict_names']}`（既有第二时刻首站首分量） | "
        f"元素 {ill['stored_element']} / 偏移 `{ill['stored_file_offset']}` | "
        f"强制改头 {ill['forced_reheader_shape']} 后元素 "
        f"{ill['forced_header_element']} / 偏移 `{ill['forced_header_file_offset']}`"
        f"（恰为尾部追加起点） | 原地址={ill['stored_value_at_conflict']}；"
        f"强制地址={ill['forced_offset_value']}（偏移 "
        f"`{ill['forced_header_file_offset']}` 即合法 6 元素文件的 EOF/尾部起点） | "
        "库在写入前抛错，scratch 哈希不变，明确不相容 |"
    )
    lines.append("")
    lines.append(
        "此外矩阵中还有三个“首片碰巧可读、跨批即错位”的置换"
        "（`(station,time,component) C`、`(component,time,station) F`、"
        "`(time,component,station) F`），首个冲突地址分别为 `3→6`、`3→6`、`1→2` "
        "个元素，详见下方矩阵与 `evidence/results/*.result.json`。"
    )
    lines.append("")
    lines.append("## 可复核入口")
    lines.append("")
    lines.append("```bash")
    lines.append("# 读真实 NPY 头（不读 payload）")
    lines.append(".venv/bin/python -m axisview_check.cli header evidence/tsc_main/device_tsc.npy")
    lines.append("")
    lines.append("# 按清单验证批次坐标 + 全部候选视图，输出 JSON")
    lines.append(".venv/bin/python -m axisview_check.cli verify scenarios/manifest_tsc_main.json \\")
    lines.append("    --out evidence/results/manifest_tsc_main.result.json")
    lines.append("")
    lines.append("# 只看全置换 x C/F 矩阵（Markdown）")
    lines.append(".venv/bin/python -m axisview_check.cli matrix scenarios/manifest_control_s1.json")
    lines.append("")
    lines.append("# 重新生成全部小 NPY、视图文件与本报告（幂等）")
    lines.append(".venv/bin/python tools/build_evidence.py")
    lines.append("```")
    lines.append("")
    lines.append("API：`from axisview_check import read_npy_header, run_manifest`；"
                 "`run_manifest(json_dict, manifest_path=...)` 返回结构化 `ManifestResult`。")
    lines.append("")
    lines.append("## 成功方案的轴映射与跨批次原字节地址公式")
    lines.append("")
    lines.append("主样例 `S=2, C=3, dtype=int64 (itemsize=8)`，原文件头 data_offset 记为 `H`。")
    lines.append("规范 C 档 `(T,S,C)` 的坐标 `(t,s,c)`：")
    lines.append("")
    lines.append("```")
    lines.append("element_index(t,s,c) = t*(S*C) + s*C + c = 6*t + 3*s + c")
    lines.append("file_offset(t,s,c)   = H + 8*(6*t + 3*s + c)")
    lines.append("```")
    lines.append("")
    lines.append("候选 A 新头 `shape=(C,S,T)=(3,2,T)`、`fortran_order=True`，"
                 "F 序步长按新头轴位为 `(1, C=3, C*S=6)`，报表坐标 `(c,s,t)`：")
    lines.append("")
    lines.append("```")
    lines.append("element_index_A(c,s,t) = c*1 + s*3 + t*6 = 6*t + 3*s + c   # 与原档逐格相同")
    lines.append("file_offset_A(c,s,t)   = H + 8*(c + 3*s + 6*t)            # 同一原字节")
    lines.append("```")
    lines.append("")
    lines.append("跨两个批次（m1: t=0 值 1..6；m2: t=1 值 7..12）：")
    lines.append("")
    lines.append("- m1 首格 `(t=0,s=0,c=0)`：`H+0`，两视图首字节均为 "
                 f"`{v0['first_raw_hex']}`（值 1）。")
    lines.append("- m2 末格 `(t=1,s=1,c=2)`：元素 11，`H+88`，两视图末字节均为 "
                 f"`{v0['last_raw_hex']}`（值 12 = 0x0c）。")
    lines.append("- 每批尾部 slab 固定 `S*C=6` 元素 = 48 字节；追加 m2 写在 "
                 "`H+48..H+95`，在 A 视图中正是末轴 time 的新 slab `t=1`。")
    lines.append("")
    lines.append("**A 新头应读出的实际信息**：shape `(3, 2, T_current)`（两批后 `(3,2,2)`），"
                 "order `F`（`fortran_order=True`），dtype 不变 `int64/<i8>`。")
    lines.append("**允许的下一批形状**（规范序 → A 新头序）：")
    lines.append("- `f1`：规范 payload `(ΔT=1,2,3)` → A 头 payload `(3,2,1)`，"
                 "追加后 A 头 shape `(3,2,3)`；")
    lines.append("- `f2`：规范 payload `(ΔT=2,2,3)` → A 头 payload `(3,2,2)`，"
                 "追加后 A 头 shape `(3,2,5)`。")
    lines.append("")
    lines.append("## 拒收方案的地址冲突见证（候选 B）")
    lines.append("")
    lines.append("B 新头 `(S,C,T)` C 序在两批后 shape `(2,3,2)`，步长 `(C*T=6, T=2, 1)`：")
    lines.append("")
    lines.append("```")
    lines.append("element_index_B(s,c,t) = 6*s + 2*c + t")
    lines.append("```")
    lines.append(f"第一处不相容坐标 `(time=0, station=0, component=1)` "
                 f"（B 坐标 `(s=0,c=1,t=0)`）：")
    lines.append(f"- 原档要求元素 1 → `{bconf['canonical_file_offset']}`，"
                 f"原始字节 `{bconf['canonical_raw_hex']}`（值 2）；")
    lines.append(f"- B 新头指向元素 2 → `{bconf['B_mapped_file_offset']}`，"
                 f"该地址现有字节 `{bconf['bytes_at_B_mapped_offset_hex']}`"
                 f"（值 {bconf['value_physically_at_B_mapped_element']}）。")
    lines.append("")
    lines.append("这不是“order 不同”的口头差异：同一逻辑格被两个头映到相差 "
                 f"{bconf['B_mapped_file_offset'] - bconf['canonical_file_offset']} "
                 "字节的两个物理地址。其余被拒置换的首个冲突坐标与地址见各清单 JSON "
                 "与下方矩阵。")
    lines.append("")
    lines.append("## 场景明细（清单驱动判定）")
    lines.append("")
    lines.extend(sections)
    lines.append("## 产物清单")
    lines.append("")
    lines.append("- `check_axis_views.py`：仓库根目录便捷入口（等价 `python -m axisview_check.cli`）。")
    lines.append("- `axisview_check/`：可反复调用的核对包（`npy_header.py` 真实头解析、`layout.py` 布局数学与判定、`manifest.py` 清单运行器、`report.py` 渲染、`cli.py` 命令行、`README.md` 用法）。")
    lines.append("- `tests/test_axisview_check.py`：7 个自包含测试（公式恒等、B 冲突、矩阵通过集、真实头、清单端到端、非法增长见证、超大符号场景），`.venv/bin/python tests/test_axisview_check.py` 直接运行。")
    lines.append("- `scenarios/manifest_*.json`：四份可复核清单（主样例、S=1 对照、双视图+非法增长、超大头）。")
    lines.append("- `tools/build_evidence.py`：幂等证据构建脚本（只用未改动的 NpyAppendArray）。")
    lines.append("- `evidence/tsc_main/device_tsc.npy`：两时刻真实小 NPY（12 个 int64）。")
    lines.append("- `evidence/tsc_main/views/view_A_reverse_F_shape_3_2_2.npy`：A 视图真实 NPY（新头+同字节拷贝）。")
    lines.append("- `evidence/tsc_main/views/view_B_stage0_shape_2_3_1.npy` / `view_B_stage1_shape_2_3_2.npy`：B 首片碰巧可读 / 跨批错位的对照 NPY。")
    lines.append("- `evidence/control_s1/device_control_s1.npy`：station=1 对照档。")
    lines.append("- `evidence/illegal_growth/device_113.npy`：T=2、S=1 合法前缀；`scratch_append_b3.npy` 为库拒绝实验副本。")
    lines.append("- `evidence/big_header/big_legal_header.npy`：超大合法头（无头外数据）。")
    lines.append("- `evidence/results/*.result.json`、`byte_verification.json`、`library_contract_probe.json`、`verdict.json`：机器可读证据。")
    lines.append("")
    return "\n".join(lines)


if __name__ == "__main__":
    raise SystemExit(main())

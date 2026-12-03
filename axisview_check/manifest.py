"""Manifest-driven verification of batches and candidate axis views.

A manifest is a JSON checklist::

    {
      "schema": "axisview-check/manifest-v1",
      "name": "tsc-main",
      "base_dir": "..",                 // relative to the manifest file
      "canonical": {
        "path": "evidence/.../device.npy",
        "axis_names": ["time", "station", "component"],
        "fortran_order": false,
        "dtype": "int64"
      },
      "moments": [                       // first moment creates the file,
        {"id": "m1", "shape": [1,2,3], "values": [1,2,3,4,5,6]},
        {"id": "m2", "shape": [1,2,3], "values": [7,8,9,10,11,12]}
      ],
      "future_batches": [{"id": "f1", "shape": [1,2,3]}],
      "views": [
        {"id": "A", "axis_order": ["component","station","time"],
         "fortran_order": true, "expect": "pass"},
        {"id": "B", "axis_order": ["station","component","time"],
         "fortran_order": false, "expect": "fail"}
      ],
      "include_matrix": true,
      "view_sets": [
        {"id": "compliant_pair", "members": ["V0", "A"], "expect": "compatible"}
      ]
    }

The runner never writes to the canonical file; it only parses headers and
reads scalar bytes for witnesses/value checks.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from itertools import product
from pathlib import Path
from typing import Any

import numpy as np

from .npy_header import NpyHeader, read_npy_header, read_element_at
from .layout import (
    AddressWitness,
    StageShape,
    ViewSpec,
    ViewVerdict,
    all_permutation_specs,
    canonical_element_index,
    evaluate_view,
    growth_axis_for_order,
    weights_by_canonical_axis,
)

MANIFEST_SCHEMA = "axisview-check/manifest-v1"
LIBRARY_SHAPE_MESSAGE = (
    "array shapes can only differ on append axis: "
    "0 if C order or -1 if fortran order"
)


@dataclass
class BatchContract:
    batch_id: str
    legal: bool
    first_moment: bool
    canonical_fortran_order: bool
    growth_axis: int
    current_shape: list[int]
    batch_shape: list[int]
    expected_non_growth_shape: list[int]
    actual_non_growth_shape: list[int]
    library_message: str | None = None
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "batch_id": self.batch_id,
            "legal": self.legal,
            "first_moment": self.first_moment,
            "canonical_fortran_order": self.canonical_fortran_order,
            "growth_axis": self.growth_axis,
            "current_shape": self.current_shape,
            "batch_shape": self.batch_shape,
            "expected_non_growth_shape": self.expected_non_growth_shape,
            "actual_non_growth_shape": self.actual_non_growth_shape,
            "library_message": self.library_message,
            "note": self.note,
        }


@dataclass
class ViewSetResult:
    set_id: str
    member_ids: list[str]
    expect: str | None
    compatible: bool
    expectation_met: bool | None
    distinct_native_growth_axes: list[str]
    growth_order_conflict: bool
    members: list[dict[str, Any]]

    def to_dict(self) -> dict[str, Any]:
        return {
            "set_id": self.set_id,
            "member_ids": self.member_ids,
            "expect": self.expect,
            "compatible": self.compatible,
            "expectation_met": self.expectation_met,
            "distinct_native_growth_axes": self.distinct_native_growth_axes,
            "growth_order_conflict": self.growth_order_conflict,
            "members": self.members,
        }


@dataclass
class MomentValueCheck:
    moment_id: str
    in_file: bool
    values_ok: bool | None
    checked: int
    mismatches: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "moment_id": self.moment_id,
            "in_file": self.in_file,
            "values_ok": self.values_ok,
            "checked": self.checked,
            "mismatches": self.mismatches,
        }


@dataclass
class IllegalGrowthWitness:
    batch_id: str
    prev_shape: list[int]
    bad_shape: list[int]
    forced_reheader_shape: list[int]
    axis_names: list[str]
    first_conflict_coord: list[int]
    first_conflict_names: dict[str, int]
    stored_element: int
    stored_file_offset: int | None
    forced_header_element: int
    forced_header_file_offset: int | None
    naive_tail_start_element: int
    new_axis_cell_local_coord: list[int]
    new_axis_cell_naive_element: int
    new_axis_cell_naive_file_offset: int | None
    stored_value_at_conflict: Any = None
    forced_offset_value: Any = None
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {k: v for k, v in self.__dict__.items()}


@dataclass
class ManifestResult:
    name: str
    description: str
    manifest_path: str | None
    base_dir: str
    header: dict[str, Any] | None
    resolved_npy_path: str | None
    axis_names: list[str]
    canonical_fortran_order: bool
    dtype_token: str
    itemsize: int
    data_offset: int | None
    stages: list[StageShape]
    contracts: list[BatchContract]
    future_contracts: list[BatchContract]
    views: list[ViewVerdict]
    matrix: list[ViewVerdict]
    view_sets: list[ViewSetResult]
    moment_value_checks: list[MomentValueCheck]
    illegal_growth_witness: IllegalGrowthWitness | None
    expectations_met: bool
    errors: list[str]

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": MANIFEST_SCHEMA,
            "name": self.name,
            "description": self.description,
            "manifest_path": self.manifest_path,
            "base_dir": self.base_dir,
            "header": self.header,
            "resolved_npy_path": self.resolved_npy_path,
            "axis_names": self.axis_names,
            "canonical_fortran_order": self.canonical_fortran_order,
            "canonical_order": "F" if self.canonical_fortran_order else "C",
            "dtype_token": self.dtype_token,
            "itemsize": self.itemsize,
            "data_offset": self.data_offset,
            "stages": [s.to_dict() for s in self.stages],
            "contracts": [c.to_dict() for c in self.contracts],
            "future_contracts": [c.to_dict() for c in self.future_contracts],
            "views": [v.to_dict() for v in self.views],
            "matrix": [v.to_dict() for v in self.matrix],
            "view_sets": [s.to_dict() for s in self.view_sets],
            "moment_value_checks": [c.to_dict() for c in self.moment_value_checks],
            "illegal_growth_witness": (
                self.illegal_growth_witness.to_dict()
                if self.illegal_growth_witness
                else None
            ),
            "expectations_met": self.expectations_met,
            "errors": self.errors,
        }


def load_manifest(path: str | Path) -> dict[str, Any]:
    path = Path(path)
    with path.open("r", encoding="utf-8") as fp:
        manifest = json.load(fp)
    if not isinstance(manifest, dict):
        raise ValueError(f"{path}: manifest must be a JSON object")
    return manifest


def _dtype_token(dtype: np.dtype | None, name: str | None) -> tuple[str, int, np.dtype]:
    if dtype is not None:
        return f"{dtype.kind}{dtype.itemsize}", int(dtype.itemsize), dtype
    dt = np.dtype(name or "float64")
    return f"{dt.kind}{dt.itemsize}", int(dt.itemsize), dt


def _resolve_path(
    raw: str, base_dir: Path, manifest_dir: Path | None
) -> Path | None:
    p = Path(raw)
    candidates = []
    if p.is_absolute():
        candidates.append(p)
    else:
        candidates.append(base_dir / p)
        if manifest_dir is not None:
            candidates.append(manifest_dir / p)
            candidates.append(manifest_dir / ".." / p)
    for candidate in candidates:
        if candidate.exists():
            return candidate.resolve()
    return candidates[0].resolve() if candidates else None


def _contract(
    batch_id: str,
    current_shape: tuple[int, ...],
    batch_shape: tuple[int, ...],
    canonical_fortran: bool,
    *,
    first_moment: bool = False,
) -> BatchContract:
    n = len(current_shape)
    gc = growth_axis_for_order(canonical_fortran, n)
    if canonical_fortran:
        expected_non_growth = list(current_shape[:-1])
        actual_non_growth = list(batch_shape[:-1])
    else:
        expected_non_growth = list(current_shape[1:])
        actual_non_growth = list(batch_shape[1:])
    legal = first_moment or expected_non_growth == actual_non_growth and (
        len(batch_shape) == n
    )
    return BatchContract(
        batch_id=batch_id,
        legal=legal,
        first_moment=first_moment,
        canonical_fortran_order=canonical_fortran,
        growth_axis=gc,
        current_shape=list(current_shape),
        batch_shape=list(batch_shape),
        expected_non_growth_shape=expected_non_growth,
        actual_non_growth_shape=actual_non_growth,
        library_message=(None if legal else LIBRARY_SHAPE_MESSAGE),
        note=(
            "first moment creates the file via write_array"
            if first_moment
            else (
                "non-growth dimensions match the npy-append-array contract"
                if legal
                else "batch changes a non-growth axis; NpyAppendArray.append raises"
            )
        ),
    )


def _spec_from_dict(
    raw: dict[str, Any], axis_names: Sequence[str]
) -> ViewSpec:
    order_raw = raw["axis_order"]
    axis_order: list[int] = []
    for item in order_raw:
        if isinstance(item, int):
            axis_order.append(int(item))
        else:
            name = str(item)
            if name not in axis_names:
                raise ValueError(
                    f"view {raw.get('id')}: unknown axis name {name!r}; "
                    f"known: {list(axis_names)}"
                )
            axis_order.append(axis_names.index(name))
    return ViewSpec(
        view_id=str(raw["id"]),
        axis_order=tuple(axis_order),
        fortran_order=bool(raw.get("fortran_order", False)),
        label=str(raw.get("label", raw["id"])),
        expect=raw.get("expect"),
        dtype=raw.get("dtype"),
    )


def _enrich_witness_values(
    verdict: ViewVerdict,
    npy_path: Path | None,
    header: NpyHeader | None,
) -> None:
    witness = verdict.first_conflict
    if witness is None or npy_path is None or header is None:
        return
    canonical_value = read_element_at(
        npy_path, header.data_offset, witness.canonical_element, header.dtype
    )
    view_value = read_element_at(
        npy_path, header.data_offset, witness.view_element, header.dtype
    )
    witness.canonical_value = canonical_value
    witness.view_value_at_mapped_offset = view_value


def _build_illegal_witness(
    violation: BatchContract,
    axis_names: Sequence[str],
    canonical_fortran: bool,
    itemsize: int,
    data_offset: int | None,
    npy_path: Path | None,
    header: NpyHeader | None,
) -> IllegalGrowthWitness:
    prev = tuple(violation.current_shape)
    bad = tuple(violation.batch_shape)
    n = len(prev)
    gc = violation.growth_axis

    forced = list(prev)
    for j in range(n):
        if j == gc:
            forced[j] = prev[j] + bad[j]
        else:
            forced[j] = bad[j]
    forced_t = tuple(forced)

    # First existing-cell coordinate whose address changes under the forced
    # reheader that adopts the new non-growth size.
    first_coord: tuple[int, ...] | None = None
    k_stored = k_forced = -1
    for coord in product(*(range(d) for d in prev)):
        ks = canonical_element_index(prev, coord, canonical_fortran)
        kf = canonical_element_index(forced_t, coord, canonical_fortran)
        if ks != kf:
            first_coord = coord
            k_stored, k_forced = ks, kf
            break
    if first_coord is None:  # pragma: no cover - contract violation implies it
        first_coord = tuple(0 for _ in prev)
        k_stored = canonical_element_index(prev, first_coord, canonical_fortran)
        k_forced = canonical_element_index(forced_t, first_coord, canonical_fortran)

    # The offending new-axis cell inside the bad payload (first coordinate
    # where the expanded non-growth axis is 1).
    new_axis = next(
        j
        for j in range(n)
        if j != gc and bad[j] != prev[j]
    )
    local_cell = [0] * n
    local_cell[new_axis] = 1
    batch_flat_index = canonical_element_index(bad, tuple(local_cell), canonical_fortran)
    naive_tail_start = int(np.prod(prev))
    naive_new_cell = naive_tail_start + int(batch_flat_index)

    stored_value = forced_value = None
    if npy_path is not None and header is not None:
        stored_value = read_element_at(
            npy_path, header.data_offset, k_stored, header.dtype
        )
        forced_value = read_element_at(
            npy_path, header.data_offset, k_forced, header.dtype
        )

    def off(k: int) -> int | None:
        return data_offset + itemsize * k if data_offset is not None else None

    return IllegalGrowthWitness(
        batch_id=violation.batch_id,
        prev_shape=list(prev),
        bad_shape=list(bad),
        forced_reheader_shape=list(forced_t),
        axis_names=list(axis_names),
        first_conflict_coord=[int(x) for x in first_coord],
        first_conflict_names={
            axis_names[j]: int(first_coord[j]) for j in range(n)
        },
        stored_element=int(k_stored),
        stored_file_offset=off(k_stored),
        forced_header_element=int(k_forced),
        forced_header_file_offset=off(k_forced),
        naive_tail_start_element=naive_tail_start,
        new_axis_cell_local_coord=local_cell,
        new_axis_cell_naive_element=int(naive_new_cell),
        new_axis_cell_naive_file_offset=off(naive_new_cell),
        stored_value_at_conflict=stored_value,
        forced_offset_value=forced_value,
        detail=(
            f"批次 {violation.batch_id} 让非增长轴 "
            f"{axis_names[new_axis]} 从 {prev[new_axis]} 变成 {bad[new_axis]}；"
            "npy-append-array 在形状核对阶段、任何写入之前即抛出 ValueError。"
            f"若强行把头改成 {list(forced_t)} 以接纳该批，既有单元 "
            f"{ {axis_names[j]: first_coord[j] for j in range(n)} } 的地址会从元素 "
            f"{k_stored} 移到元素 {k_forced}，恰好撞入尾部追加区，"
            "因此该批次与原 C 档增长契约明确不相容。"
        ),
    )


def run_manifest(
    manifest: dict[str, Any] | str | Path,
    *,
    manifest_path: str | Path | None = None,
    base_dir: str | Path | None = None,
    read_bytes: bool = True,
) -> ManifestResult:
    if isinstance(manifest, (str, Path)):
        manifest_path = Path(manifest)
        manifest = load_manifest(manifest_path)
    manifest_path_obj = Path(manifest_path) if manifest_path is not None else None
    manifest_dir = manifest_path_obj.parent if manifest_path_obj is not None else None

    errors: list[str] = []
    canonical_cfg = manifest.get("canonical", {}) or {}
    axis_names = list(canonical_cfg.get("axis_names", ["axis0", "axis1", "axis2"]))
    n_dim = len(axis_names)

    base = Path(base_dir) if base_dir is not None else (
        (manifest_dir / str(manifest.get("base_dir", "."))).resolve()
        if manifest_dir is not None
        else Path(manifest.get("base_dir", "."))
    )
    base = base.resolve()

    header: NpyHeader | None = None
    resolved_path: Path | None = None
    raw_path = canonical_cfg.get("path")
    if raw_path:
        resolved_path = _resolve_path(str(raw_path), base, manifest_dir)
        if resolved_path is not None and resolved_path.exists() and read_bytes:
            try:
                header = read_npy_header(resolved_path)
            except (OSError, ValueError) as exc:
                errors.append(f"cannot read NPY header {resolved_path}: {exc}")
                header = None
        elif resolved_path is not None and not resolved_path.exists():
            errors.append(f"canonical NPY path does not exist: {resolved_path}")

    if header is not None:
        canonical_fortran = header.fortran_order
        dtype_token, itemsize, _dtype = _dtype_token(header.dtype, None)
        data_offset = header.data_offset
        header_dict = header.to_dict()
        if canonical_cfg.get("fortran_order") is not None and (
            bool(canonical_cfg["fortran_order"]) != canonical_fortran
        ):
            errors.append(
                "manifest canonical.fortran_order disagrees with the real header"
            )
        if canonical_cfg.get("dtype") is not None:
            cfg_token, _, _ = _dtype_token(None, str(canonical_cfg["dtype"]))
            if cfg_token != dtype_token:
                errors.append(
                    f"manifest dtype {cfg_token} disagrees with header {dtype_token}"
                )
    else:
        canonical_fortran = bool(canonical_cfg.get("fortran_order", False))
        dtype_token, itemsize, _dtype = _dtype_token(
            None, canonical_cfg.get("dtype", "int64")
        )
        data_offset = None
        header_dict = None

    # ---- moments -> cumulative stages + contract checks
    moments = list(manifest.get("moments", []) or [])
    stages: list[StageShape] = []
    contracts: list[BatchContract] = []
    cumulative: tuple[int, ...] | None = None
    violation_contract: BatchContract | None = None

    for moment in moments:
        m_id = str(moment.get("id", f"moment-{len(contracts) + 1}"))
        shape = tuple(int(x) for x in moment["shape"])
        if cumulative is None:
            cumulative = shape
            stages.append(StageShape(m_id, cumulative, "moment"))
            contracts.append(
                _contract(m_id, shape, shape, canonical_fortran, first_moment=True)
            )
            continue
        contract = _contract(m_id, cumulative, shape, canonical_fortran)
        contracts.append(contract)
        if contract.legal:
            new_cum = list(cumulative)
            gc = contract.growth_axis
            new_cum[gc] += shape[gc]
            cumulative = tuple(new_cum)
            stages.append(StageShape(m_id, cumulative, "moment"))
        else:
            violation_contract = contract
            break

    # Header-only / no-moment scenarios: seed the current header shape.
    if not stages:
        seed_shape = canonical_cfg.get("initial_shape")
        if seed_shape is None and header is not None:
            seed_shape = list(header.shape)
        if seed_shape is not None:
            stages.append(
                StageShape(
                    str(canonical_cfg.get("header_stage_id", "header")),
                    tuple(int(x) for x in seed_shape),
                    "header",
                )
            )

    # ---- planned future batches (symbolic stages + contracts)
    future_batches = list(manifest.get("future_batches", []) or [])
    future_contracts: list[BatchContract] = []
    planning_shape = stages[-1].shape if stages else None
    for fb in future_batches:
        f_id = str(fb.get("id", f"future-{len(future_contracts) + 1}"))
        f_shape = tuple(int(x) for x in fb["shape"])
        if planning_shape is None:
            planning_shape = f_shape
            stages.append(StageShape(f_id, planning_shape, "future"))
            future_contracts.append(
                _contract(f_id, f_shape, f_shape, canonical_fortran, first_moment=True)
            )
            continue
        contract = _contract(f_id, planning_shape, f_shape, canonical_fortran)
        future_contracts.append(contract)
        if contract.legal:
            new_shape = list(planning_shape)
            new_shape[contract.growth_axis] += f_shape[contract.growth_axis]
            planning_shape = tuple(new_shape)
            stages.append(StageShape(f_id, planning_shape, "future"))

    if not stages:
        raise ValueError(
            f"manifest {manifest.get('name')!r}: no moments, initial_shape or header"
        )

    # ---- explicit candidate views
    view_specs = [_spec_from_dict(v, axis_names) for v in manifest.get("views", [])]
    verdicts: list[ViewVerdict] = []
    for spec in view_specs:
        verdicts.append(
            evaluate_view(
                spec,
                axis_names,
                stages,
                canonical_fortran_order=canonical_fortran,
                dtype_itemsize=itemsize,
                dtype_name=spec.dtype or dtype_token,
                canonical_dtype_name=dtype_token,
                data_offset=data_offset,
                future_batches=future_batches,
            )
        )

    # ---- full permutation x order matrix
    matrix: list[ViewVerdict] = []
    if manifest.get("include_matrix", False):
        for spec in all_permutation_specs(axis_names):
            matrix.append(
                evaluate_view(
                    spec,
                    axis_names,
                    stages,
                    canonical_fortran_order=canonical_fortran,
                    dtype_itemsize=itemsize,
                    dtype_name=dtype_token,
                    canonical_dtype_name=dtype_token,
                    data_offset=data_offset,
                )
            )

    if read_bytes and resolved_path is not None and header is not None:
        for verdict in verdicts + matrix:
            _enrich_witness_values(verdict, resolved_path, header)

    # ---- moment values vs real file bytes
    value_checks: list[MomentValueCheck] = []
    if read_bytes and resolved_path is not None and header is not None and moments:
        elem_cursor = 0
        for moment in moments:
            m_id = str(moment.get("id", "moment"))
            shape = tuple(int(x) for x in moment["shape"])
            values = moment.get("values")
            writes_to_file = bool(moment.get("append", True))
            if values is None or not writes_to_file:
                value_checks.append(
                    MomentValueCheck(
                        moment_id=m_id,
                        in_file=writes_to_file,
                        values_ok=None,
                        checked=0,
                    )
                )
                elem_cursor += int(np.prod(shape)) if writes_to_file else 0
                continue
            mismatches = []
            checked = 0
            for flat_index, expected in enumerate(values):
                elem_index = elem_cursor + flat_index
                actual = read_element_at(
                    resolved_path, header.data_offset, elem_index, header.dtype
                )
                checked += 1
                if actual is None or int(actual) != int(expected):
                    mismatches.append(
                        {
                            "flat_index": flat_index,
                            "element_index": elem_index,
                            "expected": expected,
                            "actual": actual,
                        }
                    )
                    if len(mismatches) >= 5:
                        break
            value_checks.append(
                MomentValueCheck(
                    moment_id=m_id,
                    in_file=True,
                    values_ok=not mismatches,
                    checked=checked,
                    mismatches=mismatches,
                )
            )
            elem_cursor += int(np.prod(shape))

    # ---- view sets
    verdict_by_id = {v.view_id: v for v in verdicts}
    view_sets: list[ViewSetResult] = []
    for raw_set in manifest.get("view_sets", []) or []:
        set_id = str(raw_set["id"])
        member_ids = [str(m) for m in raw_set["members"]]
        members = []
        growth_axes: list[str] = []
        compatible = True
        for mid in member_ids:
            v = verdict_by_id.get(mid)
            if v is None:
                compatible = False
                members.append({"view_id": mid, "error": "view not found in manifest"})
                continue
            compatible = compatible and v.passed
            growth_name = axis_names[v.native_growth_axis]
            growth_axes.append(growth_name)
            members.append(
                {
                    "view_id": v.view_id,
                    "label": v.label,
                    "axis_order_names": list(v.axis_order_names),
                    "order": v.order_char,
                    "passed": v.passed,
                    "first_slice_feasible": v.first_slice_feasible,
                    "native_growth_axis": growth_name,
                    "failure_reasons": v.failure_reasons,
                    "first_conflict": v.first_conflict.to_dict()
                    if v.first_conflict
                    else None,
                }
            )
        distinct = list(dict.fromkeys(growth_axes))
        conflict = len(distinct) > 1
        expect = raw_set.get("expect")
        expectation_met = None
        if expect in ("compatible", "incompatible"):
            expectation_met = compatible == (expect == "compatible")
        view_sets.append(
            ViewSetResult(
                set_id=set_id,
                member_ids=member_ids,
                expect=expect,
                compatible=compatible,
                expectation_met=expectation_met,
                distinct_native_growth_axes=distinct,
                growth_order_conflict=conflict,
                members=members,
            )
        )

    # ---- illegal non-growth growth witness
    illegal_witness = None
    if violation_contract is not None:
        illegal_witness = _build_illegal_witness(
            violation_contract,
            axis_names,
            canonical_fortran,
            itemsize,
            data_offset,
            resolved_path if read_bytes else None,
            header,
        )

    expectations: list[bool] = []
    for v in verdicts:
        if v.expectation_met is not None:
            expectations.append(v.expectation_met)
    for s in view_sets:
        if s.expectation_met is not None:
            expectations.append(s.expectation_met)
    for c in contracts + future_contracts:
        if c.first_moment:
            continue
        # Manifest-declared illegal batches are expected to violate.
        expected_legal = not (
            c.batch_id in {
                str(m.get("id"))
                for m in moments
                if m.get("expect_contract") == "violation"
            }
        )
        expectations.append(c.legal == expected_legal)
    expectations_met = all(expectations) and not errors

    return ManifestResult(
        name=str(manifest.get("name", manifest_path_obj.name if manifest_path_obj else "manifest")),
        description=str(manifest.get("description", "")),
        manifest_path=str(manifest_path_obj) if manifest_path_obj else None,
        base_dir=str(base),
        header=header_dict,
        resolved_npy_path=str(resolved_path) if resolved_path else None,
        axis_names=axis_names,
        canonical_fortran_order=canonical_fortran,
        dtype_token=dtype_token,
        itemsize=itemsize,
        data_offset=data_offset,
        stages=stages,
        contracts=contracts,
        future_contracts=future_contracts,
        views=verdicts,
        matrix=matrix,
        view_sets=view_sets,
        moment_value_checks=value_checks,
        illegal_growth_witness=illegal_witness,
        expectations_met=expectations_met,
        errors=errors,
    )

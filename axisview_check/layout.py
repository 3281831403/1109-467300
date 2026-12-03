"""Axis permutation / C-vs-F layout math and the stability verdict.

The canonical archive is written by the device in C order with axes named
by ``axis_names`` (typically ``("time", "station", "component")``).  A
candidate report header is described by a :class:`ViewSpec`: a permutation
of the canonical axes that becomes the new header's dimension order, plus
the NPY ``fortran_order`` flag of the *new* header.

The growth contract mirrors ``npy_append_array.NpyAppendArray.append``:

* C-order header (``fortran_order=False``) grows axis **0**;
* Fortran-order header (``fortran_order=True``) grows the **last** axis;
* every appended payload must match all non-growth dimensions.

A byte-only view is legal exactly when, at every observed/planned shape
stage, the view's coordinate-to-element map equals the canonical map over
the cells that exist, the view's native append axis is the same physical
growth axis (time), and the dtype is unchanged.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from itertools import product
from math import prod
from typing import Any, Iterator, Sequence

ENUM_CELL_LIMIT = 200_000


# ---------------------------------------------------------------------------
# Pure stride / address math
# ---------------------------------------------------------------------------


def growth_axis_for_order(fortran_order: bool, ndim: int) -> int:
    """Return the growth axis index, matching npy-append-array's rule.

    C order -> axis 0.  Fortran order -> the last axis (normalized index
    ``ndim - 1``; the library uses ``-1``).
    """

    return ndim - 1 if fortran_order else 0


def c_strides(shape: Sequence[int]) -> tuple[int, ...]:
    """Element strides for C (row-major) order."""

    return tuple(prod(shape[i + 1 :]) for i in range(len(shape)))


def f_strides(shape: Sequence[int]) -> tuple[int, ...]:
    """Element strides for Fortran (column-major) order."""

    return tuple(prod(shape[:i]) for i in range(len(shape)))


def canonical_strides(
    shape: Sequence[int], canonical_fortran_order: bool = False
) -> tuple[int, ...]:
    return f_strides(shape) if canonical_fortran_order else c_strides(shape)


def view_layout(
    axis_order: Sequence[int],
    view_fortran_order: bool,
    shape: Sequence[int],
) -> tuple[tuple[int, ...], tuple[int, ...]]:
    """Return ``(view_shape, view_element_strides_by_view_position)``.

    ``axis_order[r]`` is the canonical axis index placed at view position
    ``r``.  ``shape`` is the *canonical* cumulative shape at one stage.
    """

    view_shape = tuple(int(shape[j]) for j in axis_order)
    strides = f_strides(view_shape) if view_fortran_order else c_strides(view_shape)
    return view_shape, strides


def weights_by_canonical_axis(
    axis_order: Sequence[int],
    view_fortran_order: bool,
    shape: Sequence[int],
) -> list[int]:
    """View element stride of each canonical axis (indexed by canonical id)."""

    _, strides = view_layout(axis_order, view_fortran_order, shape)
    weights = [0] * len(shape)
    for view_pos, canonical_axis in enumerate(axis_order):
        weights[canonical_axis] = int(strides[view_pos])
    return weights


def canonical_element_index(
    shape: Sequence[int],
    coord: Sequence[int],
    canonical_fortran_order: bool = False,
) -> int:
    strides = canonical_strides(shape, canonical_fortran_order)
    return sum(int(c) * int(s) for c, s in zip(coord, strides))


def view_element_index(
    axis_order: Sequence[int],
    view_fortran_order: bool,
    shape: Sequence[int],
    coord: Sequence[int],
) -> int:
    weights = weights_by_canonical_axis(axis_order, view_fortran_order, shape)
    return sum(int(coord[j]) * weights[j] for j in range(len(shape)))


def canonical_slab_elements(
    shape: Sequence[int], canonical_fortran_order: bool = False
) -> int:
    """Element count of one tail-append slab (all non-growth axes)."""

    gc = growth_axis_for_order(canonical_fortran_order, len(shape))
    return prod(d for j, d in enumerate(shape) if j != gc)


def iter_coords(shape: Sequence[int], limit: int | None = None) -> Iterator[tuple[int, ...]]:
    """Iterate canonical C-enumeration coordinates (last axis fastest)."""

    total = prod(shape)
    if limit is not None and total > limit:
        return
    for coord in product(*(range(int(d)) for d in shape)):
        yield coord


def formula_text(
    axis_names: Sequence[str],
    weights: Sequence[int],
    itemsize: int,
    data_offset: int | None = None,
) -> str:
    """Human-readable byte-address formula with concrete coefficients."""

    terms = [f"{weights[j]}*{axis_names[j]}" for j in range(len(axis_names))]
    element_formula = " + ".join(terms)
    if data_offset is None:
        return f"payload_byte = {itemsize}*({element_formula})"
    return (
        f"file_offset = data_offset({data_offset}) + {itemsize}*({element_formula})"
    )


# ---------------------------------------------------------------------------
# Verdict data structures
# ---------------------------------------------------------------------------


@dataclass
class StageShape:
    """One cumulative shape stage (after a moment/batch or a planned future)."""

    stage_id: str
    shape: tuple[int, ...]
    kind: str = "moment"  # moment | future | header

    def to_dict(self) -> dict[str, Any]:
        return {"stage_id": self.stage_id, "shape": list(self.shape), "kind": self.kind}


@dataclass
class AddressWitness:
    """The first coordinate whose two header maps place it at different bytes."""

    coord: list[int]
    coord_names: dict[str, int]
    stage_id: str
    scope: str  # original_cells | full_domain_probe
    canonical_element: int
    view_element: int
    canonical_payload_byte: int
    view_payload_byte: int
    canonical_file_offset: int | None = None
    view_file_offset: int | None = None
    canonical_value: Any = None
    view_value_at_mapped_offset: Any = None
    detail: str = ""

    @property
    def addresses_differ(self) -> bool:
        return self.canonical_element != self.view_element

    def to_dict(self) -> dict[str, Any]:
        return {
            "coord": self.coord,
            "coord_names": self.coord_names,
            "stage_id": self.stage_id,
            "scope": self.scope,
            "canonical_element": self.canonical_element,
            "view_element": self.view_element,
            "canonical_payload_byte": self.canonical_payload_byte,
            "view_payload_byte": self.view_payload_byte,
            "canonical_file_offset": self.canonical_file_offset,
            "view_file_offset": self.view_file_offset,
            "canonical_value": self.canonical_value,
            "view_value_at_mapped_offset": self.view_value_at_mapped_offset,
            "addresses_differ": self.addresses_differ,
            "detail": self.detail,
        }


@dataclass
class ViewSpec:
    view_id: str
    axis_order: tuple[int, ...]
    fortran_order: bool
    label: str = ""
    expect: str | None = None  # "pass" | "fail" | None
    dtype: str | None = None

    @property
    def order_char(self) -> str:
        return "F" if self.fortran_order else "C"


@dataclass
class ViewVerdict:
    view_id: str
    label: str
    axis_order: tuple[int, ...]
    axis_order_names: tuple[str, ...]
    fortran_order: bool
    order_char: str
    view_shapes: list[tuple[int, ...]]
    axis_map: list[dict[str, Any]]
    native_growth_position: int
    native_growth_axis: int
    canonical_growth_axis: int
    growth_axis_matches: bool
    growth_stride_elements: int
    canonical_slab_elements: int
    growth_stride_matches: bool
    dtype_matches: bool
    first_slice_feasible: bool
    original_alias_ok: bool
    whole_domain_alias_ok: bool
    payload_reception_ok: bool
    passed: bool
    failure_reasons: list[str] = field(default_factory=list)
    first_conflict: AddressWitness | None = None
    conflict_counts: dict[str, int] = field(default_factory=dict)
    element_formula: str = ""
    byte_formula: str = ""
    allowed_next_batches: list[dict[str, Any]] = field(default_factory=list)
    required_growth_in_view_order: dict[str, Any] | None = None
    expect: str | None = None
    expectation_met: bool | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "view_id": self.view_id,
            "label": self.label,
            "axis_order": list(self.axis_order),
            "axis_order_names": list(self.axis_order_names),
            "fortran_order": self.fortran_order,
            "order": self.order_char,
            "view_shapes": [list(s) for s in self.view_shapes],
            "axis_map": self.axis_map,
            "native_growth_position": self.native_growth_position,
            "native_growth_axis": self.native_growth_axis,
            "canonical_growth_axis": self.canonical_growth_axis,
            "growth_axis_matches": self.growth_axis_matches,
            "growth_stride_elements": self.growth_stride_elements,
            "canonical_slab_elements": self.canonical_slab_elements,
            "growth_stride_matches": self.growth_stride_matches,
            "dtype_matches": self.dtype_matches,
            "first_slice_feasible": self.first_slice_feasible,
            "original_alias_ok": self.original_alias_ok,
            "whole_domain_alias_ok": self.whole_domain_alias_ok,
            "payload_reception_ok": self.payload_reception_ok,
            "passed": self.passed,
            "failure_reasons": self.failure_reasons,
            "first_conflict": self.first_conflict.to_dict() if self.first_conflict else None,
            "conflict_counts": self.conflict_counts,
            "element_formula": self.element_formula,
            "byte_formula": self.byte_formula,
            "allowed_next_batches": self.allowed_next_batches,
            "required_growth_in_view_order": self.required_growth_in_view_order,
            "expect": self.expect,
            "expectation_met": self.expectation_met,
        }


# ---------------------------------------------------------------------------
# Evaluation
# ---------------------------------------------------------------------------


def _make_witness(
    spec: ViewSpec,
    axis_names: Sequence[str],
    canonical_fortran: bool,
    stage: StageShape,
    coord: Sequence[int],
    scope: str,
    itemsize: int,
    data_offset: int | None,
    detail: str = "",
) -> AddressWitness:
    kc = canonical_element_index(stage.shape, coord, canonical_fortran)
    kv = view_element_index(spec.axis_order, spec.fortran_order, stage.shape, coord)
    names = {axis_names[j]: int(coord[j]) for j in range(len(axis_names))}
    return AddressWitness(
        coord=[int(x) for x in coord],
        coord_names=names,
        stage_id=stage.stage_id,
        scope=scope,
        canonical_element=int(kc),
        view_element=int(kv),
        canonical_payload_byte=int(itemsize * kc),
        view_payload_byte=int(itemsize * kv),
        canonical_file_offset=(data_offset + itemsize * kc if data_offset is not None else None),
        view_file_offset=(data_offset + itemsize * kv if data_offset is not None else None),
        detail=detail,
    )


def _analytic_first_conflict(
    spec: ViewSpec,
    axis_names: Sequence[str],
    canonical_fortran: bool,
    stage: StageShape,
    itemsize: int,
    data_offset: int | None,
) -> AddressWitness | None:
    """First C-enumeration coordinate exposed by unequal active weights."""

    wc = canonical_strides(stage.shape, canonical_fortran)
    wv = weights_by_canonical_axis(spec.axis_order, spec.fortran_order, stage.shape)
    mismatching = [
        j
        for j in range(len(stage.shape))
        if stage.shape[j] > 1 and wc[j] != wv[j]
    ]
    if not mismatching:
        return None
    j_fastest = max(mismatching)
    coord = [0] * len(stage.shape)
    coord[j_fastest] = 1
    return _make_witness(
        spec,
        axis_names,
        canonical_fortran,
        stage,
        coord,
        "full_domain_probe",
        itemsize,
        data_offset,
        detail=(
            f"fastest active axis with differing stride is "
            f"{axis_names[j_fastest]} (canonical weight {wc[j_fastest]} vs "
            f"view weight {wv[j_fastest]})"
        ),
    )


def evaluate_view(
    spec: ViewSpec,
    axis_names: Sequence[str],
    stages: Sequence[StageShape],
    *,
    canonical_fortran_order: bool = False,
    dtype_itemsize: int = 8,
    dtype_name: str | None = None,
    canonical_dtype_name: str | None = None,
    data_offset: int | None = None,
    future_batches: Sequence[dict[str, Any]] = (),
    enum_limit: int = ENUM_CELL_LIMIT,
) -> ViewVerdict:
    """Evaluate one candidate view against all shape stages."""

    n_dim = len(axis_names)
    if len(spec.axis_order) != n_dim or sorted(spec.axis_order) != list(range(n_dim)):
        raise ValueError(
            f"view {spec.view_id}: axis_order {spec.axis_order} must be a "
            f"permutation of 0..{n_dim - 1} named {list(axis_names)}"
        )

    gc = growth_axis_for_order(canonical_fortran_order, n_dim)
    g_pos = growth_axis_for_order(spec.fortran_order, n_dim)
    g_axis = spec.axis_order[g_pos]

    final_stage = stages[-1]
    final_shape = final_stage.shape
    view_shapes = [
        tuple(view_layout(spec.axis_order, spec.fortran_order, st.shape)[0])
        for st in stages
    ]

    canon_weights_final = canonical_strides(final_shape, canonical_fortran_order)
    view_weights_final = weights_by_canonical_axis(
        spec.axis_order, spec.fortran_order, final_shape
    )
    _, view_strides_by_pos = view_layout(
        spec.axis_order, spec.fortran_order, final_shape
    )
    growth_stride = int(view_strides_by_pos[g_pos])
    slab = canonical_slab_elements(final_shape, canonical_fortran_order)

    axis_map = []
    for r, canon_j in enumerate(spec.axis_order):
        axis_map.append(
            {
                "view_position": r,
                "view_axis_name": axis_names[canon_j],
                "canonical_axis_index": canon_j,
                "view_dimension_at_final_stage": int(
                    view_shapes[-1][r]
                ),
                "view_element_stride": int(view_strides_by_pos[r]),
                "canonical_element_stride": int(canon_weights_final[canon_j]),
                "is_native_growth_position": r == g_pos,
                "is_canonical_growth_axis": canon_j == gc,
            }
        )

    growth_axis_matches = g_axis == gc
    growth_stride_matches = growth_stride == slab
    dtype_matches = (
        dtype_name is None
        or canonical_dtype_name is None
        or dtype_name == canonical_dtype_name
    )

    # ---- whole-domain weight equality at every stage (exact for all cells)
    whole_ok = True
    domain_fail_stage: StageShape | None = None
    for st in stages:
        wc = canonical_strides(st.shape, canonical_fortran_order)
        wv = weights_by_canonical_axis(spec.axis_order, spec.fortran_order, st.shape)
        if any(st.shape[j] > 1 and wc[j] != wv[j] for j in range(n_dim)):
            whole_ok = False
            domain_fail_stage = st
            break

    # ---- exhaustive scan of the FIRST moment's original cells
    original_shape = stages[0].shape
    original_total = prod(original_shape)
    original_alias_ok = True
    first_conflict: AddressWitness | None = None
    conflict_counts: dict[str, int] = {}
    enumerable = original_total <= enum_limit

    if enumerable:
        original_coords = list(iter_coords(original_shape))
        first_stage_conflict: AddressWitness | None = None
        for st in stages:
            mismatches = 0
            stage_first: AddressWitness | None = None
            for coord in original_coords:
                kc = canonical_element_index(st.shape, coord, canonical_fortran_order)
                kv = view_element_index(
                    spec.axis_order, spec.fortran_order, st.shape, coord
                )
                if kc != kv:
                    mismatches += 1
                    if stage_first is None:
                        stage_first = _make_witness(
                            spec,
                            axis_names,
                            canonical_fortran_order,
                            st,
                            coord,
                            "original_cells",
                            dtype_itemsize,
                            data_offset,
                            detail=(
                                "first original cell in canonical C enumeration "
                                "whose byte address changes under the new header"
                            ),
                        )
            conflict_counts[st.stage_id] = mismatches
            if mismatches and first_stage_conflict is None:
                first_stage_conflict = stage_first
            if mismatches:
                original_alias_ok = False
        first_conflict = first_stage_conflict
    else:
        conflict_counts["_enumeration_skipped"] = int(original_total)
        if domain_fail_stage is not None:
            first_conflict = _analytic_first_conflict(
                spec,
                axis_names,
                canonical_fortran_order,
                domain_fail_stage,
                dtype_itemsize,
                data_offset,
            )
        original_alias_ok = whole_ok

    # First-slice feasibility: the view maps the initial moment's cells
    # correctly under the INITIAL stage header (singleton axes may hide a
    # wrong digit weighting).
    initial_stage = stages[0]
    wc0 = canonical_strides(initial_stage.shape, canonical_fortran_order)
    wv0 = weights_by_canonical_axis(
        spec.axis_order, spec.fortran_order, initial_stage.shape
    )
    if enumerable:
        first_slice_feasible = conflict_counts.get(initial_stage.stage_id, 0) == 0
    else:
        first_slice_feasible = all(
            initial_stage.shape[j] == 1 or wc0[j] == wv0[j]
            for j in range(n_dim)
        )

    payload_reception_ok = whole_ok and growth_axis_matches and growth_stride_matches

    reasons: list[str] = []
    if not dtype_matches:
        reasons.append(
            f"dtype 发生变化：视图={dtype_name!r}，原档={canonical_dtype_name!r}；"
            "任务要求 dtype 与原数不变"
        )
    if not growth_axis_matches:
        reasons.append(
            f"新头的原生追加轴是其位置 {g_pos} 的 "
            f"`{axis_names[g_axis]}`（{spec.order_char}-order 的增长轴），"
            f"但同一 payload 的实际尾部增长轴是 `{axis_names[gc]}`"
            f"（规范轴 {gc}），两者不是同一个物理增长轴"
        )
    if not growth_stride_matches:
        reasons.append(
            f"新头增长轴步长为 {growth_stride} 元素，"
            f"不等于原档一个时间片 slab 的 {slab} 元素"
        )
    if not original_alias_ok:
        reasons.append(
            "进入后续 shape 阶段后，第一个时刻的部分原格不再指向各自的原始字节偏移"
        )
    if not whole_ok and original_alias_ok:
        reasons.append("新追加的批次单元无法被该新头按同一地址一致接收")

    passed = not reasons

    element_formula = formula_text(axis_names, view_weights_final, dtype_itemsize)
    byte_formula = formula_text(
        axis_names, view_weights_final, dtype_itemsize, data_offset
    )

    allowed_next: list[dict[str, Any]] = []
    required_growth: dict[str, Any] | None = None
    for batch in future_batches:
        bshape = tuple(int(d) for d in batch["shape"])
        view_payload_shape = tuple(bshape[r] for r in spec.axis_order)
        entry = {
            "batch_id": batch.get("id"),
            "canonical_payload_shape": list(bshape),
            "view_header_payload_shape": list(view_payload_shape),
            "view_growth_position": g_pos,
            "view_growth_axis_name": axis_names[g_axis],
            "byte_order_of_payload_flatten": spec.order_char,
            "contract_ok": (
                len(bshape) == n_dim
                and all(
                    bshape[j] == final_shape[j]
                    for j in range(n_dim)
                    if j != gc
                )
                and growth_axis_matches
            ),
        }
        allowed_next.append(entry)
        if not growth_axis_matches and required_growth is None:
            required_growth = {
                "view_order": spec.order_char,
                "native_growth_position": g_pos,
                "required_growth_axis": axis_names[g_axis],
                "current_view_shape": list(view_shapes[-1]),
                "next_payload_shape_in_view_order": list(view_payload_shape),
                "note": (
                    "若把该新头当作追加目标，npy-append-array 会沿 "
                    f"`{axis_names[g_axis]}` 增长并要求上述 payload 形状；"
                    f"但真实追加 payload 沿 `{axis_names[gc]}` 增长，"
                    "两个视图对后续块增长次序的要求不同"
                ),
            }

    verdict = ViewVerdict(
        view_id=spec.view_id,
        label=spec.label or spec.view_id,
        axis_order=tuple(spec.axis_order),
        axis_order_names=tuple(axis_names[j] for j in spec.axis_order),
        fortran_order=spec.fortran_order,
        order_char=spec.order_char,
        view_shapes=view_shapes,
        axis_map=axis_map,
        native_growth_position=g_pos,
        native_growth_axis=g_axis,
        canonical_growth_axis=gc,
        growth_axis_matches=growth_axis_matches,
        growth_stride_elements=growth_stride,
        canonical_slab_elements=slab,
        growth_stride_matches=growth_stride_matches,
        dtype_matches=dtype_matches,
        first_slice_feasible=first_slice_feasible,
        original_alias_ok=original_alias_ok,
        whole_domain_alias_ok=whole_ok,
        payload_reception_ok=payload_reception_ok,
        passed=passed,
        failure_reasons=reasons,
        first_conflict=first_conflict,
        conflict_counts=conflict_counts,
        element_formula=element_formula,
        byte_formula=byte_formula,
        allowed_next_batches=allowed_next,
        required_growth_in_view_order=required_growth,
        expect=spec.expect,
    )
    if spec.expect is not None:
        verdict.expectation_met = (passed == (spec.expect == "pass"))
    return verdict


def all_permutation_specs(
    axis_names: Sequence[str],
    *,
    include_orders: Sequence[bool] = (False, True),
    prefix: str = "matrix",
) -> list[ViewSpec]:
    """Build every axis-permutation x C/F candidate (the full verdict matrix)."""

    from itertools import permutations

    specs: list[ViewSpec] = []
    n = len(axis_names)
    for perm in permutations(range(n)):
        for fortran in include_orders:
            order = "F" if fortran else "C"
            name_order = "-".join(axis_names[j] for j in perm)
            specs.append(
                ViewSpec(
                    view_id=f"{prefix}:{order}:{','.join(str(j) for j in perm)}",
                    axis_order=tuple(perm),
                    fortran_order=fortran,
                    label=f"({name_order}) {order}-order",
                )
            )
    return specs

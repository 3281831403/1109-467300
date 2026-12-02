"""Synthetic GRIB shard builders for the hybrid pressure calibration tests.

The builders reproduce the acceptance scenario from the task brief with real
GRIB2 messages written through ecCodes:

* two ensemble members (``number=1`` 甲 and ``number=2`` 乙) both report
  hybrid half-level ``h=5`` as the ``t`` (temperature) forecast field with a
  bitmap mask;
* per-member ``A``/``B`` coefficient component messages tagged with the
  canonical raw parameter codes (0, 3, 240)/(0, 3, 241) and the h=5 label;
* per-member surface-pressure messages (standard Pressure code 0/3/0,
  ``paramId=134``) carrying the member-confirmed Ps;
* a revision-2 delta shard that only replaces member 乙's Ps;
* a legacy shard with h=4 and h=5 A/B components where the h=5 B message has
  no usable half-level label.
"""

from __future__ import annotations

import json
import os
import typing as T

import eccodes  # type: ignore
import numpy as np

GRID_POINTS = 496  # regular_ll_sfc_grib2 sample: 16 longitudes x 31 latitudes

A_PARAMETER_CODE = (0, 3, 240)
B_PARAMETER_CODE = (0, 3, 241)
PRESSURE_PARAMETER_CODE = (0, 3, 0)

MEMBER_JIA = 1
MEMBER_YI = 2

SCENARIO_RUN_DATE = 20261203
SCENARIO_RUN_TIME = 0

LEGACY_RUN_DATE = 20190101

JIA = {
    "member": MEMBER_JIA,
    "label": "甲",
    "A": 100.0,
    "B": 0.5,
    "Ps": 1000.0,
    "mask_positions": (3, 10),
}
YI = {
    "member": MEMBER_YI,
    "label": "乙",
    "A": 200.0,
    "B": 0.5,
    "Ps": 800.0,
    "mask_positions": (5, 495),
}


def _new_message() -> int:
    gid = eccodes.codes_grib_new_from_samples("regular_ll_sfc_grib2")
    eccodes.codes_set(gid, "productDefinitionTemplateNumber", 1)
    return gid


def _configure_run(
    gid: int,
    member: int,
    data_date: int = SCENARIO_RUN_DATE,
    data_time: int = SCENARIO_RUN_TIME,
    step_range: str = "0",
) -> None:
    eccodes.codes_set(gid, "dataDate", int(data_date))
    eccodes.codes_set(gid, "dataTime", int(data_time))
    eccodes.codes_set(gid, "number", int(member))
    eccodes.codes_set(gid, "stepRange", str(step_range))


def _set_hybrid_level(gid: int, level: T.Optional[int], *, missing_label: bool = False) -> None:
    eccodes.codes_set(gid, "typeOfFirstFixedSurface", 105)
    eccodes.codes_set(gid, "scaleFactorOfFirstFixedSurface", 0)
    if missing_label or level is None:
        eccodes.codes_set(gid, "scaledValueOfFirstFixedSurface", 2147483647)
    else:
        eccodes.codes_set(gid, "scaledValueOfFirstFixedSurface", int(level))
    eccodes.codes_set(gid, "typeOfSecondFixedSurface", 255)


def _set_surface_level(gid: int) -> None:
    eccodes.codes_set(gid, "typeOfFirstFixedSurface", 1)
    eccodes.codes_set(gid, "scaleFactorOfFirstFixedSurface", 0)
    eccodes.codes_set(gid, "scaledValueOfFirstFixedSurface", 0)
    eccodes.codes_set(gid, "typeOfSecondFixedSurface", 255)


def _set_raw_parameter(gid: int, code: T.Tuple[int, int, int]) -> None:
    discipline, category, number = code
    eccodes.codes_set(gid, "discipline", int(discipline))
    eccodes.codes_set(gid, "parameterCategory", int(category))
    eccodes.codes_set(gid, "parameterNumber", int(number))


def _append_message(gid: int, path: str) -> None:
    with open(path, "ab") as handle:
        eccodes.codes_write(gid, handle)
    eccodes.codes_release(gid)


def _start_file(path: str) -> None:
    with open(path, "wb") as handle:
        handle.write(b"")


def _constant_values(value: float) -> np.ndarray:
    return np.full(GRID_POINTS, float(value), dtype=np.float64)


def write_data_field(
    path: str,
    *,
    member: int,
    level: int,
    mask_positions: T.Sequence[int] = (),
    data_date: int = SCENARIO_RUN_DATE,
) -> None:
    """Append a masked hybrid-level forecast field (parameter ``t``)."""
    gid = _new_message()
    _configure_run(gid, member, data_date=data_date)
    _set_hybrid_level(gid, level)
    missing_value = -9999.0
    eccodes.codes_set(gid, "bitmapPresent", 1)
    eccodes.codes_set(gid, "missingValue", missing_value)
    values = 10.0 + 0.5 * np.arange(GRID_POINTS, dtype=np.float64) + 100.0 * member
    for position in mask_positions:
        values[int(position)] = missing_value
    eccodes.codes_set_array(gid, "values", values)
    _append_message(gid, path)


def write_coefficient_message(
    path: str,
    *,
    member: int,
    level: T.Optional[int],
    role: str,
    value: float,
    missing_label: bool = False,
    data_date: int = SCENARIO_RUN_DATE,
) -> None:
    """Append an A or B hybrid coefficient component message."""
    if role == "A":
        code = A_PARAMETER_CODE
    elif role == "B":
        code = B_PARAMETER_CODE
    else:
        raise ValueError("role must be 'A' or 'B', got %r" % role)
    gid = _new_message()
    _configure_run(gid, member, data_date=data_date)
    _set_hybrid_level(gid, level, missing_label=missing_label)
    _set_raw_parameter(gid, code)
    eccodes.codes_set_array(gid, "values", _constant_values(value))
    _append_message(gid, path)


def write_surface_pressure(
    path: str,
    *,
    member: int,
    value: float,
    data_date: int = SCENARIO_RUN_DATE,
) -> None:
    """Append a member-confirmed surface pressure message (standard Pressure)."""
    gid = _new_message()
    _configure_run(gid, member, data_date=data_date)
    _set_surface_level(gid)
    _set_raw_parameter(gid, PRESSURE_PARAMETER_CODE)
    eccodes.codes_set_array(gid, "values", _constant_values(value))
    _append_message(gid, path)


def write_shard_sidecar(
    grib_path: str,
    *,
    shard_id: str,
    revision: int,
    order: int,
    kind: str = "full",
    member_labels: T.Optional[T.Mapping[T.Any, str]] = None,
) -> str:
    sidecar_path = os.path.splitext(grib_path)[0] + ".shard.json"
    manifest = {
        "shard_id": shard_id,
        "revision": int(revision),
        "order": int(order),
        "kind": kind,
    }
    if member_labels:
        manifest["member_labels"] = {str(key): str(label) for key, label in member_labels.items()}
    with open(sidecar_path, "w", encoding="utf-8") as handle:
        json.dump(manifest, handle, ensure_ascii=False, indent=2)
    return sidecar_path


def build_two_member_shard(
    path: str,
    *,
    revision: int = 1,
    order: int = 1,
    ps_values: T.Optional[T.Mapping[int, float]] = None,
    write_sidecar: bool = True,
) -> str:
    """Build the phase-1 shard: 甲/乙 both at h=5 with their own A/B and Ps."""
    _start_file(path)
    overrides = dict(ps_values or {})
    for spec in (JIA, YI):
        member = spec["member"]
        ps_value = overrides.get(member, spec["Ps"])
        write_data_field(path, member=member, level=5, mask_positions=spec["mask_positions"])
        write_coefficient_message(path, member=member, level=5, role="A", value=spec["A"])
        write_coefficient_message(path, member=member, level=5, role="B", value=spec["B"])
        write_surface_pressure(path, member=member, value=ps_value)
    if write_sidecar:
        write_shard_sidecar(
            path,
            shard_id=os.path.basename(path),
            revision=revision,
            order=order,
            kind="full",
            member_labels={MEMBER_JIA: "甲", MEMBER_YI: "乙"},
        )
    return path


def build_ps_delta_shard(
    path: str,
    *,
    member: int = MEMBER_YI,
    value: float = 900.0,
    revision: int = 2,
    order: int = 2,
    write_sidecar: bool = True,
) -> str:
    """Build the revision-2 delta containing only one member's updated Ps."""
    _start_file(path)
    write_surface_pressure(path, member=member, value=value)
    if write_sidecar:
        write_shard_sidecar(
            path,
            shard_id=os.path.basename(path),
            revision=revision,
            order=order,
            kind="delta",
            member_labels={MEMBER_JIA: "甲", MEMBER_YI: "乙"},
        )
    return path


def build_legacy_shard(path: str, *, write_sidecar: bool = False) -> str:
    """Build the legacy GRIB with h=4/h=5 A/B components and one missing label.

    The h=5 B component is present (value 0.5) but its half-level label is
    encoded as the GRIB missing sentinel.  A surface pressure message is
    included so the h=4 table can be fully evaluated.
    """
    _start_file(path)
    member = MEMBER_JIA
    write_coefficient_message(
        path, member=member, level=4, role="A", value=400.0, data_date=LEGACY_RUN_DATE
    )
    write_coefficient_message(
        path, member=member, level=4, role="B", value=0.2, data_date=LEGACY_RUN_DATE
    )
    write_coefficient_message(
        path, member=member, level=5, role="A", value=100.0, data_date=LEGACY_RUN_DATE
    )
    write_coefficient_message(
        path,
        member=member,
        level=5,
        role="B",
        value=0.5,
        missing_label=True,
        data_date=LEGACY_RUN_DATE,
    )
    write_surface_pressure(path, member=member, value=1000.0, data_date=LEGACY_RUN_DATE)
    if write_sidecar:
        write_shard_sidecar(
            path,
            shard_id=os.path.basename(path),
            revision=1,
            order=1,
            kind="legacy",
            member_labels={MEMBER_JIA: "甲"},
        )
    return path

#!/usr/bin/env python
"""End-to-end demonstration of the hybrid half-level pressure archive.

Reproduces the acceptance scenario from the task brief with synthetic GRIB2
shards generated on the fly:

1. Two members (甲/乙) both report hybrid h=5.  甲: A=100, B=0.5, Ps=1000;
   乙: A=200, B=0.5, Ps=800.  Both physical pressures are 600 but the evidence
   (coefficient table and surface value location) comes from different messages.
2. A revision-2 delta changes only 乙's Ps to 900: 乙 -> 650, 甲 stays 600.
   The original cfgrib array view still shows both masked fields side by side.
3. A legacy GRIB carries h=4 and h=5 A/B components; the h=5 B message lacks
   its half-level label.  h=4 resolves (P=600) while h=5 reports evidence
   gaps and never borrows the h=4 coefficients.

Usage:
    python scripts/hybrid_scenario_demo.py [--outdir DIR] [--json]

The generated GRIB files and a ``ledger.json`` evidence ledger are written to
``--outdir`` (default: ``./hybrid_scenario_output``).
"""

from __future__ import annotations

import argparse
import json
import os
import sys

import numpy as np

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO_ROOT, "tests"))

import hybrid_grib_factory as factory  # noqa: E402
import cfgrib  # noqa: E402
from cfgrib.hybrid import HybridArchive, PressureReading  # noqa: E402


def build_scenario(outdir: str):
    os.makedirs(outdir, exist_ok=True)
    shard1 = os.path.join(outdir, "members-rev1.grib2")
    delta2 = os.path.join(outdir, "ps-yi-rev2.grib2")
    legacy = os.path.join(outdir, "legacy-h4-h5.grib2")

    factory.build_two_member_shard(shard1, revision=1, order=1)
    factory.build_ps_delta_shard(delta2, member=factory.MEMBER_YI, value=900.0, revision=2, order=2)
    factory.build_legacy_shard(legacy)

    archive = HybridArchive(member_labels={factory.MEMBER_JIA: "甲", factory.MEMBER_YI: "乙"})
    archive.add_grib(shard1, shard_id="members", revision=1, order=1)
    archive.add_grib(delta2, shard_id="ps-delta", revision=2, order=2, kind="delta")

    live = {
        "jia_rev1": archive.query(member=1, level=5, revision=1),
        "yi_rev1": archive.query(member=2, level=5, revision=1),
        "jia_latest": archive.query(member=1, level=5),
        "yi_latest": archive.query(member=2, level=5),
    }

    legacy_archive = HybridArchive()
    legacy_archive.add_grib(legacy, shard_id="legacy", revision=1, order=1)
    legacy_live = {
        "h4": legacy_archive.query(member=1, level=4, data_date=factory.LEGACY_RUN_DATE),
        "h5": legacy_archive.query(member=1, level=5, data_date=factory.LEGACY_RUN_DATE),
    }

    dataset = cfgrib.open_dataset(shard1, backend_kwargs={"indexpath": ""})
    try:
        temperature = dataset["t"]
        mask_summary = {
            "members": [int(value) for value in dataset["number"].values],
            "hybrid_level": float(np.asarray(dataset["hybrid"].values).ravel()[0]),
            "shape": list(temperature.shape),
            "nan_flat_indices": [
                {
                    "member": int(dataset["number"].values[index]),
                    "masked_flat_positions": np.argwhere(
                        np.isnan(np.asarray(temperature.values[index], dtype=np.float64).ravel())
                    )[:, 0].tolist(),
                }
                for index in range(temperature.shape[0])
            ],
        }
    finally:
        dataset.close()

    ledger = {
        "generated_files": {"shard1": shard1, "delta2": delta2, "legacy": legacy},
        "phase1_revision1": {key: reading.to_dict() for key, reading in live.items() if key.endswith("rev1")},
        "phase2_latest": {key: reading.to_dict() for key, reading in live.items() if key.endswith("latest")},
        "legacy": {key: reading.to_dict() for key, reading in legacy_live.items()},
        "cfgrib_array_view": mask_summary,
        "archive_manifest": archive.manifest(),
        "legacy_manifest": legacy_archive.manifest(),
    }
    with open(os.path.join(outdir, "ledger.json"), "w", encoding="utf-8") as handle:
        json.dump(ledger, handle, ensure_ascii=False, indent=2)

    return ledger, live, legacy_live, mask_summary


def print_reading(title: str, reading: PressureReading) -> None:
    print("-" * 78)
    print(title)
    member = reading.member_label or reading.member
    print("  member=%s run=%s half_level=h%d status=%s" % (member, reading.run.to_dict(), reading.level, reading.status))
    if reading.valid:
        print(
            "  P = A(%s %s) + B(%s %s) * Ps(%s %s) = %.10g %s"
            % (
                reading.a,
                reading.a_units,
                reading.b,
                reading.b_units,
                reading.ps,
                reading.ps_units,
                reading.pressure,
                reading.pressure_units or "",
            )
        )
        print("  coefficient_table=%s shared=%s" % (reading.coefficient_table_id, reading.calibration_shared))
    else:
        print("  pressure unavailable; evidence gaps:")
    for role, evidence in sorted(reading.coefficient_evidence.items()):
        print(
            "  %s evidence: value=%r units=%r level=%s label=%s matched_by=%s"
            % (role, evidence.value, evidence.units, evidence.level, evidence.label_status, evidence.matched_by)
        )
        print(
            "    message: %s#%d offset=%d shard rev=%s order=%s"
            % (
                evidence.location.path,
                evidence.location.message_index,
                evidence.location.offset,
                evidence.shard.revision if evidence.shard else "?",
                evidence.shard.order if evidence.shard else "?",
            )
        )
    if reading.surface_evidence is not None:
        surface = reading.surface_evidence
        print(
            "  Ps location: %s#%d offset=%d shard rev=%s order=%s value=%r units=%r"
            % (
                surface.location.path,
                surface.location.message_index,
                surface.location.offset,
                surface.shard.revision if surface.shard else "?",
                surface.shard.order if surface.shard else "?",
                surface.value,
                surface.units,
            )
        )
    for gap in reading.gaps:
        print("  GAP [%s] %s" % (gap.code, gap.message))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--outdir", default=os.path.join(os.getcwd(), "hybrid_scenario_output"))
    parser.add_argument("--json", action="store_true", help="Print only the ledger JSON to stdout.")
    args = parser.parse_args()

    ledger, live, legacy_live, mask_summary = build_scenario(args.outdir)

    if args.json:
        print(json.dumps(ledger, ensure_ascii=False, indent=2))
        return 0

    print("Hybrid half-level pressure scenario")
    print("Output directory: %s" % args.outdir)
    print(
        "cfgrib array view: members=%s hybrid=h%s shape=%s masks=%s"
        % (mask_summary["members"], mask_summary["hybrid_level"], mask_summary["shape"], mask_summary["nan_flat_indices"])
    )
    print_reading("Phase 1 / revision 1: 甲 h=5 (A=100,B=0.5,Ps=1000)", live["jia_rev1"])
    print_reading("Phase 1 / revision 1: 乙 h=5 (A=200,B=0.5,Ps=800)", live["yi_rev1"])
    print_reading("Phase 2 / latest: 甲 h=5 (unchanged Ps=1000)", live["jia_latest"])
    print_reading("Phase 2 / latest: 乙 h=5 (delta Ps=900)", live["yi_latest"])
    print_reading("Legacy GRIB: h=4 (complete table)", legacy_live["h4"])
    print_reading("Legacy GRIB: h=5 (missing B label -> evidence gap)", legacy_live["h5"])
    print("\nLedger written to %s" % os.path.join(args.outdir, "ledger.json"))

    assert live["jia_rev1"].pressure == 600.0
    assert live["yi_rev1"].pressure == 600.0
    assert live["jia_latest"].pressure == 600.0
    assert live["yi_latest"].pressure == 650.0
    assert abs(legacy_live["h4"].pressure - 600.0) < 1e-3
    assert not legacy_live["h5"].valid
    gap_codes = {gap.code for gap in legacy_live["h5"].gaps}
    assert "missing_level_label" in gap_codes and "missing_coefficient_B" in gap_codes
    print("All narrative assertions passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

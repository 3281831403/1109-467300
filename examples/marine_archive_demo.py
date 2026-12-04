#!/usr/bin/env python3
"""Walk through the GSB1109-PERSONAL-59478 marine archive scenario.

This example is self-contained: it uses countable local trace-header doubles
(the same role as the fakes in ``test/test_marine_archive.py``), so no SEG-Y
data files or extra dependencies are required.  It demonstrates:

* exact metric half-open ``[4, 5)`` matching on the true source/group midpoint;
* exact ``0.3048`` foot conversion (16.4041 ft -> 4.99996968 m in;
  16.4043 ft -> 5.00003064 m out);
* signed correction lists that amend one physical trace or withdraw one;
* identity-scoped corrections (the twin at the same midpoint is untouched);
* point-in-time queries of old versions;
* angular incoming reels quarantined as unverified;
* header-read counts: one read per trace at first build, zero reads for
  corrections and repeated/old-version queries, zero sample reads.

Run with the workspace virtualenv::

    .venv/bin/python examples/marine_archive_demo.py
"""

from __future__ import annotations

import sys
from decimal import Decimal
from pathlib import Path

# Allow running directly from a checkout without installing segpy.
_WORKSPACE_ROOT = Path(__file__).resolve().parents[1]
if str(_WORKSPACE_ROOT) not in sys.path:
    sys.path.insert(0, str(_WORKSPACE_ROOT))

from segpy.marine_archive import (  # noqa: E402
    CorrectionManifest,
    EndorsedUnit,
    HeaderAmendment,
    MarineArchive,
    MetricWindow,
    PhysicalTraceRef,
    TraceWithdrawal,
    sign_manifest,
)

VOL_M = "MET-59478-M"
VOL_F = "FT-59478-F"
VOL_A = "ANG-59478-A"
KEY = b"demo-signing-key"
SIGNER = "GSB1109-PERSONAL-59478-SIGNER"
WINDOW = MetricWindow(4, 5)


class DemoHeader:
    def __init__(self, **fields):
        self._names = tuple(fields)
        for name, value in fields.items():
            setattr(self, name, value)

    def ordered_field_names(self):
        return self._names


class CountingSource:
    """Countable trace-header double: counts Segpy ``trace_header`` entries."""

    def __init__(self, headers):
        self._headers = headers
        self.header_reads = 0
        self.sample_reads = 0

    def num_traces(self):
        return len(self._headers)

    def trace_header(self, trace_index, header_packer_override=None):
        self.header_reads += 1
        return self._headers[trace_index]

    def trace_samples(self, trace_index, start=None, stop=None):
        self.sample_reads += 1
        raise AssertionError("sample reads must never happen")


def build_sources():
    metric = CountingSource([
        DemoHeader(file_sequence_num=1, field_record_num=7701, trace_num=11,
                   coordinate_units=1, xy_scalar=1,
                   source_x=6, group_x=4, source_y=0, group_y=0,
                   device_trace_identifier=4368),   # M1 midpoint exactly 5
        DemoHeader(file_sequence_num=2, field_record_num=7701, trace_num=12,
                   coordinate_units=1, xy_scalar=1,
                   source_x=3, group_x=7, source_y=0, group_y=0,
                   device_trace_identifier=4369),   # M2 twin, same midpoint 5
        DemoHeader(file_sequence_num=3, field_record_num=7702, trace_num=21,
                   coordinate_units=1, xy_scalar=-10,
                   source_x=42, group_x=42, source_y=0, group_y=0,
                   device_trace_identifier=4370),   # M3 midpoint 4.2
        DemoHeader(file_sequence_num=4, field_record_num=7702, trace_num=22,
                   coordinate_units=1, xy_scalar=1,
                   source_x=6, group_x=6, source_y=0, group_y=0,
                   device_trace_identifier=4371),   # M4 midpoint 6 (withdrawn)
    ])
    foot = CountingSource([
        DemoHeader(file_sequence_num=1, field_record_num=8801, trace_num=1,
                   coordinate_units=1, xy_scalar=-10000,
                   source_x=160000, group_x=168082, source_y=0, group_y=0,
                   device_trace_identifier=5101),   # F1 16.4041 ft -> 4.99996968 m
        DemoHeader(file_sequence_num=2, field_record_num=8801, trace_num=2,
                   coordinate_units=1, xy_scalar=-10000,
                   source_x=160000, group_x=168086, source_y=0, group_y=0,
                   device_trace_identifier=5102),   # F2 16.4043 ft -> 5.00003064 m
        DemoHeader(file_sequence_num=3, field_record_num=8802, trace_num=3,
                   coordinate_units=1, xy_scalar=-10000,
                   source_x=160000, group_x=160000, source_y=0, group_y=0,
                   device_trace_identifier=5103),   # F3 16.0 ft -> 4.8768 m
    ])
    angle = CountingSource([
        DemoHeader(file_sequence_num=1, field_record_num=9901, trace_num=1,
                   coordinate_units=3, xy_scalar=-10000,
                   source_x=1163910, group_x=1163930, source_y=0, group_y=0),
        DemoHeader(file_sequence_num=2, field_record_num=9901, trace_num=2,
                   coordinate_units=2, xy_scalar=1,
                   source_x=123456, group_x=123500, source_y=0, group_y=0),
    ])
    return {VOL_M: metric, VOL_F: foot, VOL_A: angle}


def membership_line(result):
    parts = []
    for hit in result.hits:
        parts.append("{}/p{}@{}m".format(
            hit.volume_id, hit.physical_number, hit.midpoint_x_m))
    return ", ".join(parts) if parts else "(empty)"


def main():
    sources = build_sources()
    archive = MarineArchive()
    archive.register_reel(VOL_M, sources[VOL_M], EndorsedUnit.METRES,
                           reel_version="metric-batch-v1", batch="BATCH-1")
    archive.register_reel(VOL_F, sources[VOL_F], EndorsedUnit.FEET,
                           reel_version="foot-batch-v2", batch="BATCH-2")
    archive.register_reel(VOL_A, sources[VOL_A], EndorsedUnit.METRES)
    archive.build_initial_version(label="initial")

    print("== v1 initial membership of metric half-open window [4, 5) ==")
    v1 = archive.query(WINDOW, version=1)
    print("  ", membership_line(v1))
    assert archive.query(MetricWindow(4, 5), version=1).volume_physical_numbers() == {
        VOL_M: (3,), VOL_F: (1, 3)}

    print("== unverified incoming angular reel (kept out of the metric index) ==")
    for reel in archive.unverified_reels:
        print("   ", reel.volume_id, reel.reason,
              "traces=", [t.physical_number for t in reel.traces])

    cm1 = sign_manifest(CorrectionManifest(
        "CM-001",
        (HeaderAmendment(VOL_M, 1,
                         {"source_x": 49, "group_x": 49, "xy_scalar": -10}),
         HeaderAmendment(VOL_F, 1, {"group_x": 168086})),
        signed_by=SIGNER), KEY)
    archive.apply_manifest(cm1, signing_key=KEY)
    print("== v2 after signed CM-001 (M1 5->4.9 m; F1 leaves [4,5)) ==")
    print("  ", membership_line(archive.query(WINDOW, version=2)))
    assert archive.query(WINDOW, version=2).volume_physical_numbers() == {
        VOL_M: (1, 3), VOL_F: (3,)}
    twin = archive.query(MetricWindow(5, 7), version=2)
    twin_refs = set(twin.refs)
    assert PhysicalTraceRef(VOL_M, 2) in twin_refs
    assert PhysicalTraceRef(VOL_M, 1) not in twin_refs

    cm2 = sign_manifest(CorrectionManifest(
        "CM-002",
        (TraceWithdrawal(VOL_M, 4, reason="duplicate shotpoint retracted"),),
        signed_by=SIGNER), KEY)
    archive.apply_manifest(cm2, signing_key=KEY)

    cm3 = sign_manifest(CorrectionManifest(
        "CM-003",
        (HeaderAmendment(VOL_M, 1, {"source_x": 48, "group_x": 48}),),
        signed_by=SIGNER), KEY)
    archive.apply_manifest(cm3, signing_key=KEY)

    print("== point-in-time membership of [4, 5) across versions ==")
    for number in (1, 2, 3, 4):
        print("   v{}:".format(number),
              membership_line(archive.query(WINDOW, version=number)))

    print("== repeated tiny-window queries (200x) and old-version reads ==")
    for _ in range(200):
        archive.query(MetricWindow(Decimal("4.8999"), Decimal("4.9001")), version=2)
        archive.query(MetricWindow(Decimal("4.99996"), Decimal("4.99998")), version=1)
        archive.query(WINDOW)
    total_header_reads = sum(source.header_reads for source in sources.values())
    total_sample_reads = sum(source.sample_reads for source in sources.values())
    print("   header reads per reel:",
          {vid: src.header_reads for vid, src in sources.items()})
    print("   total header reads:", total_header_reads,
          " total sample reads:", total_sample_reads)
    assert total_header_reads == 4 + 3 + 2
    assert total_sample_reads == 0
    print("OK: scenario verified; physical numbers and original fields preserved.")


if __name__ == "__main__":
    main()

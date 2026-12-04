"""Verification of the versioned marine SEG-Y trace-header archive.

The scenario mirrors the task brief exactly:

* a metric reel has a physical trace whose true source/group midpoint is
  exactly 5 m, so it is outside the half-open ``[4, 5)`` window;
* a foot reel has two traces with midpoints 16.4041 ft and 16.4043 ft;
  using the exact ``0.3048`` factor only the first is inside ``[4, 5)``
  (4.99996968 m vs 5.00003064 m);
* a signed correction batch moves the metric trace 5 -> 4.9 m and pushes the
  first foot trace out of the window;
* a second metric trace with the same original midpoint (and in the same
  reader chunk) is keyed by physical identity and must not move;
* a later signed list withdraws one physical trace and a third list corrects
  the same metric trace again; old versions must still reproduce their
  point-in-time membership;
* an incoming reel with a known coordinate scale but angular coordinates is
  quarantined as unverified and never enters the metric index;
* countable local trace-header doubles prove the first build reads every
  header exactly once and that correction receipt, old-version queries and
  repeated tiny-window queries perform no further header reads and no sample
  reads; hit records keep the physical number and the original fields.

A final test writes real SEG-Y reels with Segpy and reads them back through
``segpy.reader.create_reader`` + ``SegYReader.trace_header`` to prove the
production entry point and the real ``xy_scalar``/``coordinate_units`` enums
behave with the same arithmetic.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from segpy.binary_reel_header import BinaryReelHeader
from segpy.dataset import Dataset
from segpy.encoding import ASCII
from segpy.marine_archive import (
    INTERNATIONAL_FOOT_METRES,
    CountingTraceSource,
    CorrectionManifest,
    EndorsedUnit,
    HeaderAmendment,
    MarineArchive,
    MetricWindow,
    PhysicalTraceRef,
    ReelClassification,
    TraceWithdrawal,
    UnsignedCorrectionManifestError,
    InvalidCorrectionSignatureError,
    DuplicateManifestError,
    load_manifest_json,
    sign_manifest,
    verify_manifest_signature,
    dump_manifest_json,
    resolve_midpoint,
    snapshot_header_fields,
)
from segpy.reader import create_reader
from segpy.trace_header import CoordinateUnits, ScalarFactor, TraceHeaderRev1
from segpy.writer import write_segy

VOL_METRIC = "MET-59478-M"
VOL_FOOT = "FT-59478-F"
VOL_ANGLE = "ANG-59478-A"
SIGNER = "GSB1109-PERSONAL-59478-SIGNER"
SIGNING_KEY = b"gsb-59478-archive-signing-key"

WINDOW_4_5 = MetricWindow(4, 5)

FIRST_FOOT_METRES = Decimal("4.99996968")   # 16.4041 * 0.3048 exactly
SECOND_FOOT_METRES = Decimal("5.00003064")   # 16.4043 * 0.3048 exactly


# ---------------------------------------------------------------------------
# Countable local trace-header doubles ("可计数的本机道头替身")
# ---------------------------------------------------------------------------

class FakeTraceHeader:
    """A minimal Segpy ``TraceHeader``-shaped double.

    Field values live as ordinary attributes and ``ordered_field_names``
    reports the fields that were supplied, matching the Segpy header entry
    contract used by :func:`snapshot_header_fields`.
    """

    def __init__(self, **fields):
        self._field_order = tuple(fields.keys())
        for name, value in fields.items():
            setattr(self, name, value)

    def ordered_field_names(self):
        return self._field_order


class CountingHeaderSource:
    """Countable double of a SegYReader's trace-header entry point.

    Every ``trace_header`` call is counted and logged with the zero-based
    catalog index and the (optional) reader chunk the header belongs to.
    ``trace_samples`` raises if the archive ever tries to read samples.
    """

    def __init__(self, headers, chunk_ids=None):
        self._headers = list(headers)
        self.chunk_ids = list(chunk_ids) if chunk_ids is not None else [None] * len(headers)
        self.trace_header_reads = 0
        self.trace_sample_reads = 0
        self.header_call_indexes = []
        self.sample_call_indexes = []
        self.chunk_call_log = []

    def num_traces(self):
        return len(self._headers)

    def trace_header(self, trace_index, header_packer_override=None):
        self.trace_header_reads += 1
        self.header_call_indexes.append(trace_index)
        self.chunk_call_log.append((trace_index, self.chunk_ids[trace_index]))
        return self._headers[trace_index]

    def trace_samples(self, trace_index, start=None, stop=None):
        self.trace_sample_reads += 1
        self.sample_call_indexes.append(trace_index)
        raise AssertionError("the spatial archive must never read trace samples")


# ---------------------------------------------------------------------------
# The exact narrative fixture
# ---------------------------------------------------------------------------

def metric_headers():
    return [
        FakeTraceHeader(  # M1 physical 1: true midpoint exactly 5.0 m
            file_sequence_num=1, line_sequence_num=1001, field_record_num=7701,
            trace_num=11, ensemble_num=5001, device_trace_identifier=4368,
            trace_identification_code=1,
            coordinate_units=1, xy_scalar=1,
            source_x=6, source_y=0, group_x=4, group_y=0,
            cdp_x=999, cdp_y=999),
        FakeTraceHeader(  # M2 physical 2: twin midpoint 5.0 m, same chunk C0
            file_sequence_num=2, line_sequence_num=1002, field_record_num=7701,
            trace_num=12, ensemble_num=5002, device_trace_identifier=4369,
            trace_identification_code=1,
            coordinate_units=1, xy_scalar=1,
            source_x=3, source_y=0, group_x=7, group_y=0,
            cdp_x=998, cdp_y=998),
        FakeTraceHeader(  # M3 physical 3: midpoint 4.2 m with per-trace scale -10
            file_sequence_num=3, line_sequence_num=1003, field_record_num=7702,
            trace_num=21, ensemble_num=5003, device_trace_identifier=4370,
            coordinate_units=1, xy_scalar=-10,
            source_x=42, source_y=0, group_x=42, group_y=0),
        FakeTraceHeader(  # M4 physical 4: midpoint 6.0 m, withdrawn by CM-002
            file_sequence_num=4, line_sequence_num=1004, field_record_num=7702,
            trace_num=22, ensemble_num=5004, device_trace_identifier=4371,
            coordinate_units=1, xy_scalar=1,
            source_x=6, source_y=0, group_x=6, group_y=0),
        FakeTraceHeader(  # M5 physical 5: midpoint 3.0 m, below the window
            file_sequence_num=5, line_sequence_num=1005, field_record_num=7703,
            trace_num=31, ensemble_num=5005, device_trace_identifier=4372,
            coordinate_units=1, xy_scalar=1,
            source_x=3, source_y=0, group_x=3, group_y=0),
    ]


METRIC_CHUNK_IDS = ["C0", "C0", "C1", "C1", "C2"]


def foot_headers():
    return [
        FakeTraceHeader(  # F1: midpoint 16.4041 ft -> 4.99996968 m (in [4,5))
            file_sequence_num=1, line_sequence_num=2001, field_record_num=8801,
            trace_num=1, ensemble_num=6001, device_trace_identifier=5101,
            coordinate_units=1, xy_scalar=-10000,
            source_x=160000, source_y=0, group_x=168082, group_y=0),
        FakeTraceHeader(  # F2: midpoint 16.4043 ft -> 5.00003064 m (out)
            file_sequence_num=2, line_sequence_num=2002, field_record_num=8801,
            trace_num=2, ensemble_num=6002, device_trace_identifier=5102,
            coordinate_units=1, xy_scalar=-10000,
            source_x=160000, source_y=0, group_x=168086, group_y=0),
        FakeTraceHeader(  # F3: midpoint 16.0 ft -> 4.8768 m (in)
            file_sequence_num=3, line_sequence_num=2003, field_record_num=8802,
            trace_num=3, ensemble_num=6003, device_trace_identifier=5103,
            coordinate_units=1, xy_scalar=-10000,
            source_x=160000, source_y=0, group_x=160000, group_y=0),
    ]


def angle_headers():
    return [
        FakeTraceHeader(  # A1: decimal degrees, scale known (-10000)
            file_sequence_num=1, line_sequence_num=3001, field_record_num=9901,
            trace_num=1, ensemble_num=7001, device_trace_identifier=6101,
            coordinate_units=3, xy_scalar=-10000,
            source_x=1163910, source_y=0, group_x=1163930, group_y=0),
        FakeTraceHeader(  # A2: seconds of arc, scale known (1)
            file_sequence_num=2, line_sequence_num=3002, field_record_num=9901,
            trace_num=2, ensemble_num=7002, device_trace_identifier=6102,
            coordinate_units=2, xy_scalar=1,
            source_x=123456, source_y=0, group_x=123500, group_y=0),
    ]


def make_manifest_cm1(*, sign=True):
    manifest = CorrectionManifest(
        manifest_id="CM-59478-001",
        operations=(
            HeaderAmendment(
                VOL_METRIC, 1,
                {"source_x": 49, "group_x": 49, "xy_scalar": -10},
                note="new receiver line correction: physical M1 midpoint 5.0 -> 4.9 m"),
            HeaderAmendment(
                VOL_FOOT, 1,
                {"group_x": 168086},
                note="foot F1 corrected to the 16.4043 ft midpoint, leaving [4,5)"),
        ),
        signed_by=SIGNER, signed_at="2026-12-01T09:00:00Z")
    return sign_manifest(manifest, SIGNING_KEY) if sign else manifest


def make_manifest_cm2(*, sign=True):
    manifest = CorrectionManifest(
        manifest_id="CM-59478-002",
        operations=(
            TraceWithdrawal(VOL_METRIC, 4,
                            reason="physical M4 withdrawn: duplicate shotpoint after "
                                   "receiver-line reprocessing"),
        ),
        signed_by=SIGNER, signed_at="2026-12-02T09:00:00Z")
    return sign_manifest(manifest, SIGNING_KEY) if sign else manifest


def make_manifest_cm3(*, sign=True):
    manifest = CorrectionManifest(
        manifest_id="CM-59478-003",
        operations=(
            HeaderAmendment(
                VOL_METRIC, 1,
                {"source_x": 48, "group_x": 48},
                note="follow-up correction of the same physical M1: 4.9 -> 4.8 m"),
        ),
        signed_by=SIGNER, signed_at="2026-12-03T09:00:00Z")
    return sign_manifest(manifest, SIGNING_KEY) if sign else manifest


class Scenario:
    def __init__(self, *, apply_history=False):
        self.archive = MarineArchive()
        self.m_headers = metric_headers()
        self.f_headers = foot_headers()
        self.a_headers = angle_headers()
        self.sources = {
            VOL_METRIC: CountingHeaderSource(self.m_headers, METRIC_CHUNK_IDS),
            VOL_FOOT: CountingHeaderSource(self.f_headers),
            VOL_ANGLE: CountingHeaderSource(self.a_headers),
        }
        self.archive.register_reel(
            VOL_METRIC, self.sources[VOL_METRIC], EndorsedUnit.METRES,
            reel_version="metric-batch-v1", batch="BATCH-1")
        self.archive.register_reel(
            VOL_FOOT, self.sources[VOL_FOOT], EndorsedUnit.FEET,
            reel_version="foot-batch-v2", batch="BATCH-2")
        self.archive.register_reel(
            VOL_ANGLE, self.sources[VOL_ANGLE], EndorsedUnit.METRES,
            reel_version="angle-incoming-1")
        self.v1 = self.archive.build_initial_version(label="gsb59478-initial")
        self.cm1 = make_manifest_cm1()
        self.cm2 = make_manifest_cm2()
        self.cm3 = make_manifest_cm3()
        if apply_history:
            self.v2 = self.archive.apply_manifest(self.cm1, signing_key=SIGNING_KEY)
            self.v3 = self.archive.apply_manifest(self.cm2, signing_key=SIGNING_KEY)
            self.v4 = self.archive.apply_manifest(self.cm3, signing_key=SIGNING_KEY)
        else:
            self.v2 = self.v3 = self.v4 = None

    def total_header_reads(self):
        return sum(source.trace_header_reads for source in self.sources.values())

    def total_sample_reads(self):
        return sum(source.trace_sample_reads for source in self.sources.values())


@pytest.fixture
def scenario():
    return Scenario()


@pytest.fixture
def history():
    return Scenario(apply_history=True)


def refs_by_volume(result):
    return result.volume_physical_numbers()


def hit_for(result, volume_id, physical_number):
    for hit in result.hits:
        if hit.volume_id == volume_id and hit.physical_number == physical_number:
            return hit
    raise AssertionError("hit {}/{} not in result {}".format(
        volume_id, physical_number, refs_by_volume(result)))


# ---------------------------------------------------------------------------
# Exact arithmetic and half-open semantics
# ---------------------------------------------------------------------------

class TestExactCoordinates:
    def test_foot_conversion_factor_is_exact_international_foot(self):
        assert INTERNATIONAL_FOOT_METRES == Decimal("0.3048")
        assert Decimal("16.4041") * INTERNATIONAL_FOOT_METRES == FIRST_FOOT_METRES
        assert Decimal("16.4043") * INTERNATIONAL_FOOT_METRES == SECOND_FOOT_METRES
        assert FIRST_FOOT_METRES < Decimal(5) < SECOND_FOOT_METRES

    def test_metric_midpoint_exactly_five_is_outside_half_open_window(self, scenario):
        m1 = scenario.m_headers[0]
        resolution = resolve_midpoint(snapshot_header_fields(m1), EndorsedUnit.METRES)
        assert resolution.classification is ReelClassification.METRIC
        assert resolution.midpoint_x_m == Decimal(5)
        assert WINDOW_4_5.contains_x(resolution.midpoint_x_m) is False
        assert MetricWindow(5, 6).contains_x(Decimal(5)) is True  # lower bound inclusive

    def test_foot_midpoints_classified_with_exact_decimal(self, scenario):
        f1 = resolve_midpoint(snapshot_header_fields(scenario.f_headers[0]), EndorsedUnit.FEET)
        f2 = resolve_midpoint(snapshot_header_fields(scenario.f_headers[1]), EndorsedUnit.FEET)
        f3 = resolve_midpoint(snapshot_header_fields(scenario.f_headers[2]), EndorsedUnit.FEET)
        assert f1.midpoint_x_m == FIRST_FOOT_METRES
        assert f2.midpoint_x_m == SECOND_FOOT_METRES
        assert f3.midpoint_x_m == Decimal("4.8768")
        assert WINDOW_4_5.contains(f1.midpoint_x_m) is True
        assert WINDOW_4_5.contains(f2.midpoint_x_m) is False
        assert WINDOW_4_5.contains(f3.midpoint_x_m) is True

    def test_per_trace_scalar_is_applied(self, scenario):
        m3 = resolve_midpoint(snapshot_header_fields(scenario.m_headers[2]), EndorsedUnit.METRES)
        assert m3.midpoint_x_m == Decimal("4.2")  # 42 / xy_scalar(-10)


# ---------------------------------------------------------------------------
# First build: read volume and v1 membership
# ---------------------------------------------------------------------------

class TestInitialBuild:
    def test_build_reads_each_header_once_via_trace_entry(self, scenario):
        assert scenario.sources[VOL_METRIC].trace_header_reads == 5
        assert scenario.sources[VOL_FOOT].trace_header_reads == 3
        assert scenario.sources[VOL_ANGLE].trace_header_reads == 2
        assert scenario.total_header_reads() == 10
        assert scenario.sources[VOL_METRIC].header_call_indexes == [0, 1, 2, 3, 4]
        assert scenario.sources[VOL_FOOT].header_call_indexes == [0, 1, 2]
        assert scenario.sources[VOL_ANGLE].header_call_indexes == [0, 1]
        assert scenario.total_sample_reads() == 0
        for source in scenario.sources.values():
            assert source.sample_call_indexes == []
        counts = scenario.archive.read_counts()
        assert counts[VOL_METRIC] == {"trace_header": 5, "trace_samples": 0}
        assert counts[VOL_FOOT] == {"trace_header": 3, "trace_samples": 0}
        assert counts[VOL_ANGLE] == {"trace_header": 2, "trace_samples": 0}

    def test_v1_window_membership_matches_brief(self, scenario):
        result = scenario.archive.query(WINDOW_4_5, version=1)
        assert refs_by_volume(result) == {
            VOL_METRIC: (3,),          # M3 at 4.2 m
            VOL_FOOT: (1, 3),         # F1 at 4.99996968 m, F3 at 4.8768 m
        }
        f1_hit = hit_for(result, VOL_FOOT, 1)
        assert f1_hit.midpoint_x_m == FIRST_FOOT_METRES
        assert f1_hit.classification is ReelClassification.IMPERIAL
        assert f1_hit.original_fields["group_x"] == 168082
        f3_hit = hit_for(result, VOL_FOOT, 3)
        assert f3_hit.midpoint_x_m == Decimal("4.8768")

    def test_v1_upper_boundary_window_includes_exact_five_traces(self, scenario):
        result = scenario.archive.query(MetricWindow(5, 7), version=1)
        assert refs_by_volume(result) == {
            VOL_METRIC: (1, 2, 4),    # M1/M2 exactly 5 (lower inclusive), M4 at 6
            VOL_FOOT: (2,),           # F2 at 5.00003064
        }
        m1 = hit_for(result, VOL_METRIC, 1)
        assert m1.midpoint_x_m == Decimal(5)
        # The CDP fields are deliberately misleading; the index uses source/group midpoint.
        assert m1.original_fields["cdp_x"] == 999
        assert m1.original_fields["source_x"] == 6
        assert m1.original_fields["group_x"] == 4

    def test_wide_window_never_contains_angular_reel(self, scenario):
        result = scenario.archive.query(MetricWindow(Decimal("-1000"), Decimal("1000")))
        assert all(hit.volume_id != VOL_ANGLE for hit in result.hits)
        assert {ref.as_tuple() for ref in result.refs} == {
            (VOL_METRIC, 1), (VOL_METRIC, 2), (VOL_METRIC, 3),
            (VOL_METRIC, 4), (VOL_METRIC, 5),
            (VOL_FOOT, 1), (VOL_FOOT, 2), (VOL_FOOT, 3),
        }


# ---------------------------------------------------------------------------
# Angular incoming reel -> separate unverified list
# ---------------------------------------------------------------------------

class TestUnverifiedAngularReel:
    def test_angular_reel_listed_separately_as_unverified(self, scenario):
        unverified = scenario.archive.unverified_reels
        assert len(unverified) == 1
        reel = unverified[0]
        assert reel.volume_id == VOL_ANGLE
        assert reel.reason == "angular_coordinates"
        assert reel.endorsed_unit is EndorsedUnit.METRES
        assert tuple(trace.physical_number for trace in reel.traces) == (1, 2)
        assert reel.traces[0].coordinate_units_code == int(CoordinateUnits.DECIMAL_DEGREES)
        assert reel.traces[0].xy_scalar == -10000  # known scale, still angular
        assert reel.traces[0].angular_midpoint_x == Decimal("116.3920")
        assert reel.traces[1].coordinate_units_code == int(CoordinateUnits.SECONDS_OF_ARC)
        assert reel.traces[1].angular_midpoint_x == Decimal("123478")

    def test_angular_traces_absent_from_version_index(self, scenario):
        version = scenario.archive.version(1)
        indexed_volumes = {entry.ref.volume_id for entry in version.entries}
        assert indexed_volumes == {VOL_METRIC, VOL_FOOT}
        assert scenario.sources[VOL_ANGLE].trace_header_reads == 2  # classified via headers


# ---------------------------------------------------------------------------
# Signed correction batches and version history
# ---------------------------------------------------------------------------

class TestCorrectionsAndVersions:
    def test_cm1_moves_metric_trace_in_and_first_foot_trace_out(self, scenario):
        scenario.archive.apply_manifest(scenario.cm1, signing_key=SIGNING_KEY)
        v2 = scenario.archive.version(2)
        assert v2.created_by == "CM-59478-001"
        assert v2.parent_number == 1

        result_4_5 = scenario.archive.query(WINDOW_4_5, version=2)
        assert refs_by_volume(result_4_5) == {
            VOL_METRIC: (1, 3),       # M1 now 4.9 m; M3 still 4.2 m
            VOL_FOOT: (3,),           # F1 left; only F3 remains
        }

        m1 = hit_for(result_4_5, VOL_METRIC, 1)
        assert m1.midpoint_x_m == Decimal("4.9")
        assert m1.original_midpoint_x_m == Decimal(5)
        assert m1.physical_number == 1
        assert m1.trace_index == 0
        # Original fields are preserved untouched on the hit.
        assert m1.original_fields["source_x"] == 6
        assert m1.original_fields["group_x"] == 4
        assert m1.original_fields["xy_scalar"] == 1
        assert m1.original_fields["device_trace_identifier"] == 4368
        # Effective fields carry the signed amendment.
        assert m1.effective_fields["source_x"] == 49
        assert m1.effective_fields["group_x"] == 49
        assert m1.effective_fields["xy_scalar"] == -10
        assert m1.amendment_manifest_ids == ("CM-59478-001",)

        foot_5_7 = scenario.archive.query(MetricWindow(5, 7), version=2)
        f1_after = hit_for(foot_5_7, VOL_FOOT, 1)
        assert f1_after.midpoint_x_m == SECOND_FOOT_METRES
        assert f1_after.original_midpoint_x_m == FIRST_FOOT_METRES
        assert f1_after.effective_fields["group_x"] == 168086
        assert f1_after.original_fields["group_x"] == 168082
        assert f1_after.amendment_manifest_ids == ("CM-59478-001",)

    def test_twin_with_same_midpoint_and_chunk_is_not_moved(self, history):
        # Full history: CM-001 moved physical M1 only; M2 shared midpoint 5
        # and chunk C0 with M1.
        latest = history.archive.query(MetricWindow(5, 7))
        assert refs_by_volume(latest) == {
            VOL_METRIC: (2,),          # M2 at exactly 5 remains; M4 withdrawn
            VOL_FOOT: (1, 2),          # F1 was corrected to 16.4043 ft = 5.00003064 m
        }
        m2 = hit_for(latest, VOL_METRIC, 2)
        assert m2.midpoint_x_m == Decimal(5)
        assert m2.effective_fields["source_x"] == 3
        assert m2.effective_fields["group_x"] == 7
        assert m2.effective_fields["xy_scalar"] == 1
        assert m2.amendment_manifest_ids == ()
        assert m2.original_fields == m2.effective_fields

        m1_entry = next(e for e in history.archive.version(4).entries
                        if e.ref == PhysicalTraceRef(VOL_METRIC, 1))
        m2_entry = next(e for e in history.archive.version(4).entries
                        if e.ref == PhysicalTraceRef(VOL_METRIC, 2))
        assert m1_entry.midpoint_x_m == Decimal("4.8")
        assert m1_entry.amendment_manifest_ids == ("CM-59478-001", "CM-59478-003")
        assert m2_entry.midpoint_x_m == Decimal(5)
        assert m2_entry.amendment_manifest_ids == ()

        # The two twins really were served from the same reader chunk at build.
        m_calls = history.sources[VOL_METRIC].chunk_call_log
        assert m_calls[0] == (0, "C0")
        assert m_calls[1] == (1, "C0")
        # Corrections and queries never reopened any header.
        assert history.sources[VOL_METRIC].trace_header_reads == 5

    def test_withdrawal_removes_physical_trace_only_in_new_versions(self, history):
        v3 = history.archive.version(3)
        assert [record.ref.as_tuple() for record in v3.withdrawals] == [
            (VOL_METRIC, 4)]
        assert v3.withdrawals[0].manifest_id == "CM-59478-002"
        assert any("withdrawn" in record.reason for record in v3.withdrawals)

        old_5_7_v1 = history.archive.query(MetricWindow(5, 7), version=1)
        assert PhysicalTraceRef(VOL_METRIC, 4) in set(old_5_7_v1.refs)
        v3_5_7 = history.archive.query(MetricWindow(5, 7), version=3)
        assert PhysicalTraceRef(VOL_METRIC, 4) not in set(v3_5_7.refs)
        v4_5_7 = history.archive.query(MetricWindow(5, 7), version=4)
        assert PhysicalTraceRef(VOL_METRIC, 4) not in set(v4_5_7.refs)
        # Withdrawal does not delete the original record fields.
        m4_original = history.archive._originals[PhysicalTraceRef(VOL_METRIC, 4)]  # noqa: SLF001
        assert m4_original.entry_seed.original_fields["device_trace_identifier"] == 4371

    def test_old_versions_explain_who_was_in_window_at_each_time(self, history):
        expected_4_5 = {
            1: {VOL_METRIC: (3,), VOL_FOOT: (1, 3)},          # original state
            2: {VOL_METRIC: (1, 3), VOL_FOOT: (3,)},          # CM-001
            3: {VOL_METRIC: (1, 3), VOL_FOOT: (3,)},          # CM-002 withdraws M4
            4: {VOL_METRIC: (1, 3), VOL_FOOT: (3,)},          # CM-003 moves M1 to 4.8
        }
        for version_number, expected in expected_4_5.items():
            result = history.archive.query(WINDOW_4_5, version=version_number)
            assert refs_by_volume(result) == expected, version_number

        # Point-in-time coordinates of the repeatedly corrected M1 are frozen per version.
        m1_v2 = hit_for(history.archive.query(WINDOW_4_5, version=2), VOL_METRIC, 1)
        m1_v4 = hit_for(history.archive.query(WINDOW_4_5, version=4), VOL_METRIC, 1)
        assert m1_v2.midpoint_x_m == Decimal("4.9")
        assert m1_v4.midpoint_x_m == Decimal("4.8")
        assert m1_v2.amendment_manifest_ids == ("CM-59478-001",)
        assert m1_v4.amendment_manifest_ids == ("CM-59478-001", "CM-59478-003")

        # Querying with an ArchiveVersion object is equivalent to the number.
        by_object = history.archive.query(WINDOW_4_5, version=history.archive.version(1))
        assert refs_by_volume(by_object) == expected_4_5[1]
        assert [v.number for v in history.archive.versions] == [1, 2, 3, 4]

    def test_repeated_tiny_window_queries_do_not_reread_or_sample(self, history):
        reads_after_build = history.total_header_reads()
        samples_after_build = history.total_sample_reads()
        assert reads_after_build == 10
        assert samples_after_build == 0

        tiny_around_m1_v2 = MetricWindow(Decimal("4.8999"), Decimal("4.9001"))
        tiny_around_f1_v1 = MetricWindow(Decimal("4.99996"), Decimal("4.99998"))
        tiny_empty = MetricWindow(Decimal("0.1000"), Decimal("0.1001"))

        for iteration in range(200):
            history.archive.query(tiny_around_m1_v2, version=2)
            history.archive.query(tiny_around_f1_v1, version=1)
            history.archive.query(tiny_empty)  # latest version
            history.archive.query(WINDOW_4_5)
            if iteration % 50 == 0:
                history.archive.query(MetricWindow(5, 7), version=3)

        assert history.total_header_reads() == reads_after_build == 10
        assert history.total_sample_reads() == samples_after_build == 0
        for source in history.sources.values():
            assert source.trace_header_reads == len(source._headers)  # built once  # noqa: SLF001
            assert source.sample_call_indexes == []

        # The tiny windows actually select the intended boundary traces.
        assert [h.physical_number for h in
                history.archive.query(tiny_around_m1_v2, version=2).hits] == [1]
        assert [h.physical_number for h in
                history.archive.query(tiny_around_f1_v1, version=1).hits] == [1]
        assert history.archive.query(tiny_empty).hits == ()

    def test_correction_receipt_and_old_version_queries_add_no_reads(self, scenario):
        # Phase 1: the first build already read every original header once.
        assert scenario.total_header_reads() == 10
        snapshot = {vid: src.trace_header_reads for vid, src in scenario.sources.items()}
        sample_snapshot = {vid: src.trace_sample_reads for vid, src in scenario.sources.items()}

        # Phase 2: receiving each small signed correction batch must not reopen
        # any original header (the manifest carries the authoritative patches).
        scenario.archive.apply_manifest(scenario.cm1, signing_key=SIGNING_KEY)
        assert {vid: src.trace_header_reads for vid, src in scenario.sources.items()} == snapshot
        scenario.archive.apply_manifest(scenario.cm2, signing_key=SIGNING_KEY)
        assert {vid: src.trace_header_reads for vid, src in scenario.sources.items()} == snapshot
        scenario.archive.apply_manifest(scenario.cm3, signing_key=SIGNING_KEY)
        assert {vid: src.trace_header_reads for vid, src in scenario.sources.items()} == snapshot
        assert {vid: src.trace_sample_reads for vid, src in scenario.sources.items()} == sample_snapshot

        # Phase 3: old-version and latest queries are pure in-memory reads.
        for version_number in (1, 2, 3, 4):
            for _ in range(25):
                scenario.archive.query(WINDOW_4_5, version=version_number)
                scenario.archive.query(MetricWindow(Decimal("4.9"), Decimal("4.91")),
                                       version=version_number)
        assert {vid: src.trace_header_reads for vid, src in scenario.sources.items()} == snapshot
        assert scenario.total_sample_reads() == 0


# ---------------------------------------------------------------------------
# Signing and manifest handling
# ---------------------------------------------------------------------------

class TestSignedManifests:
    def test_unsigned_manifest_is_rejected(self, scenario):
        unsigned = make_manifest_cm1(sign=False)
        with pytest.raises(UnsignedCorrectionManifestError):
            scenario.archive.apply_manifest(unsigned)
        assert scenario.archive.versions[-1].number == 1

    def test_tampered_signature_is_rejected(self, scenario):
        tampered = sign_manifest(make_manifest_cm1(sign=False), b"wrong-signing-key")
        with pytest.raises(InvalidCorrectionSignatureError):
            scenario.archive.apply_manifest(tampered, signing_key=SIGNING_KEY)
        assert scenario.archive.versions[-1].number == 1

    def test_signature_verification_and_duplicate_manifest(self, scenario):
        assert verify_manifest_signature(scenario.cm1, SIGNING_KEY) is True
        assert verify_manifest_signature(scenario.cm1, b"other-key") is False
        scenario.archive.apply_manifest(scenario.cm1, signing_key=SIGNING_KEY)
        with pytest.raises(DuplicateManifestError):
            scenario.archive.apply_manifest(scenario.cm1, signing_key=SIGNING_KEY)

    def test_manifest_json_roundtrip_keeps_signature(self):
        manifest = make_manifest_cm1()
        text = dump_manifest_json(manifest)
        restored = load_manifest_json(text)
        assert restored.manifest_id == manifest.manifest_id
        assert len(restored.operations) == 2
        assert isinstance(restored.operations[0], HeaderAmendment)
        assert isinstance(restored.operations[1], HeaderAmendment)
        assert restored.operations[0].changes["xy_scalar"] == -10
        assert verify_manifest_signature(restored, SIGNING_KEY) is True

    def test_withdrawal_manifest_json_roundtrip(self):
        manifest = make_manifest_cm2()
        restored = load_manifest_json(dump_manifest_json(manifest))
        assert isinstance(restored.operations[0], TraceWithdrawal)
        assert restored.operations[0].physical_number == 4
        assert verify_manifest_signature(restored, SIGNING_KEY) is True


# ---------------------------------------------------------------------------
# Import surface compatibility
# ---------------------------------------------------------------------------

def test_alternative_import_paths_expose_same_api():
    from segpy.archive import MarineArchive as ArchiveViaSegpyArchive
    import marine_archive as root_module

    assert ArchiveViaSegpyArchive is MarineArchive
    assert root_module.MarineArchive is MarineArchive
    assert root_module.MetricWindow is MetricWindow


# ---------------------------------------------------------------------------
# Real SEG-Y reels through Segpy's trace_header entry point
# ---------------------------------------------------------------------------

class _StaticReelDataset(Dataset):
    """Minimal segpy Dataset backed by in-memory TraceHeaderRev1 headers."""

    def __init__(self, textual_lines, binary_header, trace_headers):
        self._textual = textual_lines
        self._binary = binary_header
        self._headers = trace_headers

    @property
    def textual_reel_header(self):
        return self._textual

    @property
    def binary_reel_header(self):
        return self._binary

    @property
    def extended_textual_header(self):
        return ()

    @property
    def dimensionality(self):
        return 1

    def trace_indexes(self):
        return range(len(self._headers))

    def num_traces(self):
        return len(self._headers)

    def trace_header(self, trace_index):
        return self._headers[trace_index]

    def trace_samples(self, trace_index, start=None, stop=None):
        return (0.0,)


def _card_lines(prefix):
    return [
        "C{:02d} GSB59478 REAL SEGY REEL {} CARD {:02d} {}".format(
            index + 1, prefix, index + 1, "X" * 20)
        for index in range(40)
    ]


def _real_metric_headers():
    return [
        TraceHeaderRev1(
            file_sequence_num=1, line_sequence_num=1, field_record_num=1, trace_num=1,
            coordinate_units=CoordinateUnits.LENGTH, xy_scalar=ScalarFactor.POS_1,
            source_x=6, source_y=0, group_x=4, group_y=0, num_samples=1,
            device_trace_identifier=4368),
        TraceHeaderRev1(
            file_sequence_num=2, line_sequence_num=2, field_record_num=1, trace_num=2,
            coordinate_units=CoordinateUnits.LENGTH, xy_scalar=ScalarFactor.POS_1,
            source_x=3, source_y=0, group_x=7, group_y=0, num_samples=1,
            device_trace_identifier=4369),
    ]


def _real_foot_headers():
    return [
        TraceHeaderRev1(
            file_sequence_num=1, line_sequence_num=1, field_record_num=2, trace_num=1,
            coordinate_units=CoordinateUnits.LENGTH, xy_scalar=ScalarFactor.NEG_10000,
            source_x=160000, source_y=0, group_x=168082, group_y=0, num_samples=1,
            device_trace_identifier=5101),
        TraceHeaderRev1(
            file_sequence_num=2, line_sequence_num=2, field_record_num=2, trace_num=2,
            coordinate_units=CoordinateUnits.LENGTH, xy_scalar=ScalarFactor.NEG_10000,
            source_x=160000, source_y=0, group_x=168086, group_y=0, num_samples=1,
            device_trace_identifier=5102),
    ]


def _write_real_reel(path: Path, headers):
    binary = BinaryReelHeader(num_samples=1, sample_interval=1000)
    dataset = _StaticReelDataset(_card_lines(path.stem), binary, headers)
    with open(path, "wb") as handle:
        write_segy(handle, dataset, encoding=ASCII)


def test_real_segy_reels_use_segpy_trace_header_entry(tmp_path):
    metric_path = tmp_path / "real_metric.segy"
    foot_path = tmp_path / "real_foot.segy"
    _write_real_reel(metric_path, _real_metric_headers())
    _write_real_reel(foot_path, _real_foot_headers())

    with open(metric_path, "rb") as fh_m, open(foot_path, "rb") as fh_f:
        reader_m = create_reader(fh_m, cache_directory=None, dimensionality=1)
        reader_f = create_reader(fh_f, cache_directory=None, dimensionality=1)
        meter_m = CountingTraceSource(reader_m)
        meter_f = CountingTraceSource(reader_f)

        archive = MarineArchive()
        archive.register_reel(VOL_METRIC, meter_m, EndorsedUnit.METRES)
        archive.register_reel(VOL_FOOT, meter_f, EndorsedUnit.FEET)
        archive.build_initial_version()

        # The archive went through Segpy's real trace_header() entry: 2 + 2 reads.
        assert meter_m.trace_header_reads == 2
        assert meter_f.trace_header_reads == 2
        assert meter_m.trace_sample_reads == 0
        assert meter_f.trace_sample_reads == 0

        result = archive.query(WINDOW_4_5)
        assert refs_by_volume(result) == {VOL_FOOT: (1,)}
        f1 = hit_for(result, VOL_FOOT, 1)
        assert f1.midpoint_x_m == FIRST_FOOT_METRES
        # Real Segpy enum values survive the original-field snapshot.
        assert int(f1.original_fields["xy_scalar"]) == -10000
        assert f1.original_fields["xy_scalar"] is ScalarFactor.NEG_10000
        assert int(f1.original_fields["coordinate_units"]) == 1

        # Both real metric traces sit exactly at 5 and are excluded by [4,5);
        # foot F2 at 5.00003064 m is the other [5,6) member.
        boundary = archive.query(MetricWindow(5, 6))
        assert refs_by_volume(boundary) == {VOL_METRIC: (1, 2), VOL_FOOT: (2,)}

        # A signed correction through the real-header pipeline moves only physical M1.
        correction = sign_manifest(CorrectionManifest(
            manifest_id="REAL-CM-1",
            operations=(HeaderAmendment(
                VOL_METRIC, 1,
                {"source_x": 49, "group_x": 49, "xy_scalar": ScalarFactor.NEG_10}),),
            signed_by=SIGNER), SIGNING_KEY)
        archive.apply_manifest(correction, signing_key=SIGNING_KEY)

        after = archive.query(WINDOW_4_5)
        assert refs_by_volume(after) == {VOL_METRIC: (1,), VOL_FOOT: (1,)}
        moved = hit_for(after, VOL_METRIC, 1)
        assert moved.midpoint_x_m == Decimal("4.9")
        assert moved.original_fields["source_x"] == 6
        twin = hit_for(archive.query(MetricWindow(5, 6)), VOL_METRIC, 2)
        assert twin.midpoint_x_m == Decimal(5)
        assert twin.effective_fields["source_x"] == 3

        # Repeated queries on the built/corrected versions reopen nothing.
        for _ in range(50):
            archive.query(WINDOW_4_5, version=1)
            archive.query(WINDOW_4_5)
        assert meter_m.trace_header_reads == 2
        assert meter_f.trace_header_reads == 2
        assert meter_m.trace_sample_reads == 0
        assert meter_f.trace_sample_reads == 0

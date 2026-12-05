"""Reconciliation rules re-checked against OCPP 1.6 and 2.0.1 samples."""
import json
import os
import uuid

import pytest

from ocpp.contrib.metering import load_archive
from ocpp.contrib.metering.engine import reconcile
from ocpp.contrib.metering.models import (
    GroupCap,
    Handover,
    MaintenanceBook,
    MeterInfo,
)
from ocpp.messages import Call, validate_payload

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__),
                                         os.pardir, os.pardir, os.pardir,
                                         os.pardir))
SAMPLE_DIR = os.path.join(REPO_ROOT, "examples", "metering")


def _sample_paths():
    return (
        os.path.join(SAMPLE_DIR, "maintenance_book.json"),
        [
            os.path.join(SAMPLE_DIR, "frames_v16.json"),
            os.path.join(SAMPLE_DIR, "frames_v201.json"),
        ],
        os.path.join(SAMPLE_DIR, "group_caps.json"),
    )


@pytest.fixture(scope="module")
def sample_report():
    book, docs, caps = load_archive(*_sample_paths())
    return reconcile(book, docs, caps)


def _session(report, session_id):
    return next(s for s in report.sessions if s.session_id == session_id)


def test_sample_frames_conform_to_real_ocpp_schemas():
    """The small samples validate against the library's OCPP schemas."""
    for version, filename in (("1.6", "frames_v16.json"),
                              ("2.0.1", "frames_v201.json")):
        with open(os.path.join(SAMPLE_DIR, filename), encoding="utf-8") as f:
            doc = json.load(f)
        for raw_frame in doc["frames"]:
            _, unique_id, action, payload = raw_frame
            validate_payload(Call(unique_id, action, payload), version)


def test_end_to_end_booked_energy_and_station_band(sample_report):
    assert _session(sample_report, "S-A").billed_energy_wh == 330.0
    assert _session(sample_report, "S-B").billed_energy_wh == 250.0
    assert _session(sample_report, "S-C").billed_energy_wh == 190.0
    assert sample_report.known_energy_wh == 770.0
    assert sample_report.station_min_wh == 770.0
    assert sample_report.station_max_wh == 950.0


def test_instantaneous_quantities_never_billed(sample_report):
    assert sample_report.instantaneous_dropped == 4
    assert sample_report.reading_counts["instantaneous"] == 4
    assert sample_report.reading_counts["total_energy"] > 0
    assert sample_report.reading_counts["phase_energy"] > 0
    for session in sample_report.sessions:
        for entry in session.ledger:
            assert entry.register_wh is not None


def test_duplicate_physical_sample_is_counted_once(sample_report):
    # v16-004 repeats the 10:02 sample of S-A; v16-203/v16-204 clash on S-C,
    # and each v201 Started frame repeats nothing but anchors stay unique.
    assert sample_report.duplicates_dropped >= 4
    conflict = [w for w in sample_report.warnings
                if "conflicting reports" in w]
    assert conflict and "first report kept" in conflict[0]
    session_c = _session(sample_report, "S-C")
    registered = [e.register_wh for e in session_c.ledger
                  if e.timestamp == "2026-11-20T10:02:00Z"]
    assert registered == [260.0]


def test_total_and_phase_registers_are_not_added(sample_report):
    session_a = _session(sample_report, "S-A")
    ok = [c for c in session_a.phase_checks if c.status == "ok"]
    assert ok
    for check in ok:
        assert abs(check.phase_sum_wh - check.total_wh) <= 1.0
    # 1050 Wh total is booked once; L1 (600) + L2 (450) never added on top.
    first_growth = next(e for e in session_a.ledger
                        if e.timestamp == "2026-11-20T10:01:00Z")
    assert first_growth.delta_wh == 50.0


def test_partial_phase_shift_is_flagged_but_total_stays_authoritative(
        sample_report):
    session_a = _session(sample_report, "S-A")
    partial = [c for c in session_a.phase_checks
               if c.timestamp == "2026-11-20T10:07:00Z"]
    assert len(partial) == 1
    assert partial[0].status == "partial_phases"
    assert partial[0].phases == ["L1"]
    entry = next(e for e in session_a.ledger
                 if e.timestamp == "2026-11-20T10:07:00Z")
    assert entry.delta_wh == 50.0


def test_confirmed_swap_uses_maintenance_continuation(sample_report):
    session_a = _session(sample_report, "S-A")
    swap_entries = [e for e in session_a.ledger
                    if "meter swap anchored" in e.note]
    assert len(swap_entries) == 1
    assert swap_entries[0].meter_serial == "M-NEW-1"
    assert swap_entries[0].register_wh == 0.0
    assert swap_entries[0].delta_wh is None
    assert session_a.gap_max_wh is None


def test_shared_meter_keeps_one_monotonic_register(sample_report):
    session_b = _session(sample_report, "S-B")
    serials = {e.meter_serial for e in session_b.ledger}
    assert serials == {"M-SHARED-2"}
    values = [e.register_wh for e in session_b.ledger]
    assert values == sorted(values)
    assert session_b.gap_max_wh is None


def test_unconfirmed_swap_opens_bounded_gap(sample_report):
    session_c = _session(sample_report, "S-C")
    assert session_c.gap_min_wh == 0.0
    assert session_c.gap_max_wh == 180.0
    boundary = [e for e in session_c.ledger
                if "unconfirmed meter boundary" in e.note]
    assert len(boundary) == 1
    assert boundary[0].delta_wh is None


def test_new_zero_point_books_no_negative_delta(sample_report):
    session_c = _session(sample_report, "S-C")
    new_meter = [e for e in session_c.ledger
                 if e.meter_serial == "M-NEW-3"]
    assert new_meter[0].register_wh == 0.0
    assert all(e.delta_wh is None or e.delta_wh >= 0.0 for e in new_meter)


def test_group_cap_bounds_whole_group_once_not_sum_of_vehicle_maxima():
    book = MaintenanceBook(
        station_id="ST-G",
        meters={
            1: MeterInfo(1, "OLD-1", "NEW-1", False, Handover(
                at=_ts("2026-11-20T10:08:00Z"), confirmed=False,
                shared_meter=False)),
            2: MeterInfo(2, "OLD-2", "NEW-2", False, Handover(
                at=_ts("2026-11-20T10:08:00Z"), confirmed=False,
                shared_meter=False)),
        },
        transactions={},
        connector_sessions={1: "G1", 2: "G2"},
        handover_windows=[
            (1, _ts("2026-11-20T10:08:00Z"), _ts("2026-11-20T10:12:00Z")),
            (2, _ts("2026-11-20T10:08:00Z"), _ts("2026-11-20T10:12:00Z")),
        ],
    )
    docs = [{
        "ocpp_version": "2.0.1",
        "frames": [
            _v201_frame(1, "g1", "2026-11-20T10:12:00Z", 0),
            _v201_frame(1, "g1", "2026-11-20T10:13:00Z", 10),
            _v201_frame(2, "g2", "2026-11-20T10:12:00Z", 0),
            _v201_frame(2, "g2", "2026-11-20T10:13:00Z", 20),
        ],
    }]
    caps = [GroupCap(
        window_start=_ts("2026-11-20T10:08:00Z"),
        window_end=_ts("2026-11-20T10:12:00Z"),
        energy_cap_wh=180.0,
    )]
    report = reconcile(book, docs, caps)
    assert report.known_energy_wh == 30.0
    # One group cap added once, even though two vehicles share the window.
    assert report.station_max_wh == 210.0
    for session in report.sessions:
        assert session.gap_max_wh == 180.0


def test_minute_summary_keeps_original_time_boundaries(sample_report):
    session_a = _session(sample_report, "S-A")
    first = session_a.minute_summary[0]
    assert first.minute_start == "2026-11-20T10:01:00Z"
    assert first.window_start == "2026-11-20T10:00:00Z"
    assert first.window_end == "2026-11-20T10:01:00Z"
    assert first.delta_wh == 50.0
    assert all(b.window_start <= b.window_end
               for b in sample_report.minute_summary)


def test_ledger_entries_trace_back_to_original_frames(sample_report):
    session_a = _session(sample_report, "S-A")
    growth = next(e for e in session_a.ledger
                  if e.timestamp == "2026-11-20T10:01:00Z")
    assert growth.frame_id == "v16-002:0"
    new_meter = next(e for e in session_a.ledger
                     if e.frame_id == "v201-002:0")
    assert new_meter.delta_wh == 40.0
    anchored = [e for e in session_a.ledger
                if e.source == "maintenance"]
    assert {e.frame_id for e in anchored} == {
        "handover:old-final", "handover:new-initial"}


def test_kwh_unit_is_normalized_to_wh():
    book = MaintenanceBook(
        station_id="ST-U",
        meters={1: MeterInfo(1, "M1", "M1", True)},
        transactions={},
        connector_sessions={1: "U1"},
    )
    docs = [{
        "ocpp_version": "2.0.1",
        "frames": [{
            "frame": [2, str(uuid.uuid4()), "TransactionEvent", {
                "eventType": "Updated",
                "timestamp": "2026-11-20T10:01:00Z",
                "triggerReason": "MeterValuePeriodic",
                "seqNo": 1,
                "evse": {"id": 1},
                "transactionInfo": {"transactionId": "u1"},
                "meterValue": [{
                    "timestamp": "2026-11-20T10:01:00Z",
                    "sampledValue": [
                        {"value": 1.0,
                         "measurand": "Energy.Active.Import.Register",
                         "unitOfMeasure": {"unit": "kWh"}},
                        {"value": 2.0,
                         "measurand": "Energy.Active.Import.Register",
                         "unitOfMeasure": {"unit": "kWh", "multiplier": 0}},
                    ],
                }],
            }],
            "ocpp_version": "2.0.1",
        }],
    }]
    report = reconcile(book, docs, [])
    entry = report.sessions[0].ledger[0]
    assert entry.register_wh == 1000.0


def test_register_rollback_never_books_negative_energy():
    book = MaintenanceBook(
        station_id="ST-R",
        meters={1: MeterInfo(1, "M1", "M1", True)},
        transactions={},
        connector_sessions={1: "R1"},
    )
    docs = [{
        "ocpp_version": "1.6",
        "frames": [
            _v16_frame("r-1", 1, "2026-11-20T10:01:00Z", 100),
            _v16_frame("r-2", 1, "2026-11-20T10:02:00Z", 80),
            _v16_frame("r-3", 1, "2026-11-20T10:03:00Z", 120),
        ],
    }]
    report = reconcile(book, docs, [])
    session = report.sessions[0]
    assert session.billed_energy_wh == 40.0
    assert any("register reset" in w for w in session.warnings)


def test_each_ocpp_version_reconciles_standalone():
    maintenance, _, caps_path = _sample_paths()
    book = MaintenanceBook.from_dict(_read_json(maintenance))
    caps = [GroupCap.from_dict(item)
            for item in _read_json(caps_path)["group_caps"]]

    v16_doc = _read_json(os.path.join(SAMPLE_DIR, "frames_v16.json"))
    v201_doc = _read_json(os.path.join(SAMPLE_DIR, "frames_v201.json"))

    report_v16 = reconcile(book, [v16_doc], caps)
    report_v201 = reconcile(book, [v201_doc], caps)
    report_both = reconcile(book, [v16_doc, v201_doc], caps)

    standalone = (report_v16.known_energy_wh
                  + report_v201.known_energy_wh)
    assert report_v16.known_energy_wh == 410.0
    assert report_v201.known_energy_wh == 360.0
    assert standalone == report_both.known_energy_wh
    assert report_v16.station_max_wh == 410.0 + 180.0
    assert report_v201.station_max_wh == 360.0 + 180.0


def _read_json(path):
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def _ts(text):
    from ocpp.contrib.metering.models import parse_timestamp
    return parse_timestamp(text)


def _v201_frame(connector_id, transaction_id, timestamp, value):
    return [2, str(uuid.uuid4()), "TransactionEvent", {
        "eventType": "Updated",
        "timestamp": timestamp,
        "triggerReason": "MeterValuePeriodic",
        "seqNo": 1,
        "evse": {"id": connector_id},
        "transactionInfo": {"transactionId": transaction_id},
        "meterValue": [{
            "timestamp": timestamp,
            "sampledValue": [{
                "value": value,
                "measurand": "Energy.Active.Import.Register",
                "unitOfMeasure": {"unit": "Wh"},
            }],
        }],
    }]


def _v16_frame(unique_id, connector_id, timestamp, value):
    return [2, unique_id, "MeterValues", {
        "connectorId": connector_id,
        "meterValue": [{
            "timestamp": timestamp,
            "sampledValue": [{
                "value": str(value),
                "measurand": "Energy.Active.Import.Register",
                "unit": "Wh",
            }],
        }],
    }]

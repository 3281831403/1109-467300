"""Reconciliation engine.

Billing rules enforced here:

* Only monotonic growth of a cumulative ``Energy.Active.Import.Register`` is
  booked. Instantaneous power/current/voltage never enters the ledger.
* Two reports of the same physical sample (same meter, timestamp, measurand
  and phase) are counted once, never added together.
* Per-phase registers are cross checked against the total register; a partial
  phase set or a mismatch is reported, never used to patch the bill.
* A confirmed meter swap uses the maintenance book's continuation readings.
  An unconfirmed swap opens a gap with a minimum/maximum band. The group-wide
  energy cap, when present, bounds the whole group at once; per-vehicle maxima
  are never summed to reconstruct it.
"""
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from ocpp.contrib.metering.ingest import ingest_frames
from ocpp.contrib.metering.models import (
    ENERGY_IMPORT_REGISTER,
    INSTANTANEOUS,
    PHASE_ENERGY,
    SOURCE_MAINTENANCE,
    TOTAL_ENERGY,
    GroupCap,
    LedgerEntry,
    MinuteBucket,
    PhaseCheck,
    Reading,
    SessionReport,
    StationReport,
)

TOLERANCE_WH = 1.0


def _iso(value: datetime) -> str:
    return value.isoformat().replace("+00:00", "Z")


def parse_iso(value: str) -> datetime:
    text = value[:-1] + "+00:00" if value.endswith("Z") else value
    parsed = datetime.fromisoformat(text)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _handover_anchors(book) -> List[Reading]:
    """Turn confirmed continuation readings into ledger anchors."""
    anchors: List[Reading] = []
    for connector_id, info in book.meters.items():
        handover = info.handover
        if handover is None or not handover.confirmed:
            continue
        session_id = None
        if handover.old_transaction_id is not None:
            session_id = book.transactions.get(handover.old_transaction_id)
        if session_id is None and handover.new_transaction_id is not None:
            session_id = book.transactions.get(handover.new_transaction_id)
        if session_id is None:
            continue
        if handover.old_final_wh is not None:
            anchors.append(Reading(
                session_id=session_id, connector_id=connector_id,
                meter_serial=info.old_meter_serial, timestamp=handover.at,
                measurand=ENERGY_IMPORT_REGISTER, kind=TOTAL_ENERGY,
                source=SOURCE_MAINTENANCE, frame_id="handover:old-final",
                value_wh=float(handover.old_final_wh),
                raw_value=float(handover.old_final_wh),
                context="Interruption.Begin", is_cumulative=True,
            ))
        if handover.new_initial_wh is not None:
            anchors.append(Reading(
                session_id=session_id, connector_id=connector_id,
                meter_serial=info.new_meter_serial, timestamp=handover.at,
                measurand=ENERGY_IMPORT_REGISTER, kind=TOTAL_ENERGY,
                source=SOURCE_MAINTENANCE, frame_id="handover:new-initial",
                value_wh=float(handover.new_initial_wh),
                raw_value=float(handover.new_initial_wh),
                context="Interruption.Begin", is_cumulative=True,
            ))
    return anchors


def _dedupe(readings: List[Reading]) -> Tuple[List[Reading], int, List[str]]:
    seen: Dict[tuple, Reading] = {}
    result: List[Reading] = []
    dropped = 0
    warnings: List[str] = []
    for reading in readings:
        key = reading.dedup_key()
        if key not in seen:
            seen[key] = reading
            result.append(reading)
            continue
        dropped += 1
        existing = seen[key]
        if (reading.value_wh is not None
                and existing.value_wh is not None
                and abs(reading.value_wh - existing.value_wh) > TOLERANCE_WH):
            warnings.append(
                f"conflicting reports for one physical sample {key}: "
                f"{existing.value_wh} Wh ({existing.frame_id}) vs "
                f"{reading.value_wh} Wh ({reading.frame_id}); "
                "first report kept")
    return result, dropped, warnings


def _phase_checks(readings: List[Reading]) -> List[PhaseCheck]:
    checks: List[PhaseCheck] = []
    by_ts: Dict[datetime, List[Reading]] = {}
    for reading in readings:
        if reading.kind in (TOTAL_ENERGY, PHASE_ENERGY):
            by_ts.setdefault(reading.timestamp, []).append(reading)

    expected_phases = max(
        (len({r.phase for r in group if r.kind == PHASE_ENERGY})
         for group in by_ts.values()),
        default=0,
    )

    for timestamp in sorted(by_ts):
        group = by_ts[timestamp]
        total = next((r for r in group if r.kind == TOTAL_ENERGY), None)
        phases = [r for r in group if r.kind == PHASE_ENERGY
                  and r.value_wh is not None]
        if not phases:
            continue
        phase_sum = sum(r.value_wh for r in phases)
        phase_names = sorted(r.phase or "?" for r in phases)
        total_wh = total.value_wh if total is not None else None
        if total is None:
            status, detail = "phase_only", "no total register at this sample"
        elif len(phases) < expected_phases:
            status = "partial_phases"
            detail = (f"only {len(phases)} of {expected_phases} phase "
                      f"registers present ({','.join(phase_names)}); partial "
                      "sum is not booked")
        elif abs(phase_sum - total_wh) <= TOLERANCE_WH:
            status, detail = "ok", "phase sum matches total register"
        else:
            status = "mismatch"
            detail = (f"phase sum {phase_sum:.3f} Wh differs from total "
                      f"{total_wh:.3f} Wh; total register stays authoritative")
        checks.append(PhaseCheck(
            timestamp=_iso(timestamp), total_wh=total_wh,
            phase_sum_wh=phase_sum, phases=phase_names,
            status=status, detail=detail,
        ))
    return checks


def _minute_buckets(ledger: List[LedgerEntry]) -> List[MinuteBucket]:
    buckets: List[MinuteBucket] = []
    for entry in ledger:
        if entry.delta_wh is None or entry.delta_wh <= 0:
            continue
        stamp = parse_iso(entry.timestamp)
        minute = stamp.replace(second=0, microsecond=0)
        buckets.append(MinuteBucket(
            minute_start=_iso(minute),
            window_start=entry.window_start or entry.timestamp,
            window_end=entry.timestamp,
            delta_wh=entry.delta_wh,
            sources=[entry.source],
        ))
    return buckets


def _session_energy(session_id: str, connector_id: int,
                    readings: List[Reading], book) -> SessionReport:
    report = SessionReport(session_id=session_id, connector_id=connector_id)
    totals = sorted(
        (r for r in readings if r.kind == TOTAL_ENERGY),
        key=lambda r: (r.timestamp, r.source),
    )
    report.phase_checks = _phase_checks(readings)

    ledger: List[LedgerEntry] = []
    billed = 0.0
    current_meter: Optional[str] = None
    last_value: Optional[float] = None
    last_ts: Optional[datetime] = None

    for reading in totals:
        value = reading.value_wh
        if value is None:
            report.warnings.append(
                f"{_iso(reading.timestamp)} cumulative reading without a "
                "Wh value, skipped")
            continue

        meter_changed = current_meter is not None and \
            reading.meter_serial != current_meter
        rolled_back = (last_value is not None and value < last_value
                       and not meter_changed)

        if meter_changed or rolled_back:
            info = book.meters.get(connector_id)
            confirmed = bool(info and info.handover
                             and info.handover.confirmed)
            if meter_changed and info and not info.shared_meter and confirmed:
                note = ("meter swap anchored by maintenance book; new meter "
                        f"starts at {value:.3f} Wh")
            elif rolled_back:
                note = (f"register reset from {last_value:.3f} Wh to "
                        f"{value:.3f} Wh without a confirmed swap; treated as "
                        "a new zero point, no negative delta booked")
                report.warnings.append(note)
            else:
                note = ("unconfirmed meter boundary; continuation unknown, "
                        "gap opened")
                report.warnings.append(note)
            ledger.append(LedgerEntry(
                timestamp=_iso(reading.timestamp), source=reading.source,
                frame_id=reading.frame_id,
                meter_serial=reading.meter_serial, register_wh=value,
                delta_wh=None, note=note,
                window_start=_iso(last_ts) if last_ts else None,
            ))
        else:
            if last_value is None:
                delta = None
            else:
                delta = max(0.0, value - last_value)
            if delta is not None and delta > 0:
                billed += delta
            window_start = (_iso(last_ts) if last_ts
                            else _iso(reading.timestamp))
            ledger.append(LedgerEntry(
                timestamp=_iso(reading.timestamp), source=reading.source,
                frame_id=reading.frame_id,
                meter_serial=reading.meter_serial, register_wh=value,
                delta_wh=delta, note=f"growth on {reading.meter_serial}",
                window_start=window_start,
            ))

        current_meter = reading.meter_serial
        last_value = value
        last_ts = reading.timestamp

    report.ledger = ledger
    report.billed_energy_wh = round(billed, 6)
    report.minute_summary = _minute_buckets(ledger)
    return report


def _gap_specs(book) -> List[Tuple[int, datetime, datetime]]:
    gaps = []
    window_by_connector = {
        connector_id: (start, end)
        for connector_id, start, end in book.handover_windows
    }
    for connector_id, info in book.meters.items():
        handover = info.handover
        if handover is None or handover.confirmed or info.shared_meter:
            continue
        start, end = window_by_connector.get(
            connector_id, (handover.at, handover.at))
        gaps.append((connector_id, start, end))
    return gaps


def _cap_for_window(start: datetime, end: datetime,
                    caps: List[GroupCap]) -> Optional[GroupCap]:
    covering = [
        cap for cap in caps
        if cap.window_start <= start and cap.window_end >= end
    ]
    if not covering:
        return None
    return min(covering, key=lambda cap: cap.energy_cap_wh)


def reconcile(book, frame_docs: List[Dict[str, Any]],
              group_caps: List[GroupCap]) -> StationReport:
    readings: List[Reading] = []
    warnings: List[str] = []
    for doc in frame_docs:
        doc_readings, doc_warnings = ingest_frames(doc, book)
        readings.extend(doc_readings)
        warnings.extend(doc_warnings)

    readings.extend(_handover_anchors(book))

    reading_counts = {
        TOTAL_ENERGY: 0,
        PHASE_ENERGY: 0,
        INSTANTANEOUS: 0,
        "other": 0,
    }
    for reading in readings:
        if reading.kind in reading_counts:
            reading_counts[reading.kind] += 1
        else:
            reading_counts["other"] += 1

    instantaneous_dropped = sum(
        1 for reading in readings if reading.kind == INSTANTANEOUS)
    readings = [r for r in readings if r.kind != INSTANTANEOUS]

    readings, duplicates_dropped, dedupe_warnings = _dedupe(readings)
    warnings.extend(dedupe_warnings)

    sessions: Dict[str, List[Reading]] = {}
    connector_by_session: Dict[str, int] = {}
    for reading in readings:
        sessions.setdefault(reading.session_id, []).append(reading)
        connector_by_session[reading.session_id] = reading.connector_id

    reports: List[SessionReport] = []
    for session_id in sorted(sessions):
        connector_id = connector_by_session[session_id]
        reports.append(_session_energy(
            session_id, connector_id, sessions[session_id], book))

    gap_specs = _gap_specs(book)
    used_caps: List[GroupCap] = []
    for connector_id, start, end in gap_specs:
        cap = _cap_for_window(start, end, group_caps)
        target = next((r for r in reports
                       if r.connector_id == connector_id), None)
        if target is None:
            continue
        target.gap_min_wh = 0.0
        if cap is not None:
            target.gap_max_wh = cap.energy_cap_wh
            target.warnings.append(
                f"unconfirmed swap window {_iso(start)}..{_iso(end)}: unknown "
                f"energy bounded by group cap {cap.energy_cap_wh} Wh "
                "(shared group bound, not a per-vehicle allowance)")
            if cap not in used_caps:
                used_caps.append(cap)
        else:
            target.gap_max_wh = None
            target.warnings.append(
                f"unconfirmed swap window {_iso(start)}..{_iso(end)}: no "
                "supporting bound in the archive, gap stays open above 0 Wh")

    known_energy = round(sum(r.billed_energy_wh for r in reports), 6)
    if gap_specs:
        if used_caps:
            cap_total = sum(cap.energy_cap_wh for cap in used_caps)
            station_max = round(known_energy + cap_total, 6)
        else:
            station_max = None
    else:
        station_max = known_energy

    minute_summary: List[MinuteBucket] = []
    for report in reports:
        minute_summary.extend(report.minute_summary)
    minute_summary.sort(key=lambda bucket: (bucket.minute_start,
                                            bucket.window_end))

    cap_view = [
        {
            "window_start": _iso(cap.window_start),
            "window_end": _iso(cap.window_end),
            "energy_cap_wh": cap.energy_cap_wh,
            "note": cap.note,
        }
        for cap in group_caps
    ]

    return StationReport(
        station_id=book.station_id,
        sessions=reports,
        minute_summary=minute_summary,
        known_energy_wh=known_energy,
        station_min_wh=known_energy,
        station_max_wh=station_max,
        group_caps=cap_view,
        duplicates_dropped=duplicates_dropped,
        instantaneous_dropped=instantaneous_dropped,
        reading_counts=reading_counts,
        warnings=warnings,
    )

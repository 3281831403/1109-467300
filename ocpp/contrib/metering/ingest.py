"""Ingest raw OCPP 1.6 and OCPP 2.0.1 frames into normalized readings.

The input keeps the original on-the-wire OCPP message structure: every frame is
a plain OCPP JSON Call ``[2, uniqueId, action, payload]``. Only the envelope
around the frame adds which OCPP version it belongs to, because a bare frame
does not carry its own version.
"""
from typing import Any, Dict, List, Optional, Tuple

from ocpp.contrib.metering.models import (
    ENERGY_IMPORT_REGISTER,
    INSTANTANEOUS,
    OTHER,
    PHASE_ENERGY,
    SOURCE_V16,
    SOURCE_V201,
    TOTAL_ENERGY,
    MaintenanceBook,
    Reading,
    parse_timestamp,
)

V16 = "1.6"
V201 = "2.0.1"


def classify(measurand: str, phase: Optional[str]) -> str:
    """Classify a sampled value by billing relevance."""
    if measurand == ENERGY_IMPORT_REGISTER:
        return PHASE_ENERGY if phase else TOTAL_ENERGY
    if measurand.startswith("Power.") or measurand in (
        "Current.Import",
        "Current.Export",
        "Current.Offered",
        "Voltage",
        "Frequency",
    ):
        return INSTANTANEOUS
    return OTHER


def _to_wh(value: float, unit: Optional[str],
           multiplier: int) -> Optional[float]:
    """Normalize an energy value to Wh. Non-energy units return ``None``."""
    unit = (unit or "Wh").strip()
    if unit == "Wh":
        return value * (10 ** multiplier)
    if unit == "kWh":
        return value * 1000.0 * (10 ** multiplier)
    return None


def _resolve_meter(book: MaintenanceBook, connector_id: int,
                   timestamp) -> Tuple[str, Optional[str]]:
    info = book.meters.get(connector_id)
    if info is None:
        return ("connector-%d" % connector_id,
                "connector unknown to maintenance book")
    if info.shared_meter:
        return info.old_meter_serial, None
    if info.handover is not None and timestamp >= info.handover.at:
        return info.new_meter_serial, None
    return info.old_meter_serial, None


def _make_reading(book, connector_id, session_id, timestamp, measurand, phase,
                  raw_value, unit, multiplier, context, source, frame_id,
                  is_cumulative) -> Reading:
    meter_serial, warning = _resolve_meter(book, connector_id, timestamp)
    kind = classify(measurand, phase)
    value_wh: Optional[float] = None
    if kind in (TOTAL_ENERGY, PHASE_ENERGY):
        value_wh = _to_wh(raw_value, unit, multiplier)
    return Reading(
        session_id=session_id,
        connector_id=connector_id,
        meter_serial=meter_serial,
        timestamp=timestamp,
        measurand=measurand,
        kind=kind,
        source=source,
        frame_id=frame_id,
        phase=phase,
        value_wh=value_wh,
        raw_value=float(raw_value),
        unit=unit or "Wh",
        multiplier=multiplier,
        context=context,
        is_cumulative=is_cumulative,
    ), warning


def _session_id(book: MaintenanceBook, transaction_id: Optional[str],
                connector_id: int) -> str:
    if transaction_id is not None:
        mapped = book.transactions.get(str(transaction_id))
        if mapped is not None:
            return mapped
        return f"txn-{transaction_id}"
    return book.connector_sessions.get(
        connector_id, f"connector-{connector_id}")


def _parse_v16(frame: List[Any], book: MaintenanceBook) -> List[Reading]:
    _, unique_id, action, payload = frame
    readings: List[Reading] = []
    if action in ("StartTransaction", "StopTransaction"):
        connector_id = payload.get("connectorId")
        if connector_id is None:
            # OCPP 1.6 StopTransaction does not carry connectorId.
            connector_id = book.connector_for_transaction(
                payload.get("transactionId"))
        if connector_id is None:
            return readings
        connector_id = int(connector_id)
    else:
        connector_id = int(payload["connectorId"])
    transaction_id = (str(payload["transactionId"])
                      if payload.get("transactionId") is not None else None)
    session_id = _session_id(book, transaction_id, connector_id)

    if action == "MeterValues":
        for mv_index, meter_value in enumerate(payload.get("meterValue", [])):
            timestamp = parse_timestamp(meter_value["timestamp"])
            frame_id = f"{unique_id}:{mv_index}"
            for sample in meter_value.get("sampledValue", []):
                measurand = sample.get(
                    "measurand", ENERGY_IMPORT_REGISTER)
                reading, _ = _make_reading(
                    book, connector_id, session_id, timestamp, measurand,
                    sample.get("phase"), float(sample["value"]),
                    sample.get("unit", "Wh"), 0, sample.get("context"),
                    SOURCE_V16, frame_id,
                    is_cumulative=measurand.endswith("Register"),
                )
                readings.append(reading)

    elif action in ("StartTransaction", "StopTransaction"):
        timestamp = parse_timestamp(payload["timestamp"])
        context = ("Transaction.Begin" if action == "StartTransaction"
                   else "Transaction.End")
        txn = (str(payload["transactionId"])
               if payload.get("transactionId") is not None else None)
        session_id = _session_id(book, txn, connector_id)
        meter_value = (payload["meterStart"] if action == "StartTransaction"
                       else payload["meterStop"])
        reading, _ = _make_reading(
            book, connector_id, session_id, timestamp,
            ENERGY_IMPORT_REGISTER, None, float(meter_value), "Wh", 0,
            context, SOURCE_V16, str(unique_id), is_cumulative=True,
        )
        readings.append(reading)

    return readings


def _parse_v201(frame: List[Any], book: MaintenanceBook) -> List[Reading]:
    _, unique_id, action, payload = frame
    if action != "TransactionEvent":
        return []

    evse = payload.get("evse") or {}
    connector_id = int(evse["id"])
    transaction_id = str(payload["transactionInfo"]["transactionId"])
    session_id = _session_id(book, transaction_id, connector_id)
    event_type = payload["eventType"]
    event_timestamp = parse_timestamp(payload["timestamp"])

    readings: List[Reading] = []
    for mv_index, meter_value in enumerate(payload.get("meterValue", [])):
        timestamp = parse_timestamp(
            meter_value.get("timestamp", payload["timestamp"]))
        frame_id = f"{unique_id}:{mv_index}"
        for sample in meter_value.get("sampledValue", []):
            measurand = sample.get(
                "measurand", ENERGY_IMPORT_REGISTER)
            uom = sample.get("unitOfMeasure") or {}
            unit = uom.get("unit", "Wh")
            multiplier = int(uom.get("multiplier", 0))
            context = sample.get("context")
            if context is None:
                if event_type == "Started":
                    context = "Transaction.Begin"
                elif event_type == "Ended":
                    context = "Transaction.End"
            reading, _ = _make_reading(
                book, connector_id, session_id,
                timestamp if meter_value.get("timestamp") else event_timestamp,
                measurand, sample.get("phase"), float(sample["value"]),
                unit, multiplier, context, SOURCE_V201, frame_id,
                is_cumulative=measurand.endswith("Register"),
            )
            readings.append(reading)

    return readings


def ingest_frames(frames_doc: Dict[str, Any],
                  book: MaintenanceBook) -> Tuple[List[Reading], List[str]]:
    """Parse a frame document into normalized readings.

    A frame document has the shape::

        {"station_id": "...", "frames": [
            {"ocpp_version": "1.6", "frame": [2, "id", "MeterValues", {...}]},
            {"ocpp_version": "2.0.1",
             "frame": [2, "id", "TransactionEvent", {...}]},
        ]}
    """
    readings: List[Reading] = []
    warnings: List[str] = []
    doc_version = str(frames_doc.get("ocpp_version", ""))
    for index, envelope in enumerate(frames_doc.get("frames", [])):
        if isinstance(envelope, dict):
            version = str(envelope["ocpp_version"])
            frame = envelope["frame"]
        else:
            version = doc_version
            frame = envelope
        if not isinstance(frame, list) or frame[0] != 2:
            warnings.append(f"frame #{index} is not an OCPP Call, skipped")
            continue
        if version == V16:
            readings.extend(_parse_v16(frame, book))
        elif version == V201:
            readings.extend(_parse_v201(frame, book))
        else:
            warnings.append(
                f"frame #{index} has unsupported version {version}, skipped")
    return readings, warnings

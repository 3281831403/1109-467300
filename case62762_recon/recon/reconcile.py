"""Reconciliation: turn simulated/archived byte records into round attribution
and evidence labels.

The reconciler is deliberately conservative:

* a byte is ``wire_observed`` only when it appears in the directional wire
  record (the disk serial capture) with a sampling window;
* bytes accepted by ``write`` but still in a queue at the end are
  ``queued_pending`` with explicit ranges;
* bytes removed by a registered clear rule are ``buffer_sunk`` and name the
  rule;
* an explicit device acknowledgement requires a captured inbound frame that
  matches a declared acknowledgement pattern.  XON/XOFF and pause release are
  flow control, never acknowledgements; absence of a captured reply is
  ``no_explicit_ack`` (and a sunk/unknown fragment must not be upgraded).
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from .model import Direction, EvidenceStatus, XON, XOFF
from .engine import SimulationResult


# A frame counts as an explicit application ACK only with one of these prefixes
# in the captured D2H stream.  The WS-720 readings are "W,..." frames and the
# 0x11/0x13 bytes are flow control, so none qualifies.
ACK_PREFIXES = ("ACK", "OK", "+ACK", "ACK:")


def wire_signature(result: SimulationResult) -> dict[str, dict[str, str]]:
    """Canonical archive-resolution signature: hex streams per window/direction."""
    streams: dict[tuple[str, str], list[str]] = defaultdict(list)
    for byte in result.wire:
        streams[(byte.round_id or "<none>", byte.direction.value)].append(f"{byte.value:02X}")
    signature: dict[str, dict[str, str]] = {}
    for window_id in ("R1", "R2", "GAP", "R3", "R4", "<none>"):
        signature[window_id] = {
            "H2D": "".join(streams.get((window_id, Direction.H2D.value), [])),
            "D2H": "".join(streams.get((window_id, Direction.D2H.value), [])),
        }
    return {key: value for key, value in signature.items() if value["H2D"] or value["D2H"]}


def control_byte_summary(result: SimulationResult) -> list[dict[str, Any]]:
    """Raw control bytes seen on the wire and whether the LDS consumed them."""
    return [
        {
            "tick": byte.tick,
            "round": byte.round_id,
            "dir": byte.direction.value,
            "byte": f"0x{byte.value:02X}",
            "meaning": "XON" if byte.value == XON else "XOFF" if byte.value == XOFF else "?",
            "lds_consumed": byte.lds_consumed,
        }
        for byte in result.wire
        if byte.value in (XON, XOFF)
    ]


def attribute_fragments(archive, result: SimulationResult) -> dict[str, Any]:
    """Per-original-fragment byte lifecycle and round attribution."""
    attribution: dict[str, Any] = {}
    for fragment in archive.fragments:
        byte_rows = []
        round_ranges: dict[str, list[dict[str, Any]]] = defaultdict(list)
        status_counts: dict[str, int] = defaultdict(int)
        for index, value in enumerate(fragment.payload):
            tag = result.tags.get((fragment.fragment_id, index)) if fragment.direction is Direction.H2D else None
            if tag is None:
                # D2H fragments are device-originated; track via wire records.
                wire_bytes = [w for w in result.wire
                              if w.fragment_id == fragment.fragment_id and w.byte_index == index]
                wire = wire_bytes[0] if wire_bytes else None
                row = {
                    "index": index,
                    "hex": f"{value:02X}",
                    "tick_enqueued": fragment.written_tick,
                    "tick_wire": wire.tick if wire else None,
                    "round": wire.round_id if wire else None,
                    "status": EvidenceStatus.WIRE_OBSERVED.value if wire else EvidenceStatus.UNKNOWN.value,
                    "cleared_by": None,
                    "consumed_by": None,
                }
                if wire and wire.round_id:
                    round_ranges[wire.round_id].append(index)
                status_counts[row["status"]] += 1
            else:
                status = tag.fate()
                if tag.cleared_by:
                    status = EvidenceStatus.BUFFER_SUNK.value
                elif tag.wire_tick is not None:
                    status = EvidenceStatus.WIRE_OBSERVED.value
                else:
                    status = EvidenceStatus.QUEUED_PENDING.value
                row = {
                    "index": index,
                    "hex": f"{value:02X}",
                    "tick_enqueued": tag.enqueue_tick,
                    "tick_wire": tag.wire_tick,
                    "round": tag.round_id,
                    "arrived_peer_tick": tag.arrived_peer_tick,
                    "status": status,
                    "cleared_by": tag.cleared_by,
                    "consumed_by": tag.consumed_by,
                }
                if tag.wire_tick is not None and tag.round_id:
                    round_ranges[tag.round_id].append(index)
                status_counts[status] += 1
            byte_rows.append(row)

        grouped_rounds = []
        for round_id, indexes in round_ranges.items():
            grouped_rounds.append({
                "round": round_id,
                "byte_index_range": [min(indexes), max(indexes)],
                "byte_count": len(indexes),
                "hex": "".join(byte_rows[i]["hex"] for i in sorted(indexes)),
            })
        if fragment.direction is Direction.H2D:
            write_record = next((a for a in result.write_audit
                                 if a["fragment_id"] == fragment.fragment_id), None)
        else:
            write_record = None
        attribution[fragment.fragment_id] = {
            "direction": fragment.direction.value,
            "kind": fragment.kind,
            "payload_ascii": fragment.payload.decode("latin-1", errors="replace"),
            "payload_hex": fragment.payload.hex(),
            "write_returned": write_record["write_returned"] if write_record else fragment.length,
            "requested_bytes": fragment.length,
            "bytes": byte_rows,
            "round_attribution": grouped_rounds,
            "status_counts": dict(status_counts),
            "explicit_device_ack": False,
            "ack_note": "记录中无匹配 ACK 模式的设备应答帧；暂停解除/恢复不等于交付或应答",
        }
    return attribution


def pending_and_sinks(result: SimulationResult) -> dict[str, Any]:
    """Real pending byte ranges on both sides at end of the replay, plus sinks."""
    def range_summary(tags):
        groups: dict[str, list[ByteTag]] = defaultdict(list)
        for tag in tags:
            groups[tag.fragment_id].append(tag)
        out = {}
        for fragment_id, items in groups.items():
            indexes = sorted(tag.byte_index for tag in items)
            out[fragment_id] = {
                "byte_index_range": [min(indexes), max(indexes)] if indexes else None,
                "count": len(items),
                "hex": "".join(f"{tag.value:02X}" for tag in sorted(items, key=lambda t: t.byte_index)),
                "location": "queue",
            }
        return out

    sinks: list[dict[str, Any]] = []
    for tag in result.cleared:
        sinks.append({
            "fragment_id": tag.fragment_id,
            "byte_index": tag.byte_index,
            "hex": f"{tag.value:02X}",
            "direction": tag.direction.value,
            "wire_tick": tag.wire_tick,
            "round": tag.round_id,
            "cleared_by": tag.cleared_by,
            "rule_effect": tag.note,
        })
    return {
        "end_host_tx_pending_H2D": range_summary(result.end_host_tx),
        "end_device_tx_pending_D2H": range_summary(result.end_dev_tx),
        "end_device_rx_unconsumed": range_summary(result.end_dev_rx),
        "end_host_rx_held": range_summary(result.end_host_rx),
        "sunk_bytes": sinks,
    }


def detect_explicit_acks(result: SimulationResult) -> list[dict[str, Any]]:
    """Find captured D2H frames that are genuine application acknowledgements."""
    d2h = [byte for byte in result.wire if byte.direction is Direction.D2H and not byte.is_control]
    frames: list[str] = []
    current = bytearray()
    for byte in d2h:
        current.append(byte.value)
        if current.endswith(b"\r\n"):
            frames.append(bytes(current).decode("latin-1", errors="replace").strip())
            current.clear()
    acks = []
    for frame in frames:
        upper = frame.upper()
        if any(upper.startswith(prefix) for prefix in ACK_PREFIXES):
            acks.append({"frame": frame, "classification": EvidenceStatus.EXPLICIT_ACK.value})
    return acks


def evaluate_timeline(archive, registry, candidate: dict, result: SimulationResult,
                      archive_signature: dict[str, dict[str, str]]) -> dict[str, Any]:
    signature = wire_signature(result)
    matches = signature == archive_signature
    attribution = attribute_fragments(archive, result)
    pending = pending_and_sinks(result)
    acks = detect_explicit_acks(result)
    return {
        "timeline_id": candidate["timeline_id"],
        "ops": candidate["ops"],
        "host_permutation": candidate["host_permutation"],
        "apply_variant": candidate["apply_variant"],
        "apply_tick": candidate["apply_tick"],
        "apply_label": candidate["apply_label"],
        "apply_note": candidate["apply_note"],
        "legal": candidate["legal"],
        "archive_signature_match": matches,
        "signature": signature,
        "control_bytes": control_byte_summary(result),
        "receipts": [receipt.to_dict() for receipt in result.receipts],
        "controls": [event.to_dict() for event in result.controls],
        "write_audit": result.write_audit,
        "round_attribution": attribution,
        "pending_and_sinks": pending,
        "explicit_acks": acks,
        "pause_reasons_at_end": sorted(result.host_tx_pause_reasons),
        "settings_final": result.settings_final.termios_summary() if result.settings_final else None,
        "wire_records": [byte.to_record() for byte in result.wire],
    }

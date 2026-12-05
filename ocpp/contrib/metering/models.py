"""Data models for the local meter reconciliation tool.

The tool only books energy that is backed by a cumulative register reading
(``Energy.Active.Import.Register``). Per-phase registers and instantaneous
quantities are kept for cross checking, never for billing.
"""
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

ENERGY_IMPORT_REGISTER = "Energy.Active.Import.Register"
ENERGY_EXPORT_REGISTER = "Energy.Active.Export.Register"

TOTAL_ENERGY = "total_energy"
PHASE_ENERGY = "phase_energy"
INSTANTANEOUS = "instantaneous"
OTHER = "other"

SOURCE_V16 = "ocpp1.6"
SOURCE_V201 = "ocpp2.0.1"
SOURCE_MAINTENANCE = "maintenance"


def parse_timestamp(value: str) -> datetime:
    """Parse an OCPP date-time string into a timezone-aware datetime."""
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


@dataclass
class Reading:
    """One normalized sampled value.

    Energy readings are normalized to Wh in ``value_wh``. Non-energy readings
    keep their raw value in ``raw_value`` and ``value_wh`` is ``None``.
    """

    session_id: str
    connector_id: int
    meter_serial: str
    timestamp: datetime
    measurand: str
    kind: str
    source: str
    frame_id: str
    phase: Optional[str] = None
    value_wh: Optional[float] = None
    raw_value: Optional[float] = None
    unit: str = "Wh"
    multiplier: int = 0
    context: Optional[str] = None
    is_cumulative: bool = False

    def dedup_key(self) -> tuple:
        return (
            self.session_id,
            self.meter_serial,
            self.timestamp,
            self.measurand,
            self.phase,
        )


@dataclass
class Handover:
    """A meter swap recorded in the station maintenance book."""

    at: datetime
    confirmed: bool
    shared_meter: bool
    old_final_wh: Optional[float] = None
    new_initial_wh: Optional[float] = None
    old_transaction_id: Optional[str] = None
    new_transaction_id: Optional[str] = None


@dataclass
class MeterInfo:
    connector_id: int
    old_meter_serial: str
    new_meter_serial: str
    shared_meter: bool
    handover: Optional[Handover] = None


@dataclass
class MaintenanceBook:
    """Everything the maintenance book guarantees about a station."""

    station_id: str
    meters: Dict[int, MeterInfo]
    transactions: Dict[str, str]
    connector_sessions: Dict[int, str]
    handover_windows: List[tuple] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "MaintenanceBook":
        meters: Dict[int, MeterInfo] = {}
        windows: List[tuple] = []
        for entry in data.get("meters", []):
            handover = None
            raw_handover = entry.get("handover")
            if raw_handover is not None:
                at = parse_timestamp(raw_handover["at"])
                handover = Handover(
                    at=at,
                    confirmed=bool(raw_handover.get("confirmed", False)),
                    shared_meter=bool(entry.get("shared_meter", False)),
                    old_final_wh=raw_handover.get("old_final_wh"),
                    new_initial_wh=raw_handover.get("new_initial_wh"),
                    old_transaction_id=(
                        str(raw_handover["old_transaction_id"])
                        if raw_handover.get("old_transaction_id") is not None
                        else None
                    ),
                    new_transaction_id=(
                        str(raw_handover["new_transaction_id"])
                        if raw_handover.get("new_transaction_id") is not None
                        else None
                    ),
                )
                start = raw_handover.get("offline_from")
                end = raw_handover.get("offline_until")
                if start and end:
                    windows.append((int(entry["connector_id"]),
                                    parse_timestamp(start),
                                    parse_timestamp(end)))
            meters[int(entry["connector_id"])] = MeterInfo(
                connector_id=int(entry["connector_id"]),
                old_meter_serial=str(entry["old_meter_serial"]),
                new_meter_serial=str(entry["new_meter_serial"]),
                shared_meter=bool(entry.get("shared_meter", False)),
                handover=handover,
            )

        transactions: Dict[str, str] = {}
        connector_sessions: Dict[int, str] = {}
        for session in data.get("sessions", []):
            session_id = str(session["session_id"])
            connector_sessions[int(session["connector_id"])] = session_id
            for transaction_id in session.get("transaction_ids", []):
                transactions[str(transaction_id)] = session_id

        return cls(
            station_id=str(data["station_id"]),
            meters=meters,
            transactions=transactions,
            connector_sessions=connector_sessions,
            handover_windows=windows,
        )

    def connector_for_transaction(
            self, transaction_id: str) -> Optional[int]:
        """Resolve connector for frames without connectorId (1.6 Stop)."""
        session_id = self.transactions.get(str(transaction_id))
        if session_id is None:
            return None
        for connector_id, mapped_session in self.connector_sessions.items():
            if mapped_session == session_id:
                return connector_id
        return None


@dataclass
class GroupCap:
    """Station-wide energy upper bound for an offline window.

    The cap covers the whole group at once. Per-vehicle maxima must never be
    summed to reconstruct it.
    """

    window_start: datetime
    window_end: datetime
    energy_cap_wh: float
    note: str = ""

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "GroupCap":
        window = data["window"]
        return cls(
            window_start=parse_timestamp(window["start"]),
            window_end=parse_timestamp(window["end"]),
            energy_cap_wh=float(data["energy_cap_wh"]),
            note=str(data.get("note", "")),
        )


@dataclass
class LedgerEntry:
    timestamp: str
    source: str
    frame_id: str
    meter_serial: str
    register_wh: Optional[float]
    delta_wh: Optional[float]
    note: str
    window_start: Optional[str] = None


@dataclass
class PhaseCheck:
    timestamp: str
    total_wh: Optional[float]
    phase_sum_wh: Optional[float]
    phases: List[str]
    status: str
    detail: str


@dataclass
class SessionReport:
    session_id: str
    connector_id: int
    ledger: List[LedgerEntry] = field(default_factory=list)
    phase_checks: List[PhaseCheck] = field(default_factory=list)
    billed_energy_wh: float = 0.0
    gap_min_wh: float = 0.0
    gap_max_wh: Optional[float] = None
    warnings: List[str] = field(default_factory=list)


@dataclass
class MinuteBucket:
    minute_start: str
    window_start: str
    window_end: str
    delta_wh: float
    sources: List[str]


@dataclass
class StationReport:
    station_id: str
    sessions: List[SessionReport]
    minute_summary: List[MinuteBucket]
    known_energy_wh: float
    station_min_wh: float
    station_max_wh: Optional[float]
    group_caps: List[Dict[str, Any]]
    duplicates_dropped: int
    instantaneous_dropped: int
    reading_counts: Dict[str, int]
    warnings: List[str]

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

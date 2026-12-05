"""Core data structures for the GSB1109-PERSONAL-62762 serial reconstruction.

The package is deliberately stdlib-only so the reconstruction example can be
replayed with any Python 3.10+ interpreter.  It models the parts of PySerial's
POSIX path that the case hinges on:

* ``Serial.write`` return counts are bytes handed to the kernel output queue
  (``os.write``), not bytes that have crossed the physical wire and not bytes
  acknowledged by the peer.  See ``serial/serialposix.py:616``.
* ``out_waiting`` is ``TIOCOUTQ`` (``serial/serialposix.py:799``).
* ``reset_output_buffer`` is ``tcflush(TCOFLUSH)`` and
  ``reset_input_buffer`` is ``tcflush(TCIFLUSH)``
  (``serial/serialposix.py:723``).
* ``set_output_flow_control`` maps to ``tcflow(TCOOFF/TCOON)``
  (``serial/serialposix.py:828``) -- the *local* pause/resume control call.
* With ``xonxoff=True`` the termios flags ``IXON|IXOFF`` are set
  (``serial/serialposix.py:487``); received XOFF (0x13) suspends output in the
  line discipline and XON (0x11) resumes it, and the control bytes are consumed
  rather than delivered as data.  With ``xonxoff=False`` the flags are cleared
  and the same bytes are ordinary data.
* A property change while the port is open calls ``_reconfigure_port`` which
  applies with ``tcsetattr(..., TCSANOW)`` (``serial/serialposix.py:520``);
  ``TCSANOW`` does not flush the queues.

Time is measured in abstract *byte slots*: at 9600 8N1 one byte takes
10 bits / 9600 s ~= 1.0417 ms.  The slot clock is sufficient for ordering and
round attribution; the real archive's wall timestamps are preserved alongside
the slot coordinate when available.
"""

from __future__ import annotations

import dataclasses
import json
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any


XON = 0x11
XOFF = 0x13

# Pause reasons are tracked as a *set of independent latches*.  Output is
# suspended while the set is non-empty.  A local TCOON clears only the local
# latch; a peer XON clears only the peer-XOFF latch.  This is the model that
# makes the "resume called while the peer still asks for pause" race explicit.
PAUSE_LOCAL_TCOOFF = "local_tcooff"
PAUSE_PEER_XOFF = "peer_xoff_ixon"


class Direction(str, Enum):
    H2D = "H2D"   # collection host -> weighing device (outbound / 出仓)
    D2H = "D2H"   # weighing device -> collection host (inbound)

    @property
    def label(self) -> str:
        return "host→device" if self is Direction.H2D else "device→host"


class EvidenceStatus(str, Enum):
    """How strongly a fragment's fate is evidenced by the archive."""

    WIRE_OBSERVED = "wire_observed"      # bytes seen on the wire capture
    QUEUED_PENDING = "queued_pending"    # accepted by write, still in a buffer
    BUFFER_SUNK = "buffer_sunk"         # discarded by a registered clear rule
    CONTROL_CONSUMED = "control_consumed"  # XON/XOFF eaten by the line disc.
    UNKNOWN = "unknown"                  # record resolution cannot decide
    EXPLICIT_ACK = "explicit_ack"        # peer reply frame captured


@dataclass(frozen=True)
class Settings:
    """PySerial port settings, mirroring ``SerialBase`` constructor params."""

    port: str = "sim://ws720"
    baudrate: int = 9600
    bytesize: int = 8
    parity: str = "N"
    stopbits: int = 1
    timeout: float | None = 1.0
    write_timeout: float | None = None
    xonxoff: bool = True
    rtscts: bool = False
    dsrdtr: bool = False

    def termios_summary(self) -> dict[str, Any]:
        return {
            "baudrate": self.baudrate,
            "bytesize": self.bytesize,
            "parity": self.parity,
            "stopbits": self.stopbits,
            "xonxoff": self.xonxoff,
            "rtscts": self.rtscts,
        }

    def with_changes(self, changes: dict[str, Any]) -> "Settings":
        return dataclasses.replace(self, **changes)


@dataclass
class SettingsReceipt:
    """The PySerial modification receipt kept in the archive."""

    receipt_id: str
    tick: int
    call: str
    before: dict[str, Any]
    after: dict[str, Any]
    tcsetattr: str = "TCSANOW"
    queues_flushed: bool = False
    result: str = "ok"
    wall_ts: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)


@dataclass
class SampleWindow:
    """An explicit sampling start/end point pair (one 采样轮)."""

    window_id: str
    start_tick: int
    end_tick: int
    label: str
    role: str = "round"  # "round" | "gap" | "marker"

    def contains(self, tick: int) -> bool:
        return self.start_tick <= tick < self.end_tick


@dataclass
class Fragment:
    """An original write chunk / original record piece (一个原片).

    The collection program logged one ``write`` return per fragment.  The
    payload is the exact byte string submitted; the simulator tags every byte
    so a fragment split across a round boundary or a pause/settings gap keeps
    its identity.
    """

    fragment_id: str
    direction: Direction
    payload: bytes
    written_tick: int
    write_returned: int | None = None
    kind: str = "data"  # "command" | "reading" | "control_batch" | "poll"

    @property
    def length(self) -> int:
        return len(self.payload)

    def to_dict(self) -> dict[str, Any]:
        return {
            "fragment_id": self.fragment_id,
            "direction": self.direction.value,
            "payload_hex": self.payload.hex(),
            "payload_ascii": self.payload.decode("latin-1", errors="replace"),
            "written_tick": self.written_tick,
            "write_returned": self.write_returned,
            "kind": self.kind,
        }


@dataclass
class WireByte:
    """One byte observed crossing the physical line (the disk serial record)."""

    tick: int
    direction: Direction
    value: int
    fragment_id: str | None
    byte_index: int | None
    is_control: bool = False
    lds_consumed: bool = False  # XON/XOFF swallowed by termios when xonxoff on
    round_id: str | None = None

    def to_record(self) -> dict[str, Any]:
        return {
            "tick": self.tick,
            "dir": self.direction.value,
            "hex": f"{self.value:02X}",
            "ascii": chr(self.value) if 32 <= self.value < 127 else ".",
            "fragment": self.fragment_id,
            "byte_index": self.byte_index,
            "control": self.is_control,
            "lds_consumed": self.lds_consumed,
            "round": self.round_id,
        }


@dataclass
class ControlEvent:
    """A control call / flow-control event (not a plain wire byte)."""

    tick: int
    kind: str  # tcooff | tcoon | dev_xoff | dev_xon | tcflush_out | tcflush_in
    actor: str  # "host_program" | "peer_device" | "line_discipline"
    detail: str
    round_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)


@dataclass
class ByteTag:
    """Per-byte lifecycle state inside the simulator."""

    fragment_id: str
    byte_index: int
    value: int
    direction: Direction
    enqueue_tick: int
    wire_tick: int | None = None
    arrived_peer_tick: int | None = None
    round_id: str | None = None
    cleared_by: str | None = None
    consumed_tick: int | None = None
    consumed_by: str | None = None
    note: str | None = None

    def fate(self) -> str:
        if self.cleared_by is not None:
            return EvidenceStatus.BUFFER_SUNK.value
        if self.wire_tick is not None:
            return EvidenceStatus.WIRE_OBSERVED.value
        return EvidenceStatus.QUEUED_PENDING.value


@dataclass
class Archive:
    """The retained evidence package for one question."""

    case_id: str
    title: str
    registry_id: str
    settings_original: Settings
    windows: list[SampleWindow]
    fragments: list[Fragment]
    receipts: list[SettingsReceipt] = field(default_factory=list)
    control_events: list[ControlEvent] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def window_at(self, tick: int) -> SampleWindow | None:
        for window in self.windows:
            if window.contains(tick):
                return window
        return None

    def fragment(self, fragment_id: str) -> Fragment:
        for fragment in self.fragments:
            if fragment.fragment_id == fragment_id:
                return fragment
        raise KeyError(fragment_id)

    def to_json(self, path: str) -> None:
        payload = {
            "case_id": self.case_id,
            "title": self.title,
            "registry_id": self.registry_id,
            "settings_original": dataclasses.asdict(self.settings_original),
            "sample_windows": [dataclasses.asdict(w) for w in self.windows],
            "fragments": [f.to_dict() for f in self.fragments],
            "receipts": [r.to_dict() for r in self.receipts],
            "control_events": [e.to_dict() for e in self.control_events],
            "notes": self.notes,
        }
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)

    @classmethod
    def from_json(cls, path: str) -> "Archive":
        """Load an archive in the schema written by :meth:`to_json`.

        Fragment payloads are stored as hex (``payload_hex``) or ASCII
        (``payload_ascii``); the loader accepts both.  This is the extension
        point for re-running the reconciliation against the original case
        package records rather than the registered worked example.
        """
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        settings = Settings(**data["settings_original"])
        windows = [SampleWindow(**w) for w in data.get("sample_windows", [])]
        fragments = []
        for raw in data.get("fragments", []):
            if raw.get("payload_hex"):
                payload = bytes.fromhex(raw["payload_hex"])
            else:
                payload = raw.get("payload_ascii", "").encode("latin-1")
            fragments.append(Fragment(
                fragment_id=raw["fragment_id"],
                direction=Direction(raw["direction"]),
                payload=payload,
                written_tick=raw["written_tick"],
                write_returned=raw.get("write_returned"),
                kind=raw.get("kind", "data"),
            ))
        receipts = [SettingsReceipt(**r) for r in data.get("receipts", [])]
        controls = [ControlEvent(**e) for e in data.get("control_events", [])]
        return cls(
            case_id=data["case_id"], title=data.get("title", ""),
            registry_id=data.get("registry_id", "WS-720"),
            settings_original=settings, windows=windows, fragments=fragments,
            receipts=receipts, control_events=controls, notes=data.get("notes", []),
        )

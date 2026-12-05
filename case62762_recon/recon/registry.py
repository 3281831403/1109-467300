"""Registered device profiles and their buffer-clearing rules.

The case brief says the reconstruction must follow the *already registered*
device buffer-clear rules ("按已经登记的设备清缓规则").  In this worked
example the registry is shipped as ``device_registry.json`` so the rule table
is data rather than hard-coded behaviour; the enumerator loads it and applies
every rule whose trigger fires in a candidate ordering.

Rules model the two real layers that can discard buffered bytes:

* the PySerial/termios host layer (``tcflush(TCOFLUSH/TCIFLUSH)``);
* the weighing terminal firmware (its RX FIFO is reset when it applies a new
  link configuration -- an old-device behaviour that leaves no host-visible
  wire trace beyond the bytes already on the line).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class ClearRule:
    rule_id: str
    actor: str                 # "host_termios" | "peer_device"
    trigger: str               # symbolic trigger name
    target: str                # "host_tx" | "host_rx" | "dev_rx" | "dev_tx"
    effect: str                # human readable effect
    discards: str              # which queue is emptied
    leaves_wire_trace: bool    # does the clear itself appear on the wire?

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "ClearRule":
        return cls(
            rule_id=raw["rule_id"],
            actor=raw["actor"],
            trigger=raw["trigger"],
            target=raw["target"],
            effect=raw["effect"],
            discards=raw["discards"],
            leaves_wire_trace=bool(raw.get("leaves_wire_trace", False)),
        )


@dataclass
class DeviceRegistry:
    registry_id: str
    device_name: str
    protocol: str
    xon: int
    xoff: int
    rules: list[ClearRule] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def rules_for(self, trigger: str) -> list[ClearRule]:
        return [rule for rule in self.rules if rule.trigger == trigger]

    @classmethod
    def load(cls, path: str | Path, registry_id: str | None = None) -> "DeviceRegistry":
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        profiles = data["devices"]
        if registry_id is None:
            registry_id = data.get("default_device")
        raw = profiles[registry_id]
        return cls(
            registry_id=registry_id,
            device_name=raw["device_name"],
            protocol=raw["protocol"],
            xon=int(raw.get("xon", "0x11"), 16) if isinstance(raw.get("xon"), str) else raw.get("xon", 0x11),
            xoff=int(raw.get("xoff", "0x13"), 16) if isinstance(raw.get("xoff"), str) else raw.get("xoff", 0x13),
            rules=[ClearRule.from_dict(rule) for rule in raw["buffer_clear_rules"]],
            notes=raw.get("notes", []),
        )

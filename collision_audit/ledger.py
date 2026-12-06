"""因缺录待复核的连续性证据台账。

题目要求**保留一条**因缺录待复核的连续性证据：缺口把前段与后段
连成“可能已达门槛”的假设时，不开成确认告警，而是登记一条
``pending_review`` 证据；后续补来明确高阻记录后，该证据核销为
``cleared_supplemented_highz``，且不再出现在“可能告警”清单中。

台账是 append-history 的 JSON：同一段缺口重复核查不会产生第二条
待复核证据（按 ``segment_id + gap`` 幂等）。
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

from .engine import GapCandidate

STATUS_PENDING = "pending_review"
STATUS_CLEARED_HIGHZ = "cleared_supplemented_highz"
STATUS_CONFIRMED = "confirmed_alarm"


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


class ContinuityLedger:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.records: List[dict] = []
        if self.path.exists():
            data = json.loads(self.path.read_text(encoding="utf-8"))
            self.records = data.get("records", [])

    def _key(self, segment_id: str, gap_start: int, gap_end: int) -> str:
        return f"{segment_id}|{gap_start}-{gap_end}"

    def open_pending(
        self,
        candidate: GapCandidate,
        segment_id: str,
        run_label: str,
        evidence_id: str = "PE-001",
        basis_extra: Optional[dict] = None,
    ) -> dict:
        """登记（或取回）一条缺录待复核证据。"""
        key = self._key(segment_id, candidate.gap.start, candidate.gap.end)
        for record in self.records:
            if record["ledger_key"] == key:
                return record
        record = {
            "evidence_id": evidence_id,
            "ledger_key": key,
            "segment_id": segment_id,
            "meter_id": candidate.meter_id,
            "bus_id": candidate.bus_id,
            "gap": candidate.gap.to_dict(),
            "status": STATUS_PENDING,
            "opened_at": _now(),
            "opened_by_run": run_label,
            "basis": {
                "proven_prefix": str(candidate.prefix_run) if candidate.prefix_run else None,
                "proven_suffix": str(candidate.suffix_run) if candidate.suffix_run else None,
                "prefix_length_ticks": candidate.prefix_length,
                "suffix_length_ticks": candidate.suffix_length,
                "threshold_ticks": candidate.threshold,
                "earliest_possible_first_report": candidate.earliest_possible_alarm,
                "possible_first_report_range": candidate.possible_first_report_range,
                "condition": candidate.condition,
                **(basis_extra or {}),
            },
            "history": [
                {
                    "event": "opened_due_to_missing_recording",
                    "at": _now(),
                    "run": run_label,
                    "detail": "缺口无法证实连续或恢复；按规则单列可能首报，保留待复核证据",
                }
            ],
            "resolution": None,
        }
        self.records.append(record)
        self.save()
        return record

    def resolve_supplemented_highz(
        self,
        evidence_id: str,
        run_label: str,
        detail: str,
        resolved_timeline: Optional[dict] = None,
    ) -> dict:
        for record in self.records:
            if record["evidence_id"] == evidence_id:
                record["status"] = STATUS_CLEARED_HIGHZ
                record["resolved_at"] = _now()
                record["resolution"] = {
                    "kind": "supplemented_explicit_highz",
                    "at": _now(),
                    "run": run_label,
                    "detail": detail,
                    "resolved_timeline": resolved_timeline,
                    "effect": "缺口拍被补片证明为明确高阻、碰撞解除；桥接假设不成立，不再作为可能告警",
                }
                record["history"].append(
                    {
                        "event": "cleared_after_supplement_highz",
                        "at": _now(),
                        "run": run_label,
                        "detail": detail,
                    }
                )
                self.save()
                return record
        raise KeyError(f"台账中找不到证据 {evidence_id}")

    def pending_records(self) -> List[dict]:
        return [r for r in self.records if r["status"] == STATUS_PENDING]

    def possible_alarms(self) -> List[dict]:
        """当前仍应作为“可能告警”列出的证据（仅待复核者）。"""
        return [
            {
                "evidence_id": r["evidence_id"],
                "segment_id": r["segment_id"],
                "meter_id": r["meter_id"],
                "bus_id": r["bus_id"],
                "gap": r["gap"],
                "possible_first_report_range": r["basis"].get(
                    "possible_first_report_range"
                ),
                "earliest_possible_first_report": r["basis"].get(
                    "earliest_possible_first_report"
                ),
            }
            for r in self.pending_records()
        ]

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "schema": "collision-continuity-ledger/v1",
            "updated_at": _now(),
            "record_count": len(self.records),
            "pending_count": len(self.pending_records()),
            "records": self.records,
        }
        self.path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )

    def to_dict(self) -> dict:
        return {
            "schema": "collision-continuity-ledger/v1",
            "record_count": len(self.records),
            "pending_count": len(self.pending_records()),
            "possible_alarms": self.possible_alarms(),
            "records": self.records,
        }

"""台架回执核对：把签认状态落到“波形 + 封存段实际工单版本”。

回执只写表计对某稳定段的碰撞结论（如 ``{"S": "no_collision",
"T": "collision"}``）。核查时：

1. 按回执所属封存段绑定的**唯一**工单版本，从 VCD 重算 S/T 状态；
2. 再把同一稳定波形分别套到候选版本上，求出每张回执**唯一需要**
   的工单版本——题面两张回执分别要求 WO-V1 / WO-V2；
3. 一个封存段只装一版；两张要求不同版本的回执不能在同一封存段
   同装同签，否则记为封存完整性冲突并拒绝。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

from .engine import STATE_COLLISION, evaluate_paths
from .manifest import RecordingManifest, SealSpec
from .waveform import WaveformBundle
from .wiring import WorkOrderBook

COLLISION_CLAIM = "collision"
NO_COLLISION_CLAIM = "no_collision"


@dataclass
class Receipt:
    receipt_id: str
    segment_id: str
    claims: Dict[str, str]
    signed_at: Optional[int] = None
    signer: str = ""
    note: str = ""

    @classmethod
    def from_dict(cls, data: dict) -> "Receipt":
        return cls(
            receipt_id=data["receipt_id"],
            segment_id=data.get("segment_id", ""),
            claims=dict(data.get("claims", {})),
            signed_at=data.get("signed_at_tick"),
            signer=data.get("signer", ""),
            note=data.get("note", ""),
        )


class ReceiptBook:
    def __init__(self, receipts: Dict[str, Receipt], source_path: Optional[Path] = None):
        self.receipts = receipts
        self.source_path = source_path

    @classmethod
    def load(cls, path: str | Path) -> "ReceiptBook":
        path = Path(path)
        data = json.loads(path.read_text(encoding="utf-8"))
        return cls(
            {r["receipt_id"]: Receipt.from_dict(r) for r in data["receipts"]},
            source_path=path,
        )

    def get(self, receipt_id: str) -> Receipt:
        return self.receipts[receipt_id]


@dataclass
class MeterStateVerdict:
    meter_id: str
    actual: str  # collision / no_collision
    path_values: List[dict]

    def to_dict(self) -> dict:
        return {
            "meter_id": self.meter_id,
            "actual": self.actual,
            "path_values": self.path_values,
        }


@dataclass
class ReceiptVerdict:
    receipt: Receipt
    seal_id: Optional[str]
    seal_version: Optional[str]
    evaluated_tick: int
    actual_by_version: Dict[str, Dict[str, MeterStateVerdict]]
    match_under_seal_version: Optional[bool]
    required_version: Optional[str]
    required_versions: List[str]
    findings: List[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "receipt_id": self.receipt.receipt_id,
            "segment_id": self.receipt.segment_id,
            "claims": self.receipt.claims,
            "signed_at_tick": self.receipt.signed_at,
            "seal_id": self.seal_id,
            "seal_wiring_version": self.seal_version,
            "evaluated_tick": self.evaluated_tick,
            "actual_by_version": {
                ver: {mid: v.to_dict() for mid, v in meters.items()}
                for ver, meters in self.actual_by_version.items()
            },
            "matches_under_seal_version": self.match_under_seal_version,
            "required_wiring_version": self.required_version,
            "required_versions": self.required_versions,
            "findings": self.findings,
        }


@dataclass
class CombinedSealRejection:
    seal_id: str
    segment_id: str
    attempted_versions: List[str]
    receipt_ids: List[str]
    reason_code: str
    reason: str
    version_satisfaction: Dict[str, Dict[str, bool]]

    def to_dict(self) -> dict:
        return {
            "seal_id": self.seal_id,
            "segment_id": self.segment_id,
            "attempted_wiring_versions": self.attempted_versions,
            "receipt_ids": self.receipt_ids,
            "reason_code": self.reason_code,
            "reason": self.reason,
            "version_satisfaction": self.version_satisfaction,
            "verdict": "rejected: 一个封存段只能装一版工单，两份回执要求不同版本，不能同装同签",
        }


def _claim_matches(claim: str, actual_state: str) -> bool:
    actual_claim = COLLISION_CLAIM if actual_state == STATE_COLLISION else NO_COLLISION_CLAIM
    return claim == actual_claim


def evaluate_stable_segment(
    manifest: RecordingManifest,
    orders: WorkOrderBook,
    segment_id: str,
    version_id: str,
    tick: Optional[int] = None,
) -> Dict[str, MeterStateVerdict]:
    """在稳定段的指定 tick（默认窗口内取一个稳定样本）重算各表状态。"""
    segment = manifest.segment(segment_id)
    bundle = WaveformBundle(manifest.resolve_vcd(segment.vcd))
    if tick is None:
        tick = segment.window.start + min(10, segment.window.length // 2)
    version = orders.version(version_id)
    results: Dict[str, MeterStateVerdict] = {}
    for meter_id, meter in version.meters.items():
        state, _reason, evals = evaluate_paths(meter, bundle, tick)
        results[meter_id] = MeterStateVerdict(
            meter_id=meter_id,
            actual=COLLISION_CLAIM if state == STATE_COLLISION else NO_COLLISION_CLAIM,
            path_values=[e.to_dict() for e in evals],
        )
    return results


def verify_receipts(
    manifest: RecordingManifest,
    orders: WorkOrderBook,
    receipts: ReceiptBook,
    attribution_versions: Optional[List[str]] = None,
    stable_tick: int = 10,
) -> Dict[str, object]:
    """核对全部回执与封存，并识别同装冲突。"""
    if attribution_versions is None:
        attribution_versions = [v for v in orders.versions if v.startswith("WO-V")]

    # 每个稳定段波形只加载一次
    bundles: Dict[str, WaveformBundle] = {}

    def bundle_for(segment_id: str) -> WaveformBundle:
        if segment_id not in bundles:
            seg = manifest.segment(segment_id)
            bundles[segment_id] = WaveformBundle(manifest.resolve_vcd(seg.vcd))
        return bundles[segment_id]

    seals_by_receipt: Dict[str, List[SealSpec]] = {}
    for seal in manifest.seals.values():
        for rid in seal.receipt_ids:
            seals_by_receipt.setdefault(rid, []).append(seal)

    def primary_seal_for(receipt_id: str) -> Optional[SealSpec]:
        """回执的正式归档封存：优先取单一版本封存；冲突同装仅作反例。"""
        seals = seals_by_receipt.get(receipt_id, [])
        valid = [s for s in seals if not s.has_version_conflict]
        return valid[0] if valid else (seals[0] if seals else None)

    verdicts: List[ReceiptVerdict] = []
    for receipt in receipts.receipts.values():
        seg_id = receipt.segment_id
        segment = manifest.segment(seg_id)
        bundle = bundle_for(seg_id)
        actual_by_version: Dict[str, Dict[str, MeterStateVerdict]] = {}
        matches_by_version: Dict[str, bool] = {}
        for version_id in attribution_versions:
            version = orders.version(version_id)
            meter_results: Dict[str, MeterStateVerdict] = {}
            all_match = True
            for meter_id, claim in receipt.claims.items():
                meter = version.meter(meter_id)
                state, _reason, evals = evaluate_paths(meter, bundle, stable_tick)
                verdict = MeterStateVerdict(
                    meter_id=meter_id,
                    actual=COLLISION_CLAIM if state == STATE_COLLISION else NO_COLLISION_CLAIM,
                    path_values=[e.to_dict() for e in evals],
                )
                meter_results[meter_id] = verdict
                if not _claim_matches(claim, state):
                    all_match = False
            actual_by_version[version_id] = meter_results
            matches_by_version[version_id] = all_match

        required = [v for v, ok in matches_by_version.items() if ok]
        seal = primary_seal_for(receipt.receipt_id)
        seal_version = seal.wiring_version if seal is not None else None
        match_under_seal = (
            matches_by_version.get(seal_version) if seal_version else None
        )
        findings: List[str] = []
        if len(required) == 1:
            findings.append(f"回执 {receipt.receipt_id} 的签认在同一稳定波形下唯一匹配工单版本 {required[0]}")
        elif len(required) == 0:
            findings.append(f"回执 {receipt.receipt_id} 在任何候选版本下都与波形不符")
        else:
            findings.append(f"回执 {receipt.receipt_id} 匹配多个版本: {required}")
        if seal is not None and seal.has_version_conflict:
            findings.append(f"所属封存 {seal.seal_id} 同装多个工单版本，封存无效")
        elif seal_version and match_under_seal is False:
            findings.append(
                f"回执与封存 {seal.seal_id} 绑定版本 {seal_version} 的重算结果不一致"
            )
        elif seal_version and match_under_seal is True:
            findings.append(
                f"回执与封存 {seal.seal_id} 绑定版本 {seal_version}、原波形三方一致，可签"
            )
        verdicts.append(
            ReceiptVerdict(
                receipt=receipt,
                seal_id=seal.seal_id if seal else None,
                seal_version=seal_version,
                evaluated_tick=stable_tick,
                actual_by_version=actual_by_version,
                match_under_seal_version=match_under_seal,
                required_version=required[0] if len(required) == 1 else None,
                required_versions=required,
                findings=findings,
            )
        )

    rejections: List[CombinedSealRejection] = []
    for seal in manifest.seals.values():
        if not seal.has_version_conflict:
            continue
        versions_tried = list(seal.wiring_versions) or (
            [seal.wiring_version] if seal.wiring_version else []
        )
        satisfaction: Dict[str, Dict[str, bool]] = {}
        for rid in seal.receipt_ids:
            receipt = receipts.get(rid)
            seg_id = receipt.segment_id
            bundle = bundle_for(seg_id)
            sat: Dict[str, bool] = {}
            for version_id in versions_tried:
                version = orders.version(version_id)
                ok = True
                for meter_id, claim in receipt.claims.items():
                    meter = version.meter(meter_id)
                    state, _r, _e = evaluate_paths(meter, bundle, stable_tick)
                    if not _claim_matches(claim, state):
                        ok = False
                sat[version_id] = ok
            satisfaction[rid] = sat
        rejections.append(
            CombinedSealRejection(
                seal_id=seal.seal_id,
                segment_id=seal.segment_id,
                attempted_versions=versions_tried,
                receipt_ids=list(seal.receipt_ids),
                reason_code="ONE_WORK_ORDER_VERSION_PER_SEAL",
                reason=(
                    "封存段只能装一版接线工单；该封存尝试同时装入 "
                    f"{versions_tried}，且两张回执分别要求不同版本，"
                    "不存在能同时满足两份签认的单一版本"
                ),
                version_satisfaction=satisfaction,
            )
        )

    return {
        "verdicts": verdicts,
        "rejections": rejections,
        "stable_tick": stable_tick,
    }

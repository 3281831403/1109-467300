"""完整验收规则集 —— 直接调用工作区真实的 datatest 校验实现。

目标告警链路：
    DataTestCase.assertValidUnique / datatest.validate.unique
        -> requirements.RequiredUnique.check_group
        -> 对第二次及以后出现的元素逐个产出 differences.Extra(element)
        -> validation.ValidationError("elements should be unique (N difference): [...]")

上一版“为缩小文件删掉的校验要求”正是这条 unique 规则；删掉或收窄后，
正常验收入口不再产出目标告警（见 cases.case_rule_not_narrowed 的对照实验）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Sequence

import datatest
from datatest import ValidationError
from datatest.differences import Extra

from . import paths
from .material import Record, load_records, attachment_sharing_index


TARGET_ALERT_TOKEN = "Extra('attachments/shared-evidence.txt')"
TARGET_DESCRIPTION = "elements should be unique"


@dataclass
class AlertReport:
    requirement: str
    subject: str
    alert_count: int
    alerts: List[Dict[str, Any]] = field(default_factory=list)
    error_message: str = ""
    reproduced: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "requirement": self.requirement,
            "subject": self.subject,
            "alert_count": self.alert_count,
            "alerts": self.alerts,
            "error_message": self.error_message,
            "reproduced": self.reproduced,
        }


def evaluate_unique(values: Sequence[Any], *, requirement: str, subject: str) -> AlertReport:
    """用真实 datatest.validate.unique 跑一次唯一性校验并结构化捕获告警。"""
    report = AlertReport(requirement=requirement, subject=subject, alert_count=0)
    try:
        datatest.validate.unique(list(values))
    except ValidationError as err:
        report.error_message = str(err)
        diffs = list(err.differences)
        for diff in diffs:
            item = {
                "difference_class": type(diff).__name__,
                "repr": repr(diff),
                "args": [repr(a) for a in diff.args],
            }
            if isinstance(diff, Extra):
                item["extra_value"] = diff.args[0]
            report.alerts.append(item)
        report.alert_count = len(diffs)
        report.reproduced = report.alert_count >= 1
    return report


def canonical_evaluation(records: List[Record] | None = None) -> Dict[str, Any]:
    """对 canonical 两条真实记录执行完整验收规则，返回目标告警核对结果。"""
    records = records or load_records()
    sharing = attachment_sharing_index(records)

    # 完整规则（不可缩小项）：对附件引用列做唯一性校验。
    attachment_refs = [r.attachment_ref for r in records]
    alert = evaluate_unique(
        attachment_refs,
        requirement="validate.unique(attachment_ref)",
        subject="records.csv:attachment_ref",
    )

    # 等价解释 B：以内容 SHA-256 为唯一性主体（同一物理附件的另一令牌）。
    content_keys = [sharing[ref]["sha256"] for ref in attachment_refs]
    alert_by_hash = evaluate_unique(
        content_keys,
        requirement="validate.unique(attachment_sha256)",
        subject="records.csv:attachment_sha256",
    )

    target = alert.alerts[0] if alert.alerts else {}
    target_token_ok = target.get("repr") == TARGET_ALERT_TOKEN
    exactly_one = alert.alert_count == 1
    hash_alert_one = alert_by_hash.alert_count == 1

    return {
        "records": [r.to_dict() for r in records],
        "attachment_sharing": sharing,
        "attachment_ref_alert": alert.to_dict(),
        "attachment_hash_alert": alert_by_hash.to_dict(),
        "invariants": {
            "at_least_two_real_records": len(records) >= 2,
            "at_least_one_shared_attachment": len(sharing) >= 1
            and any(e["reference_count"] >= 2 for e in sharing.values()),
            "shared_attachment_is_single_physical_file": all(
                e["single_physical_file"] for e in sharing.values()
            ),
            "declared_hashes_match": all(e["declared_sha256_match"] for e in sharing.values()),
            "target_alert_exactly_once": exactly_one,
            "target_alert_identity_matches": target_token_ok,
            "equivalent_hash_interpretation_also_one": hash_alert_one,
        },
        "target_token": TARGET_ALERT_TOKEN,
    }


def narrowed_evaluation_by_record_id(records: List[Record]) -> AlertReport:
    """收窄后的规则：只对 record_id 做唯一性（永远唯一，看不到附件复用）。"""
    return evaluate_unique(
        [r.record_id for r in records],
        requirement="validate.unique(record_id)  # narrowed scope",
        subject="records.csv:record_id",
    )

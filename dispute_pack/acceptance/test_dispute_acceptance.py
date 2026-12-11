# -*- coding: utf-8 -*-
"""Datatest 争议包 · 正常验收入口的目标告警特征化验收（绿色回归）。

本模块是任务要求的“正常验收入口”：继承 datatest.DataTestCase，
通过 ``self.assertValidUnique`` 走与正式验收完全相同的校验链路
（``datatest.validate.unique`` -> ``RequiredUnique`` -> ``Extra``），
并精确断言争议目标告警“恰好出现一次、身份为共享附件 Extra 令牌”。

运行方式（任选其一，均在仓库根目录）：
    python3 -m unittest dispute_pack.acceptance.test_dispute_acceptance -v
    python3 -m pytest dispute_pack/acceptance/test_dispute_acceptance.py -v
    python3 -m datatest dispute_pack/acceptance/test_dispute_acceptance.py
"""

from __future__ import annotations

import unittest

from datatest import DataTestCase, ValidationError
from datatest.differences import Extra

from dispute_pack.dp.material import load_records
from dispute_pack.dp.rules import TARGET_ALERT_TOKEN


class DisputeTargetAlertAcceptance(DataTestCase):
    """两条真实记录 + 一项共享附件 => 目标重复告警唯一出现。"""

    def test_minimum_material_is_two_records_and_one_shared_attachment(self):
        records = load_records()
        self.assertGreaterEqual(len(records), 2)
        self.assertEqual(
            [r.record_id for r in records][:2],
            ["REC-DT-0001", "REC-DT-0002"],
        )
        # 两条记录引用同一个共享附件。
        self.assertEqual(records[0].attachment_ref, records[1].attachment_ref)
        self.assertEqual(records[0].attachment_ref, "attachments/shared-evidence.txt")
        # 源行锚点（含表头）。
        self.assertEqual([r.source_line for r in records], [2, 3])

    def test_target_duplicate_alert_appears_exactly_once(self):
        records = load_records()
        attachment_refs = [r.attachment_ref for r in records]

        # 走真实 datatest 验收规则；期望它抛出唯一的重复差异。
        with self.assertRaises(ValidationError) as ctx:
            self.assertValidUnique(attachment_refs)

        differences = list(ctx.exception.differences)
        self.assertEqual(len(differences), 1,
                         msg=f"目标告警必须唯一，实际 {len(differences)} 条: {differences!r}")
        only = differences[0]
        self.assertIsInstance(only, Extra)
        self.assertEqual(repr(only), TARGET_ALERT_TOKEN)
        self.assertEqual(only.args[0], "attachments/shared-evidence.txt")
        self.assertIn("elements should be unique", str(ctx.exception))

    def test_content_hash_interpretation_is_equivalent_and_also_unique(self):
        """授权单允许的等价解释：以内容 SHA-256 为身份令牌，计数仍为 1。"""
        records = load_records()
        hashes = [r.attachment_sha256 for r in records]
        self.assertEqual(hashes[0], hashes[1])  # 同一物理附件

        with self.assertRaises(ValidationError) as ctx:
            self.assertValidUnique(hashes)
        differences = list(ctx.exception.differences)
        self.assertEqual(len(differences), 1)
        self.assertIsInstance(differences[0], Extra)
        self.assertEqual(differences[0].args[0], hashes[0])


if __name__ == "__main__":
    unittest.main(verbosity=2)

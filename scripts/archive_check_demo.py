#!/usr/bin/env python3
"""Runnable end-to-end walkthrough of the GSB1109-PERSONAL-59411 scenarios.

Runs the receiver-side archive completeness checker over the committed
fixtures in ``tests/data/archive_check/`` and asserts every transition from
the task statement:

阶段一  初始手工记录：r1 complete/类型未交，r2 batch/状态空 -> 最小附件只待输入，
        合表两列都出现也不能确认必交；
阶段二  补 r1 TYPE=batch -> r1 确认需要，证据为实际原行；
阶段三  rev2 只更正 r2 状态 -> r1 确认状态不动，r2 也满足；
阶段四  r1 TYPE 改显式 null -> batch 相等必假，is_null 规则匹配，下游重算；
阶段五  另一访视复用重复号与条件 OID -> 各自独立结论；
阶段六  环目录 -> 只拒绝环与下游，独立附件可核证；
阶段七  未受支持表达式 -> 明确拒绝，任意字符串不执行。

Run from the repository root:

    PYTHONPATH=. .venv/bin/python scripts/archive_check_demo.py
"""

from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from odmlib.archive_check import (  # noqa: E402
    ArchiveCompletenessChecker,
    ReceiptLedger,
    RecordStore,
    TemplateModel,
    load_catalog,
    load_manual_record,
)
from odmlib.archive_check.report import render_text  # noqa: E402

FIX = os.path.join(ROOT, "tests", "data", "archive_check")


def path(name: str) -> str:
    return os.path.join(FIX, name)


def record(filename: str, source_id: str):
    return load_manual_record(path(filename), source_id=source_id)


def build_checker(store, catalog_name="catalog_main.json", receipts_name="receipts_main.json"):
    catalog = load_catalog(path(catalog_name))
    template = TemplateModel.load(path("template_archive.xml"))
    receipts = ReceiptLedger.load(path(receipts_name))
    return ArchiveCompletenessChecker(catalog, template, store, receipts)


def status(report, aid):
    return report.verdicts[aid]["status"]


def banner(title: str) -> None:
    print("\n" + "=" * 78)
    print(title)
    print("=" * 78)


def compact_stage(label: str, report, ids) -> None:
    print(f"\n-- {label} --")
    for aid in ids:
        verdict = report.verdicts[aid]
        print(
            f"  {aid:14s} {verdict['status']:14s} "
            f"reason={verdict.get('reason')} received={verdict.get('received')} "
            f"missing={verdict.get('missing')}"
        )


def main() -> int:
    main_ids = ["ATT.MIN", "ATT.FOLLOW", "ATT.MIN.V2", "ATT.NULLNOTE"]

    # 阶段一：初始手工记录（V1 两行重复 + V2 另一访视）。
    banner("阶段一：初始记录（r1 状态 complete/类型未交；r2 类型 batch/状态空）")
    store = RecordStore([
        record("records_min_v1.xml", "manual-v1"),
        record("records_visit2.xml", "manual-v2"),
    ])
    checker = build_checker(store)
    report = checker.check_all()
    print(render_text(report))
    assert status(report, "ATT.MIN") == "pending_input"
    assert status(report, "ATT.FOLLOW") == "pending_input"
    assert status(report, "ATT.MIN.V2") == "not_required"
    assert status(report, "ATT.NULLNOTE") == "pending_input"
    min_trace = report.verdicts["ATT.MIN"]["traces"][0]
    r1 = next(r for r in min_trace["used_rows"] if r["repeat_key"] == "1")
    assert {c["field"]: c["result"] for c in r1["field_checks"]} == {
        "STATUS": "true", "TYPE": "unknown"
    }
    print("ASSERT 阶段一通过：实例级求值为待定；合表视角的两列同现不构成必交。")

    # 阶段二：补齐 r1 类型为 batch。
    banner("阶段二：补单 rev-r1-type-batch（按 visit/form/repeat 替换列值）")
    store.apply_record(record("rev_r1_type_batch.xml", "rev-r1-type-batch"))
    report = checker.check_all()
    compact_stage("补 r1 TYPE=batch 后", report, main_ids)
    assert status(report, "ATT.MIN") == "required"
    assert report.verdicts["ATT.MIN"]["missing"] is True
    assert status(report, "ATT.FOLLOW") == "not_required"
    assert report.verdicts["ATT.FOLLOW"]["reason"] == "collection_exception_true"
    exc = next(t for t in report.verdicts["ATT.FOLLOW"]["traces"] if t["role"] == "exception")
    assert exc["status"] == "true"
    r1 = next(r for r in report.verdicts["ATT.MIN"]["traces"][0]["used_rows"]
              if r["repeat_key"] == "1")
    assert r1["instance_result"] == "true"
    assert set(r1["sources"]) == {"manual-v1", "rev-r1-type-batch"}
    print("ASSERT 阶段二通过：r1 确认需要 ATT.MIN，证据含两份实际原行；r1 豁免触发 ATT.FOLLOW 免交。")

    # 阶段三：rev2 只更正 r2 状态。
    banner("阶段三：rev2 仅更正 r2 的 STATUS（未提列保持原版）")
    r1_before = store.get_row("VE.V1", "F.MIN", "1")
    r1_type_source_before = r1_before.cells["I.MIN.TYPE"].source_id
    store.apply_record(record("rev_r2_status_complete.xml", "rev-r2-status"))
    report = checker.check_all()
    compact_stage("rev2 r2 状态更正后", report, main_ids)
    r1_after = store.get_row("VE.V1", "F.MIN", "1")
    assert r1_after.cells["I.MIN.TYPE"].value == "batch"
    assert r1_after.cells["I.MIN.TYPE"].source_id == r1_type_source_before
    assert r1_after.cells["I.MIN.STATUS"].value == "complete"
    assert status(report, "ATT.MIN") == "required"
    trace = report.verdicts["ATT.MIN"]["traces"][0]
    r2 = next(r for r in trace["used_rows"] if r["repeat_key"] == "2")
    assert r2["instance_result"] == "true"
    assert {c["field"]: c["value"] for c in r2["field_checks"] if c["field"] == "STATUS"} == {
        "STATUS": "complete"
    }
    assert set(r2["sources"]) == {"manual-v1", "rev-r2-status"}
    print("ASSERT 阶段三通过：r1 确认状态不动；r2 经更正后也满足，补单只替换三元组列值。")

    # 阶段四：独立链条把 r1 TYPE 改成显式 null。
    banner("阶段四：r1 TYPE 改显式 null（相等判断必假；仅 is_null 规则匹配；下游重算）")
    null_store = RecordStore([
        record("records_min_v1.xml", "manual-v1"),
        record("records_visit2.xml", "manual-v2"),
        record("rev_r1_type_batch.xml", "rev-r1-type-batch"),
        record("rev_r1_type_null.xml", "rev-r1-type-null"),
    ])
    null_checker = build_checker(null_store)
    null_report = null_checker.check_all()
    compact_stage("r1 TYPE=null 后", null_report, main_ids)
    null_trace = null_report.verdicts["ATT.MIN"]["traces"][0]
    r1_null = next(r for r in null_trace["used_rows"] if r["repeat_key"] == "1")
    type_check = next(c for c in r1_null["field_checks"] if c["field"] == "TYPE")
    assert type_check["state"] == "null" and type_check["result"] == "false"
    assert status(null_report, "ATT.NULLNOTE") == "required"
    null_rule_trace = null_report.verdicts["ATT.NULLNOTE"]["traces"][0]
    assert null_rule_trace["status"] == "true"
    follow = null_report.verdicts["ATT.FOLLOW"]
    assert status(null_report, "ATT.FOLLOW") == "required"
    exc = next(t for t in follow["traces"] if t["role"] == "exception")
    pos = next(t for t in follow["traces"] if t["role"] == "positive")
    assert exc["status"] == "false" and pos["participates"] is True
    print("ASSERT 阶段四通过：null 下 batch 相等为假；C.NULL.TYPE.R1 匹配；后项正向条件重算并参与。")

    # 阶段五：另一访视隔离（已在阶段一/四体现，这里显式复核 XML/JSON 同结果）。
    banner("阶段五：另一 visit 复用同重复号与条件 OID 的隔离与 XML/JSON 等价")
    xml_store = RecordStore([
        record("records_min_v1.xml", "manual-v1"),
        record("records_visit2.xml", "manual-v2"),
    ])
    json_store = RecordStore([
        load_manual_record(path("records_min_v1.json"), source_id="manual-v1"),
        load_manual_record(path("records_visit2.json"), source_id="manual-v2"),
    ])
    xml_report = build_checker(xml_store).check_all()
    json_report = build_checker(json_store).check_all()
    for aid in main_ids:
        assert status(xml_report, aid) == status(json_report, aid), aid
    assert status(xml_report, "ATT.MIN.V2") == "not_required"
    v2_trace = xml_report.verdicts["ATT.MIN.V2"]["traces"][0]
    assert all(r["visit_oid"] == "VE.V2" for r in v2_trace["used_rows"])
    print("ASSERT 阶段五通过：VE.V2 只用自己的 r1/r2；XML 与 JSON 重读结论一致。")

    # 阶段六：环目录。
    banner("阶段六：两条规则互相引用的目录（环与下游拒绝，独立附件核证）")
    cycle_store = RecordStore([record("records_min_v1.xml", "manual-v1")])
    cycle_checker = build_checker(cycle_store, catalog_name="catalog_cycle.json")
    cycle_report = cycle_checker.check_all()
    print(render_text(cycle_report))
    assert cycle_report.graph["cycles"] == [["ATT.C1", "ATT.C2"]]
    assert status(cycle_report, "ATT.C1") == "rejected"
    assert status(cycle_report, "ATT.C2") == "rejected"
    assert status(cycle_report, "ATT.DOWN") == "rejected"
    assert status(cycle_report, "ATT.INDEP") == "required"
    assert cycle_report.verdicts["ATT.INDEP"]["received"] is True
    print("ASSERT 阶段六通过：C1/C2 环与 DOWN 下游被拒绝；ATT.INDEP 正常核证且已收件。")

    # 阶段七：未受支持上下文。
    banner("阶段七：未受支持表达式上下文（拒绝并说明，不执行任意字符串）")
    bad_store = RecordStore([record("records_min_v1.xml", "manual-v1")])
    bad_checker = build_checker(bad_store, catalog_name="catalog_unsupported.json",
                                receipts_name="receipts_main.json")
    bad_report = bad_checker.check_all()
    print(render_text(bad_report))
    assert status(bad_report, "ATT.BAD.RAW") == "rejected"
    assert bad_report.verdicts["ATT.BAD.RAW"]["errors"][0]["code"] == "rule_expression_unsupported"
    assert status(bad_report, "ATT.BAD.FIELD") == "rejected"
    assert bad_report.verdicts["ATT.BAD.FIELD"]["errors"][0]["code"] == "field_not_registered"
    assert status(bad_report, "ATT.INDEP.OK") == "pending_input"
    print("ASSERT 阶段七通过：任意字符串规则被标记未受支持，同目录独立附件仍评估。")

    banner("ALL DEMO ASSERTIONS PASSED")
    print("结论：逐访视输出 需交 / 只待输入 / 确定不需 / 拒绝，并附实例级依赖与实际原行、未齐项。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

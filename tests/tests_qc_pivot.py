# coding: utf-8
"""GSB1109 质检纵转宽新口径的场景回归测试。

覆盖任务书的全部关键语义：
* rows.transpose 旧口径保持不变；
* 同名短名跨季版本分列（mm/v1 与 %/v2），不换算、不借值；
* 不适用 / 适用未发 / 明确发空 / 有值 四态可区分；
* 第一批磨耗两次出现：发布稿现行 12.5；撤回后明确空并指回第一次；
* 原发布稿可还原两条原材料，更正稿只撤走有发生号的那一次；
* 晚到补单归旧定义，现行值按原发生时间（而非接收时间）取未撤回最后项；
* 不依赖源行绝对顺序，重复记录逐条追认；
* 月报仅更新受影响宽格与凭据；
* 落盘宽表可按保存规则解码并与台账核对，整套交付物自检全过。
"""

from __future__ import annotations

import csv
import json
import random
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import rows  # noqa: E402
import rows.operations  # noqa: E402
from rows import qc_pivot as qc  # noqa: E402

DATA_DIR = ROOT / "data" / "gsb_qc"
RULES_PATH = ROOT / "rules" / "gsb_pivot_rules.json"
FOCUS_Q1 = ("ST01", "B2026Q1-001", "MW-MM-Q1")


@pytest.fixture(scope="module")
def rules():
    return qc.load_rules(RULES_PATH)


@pytest.fixture(scope="module")
def bundle(rules):
    return qc.assemble_scenario(DATA_DIR, rules)


def test_transpose_legacy_caliber_unchanged():
    assert rows.transpose is rows.operations.transpose
    from collections import OrderedDict

    table = rows.Table(
        fields=OrderedDict([("key", rows.fields.TextField), ("value_1", rows.fields.TextField)])
    )
    table.append({"key": "first_key", "value_1": "first_value"})
    table.append({"key": "second_key", "value_1": 1})
    new_table = rows.transpose(table, fields_column="key")
    assert new_table.field_names == ["first_key", "second_key"]
    assert new_table[0].first_key == "first_value"
    assert new_table[0].second_key == 1


def test_saved_rules_split_same_short_name_into_version_columns(rules, bundle):
    assert rules.version.startswith("gsb-pivot-rules/")
    h_mm = rules.header(bundle.definitions["MW-MM-Q1"], "value")
    h_pct = rules.header(bundle.definitions["MW-PCT-Q2"], "value")
    assert h_mm == "磨耗[mm·v1]数值"
    assert h_pct == "磨耗[%·v2]数值"
    cross_headers = bundle.wides["cross"].fieldnames
    assert h_mm in cross_headers and h_pct in cross_headers
    assert rules.header(bundle.definitions["MW-MM-Q1"], "unit") == "磨耗[mm·v1]单位"
    assert rules.header(bundle.definitions["MW-PCT-Q2"], "unit") == "磨耗[%·v2]单位"


def test_builtin_oracle_all_checks_pass(bundle):
    failures = [check for check in bundle.checks if not check.passed]
    assert not failures, "\n".join(
        "{}: {} ({})".format(check.check_id, check.requirement, check.detail) for check in failures
    )
    assert {check.check_id for check in bundle.checks} >= {
        "GSB-01-TRANSPOSE-UNCHANGED",
        "GSB-03-PUBLISHED-FOCUS-VALUE",
        "GSB-05-WITHDRAWN-EMPTY-POINTS-FIRST",
        "GSB-07-CORRECTED-TIME-ORDER",
        "GSB-10-Q2-STATE-DISTINCTION",
        "GSB-16-MONTHLY-INCREMENTAL-SCOPE",
    }


def test_published_focus_shows_second_value(bundle):
    cell = bundle.wides["q1_published"].get(*FOCUS_Q1)
    assert cell.state == qc.VALUE
    assert cell.raw_value == "12.5"
    assert cell.unit_display == "mm"
    assert cell.current_record_id == "REC-Q1-0002"
    assert cell.current_occurrence_id == "OCC-2026Q1-B001-MW-02"
    assert cell.provenance == "OCC-2026Q1-B001-MW-02"


def test_published_draft_restores_exactly_two_raw_rows(bundle):
    rows = qc.restore_source_long(bundle.ledgers["PUBLISHED-Q1"], bundle.stores)
    focus = [
        row for row in rows
        if row["门店"] == "杭州湖滨店" and row["批号"] == "B2026Q1-001" and row["项目"] == "磨耗"
    ]
    assert sorted((row["数值"], row["单位"]) for row in focus) == [("", "mm"), ("12.5", "mm")]
    evidence = bundle.ledgers["PUBLISHED-Q1"].by_key(*FOCUS_Q1)
    assert sorted(o.record_id for o in evidence) == ["REC-Q1-0001", "REC-Q1-0002"]


def test_withdrawal_moment_shows_explicit_empty_pointing_to_first(bundle):
    cell = bundle.wides["q1_withdrawn"].get(*FOCUS_Q1)
    assert cell.state == qc.EXPLICIT_EMPTY
    assert cell.wide_value == ""
    assert cell.raw_value == ""
    assert cell.current_record_id == "REC-Q1-0001"
    assert cell.provenance == "record:REC-Q1-0001"
    first = bundle.ledgers["WITHDRAWN-Q1"].occurrences["REC-Q1-0001"]
    second = bundle.ledgers["WITHDRAWN-Q1"].occurrences["REC-Q1-0002"]
    assert first.withdrawn is False
    assert second.withdrawn is True
    assert second.withdrawn_by_event == "CORR-20260519-W01"
    withdrawn = [o.record_id for o in bundle.ledgers["WITHDRAWN-Q1"].occurrences.values() if o.withdrawn]
    assert withdrawn == ["REC-Q1-0002"]


def test_published_draft_is_immutable_after_corrections(bundle):
    pub_cell = bundle.wides["q1_published"].get(*FOCUS_Q1)
    assert pub_cell.state == qc.VALUE and pub_cell.raw_value == "12.5"
    assert "REC-Q1-9001" not in bundle.ledgers["PUBLISHED-Q1"].occurrences
    assert all(not o.withdrawn for o in bundle.ledgers["PUBLISHED-Q1"].by_key(*FOCUS_Q1))


def test_corrected_draft_late_record_and_time_order(bundle):
    ledger = bundle.ledgers["CORRECTED-Q1"]
    late = ledger.occurrences["REC-Q1-9001"]
    assert late.definition_id == "MW-MM-Q1"
    assert late.occurrence_id == "OCC-2026Q1-B001-MW-L00"
    assert late.value_text == "8.7" and late.unit == "mm"
    assert late.record_kind == "LATE_SUPPLEMENT"
    assert late.occurred_at < ledger.occurrences["REC-Q1-0001"].occurred_at
    assert late.received_at > ledger.occurrences["REC-Q1-0002"].received_at
    cell = bundle.wides["q1_corrected"].get(*FOCUS_Q1)
    assert cell.state == qc.EXPLICIT_EMPTY
    assert cell.current_record_id == "REC-Q1-0001"
    assert [o.record_id for o in cell.candidates] == ["REC-Q1-0001", "REC-Q1-0002", "REC-Q1-9001"]
    restored = qc.restore_source_long(ledger, bundle.stores)
    focus = [
        r for r in restored
        if r["门店"] == "杭州湖滨店" and r["批号"] == "B2026Q1-001" and r["项目"] == "磨耗"
    ]
    assert sorted(r["数值"] for r in focus) == ["", "12.5", "8.7"]


def test_current_selection_uses_occurred_time_not_receipt_time(rules):
    ledger = qc.Ledger(rules)
    ledger.add(qc.Occurrence(
        record_id="LATE-EARLY", store_id="S", batch_id="B", definition_id="MW-MM-Q1",
        short_name="磨耗", unit="mm", value_text="8.7", occurrence_id="O1",
        occurred_at=qc.parse_dt("2026-01-05T08:30:00"), received_at=qc.parse_dt("2026-05-20T14:00:00"),
        record_kind="LATE_SUPPLEMENT"))
    ledger.add(qc.Occurrence(
        record_id="FIRST-EMPTY", store_id="S", batch_id="B", definition_id="MW-MM-Q1",
        short_name="磨耗", unit="mm", value_text="", occurrence_id="",
        occurred_at=qc.parse_dt("2026-01-10T09:00:00"), received_at=qc.parse_dt("2026-01-10T16:20:00")))
    current = qc.select_current(ledger.by_key("S", "B", "MW-MM-Q1"))
    assert current.record_id == "FIRST-EMPTY"
    assert current.is_empty is True

    ledger.add(qc.Occurrence(
        record_id="LATE-LATE", store_id="S", batch_id="B", definition_id="MW-MM-Q1",
        short_name="磨耗", unit="mm", value_text="9.9", occurrence_id="O3",
        occurred_at=qc.parse_dt("2026-01-15T08:30:00"), received_at=qc.parse_dt("2026-05-21T14:00:00")))
    current = qc.select_current(ledger.by_key("S", "B", "MW-MM-Q1"))
    assert current.record_id == "LATE-LATE" and current.value_text == "9.9"


def test_q2_four_states_and_no_cross_season_borrowing(bundle):
    q2 = bundle.wides["q2_published"]
    assert q2.get("ST01", "B2026Q2-001", "MW-PCT-Q2").state == qc.VALUE
    assert q2.get("ST01", "B2026Q2-001", "MW-PCT-Q2").raw_value == "3.2"
    assert q2.get("ST01", "B2026Q2-001", "MW-PCT-Q2").unit_display == "%"
    missing = q2.get("ST02", "B2026Q2-001", "MW-PCT-Q2")
    assert missing.state == qc.APPLICABLE_NO_ROW and missing.wide_value == "未报送"
    empty = q2.get("ST01", "B2026Q2-002", "MW-PCT-Q2")
    assert empty.state == qc.EXPLICIT_EMPTY and empty.current_record_id == "REC-Q2-0002"
    na = q2.get("ST03", "B2026Q2-001", "MW-PCT-Q2")
    assert na.state == qc.NOT_APPLICABLE and na.wide_value == "不适用"
    # 温州 Q2 行存在硬度/拉伸值，证明不是整店缺失，只是磨耗百分数不适用
    assert q2.get("ST03", "B2026Q2-001", "HD-HRC").raw_value == "59.5"
    cross = bundle.wides["cross"]
    assert cross.get("ST03", "B2026Q2-001", "MW-MM-Q1").state == qc.NOT_APPLICABLE
    assert cross.get("ST01", "B2026Q1-001", "MW-PCT-Q2").state == qc.NOT_APPLICABLE
    pct_header = "磨耗[%·v2]数值"
    assert "12.5" not in {row[pct_header] for row in cross.rows}
    assert "8.7" not in {row[pct_header] for row in cross.rows}


def test_duplicate_records_kept_and_ratified_per_record(bundle, rules):
    dup_rows = bundle.ledgers["PUBLISHED-Q1"].by_key("ST02", "B2026Q1-001", "MW-MM-Q1")
    assert sorted(o.record_id for o in dup_rows) == ["REC-Q1-0003", "REC-Q1-0004"]
    ratified = {r.record_id: r for r in bundle.ratifications}
    assert ratified["REC-Q1-0003"].decision == "ratified"
    assert ratified["REC-Q1-0004"].decision == "ratified"
    ledger = qc.Ledger(rules)
    ledger.add(qc.Occurrence(
        record_id="D1", store_id="ST02", batch_id="B2026Q1-001", definition_id="MW-MM-Q1",
        short_name="磨耗", unit="mm", value_text="10.8"))
    ledger.add(qc.Occurrence(
        record_id="D2", store_id="ST02", batch_id="B2026Q1-001", definition_id="MW-MM-Q1",
        short_name="磨耗", unit="mm", value_text="10.8"))
    ledger.ratify("D1", operator="厂检员", ratified_at="2026-01-13T09:20:00")
    assert ledger.occurrences["D1"].ratification == "ratified"
    assert ledger.occurrences["D2"].ratification == "PENDING"


def test_result_independent_of_source_row_order(tmp_path, rules):
    shuffled_data = tmp_path / "data"
    shuffled_data.mkdir()
    for name in ["stores.csv", "item_definitions.csv", "applicability_q1.csv",
                 "applicability_q2.csv", "ratifications.csv", "corrections.csv",
                 "long_q2_raw.csv", "occurrence_registry_q2.csv"]:
        (shuffled_data / name).write_text((DATA_DIR / name).read_text(encoding="utf-8"), encoding="utf-8")

    def shuffle_csv(src_name: str, dst_name: str, seed: int) -> None:
        source = DATA_DIR / src_name
        with open(source, encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            fieldnames = reader.fieldnames
            rows = list(reader)
        random.Random(seed).shuffle(rows)
        with open(shuffled_data / dst_name, "w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(rows)

    shuffle_csv("occurrence_registry_q1.csv", "occurrence_registry_q1.csv", 1109)
    shuffle_csv("long_q1_raw.csv", "long_q1_raw.csv", 20261204)

    canonical = qc.assemble_scenario(DATA_DIR, rules)
    shuffled = qc.assemble_scenario(shuffled_data, rules)
    assert shuffled.wides["q1_published"].rows == canonical.wides["q1_published"].rows
    assert shuffled.wides["q1_corrected"].rows == canonical.wides["q1_corrected"].rows
    assert shuffled.wides["q2_published"].rows == canonical.wides["q2_published"].rows
    cell = shuffled.wides["q1_published"].get(*FOCUS_Q1)
    assert cell.raw_value == "12.5" and cell.current_record_id == "REC-Q1-0002"


def test_monthly_package_scopes_only_affected_cell(bundle):
    package = bundle.monthly_package
    assert package["replay_full_season"] is False
    assert package["affected_cell_count"] == 1
    assert package["scope_keys"] == [list(FOCUS_Q1)]
    assert package["total_q1_wide_cells"] == 12
    assert package["unchanged_cell_count"] == 11
    change = package["affected_cells"][0]
    assert change["before"]["value"] == "12.5"
    assert change["before"]["provenance"] == "OCC-2026Q1-B001-MW-02"
    assert change["after"]["state"] == qc.EXPLICIT_EMPTY
    assert change["after"]["provenance"] == "record:REC-Q1-0001"
    event_ids = {row["ID"] for row in package["evidence"] if row["证据类型"] == "更正事件"}
    assert {"CORR-20260519-W01", "SUPP-20260520-L01"} <= event_ids
    evidence_ids = {row["ID"] for row in package["evidence"] if row["证据类型"] == "纵表出现凭据"}
    assert {"REC-Q1-0001", "REC-Q1-0002", "REC-Q1-9001"} <= evidence_ids
    patch = qc.monthly_patch_rows(package)
    assert len(patch) == 1
    assert patch[0]["发布稿数值"] == "12.5"
    assert patch[0]["更正稿凭据"] == "record:REC-Q1-0001"


def test_pipeline_writes_bundle_and_roundtrip_check(tmp_path, rules):
    out_dir = tmp_path / "deliverables"
    rc = qc.main([
        "build", "--data", str(DATA_DIR), "--rules", str(RULES_PATH), "--out", str(out_dir),
    ])
    assert rc == 0
    report = json.loads((out_dir / "verification_report.json").read_text(encoding="utf-8"))
    assert report["all_passed"] is True
    assert report["failed_checks"] == 0
    for relative in [
        "wide/wide_q1_published_pairs.csv",
        "wide/wide_q1_corrected_extended.csv",
        "wide/wide_q2_published_pairs.csv",
        "wide/wide_cross_season_version_split_pairs.csv",
        "restore/restored_q1_published_source_shape.csv",
        "restore/restored_q1_corrected_source_shape.csv",
        "reconcile/reconciliation_q1_corrected.csv",
        "monthly/monthly_correction_package.json",
        "monthly/monthly_cell_patch.csv",
        "queries/narrative_queries.json",
        "rules/gsb_pivot_rules.json",
        "manifest.json",
        "README_交付包.md",
    ]:
        assert (out_dir / relative).exists(), relative

    mismatches = qc.verify_wide_csv_against_ledger(
        wide_csv_path=out_dir / "wide/wide_q1_corrected_extended.csv",
        rules=rules,
        definitions=qc.load_definitions(DATA_DIR / "item_definitions.csv"),
        ledger=qc.assemble_scenario(DATA_DIR, rules).ledgers["CORRECTED-Q1"],
        applicability=qc.load_applicability(DATA_DIR / "applicability_q1.csv"),
        stores=qc.load_stores(DATA_DIR / "stores.csv"),
    )
    assert mismatches == []

    pair_text = (out_dir / "wide/wide_q2_published_pairs.csv").read_text(encoding="utf-8-sig")
    assert "磨耗[%·v2]数值" in pair_text
    assert "未报送" in pair_text and "不适用" in pair_text


def test_query_cli_returns_corrected_focus_cell(capsys):
    rc = qc.main([
        "query", "--data", str(DATA_DIR), "--rules", str(RULES_PATH),
        "--draft", "CORRECTED-Q1", "--store", "ST01",
        "--batch", "B2026Q1-001", "--definition", "MW-MM-Q1",
    ])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["state"] == "EXPLICIT_EMPTY"
    assert payload["current_record_id"] == "REC-Q1-0001"


def test_header_parser_roundtrip(rules):
    definition = qc.load_definitions(DATA_DIR / "item_definitions.csv")["MW-MM-Q1"]
    header = rules.header(definition, "provenance")
    parsed = qc.parse_column_header(header)
    assert parsed is not None
    assert parsed["short"] == "磨耗"
    assert parsed["unit"] == "mm"
    assert parsed["version"] == "v1"
    assert parsed["role"] == "凭据"


def test_wide_table_adapts_to_rows_table(bundle):
    wide = bundle.wides["q1_published"]
    table = wide.to_rows_table()
    assert len(table.field_names) == len(wide.fieldnames)
    header_map = table.qc_header_map
    value_col = next(ascii_name for ascii_name, header in header_map.items()
                     if header == "磨耗[mm·v1]数值")
    batch_col = next(ascii_name for ascii_name, header in header_map.items() if header == "批号")
    store_col = next(ascii_name for ascii_name, header in header_map.items()
                     if header == "门店编号")
    target_row = next(row for row in table if getattr(row, store_col) == "ST01"
                      and getattr(row, batch_col) == "B2026Q1-001")
    assert getattr(target_row, value_col) == "12.5"

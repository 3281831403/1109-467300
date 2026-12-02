"""Tests for the saved-Crossref-works effective-date audit tool.

The scenario fixtures under ``audit_data/scenario`` reproduce the prompt's
甲/乙/丙 narrative (including the two 乙 report versions); the mechanics
fixtures exercise select inheritance, explicit withdrawal and granularity
boundaries.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from collection_audit import (
    build_report,
    classify_work,
    load_corpus,
    parse_date_parts,
    parse_effective_date,
    write_report,
)
from collection_audit.cli import main as cli_main
from collection_audit.dates import DateExpressionError

REPO_ROOT = Path(__file__).resolve().parents[1]
DATA = REPO_ROOT / "audit_data"
SCENARIO = DATA / "scenario"
BATCH_1 = SCENARIO / "batch-1"
BATCH_2 = SCENARIO / "batch-2"
MECHANICS = DATA / "mechanics" / "responses"
REPORTS = DATA / "reports"

EFFECTIVE = "2026-05-15"

JIA = "10.59367/gsb1109-59367-jia"
YI = "10.59367/gsb1109-59367-yi"
BING = "10.59367/gsb1109-59367-bing"
DING = "10.59367/gsb1109-59367-ding"
WU = "10.59367/gsb1109-59367-wu"


def categories(inputs):
    corpus = load_corpus(inputs)
    effective = parse_effective_date(EFFECTIVE)
    return {
        state.doi: classify_work(state, effective).category
        for state in corpus.states.values()
    }, corpus


# ---------------------------------------------------------------------------
# Date expression parsing and granularity intervals
# ---------------------------------------------------------------------------


def test_day_precision_is_exact():
    expr = parse_date_parts([2026, 5, 9])
    assert expr.raw == "2026-05-09"
    assert expr.precision == "day"
    assert expr.lo.isoformat() == "2026-05-09"
    assert expr.hi.isoformat() == "2026-05-09"


def test_month_precision_covers_whole_month():
    expr = parse_date_parts([2026, 5])
    assert expr.raw == "2026-05"
    assert expr.precision == "month"
    assert expr.lo.isoformat() == "2026-05-01"
    assert expr.hi.isoformat() == "2026-05-31"
    assert expr.crosses(parse_effective_date(EFFECTIVE)) is True


def test_year_precision_covers_whole_year():
    expr = parse_date_parts([2026])
    assert expr.raw == "2026"
    assert expr.precision == "year"
    assert expr.lo.isoformat() == "2026-01-01"
    assert expr.hi.isoformat() == "2026-12-31"


def test_effective_day_is_in_effective_side_for_exact_match():
    effective = parse_effective_date(EFFECTIVE)
    exact = parse_date_parts([2026, 5, 15])
    assert exact.crosses(effective) is False
    assert exact.lo >= effective


def test_invalid_date_parts_raise():
    with pytest.raises(DateExpressionError):
        parse_date_parts([2026, 2, 30])
    with pytest.raises(DateExpressionError):
        parse_effective_date("2026-05")


# ---------------------------------------------------------------------------
# The prompt's 甲/乙/丙 scenario, first report (batch 1 only)
# ---------------------------------------------------------------------------


def test_scenario_v1_classifies_jia_before_yi_pending_bing_effective():
    cats, corpus = categories([BATCH_1])
    assert corpus.errors == []
    assert cats[JIA] == "before"
    assert cats[YI] == "pending"
    assert cats[BING] == "effective"

    effective = parse_effective_date(EFFECTIVE)
    jia = classify_work(corpus.states[JIA], effective)
    raws = {item.form: item.expression.raw for item in jia.evidence}
    assert raws == {"online": "2026-05", "print": "2026-05-09"}
    assert jia.decisive_forms == ["print"]
    assert jia.first_bounds == ("2026-05-01", "2026-05-09")

    yi = classify_work(corpus.states[YI], effective)
    raws = {item.form: item.expression.raw for item in yi.evidence}
    assert raws == {"online": "2026-05", "print": "2026-06-01"}
    assert yi.first_bounds == ("2026-05-01", "2026-05-31")
    assert any(
        item.form == "online" and item.expression.raw == "2026-05"
        for item in yi.evidence
    )

    bing = classify_work(corpus.states[BING], effective)
    raws = {item.form: item.expression.raw for item in bing.evidence}
    assert raws == {"print": "2026-05-15"}
    assert bing.decisive_forms == ["print"]


def test_bing_with_only_effective_day_print_enters_effective_list():
    cats, _ = categories([BATCH_1])
    assert cats[BING] == "effective"


# ---------------------------------------------------------------------------
# Supplementary 乙 response: newer deposit revises online date; v2 counts it
# ---------------------------------------------------------------------------


def test_scenario_v2_revises_yi_to_effective_by_deposit_version():
    cats, corpus = categories([BATCH_1, BATCH_2])
    assert corpus.errors == []
    assert cats[JIA] == "before"
    assert cats[BING] == "effective"
    assert cats[YI] == "effective"

    yi_state = corpus.states[YI]
    online = yi_state.forms["online"]
    assert online.expression.raw == "2026-05-23"
    assert Path(online.source).name == "10.59367-gsb1109-59367-yi-supplement.json"
    assert online.deposit_ms == 1779615000000
    print_evidence = yi_state.forms["print"]
    assert print_evidence.expression.raw == "2026-06-01"
    assert Path(print_evidence.source).name == (
        "10.59367-gsb1109-59367-yi-supplement.json"
    )

    result = classify_work(yi_state, parse_effective_date(EFFECTIVE))
    assert result.decisive_forms == ["online"]
    assert result.first_bounds == ("2026-05-23", "2026-05-23")


def test_deposit_ordering_controls_merge_regardless_of_file_order(tmp_path):
    old_file = tmp_path / "newer-disk-name-old-deposit.json"
    new_file = tmp_path / "older-disk-name-new-deposit.json"
    old_file.write_text(
        json.dumps(
            {
                "status": "ok",
                "message": {
                    "DOI": "10.x/order",
                    "published-online": {"date-parts": [[2026, 5]]},
                    "deposited": {"timestamp": 1778832000000},
                },
            }
        ),
        encoding="utf-8",
    )
    new_file.write_text(
        json.dumps(
            {
                "status": "ok",
                "message": {
                    "DOI": "10.x/order",
                    "published-online": {"date-parts": [[2026, 5, 23]]},
                    "deposited": {"timestamp": 1779615000000},
                },
            }
        ),
        encoding="utf-8",
    )
    corpus = load_corpus([tmp_path])
    assert corpus.states["10.x/order"].forms["online"].expression.raw == "2026-05-23"


# ---------------------------------------------------------------------------
# Partial select responses inherit original date evidence
# ---------------------------------------------------------------------------


def test_select_response_without_date_fields_keeps_prior_evidence():
    cats, corpus = categories([MECHANICS])
    assert cats[DING] == "before"
    ding = corpus.states[DING]
    for form in ("online", "print"):
        evidence = ding.forms[form]
        assert evidence.inherited is True
        assert evidence.select_requested is False
        assert Path(evidence.source).name == "ding-v1-full.json"
    assert ding.forms["print"].expression.raw == "2026-05-09"
    assert ding.forms["online"].expression.raw == "2026-05"


def test_select_inheritance_synthetic(tmp_path):
    full = tmp_path / "work-full.json"
    partial = tmp_path / "work-select.json"
    full.write_text(
        json.dumps(
            {
                "status": "ok",
                "message": {
                    "DOI": "10.x/sel",
                    "published-print": {"date-parts": [[2026, 5, 9]]},
                    "deposited": {"timestamp": 1778400000000},
                },
            }
        ),
        encoding="utf-8",
    )
    partial.write_text(
        json.dumps(
            {
                "request": {"select": ["DOI", "title", "deposited"]},
                "response": {
                    "status": "ok",
                    "message": {
                        "DOI": "10.x/sel",
                        "title": ["select only"],
                        "deposited": {"timestamp": 1779098400000},
                    },
                },
            }
        ),
        encoding="utf-8",
    )
    cats, corpus = categories([tmp_path])
    assert cats["10.x/sel"] == "before"
    assert corpus.states["10.x/sel"].forms["print"].expression.raw == "2026-05-09"


# ---------------------------------------------------------------------------
# Explicit withdrawal removes the work from the three lists
# ---------------------------------------------------------------------------


def test_explicit_withdrawal_is_separated_from_three_lists():
    cats, corpus = categories([MECHANICS])
    assert cats[WU] == "withdrawn"
    withdrawal = corpus.states[WU].withdrawal
    assert withdrawal is not None
    assert Path(withdrawal.source).name == "wu-v2-withdrawn.json"
    report = build_report(
        label="t",
        title="t",
        effective_date=EFFECTIVE,
        classifications=[
            classify_work(state, parse_effective_date(EFFECTIVE))
            for state in corpus.states.values()
        ],
        input_paths=[str(MECHANICS)],
        source_count=len(corpus.sources),
        errors=corpus.errors,
    )
    assert report["counts"]["withdrawn_removed"] == 1
    withdrawn_dois = [item["doi"] for item in report["withdrawn"]]
    assert WU in withdrawn_dois
    for entries in report["lists"].values():
        assert WU not in [entry["doi"] for entry in entries]


def test_withdrawn_boolean_marker_also_recognised(tmp_path):
    path = tmp_path / "w.json"
    path.write_text(
        json.dumps(
            {
                "status": "ok",
                "message": {
                    "DOI": "10.x/wd",
                    "withdrawn": True,
                    "published-print": {"date-parts": [[2026, 5, 20]]},
                },
            }
        ),
        encoding="utf-8",
    )
    cats, _ = categories([tmp_path])
    assert cats["10.x/wd"] == "withdrawn"


# ---------------------------------------------------------------------------
# Granularity boundary table on the mechanics fixture set
# ---------------------------------------------------------------------------


def test_mechanics_boundary_counts_and_membership():
    cats, corpus = categories([MECHANICS])
    assert cats["10.59367/gsb1109-59367-ren"] == "effective"  # exact E day
    assert cats["10.59367/gsb1109-59367-xin"] == "effective"  # 2026-06 month
    assert cats["10.59367/gsb1109-59367-zi"] == "effective"  # 2027 year
    assert cats["10.59367/gsb1109-59367-geng"] == "before"  # 2026-04 month
    assert cats["10.59367/gsb1109-59367-gui"] == "before"  # 2025 year
    assert cats["10.59367/gsb1109-59367-ji"] == "pending"  # 2026 year crosses
    assert cats[DING] == "before"
    assert cats[WU] == "withdrawn"

    counts = {"effective": 0, "before": 0, "pending": 0, "withdrawn": 0}
    for category in cats.values():
        counts[category] += 1
    assert counts == {"effective": 3, "before": 3, "pending": 1, "withdrawn": 1}


def test_issued_date_is_not_a_publication_form(tmp_path):
    path = tmp_path / "issued-only.json"
    path.write_text(
        json.dumps(
            {
                "status": "ok",
                "message": {
                    "DOI": "10.x/issued",
                    "issued": {"date-parts": [[2026, 1, 1]]},
                },
            }
        ),
        encoding="utf-8",
    )
    cats, corpus = categories([tmp_path])
    assert corpus.states["10.x/issued"].forms == {}
    assert cats["10.x/issued"] == "pending"


def test_list_envelope_items_are_loaded(tmp_path):
    path = tmp_path / "list.json"
    path.write_text(
        json.dumps(
            {
                "status": "ok",
                "message": {
                    "total-results": 2,
                    "items": [
                        {
                            "DOI": "10.x/a",
                            "published-print": {"date-parts": [[2026, 5, 15]]},
                        },
                        {
                            "DOI": "10.x/b",
                            "published-online": {"date-parts": [[2026, 5]]},
                        },
                    ],
                },
            }
        ),
        encoding="utf-8",
    )
    cats, _ = categories([tmp_path])
    assert set(cats) == {"10.x/a", "10.x/b"}
    assert cats["10.x/a"] == "effective"
    assert cats["10.x/b"] == "pending"


# ---------------------------------------------------------------------------
# Committed reports: counts, lists, raw expressions and v1->v2 traceability
# ---------------------------------------------------------------------------


def test_committed_v1_report_matches_prompt_first_report():
    report = json.loads((REPORTS / "scenario-report-v1.json").read_text("utf-8"))
    assert report["effective_date"] == EFFECTIVE
    assert report["counts"] == {
        "effective_on_or_after": 1,
        "before_effective": 1,
        "undetermined": 1,
        "withdrawn_removed": 0,
        "total_in_three_lists": 3,
    }
    by_category = {
        category: [entry["doi"] for entry in report["lists"][category]]
        for category in ("effective", "before", "pending")
    }
    assert by_category["effective"] == [BING]
    assert by_category["before"] == [JIA]
    assert by_category["pending"] == [YI]

    yi_entry = report["lists"]["pending"][0]
    raws = {item["form"]: item["raw_expression"] for item in yi_entry["date_evidence"]}
    assert raws == {"online": "2026-05", "print": "2026-06-01"}
    for entry in (
        *report["lists"]["effective"],
        *report["lists"]["before"],
        *report["lists"]["pending"],
    ):
        assert entry["date_evidence"], entry["doi"]
        assert entry["decision_basis"]


def test_committed_v2_report_counts_yi_and_carries_v1_pending_status():
    report = json.loads((REPORTS / "scenario-report-v2.json").read_text("utf-8"))
    assert report["counts"]["effective_on_or_after"] == 2
    assert report["counts"]["before_effective"] == 1
    assert report["counts"]["undetermined"] == 0
    effective_dois = [entry["doi"] for entry in report["lists"]["effective"]]
    assert set(effective_dois) == {BING, YI}
    assert [entry["doi"] for entry in report["lists"]["before"]] == [JIA]

    carry = report["carry_forward"]
    assert len(carry) == 1
    yi_carry = carry[0]
    assert yi_carry["doi"] == YI
    assert yi_carry["previous_category"] == "pending"
    assert yi_carry["current_category"] == "effective"
    previous_raws = {
        item["form"]: item["raw_expression"]
        for item in yi_carry["previous_date_evidence"]
    }
    current_raws = {
        item["form"]: item["raw_expression"]
        for item in yi_carry["current_date_evidence"]
    }
    assert previous_raws["online"] == "2026-05"
    assert current_raws["online"] == "2026-05-23"
    assert "2026-05" in yi_carry["revision_detail"]
    assert "2026-05-23" in yi_carry["revision_detail"]
    assert "deposit" in yi_carry["revision_detail"]


def test_committed_markdown_reports_show_counts_and_raw_expressions():
    v1_md = (REPORTS / "scenario-report-v1.md").read_text("utf-8")
    assert "必在生效日当天或以后：**1** 条" in v1_md
    assert "必在生效日前：**1** 条" in v1_md
    assert "现有日期还不能判断（待核）：**1** 条" in v1_md
    assert "`2026-05-09`" in v1_md
    assert "`2026-05-15`" in v1_md
    assert "`2026-05`" in v1_md
    assert "`2026-06-01`" in v1_md
    assert "待核名单）（1）" in v1_md
    assert "版本回查" not in v1_md

    v2_md = (REPORTS / "scenario-report-v2.md").read_text("utf-8")
    for needle in (
        "必在生效日当天或以后：**2** 条",
        "现有日期还不能判断（待核）：**0** 条",
        "`2026-05-23`",
        "## 版本回查：与上一报告的状态对照",
        "**现有日期还不能判断（待核）**",
        "**必在生效日或以后**",
        "版本修订明细",
    ):
        assert needle in v2_md, needle

    mechanics_md = (REPORTS / "mechanics-report.md").read_text("utf-8")
    assert "已明确声明撤回（1）" in mechanics_md
    assert "ding-v2-select.json" in mechanics_md or "沿用原证据" in mechanics_md


# ---------------------------------------------------------------------------
# CLI end-to-end into a temporary output directory
# ---------------------------------------------------------------------------


def test_cli_report_end_to_end_and_previous_carry(tmp_path):
    v1_prefix = tmp_path / "run-v1"
    rc = cli_main(
        [
            "report",
            "--effective-date",
            EFFECTIVE,
            "--inputs",
            str(BATCH_1),
            "--label",
            "pytest-v1",
            "--title",
            "测试第一版",
            "--report-date",
            "2026-05-16",
            "--out-prefix",
            str(v1_prefix),
        ]
    )
    assert rc == 0
    v1_json = tmp_path / "run-v1.json"
    v1_md = tmp_path / "run-v1.md"
    assert v1_json.is_file() and v1_md.is_file()
    v1_data = json.loads(v1_json.read_text("utf-8"))
    assert v1_data["counts"]["undetermined"] == 1

    v2_prefix = tmp_path / "run-v2"
    rc = cli_main(
        [
            "report",
            "--effective-date",
            EFFECTIVE,
            "--inputs",
            str(BATCH_1),
            str(BATCH_2),
            "--label",
            "pytest-v2",
            "--title",
            "测试第二版",
            "--report-date",
            "2026-05-25",
            "--previous",
            str(v1_json),
            "--out-prefix",
            str(v2_prefix),
        ]
    )
    assert rc == 0
    v2_data = json.loads((tmp_path / "run-v2.json").read_text("utf-8"))
    assert v2_data["counts"]["effective_on_or_after"] == 2
    assert v2_data["carry_forward"][0]["doi"] == YI
    assert "乙" in (tmp_path / "run-v2.md").read_text("utf-8")


def test_cli_classify_command_runs(tmp_path, capsys):
    rc = cli_main(["classify", "--effective-date", EFFECTIVE, "--inputs", str(BATCH_1)])
    assert rc == 0
    out = capsys.readouterr().out
    assert f"{YI}\tpending\t" in out
    assert f"{JIA}\tbefore\t" in out
    assert f"{BING}\teffective\t" in out


def test_write_report_creates_both_files(tmp_path):
    corpus = load_corpus([BATCH_1])
    report = build_report(
        label="x",
        title="x",
        effective_date=EFFECTIVE,
        classifications=[
            classify_work(state, parse_effective_date(EFFECTIVE))
            for state in corpus.states.values()
        ],
        input_paths=[str(BATCH_1)],
        source_count=len(corpus.sources),
        errors=[],
    )
    json_path, md_path = write_report(report, tmp_path / "r.json", tmp_path / "r.md")
    assert json_path.is_file() and md_path.is_file()
    assert "总数" in md_path.read_text("utf-8")


def test_classification_generalizes_to_other_effective_dates():
    from collection_audit.classify import FormEvidence, WorkState

    def state_with(parts, form="online", field="published-online"):
        expression = parse_date_parts(parts)
        return WorkState(
            doi="10.x/generic",
            titles=["generic"],
            forms={
                form: FormEvidence(
                    form=form,
                    field_name=field,
                    expression=expression,
                    source="x.json",
                    deposit_ms=None,
                )
            },
        )

    june_only = state_with([2026, 6])
    assert (
        classify_work(june_only, parse_effective_date("2026-06-01")).category
        == "effective"
    )
    assert (
        classify_work(june_only, parse_effective_date("2026-06-15")).category
        == "pending"
    )

    year_2026 = state_with([2026])
    assert (
        classify_work(year_2026, parse_effective_date("2026-01-01")).category
        == "effective"
    )
    assert (
        classify_work(year_2026, parse_effective_date("2027-01-01")).category
        == "before"
    )

    assert (
        classify_work(
            state_with([2026, 5, 14]), parse_effective_date("2026-05-15")
        ).category
        == "before"
    )
    assert (
        classify_work(
            state_with([2026, 5, 15]), parse_effective_date("2026-05-15")
        ).category
        == "effective"
    )


def test_earlier_form_wins_even_when_other_form_is_coarse():
    corpus = load_corpus([BATCH_1, MECHANICS])
    # 甲 and 丁 encode the prompt's rule: the precise early print date
    # settles the earliest publication even though online is month-coarse.
    for doi in (JIA, DING):
        result = classify_work(corpus.states[doi], parse_effective_date(EFFECTIVE))
        assert result.category == "before"
        assert result.decisive_forms == ["print"]
        assert result.first_bounds[1] == "2026-05-09"

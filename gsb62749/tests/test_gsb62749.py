"""End-to-end and optimality tests for GSB1109-PERSONAL-62749.

Run from the workspace root:
    .venv/bin/python -m pytest gsb62749/tests -q
"""

from pathlib import Path

import pytest
from pyexcel_xlsx.book import Book

from gsb62749 import engine
from gsb62749.case import build_case
from gsb62749.pipeline import run_pipeline
from gsb62749.reporting import render_markdown


@pytest.fixture(scope="module")
def case():
    return build_case()


@pytest.fixture(scope="module")
def optimization(case):
    return engine.optimize(case)


@pytest.fixture(scope="module")
def pipeline(tmp_path_factory):
    out_dir = tmp_path_factory.mktemp("gsb62749_pipeline")
    result = run_pipeline(out_dir, emit_markdown=False)
    return result


def test_case_encodes_every_procedure_clause(case):
    positions = [event.pos for event in case.events]
    assert positions == list(range(1, len(positions) + 1))
    assert len(case.events) == 18
    assert len(case.scenario_ids()) == 8
    assert case.quota == 10
    assert len(case.audit_refs) == 4
    assert len(case.dossier) == 2
    assert engine.shared_claim_groups(case) == {"B1": [["R01", "R02"]]}
    review_positions = {bid: batch.review_pos for bid, batch in case.batches.items()}
    assert review_positions == {"B1": 9, "B4": 13, "B3": 17, "B2": 18}


def test_optimal_policy_numbers(case, optimization):
    assert optimization["feasible"] is True
    assert optimization["best_peak"] == 4
    assert optimization["optimal_early"] == ("R03", "R04", "R06", "R08")
    assert len(optimization["adopted_reserves"]) == case.quota == 10

    forced = {
        "验收表_甲处_煤炭|煤炭验收|A4",
        "验收表_甲处_煤炭|煤炭验收|A5",
        "验收表_丁处_油品|油品验收|A3",
        "验收表_丁处_油品|油品验收|A4",
        "验收表_丁处_油品|油品验收|A5",
        "验收表_丁处_油品|油品验收|A6",
        "验收表_戊处_油品|油品验收|A2",
        "验收表_戊处_油品|油品验收|A3",
        "验收表_戊处_油品|油品验收|A4",
        "验收表_戊处_油品|油品验收|A5",
    }
    assert set(optimization["adopted_reserves"]) == forced

    evaluation = optimization["evaluation"]
    assert evaluation.feasible is True
    assert evaluation.worst_peak == 4
    assert len(evaluation.results) == 8
    assert all(sim.feasible for sim in evaluation.results.values())

    lower = optimization["lower_bound"]
    assert lower["count"] == 4
    assert set(lower["necessary_rids"]) == {"R05", "R07", "R09", "R10"}


def test_no_early_set_beats_peak_four(case, optimization):
    feasible_peaks = [peak for peak in optimization["peak_by_early"].values() if peak < 10**8]
    assert min(feasible_peaks) == 4
    full_key = "R03,R04,R06,R08"
    assert optimization["peak_by_early"][full_key] == 4
    assert optimization["peak_by_early"]["R08"] == 7


def test_shared_batch_is_atomic_and_naive_grabs(case, optimization):
    sim = optimization["realized_sim"]
    assert sim.feasible
    assert sim.dispatch_pos["R01"] == 9
    assert sim.dispatch_pos["R02"] == 9
    assert sim.dispatch_pos["R07"] == 17  # B4 revocation deferral -> B3
    assert sim.dispatch_pos["R05"] == 17
    peak_steps = [step for step in sim.trace if step.peak_size == 4]
    assert any(step.pos in (16, 17) for step in peak_steps)

    naive = engine.naive_greedy_trace(case)
    assert len(naive["violations"]) >= 2
    joined = "\n".join(naive["violations"])
    assert "R01" in joined and "共享备选格" in joined
    assert "R02" in joined and "A4" in joined


def test_pipeline_checks_all_passed(pipeline):
    report = pipeline.report
    assert report.ok, [f"[{i.cid}] {i.detail}" for i in report.items if not i.passed]
    assert len(report.items) == 21
    assert all(item.passed for item in report.items)


def test_audit_references_resolve_to_exact_original_rows(pipeline):
    report = pipeline.report
    assert len(report.audit_results) == 4
    for result in report.audit_results:
        assert result["formula_parsed"] is True, result
        assert result["formula_stored_at_audit_cell"] is True, result
        assert result["resolved_to_exact_original_row"] is True, result
        assert result["actual_cell_value"] == result["expected_receipt_no"]


def test_dossier_adjudication_shelves_dd_signature_page(pipeline, case):
    adj = pipeline.report.adjudication
    assert adj["shelved_signature_page"] == case.shelved_signature_page == "签页_丁处油品_B3"
    assert adj["preserved_signature_page"] == case.preserved_signature_page == "签页_戊处油品_B3"
    assert adj["realized_B3"] == "B3-approve-de"
    claims = {claim["side"]: claim for claim in adj["claims"]}
    dd_claim = claims["甲方·来件交接档"]
    de_claim = claims["乙方·外部审计档"]
    assert dd_claim["signature_cell_value"] is None
    assert dd_claim["matches_arrival"] is False
    assert "戊验收处" in de_claim["signature_cell_value"]
    assert de_claim["matches_arrival"] is True
    assert adj["DD_fixed_row_still_resolved"] == "YS-62749-F05"


def test_acceptance_books_coordinates_and_empty_reserves(pipeline, case):
    out = pipeline.out_dir
    books = out / "books"

    dd = Book(str(books / f"{case.books['DD']}.xlsx"))
    try:
        assert dd["油品验收"]["A2"].value == "YS-62749-F05"
        for coord in ("A3", "A4", "A5", "A6"):
            assert dd["油品验收"][coord].value is None, coord
        assert dd["签认页"]["B4"].value is None
    finally:
        dd.close()

    de = Book(str(books / f"{case.books['DE']}.xlsx"))
    try:
        assert de["油品验收"]["A2"].value == "YS-62749-R05"
        assert de["油品验收"]["A3"].value == "YS-62749-R09"
        assert de["油品验收"]["A4"].value == "YS-62749-R10"
        assert de["油品验收"]["A5"].value == "YS-62749-R07"
        assert "戊验收处" in de["签认页"]["B4"].value
    finally:
        de.close()

    da = Book(str(books / f"{case.books['DA']}.xlsx"))
    try:
        assert da["煤炭验收"]["A2"].value == "YS-62749-F01"
        assert da["煤炭验收"]["A4"].value == "YS-62749-R01"
        assert da["煤炭验收"]["A5"].value == "YS-62749-R02"
    finally:
        da.close()


def test_master_workbook_carries_strategy_dossier(pipeline):
    import pyexcel_xlsx

    master = pyexcel_xlsx.get_data(str(pipeline.master_path))
    for sheet in ("策略小档", "预留格清单", "峰值见证", "搁置裁定",
                  "审计引用实测", "全结果稳健性", "先到抢占反例", "校验总览"):
        assert sheet in master, sheet
    dossier_text = "\n".join(
        str(cell) for row in master["策略小档"] for cell in row if cell is not None
    )
    assert "P*" in dossier_text or "4" in dossier_text
    assert "签页_丁处油品_B3" in dossier_text
    assert "GSB1109-PERSONAL-62749" in dossier_text
    verdict_text = "\n".join(
        str(cell) for row in master["搁置裁定"] for cell in row if cell is not None
    )
    assert "签页_丁处油品_B3" in verdict_text and "搁置" in verdict_text


def test_report_markdown_contains_three_deliverables(case, pipeline):
    markdown = render_markdown(case, pipeline.optimization, pipeline.report)
    assert "P*=4" in markdown
    assert "签页_丁处油品_B3" in markdown
    assert "煤炭验收!A4" in markdown
    assert "10 个" in markdown
    assert "AR-04" in markdown

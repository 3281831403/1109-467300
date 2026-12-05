import os.path
from decimal import Decimal

from fints.mt535 import (
    Correction,
    FindingCode,
    HoldingsReconciler,
    LineRange,
    Receipt,
    ValueState,
    parse_mt535,
    parse_mt535_file,
)


ORIGINAL = """\
:16R:FIN
:20C::FIN//A
:35B:ISIN DE0000000001|/DE/ETF|SAMPLE PRODUCT
:19A::HOLD//EUR100,00
:16R:SUBBAL//X
:19A::HOLD//USD60,00
:16S:SUBBAL
:16S:FIN
:16R:FIN
:20C::FIN//B
:35B:ISIN DE0000000001|/DE/ETF|SAMPLE PRODUCT
:16R:SUBBAL//X
:19A::HOLD//USD0,00
:16S:SUBBAL
:16S:FIN
-}
"""

A_ONLY_SEAT_60 = """\
:16R:FIN
:20C::FIN//A
:35B:ISIN DE0000000001|/DE/ETF|SAMPLE PRODUCT
:19A::HOLD//EUR100,00
:16R:SUBBAL//X
:19A::HOLD//USD60,00
:16S:SUBBAL
:16S:FIN
-}
"""


def make_reconciler():
    reconciler = HoldingsReconciler()
    reconciler.sign(ORIGINAL, version_id="v1")
    reconciler.sign(A_ONLY_SEAT_60, version_id="v2")
    return reconciler


def seat_correction(correction_id="C1", amount="40"):
    return Correction(
        correction_id,
        "SUBBAL",
        amount=Decimal(amount),
        currency="USD",
        isin="DE0000000001",
        position_id="X",
        candidates=("A", "B"),
        approved_level="SUBBAL",
    )


def total_correction(correction_id="C2", occurrence="B", amount="0"):
    return Correction(
        correction_id,
        "FIN",
        amount=Decimal(amount),
        currency="EUR",
        target=occurrence,
        approved_level="FIN",
    )


def test_parser_keeps_fin_total_separate_from_position_total():
    fragment = parse_mt535(ORIGINAL)

    assert fragment.terminated
    assert fragment.closed
    assert len(fragment.fins) == 2

    a, b = fragment.fins
    assert a.total == Decimal("100.00")
    assert a.total_currency == "EUR"
    assert a.position_amount("X") == Decimal("60.00")
    assert a.position_currency("X") == "USD"
    assert b.total is None
    assert b.total_state is ValueState.ABSENT
    assert b.position_amount("X") == Decimal("0.00")
    assert b.position("X").state is ValueState.PRESENT


def test_parser_keeps_line_ranges_inclusive_and_one_based():
    fragment = parse_mt535(ORIGINAL)
    a, b = fragment.fins

    assert a.line_range == LineRange(1, 8)
    assert a.position("X").line_range == LineRange(5, 7)
    assert b.line_range == LineRange(9, 15)
    assert b.position("X").line_range == LineRange(12, 14)
    assert fragment.source_text(a.line_range).startswith(":16R:FIN")
    assert fragment.source_text(a.position("X").line_range).endswith(":16S:SUBBAL")


def test_parser_keeps_no_value_apart_from_zero():
    fragment = parse_mt535(
        ":16R:FIN\n:20C::FIN//A\n:35B:ISIN X|/P|P\n:19A::HOLD//EUR\n"
        ":16S:FIN\n-}\n"
    )
    fin = fragment.fins[0]
    assert fin.hold.state is ValueState.NO_VALUE
    assert fin.hold.amount is None
    assert FindingCode.NO_VALUE.value in [f.code for f in fragment.findings]


def test_parser_accepts_long_product_name_with_standalone_dash():
    fragment = parse_mt535(
        ":16R:FIN\n:20C::FIN//A\n"
        ":35B:ISIN DE0000000001|/DE/ETF|LONG-PRODUCT-NAME\n"
        "WITH-A-DASH-BREAK\n"
        ":19A::HOLD//EUR100,00\n:16S:FIN\n-}\n"
    )
    assert fragment.fins[0].name == "LONG-PRODUCT-NAME|WITH-A-DASH-BREAK"
    assert fragment.terminated


def test_parser_treats_unclosed_fragment_as_pending_not_signed():
    reconciler = HoldingsReconciler()
    fragment = parse_mt535(":16R:FIN\n:20C::FIN//U\n:35B:ISIN X|/P|P\n:19A::HOLD//EUR\n")
    assert reconciler.sign(fragment) is None
    states = reconciler.pending_states()
    assert {state["code"] for state in states} >= {"unclosed_fin", "no_value"}


def test_correction_without_evidence_is_not_guessed_by_currency():
    reconciler = HoldingsReconciler()
    reconciler.sign(ORIGINAL, version_id="v1")
    decision = reconciler.submit(seat_correction())
    assert not decision.applied
    assert decision.target_occurrence is None
    assert any(f.code == FindingCode.AMBIGUOUS_CORRECTION.value
               for f in reconciler.conflicts())
    assert reconciler.effective().fin("A").position("X").amount == Decimal("60.00")
    assert reconciler.effective().fin("B").position("X").amount == Decimal("0.00")


def test_signed_a_still_60_forces_correction_to_b():
    reconciler = make_reconciler()
    decision = reconciler.submit(seat_correction())
    assert decision.applied
    assert decision.target_occurrence == "B"
    assert decision.target_position == "X"
    assert reconciler.effective().fin("A").position("X").amount == Decimal("60.00")
    assert reconciler.effective().fin("B").position("X").amount == Decimal("40")


def test_total_correction_sets_b_total_zero_and_keeps_position_separate():
    reconciler = make_reconciler()
    reconciler.submit(seat_correction())
    decision = reconciler.submit(total_correction())
    assert decision.applied
    assert decision.target_occurrence == "B"
    b = reconciler.effective().fin("B")
    assert b.total == Decimal("0")
    assert b.total_currency == "EUR"
    assert b.total_state is ValueState.PRESENT
    assert b.position("X").amount == Decimal("40")
    assert b.position("X").currency == "USD"
    a = reconciler.effective().fin("A")
    assert a.total == Decimal("100.00")
    assert a.total_currency == "EUR"
    assert a.position("X").amount == Decimal("60.00")
    assert a.position("X").currency == "USD"


def test_same_correction_number_is_counted_once_even_if_resent():
    reconciler = make_reconciler()
    reconciler.submit(seat_correction())
    first = reconciler.submit(total_correction())
    repeat = reconciler.submit(total_correction())
    assert repeat.correction_id == first.correction_id
    assert repeat.retransmission
    assert len(reconciler.effective().corrections) == 2
    assert reconciler.effective().fin("B").total == Decimal("0")


def test_old_receipt_signed_after_correction_cannot_show_old_seat():
    reconciler = make_reconciler()
    reconciler.submit(seat_correction())
    receipt = Receipt.table("OLD", positions={("A", "X"): "60", ("B", "X"): "0"})
    check = reconciler.check_receipt(receipt, require_after="C1")
    assert not check.ok
    assert check.findings[0].code == FindingCode.RECEIPT_CONFLICT.value
    assert "B:X" in check.findings[0].message


def test_reopen_any_signed_version_returns_original_values_and_line_ranges():
    reconciler = make_reconciler()
    reconciler.submit(seat_correction())
    reopened = reconciler.reopen("v1")
    a = next(fin for fin in reopened.fins if fin.external_id == "A")
    b = next(fin for fin in reopened.fins if fin.external_id == "B")
    assert a.total == Decimal("100.00")
    assert a.total_currency == "EUR"
    assert a.fin_line_range == LineRange(1, 8)
    assert a.positions[0].line_range == LineRange(5, 7)
    assert a.positions[0].amount == Decimal("60.00")
    assert b.fin_line_range == LineRange(9, 15)
    assert b.hold is None
    assert b.positions[0].amount == Decimal("0.00")
    assert b.positions[0].currency == "USD"


def test_report_is_offline_and_includes_reopened_ranges():
    reconciler = make_reconciler()
    reconciler.submit(seat_correction())
    report = reconciler.report(version_id="v1")
    assert report["versions"][0]["version_id"] == "v1"
    assert report["reopened"]["fins"][0]["line_range"] == {"start": 1, "end": 8}
    assert report["reopened"]["fins"][0]["positions"][0]["line_range"] == {"start": 5, "end": 7}


def test_conflicting_duplicate_correction_number_is_reported():
    reconciler = make_reconciler()
    reconciler.submit(seat_correction())
    reconciler.submit(total_correction())
    change = Correction(
        "C2",
        "FIN",
        amount=Decimal("25"),
        currency="EUR",
        target="B",
        approved_level="FIN",
    )
    decision = reconciler.submit(change)
    assert not decision.applied
    assert decision.retransmission
    assert any(f.code == FindingCode.DUPLICATE_CORRECTION_CONFLICT.value
               for f in reconciler.conflicts())


def test_correction_with_currency_mismatch_is_not_applied():
    reconciler = make_reconciler()
    wrong = Correction(
        "C3",
        "SUBBAL",
        amount=Decimal("40"),
        currency="EUR",
        target="B",
        position_id="X",
        approved_level="SUBBAL",
    )
    decision = reconciler.submit(wrong)
    assert not decision.applied
    assert any(f.code == FindingCode.CURRENCY_MISMATCH.value
               for f in decision.findings)


def test_local_archive_file_is_parsed_offline():
    path = os.path.join(os.path.dirname(__file__), "messages", "mt535_two_fins.txt")
    fragment = parse_mt535_file(path)
    assert fragment.path == path
    assert [fin.external_id for fin in fragment.fins] == ["A", "B"]
    a, b = fragment.fins
    assert a.total == Decimal("100.00")
    assert a.total_currency == "EUR"
    assert a.position_amount("X") == Decimal("60.00")
    assert b.total_state is ValueState.ABSENT
    assert b.position_amount("X") == Decimal("0.00")


def test_signed_file_version_reopens_with_original_ranges():
    path = os.path.join(os.path.dirname(__file__), "messages", "mt535_two_fins.txt")
    reconciler = HoldingsReconciler()
    version = reconciler.sign(path=path, version_id="file")
    assert version is not None
    reopened = reconciler.reopen("file")
    a, b = reopened.fins
    assert a.line_range == LineRange(1, 8)
    assert a.positions[0].line_range == LineRange(5, 7)
    assert a.source_text.startswith(":16R:FIN")
    assert b.line_range == LineRange(9, 15)
    assert b.positions[0].line_range == LineRange(12, 14)


def test_single_seat_reissue_does_not_erase_original_total():
    reconciler = HoldingsReconciler()
    reconciler.sign(ORIGINAL, version_id="v1")
    b_seat_only = """\
:16R:FIN
:20C::FIN//B
:35B:ISIN DE0000000001|/DE/ETF|SAMPLE PRODUCT
:16R:SUBBAL//X
:19A::HOLD//USD40,00
:16S:SUBBAL
:16S:FIN
-}
"""
    reconciler.sign(b_seat_only, version_id="v2")
    b = reconciler.effective().fin("B")
    assert b.total_state is ValueState.ABSENT
    assert b.position("X").amount == Decimal("40")
    assert b.position("X").currency == "USD"


def test_single_seat_reissue_keeps_previously_reported_total():
    reconciler = HoldingsReconciler()
    reconciler.sign(
        ":16R:FIN\n:20C::FIN//B\n:35B:ISIN X|/P|P\n:19A::HOLD//EUR5,00\n"
        ":16R:SUBBAL//X\n:19A::HOLD//USD0,00\n:16S:SUBBAL\n:16S:FIN\n-}\n",
        version_id="v1",
    )
    reconciler.sign(
        ":16R:FIN\n:20C::FIN//B\n:35B:ISIN X|/P|P\n"
        ":16R:SUBBAL//X\n:19A::HOLD//USD40,00\n:16S:SUBBAL\n:16S:FIN\n-}\n",
        version_id="v2",
    )
    b = reconciler.effective().fin("B")
    assert b.total == Decimal("5.00")
    assert b.total_currency == "EUR"
    assert b.position("X").amount == Decimal("40")

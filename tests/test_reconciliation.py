from decimal import Decimal

import pytest

from fints.reconciliation import (
    BankEntry,
    EntryKind,
    EntryVolume,
    LedgerEvent,
    ReceiptRegistry,
    ReconciliationError,
    ReconciliationLedger,
    Reservation,
    ReservationState,
    ReversalTarget,
    VoucherState,
)


def make_entry(entry_id, occurrence, kind, amount, volume=EntryVolume.BOOKED, period='P1',
               print_number=None, groups=(), targets=()):
    return BankEntry(
        entry_id=entry_id,
        occurrence_key=occurrence,
        kind=kind,
        amount=Decimal(amount),
        volume=volume,
        period_id=period,
        print_number=print_number,
        allowed_groups=tuple(tuple(group) for group in groups),
        reversal_targets=targets,
        evidence_id=entry_id,
    )


def build_ledger():
    return ReconciliationLedger(
        [
            Reservation('A', 4, 'ORIG-A'),
            Reservation('B', 6, 'ORIG-B'),
            Reservation('C', 10, 'ORIG-C'),
        ],
        opening_booked_balance=100,
    )


def test_full_business_scenario():
    """The A/B/C = 4/6/10 scenario described in the requirements, end to end."""
    registry = ReceiptRegistry()
    ledger = build_ledger()

    # First cover of 10 may cover A+B or C; booked money does not move for
    # original open reservations, only availability changes (100 -> 90).
    first_cover = registry.add_entry(make_entry(
        'E1', 'O1', EntryKind.COVER, 10, period='P1', print_number='PN-1',
        groups=(('A', 'B'), ('C',)),
    ))
    ledger.match_cover(first_cover, ('A', 'B'), 'EV-E1', 'P1')
    ledger.apply(first_cover, 'P1')
    assert ledger.booked_balance == Decimal(100)
    assert ledger.available_balance() == Decimal(90)
    assert [r.reservation_id for r in ledger.open_reservations()] == ['C']

    # One return of 6 names B and is approved to restore B. It physically
    # arrives twice, but the bank verified both lines as one occurrence.
    target = (ReversalTarget('E1', ('B',), restore_reservation=True),)
    return_voucher = registry.add_entry(
        make_entry('E2', 'O2', EntryKind.RETURN, 6, period='P2', print_number='PN-9', targets=target)
    )
    duplicate = registry.add_entry(
        make_entry('E3', 'O2', EntryKind.RETURN, 6, period='P2', print_number='PN-9', targets=target)
    )
    assert duplicate is return_voucher
    assert len(return_voucher.entries) == 2

    # One receipt, one money movement: booked 100 -> 106, open B+C = 16.
    event = ledger.apply(return_voucher, 'P2')
    assert isinstance(event, LedgerEvent)
    assert ledger.booked_balance == Decimal(106)
    assert ledger.open_total() == Decimal(16)
    assert ledger.available_balance() == Decimal(90)
    assert ledger.reservation('B').state == ReservationState.RESTORED
    assert first_cover.state == VoucherState.PARTIALLY_REVERSED

    # Early receipt reopened with evidence held at a later close.
    registry.reopen(first_cover.voucher_id, 'EV-NEW', 'P3')
    ledger.reopen(first_cover, 'EV-NEW', 'P3')
    assert ledger.reservation('A').state == ReservationState.OPEN
    # The later return's restoration of B must survive the cover rollback.
    assert ledger.reservation('B').state == ReservationState.RESTORED
    ledger.match_cover(first_cover, ('A', 'B'), 'EV-NEW', 'P3')

    # B genuinely booked again as a separate cover (6): restored money leaves.
    real_recovery = registry.add_entry(
        make_entry('E4', 'O4', EntryKind.COVER, 6, period='P4', groups=(('B',),))
    )
    ledger.match_cover(real_recovery, ('B',), 'EV-E4', 'P4')
    ledger.apply(real_recovery, 'P4')
    assert ledger.booked_balance == Decimal(100)

    # Re-applying the reopened first cover must not claim B again; it skips the
    # already-recovered reservation and only re-claims A. Open total -> 10.
    ledger.apply(first_cover, 'P3')
    assert first_cover.skipped_reservations == ('B',)
    assert first_cover.matched_reservations == ('A',)
    assert ledger.open_total() == Decimal(10)
    assert ledger.available_balance() == Decimal(90)

    # A genuine second return with the same print number, no restore approval.
    second_return = registry.add_entry(make_entry(
        'E5', 'O5', EntryKind.RETURN, 6, period='P5', print_number='PN-9',
        targets=(ReversalTarget('E4', ('B',), restore_reservation=False),),
    ))
    assert second_return.voucher_id != return_voucher.voucher_id
    ledger.apply(second_return, 'P5')
    assert ledger.booked_balance == Decimal(106)
    assert ledger.available_balance() == Decimal(96)
    # Without an approved restoration B stays consumed (not open again).
    assert ledger.reservation('B').state == ReservationState.CONSUMED


def test_verified_duplicate_merges_but_print_number_reuse_stays_separate():
    registry = ReceiptRegistry()
    first = registry.add_entry(make_entry('L1', 'OCC-1', EntryKind.RETURN, 6, print_number='PN-9'))
    second = registry.add_entry(make_entry('L2', 'OCC-1', EntryKind.RETURN, 6, print_number='PN-9'))
    other = registry.add_entry(make_entry('L3', 'OCC-2', EntryKind.RETURN, 6, print_number='PN-9'))

    assert first is second
    assert len(registry.all_vouchers()) == 2
    assert other.voucher_id != first.voucher_id
    assert {v.voucher_id for v in registry.find_by_print_number('PN-9')} == {
        first.voucher_id, other.voucher_id
    }


def test_same_occurrence_with_contradicting_amount_rejected():
    registry = ReceiptRegistry()
    registry.add_entry(make_entry('L1', 'OCC-1', EntryKind.RETURN, 6))
    with pytest.raises(ReconciliationError, match='contradicts voucher'):
        registry.add_entry(make_entry('L2', 'OCC-1', EntryKind.RETURN, 7))


def test_physical_entry_ingested_twice_rejected():
    registry = ReceiptRegistry()
    registry.add_entry(make_entry('L1', 'OCC-1', EntryKind.COVER, 6))
    with pytest.raises(ReconciliationError, match='ingested twice'):
        registry.add_entry(make_entry('L1', 'OCC-2', EntryKind.COVER, 6))


def test_cover_must_use_an_allowed_group_and_full_amount():
    ledger = build_ledger()
    registry = ReceiptRegistry()
    voucher = registry.add_entry(make_entry(
        'E1', 'O1', EntryKind.COVER, 10, groups=(('A', 'B'), ('C',))
    ))
    with pytest.raises(ReconciliationError, match='not an allowed group'):
        ledger.match_cover(voucher, ('A',), 'EV', 'P1')
    with pytest.raises(ReconciliationError, match='sums to'):
        ledger.match_cover(
            registry.add_entry(make_entry('E2', 'O2', EntryKind.COVER, 10, groups=(('A',), ('B',)))),
            ('A',), 'EV', 'P1',
        )


def test_consumed_reservation_cannot_be_claimed_again():
    ledger = build_ledger()
    registry = ReceiptRegistry()
    first = registry.add_entry(make_entry('E1', 'O1', EntryKind.COVER, 4, groups=(('A',),)))
    ledger.match_cover(first, ('A',), 'EV', 'P1')
    ledger.apply(first, 'P1')

    second = registry.add_entry(make_entry('E2', 'O2', EntryKind.COVER, 4, groups=(('A',),)))
    with pytest.raises(ReconciliationError, match='already been used'):
        ledger.match_cover(second, ('A',), 'EV', 'P1')


def test_partial_return_only_touches_named_source():
    ledger = build_ledger()
    registry = ReceiptRegistry()
    cover = registry.add_entry(make_entry(
        'E1', 'O1', EntryKind.COVER, 10, groups=(('A', 'B'), ('C',))
    ))
    ledger.match_cover(cover, ('A', 'B'), 'EV', 'P1')
    ledger.apply(cover, 'P1')

    partial = registry.add_entry(make_entry(
        'R1', 'OR', EntryKind.RETURN, 4,
        targets=(ReversalTarget('E1', ('A',), restore_reservation=True),),
    ))
    ledger.apply(partial, 'P2')
    assert ledger.reservation('A').state == ReservationState.RESTORED
    assert ledger.reservation('B').state == ReservationState.CONSUMED
    assert cover.state == VoucherState.PARTIALLY_REVERSED
    assert ledger.booked_balance == Decimal(104)


def test_return_without_restore_keeps_reservation_consumed():
    ledger = build_ledger()
    registry = ReceiptRegistry()
    cover = registry.add_entry(make_entry('E1', 'O1', EntryKind.COVER, 4, groups=(('A',),)))
    ledger.match_cover(cover, ('A',), 'EV', 'P1')
    ledger.apply(cover, 'P1')

    ret = registry.add_entry(make_entry(
        'R1', 'OR', EntryKind.RETURN, 4,
        targets=(ReversalTarget('E1', ('A',), restore_reservation=False),),
    ))
    ledger.apply(ret, 'P2')
    assert ledger.reservation('A').state == ReservationState.CONSUMED
    assert ledger.booked_balance == Decimal(104)
    # No restoration means the source cover is not flagged as reversed.
    assert cover.state == VoucherState.BOOKED


def test_return_naming_unknown_source_rejected():
    ledger = build_ledger()
    registry = ReceiptRegistry()
    ret = registry.add_entry(make_entry(
        'R1', 'OR', EntryKind.RETURN, 4,
        targets=(ReversalTarget('GHOST', ('A',), restore_reservation=True),),
    ))
    with pytest.raises(ReconciliationError, match='unknown source entry'):
        ledger.apply(ret, 'P2')


def test_pending_voucher_does_not_move_booked_balance():
    ledger = build_ledger()
    registry = ReceiptRegistry()
    pending = registry.add_entry(make_entry(
        'E1', 'O1', EntryKind.COVER, 4, volume=EntryVolume.PENDING, groups=(('A',),)
    ))
    assert registry.pending_vouchers() == [pending]
    ledger.match_cover(pending, ('A',), 'EV', 'P1')
    with pytest.raises(ReconciliationError, match='only pending'):
        ledger.apply(pending, 'P1')
    assert ledger.booked_balance == Decimal(100)


def test_pending_promoted_to_booked_keeps_one_voucher():
    ledger = build_ledger()
    registry = ReceiptRegistry()
    pending = registry.add_entry(make_entry(
        'E1', 'O1', EntryKind.COVER, 4, volume=EntryVolume.PENDING, groups=(('A',),)
    ))
    booked = registry.add_entry(make_entry(
        'E2', 'O1', EntryKind.COVER, 4, volume=EntryVolume.BOOKED, groups=(('A',),)
    ))
    assert booked is pending
    assert len(registry.all_vouchers()) == 1
    assert registry.booked_vouchers() == [pending]


def test_reservation_trace_shows_original_reference_and_every_reuse():
    ledger = build_ledger()
    registry = ReceiptRegistry()
    cover = registry.add_entry(make_entry('E1', 'O1', EntryKind.COVER, 4, groups=(('A',),)))
    ledger.match_cover(cover, ('A',), 'EV', 'P1')
    ledger.apply(cover, 'P1')
    ret = registry.add_entry(make_entry(
        'R1', 'OR', EntryKind.RETURN, 4,
        targets=(ReversalTarget('E1', ('A',), restore_reservation=True),),
    ))
    ledger.apply(ret, 'P2')

    trace = ledger.trace_reservation('A')
    assert trace.original_reference == 'ORIG-A'
    assert trace.state == ReservationState.RESTORED
    assert [use.kind for use in trace.uses] == [EntryKind.COVER, EntryKind.RETURN]
    assert [use.voucher_id for use in trace.uses] == [cover.voucher_id, ret.voucher_id]


def test_reopen_rolls_back_money_and_state_and_allows_redecision():
    ledger = build_ledger()
    registry = ReceiptRegistry()
    cover = registry.add_entry(make_entry(
        'E1', 'O1', EntryKind.COVER, 10, groups=(('A', 'B'), ('C',))
    ))
    ledger.match_cover(cover, ('A', 'B'), 'EV', 'P1')
    ledger.apply(cover, 'P1')
    assert ledger.reservation('A').state == ReservationState.CONSUMED

    registry.reopen(cover.voucher_id, 'EV2', 'P2')
    ledger.reopen(cover, 'EV2', 'P2')
    assert ledger.reservation('A').state == ReservationState.OPEN
    assert ledger.reservation('B').state == ReservationState.OPEN
    assert cover.state == VoucherState.REOPENED
    # No prior restoration: nothing binds the re-decision, either allowed group.
    assert cover.required_reservations == ()

    # Re-decide onto the other allowed group C; reopening frees the choice.
    ledger.match_cover(cover, ('C',), 'EV2', 'P2')
    ledger.apply(cover, 'P2')
    assert ledger.reservation('C').state == ReservationState.CONSUMED
    assert ledger.reservation('A').state == ReservationState.OPEN


def test_reopened_voucher_cannot_drop_a_required_restored_reservation():
    ledger = build_ledger()
    registry = ReceiptRegistry()
    cover = registry.add_entry(make_entry(
        'E1', 'O1', EntryKind.COVER, 10, groups=(('A', 'B'), ('C',))
    ))
    ledger.match_cover(cover, ('A', 'B'), 'EV', 'P1')
    ledger.apply(cover, 'P1')
    ret = registry.add_entry(make_entry(
        'R1', 'OR', EntryKind.RETURN, 6,
        targets=(ReversalTarget('E1', ('B',), restore_reservation=True),),
    ))
    ledger.apply(ret, 'P2')
    ledger.reopen(cover, 'EV2', 'P3')
    # ('C',) is an allowed group but drops the restored B, which is mandatory.
    with pytest.raises(ReconciliationError, match='must still cover'):
        ledger.match_cover(cover, ('C',), 'EV2', 'P3')


def test_snapshot_exposes_balances_and_full_traces():
    ledger = build_ledger()
    registry = ReceiptRegistry()
    cover = registry.add_entry(make_entry('E1', 'O1', EntryKind.COVER, 4, groups=(('A',),)))
    ledger.match_cover(cover, ('A',), 'EV', 'P1')
    ledger.apply(cover, 'P1')

    snapshot = ledger.snapshot()
    assert snapshot.booked_balance == Decimal(100)
    assert snapshot.available_balance == Decimal(84)
    assert {r.reservation_id for r in snapshot.open_reservations} == {'B', 'C'}
    assert set(snapshot.traces) == {'A', 'B', 'C'}
    assert snapshot.traces['A'].state == ReservationState.CONSUMED

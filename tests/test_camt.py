from decimal import Decimal

import pytest

from fints.camt import CamtParser
from fints.reconciliation import (
    EntryKind,
    EntryVolume,
    ReceiptRegistry,
    ReconciliationError,
    ReconciliationLedger,
    Reservation,
    ReservationState,
    VoucherState,
)

NS = 'urn:iso:std:iso:20022:tech:xsd:camt.053.001.02'


def ntry_xml(entry_id, occurrence, amount, credit_debit, booking_date,
             remittance=None, original_entry_ref=None, document_number=None):
    remit = ''
    if document_number:
        remit += '<RmtInf><Strd><RfrdDocInf><RfrdDocNb>{}</RfrdDocNb></RfrdDocInf></Strd></RmtInf>'.format(
            document_number
        )
    elif remittance:
        remit += '<RmtInf><Ustrd>{}</Ustrd></RmtInf>'.format(remittance)
    return_info = ''
    if original_entry_ref:
        return_info = (
            '<RtrInf><OrgnlNtryRef>{ref}</OrgnlNtryRef>'
            '<Rsn><Cd>AC04</Cd></Rsn></RtrInf>'
        ).format(ref=original_entry_ref)
    return (
        '<Ntry>'
        '<NtryRef>{eid}</NtryRef>'
        '<Amt Ccy="EUR">{amt}</Amt>'
        '<CdtDbtInd>{cd}</CdtDbtInd>'
        '<BookgDt><Dt>{date}</Dt></BookgDt>'
        '<NtryDtls><TxDtls>'
        '<Refs><AcctSvcrRef>{occ}</AcctSvcrRef></Refs>'
        '{ret}{remit}'
        '</TxDtls></NtryDtls>'
        '</Ntry>'
    ).format(eid=entry_id, occ=occurrence, amt=amount, cd=credit_debit,
             date=booking_date, ret=return_info, remit=remit)


def document_xml(body_element, statement_element, *entries):
    return (
        '<Document xmlns="{ns}"><{body}><GrpHdr><MsgId>M1</MsgId></GrpHdr>'
        '<{stmt}><Id>S1</Id>{entries}</{stmt}></{body}></Document>'
    ).format(
        ns=NS, body=body_element, stmt=statement_element,
        entries=''.join(entries),
    )


def booked_document(*entries):
    return document_xml('BkToCstmrStmt', 'Stmt', *entries)


def pending_document(*entries):
    return document_xml('BkToCstmrAcctRpt', 'Rpt', *entries)


def test_booked_and_pending_volumes_map_to_correct_family():
    parser = CamtParser()
    booked = parser.parse_volume(
        booked_document(ntry_xml('E1', 'O1', '10.00', 'CRDT', '2026-12-01', 'PN-1')),
        period_id='P1',
    )
    pending = parser.parse_volume(
        pending_document(ntry_xml('E2', 'O2', '5.00', 'CRDT', '2026-12-02', 'PN-2')),
        period_id='P2',
    )
    assert booked[0].volume == EntryVolume.BOOKED
    assert booked[0].kind == EntryKind.COVER
    assert booked[0].amount == Decimal('10.00')
    assert booked[0].occurrence_key == 'O1'
    assert booked[0].print_number == 'PN-1'
    assert booked[0].booking_date == '2026-12-01'
    assert pending[0].volume == EntryVolume.PENDING


def test_return_entry_classified_and_reversal_target_built():
    parser = CamtParser(
        reservation_resolver=lambda data: ('B',),
        restore_approvals={'O2'},
    )
    entries = parser.parse_volume(
        booked_document(ntry_xml('R1', 'O2', '6.00', 'CRDT', '2026-12-03',
                                 remittance='PN-9', original_entry_ref='E1')),
        period_id='P2',
    )
    entry = entries[0]
    assert entry.kind == EntryKind.RETURN
    assert len(entry.reversal_targets) == 1
    target = entry.reversal_targets[0]
    assert target.source_entry_id == 'E1'
    assert target.reservation_ids == ('B',)
    assert target.restore_reservation is True


def test_return_without_restore_approval_is_not_restoring():
    parser = CamtParser(
        reservation_resolver=lambda data: ('B',),
        restore_approvals=set(),
    )
    entries = parser.parse_volume(
        booked_document(ntry_xml('R5', 'O5', '6.00', 'CRDT', '2026-12-05',
                                 remittance='PN-9', original_entry_ref='E4')),
        period_id='P5',
    )
    assert entries[0].reversal_targets[0].restore_reservation is False


def test_debit_entry_is_rejected():
    parser = CamtParser()
    with pytest.raises(ReconciliationError, match='Debit entry'):
        parser.parse_volume(
            booked_document(ntry_xml('D1', 'OD', '3.00', 'DBIT', '2026-12-01')),
            period_id='P1',
        )


def test_not_a_camt_document_rejected():
    parser = CamtParser()
    with pytest.raises(ReconciliationError, match='Not a camt document'):
        parser.parse_volume('<SomethingElse/>', period_id='P1')


def test_end_to_end_multi_period_scenario_through_camt_xml():
    def allowed_groups(data):
        if data['occurrence_key'] == 'O1':
            return (('A', 'B'), ('C',))
        if data['occurrence_key'] == 'O4':
            return (('B',),)
        return ()

    def reservation_resolver(data):
        # The work-order layer knows which reservation a return names.
        return ('B',)

    parser = CamtParser(
        allowed_groups_resolver=allowed_groups,
        reservation_resolver=reservation_resolver,
        restore_approvals={'O2'},  # only the first return may restore B
    )

    volumes = [
        ('P1', booked_document(ntry_xml('E1', 'O1', '10.00', 'CRDT', '2026-12-01', 'PN-1'))),
        ('P2', booked_document(
            ntry_xml('E2', 'O2', '6.00', 'CRDT', '2026-12-02', 'PN-9', original_entry_ref='E1'),
            ntry_xml('E3', 'O2', '6.00', 'CRDT', '2026-12-02', 'PN-9', original_entry_ref='E1'),
        )),
        ('P4', booked_document(ntry_xml('E4', 'O4', '6.00', 'CRDT', '2026-12-04'))),
        ('P5', booked_document(
            ntry_xml('E5', 'O5', '6.00', 'CRDT', '2026-12-05', 'PN-9', original_entry_ref='E4'),
        )),
    ]

    registry = ReceiptRegistry()
    ledger = ReconciliationLedger(
        [Reservation('A', 4, 'ORIG-A'), Reservation('B', 6, 'ORIG-B'), Reservation('C', 10, 'ORIG-C')],
        opening_booked_balance=100,
    )

    period_entries = {
        period: parser.parse_volume(xml, period) for period, xml in volumes
    }

    # P1: first cover, A+B (the only interpretation consistent with B later
    # being named by a return).
    first_cover = registry.add_entry(period_entries['P1'][0])
    ledger.match_cover(first_cover, ('A', 'B'), 'EV-E1', 'P1')
    ledger.apply(first_cover, 'P1')
    assert ledger.available_balance() == Decimal(90)

    # P2: two physical lines verified as one occurrence -> one receipt.
    return_voucher = None
    for entry in period_entries['P2']:
        return_voucher = registry.add_entry(entry)
    assert len(return_voucher.entries) == 2
    ledger.apply(return_voucher, 'P2')
    assert ledger.booked_balance == Decimal(106)
    assert ledger.open_total() == Decimal(16)
    assert ledger.reservation('B').state == ReservationState.RESTORED

    # P3: reopen the early receipt with later evidence.
    registry.reopen(first_cover.voucher_id, 'EV-NEW', 'P3')
    ledger.reopen(first_cover, 'EV-NEW', 'P3')
    ledger.match_cover(first_cover, ('A', 'B'), 'EV-NEW', 'P3')

    # P4: genuine recovery of B.
    real_recovery = registry.add_entry(period_entries['P4'][0])
    ledger.match_cover(real_recovery, ('B',), 'EV-E4', 'P4')
    ledger.apply(real_recovery, 'P4')
    assert ledger.booked_balance == Decimal(100)

    # Re-apply reopened cover: B already recovered, only A re-claimed.
    ledger.apply(first_cover, 'P3')
    assert first_cover.skipped_reservations == ('B',)
    assert ledger.open_total() == Decimal(10)

    # P5: genuine second return with reused print number, no restore approval.
    second_return = registry.add_entry(period_entries['P5'][0])
    assert second_return.voucher_id != return_voucher.voucher_id
    assert {v.voucher_id for v in registry.find_by_print_number('PN-9')} == {
        return_voucher.voucher_id, second_return.voucher_id,
    }
    ledger.apply(second_return, 'P5')
    assert ledger.booked_balance == Decimal(106)
    assert ledger.available_balance() == Decimal(96)
    assert ledger.reservation('B').state == ReservationState.CONSUMED
    assert first_cover.state == VoucherState.BOOKED

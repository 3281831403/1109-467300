"""
Parse camt statement volumes into reconciliation bank entries.

Two camt message families are supported, matching the two FinTS fetch paths in
:class:`fints.client.FinTS3Client`:

* ``camt.053`` -- end-of-day booked statements (``BkToCstmrStmt``), mapped to
  :data:`fints.reconciliation.EntryVolume.BOOKED`.
* ``camt.052`` -- intraday account reports (``BkToCstmrAcctRpt``), mapped to
  :data:`fints.reconciliation.EntryVolume.PENDING`.

A bank can deliver several documents over several periods. The parser never
de-duplicates itself: every physical ``Ntry`` becomes one :class:`BankEntry`,
and the :class:`~fints.reconciliation.ReceiptRegistry` decides which lines are
verified re-reports of one occurrence. Equal amounts and print numbers alone
never identify an occurrence.
"""

import xml.etree.ElementTree as ET
from decimal import Decimal
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from fints.reconciliation import (
    BankEntry,
    EntryKind,
    EntryVolume,
    ReconciliationError,
    ReversalTarget,
)

CAMT_053_ROOT = 'BkToCstmrStmt'
CAMT_052_ROOT = 'BkToCstmrAcctRpt'

ReservationResolver = Callable[[dict], Optional[Sequence[str]]]
PrintNumberExtractor = Callable[[dict], Optional[str]]
AllowedGroupsResolver = Callable[[dict], Tuple[Tuple[str, ...], ...]]


def _localname(tag: str) -> str:
    return tag.split('}', 1)[1] if '}' in tag else tag


def _findall(node: ET.Element, path: str) -> List[ET.Element]:
    """Descendants whose local-name path matches, ignoring the camt namespace.

    The first path element may sit at any depth below ``node``; the remaining
    elements must form a strict parent/child chain beneath it. ElementTree's
    restricted XPath cannot express local-name predicates, hence the manual
    walk.
    """
    if node is None:
        return []
    names = [part for part in path.split('/') if part and part != './/']
    if not names:
        return []
    results: List[ET.Element] = []

    def follow_chain(element: ET.Element, index: int) -> List[ET.Element]:
        name = names[index]
        matched = [child for child in list(element) if _localname(child.tag) == name]
        if index == len(names) - 1:
            return matched
        chained: List[ET.Element] = []
        for child in matched:
            chained.extend(follow_chain(child, index + 1))
        return chained

    def descend(element: ET.Element) -> None:
        for child in list(element):
            if _localname(child.tag) == names[0]:
                if len(names) == 1:
                    results.append(child)
                else:
                    results.extend(follow_chain(child, 1))
            descend(child)

    descend(node)
    return results


def _find(node: ET.Element, path: str) -> Optional[ET.Element]:
    matches = _findall(node, path)
    return matches[0] if matches else None


def _text(node: Optional[ET.Element], path: str) -> Optional[str]:
    found = _find(node, path)
    if found is None or found.text is None:
        return None
    value = found.text.strip()
    return value or None


def _all_text(node: Optional[ET.Element], path: str) -> List[str]:
    return [found.text.strip() for found in _findall(node, path) if found.text and found.text.strip()]


def default_print_number_extractor(entry_data: dict) -> Optional[str]:
    """Print number from the referenced document number, else free-text remit."""
    referenced = entry_data['refs'].get('referred_document_number')
    if referenced:
        return referenced
    remittance = entry_data.get('remittance') or []
    return remittance[0] if remittance else None


def default_reservation_resolver(entry_data: dict) -> Optional[Sequence[str]]:
    """Placeholder resolver: camt alone does not know work-order reservations.

    Applications know which reservation ids a return names (typically encoded
    in the remittance information) and inject their own resolver. The default
    therefore claims nothing.
    """
    return None


class CamtParser:
    """Turns camt XML documents into :class:`BankEntry` lists."""

    def __init__(self,
                 print_number_extractor: PrintNumberExtractor = None,
                 reservation_resolver: ReservationResolver = None,
                 allowed_groups_resolver: AllowedGroupsResolver = None,
                 restore_approvals: Iterable[str] = None):
        self.print_number_extractor = print_number_extractor or default_print_number_extractor
        self.reservation_resolver = reservation_resolver or default_reservation_resolver
        # Work-order policy is not carried in camt; the application supplies
        # which reservation groups an entry is allowed to cover.
        self.allowed_groups_resolver = allowed_groups_resolver
        # Occurrence keys whose returns were explicitly approved to restore
        # the original reservations (准予恢复).
        self.restore_approvals = set(restore_approvals or ())

    def parse_volumes(self, documents: Iterable[Tuple[bytes, str, Optional[EntryVolume]]]) -> List[BankEntry]:
        """Parse many ``(xml_document, period_id, volume)`` tuples in order."""
        entries: List[BankEntry] = []
        for xml_document, period_id, volume in documents:
            entries.extend(self.parse_volume(xml_document, period_id, volume))
        return entries

    def parse_volume(self, xml_document, period_id: str,
                     volume: Optional[EntryVolume] = None) -> List[BankEntry]:
        if isinstance(xml_document, str):
            xml_document = xml_document.encode('utf-8')
        root = ET.fromstring(xml_document)
        root_name = _localname(root.tag)
        if root_name != 'Document':
            raise ReconciliationError('Not a camt document: root element is {}'.format(root_name))
        body = root[0]
        body_name = _localname(body.tag)
        if volume is None:
            volume = self._volume_for_body(body_name)
        elif body_name not in (CAMT_053_ROOT, CAMT_052_ROOT):
            raise ReconciliationError('Unsupported camt body element: {}'.format(body_name))

        statement_nodes = _findall(body, 'Stmt') or _findall(body, 'Rpt')
        entries: List[BankEntry] = []
        for statement in statement_nodes:
            statement_id = _text(statement, 'Id') or period_id
            for index, ntry in enumerate(_findall(statement, 'Ntry')):
                entries.append(self._parse_entry(ntry, statement_id, index, period_id, volume))
        return entries

    @staticmethod
    def _volume_for_body(body_name: str) -> EntryVolume:
        if body_name == CAMT_053_ROOT:
            return EntryVolume.BOOKED
        if body_name == CAMT_052_ROOT:
            return EntryVolume.PENDING
        raise ReconciliationError('Unsupported camt body element: {}'.format(body_name))

    def _parse_entry(self, ntry: ET.Element, statement_id: str, index: int,
                     period_id: str, volume: EntryVolume) -> BankEntry:
        ntry_ref = _text(ntry, 'NtryRef')
        entry_id = ntry_ref or '{}-{}'.format(statement_id, index + 1)

        amount_node = _find(ntry, 'Amt')
        if amount_node is None:
            raise ReconciliationError('Entry {} has no amount'.format(entry_id))
        amount = Decimal(amount_node.text)
        credit_debit = _text(ntry, 'CdtDbtInd')
        if credit_debit not in ('CRDT', 'DBIT'):
            raise ReconciliationError('Entry {} has invalid CdtDbtInd {!r}'.format(entry_id, credit_debit))

        tx_details = _find(ntry, 'NtryDtls/TxDtls')
        if tx_details is None:
            tx_details = ntry
        refs = self._collect_refs(ntry, tx_details)
        occurrence_key = refs.get('account_servicer_reference') or ntry_ref
        if not occurrence_key:
            raise ReconciliationError('Entry {} has no occurrence reference'.format(entry_id))

        return_info = self._collect_return_info(ntry, tx_details)
        if credit_debit == 'DBIT':
            raise ReconciliationError(
                'Debit entry {} cannot be reconciled as a cover/return receipt'.format(entry_id)
            )
        kind = EntryKind.RETURN if return_info else EntryKind.COVER

        entry_data = {
            'entry_id': entry_id,
            'occurrence_key': occurrence_key,
            'amount': amount,
            'refs': refs,
            'remittance': _all_text(tx_details, 'RmtInf/Ustrd') + _all_text(ntry, 'NtryDtls/RmtInf/Ustrd'),
            'return_info': return_info,
            'booking_date': _text(ntry, 'BookgDt/Dt') or _text(ntry, 'ValDt/Dt'),
            'additional_info': _all_text(ntry, 'AddtlNtryInf'),
        }
        print_number = self.print_number_extractor(entry_data)
        allowed_groups = (
            self.allowed_groups_resolver(entry_data) if self.allowed_groups_resolver else ()
        )

        reversal_targets = ()
        if kind == EntryKind.RETURN:
            reversal_targets = self._build_reversal_targets(entry_data, occurrence_key)

        return BankEntry(
            entry_id=entry_id,
            occurrence_key=occurrence_key,
            kind=kind,
            amount=amount,
            volume=volume,
            period_id=period_id,
            print_number=print_number,
            booking_date=entry_data['booking_date'],
            allowed_groups=tuple(allowed_groups),
            reversal_targets=reversal_targets,
            evidence_id=entry_id,
        )

    @staticmethod
    def _collect_refs(ntry: ET.Element, tx_details: ET.Element) -> Dict[str, Optional[str]]:
        refs_node = _find(tx_details, 'Refs')
        return {
            'entry_reference': _text(ntry, 'NtryRef'),
            'account_servicer_reference': _text(refs_node, 'AcctSvcrRef'),
            'end_to_end_id': _text(refs_node, 'EndToEndId'),
            'payment_information_id': _text(refs_node, 'PmtInfId'),
            'referred_document_number': _text(tx_details, 'RmtInf/Strd/RfrdDocInf/RfrdDocNb'),
        }

    @staticmethod
    def _collect_return_info(ntry: ET.Element, tx_details: ET.Element) -> Dict[str, Optional[str]]:
        return_node = _find(tx_details, 'RtrInf')
        if return_node is None:
            return_node = _find(ntry, 'RtrInf')
        if return_node is None:
            return {}
        return {
            'original_entry_reference': (
                _text(return_node, 'OrgnlNtryRef')
                or _text(return_node, 'OrgnlEndToEndId')
                or _text(return_node, 'OrgnlTxId')
                or _text(return_node, 'OrgnlMsgId')
            ),
            'reason_code': _text(return_node, 'Rsn/Cd'),
            'additional_information': ' '.join(_all_text(return_node, 'AddtlInf')),
        }

    def _build_reversal_targets(self, entry_data: dict,
                                occurrence_key: str) -> Tuple[ReversalTarget, ...]:
        source_entry_id = entry_data['return_info'].get('original_entry_reference')
        reservation_ids = self.reservation_resolver(entry_data)
        if not source_entry_id or not reservation_ids:
            return ()
        return (ReversalTarget(
            source_entry_id=source_entry_id,
            reservation_ids=tuple(reservation_ids),
            restore_reservation=occurrence_key in self.restore_approvals,
        ),)

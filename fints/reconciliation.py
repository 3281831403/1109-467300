"""
Receipt (voucher) reconciliation against camt statement volumes.

This module solves a reconciliation problem that literal de-duplication cannot
handle: the same bank return slip can be delivered twice as two physical lines
while still being one verified occurrence, whereas a later slip with the same
amount and the same print number can be a genuinely separate occurrence.

The design therefore distinguishes three layers:

1. ``BankEntry`` -- one physical line as it appears in a camt volume
   (camt.053 booked or camt.052 pending), tagged with the period/volume it was
   received in and the bank-verified *occurrence key* it belongs to.
2. ``ReceiptVoucher`` -- one logical receipt (回执). Entries are merged into a
   voucher only when the bank has verified them as the same occurrence
   (``occurrence_key``). The print number is never a unique key.
3. ``ReconciliationLedger`` -- applies vouchers to the funds reservations
   (原预留). A cover entry may settle one whole work-order allowed group of
   reservations; a reservation that has already been consumed cannot be
   claimed again. Returns only touch the entry sources they actually name, and
   a reservation returns to the open (待结) state only when restoration was
   explicitly approved.

All state changes are event-sourced, so an early receipt can be reopened with
evidence received at a later close and the full state chain can be traced from
the original voucher.
"""

from dataclasses import dataclass, field
from decimal import Decimal
from enum import Enum
from typing import Dict, Iterable, List, Optional, Sequence, Tuple


def _as_decimal(amount) -> Decimal:
    if isinstance(amount, Decimal):
        return amount
    return Decimal(str(amount))


class EntryVolume(Enum):
    """Which camt family an entry was received in."""

    BOOKED = 'booked'    # camt.053, 已入账
    PENDING = 'pending'  # camt.052, 待入账


class EntryKind(Enum):
    COVER = 'cover'    # 入账: money covering reservations
    RETURN = 'return'  # 退回/冲回: money coming back, possibly reversing a cover


class ReservationState(Enum):
    OPEN = 'open'          # 原预留, waiting to be settled
    CONSUMED = 'consumed'  # settled by a cover voucher
    RESTORED = 'restored'  # re-opened after an approved return


class VoucherState(Enum):
    PENDING = 'pending'
    BOOKED = 'booked'
    PARTIALLY_REVERSED = 'partially_reversed'
    REVERSED = 'reversed'
    REOPENED = 'reopened'


class ReconciliationError(Exception):
    pass


@dataclass(frozen=True)
class ReversalTarget:
    """One source a return entry actually points at (partial reversal support).

    A return names the original cover entry (``source_entry_id``) and the
    specific reservations that are reversed. ``restore_reservation`` carries
    the explicit approval: without it the money comes back but the reservation
    does not become open again.
    """

    source_entry_id: str
    reservation_ids: Tuple[str, ...]
    restore_reservation: bool = False


@dataclass(frozen=True)
class BankEntry:
    """One physical line found in a camt booked or pending volume.

    ``occurrence_key`` is the bank-verified reference of the underlying
    occurrence. Two lines sharing it are a verified duplicate report (重报) and
    form a single receipt. Lines sharing only ``print_number`` are not merged.
    """

    entry_id: str
    occurrence_key: str
    kind: EntryKind
    amount: Decimal
    volume: EntryVolume
    period_id: str
    print_number: Optional[str] = None
    booking_date: Optional[str] = None
    allowed_groups: Tuple[Tuple[str, ...], ...] = ()
    reversal_targets: Tuple[ReversalTarget, ...] = ()
    evidence_id: Optional[str] = None
    duplicate_of: Optional[str] = None

    def __post_init__(self):
        if not isinstance(self.amount, Decimal):
            object.__setattr__(self, 'amount', _as_decimal(self.amount))
        if not isinstance(self.kind, EntryKind):
            object.__setattr__(self, 'kind', EntryKind(self.kind))
        if not isinstance(self.volume, EntryVolume):
            object.__setattr__(self, 'volume', EntryVolume(self.volume))


@dataclass
class VoucherEvent:
    seq: int
    description: str
    evidence_id: Optional[str]
    period_id: str


@dataclass
class ReceiptVoucher:
    """A logical receipt (回执) aggregating one or more physical bank lines."""

    voucher_id: str
    occurrence_key: str
    kind: EntryKind
    amount: Decimal
    print_numbers: List[str] = field(default_factory=list)
    entries: List[BankEntry] = field(default_factory=list)
    periods: List[str] = field(default_factory=list)
    state: VoucherState = VoucherState.PENDING
    matched_reservations: Tuple[str, ...] = ()
    # After reopening a cover voucher these reservations were RESTORED and are
    # expected to be re-covered: the re-match must include them, and if a real
    # recovery entry has consumed them first, the reopened voucher must not
    # claim them again.
    required_reservations: Tuple[str, ...] = ()
    # Required reservations that were already consumed elsewhere when the
    # reopened voucher was re-applied; they are not claimed again.
    skipped_reservations: Tuple[str, ...] = ()
    history: List[VoucherEvent] = field(default_factory=list)
    _event_seq: int = 0

    def record(self, description: str, evidence_id: Optional[str], period_id: str):
        self._event_seq += 1
        self.history.append(VoucherEvent(self._event_seq, description, evidence_id, period_id))

    @property
    def is_booked(self) -> bool:
        return any(entry.volume == EntryVolume.BOOKED for entry in self.entries)


class ReceiptRegistry:
    """Collects bank entries across multiple periods and camt volumes.

    Entries are grouped by the verified ``occurrence_key``, never by a literal
    (amount, print number) pair, so duplicate reports merge while reused print
    numbers stay separate receipts.
    """

    def __init__(self):
        self._vouchers: Dict[str, ReceiptVoucher] = {}
        self._occurrence_index: Dict[str, str] = {}
        self._entry_ids: set = set()

    def add_entry(self, entry: BankEntry) -> ReceiptVoucher:
        if entry.entry_id in self._entry_ids:
            raise ReconciliationError('Physical entry {} ingested twice'.format(entry.entry_id))
        self._entry_ids.add(entry.entry_id)

        existing_id = self._occurrence_index.get(entry.occurrence_key)
        if existing_id is None:
            voucher = ReceiptVoucher(
                voucher_id='V-{}'.format(entry.occurrence_key),
                occurrence_key=entry.occurrence_key,
                kind=entry.kind,
                amount=entry.amount,
            )
            self._vouchers[voucher.voucher_id] = voucher
            self._occurrence_index[entry.occurrence_key] = voucher.voucher_id
        else:
            voucher = self._vouchers[existing_id]
            if voucher.kind != entry.kind or voucher.amount != entry.amount:
                raise ReconciliationError(
                    'Entry {} claims verified occurrence {} but contradicts voucher {} '
                    '(kind/amount mismatch)'.format(entry.entry_id, entry.occurrence_key, voucher.voucher_id)
                )

        voucher.entries.append(entry)
        if entry.print_number and entry.print_number not in voucher.print_numbers:
            voucher.print_numbers.append(entry.print_number)
        if entry.period_id and entry.period_id not in voucher.periods:
            voucher.periods.append(entry.period_id)

        if entry.volume == EntryVolume.BOOKED:
            if voucher.state != VoucherState.REOPENED:
                voucher.state = VoucherState.BOOKED
        elif voucher.state == VoucherState.PENDING:
            pass

        voucher.record(
            '{} line {} received in {} volume of period {}'.format(
                'Duplicate' if len(voucher.entries) > 1 else 'First',
                entry.entry_id,
                entry.volume.value,
                entry.period_id,
            ),
            entry.evidence_id,
            entry.period_id,
        )
        return voucher

    def reopen(self, voucher_id: str, evidence_id: str, period_id: str) -> ReceiptVoucher:
        """Reopen an earlier receipt based on evidence held at close."""
        voucher = self.get(voucher_id)
        voucher.state = VoucherState.REOPENED
        voucher.record('Voucher reopened on evidence {}'.format(evidence_id), evidence_id, period_id)
        return voucher

    def get(self, voucher_id: str) -> ReceiptVoucher:
        try:
            return self._vouchers[voucher_id]
        except KeyError:
            raise ReconciliationError('Unknown voucher: {}'.format(voucher_id))

    def find_occurrence(self, occurrence_key: str) -> Optional[ReceiptVoucher]:
        voucher_id = self._occurrence_index.get(occurrence_key)
        return self._vouchers[voucher_id] if voucher_id else None

    def find_by_print_number(self, print_number: str) -> List[ReceiptVoucher]:
        """Return every voucher carrying this print number, across all periods."""
        return [voucher for voucher in self._vouchers.values() if print_number in voucher.print_numbers]

    def all_vouchers(self) -> List[ReceiptVoucher]:
        return list(self._vouchers.values())

    def booked_vouchers(self) -> List[ReceiptVoucher]:
        return [voucher for voucher in self._vouchers.values() if voucher.is_booked]

    def pending_vouchers(self) -> List[ReceiptVoucher]:
        return [voucher for voucher in self._vouchers.values() if not voucher.is_booked]


@dataclass(frozen=True)
class Reservation:
    reservation_id: str
    amount: Decimal
    original_reference: str
    state: ReservationState = ReservationState.OPEN

    def __post_init__(self):
        if not isinstance(self.amount, Decimal):
            object.__setattr__(self, 'amount', _as_decimal(self.amount))
        if not isinstance(self.state, ReservationState):
            object.__setattr__(self, 'state', ReservationState(self.state))


@dataclass(frozen=True)
class ReservationUse:
    """A recorded touch of a reservation by a voucher."""

    voucher_id: str
    entry_id: str
    kind: EntryKind
    evidence_id: Optional[str]


@dataclass(frozen=True)
class LedgerEvent:
    seq: int
    voucher_id: str
    description: str
    evidence_id: Optional[str]
    balance_delta: Decimal
    booked_balance: Decimal


@dataclass
class ReservationTrace:
    reservation_id: str
    amount: Decimal
    original_reference: str
    state: ReservationState
    uses: List[ReservationUse]


@dataclass
class BalanceSnapshot:
    booked_balance: Decimal
    available_balance: Decimal
    open_reservations: List[Reservation]
    traces: Dict[str, ReservationTrace]


class ReconciliationLedger:
    """Applies verified receipts to reservations and the money balances.

    Balance policy (fixed by the booked/available anchors of the business
    scenario): an original open reservation is an earmark on money already
    counted in the booked balance, so covering it moves no money. A restored
    reservation was refunded into the free pool, so covering it again moves
    the money back out. Returns always bring the money back in; whether the
    named reservation becomes open again depends on the explicit approval on
    the reversal target.
    """

    def __init__(self, reservations: Iterable[Reservation], opening_booked_balance):
        self._reservations: Dict[str, Reservation] = {r.reservation_id: r for r in reservations}
        if not self._reservations:
            raise ReconciliationError('At least one reservation is required')
        self.booked_balance = _as_decimal(opening_booked_balance)
        self.events: List[LedgerEvent] = []
        self._uses: Dict[str, List[ReservationUse]] = {
            reservation_id: [] for reservation_id in self._reservations
        }
        self._applied: Dict[str, ReceiptVoucher] = {}
        self._entry_to_voucher: Dict[str, str] = {}
        self._application_info: Dict[str, dict] = {}
        self._active_period = ''

    # -- reservations -----------------------------------------------------

    @property
    def reservations(self) -> List[Reservation]:
        return list(self._reservations.values())

    def reservation(self, reservation_id: str) -> Reservation:
        try:
            return self._reservations[reservation_id]
        except KeyError:
            raise ReconciliationError('Unknown reservation: {}'.format(reservation_id))

    def open_reservations(self) -> List[Reservation]:
        return [
            r for r in self._reservations.values()
            if r.state in (ReservationState.OPEN, ReservationState.RESTORED)
        ]

    def open_total(self) -> Decimal:
        return sum((r.amount for r in self.open_reservations()), Decimal('0'))

    def available_balance(self) -> Decimal:
        return self.booked_balance - self.open_total()

    # -- matching ----------------------------------------------------------

    def match_cover(self, voucher: ReceiptVoucher, reservation_ids: Sequence[str],
                    evidence_id: str, period_id: str = None) -> ReceiptVoucher:
        """Bind a cover voucher to one whole work-order allowed group."""
        if period_id is None:
            period_id = voucher.periods[-1] if voucher.periods else ''
        if voucher.kind != EntryKind.COVER:
            raise ReconciliationError('Voucher {} is not a cover entry'.format(voucher.voucher_id))
        if voucher.voucher_id in self._applied:
            raise ReconciliationError(
                'Cover voucher {} is already applied; reopen it before re-matching'.format(voucher.voucher_id)
            )
        group = tuple(reservation_ids)
        if voucher.entries and voucher.entries[0].allowed_groups and group not in voucher.entries[0].allowed_groups:
            raise ReconciliationError(
                'Group {} is not an allowed group for voucher {}'.format(group, voucher.voucher_id)
            )
        missing = set(voucher.required_reservations) - set(group)
        if missing:
            raise ReconciliationError(
                'Reopened voucher {} must still cover restored reservation(s) {}; '
                'group {} omits them'.format(voucher.voucher_id, sorted(missing), group)
            )
        total = Decimal('0')
        for rid in group:
            reservation = self.reservation(rid)
            if reservation.state == ReservationState.CONSUMED and rid not in voucher.required_reservations:
                raise ReconciliationError(
                    'Reservation {} has already been used and cannot be claimed again'.format(rid)
                )
            total += reservation.amount
        if total != voucher.amount:
            raise ReconciliationError(
                'Group {} sums to {} but voucher {} covers {}'.format(
                    group, total, voucher.voucher_id, voucher.amount
                )
            )
        # The full intended group is kept here; which required reservations are
        # skipped because a real recovery entry got there first is decided at
        # application time against the then-current reservation states.
        voucher.matched_reservations = group
        voucher.skipped_reservations = ()
        voucher.record('Matched to reservation group {}'.format(group), evidence_id, period_id)
        return voucher

    # -- application -------------------------------------------------------

    def apply(self, voucher: ReceiptVoucher, period_id: str = None) -> LedgerEvent:
        if period_id is None:
            period_id = voucher.periods[-1] if voucher.periods else ''
        self._active_period = period_id
        if voucher.voucher_id in self._applied:
            raise ReconciliationError('Voucher {} has already been applied'.format(voucher.voucher_id))
        if not voucher.is_booked:
            raise ReconciliationError(
                'Voucher {} is only pending in camt.052; booked balance is not affected'.format(voucher.voucher_id)
            )
        if voucher.kind == EntryKind.COVER:
            return self._apply_cover(voucher)
        return self._apply_return(voucher)

    def _apply_cover(self, voucher: ReceiptVoucher) -> LedgerEvent:
        if not voucher.matched_reservations:
            raise ReconciliationError(
                'Cover voucher {} cannot be applied without a matched reservation group'.format(voucher.voucher_id)
            )
        prior_states: Dict[str, ReservationState] = {}
        delta = Decimal('0')
        skipped: List[str] = []
        effective: List[str] = []
        for rid in voucher.matched_reservations:
            reservation = self.reservation(rid)
            if reservation.state == ReservationState.CONSUMED:
                if rid in voucher.required_reservations:
                    # A real recovery entry has already re-used this restored
                    # reservation; the reopened voucher must not claim it again.
                    skipped.append(rid)
                    continue
                raise ReconciliationError(
                    'Reservation {} already consumed; voucher {} cannot claim it'.format(
                        rid, voucher.voucher_id
                    )
                )
            prior_states[rid] = reservation.state
            if reservation.state == ReservationState.RESTORED:
                delta -= reservation.amount
            self._reservations[rid] = Reservation(
                reservation.reservation_id,
                reservation.amount,
                reservation.original_reference,
                ReservationState.CONSUMED,
            )
            self._uses[rid].append(ReservationUse(
                voucher.voucher_id,
                voucher.entries[-1].entry_id,
                EntryKind.COVER,
                voucher.entries[-1].evidence_id,
            ))
            effective.append(rid)
        voucher.skipped_reservations = tuple(skipped)
        voucher.matched_reservations = tuple(effective)
        if skipped:
            voucher.record(
                'Skipped already recovered reservation(s) {}'.format(tuple(skipped)),
                voucher.entries[-1].evidence_id,
                self._active_period,
            )
        self.booked_balance += delta
        voucher.state = VoucherState.BOOKED
        self._application_info[voucher.voucher_id] = {
            'delta': delta,
            'prior_states': prior_states,
            'matched_reservations': voucher.matched_reservations,
        }
        return self._record_event(voucher, delta, 'Covered reservations {}'.format(voucher.matched_reservations))

    def _apply_return(self, voucher: ReceiptVoucher) -> LedgerEvent:
        # Duplicate physical lines of one verified occurrence repeat the same
        # targets; de-duplicate so one receipt only reverses each target once.
        unique_targets: Dict[Tuple[str, str], ReversalTarget] = {}
        for entry in voucher.entries:
            for target in entry.reversal_targets:
                key = (target.source_entry_id, ','.join(target.reservation_ids))
                unique_targets[key] = target

        prior_states: Dict[str, ReservationState] = {}
        restored_ids = set()
        touched_ids = set()
        named_total = Decimal('0')
        for target in unique_targets.values():
            source_voucher_id = self._entry_to_voucher.get(target.source_entry_id)
            if source_voucher_id is None:
                raise ReconciliationError(
                    'Return {} names unknown source entry {}'.format(
                        voucher.voucher_id, target.source_entry_id
                    )
                )
            for rid in target.reservation_ids:
                reservation = self.reservation(rid)
                if reservation.state != ReservationState.CONSUMED:
                    raise ReconciliationError(
                        'Return {} reverses reservation {} which is not currently consumed'.format(
                            voucher.voucher_id, rid
                        )
                    )
                named_total += reservation.amount
                prior_states[rid] = reservation.state
                touched_ids.add(rid)
                if target.restore_reservation:
                    self._reservations[rid] = Reservation(
                        reservation.reservation_id,
                        reservation.amount,
                        reservation.original_reference,
                        ReservationState.RESTORED,
                    )
                    restored_ids.add(rid)
                self._uses[rid].append(ReservationUse(
                    voucher.voucher_id,
                    target.source_entry_id,
                    EntryKind.RETURN,
                    voucher.entries[-1].evidence_id,
                ))

        if unique_targets and named_total != voucher.amount:
            raise ReconciliationError(
                'Return voucher {} amounts to {} but names reservations summing to {}'.format(
                    voucher.voucher_id, voucher.amount, named_total
                )
            )

        for target in unique_targets.values():
            source_voucher = self._applied[self._entry_to_voucher[target.source_entry_id]]
            restored_here = {
                rid for rid in target.reservation_ids if rid in restored_ids
            }
            if not restored_here:
                # Without an approved restoration the named reservations stay
                # consumed; the source voucher is not marked as reversed.
                continue
            if all(
                self.reservation(rid).state != ReservationState.CONSUMED
                for rid in source_voucher.matched_reservations
            ):
                source_voucher.state = VoucherState.REVERSED
            else:
                source_voucher.state = VoucherState.PARTIALLY_REVERSED
            source_voucher.record(
                'Reversed by return voucher {} via source entry {} (restored {})'.format(
                    voucher.voucher_id, target.source_entry_id, sorted(restored_here)
                ),
                voucher.entries[-1].evidence_id,
                self._active_period,
            )

        delta = voucher.amount
        self.booked_balance += delta
        voucher.state = VoucherState.BOOKED
        self._application_info[voucher.voucher_id] = {
            'delta': delta,
            'prior_states': prior_states,
            'matched_reservations': tuple(touched_ids),
        }
        return self._record_event(
            voucher, delta,
            'Return received; restored={}'.format(sorted(restored_ids))
        )

    def reopen(self, voucher: ReceiptVoucher, evidence_id: str, period_id: str) -> ReceiptVoucher:
        """Reverse an applied voucher so it can be re-decided under new evidence.

        Money movements and reservation states are rolled back exactly; the
        full chain remains visible in the voucher history and reservation
        traces.
        """
        if voucher.voucher_id not in self._applied:
            raise ReconciliationError('Voucher {} was never applied'.format(voucher.voucher_id))
        info = self._application_info.pop(voucher.voucher_id)
        # Only reverse effects on reservations this voucher still currently
        # holds. A later return may already have restored one of them; that
        # reservation and its money movement belong to the later event and must
        # not be clobbered or counted twice.
        held_delta = Decimal('0')
        for rid, prior_state in info['prior_states'].items():
            reservation = self.reservation(rid)
            if reservation.state != ReservationState.CONSUMED:
                continue
            self._reservations[rid] = Reservation(
                reservation.reservation_id,
                reservation.amount,
                reservation.original_reference,
                prior_state,
            )
            if voucher.kind == EntryKind.COVER and prior_state == ReservationState.RESTORED:
                held_delta -= reservation.amount
        self.booked_balance -= held_delta
        del self._applied[voucher.voucher_id]
        if voucher.kind == EntryKind.COVER:
            # Only reservations currently RESTORED (money refunded and open
            # again) bind this voucher on re-cover. Plain reservations that
            # were simply open before may be re-decided onto another group.
            voucher.required_reservations = tuple(
                rid for rid in info.get('matched_reservations', ())
                if self.reservation(rid).state == ReservationState.RESTORED
            )
        voucher.matched_reservations = ()
        voucher.skipped_reservations = ()
        voucher.state = VoucherState.REOPENED
        voucher.record('Application reversed on evidence {}'.format(evidence_id), evidence_id, period_id)
        return voucher

    def _record_event(self, voucher: ReceiptVoucher, delta: Decimal, description: str) -> LedgerEvent:
        event = LedgerEvent(
            seq=len(self.events) + 1,
            voucher_id=voucher.voucher_id,
            description=description,
            evidence_id=voucher.entries[-1].evidence_id,
            balance_delta=delta,
            booked_balance=self.booked_balance,
        )
        self.events.append(event)
        self._applied[voucher.voucher_id] = voucher
        for entry in voucher.entries:
            self._entry_to_voucher[entry.entry_id] = voucher.voucher_id
        voucher.record(description, event.evidence_id, self._active_period)
        return event

    # -- audit views -------------------------------------------------------

    def trace_reservation(self, reservation_id: str) -> ReservationTrace:
        reservation = self.reservation(reservation_id)
        return ReservationTrace(
            reservation_id=reservation.reservation_id,
            amount=reservation.amount,
            original_reference=reservation.original_reference,
            state=reservation.state,
            uses=list(self._uses[reservation_id]),
        )

    def trace_voucher(self, voucher_id: str) -> List[VoucherEvent]:
        voucher = self._applied.get(voucher_id)
        if voucher is None:
            raise ReconciliationError('Voucher {} is not currently applied'.format(voucher_id))
        return list(voucher.history)

    def snapshot(self) -> BalanceSnapshot:
        return BalanceSnapshot(
            booked_balance=self.booked_balance,
            available_balance=self.available_balance(),
            open_reservations=self.open_reservations(),
            traces={rid: self.trace_reservation(rid) for rid in self._reservations},
        )

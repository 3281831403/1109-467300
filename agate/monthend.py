"""
Month-end revenue allocation and reconciliation for contracts with
supplementary (back-dated) versions.

All arithmetic is performed in whole minor currency units (for example,
cents), so that no binary floating point rounding can leak into a statement.
A caller supplies a ``minor_unit`` (10 to the power of the number of decimal
places in the currency) and amounts whose value is exactly representable in
those units. Results are returned in major units as
:class:`decimal.Decimal` values.

The public entry point is :func:`allocate`. It accepts contract versions, a
settlement calendar, already-issued ledger entries and ledger receipts, and
returns a :class:`MonthEndResult`.

The supporting :class:`MonthEndBook` is an append-only, persistence-capable
model of the same state. It can be saved with :meth:`MonthEndBook.save` and
reloaded with :meth:`MonthEndBook.load`, and replayed idempotently.
"""

import json
from collections import OrderedDict
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from agate.exceptions import CalendarError, MonthEndError, VersionConflictError

ONE_DAY = 1


def _as_date(value, name):
    if isinstance(value, datetime):
        return value.date()

    if isinstance(value, date):
        return value

    if isinstance(value, str):
        try:
            return date.fromisoformat(value.strip())
        except ValueError:
            raise MonthEndError('"%s" is not an ISO date: %s' % (value, name))

    raise MonthEndError('"%s" must be a date: %s' % (value, name))


def _as_decimal(value, name):
    if isinstance(value, Decimal):
        return value

    if isinstance(value, (int, str)):
        try:
            return Decimal(str(value).strip())
        except InvalidOperation:
            pass

    raise MonthEndError('"%s" is not a decimal amount: %s' % (value, name))


def _month_key(year, month):
    return '%04i-%02i' % (year, month)


def _normalize_month(value, fallback=None):
    if value is None:
        if fallback is None:
            raise MonthEndError('A month must be supplied.')

        return _month_key(fallback.year, fallback.month)

    if isinstance(value, (date, datetime)):
        return _month_key(value.year, value.month)

    text = str(value).strip()

    try:
        year, month = text.split('-')
        year = int(year)
        month = int(month)
    except (ValueError, TypeError):
        raise MonthEndError('Month must be in YYYY-MM form: %s' % text)

    if not 1 <= month <= 12:
        raise MonthEndError('Month must be in YYYY-MM form: %s' % text)

    return _month_key(year, month)


def _round_half_away_from_zero(numerator, denominator):
    """
    Divide two integers, rounding exactly one half away from zero.
    """
    if denominator <= 0:
        raise MonthEndError('Denominator must be positive.')

    negative = numerator < 0
    numerator = abs(numerator)

    quotient, remainder = divmod(numerator, denominator)

    if remainder * 2 >= denominator:
        quotient += 1

    return -quotient if negative else quotient


def _as_bool(value, name):
    if isinstance(value, bool):
        return value

    if isinstance(value, str):
        text = value.strip().lower()

        if text in ('true', 't', 'yes', 'y', '1', 'posted', 'confirmed'):
            return True
        if text in ('false', 'f', 'no', 'n', '0', 'rejected', 'unposted'):
            return False

    if value in (0, 1):
        return bool(value)

    raise MonthEndError('"%s" is not a boolean: %s' % (value, name))


def _rows(table):
    if table is None:
        return []

    if hasattr(table, 'rows'):
        return list(table.rows)

    return list(table)


def _row_value(row, *names):
    if isinstance(row, dict):
        for name in names:
            if name in row:
                return row[name]

        raise MonthEndError('Row is missing required field: %s' % names[0])

    keys = row.keys() if hasattr(row, 'keys') else None

    if keys is not None:
        for name in names:
            if name in keys:
                return row[name]

        raise MonthEndError('Row is missing required field: %s' % names[0])

    for index in range(len(names)):
        try:
            return row[index]
        except IndexError:
            pass

    raise MonthEndError('Row is missing required field: %s' % names[0])


@dataclass(frozen=True)
class ContractVersion:
    """
    A complete contract version.

    :param contract_no:
        The contract identifier. Versions of the same contract share it.
    :param version_no:
        The version identifier. It must be unique within the contract.
    :param start_date:
        The first billable day, inclusive.
    :param end_date:
        The last billable day, inclusive.
    :param total:
        The total contract amount, as a :class:`decimal.Decimal`.
    :param previous_version_no:
        The version that this version supplements, or ``None`` for a first
        version.
    :param expires_month:
        The last attribution month opened by this version, as ``"YYYY-MM"``.
        Defaults to the month of ``end_date``.
    """
    contract_no: str
    version_no: str
    start_date: date
    end_date: date
    total: Decimal
    previous_version_no: str = None
    expires_month: str = None

    def key(self):
        return (self.contract_no, self.version_no)

    def payload(self):
        return (
            self.start_date.isoformat(),
            self.end_date.isoformat(),
            self.total.normalize(),
            self.previous_version_no,
            self.last_month(),
        )

    def last_month(self):
        if self.expires_month:
            return self.expires_month

        return _month_key(self.end_date.year, self.end_date.month)


@dataclass
class LedgerEntry:
    contract_no: str
    entry_no: str
    version_no: str
    period: str
    actual_month: str
    amount: Decimal
    status: str = 'pending'
    receipt_month: str = None
    receipt_message: str = None


@dataclass
class Transition:
    """
    One row of a month-end allocation run.

    ``status`` is one of:

    * ``allocated`` - a new ledger entry was produced;
    * ``skipped`` - no difference remains for this attribution month;
    * ``waiting`` - a previous entry for this attribution month has no receipt
      yet, so no further entry may be sent.

    ``period`` is the attribution month (the month that owns the revenue),
    ``actual_month`` the month in which the ledger posting takes effect and
    ``entry_no`` the new ledger entry number.
    """
    contract_no: str
    version_no: str
    period: str
    actual_month: str
    entry_no: str
    amount: Decimal
    status: str
    message: str


class MonthEndResult:
    """
    The result of :func:`allocate` or :meth:`MonthEndBook.allocate`.

    :param minor_unit:
        The number of minor units in one major unit.
    :param transitions:
        A list of :class:`Transition`, one per attribution month considered.
    :param accruals:
        The cumulative accrual of the latest version, by contract and
        attribution month.
    :param confirmed:
        The confirmed amount, by contract and attribution month.
    :param balances:
        The remaining amount to be sent, by contract and attribution month.
    :param pending:
        The attribution months that still wait for a receipt, by contract.
    :param versions:
        The accepted versions, in chain order.
    :param entries:
        All ledger entries, in entry order.
    """
    def __init__(self, minor_unit, transitions=None, accruals=None, confirmed=None, balances=None,
                 pending=None, versions=None, entries=None):
        self.minor_unit = minor_unit
        self.transitions = transitions or []
        self.accruals = accruals or OrderedDict()
        self.confirmed = confirmed or OrderedDict()
        self.balances = balances or OrderedDict()
        self.pending = pending or OrderedDict()
        self.versions = versions or []
        self.entries = entries or []

    @property
    def contract_nos(self):
        return list(self.accruals)

    def for_contract(self, contract_no):
        """
        Return a new result restricted to one contract.
        """
        return MonthEndResult(
            self.minor_unit,
            transitions=[t for t in self.transitions if t.contract_no == contract_no],
            accruals=OrderedDict([(contract_no, self.accruals.get(contract_no, OrderedDict()))]),
            confirmed=OrderedDict([(contract_no, self.confirmed.get(contract_no, OrderedDict()))]),
            balances=OrderedDict([(contract_no, self.balances.get(contract_no, OrderedDict()))]),
            pending=OrderedDict([(contract_no, self.pending.get(contract_no, []))]),
            versions=[v for v in self.versions if v.contract_no == contract_no],
            entries=[e for e in self.entries if e.contract_no == contract_no],
        )

    def entry(self, contract_no, entry_no):
        """
        Look up a ledger entry by contract number and entry number.
        """
        for entry in self.entries:
            if entry.contract_no == contract_no and entry.entry_no == entry_no:
                return entry

        return None

    def allocation(self, contract_no, period=None, actual_month=None, entry_no=None):
        """
        Look up allocation rows by contract, attribution month, actual posting
        month or entry number.
        """
        return [
            t for t in self.transitions
            if t.contract_no == contract_no
            and (period is None or t.period == period)
            and (actual_month is None or t.actual_month == actual_month)
            and (entry_no is None or t.entry_no == entry_no)
        ]

    def _pairs(self, mapping):
        for contract_no, months in mapping.items():
            for period, amount in months.items():
                yield contract_no, period, amount

    def tables(self):
        """
        Return the result as agate :class:`.Table` instances, keyed by role.

        The roles are ``allocations``, ``accruals``, ``entries`` and
        ``versions``. Every table carries ``contract_no`` and ``period``
        columns (versions use ``start_date``/``end_date``), so any contract,
        attribution month, actual posting month or entry number can be looked
        up directly from the result.
        """
        return {
            'allocations': self._allocation_table(),
            'accruals': self._accrual_table(),
            'entries': self._entry_table(),
            'versions': self._version_table(),
        }

    def to_dict(self):
        return {
            'minor_unit': self.minor_unit,
            'transitions': [
                {
                    'contract_no': t.contract_no,
                    'version_no': t.version_no,
                    'period': t.period,
                    'actual_month': t.actual_month,
                    'entry_no': t.entry_no,
                    'amount': str(t.amount),
                    'status': t.status,
                    'message': t.message,
                }
                for t in self.transitions
            ],
            'accruals': self._stringify(self.accruals),
            'confirmed': self._stringify(self.confirmed),
            'balances': self._stringify(self.balances),
            'pending': {contract_no: list(months) for contract_no, months in self.pending.items()},
            'versions': [
                {
                    'contract_no': v.contract_no,
                    'version_no': v.version_no,
                    'start_date': v.start_date.isoformat(),
                    'end_date': v.end_date.isoformat(),
                    'total': str(v.total),
                    'previous_version_no': v.previous_version_no,
                    'expires_month': v.expires_month,
                }
                for v in self.versions
            ],
            'entries': [self._entry_dict(e) for e in self.entries],
        }

    @staticmethod
    def _stringify(mapping):
        return OrderedDict(
            (contract_no, OrderedDict((period, str(amount)) for period, amount in months.items()))
            for contract_no, months in mapping.items()
        )

    @staticmethod
    def _entry_dict(entry):
        return {
            'contract_no': entry.contract_no,
            'entry_no': entry.entry_no,
            'version_no': entry.version_no,
            'period': entry.period,
            'actual_month': entry.actual_month,
            'amount': str(entry.amount),
            'status': entry.status,
            'receipt_month': entry.receipt_month,
            'receipt_message': entry.receipt_message,
        }

    def _allocation_table(self):
        from agate.data_types import Number, Text
        from agate.table import Table

        rows = [
            (
                t.contract_no,
                t.version_no,
                t.period,
                t.actual_month,
                t.entry_no,
                t.amount,
                t.status,
                t.message,
            )
            for t in self.transitions
        ]

        return Table(
            rows,
            ['contract_no', 'version_no', 'period', 'actual_month', 'entry_no', 'amount', 'status', 'message'],
            [Text(), Text(), Text(), Text(), Text(), Number(), Text(), Text()],
        )

    def _accrual_table(self):
        from agate.data_types import Boolean, Number, Text
        from agate.table import Table

        rows = [
            (
                contract_no,
                period,
                amount,
                self.confirmed[contract_no][period],
                self.balances[contract_no][period],
                period in self.pending.get(contract_no, ()),
            )
            for contract_no, period, amount in self._pairs(self.accruals)
        ]

        return Table(
            rows,
            ['contract_no', 'period', 'accrued', 'confirmed', 'balance', 'pending'],
            [Text(), Text(), Number(), Number(), Number(), Boolean()],
        )

    def _entry_table(self):
        from agate.data_types import Number, Text
        from agate.table import Table

        rows = [
            (
                e.contract_no,
                e.entry_no,
                e.version_no,
                e.period,
                e.actual_month,
                e.amount,
                e.status,
                e.receipt_month,
            )
            for e in self.entries
        ]

        return Table(
            rows,
            ['contract_no', 'entry_no', 'version_no', 'period', 'actual_month', 'amount', 'status', 'receipt_month'],
            [Text(), Text(), Text(), Text(), Text(), Number(), Text(), Text()],
        )

    def _version_table(self):
        from agate.data_types import Date, Number, Text
        from agate.table import Table

        rows = [
            (
                v.contract_no,
                v.version_no,
                v.start_date,
                v.end_date,
                v.total,
                v.previous_version_no,
                v.expires_month,
            )
            for v in self.versions
        ]

        return Table(
            rows,
            ['contract_no', 'version_no', 'start_date', 'end_date', 'total', 'previous_version_no',
             'expires_month'],
            [Text(), Text(), Date(), Date(), Number(), Text(), Text()],
        )


class MonthEndBook:
    """
    An append-only ledger of contracts, versions, allocations and receipts.

    :param minor_unit:
        The number of minor units in one major unit. Use ``100`` for a currency
        with two decimal places, ``1`` for whole units, etc.
    """
    def __init__(self, minor_unit=100):
        if not isinstance(minor_unit, int) or minor_unit <= 0:
            raise MonthEndError('minor_unit must be a positive integer.')

        self.minor_unit = minor_unit
        self._versions = OrderedDict()
        self._entries = OrderedDict()
        self._calendar = None
        self._closed_months = []

    def copy(self):
        book = MonthEndBook(self.minor_unit)
        book._versions = OrderedDict(self._versions)
        book._entries = OrderedDict(
            (key, LedgerEntry(**vars(entry))) for key, entry in self._entries.items()
        )
        book._calendar = dict(self._calendar) if self._calendar is not None else None
        book._closed_months = list(self._closed_months)

        return book

    @property
    def versions(self):
        return list(self._versions.values())

    @property
    def entries(self):
        return list(self._entries.values())

    @property
    def closed_months(self):
        return list(self._closed_months)

    def entry(self, contract_no, entry_no):
        """
        Look up a ledger entry by contract number and entry number.
        """
        return self._entries.get((contract_no, entry_no))

    def close_month(self, month):
        """
        Mark an attribution month as closed. New ledger entries for that month
        are posted to the open month supplied to :meth:`allocate` instead.
        """
        month = _normalize_month(month)

        if month not in self._closed_months:
            self._closed_months.append(month)

        return self

    def calendar(self, rows):
        """
        Provide the settlement calendar.

        Each row is a ``(day, month)`` pair. The calendar must assign exactly
        one attribution month to every billable day: overlapping days and
        missing days are both reported.
        """
        calendar = {}

        for row in _rows(rows):
            if isinstance(row, dict) or hasattr(row, 'keys'):
                day = _row_value(row, 'day', 'date')
                month = _row_value(row, 'month', 'period')
            else:
                day, month = row[0], row[1]

            day = _as_date(day, 'calendar day')
            month = _normalize_month(month, day)

            if day in calendar:
                raise CalendarError(
                    'Calendar day %s is assigned more than once (%s and %s).'
                    % (day, calendar[day], month)
                )

            calendar[day] = month

        self._calendar = calendar

        return self

    def receive(self, contract_no, entry_no, posted, actual_month=None, message=None):
        """
        Record a ledger receipt.

        ``posted`` is ``True`` for a confirmed posting and ``False`` for an
        explicit rejection. A posted entry keeps its original actual posting
        month. A receipt only ever applies once: replaying the same receipt
        does not change any balance.
        """
        entry = self._entries.get((contract_no, entry_no))

        if entry is None:
            raise MonthEndError('Unknown entry: %s / %s' % (contract_no, entry_no))

        if entry.status != 'pending':
            return self

        entry.status = 'posted' if _as_bool(posted, 'posted') else 'rejected'
        entry.receipt_month = _normalize_month(actual_month) if actual_month is not None else None
        entry.receipt_message = message

        return self

    def receive_many(self, receipts):
        """
        Record a sequence of receipts, as dictionaries or tuples.

        A dictionary has the keys ``contract_no``, ``entry_no``, ``posted``,
        ``actual_month`` and ``message``.
        """
        for receipt in _rows(receipts):
            if isinstance(receipt, dict):
                self.receive(**receipt)
            elif hasattr(receipt, 'keys') and 'entry_no' in receipt.keys():
                self.receive(
                    receipt['contract_no'],
                    receipt['entry_no'],
                    receipt['posted'],
                    receipt['actual_month'] if 'actual_month' in receipt.keys() else None,
                    receipt['message'] if 'message' in receipt.keys() else None,
                )
            else:
                self.receive(*receipt)

        return self

    def submit(self, versions):
        """
        Accept a batch of contract versions.

        The batch must contain every predecessor of every accepted version,
        and versions may appear in any order. If a predecessor is missing, or
        if two versions in the batch disagree about the same version number,
        no version of that contract in the batch takes effect. A byte-identical
        resend is accepted only once.
        """
        batch = [self._coerce_version(v) for v in _rows(versions)]
        by_contract = OrderedDict()

        for version in batch:
            by_contract.setdefault(version.contract_no, []).append(version)

        errors = {}

        for contract_no, candidates in by_contract.items():
            accepted = self._accepted_versions(contract_no)

            interesting = []
            for candidate in candidates:
                existing = accepted.get(candidate.version_no)

                if existing is not None:
                    if existing.payload() == candidate.payload():
                        continue

                    errors.setdefault(contract_no, []).append(
                        'Version %s conflicts with an accepted version.' % candidate.version_no
                    )
                    continue

                interesting.append(candidate)

            by_version = {}
            for candidate in interesting:
                previous = by_version.get(candidate.version_no)

                if previous is not None:
                    if previous.payload() != candidate.payload():
                        errors.setdefault(contract_no, []).append(
                            'Version %s conflicts within the batch.' % candidate.version_no
                        )
                    continue

                by_version[candidate.version_no] = candidate

            known = dict(accepted)
            known.update(by_version)

            for candidate in by_version.values():
                parent = candidate.previous_version_no
                if parent is not None and parent not in known:
                    errors.setdefault(contract_no, []).append(
                        'Version %s is missing its predecessor %s.' % (candidate.version_no, parent)
                    )

                if candidate.end_date < candidate.start_date:
                    errors.setdefault(contract_no, []).append(
                        'Version %s ends before it starts.' % candidate.version_no
                    )

            roots = [v.version_no for v in known.values() if v.previous_version_no is None]
            if len(set(roots)) > 1:
                errors.setdefault(contract_no, []).append(
                    'Contract has multiple first versions: %s.' % ', '.join(sorted(set(roots)))
                )

            # A predecessor may only have one successor: two versions cannot
            # both supplement the same version.
            children = {}
            for version in known.values():
                parent = version.previous_version_no
                if parent is not None:
                    children.setdefault(parent, []).append(version.version_no)

            for parent, successors in children.items():
                if len(set(successors)) > 1:
                    errors.setdefault(contract_no, []).append(
                        'Version %s has conflicting successors: %s.'
                        % (parent, ', '.join(sorted(set(successors))))
                    )

            if contract_no in errors:
                continue

            for candidate in by_version.values():
                self._versions[(contract_no, candidate.version_no)] = candidate

        if errors:
            message = '; '.join(
                '%s: %s' % (contract_no, ' '.join(problems))
                for contract_no, problems in errors.items()
            )
            raise VersionConflictError(message)

        return self

    def add_entries(self, entries):
        """
        Import already-issued ledger entries.

        Each entry is a dictionary with the keys ``contract_no``,
        ``entry_no``, ``version_no``, ``period``, ``actual_month``,
        ``amount`` and optionally ``status``.
        """
        for row in _rows(entries):
            keys = row.keys() if hasattr(row, 'keys') else None

            if keys is not None and 'contract_no' in keys:
                value = {name: row[name] for name in keys}
            else:
                value = {
                    'contract_no': row[0],
                    'entry_no': row[1],
                    'version_no': row[2],
                    'period': row[3],
                    'actual_month': row[4],
                    'amount': row[5],
                    'status': row[6] if len(row) > 6 else 'pending',
                    'receipt_month': row[7] if len(row) > 7 else None,
                    'receipt_message': row[8] if len(row) > 8 else None,
                }

            entry = LedgerEntry(
                contract_no=value['contract_no'],
                entry_no=value['entry_no'],
                version_no=value['version_no'],
                period=_normalize_month(value['period']),
                actual_month=_normalize_month(value['actual_month']),
                amount=_as_decimal(value['amount'], 'amount'),
                status=value.get('status') or 'pending',
                receipt_month=value.get('receipt_month'),
                receipt_message=value.get('receipt_message'),
            )

            self._entries[(entry.contract_no, entry.entry_no)] = entry

        return self

    def _minor(self, amount):
        return _minor_units(amount, self.minor_unit)

    def _major(self, amount):
        return Decimal(amount) / self.minor_unit

    def _allocate_contract(self, contract_no, version_no, open_month):
        versions = self._chain(contract_no)

        if not versions:
            raise MonthEndError('Unknown contract: %s' % contract_no)

        if version_no is None:
            version = versions[-1]
        else:
            found = [v for v in versions if v.version_no == version_no]

            if not found:
                raise MonthEndError('Unknown version: %s / %s' % (contract_no, version_no))

            version = found[0]

        accrual = self._cumulative_accrual(version)
        entries = self._contract_entries(contract_no)

        periods = sorted(set(accrual) | {e.period for e in entries})

        confirmed = OrderedDict()
        balances = OrderedDict()
        pending = []

        for period in periods:
            accrual[period] = accrual.get(period, 0)
            confirmed[period] = sum(
                (self._minor(e.amount) for e in entries if e.period == period and e.status == 'posted'),
                0,
            )

        for period in periods:
            balances[period] = accrual[period] - confirmed[period]

            if any(e.period == period and e.status == 'pending' for e in entries):
                pending.append(period)

        transitions = []

        for period in periods:
            balance = balances[period]

            if balance == 0:
                transitions.append(Transition(
                    contract_no=contract_no,
                    version_no=version.version_no,
                    period=period,
                    actual_month=open_month,
                    entry_no=None,
                    amount=Decimal(0),
                    status='skipped',
                    message='Nothing left to allocate.',
                ))
                continue

            if period in pending:
                transitions.append(Transition(
                    contract_no=contract_no,
                    version_no=version.version_no,
                    period=period,
                    actual_month=open_month,
                    entry_no=None,
                    amount=self._major(balance),
                    status='waiting',
                    message='Waiting for a receipt for attribution month %s.' % period,
                ))
                continue

            actual_month = open_month if period in self._closed_months else period
            entry_no = self._next_entry_no(contract_no)
            entry = LedgerEntry(
                contract_no=contract_no,
                entry_no=entry_no,
                version_no=version.version_no,
                period=period,
                actual_month=actual_month,
                amount=self._major(balance),
            )
            self._entries[(contract_no, entry_no)] = entry

            transitions.append(Transition(
                contract_no=contract_no,
                version_no=version.version_no,
                period=period,
                actual_month=actual_month,
                entry_no=entry_no,
                amount=entry.amount,
                status='allocated',
                message='',
            ))

        return (
            version,
            [v for v in versions if self._is_ancestor(versions, v, version)],
            transitions,
            OrderedDict((p, self._major(a)) for p, a in accrual.items()),
            OrderedDict((p, self._major(a)) for p, a in confirmed.items()),
            OrderedDict((p, self._major(a)) for p, a in balances.items()),
            pending,
        )

    def allocate(self, contract_no=None, version_no=None, open_month=None):
        """
        Compute the allocatable ledger entries for one contract, or for every
        contract when ``contract_no`` is omitted.

        The latest accepted version (or the explicitly requested one) provides
        the cumulative accrual by attribution month. New entries close the gap
        between that accrual and the confirmed amount.

        :param open_month:
            The attribution month to post to when the target attribution month
            is closed. Defaults to the latest month opened by the contract.
        """
        if contract_no is None:
            contract_nos = list(OrderedDict(
                (v.contract_no, None) for v in self._versions.values()
            ))
        else:
            contract_nos = [contract_no]

        resolved = open_month
        if resolved is None:
            resolved = self._open_month(contract_nos, version_no)
        else:
            resolved = _normalize_month(resolved)

        result = MonthEndResult(self.minor_unit)
        result.accruals = OrderedDict()
        result.confirmed = OrderedDict()
        result.balances = OrderedDict()
        result.pending = OrderedDict()

        for no in contract_nos:
            (version, chain, transitions, accruals, confirmed, balances, pending) = self._allocate_contract(
                no, version_no, resolved
            )

            result.transitions.extend(transitions)
            result.accruals[no] = accruals
            result.confirmed[no] = confirmed
            result.balances[no] = balances
            result.pending[no] = pending
            result.versions.extend(chain)

        result.entries = [
            e for e in self.entries if e.contract_no in result.accruals
        ]

        return result

    def _open_month(self, contract_nos, version_no=None):
        months = set()

        for contract_no in contract_nos:
            chain = self._chain(contract_no)

            if version_no is not None:
                chain = [v for v in chain if v.version_no == version_no]

            for version in chain:
                months.add(version.last_month())

        for entry in self._entries.values():
            months.add(entry.period)
            months.add(entry.actual_month)

        candidates = sorted(m for m in months if m not in self._closed_months)

        if not candidates:
            raise MonthEndError('No open month is available; supply open_month explicitly.')

        return candidates[-1]

    def _accepted_versions(self, contract_no):
        return OrderedDict(
            (key[1], version)
            for key, version in self._versions.items()
            if key[0] == contract_no
        )

    def _chain(self, contract_no):
        accepted = self._accepted_versions(contract_no)

        if not accepted:
            return []

        children = {}
        heads = []

        for version in accepted.values():
            parent = version.previous_version_no

            if parent is None:
                heads.append(version)
            else:
                children.setdefault(parent, []).append(version)

        chain = []
        visited = set()

        def walk(version):
            if version.version_no in visited:
                return

            visited.add(version.version_no)
            chain.append(version)

            for child in children.get(version.version_no, []):
                walk(child)

        for head in heads:
            walk(head)

        for version in accepted.values():
            walk(version)

        return chain

    def _is_ancestor(self, versions, candidate, version):
        index = {v.version_no: v for v in versions}
        identifier = version.version_no

        while identifier is not None:
            if candidate.version_no == identifier:
                return True

            current = index.get(identifier)
            identifier = current.previous_version_no if current is not None else None

        return False

    def _coerce_version(self, value):
        if isinstance(value, ContractVersion):
            return value

        if isinstance(value, dict):
            return ContractVersion(
                contract_no=value['contract_no'],
                version_no=value['version_no'],
                start_date=_as_date(value['start_date'], 'start_date'),
                end_date=_as_date(value['end_date'], 'end_date'),
                total=_as_decimal(value['total'], 'total'),
                previous_version_no=value.get('previous_version_no'),
                expires_month=(
                    _normalize_month(value['expires_month']) if value.get('expires_month') else None
                ),
            )

        keys = value.keys() if hasattr(value, 'keys') else None

        if keys is not None and 'version_no' in keys:
            return self._coerce_version({
                'contract_no': value['contract_no'],
                'version_no': value['version_no'],
                'start_date': value['start_date'],
                'end_date': value['end_date'],
                'total': value['total'],
                'previous_version_no': value['previous_version_no'] if 'previous_version_no' in keys else None,
                'expires_month': value['expires_month'] if 'expires_month' in keys else None,
            })

        return ContractVersion(
            contract_no=value[0],
            version_no=value[1],
            start_date=_as_date(value[2], 'start_date'),
            end_date=_as_date(value[3], 'end_date'),
            total=_as_decimal(value[4], 'total'),
            previous_version_no=value[5] if len(value) > 5 else None,
            expires_month=_normalize_month(value[6]) if len(value) > 6 and value[6] else None,
        )

    def _contract_entries(self, contract_no):
        return [e for e in self._entries.values() if e.contract_no == contract_no]

    def _next_entry_no(self, contract_no):
        prefix = '%s-E' % contract_no
        number = 1

        while (contract_no, '%s%04i' % (prefix, number)) in self._entries:
            number += 1

        return '%s%04i' % (prefix, number)

    def _billable_days(self, version):
        if self._calendar is None:
            raise CalendarError('A settlement calendar is required.')

        start = version.start_date
        end = version.end_date

        if end < start:
            raise CalendarError('Contract %s ends before it starts.' % version.contract_no)

        days = OrderedDict()
        ordinal = start.toordinal()
        last = end.toordinal()

        while ordinal <= last:
            day = date.fromordinal(ordinal)

            if day not in self._calendar:
                raise CalendarError('Calendar is missing billable day %s.' % day)

            days[day] = self._calendar[day]
            ordinal += ONE_DAY

        return days

    def _cumulative_accrual(self, version):
        days = self._billable_days(version)
        total_units = self._minor(version.total)

        counts = OrderedDict()

        for month in days.values():
            counts[month] = counts.get(month, 0) + 1

        accrual = OrderedDict()
        cumulative_days = 0
        previous = 0

        for month in sorted(counts):
            cumulative_days += counts[month]
            target = _round_half_away_from_zero(total_units * cumulative_days, len(days))
            accrual[month] = target - previous
            previous = target

        return accrual

    def to_dict(self):
        return {
            'minor_unit': self.minor_unit,
            'versions': [
                {
                    'contract_no': v.contract_no,
                    'version_no': v.version_no,
                    'start_date': v.start_date.isoformat(),
                    'end_date': v.end_date.isoformat(),
                    'total': str(v.total),
                    'previous_version_no': v.previous_version_no,
                    'expires_month': v.expires_month,
                }
                for v in self._versions.values()
            ],
            'entries': [MonthEndResult._entry_dict(e) for e in self._entries.values()],
            'calendar': (
                [[day.isoformat(), month] for day, month in sorted(self._calendar.items())]
                if self._calendar is not None else None
            ),
            'closed_months': list(self._closed_months),
        }

    def save(self, path):
        """
        Persist this book as JSON.
        """
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(self.to_dict(), f, ensure_ascii=False, indent=2)

        return path

    @classmethod
    def load(cls, path):
        """
        Reload a book persisted with :meth:`save`.
        """
        with open(path, encoding='utf-8') as f:
            data = json.load(f)

        book = cls(data['minor_unit'])

        for row in data['versions']:
            version = book._coerce_version(row)
            book._versions[version.key()] = version

        book.add_entries(data['entries'])

        if data.get('calendar') is not None:
            book.calendar([(day, month) for day, month in data['calendar']])

        for month in data.get('closed_months', ()):
            book.close_month(month)

        return book


def _minor_units(amount, minor_unit):
    scaled = amount * minor_unit

    if scaled != scaled.to_integral_value():
        raise MonthEndError(
            'Amount %s can not be represented exactly in minor units of 1/%s.' % (amount, minor_unit)
        )

    return int(scaled)


def allocate(contract_versions, settlement_calendar, posted_entries, receipts, minor_unit=100,
             open_month=None, closed_months=None):
    """
    One-shot month-end allocation.

    :param contract_versions:
        Contract versions, as :class:`ContractVersion` instances, dictionaries
        or sequences. See :meth:`MonthEndBook.submit`.
    :param settlement_calendar:
        ``(day, month)`` rows mapping every billable day to an attribution
        month. See :meth:`MonthEndBook.calendar`.
    :param posted_entries:
        Already-issued ledger entries. See :meth:`MonthEndBook.add_entries`.
    :param receipts:
        Ledger receipts. See :meth:`MonthEndBook.receive`.
    :param minor_unit:
        The number of minor units in one major unit.
    :param open_month:
        The open attribution month for closed attribution months.
    :param closed_months:
        Attribution months already closed.
    :returns:
        A :class:`MonthEndResult`.
    """
    book = MonthEndBook(minor_unit)

    if settlement_calendar is not None:
        book.calendar(settlement_calendar)

    for month in closed_months or ():
        book.close_month(month)

    book.submit(contract_versions)
    book.add_entries(posted_entries)

    if receipts is not None:
        book.receive_many(receipts)

    return book.allocate(open_month=open_month)

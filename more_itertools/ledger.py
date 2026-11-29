"""Reconciliation-log sharding and roll merging.

A reconciliation roll is one numbered stream of events.  Collection stations
each own one contiguous slice (a shard) of the roll and may open the original
log only once.  This module lets a station turn its slice into a *handover*
(:class:`LedgerHandoff`) that is small enough to file away, and lets an
ingestion process in another process rebuild and validate the whole roll from
nothing but those handovers.

Event model
-----------

A station feeds events in original-sequence order.  Every event is a tuple:

* ``('open', ticket)`` - a work order starts;
* ``('accept', ticket)`` / ``('withdraw', ticket)`` - the innermost open work
  order closes; the ticket must match the innermost one;
* ``('entry', ref)`` - a business record.  ``ref`` is a short archive
  reference (see :class:`LedgerArchive`); the body never enters the handover.
  The record belongs to the innermost open work order.

A work order accepted only means that *its own* slice passed.  Records leave
the station only once every enclosing work order has also been accepted.  A
withdraw keeps the withdrawing ticket and the original sequence numbers, for
both its own records and records of work orders caught inside it.

Handover size
-------------

Paired, record-free nested work orders collapse into plain coverage
intervals, so a million of them cost a fixed amount of interval data.  The
handover grows only with boundary markers still needing a neighbouring shard,
business-record references, closures of independent or record-bearing work
orders, and coverage intervals.
"""

from collections import namedtuple
from pickle import dumps, loads

__all__ = [
    'LedgerArchive',
    'LedgerDelivery',
    'LedgerEntry',
    'LedgerError',
    'LedgerFailure',
    'LedgerHandoff',
    'LedgerMark',
    'LedgerMerger',
    'LedgerReceipt',
    'LedgerRun',
    'LedgerShard',
    'combine_handoffs',
    'merge_ledgers',
    'read_ledger',
]

ACCEPT = 'accept'
WITHDRAW = 'withdraw'
OPEN = 'open'
ENTRY = 'entry'


class LedgerError(ValueError):
    """Raised on structural misuse of the ledger API."""


# A marker on the log.  ``seq`` is ``None`` for inherited open markers whose
# original sequence number lives in a shard that has not been merged yet.
LedgerMark = namedtuple('LedgerMark', ('seq', 'kind', 'ticket'))

# A business record: original sequence, owning ticket, short archive ref.
LedgerEntry = namedtuple('LedgerEntry', ('seq', 'ticket', 'ref'))

# A record-bearing run of one ticket, as rebuilt by the merger.  ``wseq`` and
# ``wticket`` identify the withdraw that settles a withdrawn run (either the
# ticket's own withdraw or an enclosing one).
LedgerRun = namedtuple(
    'LedgerRun', ('lo', 'hi', 'status', 'ticket', 'wseq', 'wticket')
)

# A withdraw receipt: where the withdraw happened, which ticket withdrew, and
# the original sequence numbers of the records it blocks.
LedgerReceipt = namedtuple('LedgerReceipt', ('seq', 'ticket', 'original_seqs'))

# A settled, independently deliverable work order.
LedgerDelivery = namedtuple(
    'LedgerDelivery',
    ('ticket', 'status', 'lo', 'hi', 'entries', 'receipt'),
)

# A validation problem.  ``kind`` is 'close' (a local close marker named the
# wrong ticket), 'mismatch' (boundary stacks disagree) or 'tail' (the roll
# ended with work orders still open).
LedgerFailure = namedtuple(
    'LedgerFailure', ('seq', 'expected', 'actual', 'kind')
)


def _merge_intervals(intervals):
    """Merge overlapping or adjacent ``(lo, hi)`` coverage intervals."""
    merged = []
    for lo, hi in sorted(
        intervals, key=lambda item: (item[0] is None, item[0])
    ):
        if merged and lo is not None and lo <= merged[-1][1] + 1:
            if hi > merged[-1][1]:
                merged[-1] = (merged[-1][0], hi)
        else:
            merged.append((lo, hi))
    return merged


def _add_interval(intervals, lo, hi):
    """Add one interval to an already-merged interval list in linear time."""
    if intervals and lo is not None and lo <= intervals[-1][1] + 1:
        if hi > intervals[-1][1]:
            intervals[-1] = (intervals[-1][0], hi)
    else:
        intervals.append((lo, hi))


class LedgerArchive:
    """File business-record bodies away and hand out short references."""

    def __init__(self):
        self._bodies = {}
        self._next = 0

    def store(self, seq, ticket, body):
        """Store *body* and return a compact reference for the log entry."""
        ref = f'r{self._next}'
        self._next += 1
        self._bodies[ref] = (seq, ticket, body)
        return ref

    def resolve(self, ref):
        """Return the archived body for a handover reference."""
        return self._bodies[ref][2]

    def locate(self, ref):
        """Return the ``(seq, ticket, body)`` archived for *ref*."""
        return self._bodies[ref]


class LedgerShard:
    """Read one station's slice of the original log, exactly once.

    ``start`` and ``end`` are the inclusive original sequence numbers owned by
    this station.  ``inherited`` lists the tickets already open when the slice
    begins, from outermost to innermost; their original open sequence numbers
    are unknown until an earlier shard arrives and are resolved at merge time.
    """

    def __init__(self, start, end, inherited=()):
        if start > end:
            raise LedgerError('empty shard range')
        self.start = start
        self.end = end
        self._start_stack = tuple(
            LedgerMark(None, OPEN, ticket) for ticket in inherited
        )
        self._stack = list(self._start_stack)
        self._tickets = {
            mark.ticket: {
                'open': None,
                'records': 0,
                'local': False,
                'root': False,
                'nested': False,
            }
            for mark in self._start_stack
        }
        # (open_seq_or_None, close mark) for inherited, record-bearing or
        # independent tickets; paired empty nested tickets never reach it.
        self._closures = []
        # Root-level tickets that closed locally, with a flag telling whether
        # they were leaf tickets (no other ticket opened inside them).
        self._roots = []
        self._used = {mark.ticket for mark in self._start_stack}
        self._entries = []
        self._ranges = []
        self._failures = []
        self._expected = start
        self._closed = False
        self._handoff = None

    @property
    def closed(self):
        return self._closed

    def feed(self, events):
        """Consume the slice's events in original-sequence order."""
        if self._closed:
            raise LedgerError('shard already closed')
        for event in events:
            self._consume(event)
        return self

    def _consume(self, event):
        kind = event[0]
        seq = self._expected
        if seq > self.end:
            raise LedgerError('more events than the shard range allows')
        if kind == ENTRY:
            if not self._stack:
                raise LedgerError(f'business record at {seq} has no ticket')
            ticket = self._stack[-1].ticket
            self._tickets[ticket]['records'] += 1
            self._entries.append(LedgerEntry(seq, ticket, event[1]))
        elif kind == OPEN:
            ticket = event[1]
            if ticket in self._used:
                raise LedgerError(f'ticket {ticket!r} cannot be opened twice')
            self._used.add(ticket)
            for mark in self._stack:
                self._tickets[mark.ticket]['nested'] = True
            self._tickets[ticket] = {
                'open': seq,
                'records': 0,
                'local': True,
                'root': not self._stack,
                'nested': False,
            }
            self._stack.append(LedgerMark(seq, OPEN, ticket))
        elif kind in (ACCEPT, WITHDRAW):
            self._close(seq, kind, event[1])
        else:
            raise LedgerError(f'unknown event kind {kind!r}')
        self._expected += 1

    def _close(self, seq, kind, ticket):
        if not self._stack:
            raise LedgerError(f'close marker at {seq} with no open ticket')
        top = self._stack[-1]
        if top.ticket != ticket:
            # Keep the handover usable: treat the innermost ticket as the
            # intended target and let the merger report the failure.
            self._failures.append(
                LedgerFailure(seq, top.ticket, ticket, 'close')
            )
            ticket = top.ticket
        info = self._tickets.pop(ticket)
        mark = LedgerMark(seq, kind, ticket)
        self._stack.pop()
        if info['root'] and not info['nested']:
            self._roots.append(mark)
        if not info['local'] or info['records'] or info['root']:
            self._closures.append((info['open'], mark))
        if info['open'] is not None:
            _add_interval(self._ranges, info['open'], seq)

    def close(self):
        """Close the original log and freeze the saveable handover."""
        if self._closed:
            return self._handoff
        if self._expected != self.end + 1:
            raise LedgerError(
                f'shard {self.start}-{self.end} is missing events'
            )
        self._closed = True
        self._handoff = LedgerHandoff(
            start=self.start,
            end=self.end,
            complete=True,
            start_stack=tuple(self._start_stack),
            end_stack=tuple(self._stack),
            closures=tuple(self._closures),
            roots=tuple(self._roots),
            ranges=tuple(self._ranges),
            entries=tuple(self._entries),
            failures=tuple(self._failures),
        )
        return self._handoff

    def handoff(self):
        """Return the handover, closing the shard first if still open."""
        if not self._closed:
            self.close()
        return self._handoff


class LedgerHandoff:
    """Saveable handover data for one shard or combined segment.

    Instances round-trip through :meth:`to_bytes` / :meth:`from_bytes`, so an
    ingestion process never needs the original log or the station process.
    """

    __slots__ = (
        'start',
        'end',
        'complete',
        'start_stack',
        'end_stack',
        'closures',
        'roots',
        'ranges',
        'entries',
        'failures',
    )

    def __init__(
        self,
        start,
        end,
        complete,
        start_stack,
        end_stack,
        closures,
        roots,
        ranges,
        entries,
        failures,
    ):
        self.start = start
        self.end = end
        self.complete = complete
        self.start_stack = tuple(start_stack)
        self.end_stack = tuple(end_stack)
        self.closures = tuple(closures)
        self.roots = tuple(roots)
        self.ranges = tuple(ranges)
        self.entries = tuple(entries)
        self.failures = tuple(failures)

    def to_bytes(self):
        """Serialise to bytes for filing or transfer to another process."""
        return dumps(self, protocol=5)

    @classmethod
    def from_bytes(cls, data):
        """Rebuild a handover previously produced by :meth:`to_bytes`."""
        handover = loads(data)
        if not isinstance(handover, cls):
            raise LedgerError('bytes do not contain a ledger handover')
        return handover

    def __repr__(self):
        return (
            f'LedgerHandoff(start={self.start}, end={self.end}, '
            f'entries={len(self.entries)}, closures={len(self.closures)}, '
            f'intervals={len(self.ranges)})'
        )


def read_ledger(events, start, end, inherited=()):
    """Convenience entry point: read one slice and return its handover."""
    shard = LedgerShard(start, end, inherited=inherited)
    shard.feed(events)
    return shard.close()


def combine_handoffs(left, right):
    """Combine two adjacent handovers into one larger handover segment.

    The segments need not start at the roll's first sequence, so shards that
    arrived early can be filed together while an earlier shard is still
    missing.  Boundary stack disagreements are recorded as failures instead of
    raising, keeping the combined data available for auditing.
    """
    if left.end + 1 != right.start:
        raise LedgerError('handovers are not adjacent')
    failures = list(left.failures) + list(right.failures)
    left_names = [mark.ticket for mark in left.end_stack]
    right_names = [mark.ticket for mark in right.start_stack]
    if left_names != right_names:
        failures.append(
            LedgerFailure(right.start, None, tuple(right_names), 'mismatch')
        )
    seen = {}
    entries = list(left.entries) + list(right.entries)
    for entry in entries:
        previous = seen.get(entry.seq)
        if previous is not None and previous != entry:
            raise LedgerError(
                f'conflicting record references at sequence {entry.seq}'
            )
        seen[entry.seq] = entry
    open_seqs = {}
    for handover in (left, right):
        for mark in handover.start_stack + handover.end_stack:
            if mark.seq is not None:
                open_seqs[mark.ticket] = mark.seq
        for open_seq, close in handover.closures:
            if open_seq is not None:
                open_seqs[close.ticket] = open_seq
    closures = []
    for open_seq, close in tuple(left.closures) + tuple(right.closures):
        if open_seq is None:
            open_seq = open_seqs.get(close.ticket)
        closures.append((open_seq, close))

    def resolve(marks):
        resolved = []
        for mark in marks:
            seq = mark.seq
            if seq is None:
                seq = open_seqs.get(mark.ticket)
            resolved.append(LedgerMark(seq, mark.kind, mark.ticket))
        return tuple(resolved)

    return LedgerHandoff(
        start=left.start,
        end=right.end,
        complete=left.complete and right.complete,
        start_stack=resolve(left.start_stack),
        end_stack=resolve(right.end_stack),
        closures=tuple(closures),
        roots=tuple(left.roots) + tuple(right.roots),
        ranges=tuple(_merge_intervals(list(left.ranges) + list(right.ranges))),
        entries=tuple(entries),
        failures=tuple(sorted(failures, key=lambda failure: failure.seq)),
    )


class LedgerMerger:
    """Rebuild a roll from handovers, in any arrival order.

    Only handover data is read; original logs may already be closed.  Shards
    may arrive in any order and adjacent handovers can be combined (see
    :func:`combine_handoffs`) before the whole roll is present.  State is
    recomputed from the handovers on every addition, so the same handovers
    give the same result regardless of arrival order.
    """

    def __init__(self, start, end):
        self.start = start
        self.end = end
        self._segments = {}
        self._entries = {}
        self._delivered = {}
        self._runs = []
        self._root_accepted = {}
        self._open_at_end = {}
        self._error = None
        self._tail = None
        self._prefix_end = start - 1
        self._finalized = False

    @property
    def prefix_end(self):
        """Last sequence of the continuously covered prefix."""
        return self._prefix_end

    @property
    def error(self):
        """First :class:`LedgerFailure` inside the confirmed prefix."""
        return self._error

    @property
    def tail(self):
        """Unclosed-tail failure, once the complete roll has been finalised."""
        return self._tail

    @property
    def finalized(self):
        return self._finalized

    def add(self, handover):
        """Add one shard's handover and recompute the roll state."""
        if self._finalized:
            raise LedgerError('merger already finalised')
        if handover.start < self.start or handover.end > self.end:
            raise LedgerError('handover falls outside the roll range')
        if handover.start in self._segments:
            raise LedgerError(
                f'shard starting at {handover.start} added twice'
            )
        for segment in self._segments.values():
            if handover.start <= segment.end and segment.start <= handover.end:
                raise LedgerError('handover overlaps an existing shard')
        self._segments[handover.start] = handover
        for entry in handover.entries:
            existing = self._entries.get(entry.seq)
            if existing is not None and existing != entry:
                raise LedgerError(
                    f'conflicting record references at sequence {entry.seq}'
                )
            self._entries[entry.seq] = entry
        self._recompute()
        return self

    def _ordered_prefix(self):
        segments = []
        cursor = self.start
        while cursor in self._segments:
            segment = self._segments[cursor]
            segments.append(segment)
            cursor = segment.end + 1
        return segments

    def _recompute(self):
        prefix = self._ordered_prefix()
        self._prefix_end = prefix[-1].end if prefix else self.start - 1
        open_seqs, closes = self._ticket_tables(prefix)
        failures = self._replay(prefix)
        for segment in prefix:
            failures.extend(segment.failures)
        self._error = min(
            failures, key=lambda failure: failure.seq, default=None
        )
        self._tail = None
        self._root_accepted = {
            mark.ticket: mark
            for segment in prefix
            for mark in segment.roots
            if mark.kind == ACCEPT
        }
        self._runs = self._build_runs(prefix, open_seqs, closes)
        self._apply_withdraws(prefix, open_seqs)
        if prefix:
            self._open_at_end = {
                ticket: open_seqs.get(ticket)
                for mark in prefix[-1].end_stack
                for ticket in (mark.ticket,)
            }
        else:
            self._open_at_end = {}

    def _ticket_tables(self, prefix):
        """Ticket -> open sequence, and ticket -> its closing mark."""
        open_seqs = {}
        closes = {}
        for segment in prefix:
            for mark in segment.start_stack + segment.end_stack:
                if mark.seq is not None:
                    open_seqs[mark.ticket] = mark.seq
            for open_seq, close in segment.closures:
                if open_seq is not None:
                    open_seqs[close.ticket] = open_seq
                closes[close.ticket] = close
        return open_seqs, closes

    def _replay(self, prefix):
        """Replay retained markers to validate nesting across boundaries."""
        if not prefix:
            return []
        failures = []
        stack = [mark.ticket for mark in prefix[0].start_stack]
        for index, segment in enumerate(prefix):
            if index:
                expected = list(stack)
                actual = [mark.ticket for mark in segment.start_stack]
                if expected != actual:
                    failures.append(
                        LedgerFailure(
                            self._first_mismatch_seq(
                                prefix, index, expected, actual
                            ),
                            None,
                            tuple(actual),
                            'mismatch',
                        )
                    )
                    break
            events = []
            for open_seq, close in segment.closures:
                if open_seq is not None:
                    events.append((open_seq, OPEN, close.ticket))
                events.append((close.seq, close.kind, close.ticket))
            for mark in segment.end_stack:
                if mark.seq is not None and mark.ticket not in stack:
                    events.append((mark.seq, OPEN, mark.ticket))
            for seq, kind, ticket in sorted(events):
                if kind == OPEN:
                    if ticket not in stack:
                        stack.append(ticket)
                else:
                    if not stack or stack[-1] != ticket:
                        failures.append(
                            LedgerFailure(
                                seq,
                                stack[-1] if stack else None,
                                ticket,
                                'mismatch',
                            )
                        )
                    else:
                        stack.pop()
        return failures

    @staticmethod
    def _first_mismatch_seq(prefix, index, expected, actual):
        """Sequence of the close that first breaks the boundary contract."""
        for position, ticket in enumerate(actual):
            if position >= len(expected) or expected[position] != ticket:
                segment = prefix[index]
                for open_seq, close in segment.closures:
                    if close.ticket == ticket:
                        return close.seq
                return segment.start
        return prefix[index].start

    def _build_runs(self, prefix, open_seqs, closes):
        """Rebuild one run per record-bearing ticket from entry references."""
        by_ticket = {}
        for segment in prefix:
            for entry in segment.entries:
                by_ticket.setdefault(entry.ticket, []).append(entry)
        runs = []
        for ticket, entries in by_ticket.items():
            if ticket not in open_seqs:
                # The opening shard is still missing: stay pending.
                continue
            entries.sort(key=lambda entry: entry.seq)
            close = closes.get(ticket)
            lo = open_seqs[ticket]
            hi = close.seq if close is not None else entries[-1].seq
            if close is not None and close.kind == WITHDRAW:
                run = LedgerRun(lo, hi, WITHDRAW, ticket, close.seq, ticket)
            else:
                run = LedgerRun(lo, hi, ACCEPT, ticket, None, None)
            runs.append(run)
        runs.sort(key=lambda run: run.lo)
        return runs

    def _apply_withdraws(self, prefix, open_seqs):
        """Mark accepted runs caught by an enclosing withdraw as withdrawn."""
        blockers = []
        for segment in prefix:
            for open_seq, close in segment.closures:
                if close.kind != WITHDRAW:
                    continue
                resolved_open = open_seq
                if resolved_open is None:
                    if close.ticket not in open_seqs:
                        # The opening shard is still missing: stay pending.
                        continue
                    resolved_open = open_seqs[close.ticket]
                blockers.append((resolved_open, close))
        for open_seq, close in blockers:
            for index, run in enumerate(self._runs):
                if run.status != ACCEPT:
                    continue
                if run.lo >= open_seq and run.hi <= close.seq:
                    self._runs[index] = LedgerRun(
                        run.lo,
                        run.hi,
                        WITHDRAW,
                        run.ticket,
                        close.seq,
                        close.ticket,
                    )

    def _is_due(self, run):
        edge = self._error.seq if self._error is not None else None
        if run.hi > self._prefix_end:
            return False
        if run.status == WITHDRAW:
            # A withdraw is already final; enclosing tickets cannot change it.
            settle_seq = run.wseq
        else:
            settle_seq = run.hi
            # An accept only means this ticket passed; records stay pending
            # until it and every enclosing ticket have closed.  An unknown
            # open sequence means an enclosing shard has not arrived yet.
            if any(
                open_seq is None or open_seq <= run.lo
                for open_seq in self._open_at_end.values()
            ):
                return False
        if edge is not None and settle_seq >= edge:
            return False
        return True

    def runs_due(self):
        """Record-bearing runs settled inside the confirmed prefix.

        Accepted runs stay pending while an enclosing ticket is still open,
        and anything at or beyond the first failure stays pending until a
        corrected handover resolves it.
        """
        due = [
            run
            for run in self._runs
            if run.ticket not in self._delivered and self._is_due(run)
        ]
        due.sort(key=lambda run: run.lo)
        return due

    def deliver(self, archive=None):
        """Hand over every due independent work order, each one exactly once.

        Withdrawn runs come back with a :class:`LedgerReceipt`; accepted runs
        carry their ordered record references.  Settled independent leaf work
        orders without records (such as a fully accepted root ticket) are
        handed over as empty deliveries.  If *archive* is given, entry refs
        are resolved to archived bodies on the returned entries.
        """
        edge = self._error.seq if self._error is not None else None
        runs_by_ticket = {run.ticket: run for run in self._runs}
        pending = []
        for run in self.runs_due():
            pending.append((run.lo, run.ticket))
        for ticket, close in self._root_accepted.items():
            if ticket in self._delivered or ticket in runs_by_ticket:
                continue
            if edge is not None and close.seq >= edge:
                continue
            pending.append((self._open_seq(ticket), ticket))
        entries_by_ticket = {}
        for entry in self._entries.values():
            entries_by_ticket.setdefault(entry.ticket, []).append(entry)
        for entries in entries_by_ticket.values():
            entries.sort(key=lambda entry: entry.seq)
        deliveries = []
        for lo, ticket in sorted(pending):
            run = runs_by_ticket.get(ticket)
            if run is None:
                close = self._root_accepted[ticket]
                delivery = LedgerDelivery(
                    ticket, ACCEPT, lo, close.seq, (), None
                )
            else:
                entries = tuple(entries_by_ticket.get(ticket, ()))
                if archive is not None:
                    entries = tuple(
                        LedgerEntry(
                            entry.seq,
                            entry.ticket,
                            archive.resolve(entry.ref),
                        )
                        for entry in entries
                    )
                receipt = None
                if run.status == WITHDRAW:
                    receipt = LedgerReceipt(
                        run.wseq,
                        run.wticket,
                        tuple(entry.seq for entry in entries),
                    )
                delivery = LedgerDelivery(
                    ticket, run.status, run.lo, run.hi, entries, receipt
                )
            self._delivered[ticket] = delivery
            deliveries.append(delivery)
        return deliveries

    def _open_seq(self, ticket):
        for segment in self._ordered_prefix():
            for mark in segment.start_stack + segment.end_stack:
                if mark.ticket == ticket and mark.seq is not None:
                    return mark.seq
            for open_seq, close in segment.closures:
                if close.ticket == ticket and open_seq is not None:
                    return open_seq
        raise LedgerError(f'no open position known for ticket {ticket!r}')

    @property
    def deliveries(self):
        """All work orders handed over so far, in original-sequence order."""
        return sorted(
            self._delivered.values(), key=lambda delivery: delivery.lo
        )

    @property
    def receipts(self):
        """Withdraw receipts among the deliveries, in original-sequence order."""
        return [
            delivery.receipt
            for delivery in self.deliveries
            if delivery.receipt is not None
        ]

    def finalize(self):
        """Finish the roll.

        Requires every shard of ``start..end`` to be present.  An unclosed
        tail is reported as a failure whose sequence is the open position of
        the innermost leftover work order.
        """
        covered = self._ordered_prefix()
        if not covered or covered[-1].end != self.end:
            raise LedgerError('roll is not fully covered yet')
        self._finalized = True
        tail_stack = covered[-1].end_stack
        if tail_stack:
            top = tail_stack[-1]
            open_seqs, _ = self._ticket_tables(covered)
            self._tail = LedgerFailure(
                open_seqs.get(top.ticket, top.seq), top.ticket, None, 'tail'
            )
            if self._error is None:
                self._error = self._tail
        return self


def merge_ledgers(start, end, handovers):
    """Convenience entry point: build a merger from handovers in one call."""
    merger = LedgerMerger(start, end)
    for handover in handovers:
        merger.add(handover)
    return merger

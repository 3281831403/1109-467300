from pickle import dumps
from unittest import TestCase

import more_itertools as mi
from more_itertools.ledger import LedgerArchive, LedgerMerger, LedgerShard


def build(events, start, inherited=()):
    end = start + len(events) - 1
    shard = LedgerShard(start, end, inherited=inherited)
    shard.feed(events)
    return shard.close()


def make_a(last_ticket='对账'):
    return build(
        [
            ('open', '校准'),
            ('accept', '校准'),
            ('open', '总账'),
            ('open', last_ticket),
        ],
        1,
    )


def make_b(archive):
    events = []
    for index in range(1_000_000):
        events.append(('open', f'空{index}'))
        events.append(('accept', f'空{index}'))
    events += [
        ('open', '内审'),
        ('entry', archive.store(0, '内审', '内审正文')),
        ('accept', '内审'),
        ('open', '抽检'),
        ('entry', archive.store(0, '抽检', '抽检正文')),
        ('withdraw', '抽检'),
        ('accept', '对账'),
        ('open', '补录'),
        ('entry', archive.store(0, '补录', '补录正文')),
    ]
    return build(events, 5, inherited=('总账', '对账'))


def make_c(b_end, correct_close=True, final_accept=False, close_count=2):
    events = [('accept', '补录' if correct_close else '对账')]
    events.append(('accept' if final_accept else 'withdraw', '总账'))
    return build(events[:close_count], b_end + 1, inherited=('总账', '补录'))


def accepted_tickets(merger, archive=None):
    merger.deliver(archive)
    return [
        delivery.ticket
        for delivery in merger.deliveries
        if delivery.status == 'accept'
    ]


class LedgerShardTests(TestCase):
    def test_lifecycle_and_guards(self):
        shard = LedgerShard(1, 2)
        shard.feed([('open', 'a'), ('entry', 'r0')])
        with self.assertRaises(mi.LedgerError):
            shard.feed([('entry', 'r1')])  # range exhausted
        shard2 = LedgerShard(1, 2)
        shard2.feed([('open', 'a')])
        with self.assertRaises(mi.LedgerError):
            shard2.close()  # missing events
        with self.assertRaises(mi.LedgerError):
            LedgerShard(2, 1)
        shard3 = LedgerShard(1, 4)
        shard3.feed([('open', 'a'), ('accept', 'a')])
        with self.assertRaises(mi.LedgerError):
            shard3.feed([('open', 'a')])  # ticket used twice
        shard4 = LedgerShard(1, 2)
        with self.assertRaises(mi.LedgerError):
            shard4.feed([('entry', 'r0')])  # no open ticket
        shard5 = LedgerShard(1, 2)
        shard5.feed([('open', 'a')])
        # A wrong close ticket is a soft failure, not a reading exception.
        shard5.feed([('withdraw', 'b')])
        handoff = shard5.handoff()
        self.assertTrue(shard5.closed)
        self.assertIs(shard5.close(), handoff)
        self.assertEqual(handoff.failures[0].actual, 'b')
        with self.assertRaises(mi.LedgerError):
            shard5.feed([('accept', 'a')])

    def test_empty_tickets_collapse_to_intervals(self):
        archive = LedgerArchive()
        handoff = make_b(archive)
        blob = handoff.to_bytes()
        self.assertLess(len(blob), 16 * 1024)
        # The million empty tickets leave no closure; only the two
        # record-bearing leaf tickets and the inherited 对账 remain.
        self.assertEqual(
            [close.ticket for _, close in handoff.closures],
            ['内审', '抽检', '对账'],
        )
        self.assertEqual(len(handoff.ranges), 1)
        self.assertEqual(len(handoff.entries), 3)
        # Everything in B sits inside the inherited tickets, so no root-level
        # leaf ticket is produced here; 校准 is the only one and lives in A.
        self.assertEqual(handoff.roots, ())
        self.assertEqual([mark.ticket for mark in make_a().roots], ['校准'])
        restored = mi.LedgerHandoff.from_bytes(blob)
        self.assertEqual(restored.entries, handoff.entries)
        with self.assertRaises(mi.LedgerError):
            mi.LedgerHandoff.from_bytes(dumps(object()))

    def test_close_mismatch_is_soft_failure(self):
        shard = LedgerShard(1, 4, inherited=('outer',))
        shard.feed(
            [
                ('open', 'inner'),
                ('entry', 'r0'),
                ('accept', 'inner'),
                ('accept', 'wrong'),
            ]
        )
        handoff = shard.close()
        self.assertEqual(handoff.failures[0].seq, 4)
        self.assertEqual(handoff.failures[0].actual, 'wrong')
        self.assertEqual(handoff.failures[0].expected, 'outer')


class LedgerMergeScenarioTests(TestCase):
    def setUp(self):
        self.archive = LedgerArchive()
        self.b = make_b(self.archive)
        self.a = make_a()
        self.c = make_c(self.b.end)
        self.entry_seqs = {entry.ticket: entry.seq for entry in self.b.entries}
        self.chou_seq = next(
            close.seq for _, close in self.b.closures if close.ticket == '抽检'
        )
        self.duizhang_seq = next(
            close.seq for _, close in self.b.closures if close.ticket == '对账'
        )
        self.c_withdraw_seq = self.c.closures[-1][1].seq

    def receipts_by_ticket(self, merger):
        return {
            delivery.ticket: delivery.receipt
            for delivery in merger.deliveries
            if delivery.receipt is not None
        }

    def test_b_completes_before_a_arrives(self):
        merger = LedgerMerger(1, self.c.end)
        merger.add(self.b)
        self.assertEqual(merger.prefix_end, 0)
        self.assertEqual(merger.deliver(), [])
        self.assertIsNone(merger.error)

    def test_order_bc_then_a(self):
        merger = LedgerMerger(1, self.c.end)
        merger.add(mi.combine_handoffs(self.b, self.c))
        merger.add(self.a)
        merger.finalize()
        self.assertEqual(accepted_tickets(merger), ['校准'])
        self.assertEqual(merger.deliver(), [])  # each ticket handed once
        receipts = self.receipts_by_ticket(merger)
        self.assertEqual(set(receipts), {'抽检', '内审', '补录'})
        self.assertEqual(
            receipts['抽检'],
            mi.LedgerReceipt(
                self.chou_seq, '抽检', (self.entry_seqs['抽检'],)
            ),
        )
        for ticket in ('内审', '补录'):
            self.assertEqual(receipts[ticket].seq, self.c_withdraw_seq)
            self.assertEqual(receipts[ticket].ticket, '总账')
            self.assertEqual(
                receipts[ticket].original_seqs, (self.entry_seqs[ticket],)
            )

    def test_order_ab_then_c_matches(self):
        first = LedgerMerger(1, self.c.end)
        first.add(mi.combine_handoffs(self.a, self.b))
        # Settled prefix goes out early: 校准 and the final 抽检 receipt.
        self.assertEqual(accepted_tickets(first), ['校准'])
        first.add(self.c)
        first.finalize()
        accepted_tickets(first)

        second = LedgerMerger(1, self.c.end)
        second.add(mi.combine_handoffs(self.b, self.c))
        second.add(self.a)
        second.finalize()
        accepted_tickets(second)
        self.assertEqual(
            [tuple(delivery) for delivery in first.deliveries],
            [tuple(delivery) for delivery in second.deliveries],
        )

    def test_corrected_c_accepts_three_tickets_in_sequence(self):
        fixed = make_c(self.b.end, final_accept=True)
        merger = LedgerMerger(1, fixed.end)
        for handoff in (self.a, self.b, fixed):
            merger.add(handoff)
        merger.finalize()
        self.assertEqual(
            accepted_tickets(merger, archive=self.archive),
            ['校准', '内审', '补录'],
        )
        bodies = [
            delivery.entries[0].ref
            for delivery in merger.deliveries
            if delivery.ticket in ('内审', '补录')
        ]
        self.assertEqual(bodies, ['内审正文', '补录正文'])
        self.assertEqual(
            [receipt.ticket for receipt in merger.receipts], ['抽检']
        )
        self.assertEqual(merger.receipts[0].seq, self.chou_seq)
        accepted = [
            delivery
            for delivery in merger.deliveries
            if delivery.status == 'accept'
        ]
        los = [delivery.lo for delivery in accepted]
        self.assertEqual(los, sorted(los))
        self.assertEqual(len(los), 3)
        self.assertEqual(merger.deliver(), [])

    def test_error_locations_depend_on_completed_prefix(self):
        wrong_a = make_a(last_ticket='清查')
        wrong_c = make_c(self.b.end, correct_close=False)
        pending = LedgerMerger(1, wrong_c.end)
        pending.add(self.b)
        self.assertIsNone(pending.error)
        self.assertEqual(pending.deliver(), [])
        pending.add(wrong_a)
        self.assertEqual(pending.error.seq, self.duizhang_seq)
        self.assertEqual(accepted_tickets(pending), ['校准'])
        self.assertEqual(pending.deliver(), [])  # 校准 not re-handed

        fixed_prefix = LedgerMerger(1, wrong_c.end)
        for handoff in (self.a, self.b, wrong_c):
            fixed_prefix.add(handoff)
        self.assertEqual(fixed_prefix.error.seq, wrong_c.failures[0].seq)
        self.assertEqual(accepted_tickets(fixed_prefix), ['校准'])

    def test_tail_judged_only_when_roll_complete(self):
        tail_c = make_c(self.b.end, close_count=1)
        merger = LedgerMerger(1, tail_c.end)
        merger.add(self.a)
        merger.add(self.b)
        self.assertIsNone(merger.tail)
        merger.add(tail_c)
        merger.finalize()
        self.assertEqual(merger.tail.kind, 'tail')
        self.assertEqual(merger.tail.seq, 3)
        self.assertEqual(merger.tail.expected, '总账')
        with self.assertRaises(mi.LedgerError):
            LedgerMerger(1, tail_c.end).add(self.a).finalize()

    def test_segment_combination_and_boundary_mismatch(self):
        with self.assertRaises(mi.LedgerError):
            mi.combine_handoffs(self.a, self.c)  # not adjacent
        good = mi.combine_handoffs(self.a, self.b)
        self.assertEqual(good.failures, ())
        # Locally valid closing, but the inherited stack disagrees with the
        # left segment's end stack: only a boundary mismatch is recorded.
        shifted = build(
            [('accept', '其他')], self.b.end + 1, inherited=('总账', '其他')
        )
        bad = mi.combine_handoffs(self.b, shifted)
        self.assertEqual(len(bad.failures), 1)
        self.assertEqual(bad.failures[0].kind, 'mismatch')
        self.assertEqual(bad.failures[0].seq, shifted.start)

    def test_merge_reads_only_serialized_handovers(self):
        # Simulate another process: rebuild purely from filed bytes.
        payload = [handoff.to_bytes() for handoff in (self.a, self.b, self.c)]
        merger = mi.merge_ledgers(
            1, self.c.end, map(mi.LedgerHandoff.from_bytes, payload)
        )
        merger.finalize()
        self.assertEqual(accepted_tickets(merger), ['校准'])
        self.assertEqual(len(merger.receipts), 3)


class LedgerGeneralSemanticsTests(TestCase):
    def test_nested_accepts_require_outer_accept(self):
        archive = LedgerArchive()
        left = build(
            [
                ('open', 'outer'),
                ('open', 'inner'),
                ('entry', archive.store(0, 'inner', 'body')),
                ('accept', 'inner'),
            ],
            1,
        )
        merger = LedgerMerger(1, 5)
        merger.add(left)
        # The inner ticket passed, but the outer ticket is still open.
        self.assertEqual(accepted_tickets(merger), [])
        right = build([('accept', 'outer')], 5, inherited=('outer',))
        merger.add(right)
        merger.finalize()
        # Once the outer ticket accepts, the inner records go out once;
        # the envelope ticket itself is never delivered.
        self.assertEqual(accepted_tickets(merger, archive), ['inner'])
        self.assertEqual(
            [delivery.ticket for delivery in merger.deliveries], ['inner']
        )
        self.assertEqual(merger.deliveries[0].entries[0].ref, 'body')

    def test_inner_withdraw_keeps_its_own_ticket_and_sequence(self):
        archive = LedgerArchive()
        left = build(
            [
                ('open', 'outer'),
                ('open', 'inner'),
                ('entry', archive.store(0, 'inner', 'body')),
                ('withdraw', 'inner'),
            ],
            1,
        )
        right = build([('accept', 'outer')], 5, inherited=('outer',))
        merger = LedgerMerger(1, 5)
        merger.add(left)
        # A withdraw is final even while an outer ticket is still open.
        merger.deliver()
        receipt = merger.receipts
        self.assertEqual(len(receipt), 1)
        self.assertEqual(receipt[0].ticket, 'inner')
        self.assertEqual(receipt[0].original_seqs, (3,))
        merger.add(right)
        merger.finalize()
        delivery = merger.deliveries[0]
        self.assertEqual(delivery.ticket, 'inner')
        self.assertEqual(delivery.receipt.ticket, 'inner')
        self.assertEqual(delivery.receipt.seq, 4)

    def test_outer_withdraw_blocks_inner_accepted_records(self):
        archive = LedgerArchive()
        left = build(
            [
                ('open', 'outer'),
                ('open', 'inner'),
                ('entry', archive.store(0, 'inner', 'body')),
                ('accept', 'inner'),
            ],
            1,
        )
        right = build([('withdraw', 'outer')], 5, inherited=('outer',))
        merger = LedgerMerger(1, 5)
        merger.add(left)
        self.assertEqual(merger.deliver(), [])
        merger.add(right)
        merger.finalize()
        merger.deliver()
        delivery = merger.deliveries[0]
        self.assertEqual(delivery.ticket, 'inner')
        self.assertEqual(delivery.receipt.ticket, 'outer')
        self.assertEqual(delivery.receipt.seq, 5)
        self.assertEqual(delivery.receipt.original_seqs, (3,))

    def test_pickle_roundtrip_preserves_all_fields(self):
        archive = LedgerArchive()
        handoff = make_b(archive)
        restored = mi.LedgerHandoff.from_bytes(handoff.to_bytes())
        for field in mi.LedgerHandoff.__slots__:
            self.assertEqual(getattr(restored, field), getattr(handoff, field))

    def test_unclosed_root_ticket_stays_pending(self):
        archive = LedgerArchive()
        handoff = build(
            [
                ('open', 'a'),
                ('entry', archive.store(0, 'a', 'x')),
                ('accept', 'a'),
                ('open', 'b'),
                ('entry', archive.store(0, 'b', 'y')),
            ],
            1,
        )
        merger = LedgerMerger(1, 5)
        merger.add(handoff)
        # Ticket b is still open at the end, so its records cannot leave.
        self.assertEqual(accepted_tickets(merger), ['a'])
        closing = build([('accept', 'b')], 6, inherited=('b',))
        merger2 = LedgerMerger(1, 6)
        merger2.add(handoff)
        merger2.add(closing)
        merger2.finalize()
        self.assertEqual(accepted_tickets(merger2, archive), ['a', 'b'])

    def test_incremental_delivery_is_idempotent(self):
        archive = LedgerArchive()
        handoff = build(
            [
                ('open', 'a'),
                ('entry', archive.store(0, 'a', 'x')),
                ('accept', 'a'),
                ('open', 'b'),
                ('entry', archive.store(0, 'b', 'y')),
                ('accept', 'b'),
            ],
            1,
        )
        merger = LedgerMerger(1, 6)
        merger.add(handoff)
        first = merger.deliver()
        self.assertEqual(len(first), 2)
        self.assertEqual(merger.deliver(), [])
        self.assertEqual(accepted_tickets(merger, archive), ['a', 'b'])


class LedgerGuardTests(TestCase):
    def test_archive_locate(self):
        archive = LedgerArchive()
        ref = archive.store(7, 'a', 'body')
        self.assertEqual(archive.locate(ref), (7, 'a', 'body'))

    def test_shard_event_guards(self):
        shard = LedgerShard(1, 2)
        with self.assertRaises(mi.LedgerError):
            shard.feed([('bogus', 'a')])
        with self.assertRaises(mi.LedgerError):
            LedgerShard(1, 1).feed([('accept', 'a')])  # empty stack
        shard3 = LedgerShard(1, 3)
        shard3.feed([('open', 'a'), ('withdraw', 'a')])
        with self.assertRaises(mi.LedgerError):
            shard3.feed([('open', 'a')])  # ticket name reused

    def test_handoff_repr_and_read_ledger_helper(self):
        handoff = mi.read_ledger([('open', 'a'), ('accept', 'a')], 1, 2)
        self.assertIn('LedgerHandoff', repr(handoff))

    def test_merger_guards(self):
        handoff = build([('open', 'a'), ('accept', 'a')], 1)
        merger = LedgerMerger(1, 2)
        with self.assertRaises(mi.LedgerError):
            merger.add(build([('open', 'a')], 3, inherited=('a',)))
        out_of_range = build([('open', 'a')], 9)
        with self.assertRaises(mi.LedgerError):
            LedgerMerger(1, 2).add(out_of_range)
        merger.add(handoff)
        with self.assertRaises(mi.LedgerError):
            merger.add(handoff)  # same start twice
        overlapping = build([('open', 'b')], 2)
        with self.assertRaises(mi.LedgerError):
            merger.add(overlapping)
        merger.finalize()
        self.assertTrue(merger.finalized)
        with self.assertRaises(mi.LedgerError):
            merger.add(build([('open', 'c')], 3))

    def test_finalize_requires_full_coverage(self):
        merger = LedgerMerger(1, 4)
        merger.add(build([('open', 'a'), ('accept', 'a')], 1))
        with self.assertRaises(mi.LedgerError):
            merger.finalize()

    def test_conflicting_record_references_rejected(self):
        first = build([('open', 'a'), ('entry', 'r0')], 1)
        tampered = mi.LedgerHandoff(
            start=3,
            end=4,
            complete=True,
            start_stack=(mi.LedgerMark(None, 'open', 'a'),),
            end_stack=(),
            closures=((None, mi.LedgerMark(4, 'accept', 'a')),),
            roots=(),
            ranges=(),
            entries=(
                mi.LedgerEntry(2, 'a', 'different-ref'),
                mi.LedgerEntry(3, 'a', 'r1'),
            ),
            failures=(),
        )
        with self.assertRaises(mi.LedgerError):
            LedgerMerger(1, 4).add(first).add(tampered)

    def test_missing_opening_shard_keeps_records_pending(self):
        # The roll itself starts mid-ticket, so the open sequence never
        # arrives: accepted and withdrawn records both stay pending.
        accepted_segment = build(
            [('entry', 'r0'), ('accept', 'a')], 1, inherited=('a',)
        )
        merger = LedgerMerger(1, 2)
        merger.add(accepted_segment)
        self.assertEqual(merger.deliver(), [])
        withdrawn_segment = build(
            [('entry', 'r0'), ('withdraw', 'a')], 1, inherited=('a',)
        )
        merger2 = LedgerMerger(1, 2)
        merger2.add(withdrawn_segment)
        self.assertEqual(merger2.deliver(), [])

    def test_adjacent_coverage_intervals_merge(self):
        left = build([('open', 'a'), ('accept', 'a')], 1)
        right = build([('open', 'b'), ('accept', 'b')], 3)
        combined = mi.combine_handoffs(left, right)
        self.assertEqual(combined.ranges, ((1, 4),))

    def test_combine_rejects_conflicting_entries(self):
        left = build([('open', 'a'), ('entry', 'r0')], 1)
        right = mi.LedgerHandoff(
            start=3,
            end=3,
            complete=True,
            start_stack=(mi.LedgerMark(1, 'open', 'a'),),
            end_stack=(mi.LedgerMark(1, 'open', 'a'),),
            closures=(),
            roots=(),
            ranges=(),
            entries=(mi.LedgerEntry(2, 'a', 'tampered'),),
            failures=(),
        )
        with self.assertRaises(mi.LedgerError):
            mi.combine_handoffs(left, right)

    def test_root_leaf_beyond_first_error_stays_pending(self):
        # 校准 closes cleanly; a later wrong close freezes everything from
        # that sequence onward, including a second root leaf ticket.
        handoff = build(
            [
                ('open', '校准'),
                ('accept', '校准'),
                ('open', 'outer'),
                ('open', 'inner'),
                ('accept', 'wrong'),
                ('accept', 'outer'),
                ('open', '后单'),
                ('accept', '后单'),
            ],
            1,
        )
        merger = LedgerMerger(1, 8)
        merger.add(handoff)
        self.assertEqual(accepted_tickets(merger), ['校准'])
        self.assertIsNotNone(merger.error)

    def test_run_at_or_after_error_stays_pending(self):
        handoff = build(
            [
                ('open', '校准'),
                ('accept', '校准'),
                ('open', 'outer'),
                ('open', 'inner'),
                ('entry', 'r0'),
                ('accept', 'wrong'),
                ('accept', 'outer'),
            ],
            1,
        )
        merger = LedgerMerger(1, 7)
        merger.add(handoff)
        # 校准 is settled before the failure; the inner run is not.
        self.assertEqual(accepted_tickets(merger), ['校准'])
        self.assertEqual(merger.runs_due(), [])

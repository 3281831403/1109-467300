# -*- coding: utf-8 -*-
"""
Acceptance tests for GSB1109-PERSONAL-62714.

The north resource was split into a temporary volume and a resident volume;
the resident volume later shared one physical resource with south.  These
tests drive the new box/volume cleaning through the *real* DataFlows Flow
entry with one-shot (generator) resources and verify:

* eligibility filtering (``approved`` + non-negative integer quantity);
* dedupe by stable original row number inside (station, box);
* box quantity threshold pricing (unit price - 2, floor 0) in original order;
* volume-scoped missing-parts closing orders (south cannot close north);
* a separate pending-box listing while collection is incomplete;
* an independent audit table reading untouched original prices;
* immutable receipts with exact original-row lineage;
* a signed late correction reopening the box with clawbacks while the first
  receipt and the unaffected south delivery are preserved;
* single consumption of one-shot input and no starvation from an early
  partial auditor read.
"""

import copy
import decimal

from dataflows import Flow, box_cleaning
from dataflows.processors.box_cleaning import (
    BoxCleaningEngine,
    BoxCleaningPipeline,
    BoxCleaningProcessor,
    SharedOneShotInput,
    raw_resource_loader,
    run_box_cleaning,
    replay_box_timeline,
)


# ---------------------------------------------------------------------------
# Narrative fixtures (Chinese field names as given in the task statement)
# ---------------------------------------------------------------------------

def temp_volume_rows():
    """临时卷 north/K: one approved row qty 2 @ 6, then its closing order."""
    yield {
        '原站': 'north', '箱号': 'K', '原行号': 'N-T-1',
        '资格栏': 'approved', '数量': 2, '单价': 6,
    }
    yield {'单据类型': '缺件结束单', '原站': 'north', '箱号': 'K'}


def merged_volume_rows():
    """常驻卷 + south in one physical resource.

    south/K qty 9 arrives earlier inside the resource; the north resident
    row qty 3 @ 1 follows.  Both station/box closing orders end only the
    current resource's input for their own (station, box).
    """
    yield {
        '原站': 'south', '箱号': 'K', '原行号': 'S-1',
        '资格栏': 'approved', '数量': 9, '单价': 10,
    }
    yield {
        '原站': 'north', '箱号': 'K', '原行号': 'N-R-1',
        '资格栏': 'approved', '数量': 3, '单价': 1,
    }
    yield {'单据类型': '缺件结束单', '原站': 'south', '箱号': 'K'}
    yield {'单据类型': '缺件结束单', '原站': 'north', '箱号': 'K'}


def correction_rows():
    """Late signed correction: north resident row quantity 3 -> 1."""
    yield {
        '单据类型': '原行更正', '原站': 'north', '箱号': 'K',
        '原行号': 'N-R-1', '更正数量': 1,
        '已签': True, '签名': 'reviewer-zhang',
    }


def _north(snapshot_or_rows):
    rows = snapshot_or_rows['delivery'] if isinstance(snapshot_or_rows, dict) \
        else snapshot_or_rows
    return [r for r in rows if r['station'] == 'north' and r['box'] == 'K']


def _num(value):
    if isinstance(value, decimal.Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    return value


# ---------------------------------------------------------------------------
# Main acceptance narrative through the real Flow entry
# ---------------------------------------------------------------------------

def test_full_narrative_settlement_audit_receipts_and_correction():
    pipeline = BoxCleaningPipeline()

    # Stage 1: feed the two new-directory physical resources as one-shot
    # generators through a genuine DataFlows Flow.
    first = pipeline.feed([
        ('north_temp', temp_volume_rows()),
        ('north_resident_south', merged_volume_rows()),
    ])

    # --- north/K delivery in original order with the repriced values ------
    north = _north(first)
    assert [(r['row_id'], r['quantity'], _num(r['original_price']),
             _num(r['settled_price']), r['box_quantity']) for r in north] == [
        ('N-T-1', 2, 6, 4, 5),
        ('N-R-1', 3, 1, 0, 5),
    ]
    assert all(r['box_discount'] is True for r in north)
    assert [r['order'] for r in north] == [0, 1]

    # --- south/K settles independently and is not affected by north --------
    south = [r for r in first['delivery'] if r['station'] == 'south']
    assert [(r['row_id'], r['quantity'], _num(r['settled_price']))
            for r in south] == [('S-1', 9, 8)]

    # --- no pending boxes once every contributing volume closed -----------
    assert first['pending'] == []

    # --- real Flow result resources are the four downstream tables --------
    assert [r.name for r in pipeline.last_dp.resources] == [
        'box_delivery', 'box_audit', 'pending_boxes', 'box_receipts',
    ]
    flow_delivery = pipeline.last_results[0]
    flow_north = [r for r in flow_delivery if r['station'] == 'north']
    assert [r['row_id'] for r in flow_north] == ['N-T-1', 'N-R-1']
    assert [_num(r['settled_price']) for r in flow_north] == [4, 0]
    assert pipeline.last_results[2] == []  # pending_boxes

    # --- independent audit table keeps the untouched old prices -----------
    audit = {(r['station'], r['row_id']): r for r in first['audit']}
    assert [r['row_id'] for r in first['audit']] == ['N-T-1', 'S-1', 'N-R-1']
    assert _num(audit[('north', 'N-T-1')]['unit_price']) == 6
    assert _num(audit[('north', 'N-R-1')]['unit_price']) == 1
    assert _num(audit[('south', 'S-1')]['unit_price']) == 10
    flow_audit_prices = {r['row_id']: _num(r['unit_price'])
                         for r in pipeline.last_results[1]}
    assert flow_audit_prices['N-T-1'] == 6
    assert flow_audit_prices['N-R-1'] == 1

    # --- first north receipt traces exactly the rows actually used ---------
    north_receipt_1 = next(r for r in first['receipts']
                           if r['station'] == 'north' and r['version'] == 1)
    assert north_receipt_1['phase'] == 'initial'
    assert north_receipt_1['box_quantity'] == 5
    assert north_receipt_1['discount_applied'] is True
    assert [u['row_id'] for u in north_receipt_1['used_row_refs']] == [
        'N-T-1', 'N-R-1']
    assert [u['quantity_used'] for u in north_receipt_1['used_row_refs']] == [2, 3]
    assert [_num(u['settled_price']) for u in north_receipt_1['used_row_refs']] == [4, 0]
    # event seqs: N-T-1 line(0), temp close(1), S line(2), N-R-1 line(3),
    #             south close(4), north merged close(5)
    assert north_receipt_1['raw_event_seqs'] == [0, 1, 3, 5]

    south_receipt_1 = next(r for r in first['receipts']
                           if r['station'] == 'south')
    assert south_receipt_1['raw_event_seqs'] == [2, 4]

    receipt_1_frozen = copy.deepcopy(north_receipt_1)

    # --- late signed correction reopens north/K ---------------------------
    second = pipeline.feed([('north_corrections', correction_rows())])

    north_after = _north(second)
    assert [(r['row_id'], r['quantity'], _num(r['original_price']),
             _num(r['settled_price']), r['box_quantity'],
             r['box_discount']) for r in north_after] == [
        ('N-T-1', 2, 6, 6, 3, False),
        ('N-R-1', 1, 1, 1, 3, False),
    ]

    north_receipt_2 = next(r for r in second['receipts']
                           if r['station'] == 'north' and r['version'] == 2)
    assert north_receipt_2['phase'] == 'reopen_correction'
    assert north_receipt_2['supersedes'] == north_receipt_1['receipt_id']
    assert north_receipt_2['box_quantity'] == 3
    assert north_receipt_2['discount_applied'] is False
    assert [u['row_id'] for u in north_receipt_2['used_row_refs']] == [
        'N-T-1', 'N-R-1']
    assert [u['quantity_used'] for u in north_receipt_2['used_row_refs']] == [2, 1]

    clawback = {c['row_id']: c for c in north_receipt_2['clawbacks']}
    assert _num(clawback['N-T-1']['recovery_amount']) == 4
    assert _num(clawback['N-R-1']['recovery_amount']) == 3
    assert _num(clawback['N-T-1']['reversed_per_unit']) == 2
    assert _num(clawback['N-R-1']['reversed_per_unit']) == 1

    # --- the previously issued receipt stays exactly as settled ----------
    assert pipeline.receipts[0] == receipt_1_frozen
    assert pipeline.receipts[0]['lines'][1]['quantity'] == 3
    assert _num(pipeline.receipts[0]['lines'][1]['settled_price']) == 0

    # --- audit still serves the original (uncorrected, unpriced) rows ----
    audit_after = {(r['station'], r['row_id']): r for r in second['audit']}
    assert audit_after[('north', 'N-R-1')]['quantity'] == 3
    assert _num(audit_after[('north', 'N-R-1')]['unit_price']) == 1
    assert _num(audit_after[('north', 'N-T-1')]['unit_price']) == 6

    # --- south delivery and receipt are unaffected by the north correction -
    south_after = [r for r in second['delivery'] if r['station'] == 'south']
    assert [(r['row_id'], r['quantity'], _num(r['settled_price']))
            for r in south_after] == [('S-1', 9, 8)]
    assert next(r for r in pipeline.receipts if r['station'] == 'south') \
        is south_receipt_1 or \
        next(r for r in pipeline.receipts if r['station'] == 'south') == south_receipt_1
    assert len([r for r in pipeline.receipts if r['station'] == 'south']) == 1

    # receipt resource emitted through the Flow carries JSON lineage
    receipt_rows = pipeline.last_results[3]
    assert {r['receipt_id'] for r in receipt_rows} == {
        'RCPT-north-K-001', 'RCPT-south-K-001', 'RCPT-north-K-002'}


# ---------------------------------------------------------------------------
# Pending boxes and volume-scoped closing orders
# ---------------------------------------------------------------------------

def test_uncollected_boxes_listed_separately_and_south_close_cannot_close_north():
    pipeline = BoxCleaningPipeline()

    def partial_merged():
        yield {'原站': 'south', '箱号': 'K', '原行号': 'S-1',
               '资格栏': 'approved', '数量': 9, '单价': 10}
        yield {'原站': 'north', '箱号': 'K', '原行号': 'N-R-1',
               '资格栏': 'approved', '数量': 3, '单价': 1}
        # only the south closing order rides in this merged resource
        yield {'单据类型': '缺件结束单', '原站': 'south', '箱号': 'K'}

    snap = pipeline.feed([
        ('north_temp', temp_volume_rows()),   # temp closes north/K
        ('north_resident_south', partial_merged()),
    ])

    pending = snap['pending']
    assert len(pending) == 1
    box = pending[0]
    assert (box['station'], box['box']) == ('north', 'K')
    assert box['contributing_volumes'] == ['north_temp', 'north_resident_south']
    assert box['closed_volumes'] == ['north_temp']
    assert box['missing_volumes'] == ['north_resident_south']
    assert box['reason'] == 'awaiting_volume_closing_order'

    # north has no receipt and no delivery yet
    assert [r for r in snap['receipts'] if r['station'] == 'north'] == []
    assert _north(snap) == []

    # south is complete thanks to its own scoped closing order
    assert [(r['row_id'], _num(r['settled_price']))
            for r in snap['delivery'] if r['station'] == 'south'] == [('S-1', 8)]
    assert [r['station'] for r in snap['receipts']] == ['south']

    # the pending resource is emitted as its own Flow result table
    flow_pending = pipeline.last_results[2]
    assert len(flow_pending) == 1
    assert flow_pending[0]['missing_volumes'] == ['north_resident_south']


def test_box_without_any_closing_order_is_pending():
    snap = run_box_cleaning([
        ('north_temp', [
            {'station': 'north', 'box': 'L', 'row_id': 'X-1',
             'qualification': 'approved', 'quantity': 2, 'unit_price': 6},
        ]),
    ])
    assert len(snap['pending']) == 1
    assert snap['pending'][0]['missing_volumes'] == ['north_temp']
    assert snap['delivery'] == []
    assert snap['receipts'] == []


# ---------------------------------------------------------------------------
# Single consumption / partial auditor read / shared input
# ---------------------------------------------------------------------------

class CountingSource(object):
    """Iterable that counts how many times its __iter__ is entered."""

    def __init__(self, rows):
        self._rows = list(rows)
        self.iter_count = 0

    def __iter__(self):
        self.iter_count += 1
        for row in self._rows:
            yield row


def test_one_shot_resources_are_consumed_once_and_partial_reader_does_not_starve():
    shared = SharedOneShotInput([
        ('north_temp', temp_volume_rows()),
        ('north_resident_south', merged_volume_rows()),
    ])

    # The first auditor reads only north's first row then abandons.
    auditor = shared.reader('north_temp')
    first_row = next(auditor)
    assert first_row['原行号'] == 'N-T-1'
    del auditor

    # The buffered source still serves every original row to later readers.
    buffered_temp = shared.rows('north_temp')
    assert len(buffered_temp) == 2
    assert buffered_temp[0]['原行号'] == 'N-T-1'
    assert buffered_temp[1]['单据类型'] == '缺件结束单'
    assert len(shared.rows('north_resident_south')) == 4

    counting = CountingSource(
        [
            {'station': 'north', 'box': 'M', 'row_id': 'C-1',
             'qualification': 'approved', 'quantity': 2, 'unit_price': 6},
            {'record_type': 'missing_parts_close', 'station': 'north', 'box': 'M'},
        ])
    pipeline = BoxCleaningPipeline()
    pipeline.feed([('counted', counting)])
    assert counting.iter_count == 1

    # The real Flow over the shared tee still produces the complete tables.
    pipeline2 = BoxCleaningPipeline()
    snap = pipeline2.feed(shared.resource_pairs())
    assert [r['row_id'] for r in snap['audit']] == ['N-T-1', 'S-1', 'N-R-1']
    assert [_num(r['unit_price']) for r in snap['audit']] == [6, 10, 1]
    north = _north(snap)
    assert [_num(r['settled_price']) for r in north] == [4, 0]


# ---------------------------------------------------------------------------
# Rule details: dedupe, eligibility, thresholds, floor, corrections
# ---------------------------------------------------------------------------

def test_dedupe_rereports_by_stable_row_id_and_sums_eligibles():
    engine = BoxCleaningEngine()
    engine.ingest_rows([
        {'station': 'north', 'box': 'K', 'row_id': 'D-1',
         'qualification': 'approved', 'quantity': 2, 'unit_price': 6},
        # re-report of the same stable row number
        {'station': 'north', 'box': 'K', 'row_id': 'D-1',
         'qualification': 'approved', 'quantity': 2, 'unit_price': 6},
        {'record_type': 'missing_parts_close', 'station': 'north', 'box': 'K'},
    ], source='north_temp')
    engine.ingest_rows([
        {'station': 'north', 'box': 'K', 'row_id': 'D-2',
         'qualification': 'approved', 'quantity': 3, 'unit_price': 1},
        {'record_type': 'missing_parts_close', 'station': 'north', 'box': 'K'},
    ], source='north_resident')
    snap = engine.settle()

    north = _north(snap)
    assert [r['row_id'] for r in north] == ['D-1', 'D-2']
    assert north[0]['report_count'] == 2
    assert north[0]['quantity'] == 2          # duplicate counted once
    assert north[1]['quantity'] == 3
    assert north[0]['box_quantity'] == 5       # 2 (not 4) + 3
    assert [_num(r['settled_price']) for r in north] == [4, 0]

    receipt = snap['receipts'][0]
    assert [u['row_id'] for u in receipt['used_row_refs']] == ['D-1', 'D-2']
    d1_ref = next(u for u in receipt['used_row_refs'] if u['row_id'] == 'D-1')
    assert d1_ref['quantity_used'] == 2
    # both report occurrences are traceable in the receipt lineage
    assert len([s for s in receipt['raw_event_seqs']]) >= 4


def test_eligibility_requires_approved_and_non_negative_integer():
    snap = clean_engine_rows([
        # approved, non-negative integer -> counted
        {'station': 'wh', 'box': 'E', 'row_id': 'E-1',
         'qualification': 'approved', 'quantity': 2, 'unit_price': 6},
        # wrong qualification -> excluded, keeps original price
        {'station': 'wh', 'box': 'E', 'row_id': 'E-2',
         'qualification': 'pending', 'quantity': 100, 'unit_price': 9},
        # negative quantity -> not a non-negative integer
        {'station': 'wh', 'box': 'E', 'row_id': 'E-3',
         'qualification': 'approved', 'quantity': -1, 'unit_price': 5},
        # fractional quantity -> not an integer
        {'station': 'wh', 'box': 'E', 'row_id': 'E-4',
         'qualification': 'approved', 'quantity': 2.5, 'unit_price': 5},
        # zero is a valid non-negative integer
        {'station': 'wh', 'box': 'E', 'row_id': 'E-5',
         'qualification': 'approved', 'quantity': 0, 'unit_price': 3},
        {'record_type': 'close', 'station': 'wh', 'box': 'E'},
    ])
    rows = {r['row_id']: r for r in snap['delivery']}
    assert rows['E-1']['eligible'] is True
    assert rows['E-2']['eligible'] is False
    assert rows['E-3']['eligible'] is False
    assert rows['E-4']['eligible'] is False
    assert rows['E-5']['eligible'] is True
    # eligible sum = 2 + 0 = 2 -> below threshold -> no discount anywhere
    assert rows['E-1']['box_quantity'] == 2
    assert rows['E-1']['box_discount'] is False
    assert _num(rows['E-1']['settled_price']) == 6
    # ineligible rows keep their original price
    assert _num(rows['E-2']['settled_price']) == 9
    assert _num(rows['E-3']['settled_price']) == 5


def test_threshold_boundary_and_price_floor():
    rows = [
        # box T: total exactly 4 -> no reduction
        {'station': 'wh', 'box': 'T', 'row_id': 'T-1',
         'qualification': 'approved', 'quantity': 2, 'unit_price': 6},
        {'station': 'wh', 'box': 'T', 'row_id': 'T-2',
         'qualification': 'approved', 'quantity': 2, 'unit_price': 1},
        {'record_type': 'close', 'station': 'wh', 'box': 'T'},
        # box Z: total exactly 5; price 1 minus 2 floors at 0; price 2 -> 0;
        # price 3 -> 1; price 6 -> 4
        {'station': 'wh', 'box': 'Z', 'row_id': 'Z-1',
         'qualification': 'approved', 'quantity': 1, 'unit_price': 1},
        {'station': 'wh', 'box': 'Z', 'row_id': 'Z-2',
         'qualification': 'approved', 'quantity': 1, 'unit_price': 2},
        {'station': 'wh', 'box': 'Z', 'row_id': 'Z-3',
         'qualification': 'approved', 'quantity': 1, 'unit_price': 3},
        {'station': 'wh', 'box': 'Z', 'row_id': 'Z-4',
         'qualification': 'approved', 'quantity': 2, 'unit_price': 6},
        {'record_type': 'close', 'station': 'wh', 'box': 'Z'},
    ]
    snap = clean_engine_rows(rows)
    by_box = {}
    for row in snap['delivery']:
        by_box.setdefault(row['box'], []).append(row)

    t = by_box['T']
    assert [r['box_quantity'] for r in t] == [4, 4]
    assert all(r['box_discount'] is False for r in t)
    assert [_num(r['settled_price']) for r in t] == [6, 1]

    z = by_box['Z']
    assert [r['box_quantity'] for r in z] == [5] * 4
    assert all(r['box_discount'] is True for r in z)
    assert [_num(r['settled_price']) for r in z] == [0, 0, 1, 4]


def test_unsigned_correction_is_not_applied():
    pipeline = BoxCleaningPipeline()
    pipeline.feed([('v', [
        {'station': 'north', 'box': 'K', 'row_id': 'N-1',
         'qualification': 'approved', 'quantity': 2, 'unit_price': 6},
        {'station': 'north', 'box': 'K', 'row_id': 'N-2',
         'qualification': 'approved', 'quantity': 3, 'unit_price': 1},
        {'record_type': 'close', 'station': 'north', 'box': 'K'},
    ])])
    assert _num(_north(pipeline.engine.snapshot())[1]['settled_price']) == 0

    pipeline.feed([('corr', [
        {'record_type': 'correction', 'station': 'north', 'box': 'K',
         'row_id': 'N-2', 'corrected_quantity': 1, 'signed': False},
    ])])
    north = _north(pipeline.engine.snapshot())
    assert north[1]['quantity'] == 3
    assert _num(north[1]['settled_price']) == 0
    assert len([r for r in pipeline.receipts if r['station'] == 'north']) == 1
    assert len(pipeline.engine.unapplied_corrections) == 1


def test_replay_timeline_keeps_both_receipt_versions():
    snap = replay_box_timeline([
        [('north_temp', temp_volume_rows()),
         ('north_resident_south', merged_volume_rows())],
        [('north_corrections', correction_rows())],
    ])
    north_receipts = [r for r in snap['receipts'] if r['station'] == 'north']
    assert [r['version'] for r in north_receipts] == [1, 2]
    assert _num(north_receipts[0]['lines'][1]['settled_price']) == 0
    assert north_receipts[1]['phase'] == 'reopen_correction'
    assert _north(snap)[1]['quantity'] == 1


# ---------------------------------------------------------------------------
# Alternative real Flow entry styles and import surface
# ---------------------------------------------------------------------------

def test_plain_flow_with_row_list_and_box_cleaning_link():
    rows = [
        {'record_type': 'original', 'station': 'north', 'box': 'K',
         'row_id': 'A-1', 'qualification': 'approved', 'quantity': 2,
         'unit_price': 6},
        {'record_type': 'original', 'station': 'north', 'box': 'K',
         'row_id': 'A-2', 'qualification': 'approved', 'quantity': 3,
         'unit_price': 1},
        {'record_type': 'close', 'station': 'north', 'box': 'K',
         'row_id': None, 'qualification': None, 'quantity': None,
         'unit_price': None},
    ]
    results, dp, _stats = Flow(rows, box_cleaning()).results()
    assert [r.name for r in dp.resources] == [
        'box_delivery', 'box_audit', 'pending_boxes', 'box_receipts']
    delivery = results[0]
    assert [(r['row_id'], _num(r['settled_price'])) for r in delivery] == [
        ('A-1', 4), ('A-2', 0)]
    assert _num(results[1][0]['unit_price']) == 6
    assert results[2] == []
    assert len(results[3]) == 1
    assert results[3][0]['phase'] == 'initial'


def test_box_cleaning_processor_instance_is_a_flow_link():
    rows = [
        {'station': 'north', 'box': 'K', 'row_id': 'P-1',
         'qualification': 'approved', 'quantity': 5, 'unit_price': 6},
        {'record_type': 'close', 'station': 'north', 'box': 'K'},
    ]
    processor = BoxCleaningProcessor()
    results, _dp, _stats = Flow(
        raw_resource_loader([('only', rows)]), processor).results()
    assert [(r['row_id'], _num(r['settled_price'])) for r in results[0]] == [
        ('P-1', 4)]
    assert processor.engine.receipts[0]['box_quantity'] == 5


def test_run_box_cleaning_one_call_and_root_shims():
    snap = run_box_cleaning([
        ('r', [
            {'station': 'north', 'box': 'K', 'row_id': 'Q-1',
             'qualification': 'approved', 'quantity': 5, 'unit_price': 7},
            {'record_type': 'close', 'station': 'north', 'box': 'K'},
        ]),
    ])
    assert _num(_north(snap)[0]['settled_price']) == 5  # 7 - 2

    import cleaning
    import box_settlement
    assert callable(cleaning.box_cleaning)
    assert callable(box_settlement.BoxCleaningPipeline)
    report = cleaning.run_acceptance()
    assert [_num(r['settled_price']) for r in report['north_first_delivery']] == [4, 0]
    assert [_num(r['settled_price']) for r in report['north_corrected_delivery']] == [6, 1]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def clean_engine_rows(rows, source='input'):
    engine = BoxCleaningEngine()
    engine.ingest_rows(rows, source=source)
    return engine.settle()

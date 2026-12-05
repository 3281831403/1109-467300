# -*- coding: utf-8 -*-
"""
GSB1109-PERSONAL-62714 acceptance narrative demo.

Runs the complete north/south split-volume scenario through the real
DataFlows ``Flow`` entry with one-shot generator resources:

1. temporary north volume arrives with north/K qty 2 @ 6 and its closing
   order;
2. the merged resident+north/south physical resource arrives with south/K
   qty 9 (earlier), north/K qty 3 @ 1 and both volume-scoped closing orders;
3. the first auditor had only read north's first row and stopped -- the
   shared one-shot input is materialized once and the audit path still sees
   every original row at its old price;
4. north/K settles at box quantity 5 -> new prices 4 and 0; the audit table
   still reports 6 and 1; south/K settles independently and its closing
   order never completes north;
5. a signed correction changes the resident north row qty 3 -> 1; the box
   reopens, is re-settled without the discount (prices back to 6 and 1) with
   clawback lines against the first receipt; the original receipt and the
   south delivery remain untouched.

Run:  .venv/bin/python demo_gsb1109.py
"""

from __future__ import print_function

import copy
import json

from dataflows.processors.box_cleaning import (
    BoxCleaningPipeline,
    SharedOneShotInput,
)


# --- canonical one-shot input resources (new directory layout) -------------

def north_temp_rows():
    """临时卷: the original north resource's temporary split."""
    yield {
        'record_type': 'original',
        'station': 'north', 'box': 'K', 'row_id': 'north-temp-1',
        'qualification': 'approved', 'quantity': 2, 'unit_price': 6,
    }
    yield {
        'record_type': 'missing_parts_close',
        'station': 'north', 'box': 'K',
    }


def north_resident_south_rows():
    """常驻卷 + south sharing one physical resource (合卷).

    The south row was delivered earlier inside this resource; the north
    resident row follows.  Closing orders are scoped to this resource and
    to (station, box).
    """
    yield {
        'record_type': 'original',
        'station': 'south', 'box': 'K', 'row_id': 'south-1',
        'qualification': 'approved', 'quantity': 9, 'unit_price': 10,
    }
    yield {
        'record_type': 'original',
        'station': 'north', 'box': 'K', 'row_id': 'north-resident-1',
        'qualification': 'approved', 'quantity': 3, 'unit_price': 1,
    }
    yield {
        'record_type': 'missing_parts_close',
        'station': 'south', 'box': 'K',
    }
    yield {
        'record_type': 'missing_parts_close',
        'station': 'north', 'box': 'K',
    }


def north_correction_rows():
    """Late signed original-row correction: north resident qty 3 -> 1."""
    yield {
        'record_type': 'signed_correction',
        'station': 'north', 'box': 'K', 'row_id': 'north-resident-1',
        'corrected_quantity': 1,
        'signed': True, 'signer': 'reviewer-zhang',
    }


def _north_lines(snapshot):
    return [row for row in snapshot['delivery'] if row['station'] == 'north'
            and row['box'] == 'K']


def run_narrative(verbose=True):
    # The one-shot resources are materialized through the shared input tee so
    # the early partial auditor read cannot starve the audit/cleaning flow.
    shared = SharedOneShotInput([
        ('north_temp', north_temp_rows()),
        ('north_resident_south', north_resident_south_rows()),
    ])

    # First auditor only took north's first row and stopped.
    auditor_reader = shared.reader('north_temp')
    first_seen = next(auditor_reader)
    del auditor_reader  # abandon the partial read

    pipeline = BoxCleaningPipeline()

    # Stage 1: both north volumes have closed -> first settlement.
    first = pipeline.feed(shared.resource_pairs())
    north_first = _north_lines(first)
    north_receipt_1 = copy.deepcopy(next(
        r for r in pipeline.receipts if r['station'] == 'north' and r['version'] == 1))

    audit_prices_stage1 = {
        (r['station'], r['row_id']): r['unit_price'] for r in first['audit']
    }
    south_stage1 = [r for r in first['delivery'] if r['station'] == 'south']

    # Stage 2: late signed correction reopens north/K.
    second = pipeline.feed([('north_corrections', north_correction_rows())])
    north_second = _north_lines(second)
    north_receipt_2 = next(r for r in pipeline.receipts
                           if r['station'] == 'north' and r['version'] == 2)
    south_stage2 = [r for r in second['delivery'] if r['station'] == 'south']

    report = {
        'auditor_first_row_seen': first_seen,
        'north_first_delivery': north_first,
        'north_first_receipt': north_receipt_1,
        'audit_prices_stage1': audit_prices_stage1,
        'south_stage1': south_stage1,
        'north_corrected_delivery': north_second,
        'north_correction_receipt': north_receipt_2,
        'south_stage2': south_stage2,
        'all_receipt_ids': [r['receipt_id'] for r in pipeline.receipts],
        'pending_final': second['pending'],
    }

    if verbose:
        print('== first auditor partial read ==')
        print('  took:', first_seen['row_id'], 'and stopped')
        print('== stage 1 north/K delivery (original order) ==')
        for row in north_first:
            print('  %s qty=%s original=%s new=%s box_qty=%s' % (
                row['row_id'], row['quantity'], row['original_price'],
                row['settled_price'], row['box_quantity']))
        print('  receipt %s lines used:' % north_receipt_1['receipt_id'])
        for ref in north_receipt_1['used_row_refs']:
            print('    ', ref)
        print('  audit old prices:', audit_prices_stage1)
        print('  south delivery:', [(r['row_id'], r['quantity'],
                                     r['settled_price']) for r in south_stage1])
        print('== stage 2 correction north resident 3 -> 1 ==')
        for row in north_second:
            print('  %s qty=%s original=%s new=%s box_qty=%s' % (
                row['row_id'], row['quantity'], row['original_price'],
                row['settled_price'], row['box_quantity']))
        print('  receipt %s phase=%s supersedes=%s clawbacks=%s' % (
            north_receipt_2['receipt_id'], north_receipt_2['phase'],
            north_receipt_2['supersedes'],
            json.dumps(north_receipt_2['clawbacks'], ensure_ascii=False)))
        print('  R1 still:', north_receipt_1['receipt_id'],
              [(l['row_id'], l['quantity'], l['settled_price'])
               for l in north_receipt_1['lines']])
        print('  south untouched:', [(r['row_id'], r['settled_price'])
                                     for r in south_stage2])
        print('  receipts:', report['all_receipt_ids'])

    return report


if __name__ == '__main__':
    run_narrative()

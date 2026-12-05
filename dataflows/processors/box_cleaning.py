# -*- coding: utf-8 -*-
"""
Box / volume settlement cleaning for the split north directory layout.

Background
----------
The original ``north`` resource was split into two logical volumes:

* a temporary volume (``north_temp``), and
* a resident volume (``north_resident``) which was later placed into the
  same physical resource as ``south`` (a merged resource).

The old cleaning rule (count quantities per original station + box, drop
re-reported rows by stable original row number, and apply a price reduction
once the box quantity reaches the threshold) is adapted here to the new
resource directory.

The module provides three layers:

1. :class:`BoxCleaningEngine` -- a stateful, event-sourced domain engine.
   It ingests normalized events (original rows, volume-scoped closing orders
   and signed corrections) exactly once, keeps immutable settlement receipts
   with full original-row lineage, and exposes the current warehouse
   delivery, the untouched audit table and the list of unresolved boxes.

2. :func:`box_cleaning` -- a real DataFlows package processor (same protocol as
   :func:`dataflows.processors.duplicate.duplicate` /
   :func:`dataflows.processors.filter_rows.filter_rows`).  It drains every
   upstream one-shot resource a single time into the engine and emits four
   independent output resources that all derive from that same actual input:

   * ``box_delivery``  -- 入仓交件: rows in original order with the applied
     box quantity and the adjusted price (``settled_price``);
   * ``box_audit``     -- 独立审核表: canonical original rows with their
     original, unmodified unit price;
   * ``pending_boxes`` -- 未定原箱: boxes whose contributing volumes have not
     all issued their volume-scoped closing order;
   * ``box_receipts``  -- 已发回执: append-only receipts, each snapshotting the
     exact original rows/versions used and any clawbacks from a reopen.

3. :class:`BoxCleaningPipeline` / :func:`run_box_cleaning` -- a convenience
   entry that builds a genuine :class:`dataflows.Flow` over named one-shot
   resources (via :class:`dataflows.helpers.iterable_loader.iterable_loader`)
   and runs it through :func:`box_cleaning`.  A pipeline instance keeps the
   engine across several staged ``feed`` calls, so a late signed correction
   can reopen an already settled box while earlier receipts stay untouched.

The closing order (缺件结束单) is scoped to the resource/volume it travels
in plus ``(station, box)``: a south closing order can never complete a north
box, and one volume's closing order only closes that volume's input on the
named box.
"""

from __future__ import absolute_import

import copy
import json
import re
from collections import OrderedDict, defaultdict
from decimal import Decimal, InvalidOperation

from ..base.flow import Flow
from ..base.datastream_processor import DataStreamProcessor
from ..helpers.datapackage_processor import datapackage_processor


__all__ = [
    'BoxCleaningEngine',
    'BoxCleaningPipeline',
    'SharedOneShotInput',
    'box_cleaning',
    'BoxCleaningProcessor',
    'run_box_cleaning',
    'clean_box_rows',
    'replay_box_timeline',
    'tee_one_shot',
    'raw_resource_loader',
    'normalize_event',
    'parse_nonneg_int',
    'parse_price',
]


# ---------------------------------------------------------------------------
# Field name resolution.  The acceptance feed may use the canonical English
# names or the Chinese names from the task description (and common variants).
# ---------------------------------------------------------------------------

STATION_KEYS = (
    'station', 'origin_station', 'original_station', 'source_station',
    'station_name', 'origin', '原站', '站点', '来源站',
)
BOX_KEYS = (
    'box', 'box_no', 'box_number', 'box_id', 'box_name', 'box_code',
    '箱号', '箱', '箱子编号',
)
ROW_ID_KEYS = (
    'row_id', 'original_row_no', 'original_row_id', 'original_row_number',
    'stable_row_no', 'stable_row_id', 'row_no', 'line_id', 'line_no',
    'original_line_no', '原行号', '原始行号', '行号', '稳定原行号',
)
QTY_KEYS = (
    'quantity', 'qty', 'count', 'amount', 'qty_value', '数量', '件数',
)
PRICE_KEYS = (
    'unit_price', 'original_unit_price', 'original_price', 'price',
    'unit_cost', 'list_price', '单价', '原单价', '原价', '原始单价',
)
STATUS_KEYS = (
    'qualification', 'qualification_status', 'eligibility', 'eligible',
    'status', 'approved', 'approval_status', '资格栏', '资格', '状态',
    '合格状态',
)
KIND_KEYS = (
    'record_type', 'type', 'kind', 'doc_type', 'document_type',
    'order_type', 'event_type', '单据类型', '记录类型', '类型', '单据',
)
VOLUME_KEYS = (
    'volume', 'volume_name', 'logical_volume', 'resource_name',
    'source_resource', 'source', '卷', '卷名', '来源卷', '物理资源',
)
SIGNED_KEYS = (
    'signed', 'is_signed', 'sign_status', 'signature', 'signer',
    'signed_by', 'signatory', '已签', '签署', '签名', '签署人', '签字',
)
CORRECTION_QTY_KEYS = (
    'corrected_quantity', 'correction_quantity', 'corrected_qty',
    'new_quantity', 'new_qty', 'amended_quantity', '更正数量', '更正后数量',
    '新数量', '修正数量',
)
CORRECTION_PRICE_KEYS = (
    'corrected_unit_price', 'correction_unit_price', 'corrected_price',
    'new_unit_price', 'new_price', 'amended_unit_price', '更正单价',
    '更正后单价', '新单价', '修正单价',
)
CLOSE_FLAG_KEYS = (
    'is_closing', 'closing', 'is_close', 'close_order', 'is_closing_order',
    'closing_order', 'end_order', 'is_end_order', 'missing_parts_close',
    '缺件结束单', '结束单', '收尾单', '缺件单', '缺件结束',
)
CORRECTION_FLAG_KEYS = (
    'is_correction', 'correction', 'is_corrected', 'is_amendment',
    'amendment', 'correction_order', '原行更正', '更正单', '行更正', '更正',
)

CLOSE_KIND_TOKENS = ('close', 'closing', 'end_order', '结束', '收尾', '缺件')
CORRECTION_KIND_TOKENS = ('correction', 'amendment', '更正', '修正')

APPROVED_VALUES = {
    'approved', 'approve', 'approved.', '已批准', '批准', '核准', '合格',
    '通过', '已通过',
}
SIGNED_TRUE = {'true', '1', 'yes', 'y', 'signed', '已签', '是', '已签署',
               '已签字', '签', '核准'}
SIGNED_FALSE = {'false', '0', 'no', 'n', 'unsigned', 'un signed', '未签',
                '否', '未签署', '未签字'}

_INTEGER_RE = re.compile(r'^[+-]?\d+$')


def _lower_key(key):
    text = str(key).strip()
    return text.lower() if all(ord(ch) < 128 for ch in text) else text


def _row_lookup(row):
    """Return a case/whitespace-insensitive key -> value map for a row dict."""
    lookup = {}
    if isinstance(row, dict):
        for key, value in row.items():
            lookup[_lower_key(key)] = value
    return lookup


def _first(row, keys):
    lookup = _row_lookup(row)
    for key in keys:
        value = lookup.get(_lower_key(key))
        if value is not None and value != '':
            return value
    return None


def _is_truthy_flag(value):
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    if isinstance(value, (int, float)):
        return value != 0
    text = str(value).strip().lower()
    if text in SIGNED_TRUE:
        return True
    if text in SIGNED_FALSE:
        return False
    return text != ''


def parse_nonneg_int(value):
    """Return a non-negative ``int`` for integer-valued quantities.

    Accepts real ints (but not ``bool``), integral floats and integer-like
    strings.  Returns ``None`` for anything that is not a non-negative integer
    (negative values, fractions, blanks, garbage).
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, float):
        if value != value or value in (float('inf'), float('-inf')):
            return None
        if value < 0 or not value.is_integer():
            return None
        return int(value)
    if isinstance(value, Decimal):
        if value < 0 or value != value.to_integral_value():
            return None
        return int(value)
    text = str(value).strip()
    if text == '':
        return None
    if _INTEGER_RE.match(text):
        number = int(text)
        return number if number >= 0 else None
    try:
        decimal = Decimal(text)
    except (InvalidOperation, ValueError):
        return None
    if decimal < 0 or not decimal.is_finite() or decimal != decimal.to_integral_value():
        return None
    return int(decimal)


def parse_price(value):
    """Return a :class:`Decimal` unit price, or ``None`` when unparsable."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        return value
    if isinstance(value, (int, float)):
        try:
            return Decimal(str(value))
        except InvalidOperation:
            return None
    text = str(value).strip()
    if text == '':
        return None
    try:
        return Decimal(text.replace(',', ''))
    except (InvalidOperation, ValueError):
        return None


def native_number(value):
    """Convert a Decimal to int when integral, else float (JSON/pytest friendly)."""
    if isinstance(value, Decimal):
        if value == value.to_integral_value():
            return int(value)
        return float(value)
    return value


def is_approved(value):
    if value is None:
        return False
    text = str(value).strip().lower()
    return text in APPROVED_VALUES


def _detect_kind(row):
    kind_value = _first(row, KIND_KEYS)
    if kind_value is not None:
        token = str(kind_value).strip().lower().replace('-', '_').replace(' ', '_')
        if any(token in tok or tok in token for tok in CLOSE_KIND_TOKENS):
            return 'close'
        if any(token in tok or tok in token for tok in CORRECTION_KIND_TOKENS):
            return 'correction'
    for key in CLOSE_FLAG_KEYS:
        value = _first(row, (key,))
        if value is not None and _is_truthy_flag(value):
            return 'close'
    for key in CORRECTION_FLAG_KEYS:
        value = _first(row, (key,))
        if value is not None and _is_truthy_flag(value):
            return 'correction'
    if _first(row, CORRECTION_QTY_KEYS) is not None or \
            _first(row, CORRECTION_PRICE_KEYS) is not None:
        return 'correction'
    return 'line'


def _correction_signed(row):
    signed_value = _first(row, SIGNED_KEYS)
    if signed_value is not None:
        if isinstance(signed_value, bool):
            return signed_value
        text = str(signed_value).strip().lower()
        if text in SIGNED_TRUE:
            return True
        if text in SIGNED_FALSE:
            return False
        return text != ''
    signer = _first(row, ('signer', 'signed_by', 'signature', '签名', '签署人'))
    return signer is not None and str(signer).strip() != ''


def normalize_event(row, source, seq):
    """Normalize one raw input row into a canonical event dict.

    The returned dict always has ``seq`` (global ingestion order), ``source``
    (the DataFlows resource/volume the row was read from) and ``kind``.
    """
    if not isinstance(row, dict):
        row = {'value': row}

    kind = _detect_kind(row)
    station = _first(row, STATION_KEYS)
    box = _first(row, BOX_KEYS)
    row_id = _first(row, ROW_ID_KEYS)
    volume = _first(row, VOLUME_KEYS)
    qualification = _first(row, STATUS_KEYS)

    # Structural fallback for volume closing orders: an end order names only
    # (station, box) and carries no stable original row number / quantity /
    # price.  This also survives schema projection that may drop an unknown
    # discriminator column when a heterogeneous one-shot resource is loaded
    # through a schema-inferring loader.
    if kind == 'line' and station is not None and box is not None and \
            row_id is None and _first(row, QTY_KEYS) is None and \
            _first(row, PRICE_KEYS) is None and \
            _first(row, CORRECTION_QTY_KEYS) is None and \
            _first(row, CORRECTION_PRICE_KEYS) is None:
        kind = 'close'

    event = {
        'seq': seq,
        'source': source,
        'kind': kind,
        'station': None if station is None else str(station).strip(),
        'box': None if box is None else str(box).strip(),
        'row_id': None if row_id is None else str(row_id).strip(),
        'volume': None if volume is None else str(volume).strip(),
        'qualification': qualification,
        'raw': copy.deepcopy(row),
    }

    if kind == 'close':
        event['signed'] = False
        return event

    if kind == 'correction':
        qty_raw = _first(row, CORRECTION_QTY_KEYS)
        if qty_raw is None:
            qty_raw = _first(row, QTY_KEYS)
        price_raw = _first(row, CORRECTION_PRICE_KEYS)
        if price_raw is None:
            price_raw = _first(row, PRICE_KEYS)
        event['qty_raw'] = qty_raw
        event['qty'] = parse_nonneg_int(qty_raw)
        event['price_raw'] = price_raw
        event['price'] = parse_price(price_raw)
        event['signed'] = _correction_signed(row)
        event['signer'] = _first(row, ('signer', 'signed_by', 'signature', '签名', '签署人'))
        return event

    qty_raw = _first(row, QTY_KEYS)
    price_raw = _first(row, PRICE_KEYS)
    event['qty_raw'] = qty_raw
    event['qty'] = parse_nonneg_int(qty_raw)
    event['price_raw'] = price_raw
    event['price'] = parse_price(price_raw)
    event['approved'] = is_approved(qualification)
    return event


# ---------------------------------------------------------------------------
# Domain engine
# ---------------------------------------------------------------------------

class BoxCleaningEngine(object):
    """Stateful ledger for box quantity checks, repricing and receipts.

    Ingest events with :meth:`ingest_rows` (one upstream resource at a time)
    and call :meth:`settle` after each batch.  ``settle`` is idempotent for
    unchanged state and appends a new immutable receipt whenever a settled
    box's effective settlement changes (first completion or a signed
    correction reopen).
    """

    def __init__(self, discount_step=2, threshold=5, price_floor=0):
        self.discount_step = Decimal(str(discount_step))
        self.threshold = int(threshold)
        self.price_floor = Decimal(str(price_floor))

        self.events = []
        self.lines = []
        self.closes = []
        self.corrections = []
        self.unapplied_corrections = []
        self.receipts = []

        self._seq = 0
        self._box_order = []
        self._last_receipt = OrderedDict()
        self._last_state_key = OrderedDict()
        self._box_versions = defaultdict(int)

        self.delivery = []
        self.audit = []
        self.pending = []

    # -- ingestion ---------------------------------------------------------

    def _register_box(self, station, box):
        if station is None or box is None:
            return
        key = (station, box)
        if key not in self._box_order:
            self._box_order.append(key)

    def ingest_event(self, event):
        """Ingest an already-normalized event (or a raw row dict)."""
        if 'kind' not in event:
            event = normalize_event(event, event.get('source', 'input'), self._seq)
        event['seq'] = self._seq
        self._seq += 1
        self.events.append(event)
        self._register_box(event.get('station'), event.get('box'))

        kind = event['kind']
        if kind == 'line':
            self.lines.append(event)
        elif kind == 'close':
            self.closes.append(event)
        elif kind == 'correction':
            if event.get('signed'):
                self.corrections.append(event)
            else:
                self.unapplied_corrections.append(event)
        return event

    def ingest_rows(self, rows, source='input'):
        """Ingest all rows from one DataFlows resource / iterable."""
        count = 0
        for raw_row in rows:
            event = normalize_event(raw_row, source, self._seq)
            self.ingest_event(event)
            count += 1
        return count

    def ingest_resources(self, resources):
        """Ingest ``[(source_name, rows), ...]`` in order."""
        total = 0
        for source, rows in resources:
            total += self.ingest_rows(rows, source=source)
        return total

    # -- settlement --------------------------------------------------------

    def _box_view(self, station, box):
        """Compute the current canonical view of one (station, box)."""
        keys = []
        canonical = OrderedDict()
        reports = defaultdict(list)
        for line in self.lines:
            if line['station'] != station or line['box'] != box:
                continue
            row_id = line.get('row_id')
            if row_id is None:
                # Rows without a stable row number cannot be deduped; use the
                # event seq as a synthetic identity.
                row_id = '~seq-%d' % line['seq']
            if row_id not in canonical:
                canonical[row_id] = line
                keys.append(row_id)
            reports[row_id].append(line)

        corrections = defaultdict(list)
        for correction in self.corrections:
            if correction['station'] == station and correction['box'] == box:
                rid = correction.get('row_id') or ('~seq-%d' % correction['seq'])
                corrections[rid].append(correction)

        contributing_volumes = []
        for row_id in keys:
            source = canonical[row_id]['source']
            if source not in contributing_volumes:
                contributing_volumes.append(source)

        closed_volumes = []
        close_seqs = []
        for close in self.closes:
            if close['station'] == station and close['box'] == box:
                if close['source'] not in closed_volumes:
                    closed_volumes.append(close['source'])
                close_seqs.append(close['seq'])

        missing_volumes = [v for v in contributing_volumes
                           if v not in set(closed_volumes)]
        complete = not missing_volumes

        rows = []
        eligible_total = 0
        correction_seqs = []
        for order, row_id in enumerate(keys):
            original = canonical[row_id]
            qty = original['qty']
            price = original['price']
            applied = None
            for correction in corrections.get(row_id, []):
                correction_seqs.append(correction['seq'])
                if correction.get('qty') is not None:
                    qty = correction['qty']
                if correction.get('price') is not None:
                    price = correction['price']
                applied = correction

            eligible = bool(original.get('approved')) and qty is not None
            if eligible:
                eligible_total += qty

            rows.append({
                'order': order,
                'row_id': row_id,
                'original': original,
                'reports': reports[row_id],
                'corrections': corrections.get(row_id, []),
                'applied_correction': applied,
                'qty': qty,
                'price': price,
                'eligible': eligible,
            })

        return {
            'station': station,
            'box': box,
            'keys': keys,
            'rows': rows,
            'contributing_volumes': contributing_volumes,
            'closed_volumes': closed_volumes,
            'missing_volumes': missing_volumes,
            'complete': complete,
            'eligible_total': eligible_total,
            'close_seqs': close_seqs,
            'correction_seqs': correction_seqs,
        }

    def _delivery_line(self, view_row, station, box, total, discount):
        original = view_row['original']
        price = view_row['price']
        eligible = view_row['eligible']

        if eligible and discount and price is not None:
            settled = max(self.price_floor, price - self.discount_step)
            discount_per_unit = price - settled
        elif price is not None:
            settled = price
            discount_per_unit = Decimal(0)
        else:
            settled = None
            discount_per_unit = Decimal(0)

        return {
            'station': station,
            'box': box,
            'row_id': view_row['row_id'],
            'volume': original['source'],
            'order': view_row['order'],
            'seq': original['seq'],
            'qualification': original.get('qualification'),
            'eligible': eligible,
            'quantity': view_row['qty'],
            'original_price': native_number(price) if price is not None else None,
            'settled_price': native_number(settled) if settled is not None else None,
            'discount_per_unit': native_number(discount_per_unit),
            'row_discounted': bool(eligible and discount and price is not None
                                    and discount_per_unit > 0),
            'box_quantity': total,
            'box_discount': bool(discount),
            'report_count': len(view_row['reports']),
            'corrected': view_row['applied_correction'] is not None,
        }

    def _state_key(self, view, delivery, discount):
        return (
            tuple((line['row_id'], line['quantity'], line['original_price'],
                   line['settled_price'], line['eligible']) for line in delivery),
            view['eligible_total'], discount, view['complete'],
            tuple(view['contributing_volumes']),
            tuple(view['closed_volumes']),
            tuple(view['close_seqs']),
            tuple(view['correction_seqs']),
        )

    def _build_clawbacks(self, previous_receipt, delivery):
        if not previous_receipt:
            return []
        previous_lines = {line['row_id']: line for line in previous_receipt['lines']}
        clawbacks = []
        for line in delivery:
            old = previous_lines.get(line['row_id'])
            if old is None:
                continue
            old_settled = parse_price(old.get('settled_price'))
            new_settled = parse_price(line.get('settled_price'))
            old_unit = parse_price(old.get('original_price'))
            if old_settled is None or new_settled is None or old_unit is None:
                continue
            previously_applied_reduction = max(Decimal(0), old_unit - old_settled)
            reversal_per_unit = new_settled - old_settled
            if previously_applied_reduction <= 0 and reversal_per_unit == 0:
                continue
            old_qty = old.get('quantity') or 0
            recovery_amount = previously_applied_reduction * Decimal(str(old_qty))
            clawbacks.append({
                'row_id': line['row_id'],
                'volume': line['volume'],
                'previous_receipt_id': previous_receipt['receipt_id'],
                'old_quantity': old.get('quantity'),
                'old_original_price': old.get('original_price'),
                'old_settled_price': old.get('settled_price'),
                'correct_price': line.get('settled_price'),
                'reversed_per_unit': native_number(reversal_per_unit),
                'erroneous_reduction_per_unit': native_number(previously_applied_reduction),
                'recovery_quantity': old_qty,
                'recovery_amount': native_number(recovery_amount),
            })
        return clawbacks

    def _issue_receipt(self, key, view, delivery, total, discount):
        station, box = key
        previous = self._last_receipt.get(key)
        self._box_versions[key] += 1
        version = self._box_versions[key]

        newest_trigger = max(
            view['close_seqs'] + view['correction_seqs'] +
            [row['original']['seq'] for row in view['rows']],
            default=0,
        )
        if previous is None:
            phase = 'initial'
        elif view['correction_seqs'] and \
                max(view['correction_seqs']) > previous['issued_after_seq']:
            phase = 'reopen_correction'
        elif view['close_seqs'] and max(view['close_seqs']) > previous['issued_after_seq']:
            phase = 'completion'
        else:
            phase = 'resettlement'

        used_refs = []
        raw_seqs = set()
        for line in delivery:
            view_row = next(r for r in view['rows'] if r['row_id'] == line['row_id'])
            original = view_row['original']
            raw_seqs.add(original['seq'])
            for report in view_row['reports'][1:]:
                raw_seqs.add(report['seq'])
            for correction in view_row['corrections']:
                raw_seqs.add(correction['seq'])
            used_refs.append({
                'row_id': line['row_id'],
                'volume': line['volume'],
                'report_seq': original['seq'],
                'order': line['order'],
                'quantity_used': line['quantity'],
                'original_price': line['original_price'],
                'settled_price': line['settled_price'],
                'correction_seqs': [c['seq'] for c in view_row['corrections']],
            })
        for seq in view['close_seqs']:
            raw_seqs.add(seq)

        clawbacks = self._build_clawbacks(previous, delivery)
        receipt = {
            'receipt_id': 'RCPT-%s-%s-%03d' % (station, box, version),
            'station': station,
            'box': box,
            'version': version,
            'phase': phase,
            'box_quantity': total,
            'discount_applied': discount,
            'discount_step': int(self.discount_step),
            'threshold': self.threshold,
            'price_floor': int(self.price_floor),
            'supersedes': previous['receipt_id'] if previous else None,
            'trigger_seq': newest_trigger,
            'issued_after_seq': self._seq - 1,
            'lines': copy.deepcopy(delivery),
            'used_row_refs': used_refs,
            'raw_event_seqs': sorted(raw_seqs),
            'clawbacks': clawbacks,
        }
        self.receipts.append(receipt)
        self._last_receipt[key] = receipt
        return receipt

    def settle(self):
        """Recompute every box and append receipts for changed settled boxes."""
        delivery_all = []
        audit_all = []
        pending_all = []

        # Audit table follows global original-report order (one canonical row
        # per stable row id, with the untouched original values).
        seen_canonical = set()
        for line in self.lines:
            key = (line['station'], line['box'],
                   line.get('row_id') or ('~seq-%d' % line['seq']))
            if key in seen_canonical:
                continue
            seen_canonical.add(key)
            audit_all.append({
                'station': line['station'],
                'box': line['box'],
                'row_id': line.get('row_id'),
                'volume': line['source'],
                'seq': line['seq'],
                'qualification': line.get('qualification'),
                'eligible': bool(line.get('approved')) and line.get('qty') is not None,
                'quantity': line.get('qty'),
                'unit_price': native_number(line['price']) if line.get('price') is not None else None,
            })

        for key in self._box_order:
            station, box = key
            view = self._box_view(station, box)

            if not view['complete']:
                pending_all.append({
                    'station': station,
                    'box': box,
                    'contributing_volumes': list(view['contributing_volumes']),
                    'closed_volumes': list(view['closed_volumes']),
                    'missing_volumes': list(view['missing_volumes']),
                    'canonical_row_count': len(view['keys']),
                    'eligible_quantity': view['eligible_total'],
                    'reason': 'awaiting_volume_closing_order',
                })
                self._last_state_key[key] = self._state_key(
                    view, [], False)
                continue

            total = view['eligible_total']
            discount = total >= self.threshold
            delivery = [self._delivery_line(row, station, box, total, discount)
                        for row in view['rows']]

            state_key = self._state_key(view, delivery, discount)
            if self._last_state_key.get(key) != state_key:
                self._issue_receipt(key, view, delivery, total, discount)
                self._last_state_key[key] = state_key

            delivery_all.extend(delivery)

        self.delivery = delivery_all
        self.audit = audit_all
        self.pending = pending_all
        return self.snapshot()

    # -- output helpers ----------------------------------------------------

    def snapshot(self):
        return {
            'delivery': copy.deepcopy(self.delivery),
            'audit': copy.deepcopy(self.audit),
            'pending': copy.deepcopy(self.pending),
            'receipts': copy.deepcopy(self.receipts),
            'corrections': copy.deepcopy(self.corrections),
            'unapplied_corrections': copy.deepcopy(self.unapplied_corrections),
            'events': copy.deepcopy(self.events),
            'engine': self,
        }

    # Rows shaped for the DataFlows output resources -----------------------

    def delivery_rows(self):
        return [dict(row) for row in self.delivery]

    def audit_rows(self):
        return [dict(row) for row in self.audit]

    def pending_rows(self):
        return [dict(row) for row in self.pending]

    def receipt_rows(self):
        rows = []
        for receipt in self.receipts:
            rows.append({
                'receipt_id': receipt['receipt_id'],
                'station': receipt['station'],
                'box': receipt['box'],
                'version': receipt['version'],
                'phase': receipt['phase'],
                'box_quantity': receipt['box_quantity'],
                'discount_applied': receipt['discount_applied'],
                'discount_step': receipt['discount_step'],
                'threshold': receipt['threshold'],
                'price_floor': receipt['price_floor'],
                'supersedes': receipt['supersedes'],
                'trigger_seq': receipt['trigger_seq'],
                'issued_after_seq': receipt['issued_after_seq'],
                'line_count': len(receipt['lines']),
                'lines_json': json.dumps(receipt['lines'], ensure_ascii=False,
                                         sort_keys=True, default=str),
                'used_row_refs_json': json.dumps(receipt['used_row_refs'],
                                                  ensure_ascii=False,
                                                  sort_keys=True, default=str),
                'raw_event_seqs_json': json.dumps(receipt['raw_event_seqs']),
                'clawbacks_json': json.dumps(receipt['clawbacks'],
                                            ensure_ascii=False,
                                            sort_keys=True, default=str),
            })
        return rows


# ---------------------------------------------------------------------------
# One-shot input tee (materialize a non-replayable source once)
# ---------------------------------------------------------------------------

class SharedOneShotInput(object):
    """Materialize one-shot resources a single time.

    Every reader gets an independent replayable iterator over the buffered
    rows.  A downstream reader that reads only the first row and abandons
    (the first auditor scenario) cannot consume or starve the copy used by
    the cleaning flow or the audit table.
    """

    def __init__(self, resources):
        self.buffers = OrderedDict()
        for name, rows in _coerce_resource_pairs(resources):
            self.buffers[name] = list(rows)

    def names(self):
        return list(self.buffers.keys())

    def rows(self, name):
        return list(self.buffers[name])

    def reader(self, name):
        return iter(list(self.buffers[name]))

    def resource_pairs(self):
        return [(name, iter(list(buffer))) for name, buffer in self.buffers.items()]

    def flow_link(self):
        """A raw Resource-loader Flow link replaying the buffered resources."""
        return raw_resource_loader(self.resource_pairs())

    def flow_links(self):
        return [self.flow_link()]


def tee_one_shot(iterable, copies=2):
    """Split one one-shot iterable into ``copies`` independent iterators."""
    import itertools as _itertools
    return _itertools.tee(iterable, copies)


def raw_resource_loader(resources):
    """Build a DataFlows package processor that feeds named one-shot resources
    WITHOUT schema inference/projection.

    Unlike :class:`dataflows.helpers.iterable_loader.iterable_loader`, this
    declares each resource with an empty schema and yields the raw row
    iterator directly, so heterogeneous records (original rows plus closing
    orders that carry different columns) keep every key.  The row iterables
    are drained exactly once by the downstream cleaning processor.
    """
    pairs = _coerce_resource_pairs(resources)

    def func(package):
        descriptor = package.pkg.descriptor
        descriptor['resources'] = [
            {'name': name, 'path': '%s.csv' % name,
             'schema': {'fields': []}}
            for name, _rows in pairs
        ]
        yield package.pkg
        for _name, rows in pairs:
            yield iter(rows)

    func.resource_pairs = pairs
    return func


# ---------------------------------------------------------------------------
# Resource coercion and the real Flow entry
# ---------------------------------------------------------------------------

def _coerce_resource_pairs(resources):
    """Normalize many input shapes into ``[(name, rows_iterable), ...]``."""
    if resources is None:
        return []

    # A single dict mapping name -> rows.
    if isinstance(resources, dict) and not _is_row_dict(resources):
        return [(str(name), rows) for name, rows in resources.items()]

    # A single (name, rows) pair.
    if isinstance(resources, tuple) and len(resources) == 2 and \
            isinstance(resources[0], str) and not isinstance(resources[1], str):
        return [(resources[0], resources[1])]

    if not isinstance(resources, (list, tuple)):
        # A bare iterable of rows (generator etc.) -> one resource.
        return [('box_input', resources)]

    pairs = []
    for item in resources:
        if isinstance(item, tuple) and len(item) == 2 and isinstance(item[0], str):
            pairs.append((item[0], item[1]))
        elif isinstance(item, dict) and not _is_row_dict(item) and (
                'rows' in item or 'data' in item or 'iterable' in item):
            name = str(item.get('name') or item.get('resource') or
                       'box_resource_%d' % (len(pairs) + 1))
            rows = item.get('rows') if item.get('rows') is not None \
                else item.get('data', item.get('iterable'))
            pairs.append((name, rows))
        else:
            # A plain row dict (or a row-like item): treat the whole list as
            # one unnamed resource.
            pairs.append(('box_input', resources))
            break
    return pairs


def _is_row_dict(value):
    # A row dict carries typical row content but no resource wrapper keys.
    return isinstance(value, dict) and any(
        key in value for key in
        STATION_KEYS + BOX_KEYS + ROW_ID_KEYS + QTY_KEYS + PRICE_KEYS +
        KIND_KEYS + ('rows', 'data')
    ) and 'rows' not in value and 'data' not in value


def box_cleaning(engine=None, **engine_options):
    """Return a DataFlows package processor function for the box cleaning.

    Use inside a real :class:`dataflows.Flow`::

        Flow(raw_resource_loader([
                ('north_temp', temp_rows()),
                ('north_resident_south', merged_rows())]),
             box_cleaning()).results()

    Or use :class:`BoxCleaningPipeline` for staged feeds with a persistent
    receipt ledger.  The processor drains every upstream resource exactly
    once into the shared :class:`BoxCleaningEngine` and emits
    ``box_delivery``, ``box_audit``, ``pending_boxes`` and ``box_receipts``
    resources.
    """
    if engine is None:
        engine = BoxCleaningEngine(**engine_options)

    output_names = ('box_delivery', 'box_audit', 'pending_boxes', 'box_receipts')

    def _field(name, field_type, **extra):
        field = {'name': name, 'type': field_type, 'format': 'default'}
        field.update(extra)
        return field

    output_schemas = {
        'box_delivery': {
            'fields': [
                _field('station', 'string'), _field('box', 'string'),
                _field('row_id', 'string'), _field('volume', 'string'),
                _field('order', 'integer'), _field('seq', 'integer'),
                _field('qualification', 'string'), _field('eligible', 'boolean'),
                _field('quantity', 'integer'), _field('original_price', 'number'),
                _field('settled_price', 'number'),
                _field('discount_per_unit', 'number'),
                _field('row_discounted', 'boolean'),
                _field('box_quantity', 'integer'), _field('box_discount', 'boolean'),
                _field('report_count', 'integer'), _field('corrected', 'boolean'),
            ],
        },
        'box_audit': {
            'fields': [
                _field('station', 'string'), _field('box', 'string'),
                _field('row_id', 'string'), _field('volume', 'string'),
                _field('seq', 'integer'), _field('qualification', 'string'),
                _field('eligible', 'boolean'), _field('quantity', 'integer'),
                _field('unit_price', 'number'),
            ],
        },
        'pending_boxes': {
            # The *_volumes columns are native lists and intentionally not
            # schema-cast; only scalar columns are declared.
            'fields': [
                _field('station', 'string'), _field('box', 'string'),
                _field('canonical_row_count', 'integer'),
                _field('eligible_quantity', 'integer'),
                _field('reason', 'string'),
            ],
        },
        'box_receipts': {
            'fields': [
                _field('receipt_id', 'string'), _field('station', 'string'),
                _field('box', 'string'), _field('version', 'integer'),
                _field('phase', 'string'), _field('box_quantity', 'integer'),
                _field('discount_applied', 'boolean'),
                _field('discount_step', 'integer'), _field('threshold', 'integer'),
                _field('price_floor', 'integer'), _field('supersedes', 'string'),
                _field('trigger_seq', 'integer'),
                _field('issued_after_seq', 'integer'),
                _field('line_count', 'integer'),
                _field('lines_json', 'string'),
                _field('used_row_refs_json', 'string'),
                _field('raw_event_seqs_json', 'string'),
                _field('clawbacks_json', 'string'),
            ],
        },
    }

    def func(package):
        descriptor = package.pkg.descriptor
        descriptor['resources'] = [
            {'name': name, 'path': '%s.csv' % name,
             'schema': copy.deepcopy(output_schemas[name])}
            for name in output_names
        ]
        yield package.pkg

        for resource in package:
            engine.ingest_rows(resource, source=resource.res.name)

        snapshot = engine.settle()
        func.last_snapshot = snapshot
        func.engine = engine

        yield iter(engine.delivery_rows())
        yield iter(engine.audit_rows())
        yield iter(engine.pending_rows())
        yield iter(engine.receipt_rows())

    func.engine = engine
    func.last_snapshot = None
    return func


# Backwards/alias-friendly processor class for callers that prefer a
# DataStreamProcessor instance over the idiomatic package-function factory.
class BoxCleaningProcessor(DataStreamProcessor):
    """Flow link backed by a shared :class:`BoxCleaningEngine`.

    Usable directly in a chain::

        Flow(raw_resource_loader(resources), BoxCleaningProcessor()).results()

    The same engine instance is retained on ``self.engine`` and survives
    across staged Flow runs that reuse the processor.
    """

    def __init__(self, engine=None, **engine_options):
        super(BoxCleaningProcessor, self).__init__()
        self.engine = engine or BoxCleaningEngine(**engine_options)
        self.package_func = box_cleaning(engine=self.engine)
        self._adapter = datapackage_processor(self.package_func)
        self.last_snapshot = None

    def __call__(self, source=None, position=None):
        self._adapter(source=source, position=position)
        return self._adapter

    def settle(self):
        self.last_snapshot = self.engine.settle()
        return self.last_snapshot


class BoxCleaningPipeline(object):
    """Drive the cleaning through real DataFlows Flow entries, staged.

    Each :meth:`feed` builds a fresh ``Flow`` over named one-shot resources
    (using :class:`iterable_loader`) and runs the :func:`box_cleaning`
    processor against the same persistent engine.  Returns the engine
    snapshot after the feed.
    """

    def __init__(self, engine=None, **engine_options):
        self.engine = engine or BoxCleaningEngine(**engine_options)
        self.last_results = None
        self.last_dp = None
        self.last_snapshot = None

    def build_flow(self, resources):
        return Flow(raw_resource_loader(resources), box_cleaning(engine=self.engine))

    def feed(self, resources, on_error=None):
        flow = self.build_flow(resources)
        results, dp, _stats = flow.results(on_error=on_error) \
            if on_error is not None else flow.results()
        self.last_results = results
        self.last_dp = dp
        self.last_snapshot = self.engine.snapshot()
        return self.last_snapshot

    # Convenience accessors over the latest snapshot -----------------------

    def snapshot(self):
        """Return a deep-copied snapshot of the current engine state."""
        return self.engine.snapshot()

    @property
    def delivery(self):
        return self.engine.delivery

    @property
    def audit(self):
        return self.engine.audit

    @property
    def pending(self):
        return self.engine.pending

    @property
    def receipts(self):
        return self.engine.receipts


def run_box_cleaning(resources, engine=None, **engine_options):
    """One-call entry: feed one or more one-shot resources through a real
    Flow and return the resulting snapshot.

    ``resources`` accepts ``[(name, rows), ...]``, ``{name: rows}``, a list of
    row dicts (one ``box_input`` resource) or a bare row iterable.
    """
    pipeline = BoxCleaningPipeline(engine=engine, **engine_options)
    snapshot = pipeline.feed(resources)
    snapshot['pipeline'] = pipeline
    return snapshot


def clean_box_rows(rows, source='box_input', **engine_options):
    """Pure-function convenience for a single resource of original rows."""
    engine = BoxCleaningEngine(**engine_options)
    engine.ingest_rows(rows, source=source)
    return engine.settle()


def replay_box_timeline(epochs, **engine_options):
    """Replay staged epochs (list of resource batches) through one engine.

    Each epoch is either ``[(name, rows), ...]`` or a bare row iterable;
    the engine settles after every epoch, so a correction epoch produces a
    new receipt while earlier receipts remain in the append-only ledger.
    """
    pipeline = BoxCleaningPipeline(**engine_options)
    snapshots = []
    for epoch in epochs:
        snapshots.append(pipeline.feed(epoch))
    return pipeline.engine.snapshot()

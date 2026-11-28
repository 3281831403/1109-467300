"""Unit tests for the correction ingestion ledger."""

import struct
from binascii import crc32

import pytest

from botocore.cbor import CBOR_UNDEFINED, is_undefined
from botocore.eventstream import EventStreamError
from botocore.ledger import (
    CLEARED,
    NOT_READ,
    NOT_REPORTED,
    SET,
    CorrectionLedger,
    CorrectionStream,
)

U = CBOR_UNDEFINED

BASE = {
    'R17': {'rate.usd': 10, 'fee.usd': 2},
    'R18': {'rate.usd': 20, 'fee.usd': 3},
    'R19': {'rate.usd': 30, 'fee.usd': 4},
}

ORDER = ['R17', 'R18', 'R19']


def layout(number, order=ORDER):
    return ('Layout', {'correction': number, 'waybills': order})


def patch(number, slots, condition=None):
    body = {'correction': number, 'slots': slots}
    if condition is not None:
        body['condition'] = condition
    return ('Patch', body)


def complete(ledger, number, slots, condition=None):
    ledger.feed(patch(number, slots, condition))
    return ledger.feed(layout(number))


def changes_of(delivery):
    return {
        waybill: {
            name: (change.previous, change.current)
            for name, change in fields.items()
        }
        for waybill, fields in delivery.changes.items()
    }


@pytest.fixture
def ledger():
    return CorrectionLedger(BASE)


def feed_scenario(ledger):
    ledger.feed(
        patch(42, [U, {'fee.usd': None, 'rate.usd': U}, {}])
    )
    complete(
        ledger,
        44,
        [{'rate.usd': 12}, {'rate.usd': 25}, {}],
        {'waybill': 'R18', 'field': 'fee.usd', 'value': 3},
    )
    complete(
        ledger,
        46,
        [{}, {}, {'fee.usd': 8}],
        {'waybill': 'R17', 'field': 'rate.usd', 'value': 12},
    )
    complete(
        ledger,
        47,
        [{'fee.usd': 7}, {}, {}],
        {'waybill': 'R19', 'field': 'fee.usd', 'value': 4},
    )
    complete(ledger, 48, [{}, {}, {'rate.usd': 31}])
    return ledger.feed(layout(42))


def test_incomplete_correction_does_not_change_state(ledger):
    delivery = ledger.feed(
        patch(42, [U, {'fee.usd': None, 'rate.usd': U}, {}])
    )
    assert not delivery.changed
    assert delivery.state == BASE
    assert delivery.applied == frozenset()
    assert ledger.pending == {42}


def test_out_of_order_parts_complete_a_correction(ledger):
    ledger.feed(layout(42, ['R17', 'R18', 'R19']))
    assert ledger.state == BASE
    delivery = ledger.feed(
        patch(42, [U, {'fee.usd': None, 'rate.usd': U}, {}])
    )
    assert delivery.changed
    assert delivery.state['R18']['fee.usd'] is None
    assert delivery.state['R18']['rate.usd'] == 20
    assert ledger.pending == set()


def test_condition_uses_state_before_the_correction(ledger):
    complete(
        ledger,
        44,
        [{'rate.usd': 12}, {'rate.usd': 25}, {}],
        {'waybill': 'R18', 'field': 'fee.usd', 'value': 3},
    )
    assert ledger.state['R17']['rate.usd'] == 12
    assert ledger.state['R18']['rate.usd'] == 25

    complete(
        ledger,
        47,
        [{'fee.usd': 7}, {}, {}],
        {'waybill': 'R19', 'field': 'fee.usd', 'value': 4},
    )
    # R19's fee still equals its base value at this point, so 47 applies.
    assert ledger.state['R17']['fee.usd'] == 7
    assert 47 in ledger.applied


def test_condition_failure_makes_whole_correction_inert(ledger):
    delivery = complete(
        ledger,
        47,
        [{'fee.usd': 7}, {}, {}],
        {'waybill': 'R19', 'field': 'fee.usd', 'value': 99},
    )
    assert not delivery.changed
    assert 47 not in delivery.applied
    assert delivery.corrections[0].applied is False


def test_undefined_slot_keeps_index_and_skips_waybill(ledger):
    complete(ledger, 50, [U, {'fee.usd': 9}, {'rate.usd': 33}])
    assert ledger.state['R17'] == {'rate.usd': 10, 'fee.usd': 2}
    assert ledger.state['R18']['fee.usd'] == 9
    assert ledger.state['R19']['rate.usd'] == 33


def test_undefined_and_missing_fields_keep_amounts_but_are_auditable(
    ledger,
):
    delivery = complete(
        ledger,
        51,
        [{'rate.usd': U, 'fee.usd': None}, {}, {}],
    )
    record = delivery.corrections[0]
    assert ledger.state['R17']['rate.usd'] == 10
    assert ledger.state['R17']['fee.usd'] is None
    assert record.slot(0).state_of('rate.usd') == NOT_READ
    assert record.slot(0).state_of('fee.usd') == CLEARED
    assert record.slot(0).state_of('unknown') == NOT_REPORTED


def test_late_earlier_correction_re_evaluates_later_ones(ledger):
    delivery = feed_scenario(ledger)
    assert set(delivery.applied) == {42, 47, 48}
    assert delivery.state == {
        'R17': {'rate.usd': 10, 'fee.usd': 7},
        'R18': {'rate.usd': 20, 'fee.usd': None},
        'R19': {'rate.usd': 31, 'fee.usd': 4},
    }


def test_net_changes_only_report_the_end_state(ledger):
    delivery = feed_scenario(ledger)
    # R17 rate went 12 -> 10 and fee 2 -> 7.  No intermediate values.
    assert changes_of(delivery) == {
        'R17': {'rate.usd': (12, 10), 'fee.usd': (2, 7)},
        'R18': {'rate.usd': (25, 20), 'fee.usd': (3, None)},
        'R19': {'fee.usd': (8, 4)},
    }
    rate_change = delivery.changes['R17']['rate.usd']
    assert rate_change.restored
    fee_change = delivery.changes['R18']['fee.usd']
    assert fee_change.cleared


def test_untouched_field_is_not_reported(ledger):
    delivery = feed_scenario(ledger)
    # R19's rate stayed 31 throughout the frame.
    assert 'rate.usd' not in delivery.changes['R19']


def test_claim_returns_only_changed_fields(ledger):
    delivery = feed_scenario(ledger)
    claim = delivery.claim()
    assert set(claim.fields()) == {
        ('R17', 'rate.usd'),
        ('R17', 'fee.usd'),
        ('R18', 'rate.usd'),
        ('R18', 'fee.usd'),
        ('R19', 'fee.usd'),
    }
    assert claim.as_dict()['R18']['fee.usd'] is None
    assert claim.applied == delivery.applied

    only_rate = delivery.claim(fields=['rate.usd'])
    assert set(name for _, name in only_rate.fields()) == {'rate.usd'}


def test_claim_is_a_stable_snapshot(ledger):
    delivery = feed_scenario(ledger)
    claim = delivery.claim()
    before = claim.as_dict()

    ledger.feed({'Seal': {'correction': 44}})
    complete(ledger, 45, [{'rate.usd': 12}, {}, {}])

    assert claim.as_dict() == before
    assert claim.applied == {42, 47, 48}
    assert delivery.state['R17'] == {'rate.usd': 10, 'fee.usd': 7}
    assert delivery.state['R18']['fee.usd'] is None


def test_correction_record_locates_clear_slot(ledger):
    delivery = feed_scenario(ledger)
    record = next(r for r in delivery.corrections if r.number == 42)
    assert record.applied
    assert record.waybills == ('R17', 'R18', 'R19')
    assert record.slot(1).state_of('fee.usd') == CLEARED
    assert record.slot(1).state_of('rate.usd') == NOT_READ
    assert record.slot(0).slot_undefined is True
    assert record.slot(0).waybill_undefined is False
    assert record.cleared_fields() == {'R18': {'fee.usd': 1}}


def test_seal_freezes_settlement_and_keeps_provisional(ledger):
    feed_scenario(ledger)
    delivery = ledger.feed({'Seal': {'correction': 44}})
    assert delivery.sealed_through == 44
    assert delivery.settlement == {
        'R17': {'rate.usd': 10, 'fee.usd': 2},
        'R18': {'rate.usd': 20, 'fee.usd': None},
        'R19': {'rate.usd': 30, 'fee.usd': 4},
    }
    assert delivery.state == {
        'R17': {'rate.usd': 10, 'fee.usd': 7},
        'R18': {'rate.usd': 20, 'fee.usd': None},
        'R19': {'rate.usd': 31, 'fee.usd': 4},
    }


def test_post_seal_correction_updates_provisional_only(ledger):
    feed_scenario(ledger)
    ledger.feed({'Seal': {'correction': 44}})
    settled = ledger.settlement
    delivery = complete(ledger, 45, [{'rate.usd': 12}, {}, {}])
    assert changes_of(delivery) == {
        'R17': {'rate.usd': (10, 12), 'fee.usd': (7, 2)},
        'R19': {'fee.usd': (4, 8)},
    }
    assert delivery.state == {
        'R17': {'rate.usd': 12, 'fee.usd': 2},
        'R18': {'rate.usd': 20, 'fee.usd': None},
        'R19': {'rate.usd': 31, 'fee.usd': 8},
    }
    assert set(delivery.applied) == {42, 45, 46, 48}
    assert 47 not in delivery.applied
    assert ledger.settlement == settled


def test_sealed_raw_events_are_not_needed(ledger):
    complete(ledger, 40, [{'rate.usd': 11}, {}, {}])
    ledger.feed({'Seal': {'correction': 40}})
    assert 40 not in {c.number for c in ledger.corrections}
    # A duplicate for the sealed range is ignored, not replayed.
    delivery = ledger.feed(layout(40))
    assert not delivery.changed
    assert ledger.state['R17']['rate.usd'] == 11


def test_precondition_can_clear_or_average_values(ledger):
    complete(ledger, 52, [{'rate.usd': None}, {}, {}])
    assert ledger.state['R17']['rate.usd'] is None
    # A later precondition cannot match a cleared amount.
    delivery = complete(
        ledger,
        53,
        [{'rate.usd': 20}, {}, {}],
        {'waybill': 'R17', 'field': 'rate.usd', 'value': 0},
    )
    assert 53 not in delivery.applied


def test_feed_accepts_event_name_and_payload(ledger):
    ledger.feed('Patch', {'correction': 60, 'slots': [{'fee.usd': 1}, {}, {}]})
    delivery = ledger.feed(
        'Layout', {'correction': 60, 'waybills': ['R17', 'R18', 'R19']}
    )
    assert delivery.state['R17']['fee.usd'] == 1
    assert delivery.changed


def test_feed_can_return_a_claim_directly(ledger):
    ledger.feed(patch(61, [{'fee.usd': 5}, {}, {}]))
    claim = ledger.feed(
        layout(61),
        claim='changes',
    )
    assert set(claim.fields()) == {('R17', 'fee.usd')}
    assert claim.as_dict() == {'R17': {'fee.usd': 5}}


# -- CBOR event stream end to end ---------------------------------------


def _encode_uint(value):
    major = 0
    if value < 24:
        return bytes([major << 5 | value])
    for info, size in ((24, 1), (25, 2), (26, 4), (27, 8)):
        if value < 1 << (size * 8):
            return bytes([major << 5 | info]) + value.to_bytes(size, 'big')
    raise ValueError(value)


def _encode_int(value):
    if value >= 0:
        return _encode_uint(value)
    return bytes([0x20 | 0]) + _encode_uint(-1 - value)[:0] if False else (
        _encode_negative(value)
    )


def _encode_negative(value):
    encoded = _encode_uint(-1 - value)
    initial = encoded[0]
    return bytes([initial | 0x20]) + encoded[1:]


def _encode_text(value):
    data = value.encode('utf-8')
    length = len(data)
    if length < 24:
        return bytes([0x60 | length]) + data
    if length < 256:
        return bytes([0x78, length]) + data
    return bytes([0x79]) + length.to_bytes(2, 'big') + data


def _encode(value, indefinite=False):
    if value is U:
        return b'\xf7'
    if value is None:
        return b'\xf6'
    if value is True:
        return b'\xf5'
    if value is False:
        return b'\xf4'
    if isinstance(value, int):
        return _encode_int(value)
    if isinstance(value, str):
        return _encode_text(value)
    if isinstance(value, float):
        return b'\xfb' + struct.pack('>d', value)
    if isinstance(value, list):
        if indefinite:
            return b'\x9f' + b''.join(
                _encode(item) for item in value
            ) + b'\xff'
        return bytes([0x80 | len(value)]) + b''.join(
            _encode(item) for item in value
        )
    if isinstance(value, dict):
        body = b''.join(
            _encode(key, indefinite) + _encode(item, indefinite)
            for key, item in value.items()
        )
        if indefinite:
            return b'\xbf' + body + b'\xff'
        return bytes([0xa0 | len(value)]) + body
    raise TypeError(value)


def _header(name, value):
    if isinstance(value, str):
        encoded_value = _encode_text(value)
        return (
            bytes([len(name)])
            + name.encode()
            + bytes([7])
            + len(value.encode()).to_bytes(2, 'big')
            + value.encode()
        )
    raise TypeError(value)


def _message(event_type, payload, indefinite=False):
    headers = b''.join(
        [
            _header(':event-type', event_type),
            _header(':content-type', 'application/cbor'),
        ]
    )
    body = _encode(payload, indefinite=indefinite)
    total = 12 + len(headers) + len(body) + 4
    prelude = struct.pack('>II', total, len(headers))
    prelude_crc = crc32(prelude) & 0xFFFFFFFF
    first = prelude + struct.pack('>I', prelude_crc)
    # botocore validates the message CRC by seeding crc32 with the prelude
    # CRC and hashing everything after the first 4 bytes of the prelude.
    message_crc = crc32(first[8:] + headers + body, prelude_crc) & 0xFFFFFFFF
    return first + headers + body + struct.pack('>I', message_crc)


class _RawStream:
    def __init__(self, chunks):
        self._chunks = chunks

    def stream(self):
        yield from self._chunks


class _ErrorRawStream:
    def stream(self):
        yield _message(
            'initial-response',
            {'base': BASE},
        )
        headers = b''.join(
            [
                _header(':message-type', 'error'),
                _header(':error-code', 'Boom'),
                _header(':error-message', 'kaput'),
            ]
        )
        total = 12 + len(headers) + 0 + 4
        prelude = struct.pack('>II', total, len(headers))
        prelude_crc = crc32(prelude) & 0xFFFFFFFF
        first = prelude + struct.pack('>I', prelude_crc)
        message_crc = crc32(first[8:] + headers, prelude_crc) & 0xFFFFFFFF
        yield first + headers + struct.pack('>I', message_crc)


def _scenario_events(indefinite=False):
    return [
        _message('initial-response', {'base': BASE}, indefinite),
        _message(
            'Patch',
            {
                'correction': 42,
                'slots': [U, {'fee.usd': None, 'rate.usd': U}, {}],
            },
            indefinite,
        ),
        _message('Layout', {'correction': 42, 'waybills': ORDER}, indefinite),
        _message('Seal', {'correction': 44}, indefinite),
    ]


@pytest.mark.parametrize('indefinite', [False, True])
def test_stream_handles_definite_and_indefinite_containers(indefinite):
    stream = CorrectionStream(
        _RawStream([b''.join(_scenario_events(indefinite))])
    )
    deliveries = list(stream)
    final = deliveries[-1]
    assert final.state['R18']['fee.usd'] is None
    assert final.state['R18']['rate.usd'] == 20
    assert final.sealed_through == 44
    assert final.settlement['R17'] == {'rate.usd': 10, 'fee.usd': 2}


def test_stream_surfaces_parsed_payload_and_audits_clear():
    stream = CorrectionStream(
        _RawStream([b''.join(_scenario_events())]), only_changes=True
    )
    deliveries = list(stream)
    completion = next(d for d in deliveries if d.frame == 'layout')
    record = completion.corrections[0]
    assert record.slot(1).state_of('fee.usd') == CLEARED
    assert record.slot(1).state_of('rate.usd') == NOT_READ


def test_stream_error_keeps_previous_deliveries():
    deliveries = []
    stream = CorrectionStream(_ErrorRawStream())
    with pytest.raises(EventStreamError):
        for delivery in stream:
            deliveries.append(delivery)
    assert len(deliveries) == 1
    assert deliveries[0].state == BASE


def test_stream_reports_timestamps_and_dicts_unchanged():
    payload = {'base': BASE, 'seen': 1.5}
    encoded = _message('initial-response', payload)
    stream = CorrectionStream(_RawStream([encoded]))
    delivery = next(iter(stream))
    assert isinstance(delivery.state, dict)
    assert isinstance(delivery.state['R17'], dict)


def test_stream_accepts_parsed_events():
    events = [
        {'initial-response': {'base': BASE}},
        {'Patch': {'correction': 70, 'slots': [{'fee.usd': 9}, {}, {}]}},
        {'Layout': {'correction': 70, 'waybills': ORDER}},
    ]
    deliveries = list(CorrectionStream(events))
    assert deliveries[-1].state['R17']['fee.usd'] == 9
    assert deliveries[-1].corrections[0].applied


def test_precondition_looking_at_its_own_correction_uses_prior_state(
    ledger,
):
    # 44 sets R17 rate to 12 and checks R18 fee == 3 (still true then).
    complete(
        ledger,
        44,
        [{'rate.usd': 12}, {'rate.usd': 25}, {}],
        {'waybill': 'R18', 'field': 'fee.usd', 'value': 3},
    )
    # 46 requires R17 rate == 12, which is now true.
    delivery = complete(
        ledger,
        46,
        [{}, {}, {'fee.usd': 8}],
        {'waybill': 'R17', 'field': 'rate.usd', 'value': 12},
    )
    assert 46 in delivery.applied
    assert delivery.state['R19']['fee.usd'] == 8


def test_duplicate_part_is_idempotent(ledger):
    delivery = complete(ledger, 80, [{'rate.usd': 90}, {}, {}])
    assert delivery.state['R17']['rate.usd'] == 90
    duplicate = ledger.feed(layout(80))
    assert not duplicate.changed
    assert duplicate.state['R17']['rate.usd'] == 90


def test_feed_with_field_list_returns_targeted_claim(ledger):
    ledger.feed(patch(90, [{'rate.usd': 77, 'fee.usd': 6}, {}, {}]))
    claim = ledger.feed(layout(90), claim=['rate.usd'])
    assert set(claim.fields()) == {('R17', 'rate.usd')}
    assert claim.as_dict() == {'R17': {'rate.usd': 77}}
    # The full state still contains the unclaimed fee change.
    assert ledger.state['R17']['fee.usd'] == 6


def test_claim_exposes_applied_corrections_at_delivery_time(ledger):
    feed_scenario(ledger)
    delivery = ledger.feed({'Seal': {'correction': 44}})
    claim = delivery.claim()
    assert {record.number for record in claim.corrections} == set()
    assert claim.applied == {42, 47, 48}


def test_eventstream_module_reexports_ledger_types():
    from botocore import eventstream

    assert eventstream.CorrectionLedger is CorrectionLedger
    assert eventstream.CorrectionStream is CorrectionStream
    with pytest.raises(AttributeError):
        eventstream.NotAThing


def test_settlement_advance_only_folds_new_inline_corrections(ledger):
    complete(ledger, 44, [{'rate.usd': 12}, {}, {}])
    ledger.feed({'Seal': {'correction': 44}})
    first_settlement = ledger.settlement
    assert first_settlement['R17']['rate.usd'] == 12
    # A later Seal extends the line; existing settlement must not be re-run.
    complete(ledger, 46, [{}, {}, {'fee.usd': 8}])
    delivery = ledger.feed({'Seal': {'correction': 46}})
    assert delivery.settlement['R17']['rate.usd'] == 12
    assert delivery.settlement['R19']['fee.usd'] == 8


def test_convenience_aliases_and_ingest_helper():
    from botocore import corrections
    from botocore.ledger import (
        Claim,
        CorrectionAudit,
        CorrectionLedger,
        Delivery,
        FareLedger,
        ingest_events,
    )

    assert FareLedger is CorrectionLedger
    assert corrections.CorrectionLedger is CorrectionLedger
    assert corrections.Claim is Claim
    assert corrections.Delivery is Delivery
    assert corrections.CorrectionAudit is CorrectionAudit

    events = [
        {'initial-response': {'base': BASE}},
        {'Patch': {'correction': 1, 'slots': [{'rate.usd': 15}, {}, {}]}},
        {'Layout': {'correction': 1, 'waybills': ORDER}},
    ]
    state = ingest_events(events)
    assert state['R17']['rate.usd'] == 15
    rate_only = ingest_events(events, fields=['rate.usd'])
    assert rate_only == {
        'R17': {'rate.usd': 15},
        'R18': {'rate.usd': 20},
        'R19': {'rate.usd': 30},
    }


def test_delivery_alias_claim_methods(ledger):
    delivery = complete(ledger, 3, [{'rate.usd': 19}, {}, {}])
    for method in ('take', 'updates', 'delta'):
        claim = getattr(delivery, method)(fields=['rate.usd'])
        assert claim.as_dict() == {'R17': {'rate.usd': 19}}
    assert delivery['R17']['rate.usd'] == 19

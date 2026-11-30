# -----------------------------------------------------------------------------
#   Copyright (c) 2008 by David P. D. Moss. All rights reserved.
#
#   Released under the BSD license. See the LICENSE file for details.
# -----------------------------------------------------------------------------
"""Tests for netaddr.contrib.address_audit."""

from datetime import datetime

import pytest

from netaddr import IPSet
from netaddr.contrib.address_audit import (
    CAPACITY,
    USAGE,
    Ledger,
    Normalization,
    NormalizationPolicy,
    PolicyRule,
    Record,
    to_ip_set,
)

DAY = datetime(2026, 11, 15)


def ts(hour, minute=0):
    return datetime(2026, 11, 15, hour, minute)


V1_RECORDED = datetime(2026, 11, 10, 9, 0)
V2_RECORDED = datetime(2026, 11, 12, 9, 0)

HOUR = 3600


def build_ledger():
    """The /28 narrative from the audit brief.

    Range 10.1.0.0/28 (.0-.15); first half .0-.7, second half .8-.15,
    last four .12-.15. v1 goes to finance at 10 Nov; v2 corrections land
    at 12 Nov.
    """
    ledger = Ledger()

    # --- v1: original declarations --------------------------------------
    ledger.add(Record(
        order_id='C1', kind=CAPACITY, sites=(),
        start=ts(8), end=ts(18),
        addresses='10.1.0.0/28', source='S-cap-v1',
        source_prefixes=('10.1.0.0/28',), recorded_at=V1_RECORDED,
    ))
    ledger.add(Record(
        order_id='U1', kind=USAGE, sites=('A',),
        start=ts(8), end=ts(18),
        addresses='10.1.0.0/28', source='S-use-v1',
        source_prefixes=('10.1.0.0/28',), recorded_at=V1_RECORDED,
    ))
    # Renewal from noon, first half only; overlaps U1 but must count once.
    ledger.add(Record(
        order_id='U2', kind=USAGE, sites=('A',),
        start=ts(12), end=ts(18),
        addresses='10.1.0.0/29', source='S-renew-v1',
        source_prefixes=('10.1.0.0/29',), recorded_at=V1_RECORDED,
    ))

    # --- v2: corrections -------------------------------------------------
    # Morning claim corrected to end at noon, superseding U1.
    ledger.add(Record(
        order_id='U1b', kind=USAGE, sites=('A',),
        start=ts(8), end=ts(12),
        addresses='10.1.0.0/28', source='S-use-v2',
        source_prefixes=('10.1.0.0/28',), recorded_at=V2_RECORDED,
        supersedes=('U1',),
    ))
    # Second half relocated from site A to site B at noon; this correction
    # order supersedes the original grant U1 while it is active.
    ledger.add(Record(
        order_id='U3', kind=USAGE, sites=('B',),
        start=ts(12), end=ts(18),
        addresses='10.1.0.8/29', source='S-relocate-v2',
        source_prefixes=('10.1.0.8/29',), recorded_at=V2_RECORDED,
        supersedes=('U1',),
    ))
    # Capacity cut of exactly four addresses, only that segment, from noon.
    ledger.add(Record(
        order_id='C2', kind=CAPACITY, sites=(),
        start=ts(12), end=ts(18),
        addresses='10.1.0.12/30', source='S-cap-v2',
        source_prefixes=('10.1.0.12/30',), recorded_at=V2_RECORDED,
        revoke=True,
    ))

    ledger.snapshot('v1', V1_RECORDED)
    ledger.snapshot('v2', V2_RECORDED)
    return ledger


def test_to_ip_set_coercions():
    assert to_ip_set('10.0.0.0/28').size == 16
    assert to_ip_set(['10.0.0.0/29', '10.0.0.8/30']).size == 12
    assert to_ip_set(IPSet(['10.0.0.0/28'])).size == 16


def test_half_open_segments_meet_without_gap_or_double_count():
    ledger = build_ledger()
    result = ledger.audit('v2', ts(8), ts(16), '10.1.0.0/28')
    boundaries = [segment.start for segment in result.segments]
    boundaries.append(result.segments[-1].end)
    assert boundaries == [ts(8), ts(12), ts(16)]
    assert sum(segment.seconds for segment in result.segments) == 8 * HOUR


def test_v1_counts_union_not_cidr_entries():
    ledger = build_ledger()
    result = ledger.audit('v1', ts(8), ts(16), '10.1.0.0/28')

    # 16 addresses for 8 hours, even though noon onwards has two orders.
    assert result.denominator_seconds == 16 * 8 * HOUR
    assert result.used_seconds == 16 * 8 * HOUR
    assert result.unauthorized_seconds == 0

    duplicates = result.duplicates
    assert len(duplicates) == 1
    piece = duplicates[0]
    assert piece.start == ts(12) and piece.end == ts(16)
    assert piece.addresses == IPSet(['10.1.0.0/29'])
    assert piece.order_ids == ('U1', 'U2')
    # The overlap is informational only: the numerator still counts it once.
    assert piece.address_seconds == 8 * 4 * HOUR


def test_v2_relocation_revocation_and_conflict():
    ledger = build_ledger()
    result = ledger.audit('v2', ts(8), ts(16), '10.1.0.0/28')

    morning, afternoon = result.segments

    # Morning: full /28 capacity and usage at site A.
    assert morning.capacity.size == 16
    assert morning.used.size == 16
    assert morning.unauthorized.size == 0

    # Afternoon: capacity loses exactly four addresses (.12-.15).
    assert afternoon.capacity.size == 12
    assert afternoon.capacity == IPSet(['10.1.0.0/30', '10.1.0.4/30',
                                        '10.1.0.8/30'])
    # Usage still covers all 16 distinct addresses across both sites.
    assert afternoon.used.size == 16
    assert afternoon.unauthorized == IPSet(['10.1.0.12/30'])

    assert result.denominator_seconds == (16 + 12) * 4 * HOUR
    assert result.used_seconds == 16 * 8 * HOUR
    assert result.unauthorized_seconds == 4 * 4 * HOUR
    assert result.authorized_seconds == 16 * 8 * HOUR - 4 * 4 * HOUR

    conflicts = result.conflicts
    assert len(conflicts) == 1
    conflict = conflicts[0]
    assert conflict.site == 'B'
    assert conflict.start == ts(12) and conflict.end == ts(16)
    assert conflict.addresses == IPSet(['10.1.0.12/30'])
    assert conflict.order_ids == ('U3',)
    assert conflict.sources == ('S-relocate-v2',)
    # No renewal double count in v2: U1 is suppressed by the corrections.
    assert result.duplicates == []


def test_snapshot_v1_stays_queryable_after_v2_corrections():
    ledger = build_ledger()
    v1 = ledger.audit('v1', ts(8), ts(16), '10.1.0.0/28')
    v2 = ledger.audit('v2', ts(8), ts(16), '10.1.0.0/28')

    assert v1.denominator_seconds == 16 * 8 * HOUR
    assert v1.unauthorized_seconds == 0
    assert v2.denominator_seconds == (16 + 12) * 4 * HOUR
    assert v2.unauthorized_seconds == 4 * 4 * HOUR


def test_diff_reports_per_segment_numerator_and_denominator():
    ledger = build_ledger()
    differences = ledger.diff('v1', 'v2', ts(8), ts(16), '10.1.0.0/28')
    assert len(differences) == 2

    morning, afternoon = differences
    assert morning.start == ts(8) and morning.end == ts(12)
    assert morning.denominator_delta == 0
    assert morning.used_delta == 0
    assert morning.unauthorized_delta == 0

    assert afternoon.start == ts(12) and afternoon.end == ts(16)
    assert afternoon.denominator_delta == -4 * 4 * HOUR
    assert afternoon.used_delta == 0
    assert afternoon.unauthorized_delta == 4 * 4 * HOUR
    assert afternoon.new_unauthorized_set == IPSet(['10.1.0.12/30'])


def test_narrow_scope_only_audits_that_range():
    ledger = build_ledger()
    result = ledger.audit('v2', ts(8), ts(16), '10.1.0.12/30')

    morning, afternoon = result.segments
    assert morning.capacity.size == 4
    assert morning.used.size == 4
    assert morning.unauthorized.size == 0
    # The four revoked addresses: no denominator, all usage conflicts.
    assert afternoon.capacity.size == 0
    assert afternoon.used.size == 4
    assert afternoon.unauthorized.size == 4
    assert result.denominator_seconds == 4 * 4 * HOUR
    assert result.unauthorized_seconds == 4 * 4 * HOUR


def test_mapped_ipv6_folds_onto_ipv4_under_canonical_policy():
    ledger = Ledger()
    ledger.add(Record(
        order_id='R1', kind=USAGE, sites=('A',),
        start=ts(8), end=ts(18),
        addresses='::ffff:10.5.0.0/120', source='S-v6',
        source_prefixes=('::ffff:10.5.0.0/120',),
        recorded_at=V1_RECORDED,
    ))
    ledger.add(Record(
        order_id='R2', kind=USAGE, sites=('A',),
        start=ts(8), end=ts(18),
        addresses='10.5.0.0/24', source='S-v4',
        source_prefixes=('10.5.0.0/24',),
        recorded_at=V1_RECORDED,
    ))
    ledger.snapshot('v1', V1_RECORDED)

    result = ledger.audit('v1', ts(8), ts(12), '10.5.0.0/24')
    segment = result.segments[0]
    # Two sources, one folded address space: counted once, not 512.
    assert segment.used.size == 256
    assert segment.used == IPSet(['10.5.0.0/24'])
    assert len(segment.duplicates) == 1
    assert segment.duplicates[0].order_ids == ('R1', 'R2')


def test_mapped_ipv6_kept_raw_under_raw_policy():
    ledger = Ledger(NormalizationPolicy.preserve())
    ledger.add(Record(
        order_id='R1', kind=USAGE, sites=('A',),
        start=ts(8), end=ts(18),
        addresses='::ffff:10.5.0.0/120', source='S-v6',
        source_prefixes=('::ffff:10.5.0.0/120',),
        recorded_at=V1_RECORDED,
    ))
    ledger.add(Record(
        order_id='R2', kind=USAGE, sites=('A',),
        start=ts(8), end=ts(18),
        addresses='10.5.0.0/24', source='S-v4',
        source_prefixes=('10.5.0.0/24',),
        recorded_at=V1_RECORDED,
    ))
    ledger.snapshot('v1', V1_RECORDED)

    result = ledger.audit('v1', ts(8), ts(12), '::/0')
    segment = result.segments[0]
    # Different families stay distinct: 256 IPv4 + 256 mapped IPv6.
    assert segment.used.size == 512
    assert not segment.duplicates


def test_sites_may_use_different_conventions():
    ledger = Ledger(NormalizationPolicy(
        site_a=Normalization.CANONICAL, site_b=Normalization.RAW,
    ))
    common_mapped = '::ffff:10.6.0.0/120'
    ledger.add(Record(
        order_id='RA', kind=USAGE, sites=('A',),
        start=ts(8), end=ts(18), addresses=common_mapped,
        source='S-a', source_prefixes=(common_mapped,),
        recorded_at=V1_RECORDED,
    ))
    ledger.add(Record(
        order_id='RB', kind=USAGE, sites=('B',),
        start=ts(8), end=ts(18), addresses=common_mapped,
        source='S-b', source_prefixes=(common_mapped,),
        recorded_at=V1_RECORDED,
    ))
    ledger.snapshot('v1', V1_RECORDED)

    result = ledger.audit('v1', ts(8), ts(12), '::/0')
    segment = result.segments[0]
    # A folds to 256 IPv4 addresses; B keeps the 256 raw IPv6 addresses.
    assert segment.used.size == 512
    assert IPSet(['10.6.0.0/24']) <= segment.used
    assert IPSet(['::ffff:10.6.0.0/120']) <= segment.used


def test_normalization_switch_changes_overlap_across_noon():
    # Default convention is canonical; v2 declares site A switches to RAW
    # at noon. One usage order spans the switch, another source reports the
    # canonical IPv4 range all day. Both versions rest on the same sources.
    ledger = Ledger()
    ledger.add(Record(
        order_id='R1', kind=USAGE, sites=('A',),
        start=ts(8), end=ts(16),
        addresses='::ffff:10.7.0.0/120', source='S-v6',
        source_prefixes=('::ffff:10.7.0.0/120',),
        recorded_at=V1_RECORDED,
    ))
    ledger.add(Record(
        order_id='R2', kind=USAGE, sites=('A',),
        start=ts(8), end=ts(16),
        addresses='10.7.0.0/24', source='S-v4',
        source_prefixes=('10.7.0.0/24',),
        recorded_at=V1_RECORDED,
    ))
    ledger.snapshot('v1', V1_RECORDED)

    ledger.add_policy(PolicyRule(
        site='A', effective_at=ts(12),
        normalization=Normalization.RAW,
        source='S-policy-v2', recorded_at=V2_RECORDED,
    ))
    ledger.snapshot('v2', V2_RECORDED)

    v1 = ledger.audit('v1', ts(8), ts(16), '::/0')
    v2 = ledger.audit('v2', ts(8), ts(16), '::/0')

    # v1 knows no policy rule, so the state is constant over the window and
    # folding makes both sources describe one 256-address space.
    assert len(v1.segments) == 1
    assert v1.segments[0].used.size == 256
    assert v1.segments[0].duplicates[0].addresses == IPSet(
        ['10.7.0.0/24']
    )

    # v2: the noon rule splits the timeline; folded before noon (256), raw
    # after noon (256 + 256 = 512 distinct addresses).
    morning, afternoon = v2.segments
    assert morning.start == ts(8) and afternoon.start == ts(12)
    assert morning.used.size == 256
    assert afternoon.used.size == 512
    assert morning.duplicates[0].addresses == IPSet(['10.7.0.0/24'])
    assert not afternoon.duplicates

    # The same source documents still back both versions.
    receipts = ledger.trace('v2', '10.7.0.1', ts(9))
    assert {receipt.source for receipt in receipts} == {'S-v6', 'S-v4'}
    assert any(
        receipt.source_prefixes == ('::ffff:10.7.0.0/120',)
        and receipt.active
        for receipt in receipts
    )


def test_trace_receipt_from_either_version_with_source_prefixes():
    ledger = build_ledger()

    v1_receipts = ledger.trace('v1', '10.1.0.13', ts(13))
    v1_ids = {receipt.order_id for receipt in v1_receipts}
    assert v1_ids == {'C1', 'U1'}  # U2 only covers the first half
    assert all(receipt.active for receipt in v1_receipts)

    v2_receipts = ledger.trace('v2', '10.1.0.13', ts(13))
    v2_ids = {receipt.order_id for receipt in v2_receipts}
    assert v2_ids == {'C1', 'C2', 'U1', 'U3'}
    by_order = {receipt.order_id: receipt for receipt in v2_receipts}
    assert by_order['U1'].active is False
    assert by_order['U1'].superseded_by == ('U3',)
    assert by_order['U3'].active is True
    assert by_order['U3'].sites == ('B',)
    assert by_order['C2'].source_prefixes == ('10.1.0.12/30',)

    # Either notation resolves to the same raw source declarations.
    mapped_receipts = ledger.trace(
        'v1', '::ffff:10.1.0.13', ts(13)
    )
    assert {receipt.order_id for receipt in mapped_receipts} == v1_ids


def test_scoped_ipv6_audit_does_not_walk_the_prefix():
    # A native IPv6 /64 is far too large to iterate; set operations must
    # keep the audit tractable and a one-prefix correction stays scoped.
    ledger = Ledger()
    ledger.add(Record(
        order_id='V6-CAP', kind=CAPACITY, sites=(),
        start=ts(8), end=ts(18),
        addresses='2001:db8:1::/64', source='S-v6-cap',
        source_prefixes=('2001:db8:1::/64',),
        recorded_at=V1_RECORDED,
    ))
    ledger.add(Record(
        order_id='V6-USE', kind=USAGE, sites=('A',),
        start=ts(8), end=ts(18),
        addresses='2001:db8:1::/64', source='S-v6-use',
        source_prefixes=('2001:db8:1::/64',),
        recorded_at=V1_RECORDED,
    ))
    ledger.add(Record(
        order_id='V6-FIX', kind=USAGE, sites=('B',),
        start=ts(12), end=ts(18),
        addresses='2001:db8:1::/120', source='S-v6-fix',
        source_prefixes=('2001:db8:1::/120',),
        recorded_at=V2_RECORDED,
    ))
    ledger.snapshot('v2', V2_RECORDED)

    result = ledger.audit(
        'v2', ts(8), ts(16), '2001:db8:1::/120'
    )
    morning, afternoon = result.segments
    assert morning.used.size == 256
    # The /120 relocation to site B overlaps site A's /64 claim, but the
    # distinct address count stays 256: cross-site overlaps fold once and
    # are not same-site renewals.
    assert afternoon.used.size == 256
    assert not afternoon.duplicates
    assert result.denominator_seconds == 256 * 8 * HOUR
    assert result.unauthorized_seconds == 0

    # A same-site correction prefix on the same /120 is reported as a
    # duplicate while still counting once.
    ledger.add(Record(
        order_id='V6-FIX-A', kind=USAGE, sites=('A',),
        start=ts(12), end=ts(18),
        addresses='2001:db8:1::/120', source='S-v6-fix-a',
        source_prefixes=('2001:db8:1::/120',),
        recorded_at=V2_RECORDED,
    ))
    ledger.snapshot('v3', V2_RECORDED)
    fixed = ledger.audit(
        'v3', ts(12), ts(16), '2001:db8:1::/120'
    )
    fixed_afternoon = fixed.segments[0]
    assert fixed_afternoon.used.size == 256
    assert fixed_afternoon.duplicates[0].addresses == IPSet(
        ['2001:db8:1::/120']
    )
    assert fixed_afternoon.duplicates[0].order_ids == (
        'V6-FIX-A', 'V6-USE'
    )


def test_siteless_records_follow_default_policy():
    # Capacity declarations carry no site; the ledger-wide default policy
    # must still fold mapped IPv6 so it can authorize canonical v4 usage.
    ledger = Ledger()
    ledger.add(Record(
        order_id='CAP', kind=CAPACITY, sites=(),
        start=ts(8), end=ts(18),
        addresses='::ffff:10.8.0.0/120', source='S-cap',
        source_prefixes=('::ffff:10.8.0.0/120',),
        recorded_at=V1_RECORDED,
    ))
    ledger.add(Record(
        order_id='USE', kind=USAGE, sites=('A',),
        start=ts(8), end=ts(18),
        addresses='10.8.0.0/24', source='S-use',
        source_prefixes=('10.8.0.0/24',),
        recorded_at=V1_RECORDED,
    ))
    ledger.snapshot('v1', V1_RECORDED)

    result = ledger.audit('v1', ts(8), ts(12), '10.8.0.0/24')
    segment = result.segments[0]
    assert segment.capacity.size == 256
    assert segment.unauthorized.size == 0

    raw_ledger = Ledger(NormalizationPolicy.preserve())
    raw_ledger.add(Record(
        order_id='CAP', kind=CAPACITY, sites=(),
        start=ts(8), end=ts(18),
        addresses='::ffff:10.8.0.0/120', source='S-cap',
        source_prefixes=('::ffff:10.8.0.0/120',),
        recorded_at=V1_RECORDED,
    ))
    raw_ledger.add(Record(
        order_id='USE', kind=USAGE, sites=('A',),
        start=ts(8), end=ts(18),
        addresses='10.8.0.0/24', source='S-use',
        source_prefixes=('10.8.0.0/24',),
        recorded_at=V1_RECORDED,
    ))
    raw_ledger.snapshot('v1', V1_RECORDED)
    raw_result = raw_ledger.audit('v1', ts(8), ts(12), '::/0')
    raw_segment = raw_result.segments[0]
    # RAW convention: the mapped capacity cannot cover native v4 usage.
    assert raw_segment.capacity.size == 256
    assert raw_segment.unauthorized.size == 256


def test_scoped_policy_rule_falls_back_for_the_rest():
    # A scoped RAW rule governs only the addresses inside its scope; the
    # rest keeps the earlier (default canonical) convention.
    ledger = Ledger()
    ledger.add(Record(
        order_id='R1', kind=USAGE, sites=('A',),
        start=ts(8), end=ts(16),
        addresses='::ffff:10.9.0.0/120', source='S-v6',
        source_prefixes=('::ffff:10.9.0.0/120',),
        recorded_at=V1_RECORDED,
    ))
    ledger.add_policy(PolicyRule(
        site='A', effective_at=ts(12),
        normalization=Normalization.RAW,
        scope='10.9.0.128/25',
        source='S-policy-v2', recorded_at=V2_RECORDED,
    ))
    ledger.snapshot('v2', V2_RECORDED)

    result = ledger.audit('v2', ts(8), ts(16), '::/0')
    morning, afternoon = result.segments
    assert morning.used == IPSet(['10.9.0.0/24'])
    # Lower half stays folded; upper half returns to raw mapped IPv6.
    assert IPSet(['10.9.0.0/25']) <= afternoon.used
    assert IPSet(['::ffff:10.9.0.128/121']) <= afternoon.used
    assert afternoon.used.size == 256


def test_scoped_rule_falls_back_to_older_rule_not_default():
    # Default convention is RAW; an earlier unscoped CANONICAL rule is in
    # force, then a scoped RAW rule arrives. Outside the new scope the
    # older CANONICAL rule (not the RAW default) must apply.
    ledger = Ledger(NormalizationPolicy.preserve())
    ledger.add_policy(PolicyRule(
        site='A', effective_at=ts(8),
        normalization=Normalization.CANONICAL,
        source='S-policy-v1', recorded_at=V1_RECORDED,
    ))
    ledger.add_policy(PolicyRule(
        site='A', effective_at=ts(12),
        normalization=Normalization.RAW,
        scope='10.9.0.128/25',
        source='S-policy-v2', recorded_at=V2_RECORDED,
    ))
    ledger.add(Record(
        order_id='R1', kind=USAGE, sites=('A',),
        start=ts(8), end=ts(16),
        addresses='::ffff:10.9.0.0/120', source='S-v6',
        source_prefixes=('::ffff:10.9.0.0/120',),
        recorded_at=V1_RECORDED,
    ))
    ledger.snapshot('v2', V2_RECORDED)

    result = ledger.audit('v2', ts(8), ts(16), '::/0')
    morning, afternoon = result.segments
    assert morning.used == IPSet(['10.9.0.0/24'])
    assert IPSet(['10.9.0.0/25']) <= afternoon.used
    assert IPSet(['::ffff:10.9.0.128/121']) <= afternoon.used
    assert afternoon.used.size == 256


def test_records_reject_bad_intervals_and_kinds():
    with pytest.raises(ValueError):
        Record(
            order_id='X', kind=USAGE, sites=('A',),
            start=ts(12), end=ts(12),
            addresses='10.0.0.0/28', source='S',
            recorded_at=V1_RECORDED,
        )
    with pytest.raises(ValueError):
        Record(
            order_id='X', kind='bogus', sites=('A',),
            start=ts(8), end=ts(12),
            addresses='10.0.0.0/28', source='S',
            recorded_at=V1_RECORDED,
        )


def test_unknown_snapshot_requires_as_of():
    ledger = Ledger()
    with pytest.raises(KeyError):
        ledger.audit('nope', ts(8), ts(12), '10.0.0.0/28')

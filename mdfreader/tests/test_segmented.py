"""Acceptance tests for break-preserving segmented reports (MDF4 retest flows)."""
import csv

import numpy as np
import pytest

import mdfreader
from mdfreader.segmented import (
    HOLD,
    LINEAR,
    Amendment,
    AmendmentError,
    InMemorySegmentSource,
    REASON_INVALID_AT_TARGET,
    REASON_INVALID_NEXT,
    REASON_INVALID_PREVIOUS,
    SegmentSamples,
    SegmentedReport,
    combine_tables,
    table_to_csv,
)


def make_samples(channel, segment, times, values, valid=None, order=None):
    n = len(times)
    if valid is None:
        valid = [True] * n
    if order is None:
        order = list(range(n))
    return SegmentSamples(
        channel=channel,
        segment=segment,
        times=np.asarray(times, dtype=float),
        values=np.asarray(values, dtype=float),
        valid=np.asarray(valid, dtype=bool),
        order=np.asarray(order, dtype=np.int64),
        signature='',
    )


def build_fixture():
    """Segment 1: pressure 10, invalid, 30; switch on, on, off.

    Segment 2 (after a device restart) restarts at count/time 0.  There are two
    pressure records at t=0: the first is 40, the later same-batch record is
    invalid.  A later valid record reports 60 at t=2.
    """
    samples = [
        make_samples('Pressure', 1, [0, 1, 2], [10, 999, 30],
                     valid=[True, False, True]),
        make_samples('Switch', 1, [0, 1, 2], [1, 1, 0]),
        make_samples('Pressure', 2, [0, 0, 2], [40, 9999, 60],
                     valid=[True, False, True], order=[0, 1, 2]),
        make_samples('Switch', 2, [0, 1, 2], [1, 0, 0]),
    ]
    source = InMemorySegmentSource(samples)
    return SegmentedReport(source, modes={'Pressure': LINEAR, 'Switch': HOLD})


def test_example_sampling_pressure_missing_switch_holds():
    report = build_fixture()
    row = report.table([(1, 0.5)])[0]
    assert row.segment == 1 and row.time == 0.5
    assert row['Pressure'] is None
    assert row.reasons['Pressure'] == REASON_INVALID_NEXT
    assert row['Switch'] == 1


def test_pressure_exact_invalid_and_switch_exact():
    report = build_fixture()
    missing = report.cell('Pressure', 1, 1.0)
    assert missing.reason == REASON_INVALID_AT_TARGET
    assert missing.blockers[0].order == 1
    assert report.cell('Switch', 1, 1.0).value == 1


def test_later_duplicate_invalid_blocks_earlier_same_time_value():
    """The invalid later record at seg2 t=0 must not resurrect the 40."""
    report = build_fixture()
    cell = report.cell('Pressure', 2, 1.0)
    assert cell.available is False
    assert cell.reason == REASON_INVALID_PREVIOUS
    assert cell.blockers[0].segment == 2
    assert cell.blockers[0].order == 1


def test_never_cross_restart_boundary():
    report = build_fixture()
    # t=1 in segment 2 cannot interpolate from segment 1's 10 at t=0.
    cell = report.cell('Pressure', 2, 1.0)
    assert cell.sources == ()
    assert all(ref.segment == 2 for ref in cell.blockers)


def test_switch_channel_invalidity_is_independent():
    report = build_fixture()
    # Pressure at seg1 t=0.5 is missing because of *its* own invalid next
    # sample, while switch still holds its last valid state.
    assert report.cell('Pressure', 1, 0.5).reason == REASON_INVALID_NEXT
    assert report.cell('Switch', 1, 0.5).available is True


def test_amendment_restores_later_duplicate_and_seam_value():
    report = build_fixture()
    original = report.table([(2, 1.0)])
    report.publish(original, label='original')
    batch = report.amend([
        Amendment('Pressure', 2, 1, time=0.0, valid=True, value=40),
    ], note='retest order 1')
    assert batch.version == 1
    assert batch.results[0].changed is True
    corrected = report.table([(2, 1.0)])
    report.publish(corrected, label='amended-1')
    assert corrected[0]['Pressure'] == pytest.approx(50.0)
    assert corrected[0].cells['Pressure'].sources[0].segment == 2
    assert corrected[0].cells['Pressure'].sources[1].segment == 2


def test_second_amendment_invalidates_upper_endpoint():
    report = build_fixture()
    report.amend([Amendment('Pressure', 2, 1, time=0.0, valid=True, value=40)])
    assert report.cell('Pressure', 2, 1.0).value == pytest.approx(50.0)
    report.amend([Amendment('Pressure', 2, 2, time=2.0, valid=False)],
                 note='retest order 2')
    cell = report.cell('Pressure', 2, 1.0)
    assert cell.available is False
    assert cell.reason == REASON_INVALID_NEXT
    assert cell.blockers[0].order == 2


def test_amendments_do_not_touch_pressure_or_switch_in_segment_one():
    report = build_fixture()
    first = report.table([(1, 0.5), (1, 0)], blocks=1)
    report.amend([Amendment('Pressure', 2, 1, time=0.0, valid=True, value=40)])
    second = report.table([(1, 0.5), (1, 0)], blocks=1)
    assert first.equals_data(second)
    assert report.lookup(1, 0, 'Pressure') == 10.0
    assert report.lookup(1, 0.5, 'Switch') == 1.0


def test_block_partition_with_seam_borrowing_both_directions():
    """Seam where pressure borrows next block's endpoint and switch borrows
    the previous block's segment state."""
    report = build_fixture()
    report.amend([Amendment('Pressure', 2, 1, time=0.0, valid=True, value=40)])
    report.amend([Amendment('Pressure', 2, 2, time=2.0, valid=True, value=60)])
    targets = [(2, 1.0), (2, 1.5), (2, 2.0)]
    single = report.table(targets)
    blocks = report.blocks(targets, sizes=[1, 2])
    assert len(blocks) == 2
    merged = combine_tables(blocks)
    assert merged.equals_data(single)
    # Pressure at t=1.5 borrows the endpoint at t=2 from block 2 while the
    # switch at t=1.5 still holds the t=1 state from block 1.
    assert single[1]['Pressure'] == pytest.approx(55.0)
    assert single[1]['Switch'] == 0.0
    assert single[1].cells['Pressure'].sources[1].time == 2.0


def test_block_seam_uses_next_block_endpoint_for_interpolation():
    report = build_fixture()
    report.amend([Amendment('Pressure', 2, 1, time=0.0, valid=True, value=40)])
    targets = [(2, 1.0), (2, 1.5)]
    single = report.table(targets)
    # Split immediately after t=1: interpolation of t=1.5 needs the next
    # block's endpoint at t=2 only if that target is in block 2.
    blocks = [report.table([(2, 1.0)], blocks=0),
              report.table([(2, 1.5), (2, 2.0)], blocks=1)]
    assert combine_tables(blocks).equals_data(
        report.table([(2, 1.0), (2, 1.5), (2, 2.0)]))


def test_parallel_blocks_share_cache_and_match_single_export():
    from concurrent.futures import ThreadPoolExecutor

    report = build_fixture()
    report.amend([Amendment('Pressure', 2, 1, time=0.0, valid=True, value=40)])
    targets = [(1, 0.5), (2, 1.0), (2, 1.5), (2, 2.0)]
    # First read the four segments once (the amendment itself read seg2).
    report.table(targets)
    before = report.source_reads()['total']
    single = report.table(targets)
    with ThreadPoolExecutor(max_workers=2) as executor:
        blocks = report.blocks(targets, sizes=[1, 2, 1], executor=executor)
    merged = combine_tables(blocks)
    assert merged.equals_data(single)
    assert len({block[0].block for block in blocks}) == 3
    # Each channel/segment was read exactly once for the first table, and the
    # parallel blocks were served entirely from that signed sample cache.
    stats = report.source_reads()
    assert stats['total'] == 4
    assert max(stats['by_key'].values()) == 1
    assert stats['total'] == before


def test_source_reads_are_not_repeated_and_unaffected_segments_not_reread():
    report = build_fixture()
    report.table([(1, 0.5), (2, 1.0)])
    baseline = report.source_reads()
    assert baseline['total'] == len(report.cached_segments())
    assert set(baseline['by_key']) == {
        ('Pressure', 1), ('Switch', 1), ('Pressure', 2), ('Switch', 2)}
    before = baseline['total']
    report.amend([Amendment('Pressure', 2, 1, time=0.0, valid=True, value=40)])
    report.table([(1, 0.5), (2, 1.0)])
    after = report.source_reads()
    # The amendment creates an in-memory signed version; no new source read.
    assert after['total'] == before
    assert after['by_key'][('Pressure', 1)] == baseline['by_key'][('Pressure', 1)]
    assert after['by_key'][('Switch', 1)] == baseline['by_key'][('Switch', 1)]
    assert after['by_key'][('Switch', 2)] == baseline['by_key'][('Switch', 2)]


def test_unaffected_source_segment_is_not_reread_after_external_invalidation():
    report = build_fixture()
    report.table([(1, 0.5), (2, 1.0)])
    baseline = report.source_reads()
    report.invalidate('Pressure', 2)
    report.table([(1, 0.5), (2, 1.0)])
    stats = report.source_reads()
    assert stats['by_key'][('Pressure', 2)] == baseline['by_key'][('Pressure', 2)] + 1
    for key in [('Pressure', 1), ('Switch', 1), ('Switch', 2)]:
        assert stats['by_key'][key] == baseline['by_key'][key]


def test_csv_includes_segment_time_value_source_and_reason(tmp_path):
    report = build_fixture()
    out = tmp_path / 'report.csv'
    table = report.table([(1, 0.5), (2, 1.0)])
    table_to_csv(table, str(out))
    with open(out, encoding='utf8') as handle:
        rows = list(csv.DictReader(handle))
    assert rows[0]['segment'] == '1'
    assert rows[0]['Pressure'] == ''
    assert rows[0]['Pressure_reason'] == REASON_INVALID_NEXT
    assert rows[0]['Switch'] == '1.0'
    assert rows[0]['Switch_source'].startswith('s=1,o=0,t=0')
    assert rows[1]['Pressure_reason'] == REASON_INVALID_PREVIOUS


def test_mdf_view_does_not_modify_input_and_resample_group_unchanged():
    m = mdfreader.Mdf()
    master = np.array([0, 1, 2, 0, 1, 2], dtype=float)
    m.add_channel('Time', master, 'Time', master_type=1, unit='s')
    m.add_channel('Segment', np.array([1, 1, 1, 2, 2, 2]), 'Time')
    pressure = np.ma.array([10, 999, 30, 40, 9999, 60],
                           mask=[False, True, False, False, True, False])
    m.add_channel('Pressure', pressure, 'Time', unit='bar')
    m.add_channel('Switch', np.array([1, 1, 0, 1, 0, 0]), 'Time')

    original_pressure = np.asarray(m.get_channel_data('Pressure'))
    report = m.segmented_view(
        channels=['Pressure', 'Switch'],
        modes={'Pressure': LINEAR, 'Switch': HOLD})
    row = report.table([(1, 0.5), (2, 1.0)])[1]
    assert row['Pressure'] is None  # later duplicate at t=0 invalid
    assert np.array_equal(np.asarray(m.get_channel_data('Pressure')), original_pressure)
    assert m.get_channel_master('Pressure') == 'Time'

    # Existing plain resampling API still behaves as before.
    m.resample(sampling=1.0)
    assert 'Pressure' in m and 'Switch' in m


def test_amendment_wrong_segment_or_order_is_rejected():
    report = build_fixture()
    with pytest.raises(AmendmentError):
        report.amend([Amendment('Pressure', 3, 0, time=0, valid=True, value=99)])
    with pytest.raises(AmendmentError):
        report.amend([Amendment('Pressure', 2, 99, time=0, valid=True, value=99)])


def test_value_only_amendment_keeps_validity_and_vice_versa():
    report = build_fixture()
    report.amend([Amendment('Pressure', 2, 2, value=70)])
    assert report.lookup(2, 2, 'Pressure') == 70.0
    assert report.lookup(1, 0, 'Pressure') == 10.0


def test_unknown_target_segment_returns_reason_not_error():
    report = build_fixture()
    row = report.table([(9, 0.5)])[0]
    assert row['Pressure'] is None
    assert row.reasons['Pressure'] == 'no_segment_samples'
    assert row.reasons['Switch'] == 'no_segment_samples'


def test_target_forms_accept_single_pair_and_segment_plus_times():
    report = build_fixture()
    assert len(report.table((1, 0.5))) == 1
    table = report.table([0.0, 1.0], segment=1)
    assert [row.time for row in table] == [0.0, 1.0]
    assert all(row.segment == 1 for row in table)


def test_global_original_order_can_be_amended():
    """Orders from the source array (not renumbered per segment) are accepted."""
    samples = [
        _version('Pressure', 1, [0], [10], [True], order=[0], index=[0]),
        _version('Pressure', 2, [0, 0, 2], [40, 999, 60], [True, False, True],
                 order=[0, 1, 2], index=[1, 2, 3]),
    ]
    report = SegmentedReport(InMemorySegmentSource(samples),
                             modes={'Pressure': LINEAR})
    report.amend([Amendment('Pressure', 2, 2, time=0, valid=True, value=40)],
                 ordering='global')
    assert report.lookup(2, 1, 'Pressure') == pytest.approx(50.0)


def _version(channel, segment, times, values, valid, order=None, index=None):
    if order is None:
        order = list(range(len(times)))
    if index is None:
        index = list(range(len(times)))
    return SegmentSamples(
        channel=channel,
        segment=segment,
        times=np.asarray(times, dtype=float),
        values=np.asarray(values, dtype=float),
        valid=np.asarray(valid, dtype=bool),
        order=np.asarray(order, dtype=np.int64),
        index=np.asarray(index, dtype=np.int64),
        signature='',
    )

"""Real-world shape tests: written MDF4 invalidation bits, validity channels,
retest-order CSV import and publication audit."""
import csv

import numpy as np
import pytest

import mdfreader
from mdfreader.segmented import (
    HOLD,
    LINEAR,
    Amendment,
    InMemorySegmentSource,
    SegmentedReport,
    amendments_from_csv,
)

pytest.importorskip('numpy')


def _write_reset_mdf(tmp_path, pressure_mask, pressure_values=None):
    m = mdfreader.Mdf()
    master = np.array([0, 1, 2, 0, 0, 2], dtype=float)
    m.add_channel('Time', master, 'Time', master_type=1, unit='s')
    m.add_channel('Segment', np.array([1, 1, 1, 2, 2, 2]), 'Time')
    values = [10, 999, 30, 40, 9999, 60] if pressure_values is None \
        else pressure_values
    m.add_channel('Pressure', np.ma.array(
        values, dtype=float, mask=pressure_mask), 'Time', unit='bar')
    m.add_channel('Switch', np.array([1, 1, 0, 1, 1, 0]), 'Time')
    path = tmp_path / 'reset.mf4'
    m.write4(str(path), column_oriented=False, compression=False)
    return m, path


def test_written_mdf4_keeps_invalidation_and_segment_on_view(tmp_path):
    mask = [False, True, False, False, True, False]
    m, path = _write_reset_mdf(tmp_path, mask)
    read = mdfreader.Mdf(str(path))
    pressure = read.get_channel_data('Pressure')
    assert isinstance(pressure, np.ma.MaskedArray)
    np.testing.assert_array_equal(np.ma.getmaskarray(pressure), mask)

    # A fresh reader opened from disk after the view still sees the original
    # invalidation bits (the view does not mutate or rewrite the input).
    report = read.segmented_view(
        channels=['Pressure', 'Switch'], segment_channel='Segment',
        modes={'Pressure': LINEAR, 'Switch': HOLD})
    rows = report.table([(1, 0.5), (2, 0.0), (2, 1.0), (2, 2.0)])
    assert rows[0]['Pressure'] is None  # invalid next point at t=1
    assert rows[0]['Switch'] == 1
    assert rows[1]['Pressure'] is None  # later duplicate at t=0 is invalid
    assert rows[1]['Switch'] == 1
    assert rows[2]['Pressure'] is None  # blocked by the invalid duplicate
    assert rows[1].cells['Pressure'].blockers[0].segment == 2
    assert rows[1].cells['Pressure'].blockers[0].order == 1
    assert rows[3]['Pressure'] == 60
    np.testing.assert_array_equal(
        np.ma.getmaskarray(read.get_channel_data('Pressure')), mask)
    reread = mdfreader.Mdf(str(path))
    np.testing.assert_array_equal(
        np.ma.getmaskarray(reread.get_channel_data('Pressure')), mask)


def test_written_mdf4_with_explicit_validity_channel(tmp_path):
    m = mdfreader.Mdf()
    master = np.array([0, 1, 2, 0, 1, 2], dtype=float)
    m.add_channel('Time', master, 'Time', master_type=1, unit='s')
    m.add_channel('Segment', np.array([1, 1, 1, 2, 2, 2]), 'Time')
    m.add_channel('Pressure', np.array([10, 20, 30, 40, 50, 60], dtype=float),
                  'Time', unit='bar')
    m.add_channel('Switch', np.array([1, 1, 0, 1, 0, 0], dtype=np.int8), 'Time')
    m.add_channel('PressureValid', np.array([1, 0, 1, 1, 0, 1], dtype=np.uint8),
                  'Time')
    path = tmp_path / 'valid.mf4'
    m.write4(str(path), column_oriented=False, compression=False)
    read = mdfreader.Mdf(str(path))
    report = read.segmented_view(
        channels=['Pressure', 'Switch'], segment_channel='Segment',
        validity_channels={'Pressure': 'PressureValid'},
        modes={'Pressure': LINEAR, 'Switch': HOLD})
    # t=1 in segment 2 must remain missing: the flag marks it invalid even
    # though the raw value 50 looks finite.
    row = report.table([(2, 1.0), (2, 1.5)])[0]
    assert row['Pressure'] is None
    assert row.reasons['Pressure'] == 'invalid_at_target'
    assert row.cells['Pressure'].blockers[0].time == 1.0
    assert row['Switch'] == 0


def test_explicit_validity_channel_overrides_mask(tmp_path):
    m = mdfreader.Mdf()
    m.add_channel('Time', np.array([0, 1, 2], dtype=float), 'Time', master_type=1)
    m.add_channel('Segment', np.array([1, 1, 1]), 'Time')
    m.add_channel('Pressure', np.array([10, 20, 30], dtype=float), 'Time')
    m.add_channel('Switch', np.array([1, 1, 0]), 'Time')
    m.add_channel('PressureValid', np.array([1, 0, 1], dtype=np.uint8), 'Time')
    m.add_channel('SwitchInvalid', np.array([0, 0, 1], dtype=np.uint8), 'Time')

    report = m.segmented_view(
        channels=['Pressure', 'Switch'], segment_channel='Segment',
        validity_channels={'Pressure': 'PressureValid',
                           'Switch': 'SwitchInvalid'},
        modes={'Pressure': LINEAR, 'Switch': HOLD})
    row = report.table([(1, 0.5), (1, 1.0), (1, 2.0)])
    assert row[0]['Pressure'] is None
    assert row[0].reasons['Pressure'] == 'invalid_next_sample'
    # The switch's explicit invalid flag is per-sample and independent: at
    # t=0/1 it is valid, so hold continues; at t=2 it is invalid.
    assert row[0]['Switch'] == 1
    assert row[1]['Switch'] == 1
    assert row[2]['Switch'] is None
    assert row[2].reasons['Switch'] == 'invalid_at_target'


def test_retest_csv_import_matches_programmatic_amendment(tmp_path):
    order_path = tmp_path / 'order1.csv'
    with open(order_path, 'w', encoding='utf8', newline='') as handle:
        writer = csv.DictWriter(handle, fieldnames=[
            'ticket', 'channel', 'segment', 'order', 'time', 'valid', 'value'])
        writer.writeheader()
        writer.writerow({'ticket': 'R1', 'channel': 'Pressure', 'segment': 2,
                         'order': 1, 'time': 0, 'valid': 'true', 'value': 40})
    amendments = amendments_from_csv(str(order_path))
    assert amendments[0].channel == 'Pressure'
    assert amendments[0].segment == 2
    assert amendments[0].order == 1
    assert amendments[0].valid is True

    samples = [
        _version('Pressure', 2, [0, 0, 2], [40, 999, 60], [True, False, True]),
        _version('Switch', 2, [0, 1, 2], [1, 0, 0], [True, True, True]),
    ]
    report = SegmentedReport(InMemorySegmentSource(samples),
                             modes={'Pressure': LINEAR, 'Switch': HOLD})
    assert report.lookup(2, 1, 'Pressure') is None
    batch = report.amend(amendments, note='retest order R1')
    assert batch.results[0].changed
    assert report.lookup(2, 1, 'Pressure') == pytest.approx(50.0)


def _version(channel, segment, times, values, valid):
    from mdfreader.segmented import SegmentSamples
    n = len(times)
    return SegmentSamples(channel, segment, np.asarray(times, dtype=float),
                          np.asarray(values, dtype=float),
                          np.asarray(valid, dtype=bool),
                          np.arange(n, dtype=np.int64))


def test_publication_audit_keeps_original_and_corrected_versions():
    samples = [
        _version('Pressure', 2, [0, 0, 2], [40, 999, 60], [True, False, True]),
    ]
    report = SegmentedReport(InMemorySegmentSource(samples),
                             modes={'Pressure': LINEAR})
    original = report.table([(2, 1.0)])
    report.publish(original, 'original')
    report.amend([Amendment('Pressure', 2, 1, time=0, valid=True, value=40)])
    corrected = report.table([(2, 1.0)])
    report.publish(corrected, 'after retest 1')
    report.amend([Amendment('Pressure', 2, 2, time=2, valid=False)])
    final = report.table([(2, 1.0)])
    report.publish(final, 'after retest 2')

    published = report.published
    assert [entry['label'] for entry in published] == [
        'original', 'after retest 1', 'after retest 2']
    assert published[0]['version'] == 0
    assert published[1]['version'] == 1
    assert published[2]['version'] == 2
    assert published[0]['table'][0]['Pressure'] is None
    assert published[1]['table'][0]['Pressure'] == pytest.approx(50.0)
    assert published[2]['table'][0]['Pressure'] is None

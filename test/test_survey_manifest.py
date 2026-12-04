"""Tests for the approved survey manifest used with re-surveyed reels."""
from pytest import raises

from segpy.survey_manifest import (FORWARD, REVERSE, LineManifest,
                                   SurveyManifest, GridTraceEntry,
                                   GridWindow, MissedCell)


D = 1000
BPS = 2


def make_manifest(sample_counts_line_10=((2, 1), (1, 1)),
                  sample_counts_line_11=((3, 1), (1, 1), (1, 1)),
                  base_offset=D):
    line_10 = LineManifest(inline=10,
                           crossline_min=20,
                           crossline_max=22,
                           direction=FORWARD,
                           missed_ranges=((21, 21),),
                           sample_counts=sample_counts_line_10)
    line_11 = LineManifest(inline=11,
                           crossline_min=20,
                           crossline_max=22,
                           direction=REVERSE,
                           sample_counts=sample_counts_line_11)
    return SurveyManifest((line_10, line_11),
                          bytes_per_sample=BPS,
                          base_offset=base_offset)


class TestLineManifest:

    def test_forward_sweep_skips_missed_cells(self):
        line = LineManifest(10, 20, 22, FORWARD, missed_ranges=((21, 21),),
                            sample_counts=((2, 1), (1, 1)))
        assert line.is_acquired(20)
        assert line.is_missed(21)
        assert line.is_acquired(22)
        assert len(line) == 2
        assert [line.cell_at_ordinal(i) for i in range(len(line))] == [20, 22]
        assert line.trace_ordinal(20) == 0
        assert line.trace_ordinal(22) == 1

    def test_reverse_sweep_orders_cells_descending(self):
        line = LineManifest(11, 20, 22, REVERSE,
                            sample_counts=((3, 1), (1, 1), (1, 1)))
        assert [line.cell_at_ordinal(i) for i in range(len(line))] == [22, 21, 20]
        assert line.trace_ordinal(22) == 0
        assert line.trace_ordinal(21) == 1
        assert line.trace_ordinal(20) == 2

    def test_missed_cell_has_no_ordinal(self):
        line = LineManifest(10, 20, 22, FORWARD, missed_ranges=((21, 21),),
                            sample_counts=((2, 1), (1, 1)))
        with raises(KeyError):
            line.trace_ordinal(21)

    def test_sample_counts_are_segmented(self):
        line = LineManifest(11, 20, 22, REVERSE,
                            sample_counts=((3, 1), (1, 1), (1, 1)))
        assert line.sample_count_at_ordinal(0) == 3
        assert line.sample_count_at_ordinal(1) == 1
        assert line.sample_count_at_ordinal(2) == 1
        assert line.samples_before_ordinal(0) == 0
        assert line.samples_before_ordinal(1) == 3
        assert line.samples_before_ordinal(2) == 4
        assert line.samples_before_ordinal(3) == 5

    def test_repeated_sample_count_range(self):
        line = LineManifest(0, 0, 4, FORWARD,
                            sample_counts=((7, 3), (2, 2)))
        assert [line.sample_count_at_ordinal(i) for i in range(5)] == [7, 7, 7, 2, 2]
        assert line.samples_before_ordinal(3) == 21
        assert line.samples_before_ordinal(5) == 25

    def test_window_reports_missed_and_kept_cells(self):
        line = LineManifest(10, 20, 22, FORWARD, missed_ranges=((21, 21),),
                            sample_counts=((2, 1), (1, 1)))
        acquired, missed = line.window_ordinals(21, 22)
        assert acquired == ((22, 1),)
        assert missed == (21,)

    def test_invalid_direction(self):
        with raises(ValueError):
            LineManifest(10, 20, 22, 'sideways')

    def test_missed_range_outside_window(self):
        with raises(ValueError):
            LineManifest(10, 20, 22, FORWARD, missed_ranges=((23, 24),))

    def test_overlapping_missed_ranges(self):
        with raises(ValueError):
            LineManifest(10, 20, 25, FORWARD,
                         missed_ranges=((21, 22), (22, 23)))

    def test_sample_count_total_mismatch(self):
        with raises(ValueError):
            LineManifest(10, 20, 22, FORWARD,
                         missed_ranges=((21, 21),),
                         sample_counts=((2, 3),))

    def test_window_outside_bounds(self):
        line = LineManifest(10, 20, 22, FORWARD,
                            sample_counts=((1, 3),))
        with raises(ValueError):
            line.window_ordinals(21, 23)


class TestSurveyManifest:

    def test_header_offsets_of_worked_example(self):
        manifest = make_manifest()
        assert manifest.entry(10, 20).header_offset == D
        assert manifest.entry(10, 22).header_offset == D + 244
        assert manifest.entry(11, 22).header_offset == D + 486

    def test_entries_carry_sample_ranges(self):
        manifest = make_manifest()
        first = manifest.entry(10, 20)
        assert isinstance(first, GridTraceEntry)
        assert first.trace_index == 0
        assert first.num_samples == 2
        assert first.sample_offset == D + 240
        assert first.sample_end_offset == D + 244

        second = manifest.entry(10, 22)
        assert second.trace_index == 1
        assert second.num_samples == 1
        assert second.sample_offset == D + 484
        assert second.sample_end_offset == D + 486

    def test_next_header_is_not_borrowed_from_previous_payload_tail(self):
        manifest = make_manifest()
        previous = manifest.entry(10, 22)
        next_header = manifest.entry(11, 22)
        assert previous.sample_end_offset == D + 486
        assert next_header.header_offset == D + 486
        assert next_header.trace_index == 2
        assert (next_header.inline, next_header.crossline) == (11, 22)

    def test_reverse_line_trace_indexes_follow_sweep_order(self):
        manifest = make_manifest()
        assert manifest.trace_index(11, 22) == 2
        assert manifest.trace_index(11, 21) == 3
        assert manifest.trace_index(11, 20) == 4

    def test_reverse_lookup_round_trips_through_real_trace_indexes(self):
        manifest = make_manifest()
        for trace_index, cell in [
                (0, (10, 20)), (1, (10, 22)),
                (2, (11, 22)), (3, (11, 21)), (4, (11, 20))]:
            entry = manifest.entry_at_trace_index(trace_index)
            assert (entry.inline, entry.crossline) == cell
            assert entry.trace_index == trace_index

    def test_reverse_lookup_of_payload_tail_lands_on_next_line_cell(self):
        manifest = make_manifest()
        entry = manifest.entry_at_trace_index(2)
        assert (entry.inline, entry.crossline) == (11, 22)
        assert entry.header_offset == D + 486

    def test_reverse_lookup_out_of_range(self):
        manifest = make_manifest()
        with raises(IndexError):
            manifest.entry_at_trace_index(5)

    def test_window_inline_10_orders_entries_by_reel_position(self):
        manifest = make_manifest()
        window = manifest.window(10, 21, 22)
        assert isinstance(window, GridWindow)
        assert [(e.inline, e.crossline) for e in window.entries] == [(10, 22)]
        assert window.missed_cells == (MissedCell(10, 21, 'not acquired'),)

    def test_window_inline_11_returns_reel_order(self):
        manifest = make_manifest()
        window = manifest.window(11, 21, 22)
        assert [(e.inline, e.crossline) for e in window.entries] == [(11, 22), (11, 21)]
        assert window.missed_cells == ()

    def test_unacquired_cell_is_reported_not_indexed(self):
        manifest = make_manifest()
        assert manifest.is_missed(10, 21)
        assert not manifest.is_acquired(10, 21)
        with raises(KeyError):
            manifest.entry(10, 21)

    def test_unknown_inline(self):
        manifest = make_manifest()
        with raises(KeyError):
            manifest.entry(99, 20)

    def test_line_report_covers_whole_line_without_payload(self):
        manifest = make_manifest()
        report = manifest.line_report(10)
        assert [(e.inline, e.crossline) for e in report.entries] == [(10, 20), (10, 22)]
        assert [m.crossline for m in report.missed_cells] == [21]

    def test_second_reel_uses_its_own_manifest_with_changed_segments(self):
        manifest_a = make_manifest()
        manifest_b = make_manifest(sample_counts_line_10=((5, 1), (4, 1)))
        cell_a = manifest_a.entry(10, 22)
        cell_b = manifest_b.entry(10, 22)
        assert cell_a.header_offset == D + 244
        assert cell_b.header_offset == D + 240 + 5 * BPS
        assert cell_b.header_offset != cell_a.header_offset
        assert manifest_b.entry(10, 20).num_samples == 5
        assert manifest_b.entry(10, 22).num_samples == 4

    def test_duplicate_inline_rejected(self):
        line = LineManifest(10, 20, 22, FORWARD, sample_counts=((1, 3),))
        with raises(ValueError):
            SurveyManifest((line, line), bytes_per_sample=BPS)

    def test_non_positive_bytes_per_sample_rejected(self):
        line = LineManifest(10, 20, 22, FORWARD, sample_counts=((1, 3),))
        with raises(ValueError):
            SurveyManifest((line,), bytes_per_sample=0)

    def test_total_trace_count(self):
        manifest = make_manifest()
        assert manifest.num_traces == 5
        assert list(manifest.inlines()) == [10, 11]

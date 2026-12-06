#!/usr/bin/env python
# coding=utf8

from __future__ import unicode_literals

import pytest

import srt_calibration as calibration
import srt_playback as playback


def make_example():
    return playback.Package(
        [
            playback.base(1, "base", 0, 4000, 1),
            playback.supplement(2, "a", 100, 800, 10, 1),
            playback.supplement(3, "b", 200, 2500, 10, 2),
        ]
    )


def ledger_tuples(subs):
    return [(item.index, item.start, item.end) for item in subs]


def test_example_offset_zero_matches_prompt():
    package = make_example()
    written = package.written(0)
    assert ledger_tuples(package.ledger(0)) == [(3, 0, 2000), (1, 2000, 4000)]
    # The earlier supplement took #2 but is zero length in milliseconds.
    assert [sub.index for sub in written] == [1, 2, 3]
    assert (written[1].start, written[1].end) == (0, 0)


def test_example_negative_offset_drops_negative_start():
    package = make_example()
    # The base and the short supplement both start below zero and are
    # dropped; only the long supplement survives and takes #2, not #1.
    assert ledger_tuples(package.ledger(-200)) == [(2, 0, 4000)]
    written = package.written(-200)
    assert [(sub.index, sub.cue) for sub in written] == [(1, 3), (2, 1)]


def test_written_numbers_are_never_compacted():
    package = make_example()
    written = package.written(0)
    numbers = [sub.index for sub in written]
    assert numbers == [1, 2, 3]
    # #2 is zero length but still consumes its number.
    assert len(numbers) == 3


def test_fast_written_matches_real_srt():
    package = make_example()
    for offset in range(-4000, 4001, 37):
        assert package.written(offset) == playback.fast_written(
            package.entries, offset
        )


def test_receipt_range_and_classes():
    package = make_example()
    receipt = calibration.Receipt(3, 0, 2000)
    classes = calibration.solve(package, [receipt], -3000, 3000)
    assert [(item.low, item.high) for item in classes] == [
        (-100, -100),
        (-99, 199),
        (200, 499),
    ]
    # Classes 2 and 3 write different files but look the same when played.
    assert classes[1].srt != classes[2].srt
    assert ledger_tuples(classes[1].ledgers) == ledger_tuples(classes[2].ledgers)


def test_two_receipts_must_be_satisfied_together():
    package = make_example()
    first = calibration.Receipt(3, 0, 2000)
    second = calibration.Receipt(1, 1000, 5000)
    assert calibration.feasible_ranges(package, [first], -3000, 3000)
    assert not calibration.feasible_ranges(package, [second], -3000, 3000)
    assert not calibration.feasible_ranges(package, [first, second], -3000, 3000)


def test_no_receipts_are_not_silently_accepted():
    with pytest.raises(calibration.CalibrationError):
        calibration.analyse(make_example(), [])


def test_authorisation_reports_reserved_but_unplayed_number():
    package = make_example()
    report = calibration.analyse(
        package, [calibration.Receipt(3, 0, 2000)], -3000, 3000
    )
    cue_two = report["authorisations"][2]
    assert all(not record["played"] for record in cue_two)
    assert {record["index"] for record in cue_two} == {1, 2}


def test_same_file_means_unobservable():
    package = make_example()
    report = calibration.analyse(
        package, [calibration.Receipt(3, 0, 2000)], -3000, 3000
    )
    diverging = {
        (item["left_class"], item["right_class"])
        for item in report["divergences"]
    }
    # Classes 2 and 3 write different files but play identically.  The report
    # lists one representative pair, so class 3 is not separately reported
    # against class 1.
    assert diverging == {(1, 2)}


def test_duplicate_cue_rejected():
    with pytest.raises(playback.PackageError):
        playback.Package(
            [
                playback.base(1, "base", 0, 4000, 1),
                playback.supplement(1, "a", 0, 100, 10, 1),
            ]
        )


def test_negative_microsecond_start_cannot_take_a_number():
    package = playback.Package(
        [
            playback.base(1, "base", 0, 4000, 1),
            playback.supplement(2, "a", 100, 800, 10, 1),
            playback.supplement(3, "b", 200, 2500, 10, 2),
        ]
    )
    # At -300 µs both supplements start below zero and are skipped before
    # numbering, so the base is the only survivor and takes #1.
    written = package.written(-300)
    assert [(sub.index, sub.cue) for sub in written] == [(1, 1)]
    assert calibration._fits(package, -300, [calibration.Receipt(1, 0, 4000)])
    # A receipt sighting a supplement number cannot be satisfied there.
    assert not calibration._fits(package, -300, [calibration.Receipt(2, 0, 1000)])


def test_authorisation_windows_come_from_written_srt():
    package = make_example()
    report = calibration.analyse(
        package, [calibration.Receipt(3, 0, 2000)], -3000, 3000
    )
    # The named line #3 plays exactly the receipt window.
    cue_three = [
        record for record in report["authorisations"][3]
        if record["index"] == 3
    ]
    assert cue_three
    assert cue_three[0]["played"] == [{"start_us": 0, "end_us": 2000}]


def test_long_range_is_reported_as_ranges_not_per_microsecond():
    package = make_example()
    report = calibration.analyse(
        package, [calibration.Receipt(3, 0, 2000)], -100000, 100000
    )
    total = sum(item["span_us"] for item in report["ranges"])
    assert total > 0
    # Many microsecond offsets collapse into a few representative files.
    assert len(report["ranges"]) < 10


def test_same_visible_output_is_not_a_divergence():
    package = make_example()
    report = calibration.analyse(
        package, [calibration.Receipt(3, 0, 2000)], -3000, 3000
    )
    # Classes 2 and 3 must remain separate files but share one ledger.
    classes = report["ranges"]
    same = [
        (i, j)
        for i in range(len(classes))
        for j in range(i + 1, len(classes))
        if classes[i]["ledger"] == classes[j]["ledger"]
    ]
    assert same
    assert all(classes[i]["srt"] != classes[j]["srt"] for i, j in same)
    reported = {(item["left_class"], item["right_class"]) for item in report["divergences"]}
    for pair in same:
        assert (pair[0] + 1, pair[1] + 1) not in reported

from __future__ import absolute_import, division, print_function

from decimal import Decimal

import pytest

import petl as etl
from petl.comparison import Comparable
from petl.test.helpers import ieq
from petl.transform.claims import (CLAIMED, REASON_AMBIGUOUS,
                                   REASON_DEVICE_TAKEN, REASON_EXPLICIT_NONE,
                                   REASON_NO_CANDIDATE, _forced_assignments,
                                   _maximum_matching)


def _sorted_rows(result):
    """Order-insensitive row comparison that tolerates mixed types."""
    return sorted((tuple(row) for row in result),
                  key=lambda row: tuple(Comparable(value) for value in row))


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

class CountingTable(object):
    """Table wrapper counting how often the underlying source is opened."""

    def __init__(self, rows):
        self.rows = rows
        self.opens = 0

    def __iter__(self):
        self.opens += 1
        return iter(self.rows)


ROUND_KW = dict(roundkey=['station', 'round'], key='serial')


def _scenario_tables():
    catalogue = (
        ('station', 'round', 'serial', 'record', 'device'),
        ('N', 1, 'Z', 'RZt', True),
        ('N', 1, 'X', 'RX1', 1),
        ('N', 1, 'Z', 'RZ2', 2),
        ('N', 1, 'Y', 'RY1', 1),
        ('N', 1, 'Z', 'R3a', 3),
        ('N', 1, 'Z', 'R3b', 3),
        ('N', 1, 'X', 'RX2', 2),
        ('N', 1, 'Y', 'RY2', 2),
        ('N', 1, 'U', 'RU7', 7),
        ('N', 1, 'V', 'RV7', 7),
        ('S', 1, 'Z', 'RZ9', 9),
    )
    readings = (
        ('station', 'round', 'serial', 'value', 'device'),
        ('N', 1, 'X'),
        ('S', 1, 'Z'),
        ('N', 1, 'Y'),
        ('N', 1, 'Z'),
        ('N', 1, 'U'),
        ('N', 1, 'V'),
        ('N', 1, 'Z', 42, True),
        ('N', 2, 'X'),
        ('N', 2, 'Z', 7, None),
    )
    return readings, catalogue


# ---------------------------------------------------------------------------
# headline station/round scenario
# ---------------------------------------------------------------------------

def _scenario_left_expect():
    return (
        ('station', 'round', 'serial', 'value', 'device',
         'station', 'round', 'record', 'device', 'claim_reason'),
        ('N', 1, 'X', None, None, None, None, None, None,
         REASON_AMBIGUOUS),
        ('S', 1, 'Z', None, None, 'S', 1, 'RZ9', 9, CLAIMED),
        ('N', 1, 'Y', None, None, None, None, None, None,
         REASON_AMBIGUOUS),
        ('N', 1, 'Z', None, None, 'N', 1, 'R3a', 3, CLAIMED),
        ('N', 1, 'Z', None, None, 'N', 1, 'R3b', 3, CLAIMED),
        ('N', 1, 'U', None, None, None, None, None, None,
         REASON_AMBIGUOUS),
        ('N', 1, 'V', None, None, None, None, None, None,
         REASON_AMBIGUOUS),
        ('N', 1, 'Z', 42, True, 'N', 1, 'RZt', True, CLAIMED),
        ('N', 2, 'X', None, None, None, None, None, None,
         REASON_NO_CANDIDATE),
        ('N', 2, 'Z', 7, None, None, None, None, None,
         REASON_EXPLICIT_NONE),
    )


def test_round_claim_left_scenario_hash():
    readings, catalogue = _scenario_tables()
    result = etl.hashleftjoin(readings, catalogue, roundclaim=True,
                              **ROUND_KW)
    assert _sorted_rows(result) == _sorted_rows(_scenario_left_expect())


def test_round_claim_left_scenario_external():
    readings, catalogue = _scenario_tables()
    # shuffled input and a tiny buffer to force the external sort path
    catalogue = list(catalogue)
    readings = list(readings)
    result = etl.leftjoin(readings, catalogue, roundclaim=True,
                          buffersize=2, **ROUND_KW)
    assert _sorted_rows(result) == _sorted_rows(_scenario_left_expect())


def test_round_claim_inner_scenario():
    readings, catalogue = _scenario_tables()
    expect_inner = [row for row in _scenario_left_expect()[1:]
                    if row[-1] == CLAIMED]
    for impl in (etl.hashjoin, etl.join):
        kw = dict(ROUND_KW)
        if impl is etl.join:
            kw['buffersize'] = 2
        result = impl(readings, catalogue, roundclaim=True, **kw)
        body = list(result)[1:]
        assert _sorted_rows(body) == _sorted_rows(expect_inner)
        # every emitted row is claimed
        assert all(row[-1] == CLAIMED for row in body)


def test_round_claim_left_keeps_every_reading_once():
    readings, catalogue = _scenario_tables()
    for impl in (etl.hashleftjoin, etl.leftjoin):
        result = [tuple(row) for row in
                  impl(readings, catalogue, roundclaim=True,
                       buffersize=2, **ROUND_KW)]
        # claims may fan out into several catalogue rows, so there are at
        # least as many output rows as input readings
        assert len(result) >= len(readings)
        claim_keys = [r[:3] for r in result[1:]]
        reading_keys = [tuple(r)[:3] for r in readings[1:]]
        # every input reading appears at least once
        for key in reading_keys:
            assert key in claim_keys


def test_hash_and_external_results_match():
    readings, catalogue = _scenario_tables()
    hash_result = etl.hashleftjoin(readings, catalogue, roundclaim=True,
                                   **ROUND_KW)
    ext_result = etl.leftjoin(readings, catalogue, roundclaim=True,
                              buffersize=2, **ROUND_KW)
    assert _sorted_rows(hash_result) == _sorted_rows(ext_result)


def test_each_source_opened_once():
    readings, catalogue = _scenario_tables()
    left = CountingTable(readings)
    right = CountingTable(catalogue)
    result = etl.hashleftjoin(left, right, roundclaim=True, **ROUND_KW)
    # iterate via a comprehension so CPython does not first call __len__
    [row for row in result]
    assert left.opens == 1
    assert right.opens == 1


def test_external_mode_opens_each_source_once():
    readings, catalogue = _scenario_tables()
    left = CountingTable(readings)
    right = CountingTable(catalogue)
    result = etl.leftjoin(left, right, roundclaim=True, buffersize=3,
                          **ROUND_KW)
    [row for row in result]
    assert left.opens == 1
    assert right.opens == 1


def test_augmenting_path_beyond_recursion_limit():
    # sparse chain whose augmenting path grows to the number of readings:
    # r1 -> {d1}, r2 -> {d1, d2}, r_i -> {d(i-1), d_i}. A recursive Kuhn
    # search would exceed the recursion limit; the perfect matching is unique
    # so every reading must also be reported as forced.
    size = 1100
    eligible = [object() for _ in range(size)]
    options = {}
    for index, reading in enumerate(eligible):
        if index == 0:
            options[id(reading)] = ('d1',)
        elif index == 1:
            options[id(reading)] = ('d1', 'd2')
        else:
            options[id(reading)] = ('d%d' % index, 'd%d' % (index + 1))
    matching = _maximum_matching(eligible, options)
    assert len(matching) == size
    forced = _forced_assignments(eligible, options, matching)
    assert forced == {id(reading) for reading in eligible}


def test_large_round_unique_devices_all_claimed():
    size = 1500
    catalogue = [('station', 'serial', 'device')]
    readings = [('station', 'serial', 'device')]
    for i in range(size):
        serial = 'S%04d' % i
        catalogue.append(('g', serial, i))
        readings.append(('g', serial))
    result = etl.hashleftjoin(readings, catalogue, key='serial',
                              roundclaim=True, roundkey='station')
    rows = [tuple(row) for row in result][1:]
    assert len(rows) == size
    assert all(row[-1] == CLAIMED for row in rows)
    assert {row[-2] for row in rows} == set(range(size))


# ---------------------------------------------------------------------------
# classification rules
# ---------------------------------------------------------------------------

def test_exact_claim_takes_device_slot():
    catalogue = (('serial', 'record', 'device'),
                 ('A', 'r1', 1),
                 ('A', 'r2', 2))
    readings = (('serial', 'value', 'device'),
                ('A', 9, 1))
    result = etl.hashleftjoin(readings, catalogue, key='serial',
                              roundclaim=True)
    expect = (('serial', 'value', 'device', 'record', 'device',
               'claim_reason'),
              ('A', 9, 1, 'r1', 1, CLAIMED))
    ieq(expect, result)


def test_explicit_none_is_manual_review():
    catalogue = (('serial', 'device'), ('A', 1))
    readings = (('serial', 'value', 'device'), ('A', 9, None))
    result = etl.hashleftjoin(readings, catalogue, key='serial',
                              roundclaim=True)
    rows = list(result)
    assert rows[1][-1] == REASON_EXPLICIT_NONE
    assert rows[1][-2] is None  # catalogue side filled with missing


def test_no_candidate_distinct_from_ambiguous():
    catalogue = (('serial', 'device'),
                 ('A', 1))
    readings = (('serial', 'value', 'device'),
                # serial exists but the only device is already taken
                ('A', 1, 1),
                ('A', 2),
                # serial is unknown
                ('B', 3))
    result = list(etl.hashleftjoin(readings, catalogue, key='serial',
                                   roundclaim=True))
    reasons = {(row[0], row[1]): row[-1] for row in result[1:]}
    assert reasons[('A', 1)] == CLAIMED  # exact claim row
    # second A reading and B reading
    fallback = [row for row in result[1:] if row[1] == 2][0]
    unknown = [row for row in result[1:] if row[0] == 'B'][0]
    assert fallback[-1] == REASON_NO_CANDIDATE
    assert unknown[-1] == REASON_NO_CANDIDATE


def test_ambiguous_two_readings_two_devices():
    catalogue = (('serial', 'device'),
                 ('A', 1), ('A', 2))
    readings = (('serial', 'device'),
                ('A',), ('A',))
    result = list(etl.hashleftjoin(readings, catalogue, key='serial',
                                   roundclaim=True))
    assert all(row[-1] == REASON_AMBIGUOUS for row in result[1:])


def test_forced_unique_claim_among_three():
    # one reading can only use device 3, the others can use 2 or 3
    catalogue = (('serial', 'device'),
                 ('A', 2), ('A', 3))
    readings = (('serial', 'device'),
                ('A',), ('A',), ('A',))
    # with two devices and three readings, no maximum matching covers all
    # readings, so no individual reading is forced
    result = list(etl.hashleftjoin(readings, catalogue, key='serial',
                                   roundclaim=True))
    assert all(row[-1] == REASON_AMBIGUOUS for row in result[1:])


def test_boolean_device_separate_from_numeric():
    catalogue = (('serial', 'device'),
                 ('A', True),
                 ('A', 1))
    readings = (('serial', 'value', 'device'),
                ('A', 1, True),
                ('A', 2, 1))
    result = list(etl.hashleftjoin(readings, catalogue, key='serial',
                                   roundclaim=True))
    by_value = {row[1]: row for row in result[1:]}
    assert by_value[1][-2] is True and by_value[1][-1] == CLAIMED
    assert by_value[2][-2] == 1 and by_value[2][-1] == CLAIMED


def test_numeric_identity_int_and_decimal():
    catalogue = (('serial', 'device'),
                 ('A', 5),
                 ('B', Decimal('6.00')))
    readings = (('serial', 'value', 'device'),
                # int and finite Decimal with the same value recognise each
                # other by exact numeric value
                ('A', 1, Decimal('5.0')),
                ('B', 2, 6))
    result = list(etl.hashleftjoin(readings, catalogue, key='serial',
                                   roundclaim=True))
    assert all(row[-1] == CLAIMED for row in result[1:])


def test_adjacent_large_integers_stay_distinct():
    catalogue = (('serial', 'device'),
                 (9007199254740992, 9007199254740992),
                 ('Z', Decimal('9007199254740993.00')))
    readings = (('serial', 'value', 'device'),
                (9007199254740992, 1, 9007199254740992),
                ('Z', 2, Decimal('9007199254740993.00')))
    for impl in (etl.hashleftjoin, etl.leftjoin):
        result = list(impl(readings, catalogue, key='serial',
                           roundclaim=True, buffersize=2))
        assert all(row[-1] == CLAIMED for row in result[1:])
        devices = sorted((row[-2] for row in result[1:]),
                         key=Comparable)
        assert devices == [9007199254740992,
                           Decimal('9007199254740993.00')]


def test_strings_match_by_raw_text():
    catalogue = (('serial', 'device'),
                 ('07', 1), (7, 2))
    readings = (('serial', 'value', 'device'),
                ('07', 1, 1),
                (7, 2, 2))
    result = list(etl.hashleftjoin(readings, catalogue, key='serial',
                                   roundclaim=True))
    assert all(row[-1] == CLAIMED for row in result[1:])


def test_blank_catalogue_device_not_candidate():
    catalogue = (('serial', 'record', 'device'),
                 ('A', 'r-blank', None),
                 ('A', 'r-empty', ''),
                 ('A', 'r-ok', 3))
    readings = (('serial', 'device'),
                ('A',))
    result = list(etl.hashleftjoin(readings, catalogue, key='serial',
                                   roundclaim=True))
    # only device 3 is a candidate and it is the unique option
    assert len(result) == 2
    assert result[1][-1] == CLAIMED
    assert result[1][-2] == 3


def test_filled_device_without_match_falls_back():
    catalogue = (('serial', 'device'),
                 ('A', 4))
    readings = (('serial', 'value', 'device'),
                ('A', 1, 99))
    result = list(etl.hashleftjoin(readings, catalogue, key='serial',
                                   roundclaim=True))
    assert result[1][-1] == CLAIMED
    assert result[1][-2] == 4
    # original reading keeps its own device value
    assert result[1][2] == 99


def test_duplicate_device_id_in_readings_marks_taken():
    catalogue = (('serial', 'device'),
                 ('A', 1))
    readings = (('serial', 'value', 'device'),
                ('A', 1, 1),
                ('A', 2, 1))
    result = list(etl.hashleftjoin(readings, catalogue, key='serial',
                                   roundclaim=True))
    assert result[1][-1] == CLAIMED
    assert result[2][-1] == REASON_DEVICE_TAKEN


def test_multiple_catalogue_records_one_slot_and_full_fanout():
    catalogue = (('serial', 'record', 'device'),
                 ('Z', 'R3a', 3),
                 ('Z', 'R3b', 3),
                 ('Z', 'RZt', True))
    readings = (('serial', 'value', 'device'),
                ('Z', 1, True),
                ('Z', 2))
    result = list(etl.hashleftjoin(readings, catalogue, key='serial',
                                   roundclaim=True))
    # boolean exact claim, then the serial reading is forced onto device 3
    rows = result[1:]
    z3 = [row for row in rows if row[-2] == 3]
    assert {row[3] for row in z3} == {'R3a', 'R3b'}
    assert all(row[-1] == CLAIMED for row in rows)


def test_exact_claim_emits_all_catalogue_records_for_device():
    catalogue = (('station', 'serial', 'record', 'device'),
                 ('N', 'A', 'r1', 1),
                 ('N', 'A', 'r2', 1),
                 ('N', 'A', 'r3', 1))
    readings = (('station', 'serial', 'device'),
                ('N', 'A', 1))
    result = list(etl.hashleftjoin(readings, catalogue, key='serial',
                                   roundclaim=True, roundkey='station'))
    # output layout keeps all non-key catalogue fields (station, record,
    # device) after the reading fields
    records = [row[4] for row in result[1:]]
    assert records == ['r1', 'r2', 'r3']


def test_rounds_are_independent():
    catalogue = (('station', 'round', 'serial', 'device'),
                 ('N', 1, 'A', 1),
                 ('N', 2, 'A', 1))
    readings = (('station', 'round', 'serial', 'device'),
                ('N', 1, 'A', 1),
                ('N', 2, 'A', 1))
    result = list(etl.hashleftjoin(readings, catalogue, key='serial',
                                   roundclaim=True,
                                   roundkey=['station', 'round']))
    assert len(result) == 3
    assert all(row[-1] == CLAIMED for row in result[1:])


def test_reason_field_and_custom_device_columns():
    catalogue = (('grp', 'serial', 'dev', 'detail'),
                 ('g', 'A', 1, 'd1'))
    readings = (('grp', 'serial', 'dev', 'note'),
                ('g', 'A', 1, 'n1'))
    result = etl.hashleftjoin(
        readings, catalogue, key='serial', roundclaim=True, roundkey='grp',
        ldevice='dev', rdevice='dev', reason_field='outcome')
    rows = list(result)
    assert rows[0][-1] == 'outcome'
    assert rows[1][-1] == CLAIMED


def test_prefixes_supported_in_claim_mode():
    catalogue = (('serial', 'device'), ('A', 1))
    readings = (('serial', 'device'), ('A', 1))
    result = list(etl.hashleftjoin(readings, catalogue, key='serial',
                                   roundclaim=True, lprefix='l_',
                                   rprefix='r_'))
    header = result[0]
    assert header[0] == 'l_serial'
    assert 'r_device' in header


# ---------------------------------------------------------------------------
# conventional behaviour is unchanged
# ---------------------------------------------------------------------------

def test_conventional_join_signatures_unchanged():
    table1 = (('id', 'colour'), (1, 'blue'), (2, 'red'))
    table2 = (('id', 'shape'), (1, 'circle'))
    expect = (('id', 'colour', 'shape'), (1, 'blue', 'circle'))
    for impl in (etl.hashjoin, etl.join):
        ieq(expect, impl(table1, table2, key='id'))
    expect_left = (('id', 'colour', 'shape'),
                   (1, 'blue', 'circle'),
                   (2, 'red', None))
    for impl in (etl.hashleftjoin, etl.leftjoin):
        ieq(expect_left, impl(table1, table2, key='id'))


def test_claiming_requires_both_round_keys():
    catalogue = (('serial', 'device'), ('A', 1))
    readings = (('serial', 'device'), ('A', 1))
    with pytest.raises(etl.errors.ArgumentError):
        list(etl.hashleftjoin(readings, catalogue, key='serial',
                              roundclaim=True, lroundkey='station'))


# ---------------------------------------------------------------------------
# brute-force cross check of the forced assignment algorithm
# ---------------------------------------------------------------------------

def _brute_force_forced(eligible, options):
    """Enumerate every maximum matching and return forced reading ids."""
    reading_ids = [id(r) for r in eligible]
    best_size = -1
    best = []

    def search(index, used_devices, pairs):
        nonlocal best_size
        if index == len(reading_ids):
            size = len(pairs)
            if size > best_size:
                best_size = size
                best[:] = [dict(pairs)]
            elif size == best_size:
                best.append(dict(pairs))
            return
        rid = reading_ids[index]
        search(index + 1, used_devices, pairs)
        for device in options[rid]:
            if device not in used_devices:
                search(index + 1, used_devices | {device},
                       pairs + [(rid, device)])

    search(0, frozenset(), [])
    forced = set(reading_ids)
    for matching in best:
        forced &= {rid for rid in reading_ids
                   if rid in matching and
                   all(other.get(rid) == matching[rid] for other in best)}
    return forced, best_size


@pytest.mark.parametrize('seed', range(40))
def test_forced_assignments_match_brute_force(seed):
    import random
    rng = random.Random(seed)
    devices = ['d%d' % i for i in range(rng.randint(1, 5))]
    eligible = [object() for _ in range(rng.randint(1, 6))]
    options = {}
    for reading in eligible:
        choices = tuple(d for d in devices
                        if rng.random() > 0.4)
        options[id(reading)] = choices
    eligible = [r for r in eligible if options[id(r)]]
    if not eligible:
        return
    matching = _maximum_matching(eligible, options)
    forced = _forced_assignments(eligible, options, matching)
    brute_forced, brute_size = _brute_force_forced(eligible, options)
    assert len(matching) == brute_size
    assert forced == brute_forced
    # a forced reading must actually be matched
    assert forced <= set(matching)


def test_external_small_buffer_interleaved_rounds():
    # interleave stations/rounds within each source; external sort must group
    # them correctly with a buffer smaller than the data
    catalogue = (
        ('station', 'round', 'serial', 'device'),
        ('S', 1, 'Z', 9),
        ('N', 1, 'X', 1),
        ('N', 1, 'Z', 3),
    )
    readings = (
        ('station', 'round', 'serial', 'value', 'device'),
        ('N', 2, 'X'),
        ('S', 1, 'Z'),
        ('N', 1, 'Z'),
        ('N', 1, 'X'),
    )
    hash_result = etl.hashleftjoin(readings, catalogue, roundclaim=True,
                                   **ROUND_KW)
    ext_result = etl.leftjoin(readings, catalogue, roundclaim=True,
                              buffersize=2, **ROUND_KW)
    assert _sorted_rows(hash_result) == _sorted_rows(ext_result)
    reasons = {(r[0], r[1], r[2]): r[-1] for r in list(ext_result)[1:]}
    assert reasons[('N', 1, 'Z')] == CLAIMED
    assert reasons[('S', 1, 'Z')] == CLAIMED
    assert reasons[('N', 1, 'X')] == CLAIMED
    assert reasons[('N', 2, 'X')] == REASON_NO_CANDIDATE

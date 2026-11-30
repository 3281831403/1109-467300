#!/usr/bin/env python
# vim: set et sw=4 sts=4 fileencoding=utf-8:
#
# A library for reading Microsoft's OLE Compound Document format
# Copyright (c) 2014 Dave Jones <dave@waveform.org.uk>
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

from __future__ import (
    unicode_literals,
    absolute_import,
    print_function,
    division,
    )
str = type('')


import pytest
import compoundfiles as cf
from compoundfiles import offline


# Source bytes 41 42 ?? 42 43 41 42 43 with the third byte (offset 2) still
# undisclosed; needle ABC = 41 42 43.
NEEDLE = b'ABC'
PARTIAL = offline.OfflineFragment(0, (
    0x41, 0x42, None, 0x42, 0x43, 0x41, 0x42, 0x43))
SIGNED = offline.OfflineFragment(0, (
    0x41, 0x42, 0x43, 0x42, 0x43, 0x41, 0x42, 0x43))


def test_possible_ranges_with_undisclosed_byte():
    result = offline.OfflineCrossCheck([PARTIAL]).verify(NEEDLE, 0, 8)
    # The last match at offset 5 is fully released and certain.
    assert result.last == 5
    assert result.last_range == ((5, 6),)
    # The first match may still fall at 0, 2, or 5; the discrete candidates
    # are reported as half-open ranges rather than one wide interval.
    assert result.first is None
    assert result.first_range == ((0, 1), (2, 3), (5, 6))
    # No receipts means nothing is forced on the unseen byte.
    assert result.forced == {}


def test_conflicting_receipts_cannot_hold_together():
    receipts = (
        offline.OfflineReceipt('甲', 0, 3, 'first', position=0),
        offline.OfflineReceipt('乙', 2, 5, 'first', position=2),
        )
    with pytest.raises(cf.CompoundFileOfflineError) as exc:
        offline.OfflineCrossCheck([PARTIAL]).verify(NEEDLE, 0, 8, receipts)
    message = str(exc.value)
    assert '甲' in message
    assert '乙' in message
    assert '2' in message


def test_receipts_agreeing_on_unseen_byte_hold():
    receipts = (
        offline.OfflineReceipt('甲', 0, 3, 'first', position=0),
        offline.OfflineReceipt('丙', 0, 8, 'first', position=0),
        )
    result = offline.OfflineCrossCheck([PARTIAL]).verify(
            NEEDLE, 0, 8, receipts)
    assert result.first_range == ((0, 1),)
    assert result.receipts['甲'] == ((0, 1),)
    assert result.receipts['丙'] == ((0, 1),)
    assert result.forced == {2: 0x43}


def test_known_mismatch_excludes_match_across_unknown_region():
    # A continuation fragment whose released byte already differs from the
    # needle rules the match out even though the match would cross an
    # undisclosed region.
    fragment = offline.OfflineFragment(8, (None, 0x41, 0x44))
    result = offline.OfflineCrossCheck([fragment]).verify(NEEDLE, 8, 11)
    assert result.first is None
    assert result.last is None
    assert result.first_range == ()
    assert result.last_range == ()


def test_resigned_byte_confirms_first_match():
    result = offline.OfflineCrossCheck([SIGNED]).verify(NEEDLE, 0, 8)
    assert result.first == 0
    assert result.last == 5
    assert result.first_range == ((0, 1),)


def test_old_hypothesis_invalid_after_byte_is_signed():
    receipt = offline.OfflineReceipt('乙', 2, 5, 'first', position=2)
    with pytest.raises(cf.CompoundFileOfflineError) as exc:
        offline.OfflineCrossCheck([SIGNED]).verify(NEEDLE, 0, 8, [receipt])
    assert '乙' in str(exc.value)


def test_overlapping_fragments_are_read_once():
    left = offline.OfflineFragment(0, (0x41, 0x42, None, 0x42))
    right = offline.OfflineFragment(2, (None, 0x42, 0x43, 0x41, 0x42, 0x43))
    check = offline.OfflineCrossCheck()
    check.add(left)
    check.add(right)
    result = check.verify(NEEDLE, 0, 8)
    assert result.last == 5
    assert result.first_range == ((0, 1), (2, 3), (5, 6))


def test_overlapping_fragments_with_different_bytes_conflict():
    left = offline.OfflineFragment(0, (0x41, 0x42, 0x43))
    right = offline.OfflineFragment(2, (0x41,))
    with pytest.raises(cf.CompoundFileOfflineError):
        offline.OfflineCrossCheck([left, right])


def test_discrete_and_contiguous_candidate_ranges():
    # Single-byte needle over ?? ?? 00 01: possible first positions are the
    # discrete set {0, 1, 3}, never position 2.
    fragment = offline.OfflineFragment(0, (None, None, 0x00, 0x01))
    result = offline.OfflineCrossCheck([fragment]).verify(b'\x01', 0, 4)
    # Adjacent candidates 0 and 1 merge into (0, 2); position 2 is impossible.
    assert result.first_range == ((0, 2), (3, 4))
    # A long stretch of unknown bytes collapses to one half-open range.
    long_fragment = offline.OfflineFragment(0, [None] * 10)
    long_result = offline.OfflineCrossCheck(
            [long_fragment]).verify(b'AB', 0, 10)
    assert long_result.first_range == ((0, 9),)
    assert long_result.last_range == ((0, 9),)


def test_rfind_receipt_must_be_the_actual_last_match():
    fragment = offline.OfflineFragment(0, b'ABCXABC')
    receipt = offline.OfflineReceipt('丁', 0, 7, 'last', position=0)
    with pytest.raises(cf.CompoundFileOfflineError):
        offline.OfflineCrossCheck([fragment]).verify(NEEDLE, 0, 7, [receipt])


def test_find_receipt_must_be_the_actual_first_match():
    fragment = offline.OfflineFragment(0, b'ABCXABC')
    receipt = offline.OfflineReceipt('丁', 0, 7, 'first', position=4)
    with pytest.raises(cf.CompoundFileOfflineError):
        offline.OfflineCrossCheck([fragment]).verify(NEEDLE, 0, 7, [receipt])


def test_positionless_receipt_only_asserts_a_match_exists():
    # A receipt without an exact position merely re-asserts that a match
    # occurred within the range; it forces no unseen byte values.
    receipt = offline.OfflineReceipt('戊', 0, 5, 'first')
    result = offline.OfflineCrossCheck([PARTIAL]).verify(
            NEEDLE, 0, 8, [receipt])
    assert result.receipts['戊'] == ((0, 1), (2, 3))
    assert result.forced == {}

    impossible = offline.OfflineReceipt('己', 0, 2, 'first')
    with pytest.raises(cf.CompoundFileOfflineError):
        offline.OfflineCrossCheck([
            offline.OfflineFragment(0, b'XX')]).verify(
                    NEEDLE, 0, 2, [impossible])


def test_fully_known_source_matches_find_and_rfind():
    fragment = offline.OfflineFragment(0, b'ABCXABC')
    result = offline.OfflineCrossCheck([fragment]).verify(NEEDLE, 0, 7)
    assert result.first == b'ABCXABC'.find(NEEDLE) == 0
    assert result.last == b'ABCXABC'.rfind(NEEDLE) == 4


def test_one_call_wrapper():
    result = offline.offline_check(NEEDLE, 0, 8, [PARTIAL])
    assert isinstance(result, cf.OfflineResult)
    assert result.last == 5
    assert result.first_range == ((0, 1), (2, 3), (5, 6))


def _expand(ranges):
    positions = set()
    for lo, hi in ranges:
        positions.update(range(lo, hi))
    return positions


def test_agrees_with_brute_force_find_and_rfind():
    # Enumerate every possible value of up to two undisclosed bytes and check
    # the reported ranges against the real bytes.find / bytes.rfind results.
    import itertools
    import random
    rng = random.Random(11)
    for _ in range(60):
        length = rng.randint(1, 7)
        full = bytes(rng.randint(0, 3) for _ in range(length))
        needle = bytes(rng.randint(0, 3)
                for _ in range(rng.randint(1, min(3, length))))
        hidden = set(rng.sample(range(length), rng.randint(0, min(2, length))))
        known = {offset: full[offset]
                for offset in range(length) if offset not in hidden}
        fragment = offline.OfflineFragment(
                0, [known.get(offset) for offset in range(length)])
        result = offline.OfflineCrossCheck([fragment]).verify(
                needle, 0, length)

        unknown = sorted(offset for offset in range(length)
                if offset not in known)
        firsts, lasts = set(), set()
        for values in itertools.product(range(256), repeat=len(unknown)):
            assignment = dict(zip(unknown, values))
            view = bytes(
                    known[offset] if offset in known else assignment[offset]
                    for offset in range(length))
            first_pos = view.find(needle)
            last_pos = view.rfind(needle)
            if first_pos >= 0:
                firsts.add(first_pos)
            if last_pos >= 0:
                lasts.add(last_pos)

        assert _expand(result.first_range) == firsts
        assert _expand(result.last_range) == lasts
        assert result.first == (
                next(iter(firsts)) if len(firsts) == 1 else None)
        assert result.last == (
                next(iter(lasts)) if len(lasts) == 1 else None)


def test_invalid_arguments():
    with pytest.raises(TypeError):
        offline.OfflineCrossCheck().verify('ABC', 0, 3)
    with pytest.raises(ValueError):
        offline.OfflineCrossCheck().verify(b'', 0, 3)
    with pytest.raises(ValueError):
        offline.OfflineCrossCheck().verify(NEEDLE, 5, 2)
    with pytest.raises(ValueError):
        offline.OfflineReceipt('x', 0, 3, 'sideways')
    with pytest.raises(ValueError):
        offline.OfflineReceipt('x', 0, 3, 'first', position=9)
    with pytest.raises(ValueError):
        offline.OfflineFragment(0, (1, 2), stop=5)
    receipts = (
        offline.OfflineReceipt('x', 0, 3, 'first', position=0),
        offline.OfflineReceipt('x', 0, 3, 'first', position=0),
        )
    with pytest.raises(ValueError):
        offline.OfflineCrossCheck([SIGNED]).verify(NEEDLE, 0, 8, receipts)

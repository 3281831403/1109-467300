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
try:
    range = xrange
except NameError:
    pass


from .errors import CompoundFileOfflineError


def _to_ranges(positions):
    """
    Merge a sorted iterable of discrete positions into half-open ranges.

    Long contiguous stretches collapse to a single range so callers never
    have to enumerate candidate positions one by one.
    """
    ranges = []
    for pos in sorted(positions):
        if ranges and pos == ranges[-1][1]:
            ranges[-1] = (ranges[-1][0], pos + 1)
        else:
            ranges.append((pos, pos + 1))
    return tuple(ranges)


class OfflineFragment(object):
    """
    A piece of the source whose surrounding bytes can be re-inspected while
    other physical regions stay undisclosed.

    A fragment covers the half-open range ``[start, stop)`` of original
    offsets. *data* holds the re-inspectable bytes in original order; offsets
    that have not been released are passed as ``None`` entries. Overlapping
    fragments are merged into one consistent view of the source rather than
    being read separately for every receipt.
    """
    def __init__(self, start, data, stop=None):
        if stop is None:
            stop = start + len(data)
        if not (0 <= start <= stop):
            raise ValueError('invalid fragment range [%d, %d)' % (start, stop))
        if len(data) != stop - start:
            raise ValueError(
                    'data length (%d) does not match fragment range '
                    '[%d, %d)' % (len(data), start, stop))
        self.start = start
        self.stop = stop
        self.data = tuple(data)

    def __len__(self):
        return self.stop - self.start

    def __repr__(self):
        return 'OfflineFragment(start=%d, stop=%d)' % (self.start, self.stop)


class OfflineReceipt(object):
    """
    A legacy receipt of an earlier find/rfind lookup.

    *start* and *stop* delimit the half-open range that was searched, *side*
    is ``'first'`` for ``find`` semantics or ``'last'`` for ``rfind``
    semantics, and *position* optionally records the exact location the
    ordinary byte match returned at the time. A receipt always asserts that a
    match did occur within the range.
    """
    def __init__(self, ident, start, stop, side, position=None):
        if not (0 <= start <= stop):
            raise ValueError('invalid receipt range [%d, %d)' % (start, stop))
        if side not in ('first', 'last'):
            raise ValueError("side must be 'first' or 'last', not %r" % side)
        if position is not None and not (start <= position < stop):
            raise ValueError(
                    'position %d outside receipt range '
                    '[%d, %d)' % (position, start, stop))
        self.ident = ident
        self.start = start
        self.stop = stop
        self.side = side
        self.position = position

    def __repr__(self):
        return 'OfflineReceipt(ident=%r, start=%d, stop=%d, side=%r)' % (
                self.ident, self.start, self.stop, self.side)


class OfflineResult(object):
    """
    The outcome of :meth:`OfflineCrossCheck.verify`.

    Long closed regions are reported as half-open ranges rather than by
    enumerating every candidate position.

    .. attribute:: first

        The first match position when it is uniquely determined, or ``None``
        while more than one position is still open.

    .. attribute:: last

        The last match position when uniquely determined, or ``None``.

    .. attribute:: first_range

        Tuple of half-open ranges covering every position the first match can
        still take; discrete candidates are merged into contiguous stretches,
        so a long closed region is one range instead of an enumerated list.
        Empty when the needle cannot match at all.

    .. attribute:: last_range

        The equivalent ranges for the last match.

    .. attribute:: forced

        Mapping of still-undisclosed original offsets to the single byte value
        they must take according to the receipts.

    .. attribute:: receipts

        Mapping of receipt identifier to the half-open ranges of positions
        that receipt can still take.
    """
    def __init__(self, needle, start, stop, first, last, first_range,
            last_range, forced, receipts):
        self.needle = needle
        self.start = start
        self.stop = stop
        self.first = first
        self.last = last
        self.first_range = first_range
        self.last_range = last_range
        self.forced = forced
        self.receipts = receipts

    def __repr__(self):
        return (
            'OfflineResult(first=%r, last=%r, first_range=%r, '
            'last_range=%r)' % (
                self.first, self.last, self.first_range, self.last_range))


class OfflineCrossCheck(object):
    """
    Offline cross-check of find/rfind lookups against partial source bytes.

    Feed :class:`OfflineFragment` instances covering the released regions of
    the original source (unreleased offsets are simply absent), then call
    :meth:`verify` with the needle text, a half-open search range, and any
    legacy :class:`OfflineReceipt` instances. All reasoning uses the same
    byte-by-byte matching as ordinary ``find`` and ``rfind``: a candidate
    position only matches when every needle byte is either known and equal or
    still undisclosed.

    The same undisclosed source byte must take one actual value across every
    receipt. Where receipts force different values the offending receipt
    numbers and original offsets are reported via
    :class:`CompoundFileOfflineError`.
    """

    def __init__(self, fragments=None):
        self._bytes = {}
        if fragments is not None:
            for fragment in fragments:
                self.add(fragment)

    def add(self, fragment):
        """
        Merge *fragment* into the shared view of the source.

        Released bytes are taken in original order; overlapping regions are
        read only once. Conflicting values for an already known offset raise
        :class:`CompoundFileOfflineError`.
        """
        for index, value in enumerate(fragment.data):
            if value is None:
                continue
            offset = fragment.start + index
            existing = self._bytes.get(offset)
            if existing is not None and existing != value:
                raise CompoundFileOfflineError(
                        'conflicting released bytes at original offset %d: '
                        '%02x != %02x' % (offset, existing, value))
            self._bytes[offset] = value
        return self

    def _match(self, needle, pos):
        """
        Check *needle* starting at *pos* using ordinary byte matching.

        Return a mapping of the undisclosed offsets the match forces to the
        required values, or ``None`` when a released byte already rules the
        match out -- including matches that cross an undisclosed region but
        disagree on a released byte.
        """
        constraints = {}
        for index, wanted in enumerate(needle):
            offset = pos + index
            actual = self._bytes.get(offset)
            if actual is None:
                if constraints.get(offset, wanted) != wanted:
                    return None
                constraints[offset] = wanted
            elif actual != wanted:
                return None
        return constraints

    def _candidates(self, needle, start, stop):
        """
        Yield ``(position, constraints)`` for every match of *needle* the
        released bytes admit within the half-open range [start, stop).
        """
        if stop - start < len(needle):
            return
        for pos in range(start, stop - len(needle) + 1):
            constraints = self._match(needle, pos)
            if constraints is not None:
                yield pos, constraints

    @staticmethod
    def _compatible(constraints, fixed):
        """
        Return whether forced bytes agree with the *fixed* assignment of
        undisclosed offsets.
        """
        for offset, wanted in constraints.items():
            if fixed.get(offset, wanted) != wanted:
                return False
        return True

    @staticmethod
    def _entailed(constraints, fixed):
        """
        Return whether the match is unavoidable: every undisclosed offset it
        touches is already fixed to its required value.
        """
        return all(
                offset in fixed and fixed[offset] == wanted
                for offset, wanted in constraints.items())

    def _receipt_options(self, needle, receipt):
        """
        Return the ``(position, constraints)`` pairs that could satisfy
        *receipt* within its own search range.
        """
        options = list(self._candidates(
                needle, receipt.start, receipt.stop))
        if receipt.position is not None:
            options = [
                    (pos, constraints)
                    for pos, constraints in options
                    if pos == receipt.position]
        return options

    def _scenarios(self, needle, receipts):
        """
        Enumerate assignments of undisclosed bytes consistent with all
        receipts by backtracking over each receipt's options.

        Each yielded scenario is a ``(chosen, values)`` pair: *chosen* maps
        receipt identifiers to the match position they take, while *values*
        fixes the single byte value of every constrained offset. A branch is
        pruned as soon as an option forces an offset to disagree with the
        value another receipt already requires -- the single-value rule for
        unseen source bytes.
        """
        def recurse(index, values, chosen):
            if index == len(receipts):
                yield dict(chosen), dict(values)
                return
            receipt = receipts[index]
            for pos, constraints in self._receipt_options(needle, receipt):
                if not self._compatible(constraints, values):
                    continue
                merged = dict(values)
                merged.update(constraints)
                if receipt.position is not None and not self._side_valid(
                        needle, receipt, pos, merged):
                    continue
                chosen[receipt.ident] = pos
                for scenario in recurse(index + 1, merged, chosen):
                    yield scenario
                del chosen[receipt.ident]
        for scenario in recurse(0, {}, {}):
            yield scenario

    def _side_valid(self, needle, receipt, position, values):
        """
        Check the find/rfind extremum claim for the match at *position* under
        one full assignment: an earlier (find) or later (rfind) candidate must
        not be entailed by the fixed bytes.
        """
        if receipt.side == 'first':
            rivals = self._candidates(
                    needle, receipt.start, position)
        else:
            rivals = self._candidates(
                    needle, position + 1, receipt.stop)
        return not any(
                self._entailed(constraints, values)
                for pos, constraints in rivals)

    def verify(self, needle, start, stop, receipts=None):
        """
        Cross-check lookups of *needle* within the half-open range [start,
        stop).

        *needle* is the byte text ordinary ``find``/``rfind`` matched against;
        *receipts* is an optional iterable of legacy :class:`OfflineReceipt`
        records. The returned :class:`OfflineResult` gives the first and last
        positions determined outright, the ranges still possible, and the
        values forced on undisclosed offsets.

        Raises :class:`CompoundFileOfflineError` when the receipts cannot hold
        simultaneously, naming the receipt numbers and original offsets
        involved.
        """
        if not isinstance(needle, bytes):
            raise TypeError('needle must be bytes')
        if len(needle) == 0:
            raise ValueError('needle must not be empty')
        if not (0 <= start <= stop):
            raise ValueError('invalid search range [%d, %d)' % (start, stop))
        receipts = list(receipts or ())
        idents = [receipt.ident for receipt in receipts]
        if len(set(idents)) != len(idents):
            raise ValueError('receipt identifiers must be unique')
        for receipt in receipts:
            if not self._receipt_options(needle, receipt):
                raise CompoundFileOfflineError(
                        'receipt %s cannot be satisfied: no possible match '
                        'for %r within [%d, %d)' % (
                            receipt.ident, needle,
                            receipt.start, receipt.stop))

        scenarios = [
                (chosen, values)
                for chosen, values in self._scenarios(needle, receipts)
                if all(receipt.position is None or self._side_valid(
                            needle, receipt, chosen[receipt.ident], values)
                       for receipt in receipts)]
        if not scenarios:
            bad_receipts, bad_offsets = self._conflicts(needle, receipts)
            receipt_nums = ', '.join(
                    str(ident) for ident in sorted(bad_receipts))
            offset_nums = ', '.join(
                    str(offset) for offset in sorted(bad_offsets))
            raise CompoundFileOfflineError(
                    'receipts %s cannot hold simultaneously; original '
                    'offsets in dispute: %s' % (receipt_nums, offset_nums))

        query = list(self._candidates(needle, start, stop))
        needle_len = len(needle)
        first_positions = set()
        last_positions = set()
        receipt_positions = dict((ident, set()) for ident in idents)
        forced_sets = {}
        presence = {}
        for chosen, values in scenarios:
            feasible = [
                    (pos, constraints)
                    for pos, constraints in query
                    if self._compatible(constraints, values)]
            first_positions.update(self._possible_extremes(
                    feasible, values, needle_len, True))
            last_positions.update(self._possible_extremes(
                    feasible, values, needle_len, False))
            for ident in idents:
                if ident in chosen:
                    receipt_positions[ident].add(chosen[ident])
            for offset, value in values.items():
                forced_sets.setdefault(offset, set()).add(value)
                presence[offset] = presence.get(offset, 0) + 1

        scenario_count = len(scenarios)
        forced = dict(
                (offset, next(iter(values)))
                for offset, values in forced_sets.items()
                if len(values) == 1 and presence[offset] == scenario_count)
        receipt_ranges = dict(
                (ident, _to_ranges(positions))
                for ident, positions in receipt_positions.items()
                if positions)

        if len(first_positions) == 1:
            first = next(iter(first_positions))
        else:
            first = None
        if len(last_positions) == 1:
            last = next(iter(last_positions))
        else:
            last = None

        return OfflineResult(
                needle=needle, start=start, stop=stop,
                first=first, last=last,
                first_range=_to_ranges(first_positions),
                last_range=_to_ranges(last_positions),
                forced=forced, receipts=receipt_ranges)

    def _possible_extremes(self, query, fixed, needle_len, first):
        """
        Return the positions that can still be the extreme match under one
        assignment of *fixed* bytes.

        A candidate *p* is excluded only when another feasible candidate is
        guaranteed to lie before (or after) it. Candidates whose every byte is
        fixed are unavoidable anywhere; other candidates only constrain
        candidates within needle length, because matches farther apart touch
        disjoint free bytes. The scan is linear in the candidates times the
        needle length.
        """
        entailed_flags = [
                self._entailed(constraints, fixed)
                for pos, constraints in query]
        entailed_before = []
        seen = False
        for flag in entailed_flags:
            entailed_before.append(seen)
            seen = seen or flag
        entailed_after = []
        seen = False
        for flag in reversed(entailed_flags):
            entailed_after.append(seen)
            seen = seen or flag
        entailed_after.reverse()

        result = []
        for index, (pos, constraints) in enumerate(query):
            if first:
                if entailed_before[index]:
                    continue
                window = query[max(0, index - needle_len + 1):index]
            else:
                if entailed_after[index]:
                    continue
                window = query[index + 1:index + needle_len]
            assumed = dict(fixed)
            assumed.update(constraints)
            if any(self._entailed(rival_constraints, assumed)
                    for rival_pos, rival_constraints in window):
                continue
            result.append(pos)
        return result

    def _conflicts(self, needle, receipts):
        """
        Trace the receipts and original offsets behind an unsatisfiable
        combination from the byte values each receipt's options could force.
        """
        table = {}
        for receipt in receipts:
            for pos, constraints in self._receipt_options(needle, receipt):
                for offset, value in constraints.items():
                    table.setdefault(offset, {}) \
                            .setdefault(receipt.ident, set()).add(value)
        bad_receipts = set()
        bad_offsets = set()
        for offset, per_receipt in table.items():
            allowed = list(per_receipt.values())
            if allowed and not set.intersection(*allowed):
                bad_offsets.add(offset)
                bad_receipts.update(per_receipt)
        if not bad_receipts:
            bad_receipts = set(receipt.ident for receipt in receipts)
            bad_offsets = set(table)
        return bad_receipts, bad_offsets


def offline_check(needle, start, stop, fragments, receipts=None):
    """
    One-call convenience wrapper around :class:`OfflineCrossCheck`.

    Merge *fragments* once (overlaps are read only once), then verify lookups
    of *needle* within [start, stop) against the optional legacy *receipts*,
    returning an :class:`OfflineResult`.
    """
    return OfflineCrossCheck(fragments).verify(needle, start, stop, receipts)

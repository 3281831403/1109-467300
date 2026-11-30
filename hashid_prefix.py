"""Prefix queries over single-number Hashids labels.

A warehouse batch prints one non-negative integer ``n`` per label using one
fixed Hashids parameter set (alphabet, salt, minimum length).  Labels are
always matched against the *full printed string* produced by the original
parameters -- guard and padding characters are never stripped before the
comparison.

The engine never generates a label for every number in a range.  For a single
number the Hashids encoding has this shape::

    core(n) = lottery(n) + base_b(n)

where ``lottery`` and the working base-``b`` alphabet depend only on
``n % 100`` (the single-number ``values_hash``).  Everything before the
minimum-length padding is therefore periodic with period 100, and the body is
an ordinary base-``b`` numeral, so prefix hits can be counted and selected by
residue and digit-prefix interval arithmetic.  Guard/padding only appears when
the core is shorter than ``min_length``; that region is a bounded prefix of the
integers and is checked with the exact label.
"""

from hashids import Hashids, _reorder, _hash

DEFAULT_ALPHABET = Hashids.ALPHABET
_PERIOD = 100


def _count_residues_up_to(x, residue):
    """Count non-negative ``n <= x`` with ``n % 100 == residue``."""
    if x < residue:
        return 0
    return (x - residue) // _PERIOD + 1


def _count_residues_in(low, high, residue):
    """Count ``n`` in the closed interval ``[low, high]`` with the residue."""
    if low > high:
        return 0
    return (_count_residues_up_to(high, residue)
            - _count_residues_up_to(low - 1, residue))


class BatchRule:
    """Reusable, precomputed rules for one batch's Hashids parameter set."""

    def __init__(self, salt="", min_length=0, alphabet=DEFAULT_ALPHABET):
        native = Hashids(salt=salt, min_length=min_length, alphabet=alphabet)
        self.salt = salt
        self.min_length = max(int(min_length), 0)
        self.alphabet = alphabet
        # Alphabet after the constructor removed separators/guards and shuffled.
        self.base = native._alphabet
        self.guards = native._guards
        self.separators = native._separators
        self.base_size = len(self.base)
        self._native = native
        self._states = {}
        self.lottery_by_residue = {}
        for residue in range(_PERIOD):
            lottery, _ = self._state(residue)
            self.lottery_by_residue[residue] = lottery
        # n < pad_boundary produces a core shorter than min_length and thus a
        # guard/padded label; n >= pad_boundary is the bare core. Exact.
        ml = self.min_length
        self.pad_boundary = self.base_size ** (ml - 2) if ml >= 3 else 0

    def _state(self, residue):
        """Return (lottery char, working alphabet) for a residue class."""
        state = self._states.get(residue)
        if state is None:
            alphabet = self.base
            lottery = alphabet[residue % self.base_size]
            alphabet_salt = (lottery + self.salt + alphabet)[:self.base_size]
            working = _reorder(alphabet, alphabet_salt)
            state = (lottery, working)
            self._states[residue] = state
        return state

    # -- labels -----------------------------------------------------------

    def core(self, number):
        """Bare label before any minimum-length guard/padding."""
        lottery, working = self._state(number % _PERIOD)
        return lottery + _hash(number, working)

    def label(self, number):
        """Full printed label, mirroring Hashids._encode for one number."""
        core = self.core(number)
        if len(core) >= self.min_length:
            return core
        return self._ensure_length(core, number)

    def native_label(self, number):
        """The library's own encode, used as the acceptance oracle."""
        return self._native.encode(number)

    def _ensure_length(self, core, number):
        min_length = self.min_length
        guards = self.guards
        values_hash = number % _PERIOD
        encoded = core
        guard_index = (values_hash + ord(encoded[0])) % len(guards)
        encoded = guards[guard_index] + encoded
        if len(encoded) < min_length:
            guard_index = (values_hash + ord(encoded[2])) % len(guards)
            encoded += guards[guard_index]
        _, working = self._state(number % _PERIOD)
        split_at = self.base_size // 2
        alphabet = working
        while len(encoded) < min_length:
            alphabet = _reorder(alphabet, alphabet)
            encoded = alphabet[split_at:] + encoded + alphabet[:split_at]
            excess = len(encoded) - min_length
            if excess > 0:
                from_index = excess // 2
                encoded = encoded[from_index:from_index + min_length]
        return encoded

    # -- digit-prefix intervals ------------------------------------------

    def _hash_prefix_intervals(self, residue, body_prefix, high):
        """Numeric intervals whose base-b hash starts with ``body_prefix``.

        The body uses the working alphabet of ``residue``.  A base-b numeral
        with leading digit value ``value`` (``h`` digits) and total length
        ``h + e`` occupies ``[value*b**e, (value+1)*b**e)``.
        """
        if body_prefix == "":
            return [(0, high)]
        _, working = self._state(residue)
        digits = []
        for char in body_prefix:
            index = working.find(char)
            if index < 0:
                return []
            digits.append(index)
        if digits[0] == 0:
            # A positive numeral never starts with the zero digit.  The only
            # zero-leading label is n == 0, handled explicitly by the caller.
            return []
        value = 0
        for digit in digits:
            value = value * self.base_size + digit
        intervals = []
        exponent = 0
        while True:
            span = self.base_size ** exponent
            low = value * span
            if low > high:
                break
            intervals.append((low, min((value + 1) * span - 1, high)))
            exponent += 1
        return intervals

    # -- counting ---------------------------------------------------------

    def _natural_count(self, low, high, prefix):
        if low > high:
            return 0
        if prefix == "":
            return high - low + 1
        target = prefix[0]
        body_prefix = prefix[1:]
        total = 0
        zero_leading = False
        if body_prefix:
            _, working = self._state(0)
            zero_leading = working.find(body_prefix[0]) == 0
        for residue, lottery in self.lottery_by_residue.items():
            if lottery != target:
                continue
            for interval_low, interval_high in \
                    self._hash_prefix_intervals(residue, body_prefix, high):
                clipped_low = max(interval_low, low)
                clipped_high = min(interval_high, high)
                total += _count_residues_in(
                    clipped_low, clipped_high, residue)
        # Explicit handling of n == 0 for zero-leading body prefixes.
        if zero_leading and low <= 0 <= high and self.core(0).startswith(prefix):
            total += 1
        return total

    def _padded_hits(self, low, high, prefix):
        """Exact hits inside the bounded guard/padded region."""
        boundary = self.pad_boundary
        if boundary <= 0:
            return []
        clipped_low = max(low, 0)
        clipped_high = min(high, boundary - 1)
        return [number for number in range(clipped_low, clipped_high + 1)
                if self.label(number).startswith(prefix)]

    def count(self, low, high, prefix):
        """Number of hits for the half-open integer window ``[low, high)``."""
        upper = high - 1
        if low > upper:
            return 0
        total = len(self._padded_hits(low, upper, prefix))
        natural_low = max(low, self.pad_boundary)
        total += self._natural_count(natural_low, upper, prefix)
        return total

    def _count_at_most(self, start, x, prefix):
        return self.count(start, x + 1, prefix)

    def kth(self, low, high, prefix, k):
        """Return the ``k``-th hit (1-based, numeric order) or ``None``."""
        if k < 1 or k > self.count(low, high, prefix):
            return None
        left, right = low, high - 1
        while left < right:
            mid = (left + right) // 2
            if self._count_at_most(low, mid, prefix) >= k:
                right = mid
            else:
                left = mid + 1
        return left

    def earliest(self, low, high, prefix):
        """Smallest matching warehouse number, or ``None``."""
        return self.kth(low, high, prefix, 1)

    # -- listing (small or sparse windows) --------------------------------

    def list_hits(self, low, high, prefix, limit=None):
        """Materialize hit numbers, sorted, optionally capped at ``limit``."""
        upper = high - 1
        numbers = set(self._padded_hits(low, upper, prefix))
        natural_low = max(low, self.pad_boundary)
        if natural_low <= upper:
            if prefix == "":
                candidates = range(natural_low, upper + 1)
                for number in candidates:
                    numbers.add(number)
                    if limit is not None and len(numbers) >= limit:
                        return sorted(numbers)[:limit]
            else:
                target = prefix[0]
                for residue, lottery in self.lottery_by_residue.items():
                    if lottery != target:
                        continue
                    intervals = self._hash_prefix_intervals(
                        residue, prefix[1:], upper)
                    for interval_low, interval_high in intervals:
                        clipped_low = max(interval_low, natural_low)
                        clipped_high = min(interval_high, upper)
                        if clipped_low > clipped_high:
                            continue
                        number = clipped_low + (
                            (residue - clipped_low) % _PERIOD)
                        while number <= clipped_high:
                            if self.core(number).startswith(prefix):
                                numbers.add(number)
                            number += _PERIOD
                # n == 0 with a zero-leading body prefix (interval arithmetic
                # excludes the leading-zero numeral, so add it explicitly).
                if natural_low <= 0 and self.core(0).startswith(prefix):
                    numbers.add(0)
        ordered = sorted(numbers)
        return ordered if limit is None else ordered[:limit]


class Warehouse:
    """Batches from all shifts, deduping the same ticket under the same params.

    Ranges are half-open ``[low, high)``.  Two incoming piles that share one
    parameter set and overlap on the same actual ticket number count that
    ticket only once; a pile printed with different parameters is always a
    separate receipt, even for an identical number.
    """

    def __init__(self):
        self._groups = {}

    @staticmethod
    def _key(rule):
        return rule.salt, rule.min_length, rule.alphabet

    def add_batch(self, batch_id, rule, low, high):
        key = self._key(rule)
        group = self._groups.setdefault(
            key, {"rule": rule, "intervals": [], "ids": []})
        group["intervals"].append((low, high))
        group["ids"].append(batch_id)

    def _merged(self):
        result = []
        for key, group in self._groups.items():
            merged = []
            for low, high in sorted(group["intervals"]):
                if merged and low <= merged[-1][1]:
                    merged[-1] = (merged[-1][0], max(merged[-1][1], high))
                else:
                    merged.append((low, high))
            result.append((key, group["rule"], merged, sorted(group["ids"])))
        result.sort(key=lambda item: str(item[0]))
        return result

    def count(self, prefix):
        return sum(rule.count(low, high, prefix)
                   for _, rule, intervals, _ in self._merged()
                   for low, high in intervals)

    def list_hits(self, prefix, limit=None):
        rows = []
        for key, rule, intervals, _ in self._merged():
            for low, high in intervals:
                for number in rule.list_hits(low, high, prefix, limit):
                    rows.append((number, key, rule.label(number)))
        rows.sort(key=lambda row: (row[0], str(row[1])))
        return rows if limit is None else rows[:limit]

    def kth(self, prefix, k):
        """Global ``k``-th hit ordered by number, then parameter set."""
        groups = self._merged()
        lowest = min(low for _, _, intervals, _ in groups
                     for low, _ in intervals)
        highest = max(high for _, _, intervals, _ in groups
                      for _, high in intervals)
        if k < 1 or k > self.count(prefix):
            return None

        def count_less_than(x):
            total = 0
            for _, rule, intervals, _ in groups:
                for low, high in intervals:
                    if low < x:
                        total += rule.count(low, min(high, x), prefix)
            return total

        left, right = lowest, highest - 1
        while left < right:
            mid = (left + right) // 2
            if count_less_than(mid + 1) >= k:
                right = mid
            else:
                left = mid + 1
        number = left
        offset = k - count_less_than(number) - 1
        at_number = []
        for key, rule, intervals, _ in groups:
            if any(low <= number < high for low, high in intervals) \
                    and rule.label(number).startswith(prefix):
                at_number.append((str(key), key, rule))
        at_number.sort()
        _, key, rule = at_number[offset]
        return number, key, rule.label(number)


def native_window_audit(rule, low, high):
    """Compare this engine's labels with the library's encode over a window."""
    for number in range(low, high):
        expected = rule.native_label(number)
        actual = rule.label(number)
        if actual != expected:
            raise AssertionError(
                "label mismatch at n=%d: engine=%r native=%r"
                % (number, actual, expected))
    return True


def brute_force_hits(rule, low, high, prefix):
    """Independent oracle: encode every number with the raw library."""
    native = Hashids(rule.salt, rule.min_length, rule.alphabet)
    return [number for number in range(low, high)
            if native.encode(number).startswith(prefix)]

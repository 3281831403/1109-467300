"""Exact time calibration and window queries for fault recordings.

Fault recordings can restart part-way through capture.  After a restart the
sample counter starts again, so counts are only meaningful *within* a segment.
Inside a segment, time is interpolated linearly between adjacent EBML ``Date``
anchors.  Anchors are read from ``DateElement`` objects, whose exact signed
nanosecond value is available through ``DateElement.nsValue``.

Some recording cards only state that their date value is accurate to within a
closed error interval.  An anchor references a :class:`Card`; every anchor
using that card shares the *same* error, including anchors in other restart
segments.  A card can be pinned to an exact value later without changing any
raw counts; all segments using it are then recalibrated together.

All calculations in this module use :class:`fractions.Fraction`, not
microsecond-rounded ``datetime`` values.  A query window is the UTC half-open
interval ``[start, end)``.

The central entry point is :class:`Recording`::

    rec = Recording([
        Segment(anchors=[Anchor(0, 0, card), Anchor(1, 1, card)],
                samples=[Sample(0)]),
    ])
    result = rec.query(startNs, endNs)
    result.possible          # samples that can be in the window
    result.definite          # samples that are always in the window
    result.minCount, result.maxCount
    result.maxWitness.cardOffsets   # a legal calibration

``start`` and ``end`` may be exact EBML nanosecond values, ``Fraction`` values,
or ``datetime`` objects.  ``datetime`` values are converted to exact
nanoseconds relative to the EBML epoch (2001-01-01T00:00:00 UTC).
"""
__author__ = "Mide Technology Corporation"

__all__ = ['Anchor', 'Card', 'FaultRecord', 'FaultRecording', 'InterpolationBasis',
           'QueryResult', 'Recording', 'Sample', 'SampleStatus', 'Segment',
           'Witness', 'anchorFromElement', 'toNanoseconds']

from bisect import bisect_left
from datetime import datetime, timedelta, timezone
from fractions import Fraction
import numbers
from typing import Any, Iterable, List, Optional, Sequence, Tuple, Union

from .core import DateElement

# ==============================================================================
# Time values
# ==============================================================================

# EBML dates count nanoseconds from 2001-01-01T00:00:00 UTC.
EBML_EPOCH = datetime(2001, 1, 1, tzinfo=None)
_NANOSECONDS = 1000000000


def _fraction(value: Any) -> Fraction:
    """ Convert a number to an exact `Fraction`.

        Floats are converted through their decimal representation so values
        such as ``0.1`` mean one tenth rather than their binary approximation.
    """
    if isinstance(value, Fraction):
        return value
    if isinstance(value, bool):
        raise TypeError("Boolean values are not valid time or count values")
    if isinstance(value, numbers.Integral):
        return Fraction(int(value))
    if isinstance(value, float):
        return Fraction(str(value))
    if isinstance(value, str):
        return Fraction(value)
    raise TypeError("Cannot convert %r to an exact value" % (value,))


def toNanoseconds(value: Any) -> Fraction:
    """ Convert a UTC time to exact nanoseconds since 2001-01-01T00:00:00 UTC.

        ``int``, ``float``, ``Fraction`` and numeric strings are interpreted as
        EBML nanoseconds.  ``datetime`` values (naive or timezone-aware) are
        converted to UTC.  ``timedelta`` values are also accepted.
    """
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            value = value.astimezone(timezone.utc).replace(tzinfo=None)
        delta = value - EBML_EPOCH
        return ((_fraction(delta.days) * 86400 + delta.seconds) * _NANOSECONDS +
                delta.microseconds * 1000)
    if isinstance(value, timedelta):
        return ((_fraction(value.days) * 86400 + value.seconds) * _NANOSECONDS +
                value.microseconds * 1000)
    if isinstance(value, DateElement):
        return _fraction(value.nsValue)
    return _fraction(value)


def _number(value: Fraction) -> Union[int, Fraction]:
    """ Return an integer when an exact Fraction has an integral value. """
    if value.denominator == 1:
        return value.numerator
    return value


def _datetime(nanoseconds: Fraction) -> datetime:
    """ Convert exact EBML nanoseconds to a (microsecond) `datetime`.

        This is provided for display only; internal comparisons stay exact.
    """
    return EBML_EPOCH + timedelta(microseconds=nanoseconds // 1000)


# ==============================================================================
# Linear expressions in card errors
# ==============================================================================

class _Expr(object):
    """ An exact linear expression ``constant + sum(coef * cardError)``. """

    __slots__ = ('constant', 'coeffs')

    def __init__(self, constant=0, coeffs=None):
        self.constant = _fraction(constant)
        self.coeffs = {} if coeffs is None else dict(coeffs)

    def copy(self):
        return _Expr(self.constant, self.coeffs)

    def add(self, other, factor=1):
        other = _asExpr(other)
        factor = _fraction(factor)
        self.constant += other.constant * factor
        for key, value in other.coeffs.items():
            self.coeffs[key] = self.coeffs.get(key, Fraction(0)) + value * factor
            if self.coeffs[key] == 0:
                del self.coeffs[key]
        return self

    def __add__(self, other):
        return self.copy().add(other)

    def __sub__(self, other):
        return self.copy().add(other, -1)

    def __mul__(self, factor):
        return _Expr(self.constant * factor,
                     {k: v * factor for k, v in self.coeffs.items()})

    __rmul__ = __mul__

    def __neg__(self):
        return self * -1

    def evaluate(self, errors):
        result = self.constant
        for key, coefficient in self.coeffs.items():
            result += coefficient * errors[key]
        return result

    def __repr__(self):
        return "_Expr(%s, %r)" % (self.constant, self.coeffs)


def _asExpr(value) -> _Expr:
    if isinstance(value, _Expr):
        return value
    if isinstance(value, (int, float, Fraction)):
        return _Expr(value)
    return _Expr(0, value)


# ==============================================================================
# Cards, anchors, samples, and segments
# ==============================================================================

class Card(object):
    """ A recording card and the uncertainty of its date values.

        The card's true date error is a single value ``e`` in the closed
        interval ``[low, high]``.  Every anchor using this card adds the same
        ``e`` to its raw date.  ``Card(exact=value)`` or `setExact()` pins the
        error to one value.  Cards default to exact zero error.

        :param name: Optional identifier used to recognize the same card in
            different segments.  Cards with the same name are treated as one.
        :param error: A number (exact error) or a two-item ``(low, high)``
            interval.
        :param interval: A two-item ``(low, high)`` interval.
        :param low: Lower bound of the error interval.
        :param high: Upper bound of the error interval.
        :param exact: Exact error value; equivalent to ``low == high``.
    """

    def __init__(self,
                 name: Optional[str] = None,
                 error=None,
                 interval=None,
                 low=None,
                 high=None,
                 exact=None,
                 **kwargs):
        if 'value' in kwargs and exact is None:
            exact = kwargs.pop('value')
        if 'offset' in kwargs and exact is None:
            exact = kwargs.pop('offset')
        if kwargs:
            raise TypeError("Unexpected Card arguments: %s" % sorted(kwargs))

        if name is not None and not isinstance(name, str):
            # Permit Card((low, high)) and Card((low, high), name=...)
            if error is None and interval is None and exact is None:
                if isinstance(name, (tuple, list)) and len(name) == 2:
                    interval = name
                    name = None

        self.name = name
        self._low = Fraction(0)
        self._high = Fraction(0)

        if exact is not None:
            self.setExact(exact)
        elif interval is not None:
            if len(interval) != 2:
                raise ValueError("Card interval must have two values")
            self.setInterval(interval[0], interval[1])
        elif isinstance(error, (tuple, list)):
            if len(error) != 2:
                raise ValueError("Card error interval must have two values")
            self.setInterval(error[0], error[1])
        elif error is not None:
            self.setExact(error)
        elif low is not None or high is not None:
            self.setInterval(0 if low is None else low,
                             0 if high is None else high)

    @property
    def key(self):
        """ The identity used to share one error among anchors. """
        return self.name if self.name is not None else self

    @property
    def low(self) -> Fraction:
        return self._low

    @property
    def high(self) -> Fraction:
        return self._high

    @property
    def errorInterval(self) -> Tuple[Fraction, Fraction]:
        return (self._low, self._high)

    interval = errorInterval

    @property
    def exactValue(self) -> Optional[Fraction]:
        return self._low if self._low == self._high else None

    @property
    def isExact(self) -> bool:
        return self._low == self._high

    def setInterval(self, low, high):
        """ Set the closed interval of possible card errors. """
        low = _fraction(low)
        high = _fraction(high)
        if low > high:
            raise ValueError("Card error interval lower bound exceeds upper bound")
        self._low = low
        self._high = high
        return self

    def setExact(self, value):
        """ Pin this card's error to an exact value. """
        value = _fraction(value)
        self._low = self._high = value
        return self

    # Common alternative spellings.
    pin = setExact
    setExactValue = setExact
    setErrorInterval = setInterval

    def __repr__(self):
        if self.isExact:
            return "<Card %r exact=%s>" % (self.name, _number(self._low))
        return "<Card %r error=[%s, %s]>" % (
            self.name, _number(self._low), _number(self._high))


class Anchor(object):
    """ An EBML ``Date`` anchor and the raw sample count it belongs to.

        The anchor's uncorrected date is ``date`` (exact nanoseconds since the
        EBML epoch).  Its actual time is ``date + card.error``.

        :param count: Raw counter value at this anchor.
        :param date: EBML date value.  May be an integer/Fraction of
            nanoseconds, a `datetime`, or a `DateElement` (the exact
            `DateElement.nsValue` is used).
        :param card: The `Card` whose error applies to this date.
        :param source: Optional source EBML element for verification output.
    """

    def __init__(self,
                 count,
                 date=None,
                 card: Optional[Card] = None,
                 source=None,
                 *,
                 rawCount=None,
                 utc=None,
                 ns=None,
                 dateNs=None,
                 sourceElement=None,
                 dateElement=None,
                 **kwargs):
        if rawCount is not None:
            count = rawCount
        if ns is not None:
            date = ns
        if utc is not None:
            date = utc
        if dateNs is not None:
            date = dateNs
        if dateElement is not None:
            date = dateElement
        if sourceElement is not None:
            source = sourceElement
        if kwargs:
            raise TypeError("Unexpected Anchor arguments: %s" % sorted(kwargs))

        if count is None:
            raise TypeError("Anchor requires a raw count")
        if date is None:
            raise TypeError("Anchor requires a date")

        self.count = _fraction(count)
        self.rawCount = self.count
        self.date = toNanoseconds(date)
        self.dateNs = self.date
        self.card = card if card is not None else Card()
        self.source = source
        self.sourceElement = source

    @classmethod
    def fromElement(cls, element, count, card=None, sourceElement=None):
        """ Create an anchor from a `DateElement`.

            :param element: An EBML `DateElement` (or any object with an
                ``nsValue`` or integer ``value``).
            :param count: Raw count corresponding to the date element.
            :param card: The card whose error applies to this date.
            :param sourceElement: Source element to retain for verification;
                defaults to ``element``.
        """
        if hasattr(element, 'nsValue'):
            date = element.nsValue
        elif isinstance(getattr(element, 'value', None), int):
            date = element.value
        else:
            raise TypeError("Element does not provide an exact EBML date value")
        return cls(count, date, card,
                   source=sourceElement if sourceElement is not None else element)

    @property
    def timeExpr(self) -> _Expr:
        return _Expr(self.date, {self.card.key: Fraction(1)})

    def correctedTime(self, errors) -> Fraction:
        return self.date + errors[self.card.key]

    def __repr__(self):
        return "<Anchor count=%s date=%s card=%r>" % (
            _number(self.count), _number(self.date), self.card)


def anchorFromElement(element, count, card=None, sourceElement=None) -> Anchor:
    """ Convenience wrapper for `Anchor.fromElement()`. """
    return Anchor.fromElement(element, count, card, sourceElement)


class Sample(object):
    """ A sample with a raw counter value inside one restart segment.

        ``source`` is retained for verification output.  It may be any object
        (typically the EBML element from which the sample was read); calling
        :meth:`Recording.verify` reports it back in the witness.
    """

    def __init__(self, count, source=None, name=None, segment=None, *,
                 rawCount=None, sourceElement=None, **kwargs):
        if rawCount is not None:
            count = rawCount
        if sourceElement is not None:
            source = sourceElement
        if kwargs:
            raise TypeError("Unexpected Sample arguments: %s" % sorted(kwargs))
        self.count = _fraction(count)
        self.rawCount = self.count
        self.source = source
        self.sourceElement = source
        self.name = name
        self.segment = segment

    @classmethod
    def fromElement(cls, count, element=None, name=None):
        """ Create a sample retaining an EBML source element. """
        return cls(count, source=element, name=name)

    def __repr__(self):
        return "<Sample %r count=%s>" % (self.name, _number(self.count))


class InterpolationBasis(object):
    """ The exact interpolation used to place one sample on the UTC axis.

        ``left`` and ``right`` are adjacent anchors (or the same anchor when
        a segment declares an explicit slope).  ``fraction`` is
        ``(sample.count - left.count) / (right.count - left.count)``.  The
        exact time expression is available as ``timeExpr``.
    """

    __slots__ = ('sample', 'segment', 'left', 'right', 'fraction',
                 'timeExpr', 'slopeExpr')

    def __init__(self, sample, segment, left, right, fraction,
                 timeExpr, slopeExpr=None):
        self.sample = sample
        self.segment = segment
        self.left = left
        self.right = right
        self.fraction = fraction
        self.timeExpr = timeExpr
        self.slopeExpr = slopeExpr

    @property
    def count(self):
        return self.sample.count

    @property
    def leftCount(self):
        return self.left.count if self.left is not None else None

    @property
    def rightCount(self):
        return self.right.count if self.right is not None else None

    @property
    def sources(self):
        result = []
        for obj in (self.left, self.right, self.sample):
            source = getattr(obj, 'source', None)
            if source is not None:
                result.append(source)
        return result

    def evaluate(self, errors):
        return self.timeExpr.evaluate(errors)

    def asDict(self):
        return {
            'sample': self.sample,
            'segment': self.segment,
            'left': self.left,
            'right': self.right,
            'count': _number(self.count),
            'leftCount': (None if self.left is None
                          else _number(self.left.count)),
            'rightCount': (None if self.right is None
                           else _number(self.right.count)),
            'fraction': self.fraction,
            'timeExpr': self.timeExpr,
            'slope': self.slopeExpr,
            'sources': self.sources,
        }

    def __repr__(self):
        return "<InterpolationBasis sample=%r left=%r right=%r>" % (
            self.sample, self.left, self.right)


class Segment(object):
    """ One uninterrupted stretch of a fault recording.

        Counts are local to the segment and restart in the next segment.  The
        segment's anchors are sorted by count; each adjacent pair defines a
        linear time mapping.  A sample outside the anchor range is
        extrapolated from the nearest pair.

        :param anchors: `Anchor` objects (or ``(count, date[, card])`` tuples).
        :param samples: `Sample` objects (or raw count values).
        :param slope: Optional fixed slope in nanoseconds per count.  When
            omitted, slope is derived from the anchor dates.
    """

    def __init__(self,
                 anchors: Iterable = (),
                 samples: Iterable = (),
                 name: Optional[str] = None,
                 index: Optional[int] = None,
                 slope=None,
                 **kwargs):
        if 'anchorList' in kwargs:
            anchors = kwargs.pop('anchorList')
        if 'sampleList' in kwargs:
            samples = kwargs.pop('sampleList')
        if kwargs:
            raise TypeError("Unexpected Segment arguments: %s" % sorted(kwargs))

        self.name = name
        self.index = index
        self.declaredSlope = None if slope is None else _fraction(slope)
        self.rawAnchors = list(anchors)
        self.anchors = [self._makeAnchor(a) for a in anchors]
        self.anchors.sort(key=lambda a: a.count)
        self.samples = [self._makeSample(s) for s in samples]
        for sample in self.samples:
            sample.segment = self

        # Filled in by Recording.prepare().
        self.feasible = None
        self.conflict = None
        self.conflicts = []
        self._recording = None

    @staticmethod
    def _makeAnchor(value):
        if isinstance(value, Anchor):
            return value
        if isinstance(value, dict):
            return Anchor(**value)
        if isinstance(value, (tuple, list)):
            return Anchor(*value)
        raise TypeError("Invalid anchor: %r" % (value,))

    @staticmethod
    def _makeSample(value):
        if isinstance(value, Sample):
            return value
        if isinstance(value, dict):
            return Sample(**value)
        return Sample(value)

    @property
    def pairs(self):
        return list(zip(self.anchors, self.anchors[1:]))

    def addSample(self, sample):
        if not isinstance(sample, Sample):
            sample = Sample(sample)
        sample.segment = self
        self.samples.append(sample)
        return sample

    def addAnchor(self, anchor):
        if not isinstance(anchor, Anchor):
            anchor = self._makeAnchor(anchor)
        self.anchors.append(anchor)
        self.anchors.sort(key=lambda a: a.count)
        return anchor

    def _checkTopology(self):
        """ Basic count/slope checks that do not depend on card values. """
        if len(self.anchors) < 2 and self.declaredSlope is None:
            return "segment needs at least two anchors"
        for left, right in self.pairs:
            if right.count == left.count:
                return "anchors have duplicate count %s" % _number(left.count)
            if right.count < left.count:
                return "anchors are not ordered by count"
        return None

    def orderingConstraints(self):
        """ Strict constraints requiring corrected anchor times to increase. """
        result = []
        for left, right in self.pairs:
            # left.time < right.time  =>  left.time - right.time < 0
            result.append((left.timeExpr - right.timeExpr, True))
        return result

    def _pairFor(self, count):
        """ Return the adjacent anchors used for a sample count. """
        if not self.anchors:
            return (None, None)
        if len(self.anchors) == 1:
            return (self.anchors[0], None)

        if count <= self.anchors[0].count:
            return (self.anchors[0], self.anchors[1])
        if count >= self.anchors[-1].count:
            return (self.anchors[-2], self.anchors[-1])

        # bisect_left puts a count exactly on an interior anchor into the
        # pair ending at that anchor.  Both pairs give the same time there.
        i = bisect_left([a.count for a in self.anchors], count)
        if i <= 0:
            return (self.anchors[0], self.anchors[1])
        if i >= len(self.anchors):
            return (self.anchors[-2], self.anchors[-1])
        return (self.anchors[i - 1], self.anchors[i])

    def basisFor(self, sample: Sample) -> Optional[InterpolationBasis]:
        """ Return the exact interpolation basis for a sample. """
        left, right = self._pairFor(sample.count)

        if left is None:
            return None

        if self.declaredSlope is not None:
            # Use the nearest anchor at or before the sample.  This supports
            # recordings that carry an explicit slope rather than deriving it
            # from two dates.
            anchor = left
            for candidate in self.anchors:
                if candidate.count <= sample.count:
                    anchor = candidate
                else:
                    break
            expr = anchor.timeExpr + (sample.count - anchor.count) * self.declaredSlope
            return InterpolationBasis(sample, self, anchor, None,
                                      sample.count - anchor.count, expr,
                                      _Expr(self.declaredSlope))

        if right is None or right.count == left.count:
            return None

        span = right.count - left.count
        fraction = (sample.count - left.count) / span
        expr = left.timeExpr + (right.timeExpr - left.timeExpr) * fraction
        slope = (right.timeExpr - left.timeExpr) * (Fraction(1) / span)
        return InterpolationBasis(sample, self, left, right, fraction, expr, slope)

    def __repr__(self):
        return "<Segment %r anchors=%d samples=%d>" % (
            self.name, len(self.anchors), len(self.samples))


# ==============================================================================
# Exact linear programming
# ==============================================================================

class _LPResult(object):
    __slots__ = ('status', 'value', 'point')

    def __init__(self, status, value=None, point=None):
        self.status = status
        self.value = value
        self.point = point

    def __repr__(self):
        return "_LPResult(%r, %r)" % (self.status, self.value)


def _simplex(A, b, c):
    """ Solve ``max c*x subject to A*x <= b, x >= 0`` with exact arithmetic.

        This is the tableau simplex from KACTL, using `Fraction`.  It returns
        an `_LPResult` with status ``optimal``, ``infeasible`` or
        ``unbounded``.
    """
    m = len(A)
    n = len(c)
    if n == 0:
        for row, rhs in zip(A, b):
            if rhs < 0:
                return _LPResult('infeasible')
        return _LPResult('optimal', Fraction(0), [])
    if m == 0:
        if any(coef < 0 for coef in c):
            return _LPResult('unbounded')
        return _LPResult('optimal', Fraction(0), [Fraction(0)] * n)

    B = [n + i for i in range(m)]
    N = list(range(n)) + [-1]
    D = [[Fraction(0)] * (n + 2) for _ in range(m + 2)]

    for i in range(m):
        for j in range(n):
            D[i][j] = Fraction(A[i][j])
        D[i][n] = Fraction(-1)
        D[i][n + 1] = Fraction(b[i])
    for j in range(n):
        D[m][j] = -Fraction(c[j])
    D[m + 1][n] = Fraction(1)

    def pivot(r, s):
        inv = Fraction(1) / D[r][s]
        for i in range(m + 2):
            if i == r:
                continue
            factor = D[i][s] * inv
            if factor == 0:
                continue
            for j in range(n + 2):
                if j != s:
                    D[i][j] -= D[r][j] * factor
        for j in range(n + 2):
            if j != s:
                D[r][j] *= inv
        for i in range(m + 2):
            if i != r:
                D[i][s] *= -inv
        D[r][s] = inv
        B[r], N[s] = N[s], B[r]

    def run(phase):
        objectiveRow = m + 1 if phase == 1 else m
        while True:
            s = -1
            for j in range(n + 1):
                if phase == 2 and N[j] == -1:
                    continue
                if (s == -1 or D[objectiveRow][j] < D[objectiveRow][s] or
                        (D[objectiveRow][j] == D[objectiveRow][s] and N[j] < N[s])):
                    s = j
            if D[objectiveRow][s] >= 0:
                return True
            r = -1
            for i in range(m):
                if D[i][s] <= 0:
                    continue
                if r == -1:
                    r = i
                else:
                    lhs = D[i][n + 1] / D[i][s]
                    rhs = D[r][n + 1] / D[r][s]
                    if lhs < rhs or (lhs == rhs and B[i] < B[r]):
                        r = i
            if r == -1:
                return False
            pivot(r, s)

    r = 0
    for i in range(1, m):
        if D[i][n + 1] < D[r][n + 1]:
            r = i

    if D[r][n + 1] < 0:
        pivot(r, n)
        if not run(1):
            return _LPResult('infeasible')
        if D[m + 1][n + 1] < 0:
            return _LPResult('infeasible')
        if -1 in B:
            r = B.index(-1)
            s = -1
            for j in range(n + 1):
                if D[r][j] != 0:
                    s = j
                    break
            if s != -1:
                pivot(r, s)

    if not run(2):
        return _LPResult('unbounded')

    point = [Fraction(0)] * n
    for i in range(m):
        if 0 <= B[i] < n:
            point[B[i]] = D[i][n + 1]
    value = D[m][n + 1]
    return _LPResult('optimal', value, point)


class _Problem(object):
    """ A collection of exact linear constraints over card error variables. """

    def __init__(self, cards: Sequence[Tuple[Any, Card]]):
        self.cards = list(cards)
        self.constraints = []  # (constant, {key: coefficient}, strict)

    def add(self, expr, strict=False):
        """ Add ``expr <= 0`` (or ``expr < 0`` if strict). """
        if strict:
            # A strict inequality is only meaningful if it can hold with
            # positive margin; the solver handles it with a margin variable.
            if expr.coeffs:
                self.constraints.append((expr.constant, dict(expr.coeffs), True))
            elif expr.constant >= 0:
                self.constraints.append((expr.constant, {}, True))
            return
        self.constraints.append((expr.constant, dict(expr.coeffs), False))

    def solve(self):
        """ Solve feasibility, returning a point in card-error space.

            The result's ``point`` maps card keys to exact errors.  If there
            are strict constraints, their common margin is maximized; a
            positive optimum certifies strict feasibility.
        """
        keys = [key for key, _card in self.cards]
        index = {key: i for i, key in enumerate(keys)}
        lows = {key: card.low for key, card in self.cards}
        widths = [max(Fraction(0), card.high - card.low)
                  for _key, card in self.cards]

        n = len(keys)
        strictRows = []
        rows = []
        rhs = []

        for constant, coeffs, strict in self.constraints:
            row = [Fraction(0)] * n
            for key, coef in coeffs.items():
                if key not in index:
                    raise KeyError("Constraint references unknown card %r" % (key,))
                row[index[key]] = coef
            adjusted = constant + sum(coef * lows[key]
                                      for key, coef in coeffs.items())
            if strict:
                strictRows.append((row, adjusted))
            else:
                rows.append(row)
                rhs.append(-adjusted)

        # Card bounds: x_i <= width_i (x_i >= 0 is implicit in the solver).
        for i, width in enumerate(widths):
            row = [Fraction(0)] * n
            row[i] = Fraction(1)
            rows.append(row)
            rhs.append(width)

        if strictRows:
            # Add z >= 0, append +z to each strict row, and maximize z.
            # Every row must gain the extra z column.
            rows = [row + [Fraction(0)] for row in rows]
            for row, adjusted in strictRows:
                rows.append(row + [Fraction(1)])
                rhs.append(-adjusted)
            rows.append([Fraction(0)] * n + [Fraction(-1)])
            rhs.append(Fraction(0))  # z >= 0
            objective = [Fraction(0)] * n + [Fraction(1)]
        else:
            objective = [Fraction(0)] * n

        result = _simplex(rows, rhs, objective)
        if result.status != 'optimal':
            return result

        point = [Fraction(0)] * n
        for i, value in enumerate(result.point[:n]):
            point[i] = value
        errors = {key: lows[key] + point[i] for i, key in enumerate(keys)}

        if strictRows:
            margin = result.point[n] if len(result.point) > n else Fraction(0)
            if margin <= 0:
                return _LPResult('infeasible')
        else:
            margin = None

        return _LPResult('optimal', margin, errors)

    def feasible(self):
        result = self.solve()
        return result.status == 'optimal'


# ==============================================================================
# Query results
# ==============================================================================

class SampleStatus(object):
    """ What a query can say about one sample.

        :ivar sample: The sample.
        :ivar possible: Can be in the half-open window under some legal card
            calibration.
        :ivar definite: Is in the window under every legal calibration.
        :ivar possibleBefore: Can be strictly before the window.
        :ivar possibleAfter: Can be at or after the window's upper bound.
        :ivar reason: ``'ok'`` or an explanation for an unavailable sample.
    """

    __slots__ = ('sample', 'possible', 'definite', 'possibleBefore',
                 'possibleAfter', 'reason')

    def __init__(self, sample, possible=False, definite=False,
                 possibleBefore=False, possibleAfter=False, reason='ok'):
        self.sample = sample
        self.possible = possible
        self.definite = definite
        self.possibleBefore = possibleBefore
        self.possibleAfter = possibleAfter
        self.reason = reason

    @property
    def definiteIn(self):
        return self.definite

    @property
    def possibleIn(self):
        return self.possible

    def __bool__(self):
        return self.possible

    def __repr__(self):
        return "<SampleStatus sample=%r possible=%r definite=%r>" % (
            self.sample, self.possible, self.definite)


class Witness(object):
    """ A concrete, legal calibration and the samples it puts in a window.

        ``cardOffsets`` (also available as ``cardErrors``) contains one exact
        error value per card.  These values satisfy every card interval and
        every strict anchor-ordering constraint.  ``samples`` lists the
        samples inside the window; ``basis`` gives each sample's source
        elements and exact interpolation basis.
    """

    __slots__ = ('recording', 'cardOffsets', 'samples', 'window', 'basis',
                 'candidates', 'kind')

    def __init__(self, recording, cardOffsets, samples, window,
                 candidates=(), kind=None):
        self.recording = recording
        self.cardOffsets = dict(cardOffsets)
        self.samples = list(samples)
        self.window = window
        self.candidates = list(candidates)
        self.kind = kind
        self.basis = {}
        for sample in self.candidates:
            b = sample.segment.basisFor(sample) if sample.segment else None
            if b is not None:
                self.basis[sample] = b

    @property
    def cardErrors(self):
        return self.cardOffsets

    @property
    def offsets(self):
        return self.cardOffsets

    @property
    def sources(self):
        """ Source EBML elements of every anchor/sample used by the witness. """
        result = []
        seen = set()
        for sample in self.candidates:
            segment = sample.segment
            if segment is not None:
                for anchor in segment.anchors:
                    if anchor.source is not None and id(anchor.source) not in seen:
                        seen.add(id(anchor.source))
                        result.append(anchor.source)
            if sample.source is not None and id(sample.source) not in seen:
                seen.add(id(sample.source))
                result.append(sample.source)
        return result

    def timeOf(self, sample) -> Fraction:
        """ The sample's exact UTC nanoseconds under this witness. """
        segment = sample.segment
        if segment is None:
            raise ValueError("Sample has no segment")
        basis = self.basis.get(sample) or segment.basisFor(sample)
        return basis.evaluate(self.cardOffsets)

    def asDict(self):
        return {
            'kind': self.kind,
            'cardOffsets': {getattr(card, 'name', card): _number(value)
                            for card, value in self.cardOffsets.items()},
            'samples': self.samples,
            'times': {sample: self.timeOf(sample) for sample in self.candidates},
            'sources': self.sources,
            'basis': {sample: basis.asDict()
                      for sample, basis in self.basis.items()},
        }

    def __repr__(self):
        return "<Witness %s samples=%d offsets=%r>" % (
            self.kind, len(self.samples), self.cardOffsets)


class QueryResult(object):
    """ The result of querying a UTC half-open window.

        ``definite`` contains samples guaranteed to be in the window; they are
        a subset of ``possible``.  ``minCount``/``maxCount`` are the minimum
        and maximum numbers that can be inside *simultaneously* over all legal
        calibrations.  ``minWitness``/``maxWitness`` exhibit calibrations
        attaining those extrema.
    """

    def __init__(self, window, statuses, definite, possible,
                 minCount, maxCount, minWitness=None, maxWitness=None,
                 feasible=True, unavailable=()):
        self.window = window
        self.start, self.end = window
        self.statuses = statuses
        self.definite = definite
        self.possible = possible
        self.minCount = minCount
        self.maxCount = maxCount
        self.minWitness = minWitness
        self.maxWitness = maxWitness
        self.feasible = feasible
        self.unavailable = list(unavailable)

    @property
    def definitelyIn(self):
        return self.definite

    @property
    def possiblyIn(self):
        return self.possible

    @property
    def atLeast(self):
        return self.minCount

    @property
    def atMost(self):
        return self.maxCount

    @property
    def minimum(self):
        return self.minCount

    @property
    def maximum(self):
        return self.maxCount

    @property
    def minCertificate(self):
        return self.minWitness

    @property
    def maxCertificate(self):
        return self.maxWitness

    def status(self, sample) -> SampleStatus:
        return self.statuses[sample]

    def __contains__(self, sample):
        return sample in self.possible

    def __iter__(self):
        return iter(self.possible)

    def __bool__(self):
        return bool(self.possible)

    def __repr__(self):
        return "<QueryResult [%s, %s) definite=%d possible=%d min=%s max=%s>" % (
            self.start, self.end, len(self.definite), len(self.possible),
            self.minCount, self.maxCount)


# ==============================================================================
# Recording
# ==============================================================================

class Recording(object):
    """ A collection of restart segments and the cards their anchors use.

        :param segments: `Segment` objects.
        :param cards: Cards to pre-register.  Cards are also discovered from
            anchors.  Cards with the same name share one error variable.
    """

    def __init__(self, segments: Iterable = (), cards: Iterable = (),
                 name: Optional[str] = None, **kwargs):
        if 'sessions' in kwargs:
            segments = kwargs.pop('sessions')
        if kwargs:
            raise TypeError("Unexpected Recording arguments: %s" % sorted(kwargs))
        self.name = name
        self.segments: List[Segment] = []
        self.cards: List[Card] = []
        self._cardsByKey = {}
        self._revision = 0
        self._lastRecalculated = []
        for card in cards:
            self.addCard(card)
        for segment in segments:
            self.addSegment(segment)

    # -- construction -----------------------------------------------------
    def _canonicalCard(self, card) -> Card:
        if card is None:
            card = Card()
        elif isinstance(card, str):
            card = Card(card)
        elif not isinstance(card, Card):
            if isinstance(card, (tuple, list)) and len(card) == 2:
                card = Card(error=card)
            else:
                card = Card(card)

        key = card.key
        existing = self._cardsByKey.get(key)
        if existing is None:
            self._cardsByKey[key] = card
            self.cards.append(card)
            return card

        if existing is card:
            return existing

        # The same named card appeared twice.  Keep the existing object so
        # all anchors share one error; reject contradictory declared ranges.
        if (card.errorInterval != (Fraction(0), Fraction(0)) and
                card.errorInterval != existing.errorInterval):
            raise ValueError("Card %r has conflicting error intervals" %
                             (card.name,))
        return existing

    def addCard(self, card) -> Card:
        card = self._canonicalCard(card)
        self._revision += 1
        return card

    def addSegment(self, segment, index=None) -> Segment:
        if not isinstance(segment, Segment):
            raise TypeError("Recording segments must be Segment objects")
        if index is None:
            index = len(self.segments)
        if segment.index is None:
            segment.index = index
        for anchor in segment.anchors:
            anchor.card = self._canonicalCard(anchor.card)
        for sample in segment.samples:
            sample.segment = segment
        segment._recording = self
        self.segments.append(segment)
        self._revision += 1
        return segment

    # -- card calibration updates ----------------------------------------
    def getCard(self, card) -> Card:
        """ Return the canonical `Card` for a card object/name. """
        if isinstance(card, Card):
            key = card.key
        else:
            key = card
        try:
            return self._cardsByKey[key]
        except KeyError:
            if isinstance(card, str):
                return self.addCard(Card(card))
            raise

    def setCardExact(self, card, value) -> Card:
        """ Provide a card's exact error value and recalibrate its segments.

            Raw anchor and sample counts are never modified.  All segments
            that use this card are affected on the next query.  Returns the
            canonical card.
        """
        card = self.getCard(card)
        card.setExact(value)
        self._cardChanged(card)
        return card

    def setCardInterval(self, card, low, high) -> Card:
        """ Replace a card's closed error interval and recalibrate. """
        card = self.getCard(card)
        card.setInterval(low, high)
        self._cardChanged(card)
        return card

    def _cardChanged(self, card):
        self._revision += 1
        self._lastRecalculated = [
            segment for segment in self.segments
            if any(anchor.card is card for anchor in segment.anchors)]

    def recalculate(self):
        """ Invalidate derived calibration data after card changes.

            The calculation is exact and is recomputed lazily by `query()`;
            this method exists so callers can explicitly request a refresh.
            The returned list contains the segments that use a just-updated
            card (or all segments on an unconditional refresh).
        """
        self._revision += 1
        return self

    @property
    def lastRecalculated(self):
        return list(self._lastRecalculated)

    # Alternative spellings for updating cards.
    updateCardExact = setCardExact
    provideCardExact = setCardExact
    pinCard = setCardExact

    # -- calibration ------------------------------------------------------
    def _cardPairs(self):
        return [(card.key, card) for card in self.cards]

    def _baseProblem(self, segments=None):
        problem = _Problem(self._cardPairs())
        for segment in (self.segments if segments is None else segments):
            for expr, strict in segment.orderingConstraints():
                problem.add(expr, strict)
        return problem

    def _prepare(self):
        """ Determine segment feasibility and the common base problem. """
        feasibleSegments = []
        for segment in self.segments:
            topology = segment._checkTopology()
            if topology is not None:
                segment.feasible = False
                segment.conflict = topology
                segment.conflicts = []
                continue

            problem = self._baseProblem([segment])
            result = problem.solve()
            if result.status != 'optimal':
                segment.feasible = False
                segment.conflict = "anchor ordering is infeasible for these cards"
                segment.conflicts = [
                    (left, right) for left, right in segment.pairs
                    if (right.count <= left.count or
                        (left.card is right.card and
                         right.date <= left.date))]
                continue

            segment.feasible = True
            segment.conflict = None
            segment.conflicts = []
            feasibleSegments.append(segment)

        base = self._baseProblem(feasibleSegments)
        baseResult = base.solve()
        if baseResult.status != 'optimal':
            return feasibleSegments, None, baseResult

        return feasibleSegments, base, baseResult

    def _problemWithStatuses(self, statuses):
        """ Return a solved problem with ordering and query constraints.

        ``statuses`` items are ``(sample, mode)``; modes are ``in``,
        ``before`` and ``after``.  The half-open window means ``in`` uses
        ``time < end`` and ``after`` uses ``time >= end``.
        """
        feasibleSegments, base, baseResult = self._prepare()
        if base is None:
            return baseResult, None

        low, high = self._window
        for sample, mode in statuses:
            if sample.segment is None or not sample.segment.feasible:
                continue
            basis = sample.segment.basisFor(sample)
            if basis is None:
                base.add(_Expr(Fraction(1)), False)  # unsatisfiable
                continue
            t = basis.timeExpr
            if mode == 'in':
                base.add(_Expr(low) - t, False)       # t >= low
                base.add(t - _Expr(high), True)       # t < high
            elif mode == 'before':
                base.add(t - _Expr(low), True)        # t < low
            elif mode == 'after':
                base.add(_Expr(high) - t, False)      # t >= high
            else:
                raise ValueError("Unknown sample mode %r" % (mode,))

        return base.solve(), feasibleSegments

    def _allSamples(self, feasibleSegments):
        result = []
        for segment in feasibleSegments:
            result.extend(segment.samples)
        return result

    def _statusFor(self, sample):
        # A sample is possible in the window if at least one legal calibration
        # places it in [low, high).
        solve, _segments = self._problemWithStatuses([(sample, 'in')])
        possible = solve.status == 'optimal'

        # To be definitely in, it must be impossible to be before the window
        # or at/after its upper bound.
        before, _ = self._problemWithStatuses([(sample, 'before')])
        after, _ = self._problemWithStatuses([(sample, 'after')])
        possibleBefore = before.status == 'optimal'
        possibleAfter = after.status == 'optimal'
        definite = possible and not possibleBefore and not possibleAfter

        return SampleStatus(sample, possible, definite,
                            possibleBefore, possibleAfter)

    def _witness(self, point, feasibleSegments, kind):
        low, high = self._window
        errors = point
        inside = []
        candidates = self._allSamples(feasibleSegments)
        for sample in candidates:
            segment = sample.segment
            if segment is None or not segment.feasible:
                continue
            basis = segment.basisFor(sample)
            if basis is None:
                continue
            time = basis.evaluate(errors)
            if low <= time < high:
                inside.append(sample)
        return Witness(self, errors, inside, self._window,
                       candidates=candidates, kind=kind)

    # -- exact extrema -----------------------------------------------------
    def _hyperplanes(self, feasibleSegments):
        """ Linear equalities whose arrangement partitions calibration space.

        Sample times crossing ``low`` or ``high``, anchor-order boundaries,
        and card interval endpoints all belong here.
        """
        low, high = self._window
        result = []
        for segment in feasibleSegments:
            for sample in segment.samples:
                basis = segment.basisFor(sample)
                if basis is None:
                    continue
                expr = basis.timeExpr
                result.append((expr.constant - low, dict(expr.coeffs)))
                result.append((expr.constant - high, dict(expr.coeffs)))
            for left, right in segment.pairs:
                expr = right.timeExpr - left.timeExpr
                result.append((expr.constant, dict(expr.coeffs)))
        for card in self.cards:
            key = card.key
            result.append((-card.low, {key: Fraction(1)}))
            result.append((-card.high, {key: Fraction(1)}))
        return result

    def _countAt(self, point, feasibleSegments, kind):
        """ Check legality and build a witness for an exact calibration point. """
        for card in self.cards:
            value = point.get(card.key)
            if value is None or not (card.low <= value <= card.high):
                return None
        for segment in feasibleSegments:
            for left, right in segment.pairs:
                if not left.correctedTime(point) < right.correctedTime(point):
                    return None
        return self._witness(point, feasibleSegments, kind)

    def _linearSolve(self, rows, rhs, keys):
        """ Solve a small square exact linear system, or return None. """
        n = len(keys)
        matrix = []
        for row, value in zip(rows, rhs):
            matrix.append([row.get(key, Fraction(0)) for key in keys] +
                          [Fraction(value)])
        for col in range(n):
            pivot = None
            for r in range(col, n):
                if matrix[r][col] != 0:
                    pivot = r
                    break
            if pivot is None:
                return None
            matrix[col], matrix[pivot] = matrix[pivot], matrix[col]
            scale = matrix[col][col]
            matrix[col] = [v / scale for v in matrix[col]]
            for r in range(n):
                if r == col:
                    continue
                factor = matrix[r][col]
                if factor:
                    matrix[r] = [a - factor * b
                                 for a, b in zip(matrix[r], matrix[col])]
        result = {}
        for i, key in enumerate(keys):
            result[key] = matrix[i][n]
        return result

    def _solveExtrema(self, feasibleSegments, maximize):
        """ Find the exact extremal number of simultaneously in-window samples.

            The in-window count is piecewise constant in the card-error
            variables.  It changes only when a sample time crosses a window
            boundary or a segment's anchor order degenerates, so the extrema
            occur in cells of the arrangement of those exact hyperplanes
            inside the card-error box.

            For one card this is a one-dimensional interval sweep.  With more
            cards, an exact branch-and-bound over per-sample window statuses
            is used.
        """
        low, high = self._window
        samples = self._allSamples(feasibleSegments)
        kind = 'max' if maximize else 'min'
        if not samples:
            base = self._baseProblem(feasibleSegments).solve()
            if base.status != 'optimal':
                return None, None
            return 0, self._witness(base.point, feasibleSegments, kind)

        base = self._baseProblem(feasibleSegments).solve()
        if base.status != 'optimal':
            return None, None

        keys = [card.key for card in self.cards]

        if len(keys) == 1:
            return self._solveExtrema1D(feasibleSegments, maximize, kind)

        return self._solveExtremaBranch(feasibleSegments, maximize, kind)

    def _solveExtrema1D(self, feasibleSegments, maximize, kind):
        """ Exact extrema with one shared card error variable. """
        low, high = self._window
        card = self.cards[0]
        key = card.key
        critical = {card.low, card.high}
        for constant, coeffs in self._hyperplanes(feasibleSegments):
            coefficient = coeffs.get(key)
            if coefficient:
                value = -constant / coefficient
                if card.low <= value <= card.high:
                    critical.add(value)

        best = {'count': None, 'witness': None}

        def consider(value):
            witness = self._countAt({key: value}, feasibleSegments, kind)
            if witness is None:
                return
            count = len(witness.samples)
            if best['count'] is None:
                take = True
            else:
                take = count > best['count'] if maximize else count < best['count']
            if take:
                best['count'] = count
                best['witness'] = witness

        values = sorted(critical)
        for value in values:
            consider(value)
        for a, b in zip(values, values[1:]):
            if a < b:
                consider((a + b) / 2)

        return best['count'], best['witness']

    def _solveExtremaBranch(self, feasibleSegments, maximize, kind):
        """ Exact branch-and-bound over per-sample window status.

            Each sample takes one of the statuses ``in`` (``low <= t < high``),
            ``before`` (``t < low``) or ``after`` (``t >= high``).  A partial
            assignment is feasible if the exact LP with those statuses has a
            solution.  With one shared error variable per card, fixing
            statuses partitions the feasible region exactly, so the search is
            exhaustive and the LP relaxations provide safe bounds.
        """
        samples = self._allSamples(feasibleSegments)
        if not samples:
            base = self._baseProblem(feasibleSegments).solve()
            if base.status != 'optimal':
                return None, None
            return 0, self._witness(base.point, feasibleSegments, kind)

        # Determine which statuses each sample can take on its own.
        options = {}
        for sample in samples:
            modes = []
            for mode in ('in', 'before', 'after'):
                solve, _ = self._problemWithStatuses([(sample, mode)])
                if solve.status == 'optimal':
                    modes.append(mode)
            if not modes:
                return None, None
            options[sample] = modes

        best = {'count': None, 'witness': None}

        def evaluate(assignments):
            solve, _ = self._problemWithStatuses(assignments)
            if solve.status != 'optimal':
                return None
            witness = self._witness(solve.point, feasibleSegments, kind)
            count = len(witness.samples)
            if best['count'] is None:
                take = True
            else:
                take = count > best['count'] if maximize else count < best['count']
            if take:
                best['count'] = count
                best['witness'] = witness
            return witness

        def branch(assignments, assignedModes):
            if evaluate(assignments) is None:
                return

            forcedIn = 0
            assignedIn = 0
            openItems = []
            for sample, mode in assignedModes:
                if mode == 'in':
                    assignedIn += 1
            assignedSet = {sample for sample, _mode in assignedModes}

            for sample in samples:
                if sample in assignedSet:
                    continue
                modes = []
                for mode in ('in', 'before', 'after'):
                    solve, _ = self._problemWithStatuses(assignments + [(sample, mode)])
                    if solve.status == 'optimal':
                        modes.append(mode)
                if not modes:
                    return
                if modes == ['in']:
                    forcedIn += 1
                elif 'in' in modes:
                    openItems.append((sample, modes))

            if maximize:
                bound = assignedIn + forcedIn + len(openItems)
                if best['count'] is not None and bound <= best['count']:
                    return
            else:
                lower = assignedIn + forcedIn
                if best['count'] is not None and lower >= best['count']:
                    return

            if not openItems:
                return

            sample, modes = min(openItems, key=lambda item: len(item[1]))
            if maximize:
                modes = sorted(modes, key=lambda mode: 0 if mode == 'in' else 1)
            else:
                modes = sorted(modes, key=lambda mode: 1 if mode == 'in' else 0)
            for mode in modes:
                branch(assignments + [(sample, mode)],
                       assignedModes + [(sample, mode)])

        branch([], [])
        return best['count'], best['witness']

    def _searchExtrema(self, feasibleSegments):
        """ Find minimum and maximum simultaneous in-window counts. """
        if not self._allSamples(feasibleSegments):
            base = self._baseProblem(feasibleSegments).solve()
            if base.status != 'optimal':
                return None, None, None, None
            witness = self._witness(base.point, feasibleSegments, 'min')
            return 0, 0, witness, witness

        minCount, minWitness = self._solveExtrema(feasibleSegments, False)
        maxCount, maxWitness = self._solveExtrema(feasibleSegments, True)
        return minCount, maxCount, minWitness, maxWitness

    def query(self, start, end=None) -> QueryResult:
        """ Query the UTC half-open window ``[start, end)``.

            ``start``/``end`` may be exact EBML nanoseconds, `Fraction`,
            `datetime`, or `timedelta`.  A two-item tuple/list may also be
            passed as the first argument.

            The returned `QueryResult` exposes definite and possible samples,
            simultaneous minimum/maximum counts, and legal witness
            calibrations at both extrema.
        """
        if end is None:
            if isinstance(start, (tuple, list)) and len(start) == 2:
                start, end = start
            else:
                raise TypeError("query() requires start and end")
        low = toNanoseconds(start)
        high = toNanoseconds(end)
        if high < low:
            raise ValueError("Query window end precedes its start")

        self._window = (low, high)
        try:
            feasibleSegments, base, baseResult = self._prepare()
            samples = self._allSamples(feasibleSegments)
            unavailable = [s for seg in self.segments if not seg.feasible
                           for s in seg.samples]

            if baseResult.status != 'optimal' or not feasibleSegments:
                statuses = {sample: SampleStatus(
                    sample, reason='no globally feasible card calibration')
                    for sample in samples}
                return QueryResult((low, high), statuses, [], [], None, None,
                                   feasible=False, unavailable=unavailable)

            statuses = {}
            definite = []
            possible = []
            for sample in samples:
                status = self._statusFor(sample)
                statuses[sample] = status
                if status.possible:
                    possible.append(sample)
                if status.definite:
                    definite.append(sample)

            minCount, maxCount, minWitness, maxWitness = \
                self._searchExtrema(feasibleSegments)

            return QueryResult((low, high), statuses, definite, possible,
                               minCount, maxCount, minWitness, maxWitness,
                               feasible=True, unavailable=unavailable)
        finally:
            del self._window

    # -- verification -----------------------------------------------------
    def verify(self, witness: Witness, start=None, end=None) -> bool:
        """ Verify a witness is a legal calibration, optionally for a window.

            Raises `ValueError` with a description if the witness is invalid.
            This checks card intervals, strict anchor ordering, sample source
            segments, and (when ``start``/``end`` are given) that the
            witness's in-window sample list is exact.
        """
        if not isinstance(witness, Witness):
            raise TypeError("Expected a Witness")

        for card in self.cards:
            value = witness.cardOffsets.get(card.key)
            if value is None:
                raise ValueError("Witness has no offset for card %r" % (card,))
            if not (card.low <= value <= card.high):
                raise ValueError("Witness offset %s for card %r is outside [%s, %s]"
                                 % (value, card, card.low, card.high))

        for segment in self.segments:
            if not segment.feasible:
                continue
            for left, right in segment.pairs:
                lt = left.correctedTime(witness.cardOffsets)
                rt = right.correctedTime(witness.cardOffsets)
                if not lt < rt:
                    raise ValueError("Witness breaks anchor order in segment %r"
                                     % (segment,))

        for sample, basis in witness.basis.items():
            if sample.segment is None or not sample.segment.feasible:
                raise ValueError("Witness contains a sample from an infeasible segment")
            basis.evaluate(witness.cardOffsets)

        if start is not None or end is not None:
            if end is None:
                start, end = start
            low = toNanoseconds(start)
            high = toNanoseconds(end)
            actual = []
            for sample in witness.candidates:
                if sample.segment is None or not sample.segment.feasible:
                    continue
                basis = witness.basis.get(sample) or sample.segment.basisFor(sample)
                if basis is None:
                    continue
                if low <= basis.evaluate(witness.cardOffsets) < high:
                    actual.append(sample)
            if set(actual) != set(witness.samples):
                raise ValueError("Witness in-window sample list is incorrect")
        return True

    # Convenience aliases matching common query wording.
    queryWindow = query
    find = query

    def __iter__(self):
        return iter(self.segments)

    def __len__(self):
        return len(self.segments)

    @classmethod
    def fromSegments(cls, segments, cards=(), name=None):
        """ Build a recording from ``(anchors, samples)`` pairs or Segments. """
        return cls([s if isinstance(s, Segment) else Segment(*s)
                    for s in segments], cards=cards, name=name)

    @classmethod
    def fromDateSeries(cls, segments, cards=(), name=None):
        """ Build a recording from segments described by EBML date elements.

            Each item in ``segments`` is a mapping or a keyword dictionary with:

            * ``anchors``: an iterable of ``(count, DateElement, card)`` (or
              ``(count, DateElement)``) triples.
            * ``samples``: an iterable of ``(count,)`` or ``(count, element)``
              pairs.
            * ``name``/``index``: optional segment identifiers.

            This keeps the raw EBML elements as the witness sources without
            changing any counter or date value.
        """
        result = []
        for spec in segments:
            spec = dict(spec)
            anchors = []
            for item in spec.pop('anchors', ()):
                if isinstance(item, Anchor):
                    anchors.append(item)
                    continue
                count, element = item[0], item[1]
                card = item[2] if len(item) > 2 else None
                anchors.append(Anchor.fromElement(element, count, card))
            samples = []
            for item in spec.pop('samples', ()):
                if isinstance(item, Sample):
                    samples.append(item)
                    continue
                if isinstance(item, (tuple, list)):
                    samples.append(Sample(item[0],
                                          source=item[1] if len(item) > 1 else None))
                else:
                    samples.append(Sample(item))
            result.append(Segment(anchors, samples, **spec))
        return cls(result, cards=cards, name=name)

    def __repr__(self):
        return "<Recording %r segments=%d cards=%d>" % (
            self.name, len(self.segments), len(self.cards))


# Descriptive aliases.
FaultRecording = Recording
FaultRecord = Recording

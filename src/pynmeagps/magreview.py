"""
Magnetic track review helpers for RMC and VTG readings.

This module implements the review layer used to check that magnetic
course/track readings parsed from NMEA ``RMC`` and ``VTG`` sentences can
be backed by a real calibration detent on the field equipment.

The rules encoded here are deliberately independent of the NMEA parser
itself:

* angles are compared exactly as decimal degrees, so a turn across north
  (359.95 -> 0.05) is 0.10 degrees, not 359.90;
* consecutive true tracks follow the shorter arc of the circle;
* a calibration band has a knob zero and a step, and a magnetic
  variation is only usable when it is ``zero + n * step`` for an integer
  ``n``;
* all samples in one band share the same magnetic variation;
* RMC and VTG views of the same original sample share the same true
  track angle;
* a band change is only allowed once, at an approved sample boundary,
  and the change may not exceed the approved difference;
* blank NMEA fields remain unknown and are never reported as measured
  zero.

The helpers return ``None`` or empty collections when a constraint has no
solution, allowing a review sheet to state that a segment has no usable
detent rather than inventing one.
"""

# pylint: disable=invalid-name, too-many-instance-attributes, too-many-locals
# pylint: disable=too-many-arguments, too-many-positional-arguments, too-many-branches

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from math import ceil, floor
from types import NoneType
from typing import Any, Iterable, Mapping, Sequence

ANGLE_CIRCLE = Decimal("360")
ANGLE_HALF = Decimal("180")
MAX_DETENTS = 1_000_000


def _decimal(value: Any, name: str = "value") -> Decimal:
    """
    Convert a numeric value to Decimal without introducing binary
    floating point error.

    :param Any value: numeric value
    :param str name: field name for error messages
    :return: value as Decimal
    :rtype: Decimal
    :raises: ValueError if value is blank, non-numeric or non-finite
    """

    if isinstance(value, Decimal):
        result = value
    elif isinstance(value, bool) or value is None:
        raise ValueError(f"{name} must be a finite number, not {value!r}")
    elif isinstance(value, str):
        if value.strip() == "":
            raise ValueError(f"{name} is blank")
        try:
            result = Decimal(value.strip())
        except InvalidOperation as err:
            raise ValueError(f"{name} is not a number: {value!r}") from err
    else:
        try:
            result = Decimal(str(value))
        except (InvalidOperation, ValueError) as err:
            raise ValueError(f"{name} is not a number: {value!r}") from err
    if not result.is_finite():
        raise ValueError(f"{name} must be finite, not {value!r}")
    return result


def _as_float(value: Decimal | NoneType) -> float | NoneType:
    """Return a float for public results, preserving ``None``."""

    return None if value is None else float(value)


def _angle(value: Any, name: str = "angle") -> Decimal:
    """Convert an angle to Decimal, rejecting blank/non-finite values."""

    return _decimal(value, name)


def _normalize(value: Decimal) -> Decimal:
    """Fold a Decimal angle into [0, 360) without sign surprises."""

    value = value % ANGLE_CIRCLE
    if value < 0:
        value += ANGLE_CIRCLE
    return value


def normalize_angle(angle: Any) -> float:
    """
    Normalize an angle to the half-open range [0, 360).

    :param Any angle: angle in degrees
    :return: normalized angle
    :rtype: float
    """

    return float(_normalize(_angle(angle)))


def _angle_delta(angle1: Any, angle2: Any) -> Decimal:
    """Return the signed shortest circular delta as Decimal."""

    delta = _angle(angle2) - _angle(angle1)
    while delta > ANGLE_HALF:
        delta -= ANGLE_CIRCLE
    while delta < -ANGLE_HALF:
        delta += ANGLE_CIRCLE
    return delta


def angle_difference(angle1: Any, angle2: Any) -> float:
    """
    Return the shorter signed turn from ``angle1`` to ``angle2``.

    The result lies in (-180, 180].  For example 359.95 -> 0.05 gives
    0.10, while 0.05 -> 359.95 gives -0.10.

    :param Any angle1: start angle in degrees
    :param Any angle2: end angle in degrees
    :return: signed shortest difference in degrees
    :rtype: float
    """

    return float(_angle_delta(angle1, angle2))


def shortest_turn(angle1: Any, angle2: Any) -> float:
    """
    Return the unsigned shorter turn between two angles.

    This is the circular equivalent of ``abs(angle2 - angle1)`` and is
    used for consecutive true track checks.

    :param Any angle1: first angle in degrees
    :param Any angle2: second angle in degrees
    :return: unsigned shortest turn in degrees
    :rtype: float
    """

    return float(abs(_angle(angle_difference(angle1, angle2))))


def true_track(magnetic_track: Any, variation: Any) -> float:
    """
    Convert a magnetic track to a true track.

    Magnetic variation is east-positive and west-negative, i.e.
    ``true = magnetic + variation``.

    :param Any magnetic_track: magnetic track in degrees
    :param Any variation: magnetic variation in degrees (east positive)
    :return: true track normalized to [0, 360)
    :rtype: float
    """

    return normalize_angle(_angle(magnetic_track) + _angle(variation))


def magnetic_track(true_track_angle: Any, variation: Any) -> float:
    """
    Convert a true track to a magnetic track.

    This is the inverse of :func:`true_track` under the same east-positive
    variation convention.

    :param Any true_track_angle: true track in degrees
    :param Any variation: magnetic variation in degrees (east positive)
    :return: magnetic track normalized to [0, 360)
    :rtype: float
    """

    return normalize_angle(_angle(true_track_angle) - _angle(variation))


def true_turn(
    magnetic_from: Any,
    magnetic_to: Any,
    variation_from: Any = 0,
    variation_to: Any = 0,
) -> float:
    """
    Return the unsigned true turn between two magnetic track readings.

    When both readings belong to the same band and therefore share the
    same variation, the variation cancels exactly.  This is why tracks
    of 359.95 and 0.05 give a true turn of 0.10 degrees.

    :param Any magnetic_from: first magnetic track in degrees
    :param Any magnetic_to: second magnetic track in degrees
    :param Any variation_from: variation for first track (0)
    :param Any variation_to: variation for second track (0)
    :return: unsigned true turn in degrees
    :rtype: float
    """

    start = _angle(magnetic_from) + _angle(variation_from)
    end = _angle(magnetic_to) + _angle(variation_to)
    return shortest_turn(start, end)


def turn_within_limit(
    magnetic_from: Any,
    magnetic_to: Any,
    limit: Any,
    variation_from: Any = 0,
    variation_to: Any = 0,
) -> bool:
    """
    Return True if the true turn is within a closed approved limit.

    A limit of exactly 0.10 passes a turn of 0.10; a limit of 0.09 does
    not.

    :param Any magnetic_from: first magnetic track in degrees
    :param Any magnetic_to: second magnetic track in degrees
    :param Any limit: approved turn limit in degrees
    :param Any variation_from: variation for first track (0)
    :param Any variation_to: variation for second track (0)
    :return: True if within limit
    :rtype: bool
    """

    limit = _angle(limit, "limit")
    if limit < 0:
        raise ValueError("limit must not be negative")
    turned = true_turn(magnetic_from, magnetic_to, variation_from, variation_to)
    return abs(_decimal(turned)) <= limit


@dataclass(frozen=True)
class ClosedInterval:
    """Closed numeric interval ``[start, stop]``."""

    start: Decimal
    stop: Decimal

    def __post_init__(self):
        if self.stop < self.start:
            raise ValueError(
                f"closed interval stop {self.stop} is below start {self.start}"
            )

    @classmethod
    def from_values(cls, start: Any, stop: Any) -> ClosedInterval:
        """Create an interval from two numeric values."""

        low, high = _decimal(start, "interval start"), _decimal(stop, "interval stop")
        return cls(low, high)

    @property
    def width(self) -> float:
        """Interval width."""

        return _as_float(self.stop - self.start)

    @property
    def midpoint(self) -> float:
        """Interval midpoint."""

        return _as_float((self.start + self.stop) / 2)

    def contains(self, value: Any) -> bool:
        """Return True if value lies in the closed interval."""

        value = _decimal(value)
        return self.start <= value <= self.stop

    def intersect(self, other: ClosedInterval | NoneType) -> ClosedInterval | NoneType:
        """Return the closed intersection, or None if disjoint."""

        if other is None:
            return self
        low = max(self.start, other.start)
        high = min(self.stop, other.stop)
        if high < low:
            return None
        return ClosedInterval(low, high)

    def as_tuple(self) -> tuple[float, float]:
        """Return the interval as a float pair."""

        return _as_float(self.start), _as_float(self.stop)


@dataclass(frozen=True)
class AngularInterval:
    """
    Closed angular interval traversed in the increasing direction.

    If ``start <= stop`` the interval is an ordinary span.  If
    ``start > stop`` the interval wraps through 360 degrees; for example
    ``AngularInterval(359.95, 0.05)`` contains north rather than the
    long way round.
    """

    start: Decimal
    stop: Decimal

    @classmethod
    def from_values(cls, start: Any, stop: Any) -> AngularInterval:
        """Create an angular interval from two values."""

        raw_start, raw_stop = _angle(start), _angle(stop)
        low = _normalize(raw_start)
        high = _normalize(raw_stop)
        # An explicit 0 -> 360 span means the whole circle rather than a
        # zero-width point at north.
        if low == 0 and high == 0 and raw_stop - raw_start == ANGLE_CIRCLE:
            return cls(Decimal(0), ANGLE_CIRCLE)
        # Keep the supplied traversal, but bring endpoints into [0, 360).
        return cls(low, high)

    @classmethod
    def full_circle(cls) -> AngularInterval:
        """Return the whole-circle interval [0, 360]."""

        return cls(Decimal(0), ANGLE_CIRCLE)

    @property
    def wraps(self) -> bool:
        """True if the interval crosses north."""

        return self.start > self.stop

    @property
    def width(self) -> float:
        """Angular width in degrees."""

        if self.wraps:
            return _as_float(ANGLE_CIRCLE - self.start + self.stop)
        return _as_float(self.stop - self.start)

    @property
    def midpoint(self) -> float:
        """Angular midpoint."""

        return _as_float(_normalize(_decimal(self.start) + _decimal(self.width) / 2))

    def contains(self, angle: Any) -> bool:
        """Return True if the angle lies in the closed angular interval."""

        value = _normalize(_angle(angle))
        if self.start == 0 and self.stop == ANGLE_CIRCLE:
            return 0 <= value < ANGLE_CIRCLE
        if self.wraps:
            return value >= self.start or value <= self.stop
        return self.start <= value <= self.stop

    def intersections(
        self, other: AngularInterval | NoneType
    ) -> tuple[AngularInterval, ...]:
        """
        Return the closed intersections with another angular interval.

        An empty tuple means the intervals do not overlap.
        """

        if other is None:
            return (self,)
        result = []
        for a_start, a_stop in self._segments():
            for b_start, b_stop in other._segments():
                low, high = max(a_start, b_start), min(a_stop, b_stop)
                if low <= high:
                    result.append((low, high))
        # Merge adjacent segments first, then collapse the 360/0 seam.
        merged = []
        for low, high in sorted(result):
            if merged and low <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(merged[-1][1], high))
            else:
                merged.append((low, high))
        if (
            len(merged) > 1
            and merged[0][0] == 0
            and merged[-1][1] == ANGLE_CIRCLE
        ):
            merged = [(merged[-1][0], merged[0][1])] + merged[1:-1]
        return tuple(AngularInterval(low, high) for low, high in merged)

    def _segments(self) -> list[tuple[Decimal, Decimal]]:
        """Return non-wrapping [start, stop] segments."""

        if self.start == 0 and self.stop == ANGLE_CIRCLE:
            return [(Decimal(0), ANGLE_CIRCLE)]
        if self.wraps:
            return [(self.start, ANGLE_CIRCLE), (Decimal(0), self.stop)]
        return [(self.start, self.stop)]

    def as_tuple(self) -> tuple[float, float]:
        """Return the interval as a float pair."""

        return _as_float(self.start), _as_float(self.stop)


def closed_interval(start: Any, stop: Any) -> ClosedInterval:
    """Convenience constructor for :class:`ClosedInterval`."""

    return ClosedInterval.from_values(start, stop)


def angular_interval(start: Any, stop: Any) -> AngularInterval:
    """Convenience constructor for :class:`AngularInterval`."""

    return AngularInterval.from_values(start, stop)


def detent_indices(
    zero: Any, step: Any, start: Any, stop: Any, limit: int = MAX_DETENTS
) -> tuple[int, ...]:
    """
    Return the integer detent indices whose values lie in ``[start, stop]``.

    A detent value is ``zero + index * step``.  The calculation is done
    in decimal arithmetic and both interval endpoints are included.

    :param Any zero: knob zero position
    :param Any step: knob step
    :param Any start: closed interval start
    :param Any stop: closed interval stop
    :param int limit: maximum number of detents to enumerate
    :return: tuple of integer detent indices, or empty if none
    :rtype: tuple[int, ...]
    :raises: ValueError if step is not positive or interval is invalid
    """

    zero_d, step_d = _decimal(zero, "zero"), _decimal(step, "step")
    start_d, stop_d = _decimal(start, "start"), _decimal(stop, "stop")
    if step_d <= 0:
        raise ValueError("step must be positive")
    if stop_d < start_d:
        raise ValueError(f"interval stop {stop_d} is below start {start_d}")

    first = ceil((start_d - zero_d) / step_d)
    last = floor((stop_d - zero_d) / step_d)
    if last < first:
        return ()
    count = last - first + 1
    if count > limit:
        raise ValueError(
            f"interval contains {count} detents, more than limit {limit}"
        )
    return tuple(range(first, last + 1))


def detent_values(
    zero: Any, step: Any, start: Any, stop: Any, limit: int = MAX_DETENTS
) -> tuple[float, ...]:
    """
    Return detent values in the closed interval ``[start, stop]``.

    The values are exactly ``zero + n * step`` for integer ``n``.

    :param Any zero: knob zero position
    :param Any step: knob step
    :param Any start: closed interval start
    :param Any stop: closed interval stop
    :param int limit: maximum number of detents to enumerate
    :return: tuple of detent values, or empty if none
    :rtype: tuple[float, ...]
    """

    zero_d, step_d = _decimal(zero, "zero"), _decimal(step, "step")
    return tuple(
        float(zero_d + step_d * idx)
        for idx in detent_indices(zero_d, step_d, start, stop, limit)
    )


@dataclass(frozen=True)
class Detent:
    """A single usable calibration detent."""

    index: int
    value: float

    @property
    def as_tuple(self) -> tuple[int, float]:
        """Return ``(index, value)``."""

        return self.index, self.value


@dataclass(frozen=True)
class DetentSolution:
    """
    Result of trying to fit a detent grid into an allowed interval.

    ``continuous`` is the midpoint of the allowed interval and is only
    informative: it is not a dispatchable knob position.  ``detents`` is
    empty when the continuous interval has no detent on the supplied
    grid.
    """

    interval: ClosedInterval
    zero: float
    step: float
    continuous: float
    detents: tuple[Detent, ...]

    @property
    def has_detent(self) -> bool:
        """True if at least one dispatchable detent exists."""

        return bool(self.detents)

    @property
    def values(self) -> tuple[float, ...]:
        """Dispatchable detent values."""

        return tuple(item.value for item in self.detents)

    @property
    def indices(self) -> tuple[int, ...]:
        """Dispatchable detent indices."""

        return tuple(item.index for item in self.detents)

    @property
    def no_detent(self) -> bool:
        """True if the continuous interval has no usable detent."""

        return not self.detents


def solve_detents(zero: Any, step: Any, start: Any, stop: Any) -> DetentSolution:
    """
    Fit the detent grid ``zero + n * step`` into the closed interval.

    This distinguishes a continuous solution from a dispatchable one.  For
    example zero 0.1, step 0.2 and interval [9.91, 10.09] contains the
    continuous value 10.0 but no detent; the result reports ``no_detent``.
    Widening to [9.9, 10.1] yields detents 9.9 and 10.1.

    :param Any zero: knob zero position
    :param Any step: knob step
    :param Any start: closed interval start
    :param Any stop: closed interval stop
    :return: detent solution
    :rtype: DetentSolution
    """

    interval = ClosedInterval.from_values(start, stop)
    zero_d, step_d = _decimal(zero, "zero"), _decimal(step, "step")
    if step_d <= 0:
        raise ValueError("step must be positive")
    indices = detent_indices(zero_d, step_d, interval.start, interval.stop)
    detents = tuple(
        Detent(idx, float(zero_d + step_d * idx)) for idx in indices
    )
    return DetentSolution(
        interval=interval,
        zero=float(zero_d),
        step=float(step_d),
        continuous=float(interval.midpoint),
        detents=detents,
    )


def detents_in_interval(
    zero: Any, step: Any, start: Any, stop: Any
) -> tuple[float, ...]:
    """
    Return dispatchable detent values in the closed interval.

    This is a shorthand for ``solve_detents(...).values`` and returns an
    empty tuple when no detent exists.
    """

    return solve_detents(zero, step, start, stop).values


@dataclass(frozen=True)
class ShiftPair:
    """A pair of detents and the signed shift between them."""

    before: float
    after: float

    @property
    def shift(self) -> float:
        """Signed shift after - before."""

        return float(_decimal(self.after) - _decimal(self.before))

    @property
    def magnitude(self) -> float:
        """Absolute shift magnitude."""

        return abs(self.shift)

    @property
    def as_tuple(self) -> tuple[float, float, float]:
        """Return ``(before, after, signed shift)``."""

        return self.before, self.after, self.shift


def feasible_shifts(
    before: Iterable[Any],
    after: Iterable[Any],
    limit: Any | NoneType = None,
) -> tuple[ShiftPair, ...]:
    """
    Return all pairs whose absolute shift does not exceed ``limit``.

    The values are typically detent values from two calibration bands.
    With intervals [9.9, 10.1] and [11.9, 12.1] and step 0.2, a limit of
    2.0 includes the pair 9.9 -> 11.9; a limit of 0.5 includes nothing.

    :param Iterable[Any] before: detent values in the earlier band
    :param Iterable[Any] after: detent values in the later band
    :param Any | NoneType limit: maximum approved absolute shift (None =
        no limit)
    :return: ordered pairs of feasible shifts
    :rtype: tuple[ShiftPair, ...]
    """

    if limit is not None:
        limit_d = _decimal(limit, "shift limit")
        if limit_d < 0:
            raise ValueError("shift limit must not be negative")
    result = []
    for first in before:
        first_d = _decimal(first)
        for second in after:
            second_d = _decimal(second)
            delta = second_d - first_d
            if limit is None or abs(delta) <= limit_d:
                result.append(ShiftPair(float(first_d), float(second_d)))
    return tuple(result)


def shift_within_limit(before: Any, after: Any, limit: Any) -> bool:
    """
    Return True if a single band shift is within the approved difference.

    :param Any before: earlier band detent/variation
    :param Any after: later band detent/variation
    :param Any limit: approved absolute shift
    :return: True if within limit
    :rtype: bool
    """

    return abs(_decimal(after) - _decimal(before)) <= _decimal(limit, "limit")


@dataclass(frozen=True)
class CalibrationBand:
    """
    Calibration band definition.

    ``zero`` is the knob zero position and ``step`` is the size of one
    detent.  A usable magnetic variation must be
    ``zero + integer * step``.
    """

    name: str
    zero: float
    step: float

    def grid(self) -> DetentGrid:
        """Return a detent grid for this band."""

        return DetentGrid(self.zero, self.step)

    def solve(self, start: Any, stop: Any) -> DetentSolution:
        """Solve the band grid within a closed interval."""

        return solve_detents(self.zero, self.step, start, stop)

    def detents(self, start: Any, stop: Any) -> tuple[float, ...]:
        """Return band detents within a closed interval."""

        return detents_in_interval(self.zero, self.step, start, stop)


@dataclass(frozen=True)
class DetentGrid:
    """Detent grid defined by a zero position and a positive step."""

    zero: float
    step: float

    def __post_init__(self):
        if _decimal(self.step, "step") <= 0:
            raise ValueError("step must be positive")

    def index(self, value: Any) -> int:
        """
        Return the integer detent index for a value.

        :raises: ValueError if value is not exactly on the grid
        """

        value_d, zero_d, step_d = (
            _decimal(value, "value"),
            _decimal(self.zero, "zero"),
            _decimal(self.step, "step"),
        )
        quotient = (value_d - zero_d) / step_d
        if quotient != quotient.to_integral_value():
            raise ValueError(f"{value_d} is not on detent grid {self}")
        return int(quotient)

    def value(self, index: int) -> float:
        """Return the detent value for an integer index."""

        if isinstance(index, bool) or not isinstance(index, int):
            raise ValueError(f"detent index must be an integer, not {index!r}")
        return float(_decimal(self.zero) + _decimal(self.step) * index)

    def detents(self, start: Any, stop: Any) -> tuple[float, ...]:
        """Return detents within a closed interval."""

        return detents_in_interval(self.zero, self.step, start, stop)

    def solve(self, start: Any, stop: Any) -> DetentSolution:
        """Return full detent solution for a closed interval."""

        return solve_detents(self.zero, self.step, start, stop)


@dataclass(frozen=True)
class NMEAReading:
    """
    One original NMEA field reading.

    ``value`` is the raw numeric field value; a blank field is stored as
    ``None`` rather than 0.
    """

    source: str
    field: str
    value: float | NoneType
    true_track: float | NoneType = None
    variation: float | NoneType = None


@dataclass(frozen=True)
class TrackView:
    """
    A view of one sample (e.g. RMC and VTG) with its magnetic track.

    ``magnetic_track`` is the magnetic course track; ``true_track`` and
    ``variation`` are optional observed values.  A view missing a
    magnetic track contributes no magnetic constraint, but its original
    reading is still retained for the review sheet.
    """

    source: str
    field: str
    magnetic_track: float | NoneType
    true_track: float | NoneType = None
    variation: float | NoneType = None

    def as_reading(self) -> NMEAReading:
        """Return the original reading for this view."""

        value = (
            self.magnetic_track
            if self.magnetic_track is not None
            else self.true_track
        )
        return NMEAReading(
            source=self.source,
            field=self.field,
            value=value,
            true_track=self.true_track,
            variation=self.variation,
        )


def signed_variation(
    value: Any | NoneType, direction: str | NoneType = None
) -> float | NoneType:
    """
    Convert an RMC/HDG variation reading to east-positive degrees.

    A blank value stays ``None``.  Direction ``W`` negates the value;
    ``E`` leaves it positive.  A missing direction is treated according
    to the usual ``mvEW`` convention: the numeric magnitude alone cannot
    determine east/west, so it is returned unchanged.

    :param Any | NoneType value: magnitude of variation
    :param str | NoneType direction: "E" or "W"
    :return: east-positive variation, or None if blank
    :rtype: float | NoneType
    """

    if value is None or (isinstance(value, str) and value.strip() == ""):
        return None
    magnitude = abs(_decimal(value, "variation"))
    if direction:
        dir_upper = str(direction).strip().upper()
        if dir_upper == "W":
            return float(-magnitude)
        if dir_upper == "E":
            return float(magnitude)
        raise ValueError(f"variation direction must be E or W, not {direction!r}")
    return float(_decimal(value))


def magnetic_from_reading(
    msgid: str, values: Mapping[str, Any]
) -> TrackView:
    """
    Build a magnetic view from parsed RMC or VTG attributes.

    For VTG, ``cogm`` is the magnetic course.  For RMC, the sentence's
    ``cog`` is a true course; when ``mv``/``mvEW`` are present the
    magnetic track is derived as ``true - variation``.

    Blank fields remain ``None``.

    :param str msgid: "RMC" or "VTG"
    :param Mapping[str, Any] values: parsed attributes
    :return: track view
    :rtype: TrackView
    :raises: ValueError for unsupported message ids
    """

    msg = msgid.upper()
    source = msg
    if msg == "VTG":
        cogm = values.get("cogm")
        magnetic = None if _blank(cogm) else float(_decimal(cogm))
        cogt = values.get("cogt")
        true = None if _blank(cogt) else float(_decimal(cogt))
        return TrackView(
            source=source,
            field="cogm",
            magnetic_track=magnetic,
            true_track=true,
        )
    if msg == "RMC":
        cog = values.get("cog")
        mv = values.get("mv")
        direction = values.get("mvEW")
        true = None if _blank(cog) else float(_decimal(cog))
        var = signed_variation(mv, direction)
        magnetic = None
        if true is not None and var is not None:
            magnetic = normalize_angle(_decimal(true) - _decimal(var))
        return TrackView(
            source=source,
            field="cog",
            magnetic_track=magnetic,
            true_track=true,
            variation=var,
        )
    raise ValueError(f"magnetic track reading must be RMC or VTG, not {msgid!r}")


def _blank(value: Any) -> bool:
    """True if a parsed NMEA field is blank/missing."""

    return value is None or (isinstance(value, str) and value.strip() == "")


def views_from_message(message: Any) -> list[TrackView]:
    """
    Extract magnetic views from a parsed pynmeagps message.

    Unknown or unrelated message types return an empty list.

    :param Any message: pynmeagps NMEAMessage
    :return: list of track views
    :rtype: list[TrackView]
    """

    msgid = getattr(message, "msgID", None)
    if msgid is None:
        return []
    if "RMC" in msgid:
        base = "RMC"
    elif "VTG" in msgid:
        base = "VTG"
    else:
        return []
    values = {
        "cog": getattr(message, "cog", None),
        "cogt": getattr(message, "cogt", None),
        "cogm": getattr(message, "cogm", None),
        "mv": getattr(message, "mv", None),
        "mvEW": getattr(message, "mvEW", None),
    }
    return [magnetic_from_reading(base, values)]


@dataclass(frozen=True)
class TrackSample:
    """
    One original sample in sampling order.

    ``views`` holds the RMC/VTG views of the same original sample.  All
    views share one magnetic track; ``magnetic_track`` can be supplied
    explicitly for callers which do not start from NMEA messages.
    """

    order: int
    band: str
    magnetic_track: float | NoneType
    views: tuple[TrackView, ...] = field(default_factory=tuple)
    key: str | NoneType = None

    @classmethod
    def from_views(
        cls,
        order: int,
        band: str,
        views: Sequence[TrackView],
        key: str | NoneType = None,
    ) -> TrackSample:
        """
        Build a sample from one or more RMC/VTG views.

        Views of the same original sample must agree on the magnetic
        track and, where both supply one, on the true track.  Disagreement
        is a review failure rather than an averaged value.
        """

        magnetic_values = [
            _decimal(view.magnetic_track)
            for view in views
            if view.magnetic_track is not None
        ]
        magnetic = None
        if magnetic_values:
            first = magnetic_values[0]
            if any(_angle_delta(value, first) != 0 for value in magnetic_values[1:]):
                raise ValueError(
                    "RMC and VTG views of the same sample disagree on "
                    f"magnetic track: {[float(v) for v in magnetic_values]}"
                )
            magnetic = float(first)
        true_values = [
            _decimal(view.true_track) for view in views if view.true_track is not None
        ]
        if true_values:
            first = true_values[0]
            if any(_angle_delta(value, first) != 0 for value in true_values[1:]):
                raise ValueError(
                    "RMC and VTG views of the same sample disagree on "
                    f"true track: {[float(v) for v in true_values]}"
                )
        return cls(
            order=order,
            band=band,
            magnetic_track=magnetic,
            views=tuple(views),
            key=key,
        )


@dataclass(frozen=True)
class SampleAudit:
    """Review result for one original sample."""

    order: int
    band: str
    key: str | NoneType
    readings: tuple[NMEAReading, ...]
    magnetic_track: float | NoneType
    allowed_true: tuple[tuple[float, float], ...]
    allowed_variation: tuple[tuple[float, float], ...] = field(default_factory=tuple)
    true_track: float | NoneType = None
    turn: float | NoneType = None
    turn_limit: float | NoneType = None
    skipped: bool = False
    note: str | NoneType = None

    def to_dict(self) -> dict:
        """Return a JSON-friendly representation."""

        return {
            "order": self.order,
            "band": self.band,
            "key": self.key,
            "readings": [
                {
                    "source": item.source,
                    "field": item.field,
                    "value": item.value,
                    "true_track": item.true_track,
                    "variation": item.variation,
                }
                for item in self.readings
            ],
            "magnetic_track": self.magnetic_track,
            "allowed_true": list(self.allowed_true),
            "allowed_variation": list(self.allowed_variation),
            "true_track": self.true_track,
            "turn": self.turn,
            "turn_limit": self.turn_limit,
            "skipped": self.skipped,
            "note": self.note,
        }


@dataclass(frozen=True)
class BandAudit:
    """Review result for one calibration band."""

    name: str
    zero: float
    step: float
    allowed_variation: tuple[tuple[float, float], ...]
    detents: tuple[float, ...]
    sample_orders: tuple[int, ...]

    @property
    def has_detent(self) -> bool:
        """True if the band has at least one usable detent."""

        return bool(self.detents)

    def to_dict(self) -> dict:
        """Return a JSON-friendly representation."""

        return {
            "name": self.name,
            "zero": self.zero,
            "step": self.step,
            "allowed_variation": list(self.allowed_variation),
            "detents": list(self.detents),
            "has_detent": self.has_detent,
            "sample_orders": list(self.sample_orders),
        }


@dataclass(frozen=True)
class TurnAudit:
    """Review result for a consecutive pair of samples."""

    before_order: int
    after_order: int
    before_band: str
    after_band: str
    true_before: float
    true_after: float
    turn: float
    limit: float | NoneType
    passed: bool
    skipped: bool = False
    note: str | NoneType = None


@dataclass(frozen=True)
class ShiftAudit:
    """Review result for a band change."""

    position: int
    before_order: int
    after_order: int
    before_band: str
    after_band: str
    allowed: bool
    limit: float | NoneType
    pairs: tuple[ShiftPair, ...] = field(default_factory=tuple)
    note: str | NoneType = None

    @property
    def passed(self) -> bool:
        """True if the change is allowed and at least one real pair fits."""

        return self.allowed and bool(self.pairs)


@dataclass
class ReviewReport:
    """
    Full review sheet.

    ``closable`` is True only when every band has a usable detent, every
    required turn is within its limit, and every band change has a real
    detent pair within the approved shift.  Missing NMEA fields are
    retained as ``None``; they are never replaced by a measured zero.
    """

    allowed_true: tuple[tuple[float, float], ...]
    bands: dict[str, BandAudit]
    samples: tuple[SampleAudit, ...]
    turns: tuple[TurnAudit, ...]
    shifts: tuple[ShiftAudit, ...]
    closable: bool
    failures: tuple[str, ...] = field(default_factory=tuple)
    shift_positions: tuple[int, ...] = field(default_factory=tuple)
    reset_positions: tuple[int, ...] = field(default_factory=tuple)

    @property
    def no_detent_bands(self) -> tuple[str, ...]:
        """Bands with no usable detent."""

        return tuple(name for name, band in self.bands.items() if not band.has_detent)

    @property
    def no_detent_segments(self) -> tuple[str, ...]:
        """Alias for :attr:`no_detent_bands`."""

        return self.no_detent_bands

    def to_dict(self) -> dict:
        """Return a JSON-friendly review sheet."""

        return {
            "closable": self.closable,
            "allowed_true": list(self.allowed_true),
            "shift_positions": list(self.shift_positions),
            "reset_positions": list(self.reset_positions),
            "bands": {name: band.to_dict() for name, band in self.bands.items()},
            "samples": [sample.to_dict() for sample in self.samples],
            "turns": [
                {
                    "before_order": item.before_order,
                    "after_order": item.after_order,
                    "before_band": item.before_band,
                    "after_band": item.after_band,
                    "true_before": item.true_before,
                    "true_after": item.true_after,
                    "turn": item.turn,
                    "limit": item.limit,
                    "passed": item.passed,
                    "skipped": item.skipped,
                    "note": item.note,
                }
                for item in self.turns
            ],
            "shifts": [
                {
                    "position": item.position,
                    "before_order": item.before_order,
                    "after_order": item.after_order,
                    "before_band": item.before_band,
                    "after_band": item.after_band,
                    "allowed": item.allowed,
                    "limit": item.limit,
                    "passed": item.passed,
                    "pairs": [
                        {
                            "before": pair.before,
                            "after": pair.after,
                            "shift": pair.shift,
                        }
                        for pair in item.pairs
                    ],
                    "note": item.note,
                }
                for item in self.shifts
            ],
            "no_detent_bands": list(self.no_detent_bands),
            "failures": list(self.failures),
        }


def _interval_from(value: Any) -> ClosedInterval:
    """Convert a 2-item sequence or ClosedInterval to ClosedInterval."""

    if isinstance(value, ClosedInterval):
        return value
    try:
        start, stop = value
    except (TypeError, ValueError) as err:
        raise ValueError(
            f"interval must be a (start, stop) pair or ClosedInterval, not {value!r}"
        ) from err
    return ClosedInterval.from_values(start, stop)


def _angular_from(value: Any) -> AngularInterval:
    """Convert a 2-item sequence or AngularInterval to AngularInterval."""

    if isinstance(value, AngularInterval):
        return value
    try:
        start, stop = value
    except (TypeError, ValueError) as err:
        raise ValueError(
            "interval must be a (start, stop) pair or AngularInterval, "
            f"not {value!r}"
        ) from err
    return AngularInterval.from_values(start, stop)


def _variation_ranges(
    angular: AngularInterval, magnetic: Any
) -> tuple[ClosedInterval, ...]:
    """
    Return variation ranges which keep ``magnetic + variation`` inside
    an angular interval.

    Variation is itself circular.  A variation of 0.1 and a variation of
    360.1 therefore describe the same calibration offset; both are
    folded into the same representative interval before intersecting.
    """

    mag = _angle(magnetic)
    result = []
    for start, stop in angular._segments():  # pylint: disable=protected-access
        # A segment ending at 360 must be represented at 360, and a
        # segment starting at 0 at 0, before subtracting the magnetic
        # track.  The resulting variation range is ordinary, not modular.
        raw_start, raw_stop = start - mag, stop - mag
        # Fold the raw range into [-180, 180] via +-360 shifts.  A range
        # can straddle both ends, so examine enough copies to cover the
        # full representative interval.
        shift = floor((Decimal("-180") - raw_start) / ANGLE_CIRCLE)
        while True:
            low = raw_start + ANGLE_CIRCLE * shift
            high = raw_stop + ANGLE_CIRCLE * shift
            if low > ANGLE_HALF:
                break
            if high >= -ANGLE_HALF:
                result.append(
                    ClosedInterval(max(low, -ANGLE_HALF), min(high, ANGLE_HALF))
                )
            shift += 1
    return tuple(_dedupe_ranges(result))


def _intersect_ranges(
    ranges: Sequence[ClosedInterval], other: Sequence[ClosedInterval]
) -> tuple[ClosedInterval, ...]:
    """Intersect two unions of closed intervals."""

    result = []
    for first in ranges:
        for second in other:
            overlap = first.intersect(second)
            if overlap is not None:
                result.append(overlap)
    return tuple(_dedupe_ranges(result))


def _dedupe_ranges(ranges: Iterable[ClosedInterval]) -> list[ClosedInterval]:
    """Sort and merge overlapping/adjacent closed intervals."""

    ordered = sorted(ranges, key=lambda item: (item.start, item.stop))
    merged = []
    for item in ordered:
        if merged and item.start <= merged[-1].stop:
            merged[-1] = ClosedInterval(
                merged[-1].start, max(merged[-1].stop, item.stop)
            )
        else:
            merged.append(item)
    return merged


def _band_def(value: Any) -> CalibrationBand:
    """Normalize a band definition."""

    if isinstance(value, CalibrationBand):
        return value
    if isinstance(value, Mapping):
        return CalibrationBand(
            name=str(value.get("name", "")),
            zero=value["zero"],
            step=value["step"],
        )
    try:
        zero, step = value
    except (TypeError, ValueError) as err:
        raise ValueError(
            "band must be a CalibrationBand, a (zero, step) pair or a mapping"
        ) from err
    return CalibrationBand(name="", zero=zero, step=step)


def _normalize_sample(
    value: Any, order: int, default_band: str
) -> TrackSample:
    """Normalize a sample input to TrackSample."""

    if isinstance(value, TrackSample):
        if value.order == order:
            return value
        return TrackSample(
            order=order,
            band=value.band,
            magnetic_track=value.magnetic_track,
            views=value.views,
            key=value.key,
        )
    if isinstance(value, Mapping):
        views = value.get("views", ())
        magnetic = value.get("magnetic_track", value.get("magnetic", value.get("cogm")))
        band = str(value.get("band", default_band))
        if views and magnetic is None:
            return TrackSample.from_views(order, band, views, value.get("key"))
        return TrackSample(
            order=order,
            band=band,
            magnetic_track=magnetic,
            views=tuple(views),
            key=value.get("key"),
        )
    if hasattr(value, "msgID"):
        views = views_from_message(value)
        if not views:
            raise ValueError(
                f"sample {order} is {getattr(value, 'msgID', None)!r}, not RMC or VTG"
            )
        # A single message is its own original sample.
        return TrackSample.from_views(order, default_band, views)
    if isinstance(value, (int, float, str)):
        magnetic = None if _blank(value) else value
        return TrackSample(order=order, band=default_band, magnetic_track=magnetic)
    raise ValueError(f"unsupported sample at position {order}: {value!r}")


def review_magnetic_tracks(
    samples: Iterable[Any],
    bands: Mapping[str, Any] | Sequence[Any],
    true_interval: Any | NoneType = None,
    turn_limit: Any | NoneType = None,
    shift_limit: Any | NoneType = None,
    shift_positions: Iterable[int] | NoneType = None,
    reset_positions: Iterable[int] | NoneType = None,
    variation_intervals: Mapping[str, Any] | NoneType = None,
) -> ReviewReport:
    """
    Review magnetic RMC/VTG tracks against a calibration work order.

    :param Iterable[Any] samples: ordered samples.  Each item may be a
        :class:`TrackSample`, a mapping with ``magnetic_track``/``band``/
        ``views``, an ``NMEAMessage`` RMC/VTG, or a numeric magnetic track.
    :param Mapping[str, Any] | Sequence[Any] bands: mapping of band name
        to ``CalibrationBand``/``(zero, step)``, or a single band
        definition for all samples.
    :param Any true_interval: allowed true track interval as
        ``(start, stop)`` or :class:`AngularInterval`, traversed in the
        increasing direction.  ``(0, 360)`` means the whole circle.  If
        None, only explicit per-band variation intervals constrain the
        bands.
    :param Any | NoneType turn_limit: approved consecutive true turn
        (None = do not check turns).
    :param Any | NoneType shift_limit: approved absolute variation change
        at a band boundary (None = do not check shifts).
    :param Iterable[int] | NoneType shift_positions: sample boundary
        positions where a band change is permitted.  Positions are the
        index of the later sample (1 means between samples 0 and 1).
        None means no band change is approved.
    :param Iterable[int] | NoneType reset_positions: boundary positions
        where the consecutive pair is skipped.
    :param Mapping[str, Any] | NoneType variation_intervals: optional
        explicit allowed variation interval per band, intersected with
        the interval derived from true tracks.
    :return: review report
    :rtype: ReviewReport
    :raises: ValueError for invalid input
    """

    sample_list = [
        _normalize_sample(value, order, "default")
        for order, value in enumerate(samples)
    ]
    if not sample_list:
        raise ValueError("at least one sample is required")

    if isinstance(bands, Mapping):
        band_map = {}
        for name, value in bands.items():
            band = _band_def(value)
            band_map[str(name)] = CalibrationBand(
                name=str(name), zero=band.zero, step=band.step
            )
        # A lone band is the implicit band for samples which did not
        # name one (for example bare numeric tracks).
        if len(band_map) == 1:
            only_name = next(iter(band_map))
            for index, sample in enumerate(sample_list):
                if sample.band == "default":
                    sample_list[index] = TrackSample(
                        order=sample.order,
                        band=only_name,
                        magnetic_track=sample.magnetic_track,
                        views=sample.views,
                        key=sample.key,
                    )
    else:
        # A single (zero, step) or CalibrationBand applies to every band.
        single = _band_def(bands)
        names = {sample.band for sample in sample_list}
        band_map = {
            name: CalibrationBand(name=name, zero=single.zero, step=single.step)
            for name in names
        }

    angular = None if true_interval is None else _angular_from(true_interval)
    shift_positions_set = _positions(shift_positions, len(sample_list), "shift")
    reset_positions_set = _positions(reset_positions, len(sample_list), "reset")

    failures = []
    band_ranges: dict[str, list[ClosedInterval]] = {}
    band_orders: dict[str, list[int]] = {}

    for sample in sample_list:
        if sample.band not in band_map:
            raise ValueError(
                f"sample {sample.order} refers to unknown band {sample.band!r}"
            )
        band_orders.setdefault(sample.band, []).append(sample.order)
        if sample.magnetic_track is None:
            failures.append(
                f"sample {sample.order}: blank magnetic track; no usable reading"
            )

    # Derive allowed variation ranges.  Explicit variation intervals
    # are plain signed ranges, not angular intervals, and still have to
    # agree with the work-order true-track window.
    for name, band in band_map.items():
        if variation_intervals and name in variation_intervals:
            band_ranges[name] = [_interval_from(variation_intervals[name])]
        else:
            band_ranges[name] = [ClosedInterval(Decimal("-180"), Decimal("180"))]

    for sample in sample_list:
        name = sample.band
        if angular is None or sample.magnetic_track is None:
            continue
        ranges = _variation_ranges(angular, sample.magnetic_track)
        band_ranges[name] = list(_intersect_ranges(band_ranges[name], ranges))
        if not band_ranges[name]:
            failures.append(
                f"band {name}: sample {sample.order} cannot place true track "
                f"{sample.magnetic_track} inside {angular.as_tuple()}"
            )
        # A view which carries an observed true angle constrains the
        # variation directly: magnetic + variation must match it.
        for view in sample.views:
            if view.true_track is None:
                continue
            observed = _angle_delta(sample.magnetic_track, view.true_track)
            band_ranges[name] = list(
                _intersect_ranges(
                    band_ranges[name], (ClosedInterval(observed, observed),)
                )
            )
            if not band_ranges[name]:
                failures.append(
                    f"band {name}: sample {sample.order} observed true track "
                    f"{view.true_track} does not match the magnetic track"
                )

    bands_audit = {}
    band_detents = {}
    for name, band in band_map.items():
        ranges = tuple(_dedupe_ranges(band_ranges.get(name, ())))
        values = []
        for interval in ranges:
            values.extend(band.detents(interval.start, interval.stop))
        # The same detent can arise from adjacent ranges; preserve order.
        unique_values = tuple(dict.fromkeys(values))
        band_detents[name] = unique_values
        bands_audit[name] = BandAudit(
            name=name,
            zero=band.zero,
            step=band.step,
            allowed_variation=tuple(item.as_tuple() for item in ranges),
            detents=unique_values,
            sample_orders=tuple(band_orders.get(name, ())),
        )
        if not unique_values:
            failures.append(
                f"band {name}: no usable detent in allowed variation "
                f"{[item.as_tuple() for item in ranges]}"
            )

    # Band changes are reviewed first, since a cross-band turn depends on
    # which detent pair is available.
    shifts = []
    shift_index = {}
    change_count = 0
    for index in range(1, len(sample_list)):
        before, after = sample_list[index - 1], sample_list[index]
        if before.band == after.band:
            continue
        change_count += 1
        allowed = index in shift_positions_set and change_count == 1
        note = None
        pairs = ()
        if not allowed:
            note = (
                f"band change at sample {index} is not approved"
                if change_count == 1
                else f"band change at sample {index} exceeds one approved change"
            )
            failures.append(
                f"samples {before.order}->{after.order}: {note}"
            )
        else:
            before_values = band_detents.get(before.band, ())
            after_values = band_detents.get(after.band, ())
            if before_values and after_values:
                pairs = feasible_shifts(before_values, after_values, shift_limit)
            if not pairs:
                note = (
                    "no detent pair within approved shift"
                    if shift_limit is not None
                    else "no usable detent pair"
                )
                failures.append(
                    f"band change {before.band}->{after.band} at sample "
                    f"{index}: {note}"
                )
        shift_index[index] = len(shifts)
        shifts.append(
            ShiftAudit(
                position=index,
                before_order=before.order,
                after_order=after.order,
                before_band=before.band,
                after_band=after.band,
                allowed=allowed,
                limit=None if shift_limit is None else float(_decimal(shift_limit)),
                pairs=pairs,
                note=note,
            )
        )

    # Turn checks.  Within a band all samples share one variation, so the
    # turn is independent of which detent is eventually chosen.  Across
    # a band boundary the turn depends on the detent pair; it passes if
    # at least one finite pair makes the cross-boundary turn fit.
    turns = []
    for index in range(1, len(sample_list)):
        before, after = sample_list[index - 1], sample_list[index]
        skipped = index in reset_positions_set
        turn = None
        passed = True
        note = None
        if before.magnetic_track is None or after.magnetic_track is None:
            passed = False
            note = "blank magnetic track; turn not measurable"
            turns.append(
                TurnAudit(
                    before.order,
                    after.order,
                    before.band,
                    after.band,
                    None,
                    None,
                    None,
                    None if turn_limit is None else float(_decimal(turn_limit)),
                    passed,
                    skipped,
                    note,
                )
            )
            if not skipped:
                failures.append(
                    f"samples {before.order}->{after.order}: blank magnetic track"
                )
            continue
        if skipped:
            turns.append(
                TurnAudit(
                    before.order,
                    after.order,
                    before.band,
                    after.band,
                    None,
                    None,
                    None,
                    None if turn_limit is None else float(_decimal(turn_limit)),
                    True,
                    True,
                    "approved reset: pair skipped",
                )
            )
            continue
        if before.band == after.band:
            # Same band: the shared variation cancels from the turn.
            true_before = float(_decimal(before.magnetic_track))
            true_after = float(_decimal(after.magnetic_track))
            turn = true_turn(before.magnetic_track, after.magnetic_track)
            limit_d = None if turn_limit is None else _decimal(turn_limit)
            passed = limit_d is None or abs(_decimal(turn)) <= limit_d
            if not passed:
                note = f"true turn {turn} exceeds {turn_limit}"
                failures.append(
                    f"samples {before.order}->{after.order}: {note}"
                )
        else:
            audit = shifts[shift_index[index]]
            pairs = audit.pairs
            turn = true_turn(before.magnetic_track, after.magnetic_track)
            if pairs and turn_limit is not None:
                limit_d = _decimal(turn_limit)
                feasible = [
                    pair
                    for pair in pairs
                    if abs(
                        _decimal(
                            true_turn(
                                before.magnetic_track,
                                after.magnetic_track,
                                pair.before,
                                pair.after,
                            )
                        )
                    )
                    <= limit_d
                ]
                if not feasible:
                    note = f"no detent pair keeps true turn within {turn_limit}"
                    failures.append(
                        f"band change {before.band}->{after.band} at sample "
                        f"{index}: {note}"
                    )
                else:
                    pairs = tuple(feasible)
                    note = "band change; turn fitted by selected detent pair"
                shifts[shift_index[index]] = ShiftAudit(
                    position=audit.position,
                    before_order=audit.before_order,
                    after_order=audit.after_order,
                    before_band=audit.before_band,
                    after_band=audit.after_band,
                    allowed=audit.allowed,
                    limit=audit.limit,
                    pairs=pairs,
                    note=note or audit.note,
                )
                passed = bool(feasible)
                if pairs:
                    true_before = float(
                        true_track(before.magnetic_track, pairs[0].before)
                    )
                    true_after = float(
                        true_track(after.magnetic_track, pairs[0].after)
                    )
                    turn = shortest_turn(true_before, true_after)
            else:
                true_before = float(_decimal(before.magnetic_track))
                true_after = float(_decimal(after.magnetic_track))
                passed = bool(pairs)
        turns.append(
            TurnAudit(
                before.order,
                after.order,
                before.band,
                after.band,
                true_before,
                true_after,
                turn,
                None if turn_limit is None else float(_decimal(turn_limit)),
                passed,
                skipped,
                note,
            )
        )

    # For a single band with multiple candidate detents, report every
    # candidate; true tracks are not unique until a detent is chosen.
    # When only one candidate exists we can fill in true tracks.
    sample_audits = []
    true_allowed = () if angular is None else (angular.as_tuple(),)
    for sample in sample_list:
        index = sample.order
        values = band_detents.get(sample.band, ())
        allowed = bands_audit[sample.band].allowed_variation
        true_value = None
        if len(values) == 1 and sample.magnetic_track is not None:
            true_value = true_track(sample.magnetic_track, values[0])
        # Attach the turn which ends at this sample (if any).
        turn_info = turns[index - 1] if index > 0 else None
        sample_audits.append(
            SampleAudit(
                order=sample.order,
                band=sample.band,
                key=sample.key,
                readings=tuple(view.as_reading() for view in sample.views),
                magnetic_track=sample.magnetic_track,
                allowed_true=true_allowed,
                allowed_variation=allowed,
                true_track=true_value,
                turn=None if turn_info is None else turn_info.turn,
                turn_limit=None if turn_info is None else turn_info.limit,
                skipped=False if turn_info is None else turn_info.skipped,
                note=(
                    None
                    if sample.magnetic_track is not None
                    else "blank magnetic track; no measured value"
                ),
            )
        )

    closable = not failures
    return ReviewReport(
        allowed_true=() if angular is None else (angular.as_tuple(),),
        bands=bands_audit,
        samples=tuple(sample_audits),
        turns=tuple(turns),
        shifts=tuple(shifts),
        closable=closable,
        failures=tuple(failures),
        shift_positions=tuple(sorted(shift_positions_set)),
        reset_positions=tuple(sorted(reset_positions_set)),
    )


def _positions(
    values: Iterable[int] | NoneType, sample_count: int, name: str
) -> set[int]:
    """Normalize a set of sample-boundary positions."""

    if values is None:
        return set()
    result = set()
    for value in values:
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f"{name} position must be an integer, not {value!r}")
        if not 1 <= value < sample_count:
            raise ValueError(
                f"{name} position {value} must be between 1 and {sample_count - 1}"
            )
        result.add(value)
    return result


def review_rmc_vtg(
    rmc_messages: Sequence[Any],
    vtg_messages: Sequence[Any] | NoneType = None,
    **kwargs,
) -> ReviewReport:
    """
    Review parsed RMC and VTG messages, pairing views by sample order.

    ``rmc_messages`` and ``vtg_messages`` are paired by position.  A
    missing VTG view leaves the RMC reading in place.  All other keyword
    arguments are passed to :func:`review_magnetic_tracks`.

    :param Sequence[Any] rmc_messages: RMC messages in sample order
    :param Sequence[Any] | NoneType vtg_messages: VTG messages in the
        same sample order (None = none)
    :param kwargs: arguments for :func:`review_magnetic_tracks`
    :return: review report
    """

    vtg_list = list(vtg_messages) if vtg_messages is not None else []
    samples = []
    default_band = kwargs.pop("band", "default")
    for order, rmc in enumerate(rmc_messages):
        views = views_from_message(rmc)
        if order < len(vtg_list) and vtg_list[order] is not None:
            views.extend(views_from_message(vtg_list[order]))
        samples.append(TrackSample.from_views(order, default_band, views))
    return review_magnetic_tracks(samples, **kwargs)


# Common aliases used by callers which prefer shorter names.
shortest_angle = shortest_turn
circular_difference = angle_difference
magnetic_variation = signed_variation
detent_grid = detent_values

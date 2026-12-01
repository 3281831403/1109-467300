"""
GNSS quality helpers.

An NMEA ``GST`` sentence describes a one-sigma error ellipse:

* ``stdMajor`` / ``stdMinor`` - semi-major / semi-minor standard deviations
* ``orient`` - major-axis orientation, degrees clockwise from true north
* ``stdLat`` / ``stdLong`` - the receiver's reported north / east standard
  deviations.  These are marginal projections, not independent axes of the
  ellipse, and they do not follow a local mapping frame which is rotated
  relative to east/north.

This module provides two related facilities:

:class:`GSTQuality`
    Preserves the original sentence and reported values, and projects the
    full ellipse covariance onto any supplied orthonormal local axes.

:class:`QualityTable`
    Handles legacy records which report only ``stdMajor``, ``stdMinor`` and
    *rounded* ``stdLat`` / ``stdLong`` values, with no ``orient``.  A registered
    last-digit quantum turns each reported value into a truth interval.  Records
    sharing a mounting base share one unknown base azimuth; the half-turn
    symmetry of an ellipse is retained as a set of possible orientations and
    solved jointly, never by choosing a convenient mirror branch per record.

Angles are degrees clockwise from true north.  Standard deviations are
one-sigma values in the same linear unit as the GNSS output.
"""

# pylint: disable=invalid-name, too-many-instance-attributes

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import time
from enum import Enum
from typing import Iterable, Sequence

import pynmeagps.exceptions as nme

__all__ = [
    "Axis",
    "GSTQuality",
    "LocalAxes",
    "Precision",
    "QualityError",
    "QualityRecord",
    "QualityStatus",
    "QualityTable",
    "RecordResult",
]

_EPS = 1e-12
_UNIT_TOL = 1e-6
_ANGLE_TOL = 1e-9
_HALF_TURN = 180.0
_FULL_TURN = 360.0
_DEFAULT_QUANTUM = 1e-5


class QualityError(nme.NMEAError):
    """Quality calculation or input error."""


class QualityStatus(str, Enum):
    """Quality-table verdict."""

    PASS = "PASS"
    """The upper one-sigma bound is within the limit on both axes."""

    FAIL = "FAIL"
    """The lower one-sigma bound exceeds the limit on at least one axis."""

    UNDETERMINED = "UNDETERMINED"
    """The possible interval straddles the limit, or no limit was supplied."""


@dataclass(frozen=True)
class Axis:
    """
    A local horizontal axis.

    :param str name: axis name, e.g. ``"chart_x"``
    :param float east: east component of the unit axis
    :param float north: north component of the unit axis
    """

    name: str
    east: float
    north: float

    def __post_init__(self):
        mag = math.hypot(self.east, self.north)
        if not math.isfinite(mag) or mag < _EPS:
            raise QualityError(f"Axis {self.name!r} has zero or non-finite length.")
        if abs(mag - 1.0) > _UNIT_TOL:
            raise QualityError(
                f"Axis {self.name!r} must be a unit vector (length={mag:.12g})."
            )

    @property
    def azimuth(self) -> float:
        """Azimuth of the positive axis, degrees clockwise from north."""

        azimuth = math.degrees(math.atan2(self.east, self.north))
        return _round_angle(azimuth % _FULL_TURN)


@dataclass(frozen=True)
class LocalAxes:
    """
    An orthonormal pair of local horizontal axes.

    A pair may be left- or right-handed; both components are transformed
    independently, so handedness does not affect standard deviations.

    :param Axis x: first local axis
    :param Axis y: second local axis
    """

    x: Axis
    y: Axis

    def __post_init__(self):
        dot = self.x.east * self.y.east + self.x.north * self.y.north
        if abs(dot) > _UNIT_TOL:
            raise QualityError(
                f"Local axes {self.x.name!r} and {self.y.name!r} are not "
                f"orthogonal (dot product={dot:.12g})."
            )

    @property
    def is_east_north(self) -> bool:
        """True if the axes are the standard east/north axes."""

        return (
            abs(self.x.east - 1.0) <= _UNIT_TOL
            and abs(self.x.north) <= _UNIT_TOL
            and abs(self.y.east) <= _UNIT_TOL
            and abs(self.y.north - 1.0) <= _UNIT_TOL
        )

    @classmethod
    def east_north(cls) -> "LocalAxes":
        """Return the standard east/north axes."""

        return cls(Axis("east", 1.0, 0.0), Axis("north", 0.0, 1.0))

    @classmethod
    def from_azimuths(
        cls,
        x_azimuth: float,
        y_azimuth: float,
        *,
        x_name: str = "x",
        y_name: str = "y",
        tolerance: float = 1e-7,
    ) -> "LocalAxes":
        """
        Build a pair from two azimuths in degrees clockwise from north.

        :param float x_azimuth: azimuth of the first axis
        :param float y_azimuth: azimuth of the second axis
        :param str x_name: name of the first axis
        :param str y_name: name of the second axis
        :param float tolerance: maximum orthogonality error, degrees
        :return: local axes
        :rtype: LocalAxes
        :raises: QualityError if the axes are not orthogonal
        """

        ax = _axis_from_azimuth(x_name, x_azimuth)
        ay = _axis_from_azimuth(y_name, y_azimuth)
        dot = ax.east * ay.east + ax.north * ay.north
        if abs(dot) > math.sin(math.radians(tolerance)) + _UNIT_TOL:
            raise QualityError(
                f"Azimuths {x_azimuth} and {y_azimuth} are not orthogonal."
            )
        return cls(ax, ay)

    @classmethod
    def rotated_from_east_north(
        cls, rotation: float, *, x_name: str = "x", y_name: str = "y"
    ) -> "LocalAxes":
        """
        Build axes by rotating east/north clockwise by ``rotation`` degrees.

        The local x axis starts at east and the local y axis at north.  A chart
        whose axes are skewed 30 degrees uses ``rotation=30``.

        :param float rotation: clockwise rotation from east/north, degrees
        :return: local axes
        :rtype: LocalAxes
        """

        return cls(
            _axis_from_azimuth(x_name, 90.0 + rotation),
            _axis_from_azimuth(y_name, rotation),
        )

    @classmethod
    def from_matrix(
        cls,
        matrix: Sequence[Sequence[float]],
        *,
        x_name: str = "x",
        y_name: str = "y",
    ) -> "LocalAxes":
        """
        Build axes from the project's 2x2 east/north-to-local linear map.

        Each row is ``(east, north)`` for one local axis.  Rows must be
        orthonormal; they may form a reflection.

        :param matrix: two rows of ``(east, north)`` coefficients
        :return: local axes
        :rtype: LocalAxes
        """

        rows = list(matrix)
        if len(rows) != 2 or any(len(row) != 2 for row in rows):
            raise QualityError("Local axis matrix must be 2x2.")
        return cls(
            Axis(x_name, float(rows[0][0]), float(rows[0][1])),
            Axis(y_name, float(rows[1][0]), float(rows[1][1])),
        )

    def covariance(self, east_var: float, north_var: float, cov: float) -> tuple:
        """
        Project an E/N covariance matrix onto these axes.

        :param float east_var: variance along east
        :param float north_var: variance along north
        :param float cov: E/N covariance
        :return: ``(x_var, y_var, x_y_cov)``
        :rtype: tuple
        """

        xv = (
            self.x.east * self.x.east * east_var
            + 2.0 * self.x.east * self.x.north * cov
            + self.x.north * self.x.north * north_var
        )
        yv = (
            self.y.east * self.y.east * east_var
            + 2.0 * self.y.east * self.y.north * cov
            + self.y.north * self.y.north * north_var
        )
        xyc = (
            self.x.east * self.y.east * east_var
            + (self.x.east * self.y.north + self.x.north * self.y.east) * cov
            + self.x.north * self.y.north * north_var
        )
        return _clamp_zero(xv), _clamp_zero(yv), xyc

    def project(self, east: float, north: float) -> tuple:
        """
        Project a constant E/N displacement onto these axes.

        :param float east: east component
        :param float north: north component
        :return: ``(x, y)``
        :rtype: tuple
        """

        return (
            self.x.east * east + self.x.north * north,
            self.y.east * east + self.y.north * north,
        )


@dataclass(frozen=True)
class Precision:
    """
    Last-digit rounding quantum for a reported value.

    A value reported as ``value`` with quantum ``quantum`` represents the
    closed interval ``[value - quantum/2, value + quantum/2]``.

    :param float quantum: last-digit quantum in the value's units
    """

    quantum: float

    def __post_init__(self):
        if not _finite_nonneg(self.quantum) or self.quantum <= 0:
            raise QualityError("Precision quantum must be finite and positive.")

    def interval(self, value: float) -> tuple:
        """Return the closed interval covered by a rounded value."""

        half = 0.5 * self.quantum
        return float(value) - half, float(value) + half

    def contains(self, value: float, truth: float) -> bool:
        """True if ``truth`` could have been reported as ``value``."""

        low, high = self.interval(value)
        return low - _EPS <= truth <= high + _EPS

    @classmethod
    def from_string(cls, text: str) -> "Precision":
        """
        Derive the quantum from a decimal string such as ``"0.01"``.

        :param str text: decimal representation
        :return: precision
        :rtype: Precision
        """

        txt = str(text).strip()
        if not txt:
            raise QualityError("Cannot derive precision from an empty string.")
        try:
            float(txt)
            if "e" in txt.lower():
                return cls(10.0 ** int(txt.lower().split("e", 1)[1]))
            if "." in txt:
                return cls(10.0 ** (-len(txt.split(".", 1)[1])))
            return cls(1.0)
        except (TypeError, ValueError, OverflowError) as err:
            raise QualityError(f"Invalid precision {text!r}.") from err


@dataclass(frozen=True)
class GSTQuality:
    """
    Quality derived from one GST/GSTH sentence.

    ``std_major``, ``std_minor``, ``orient``, ``std_lat``, ``std_long`` and
    ``std_alt`` are exactly the receiver-reported values.  The local-axis
    properties are derived from the full error ellipse, not from the reported
    N/S and E/W marginals.

    :param str sentence: original sentence without the terminator
    :param str identity: sentence identity, e.g. ``GNGST``
    :param time | None sentence_time: UTC time reported by the sentence
    :param float range_rms: reported range RMS
    :param float std_major: reported semi-major one-sigma value
    :param float std_minor: reported semi-minor one-sigma value
    :param float | None orient: reported ellipse orientation from north
    :param float | None std_lat: reported north standard deviation
    :param float | None std_long: reported east standard deviation
    :param float | None std_alt: reported altitude standard deviation
    :param LocalAxes axes: target local axes
    :param Precision | None precision: last-digit quantum of the sentence
    :param str | None source: optional source/instrument identifier
    """

    sentence: str
    identity: str
    sentence_time: time | None
    range_rms: float
    std_major: float
    std_minor: float
    orient: float | None
    std_lat: float | None
    std_long: float | None
    std_alt: float | None
    axes: LocalAxes
    precision: Precision | None = None
    source: str | None = None

    def __post_init__(self):
        for nam in ("range_rms", "std_major", "std_minor"):
            if not _finite_nonneg(getattr(self, nam)):
                raise QualityError(f"{nam} must be finite and non-negative.")
        if self.orient is not None:
            if not math.isfinite(float(self.orient)):
                raise QualityError("orient must be finite when supplied.")
            object.__setattr__(self, "orient", float(self.orient) % _HALF_TURN)
        if not isinstance(self.axes, LocalAxes):
            raise QualityError("axes must be a LocalAxes instance.")

    @classmethod
    def from_message(
        cls,
        message: object,
        axes: LocalAxes | None = None,
        *,
        rotation: float | None = None,
        sentence: str | bytes | None = None,
        source: str | None = None,
    ) -> "GSTQuality":
        """
        Create quality data from a parsed GST or GSTH message.

        ``axes`` takes precedence over ``rotation``.  ``rotation`` rotates the
        standard east/north axes clockwise.  If neither is supplied, the
        standard east/north axes are used.

        :param message: parsed ``NMEAMessage`` with msgID ``GST``/``GSTH``
        :param LocalAxes | None axes: target local axes (None)
        :param float | None rotation: clockwise rotation from east/north (None)
        :param str | bytes | None sentence: original sentence, if available
        :param str | None source: optional source/instrument identifier
        :return: quality data
        :rtype: GSTQuality
        :raises: QualityError if the message is not a usable GST sentence
        """

        msgid = str(getattr(message, "msgID", "")).upper()
        if msgid not in ("GST", "GSTH"):
            raise QualityError(f"Expected a GST or GSTH message, got {msgid!r}.")

        vals = {
            nam: getattr(message, nam, None)
            for nam in (
                "time",
                "rangeRms",
                "stdMajor",
                "stdMinor",
                "orient",
                "stdLat",
                "stdLong",
                "stdAlt",
            )
        }
        for nam in ("rangeRms", "stdMajor", "stdMinor"):
            if not _finite_nonneg(vals[nam]):
                raise QualityError(f"GST field {nam} is missing or invalid.")

        if axes is None:
            axes = (
                LocalAxes.rotated_from_east_north(float(rotation))
                if rotation is not None
                else LocalAxes.east_north()
            )
        if not isinstance(axes, LocalAxes):
            raise QualityError("axes must be a LocalAxes instance.")

        raw = _sentence_from_message(message) if sentence is None else sentence
        if isinstance(raw, bytes):
            raw = raw.decode("ascii", "replace")
        raw = raw.strip().rstrip("\r\n") if isinstance(raw, str) else ""

        return cls(
            sentence=raw,
            identity=_identity(message),
            sentence_time=vals["time"] if isinstance(vals["time"], time) else None,
            range_rms=float(vals["rangeRms"]),
            std_major=float(vals["stdMajor"]),
            std_minor=float(vals["stdMinor"]),
            orient=_opt_float(vals["orient"]),
            std_lat=_opt_float(vals["stdLat"]),
            std_long=_opt_float(vals["stdLong"]),
            std_alt=_opt_float(vals["stdAlt"]),
            axes=axes,
            precision=_precision_from_sentence(raw, (6, 7)) if raw else None,
            source=source,
        )

    @classmethod
    def from_sentence(
        cls,
        sentence: str | bytes,
        axes: LocalAxes | None = None,
        *,
        rotation: float | None = None,
        source: str | None = None,
        validate: bool = True,
    ) -> "GSTQuality":
        """
        Parse a GST sentence directly and derive quality data.

        The exact sentence supplied is retained in the result.

        :param str | bytes sentence: GST sentence
        :param LocalAxes | None axes: target local axes (None)
        :param float | None rotation: clockwise rotation from east/north (None)
        :param str | None source: optional source/instrument identifier
        :param bool validate: validate the checksum (True)
        :return: quality data
        :rtype: GSTQuality
        """

        from pynmeagps.nmeareader import NMEAReader  # avoid an import cycle
        from pynmeagps.nmeatypes_core import VALCKSUM, VALNONE

        raw = sentence.encode("ascii") if isinstance(sentence, str) else sentence
        msg = NMEAReader.parse(raw, validate=VALCKSUM if validate else VALNONE)
        return cls.from_message(
            msg, axes, rotation=rotation, sentence=sentence, source=source
        )

    @property
    def reported(self) -> dict:
        """Reported values as a dictionary."""

        return {
            "range_rms": self.range_rms,
            "std_major": self.std_major,
            "std_minor": self.std_minor,
            "orient": self.orient,
            "std_lat": self.std_lat,
            "std_long": self.std_long,
            "std_alt": self.std_alt,
        }

    @property
    def precision_quantum(self) -> float | None:
        """Last-digit quantum of the reported values, if known."""

        return None if self.precision is None else self.precision.quantum

    @property
    def reported_azimuths(self) -> tuple:
        """
        Ellipse azimuths implied by the *reported* (rounded) marginals.

        This is provided for audit only.  It is not used for the local-axis
        standard deviations above, which come from the faithful ellipse.
        """

        if self.orient is None:
            return ()
        half = None if self.precision is None else 0.5 * self.precision.quantum
        if half is None or self.std_lat is None or self.std_long is None:
            return tuple(_split_halfturn((self.orient, self.orient)))
        lat_lo, lat_hi = self.std_lat - half, self.std_lat + half
        lon_lo, lon_hi = self.std_long - half, self.std_long + half
        return _ellipse_azimuth_intervals(
            max(self.std_major, self.std_minor),
            min(self.std_major, self.std_minor),
            lat_lo,
            lat_hi,
            lon_lo,
            lon_hi,
        )

    @property
    def covariance(self) -> tuple:
        """
        One-sigma E/N covariance ``(east_var, north_var, cov)``.

        When ``orient`` is present, it is derived from the full ellipse.  When
        it is absent, the reported N/S and E/W marginals are used as a diagonal
        covariance; this is only valid on the east/north axes.
        """

        if self.orient is None:
            if self.std_major <= _EPS and self.std_minor <= _EPS:
                return 0.0, 0.0, 0.0
            if abs(self.std_major - self.std_minor) <= _EPS:
                # A circular ellipse is rotation-invariant; its common radius
                # is authoritative even if the rounded marginals differ.
                return self.std_major**2, self.std_major**2, 0.0
            return self._marginal_covariance()

        major = max(self.std_major, self.std_minor)
        minor = min(self.std_major, self.std_minor)
        if major <= _EPS and minor <= _EPS:
            return self._marginal_covariance()
        return _ellipse_covariance(major, minor, self.orient)

    def _marginal_covariance(self) -> tuple:
        if self.std_lat is None or self.std_long is None:
            if self.std_major <= _EPS and self.std_minor <= _EPS:
                return 0.0, 0.0, 0.0
            raise QualityError(
                "GST has no orient and no usable stdLat/stdLong marginals."
            )
        return float(self.std_long) ** 2, float(self.std_lat) ** 2, 0.0

    @property
    def local_covariance(self) -> tuple:
        """Covariance ``(x_var, y_var, x_y_cov)`` on the target local axes."""

        if (
            self.orient is None
            and not self.axes.is_east_north
            and abs(self.std_major - self.std_minor) > _EPS
        ):
            raise QualityError(
                "Cannot rotate GST stdLat/stdLong onto local axes without orient."
            )
        return self.axes.covariance(*self.covariance)

    @property
    def std_x(self) -> float:
        """One-sigma standard deviation on the first local axis."""

        return math.sqrt(max(0.0, self.local_covariance[0]))

    @property
    def std_y(self) -> float:
        """One-sigma standard deviation on the second local axis."""

        return math.sqrt(max(0.0, self.local_covariance[1]))

    @property
    def axis_std(self) -> tuple:
        """``(std_x, std_y)`` on the target local axes."""

        return self.std_x, self.std_y

    @property
    def bounds_x(self) -> tuple:
        """Degenerate one-sigma bounds on the first local axis."""

        value = self.std_x
        return value, value

    @property
    def bounds_y(self) -> tuple:
        """Degenerate one-sigma bounds on the second local axis."""

        value = self.std_y
        return value, value

    @property
    def std_east(self) -> float:
        """One-sigma standard deviation on east, from the ellipse."""

        return math.sqrt(max(0.0, self.covariance[0]))

    @property
    def std_north(self) -> float:
        """One-sigma standard deviation on north, from the ellipse."""

        return math.sqrt(max(0.0, self.covariance[1]))

    @property
    def reported_std_east(self) -> float | None:
        """Reported (unrotated) east standard deviation, for traceability."""

        return self.std_long

    @property
    def reported_std_north(self) -> float | None:
        """Reported (unrotated) north standard deviation, for traceability."""

        return self.std_lat

    def as_dict(self) -> dict:
        """JSON-friendly representation including sentence and precision."""

        return {
            "sentence": self.sentence,
            "identity": self.identity,
            "time": (
                None if self.sentence_time is None else self.sentence_time.isoformat()
            ),
            "source": self.source,
            "reported": self.reported,
            "precision": self.precision_quantum,
            "axes": {
                "x": _axis_dict(self.axes.x),
                "y": _axis_dict(self.axes.y),
            },
            "local": {
                "std_x": self.std_x,
                "std_y": self.std_y,
                "bounds_x": list(self.bounds_x),
                "bounds_y": list(self.bounds_y),
            },
        }

    def __str__(self) -> str:
        return (
            f"GSTQuality(identity={self.identity}, "
            f"std_x={self.std_x:.6g}, std_y={self.std_y:.6g}, "
            f"sentence={self.sentence!r})"
        )


@dataclass(frozen=True)
class QualityRecord:
    """
    One error record for joint orientation/bound solving.

    The record may be legacy (no ``orient``) or may carry a definite
    orientation.  ``std_lat`` and ``std_long`` are the rounded reported values;
    ``precision`` is their registered last-digit quantum.  The semi-major and
    semi-minor axes are treated as known.

    ``install_offset`` is the instrument's azimuth relative to the shared base
    reference.  The total major-axis azimuth is ``base_azimuth + install_offset``.
    ``allowed_azimuth`` optionally limits that total azimuth, in degrees.

    :param str source: unique record identifier
    :param float std_major: reported semi-major one-sigma value
    :param float std_minor: reported semi-minor one-sigma value
    :param float std_lat: rounded reported north standard deviation
    :param float std_long: rounded reported east standard deviation
    :param str sentence: original sentence for audit/conflict reporting
    :param float | None orient: definite major-axis azimuth, if known (None)
    :param float orient_precision: quantum of ``orient``, degrees (0.0)
    :param Precision | None precision: quantum of ``std_lat``/``std_long``
    :param str | None base: shared mounting-base identifier (None = own base)
    :param float install_offset: install azimuth relative to the base (0.0)
    :param tuple[float, float] | None allowed_azimuth: allowed total azimuth
    :param float | None std_alt: reported altitude standard deviation (None)
    """

    source: str
    std_major: float
    std_minor: float
    std_lat: float
    std_long: float
    sentence: str = ""
    orient: float | None = None
    orient_precision: float = 0.0
    precision: Precision | None = None
    base: str | None = None
    install_offset: float = 0.0
    allowed_azimuth: tuple[float, float] | None = None
    std_alt: float | None = None

    def __post_init__(self):
        if not self.source:
            raise QualityError("Quality record source must be non-empty.")
        for nam in ("std_major", "std_minor"):
            if not _finite_nonneg(getattr(self, nam)) or float(getattr(self, nam)) <= 0:
                raise QualityError(f"{nam} must be finite and greater than zero.")
        for nam in ("std_lat", "std_long"):
            if not _finite_nonneg(getattr(self, nam)):
                raise QualityError(f"{nam} must be finite and non-negative.")
        if self.orient is not None:
            if not math.isfinite(float(self.orient)):
                raise QualityError("orient must be finite when supplied.")
            object.__setattr__(self, "orient", float(self.orient) % _HALF_TURN)
        if not _finite_nonneg(self.orient_precision):
            raise QualityError("orient_precision must be finite and non-negative.")
        if self.precision is None:
            if not self.sentence:
                raise QualityError(
                    "A registered Precision is required for rounded "
                    "stdLat/stdLong when no sentence is supplied."
                )
            object.__setattr__(
                self, "precision", _precision_from_sentence(self.sentence, (6, 7))
            )
        if not isinstance(self.precision, Precision):
            raise QualityError("precision must be a Precision instance.")
        if not math.isfinite(float(self.install_offset)):
            raise QualityError("install_offset must be finite.")
        if self.allowed_azimuth is not None:
            low, high = self.allowed_azimuth
            if not (math.isfinite(float(low)) and math.isfinite(float(high))):
                raise QualityError("allowed_azimuth must contain finite angles.")
            if abs(float(high) - float(low)) > _FULL_TURN:
                raise QualityError("allowed_azimuth cannot span more than 360 degrees.")

    @classmethod
    def from_sentence(
        cls,
        sentence: str | bytes,
        *,
        source: str,
        precision: Precision | float | None = None,
        base: str | None = None,
        install_offset: float = 0.0,
        allowed_azimuth: tuple[float, float] | None = None,
    ) -> "QualityRecord":
        """
        Read a GST sentence into a record.

        If ``precision`` is omitted, the quantum is read from the textual
        ``stdLat``/``stdLong`` fields.  A non-empty ``orient`` field makes the
        record a definite-orientation record; an empty one leaves it legacy.

        :param str | bytes sentence: GST sentence
        :param str source: record identifier
        :param Precision | float | None precision: registered quantum
        :return: quality record
        :rtype: QualityRecord
        """

        from pynmeagps.nmeareader import NMEAReader  # avoid an import cycle

        raw = sentence.decode("ascii") if isinstance(sentence, bytes) else sentence
        msg = NMEAReader.parse(raw.encode("ascii"))
        if str(getattr(msg, "msgID", "")).upper() not in ("GST", "GSTH"):
            raise QualityError("Expected a GST or GSTH sentence.")
        for nam in ("stdMajor", "stdMinor", "stdLat", "stdLong"):
            if not _finite_nonneg(getattr(msg, nam, None)):
                raise QualityError(f"GST field {nam} is missing or invalid.")
        if precision is None:
            precision = _precision_from_sentence(raw, (6, 7))
        elif not isinstance(precision, Precision):
            precision = Precision(float(precision))
        orient = _opt_float(getattr(msg, "orient", None))
        oprec = 0.0
        if orient is not None:
            oprec = _quantum_from_fields(raw, (5,))
        return cls(
            source=source,
            std_major=float(msg.stdMajor),
            std_minor=float(msg.stdMinor),
            std_lat=float(msg.stdLat),
            std_long=float(msg.stdLong),
            sentence=raw.strip().rstrip("\r\n"),
            orient=orient,
            orient_precision=oprec,
            precision=precision,
            base=base,
            install_offset=install_offset,
            allowed_azimuth=allowed_azimuth,
            std_alt=_opt_float(getattr(msg, "stdAlt", None)),
        )

    @classmethod
    def from_gst(
        cls,
        gst: GSTQuality,
        *,
        source: str | None = None,
        base: str | None = None,
        install_offset: float = 0.0,
        allowed_azimuth: tuple[float, float] | None = None,
    ) -> "QualityRecord":
        """
        Adapt a :class:`GSTQuality` into a table record.

        :param GSTQuality gst: source quality data
        :return: quality record
        :rtype: QualityRecord
        """

        if not isinstance(gst, GSTQuality):
            raise QualityError("gst must be a GSTQuality instance.")
        if gst.std_lat is None or gst.std_long is None:
            raise QualityError("GST record has no stdLat/stdLong values.")
        if gst.precision is None:
            raise QualityError(
                "GST record needs a derived or registered precision quantum."
            )
        return cls(
            source=source or gst.source or gst.identity,
            std_major=gst.std_major,
            std_minor=gst.std_minor,
            std_lat=gst.std_lat,
            std_long=gst.std_long,
            sentence=gst.sentence,
            orient=gst.orient,
            orient_precision=(
                0.0
                if gst.precision is None
                else _quantum_from_fields(gst.sentence, (5,))
            ),
            precision=gst.precision,
            base=base,
            install_offset=install_offset,
            allowed_azimuth=allowed_azimuth,
            std_alt=gst.std_alt,
        )

    @property
    def base_id(self) -> str:
        """Mounting-base identity; an omitted base is unique to the record."""

        return self.base if self.base is not None else f"__record__:{self.source}"

    @property
    def major(self) -> float:
        """Larger of the two ellipse semi-axes."""

        return max(self.std_major, self.std_minor)

    @property
    def minor(self) -> float:
        """Smaller of the two ellipse semi-axes."""

        return min(self.std_major, self.std_minor)

    @property
    def is_circular(self) -> bool:
        """True if the ellipse is circular (orientation has no effect)."""

        return abs(self.major - self.minor) <= _EPS

    @property
    def ellipse_intervals(self) -> tuple:
        """
        Azimuth intervals in ``[0, 180)`` implied by the rounded E/N values.

        The ellipse repeats after 180 degrees, so both mirror branches are
        returned.  An empty tuple means the rounded values are inconsistent
        with the supplied semi-axes.
        """

        lat_lo, lat_hi = self.precision.interval(self.std_lat)
        lon_lo, lon_hi = self.precision.interval(self.std_long)
        return _ellipse_azimuth_intervals(
            self.major, self.minor, lat_lo, lat_hi, lon_lo, lon_hi
        )

    @property
    def azimuth_intervals(self) -> tuple:
        """
        Feasible total major-axis azimuth intervals in ``[0, 180)``.

        A definite ``orient`` is used as-is (expanded by its own precision);
        otherwise the rounded E/N values are solved for both mirror branches.
        ``allowed_azimuth`` is intersected when supplied.
        """

        if self.orient is not None:
            half = 0.5 * self.orient_precision
            intervals = _split_halfturn((self.orient - half, self.orient + half))
        else:
            intervals = self.ellipse_intervals
        if self.allowed_azimuth is not None:
            allowed = _allowed_intervals(self.allowed_azimuth)
            intervals = _intersect_interval_sets(intervals, allowed)
        return tuple(intervals)

    @property
    def possible_azimuths(self) -> tuple:
        """Alias for :attr:`azimuth_intervals`."""

        return self.azimuth_intervals

    def bounds_on_axis(
        self, axis_azimuth: float, intervals: Sequence[tuple] | None = None
    ) -> tuple:
        """
        One-sigma bounds on an arbitrary horizontal axis.

        The axis is identified by its azimuth, degrees clockwise from north.
        The returned ``(low, high)`` covers every true azimuth in ``intervals``
        (by default, this record's own feasible intervals).

        :param float axis_azimuth: axis azimuth from north
        :param Sequence[tuple] | None intervals: feasible azimuth intervals
        :return: one-sigma bounds
        :rtype: tuple
        """

        ivs = self.azimuth_intervals if intervals is None else intervals
        if not ivs:
            raise QualityError(f"Record {self.source!r} has no feasible azimuth.")
        values = [
            _ellipse_axis_std(self.major, self.minor, az, axis_azimuth)
            for az in _extreme_sample_angles(ivs, axis_azimuth)
        ]
        return min(values), max(values)

    def bounds_east_north(
        self, intervals: Sequence[tuple] | None = None
    ) -> tuple:
        """
        Bounds on ``(east, north)`` for every feasible azimuth.

        :return: ``(east_low, east_high, north_low, north_high)``
        :rtype: tuple
        """

        elo, ehi = self.bounds_on_axis(90.0, intervals)
        nlo, nhi = self.bounds_on_axis(0.0, intervals)
        return elo, ehi, nlo, nhi


@dataclass(frozen=True)
class RecordResult:
    """
    One row of a :class:`QualityTable`.

    :param str source: record identifier
    :param str sentence: original sentence
    :param str base: mounting-base identifier
    :param QualityStatus status: verdict against the limit
    :param float | None limit: limit used for the verdict
    :param tuple | None x_bounds: bounds on the first local axis
    :param tuple | None y_bounds: bounds on the second local axis
    :param tuple | None east_bounds: bounds on east
    :param tuple | None north_bounds: bounds on north
    :param tuple azimuth_intervals: feasible total azimuth intervals
    :param float precision: last-digit quantum used for E/N
    :param str | None note: explanation when unresolved or inconclusive
    """

    source: str
    sentence: str
    base: str
    status: QualityStatus
    limit: float | None
    x_bounds: tuple | None
    y_bounds: tuple | None
    east_bounds: tuple | None
    north_bounds: tuple | None
    azimuth_intervals: tuple
    precision: float
    note: str | None = None

    @property
    def conflict(self) -> bool:
        """True if the table has no common orientation for this record."""

        return self.note is not None and "conflict" in self.note

    def as_dict(self) -> dict:
        """JSON-friendly row, including original sentence and precision."""

        def pair(value):
            return None if value is None else [value[0], value[1]]

        return {
            "source": self.source,
            "sentence": self.sentence,
            "base": self.base,
            "status": self.status.value,
            "limit": self.limit,
            "precision": self.precision,
            "x_bounds": pair(self.x_bounds),
            "y_bounds": pair(self.y_bounds),
            "east_bounds": pair(self.east_bounds),
            "north_bounds": pair(self.north_bounds),
            "azimuth_intervals": [list(iv) for iv in self.azimuth_intervals],
            "note": self.note,
        }


@dataclass
class QualityTable:
    """
    Joint orientation and bound table for quality records.

    All records sharing a ``base`` have one unknown base azimuth.  Each record
    constrains ``base + install_offset`` modulo 180 through its rounded E/N
    values or definite ``orient``.  The table intersects those constraints
    across the whole base, so a later definite-orientation record can narrow or
    overturn an earlier mirror-branch choice.

    :param Sequence[QualityRecord] records: records to solve
    :param LocalAxes | None axes: target local axes (east/north by default)
    :param float | None limit: one-sigma limit for PASS/FAIL classification
    :param tuple[float, float] | None base_azimuth: allowed base azimuth range
        in degrees, shared by every base (None = unconstrained)
    """

    records: Sequence[QualityRecord]
    axes: LocalAxes | None = None
    limit: float | None = None
    base_azimuth: tuple[float, float] | None = None
    _results: dict = field(init=False, repr=False, default_factory=dict)
    _base_intervals: dict = field(init=False, repr=False, default_factory=dict)
    _conflict_sentences: tuple = field(init=False, repr=False, default_factory=tuple)

    def __post_init__(self):
        self.records = tuple(self.records)
        if not self.records:
            raise QualityError("QualityTable requires at least one record.")
        if self.axes is None:
            self.axes = LocalAxes.east_north()
        if not isinstance(self.axes, LocalAxes):
            raise QualityError("axes must be a LocalAxes instance.")
        if self.limit is not None and not _finite_nonneg(self.limit):
            raise QualityError("limit must be finite and non-negative.")
        if self.base_azimuth is not None:
            low, high = self.base_azimuth
            if not (math.isfinite(float(low)) and math.isfinite(float(high))):
                raise QualityError("base_azimuth must contain finite angles.")
            if abs(float(high) - float(low)) > _FULL_TURN:
                raise QualityError("base_azimuth cannot span more than 360 degrees.")
        seen = set()
        for rec in self.records:
            if not isinstance(rec, QualityRecord):
                raise QualityError("records must be QualityRecord instances.")
            if rec.source in seen:
                raise QualityError(f"Duplicate record source {rec.source!r}.")
            seen.add(rec.source)
        self._solve()

    @property
    def results(self) -> dict:
        """Map record source to :class:`RecordResult`."""

        return dict(self._results)

    @property
    def rows(self) -> list:
        """Table rows in input order."""

        return [self._results[rec.source] for rec in self.records]

    def result(self, source: str) -> RecordResult:
        """Return one record's result."""

        try:
            return self._results[source]
        except KeyError as err:
            raise QualityError(f"Unknown record {source!r}.") from err

    @property
    def base_intervals(self) -> dict:
        """
        Feasible common base-azimuth intervals keyed by base identifier.

        An empty tuple means that base has no common solution.
        """

        return dict(self._base_intervals)

    @property
    def common_azimuths(self) -> dict:
        """Alias for :attr:`base_intervals`."""

        return self.base_intervals

    @property
    def conflicts(self) -> tuple:
        """Original sentences of records with no common solution."""

        return self._conflict_sentences

    @property
    def conflicting_sentences(self) -> tuple:
        """Alias for :attr:`conflicts`."""

        return self.conflicts

    @property
    def feasible(self) -> bool:
        """True if every base has at least one common orientation."""

        return all(bool(ivs) for ivs in self._base_intervals.values())

    def as_rows(self) -> list:
        """Return JSON-friendly rows, including sentences and precision."""

        return [row.as_dict() for row in self.rows]

    def _solve(self):
        """Solve every base jointly, then assess each record."""

        own: dict[str, tuple] = {}
        conflict: list[str] = []
        for rec in self.records:
            own[rec.source] = rec.azimuth_intervals
            if not own[rec.source]:
                conflict.append(_conflict_label(rec))

        groups: dict[str, list[QualityRecord]] = {}
        for rec in self.records:
            groups.setdefault(rec.base_id, []).append(rec)

        for base, recs in groups.items():
            feasible: list[tuple] = (
                _allowed_intervals(self.base_azimuth)
                if self.base_azimuth is not None
                else [(0.0, _HALF_TURN)]
            )
            for rec in recs:
                shifted = _shift_intervals(own[rec.source], -rec.install_offset)
                feasible = _intersect_interval_sets(feasible, shifted)
                if not feasible:
                    break
            self._base_intervals[base] = tuple(feasible)
            if not feasible:
                conflict.extend(_conflict_label(rec) for rec in recs)

        # Remove duplicate conflict labels while preserving input order.
        self._conflict_sentences = tuple(dict.fromkeys(conflict))

        for rec in self.records:
            self._results[rec.source] = self._assess(rec, own[rec.source])

    def _assess(self, rec: QualityRecord, own: tuple) -> RecordResult:
        """Assess one record against its base solution and the limit."""

        if not own:
            return RecordResult(
                source=rec.source,
                sentence=rec.sentence,
                base=rec.base_id,
                status=QualityStatus.UNDETERMINED,
                limit=self.limit,
                x_bounds=None,
                y_bounds=None,
                east_bounds=None,
                north_bounds=None,
                azimuth_intervals=(),
                precision=rec.precision.quantum,
                note="inconsistent rounded values; no feasible azimuth",
            )

        base_ivs = self._base_intervals.get(rec.base_id, ())
        if not base_ivs:
            return RecordResult(
                source=rec.source,
                sentence=rec.sentence,
                base=rec.base_id,
                status=QualityStatus.UNDETERMINED,
                limit=self.limit,
                x_bounds=None,
                y_bounds=None,
                east_bounds=None,
                north_bounds=None,
                azimuth_intervals=own,
                precision=rec.precision.quantum,
                note="conflict: no common orientation for mounting base",
            )

        shifted = _shift_intervals(base_ivs, rec.install_offset)
        total = _intersect_interval_sets(shifted, own)
        if not total:
            return RecordResult(
                source=rec.source,
                sentence=rec.sentence,
                base=rec.base_id,
                status=QualityStatus.UNDETERMINED,
                limit=self.limit,
                x_bounds=None,
                y_bounds=None,
                east_bounds=None,
                north_bounds=None,
                azimuth_intervals=own,
                precision=rec.precision.quantum,
                note="conflict: record incompatible with base solution",
            )

        total = tuple(total)
        x_bounds = rec.bounds_on_axis(self.axes.x.azimuth, total)
        y_bounds = rec.bounds_on_axis(self.axes.y.azimuth, total)
        east_bounds, north_bounds = _east_north_bounds(rec, total)
        status, note = _classify(
            x_bounds, y_bounds, self.limit
        )
        return RecordResult(
            source=rec.source,
            sentence=rec.sentence,
            base=rec.base_id,
            status=status,
            limit=self.limit,
            x_bounds=x_bounds,
            y_bounds=y_bounds,
            east_bounds=east_bounds,
            north_bounds=north_bounds,
            azimuth_intervals=total,
            precision=rec.precision.quantum,
            note=note,
        )


def _axis_from_azimuth(name: str, azimuth: float) -> Axis:
    """Unit axis from an azimuth in degrees clockwise from north."""

    if not math.isfinite(float(azimuth)):
        raise QualityError("Azimuth must be finite.")
    th = math.radians(float(azimuth))
    return Axis(name, math.sin(th), math.cos(th))


def _ellipse_covariance(major: float, minor: float, orient: float) -> tuple:
    """E/N covariance from an ellipse whose major axis is at ``orient``."""

    th = math.radians(orient)
    c, s = math.cos(th), math.sin(th)
    m2, n2 = major * major, minor * minor
    east_var = m2 * s * s + n2 * c * c
    north_var = m2 * c * c + n2 * s * s
    cov = (m2 - n2) * s * c
    return east_var, north_var, cov


def _ellipse_axis_std(
    major: float, minor: float, orientation: float, axis_azimuth: float
) -> float:
    """One-sigma ellipse width on an axis at ``axis_azimuth``."""

    delta = math.radians(orientation - axis_azimuth)
    return math.sqrt(
        max(
            0.0,
            minor * minor
            + (major * major - minor * minor) * math.cos(delta) ** 2,
        )
    )


def _ellipse_azimuth_intervals(
    major: float,
    minor: float,
    lat_low: float,
    lat_high: float,
    long_low: float,
    long_high: float,
) -> tuple:
    """
    Solve the rounded E/N bands for ellipse azimuth intervals in ``[0, 180)``.

    North variance is ``minor^2 + d cos^2(theta)`` and east variance is
    ``major^2 - d cos^2(theta)``.  Intersecting both normalised bands removes
    the one-sided slack.
    """

    m2, n2 = major * major, minor * minor
    d = m2 - n2
    if abs(d) <= _EPS:
        # A circular ellipse has no orientation information, but the rounded
        # E/N values must still be consistent with its common width.
        if lat_low - _EPS <= major <= lat_high + _EPS and (
            long_low - _EPS <= major <= long_high + _EPS
        ):
            return ((0.0, _HALF_TURN),)
        return ()

    c_lat = ((lat_low * lat_low - n2) / d, (lat_high * lat_high - n2) / d)
    c_lon = ((m2 - long_high * long_high) / d, (m2 - long_low * long_low) / d)

    low = max(0.0, min(c_lat[0], c_lat[1]), min(c_lon[0], c_lon[1]))
    high = min(1.0, max(c_lat[0], c_lat[1]), max(c_lon[0], c_lon[1]))
    if low > high + _EPS:
        return ()
    low = max(0.0, min(1.0, low))
    high = max(0.0, min(1.0, high))

    # cos^2(theta) in [low, high] => [acos(sqrt(high)), acos(sqrt(low))]
    # plus its mirror around 90 degrees.
    small_angle = math.degrees(math.acos(math.sqrt(high)))
    wide_angle = math.degrees(math.acos(math.sqrt(low)))
    if wide_angle <= _EPS:
        return ()
    if small_angle >= _HALF_TURN - _EPS:
        return ((0.0, _HALF_TURN),)
    return tuple(
        _merge_intervals(
            [
                (small_angle, wide_angle),
                (_HALF_TURN - wide_angle, _HALF_TURN - small_angle),
            ]
        )
    )


def _east_north_bounds(rec: QualityRecord, intervals: Sequence[tuple]) -> tuple:
    """East and north bounds for one record over feasible azimuths."""

    elo, ehi = rec.bounds_on_axis(90.0, intervals)
    nlo, nhi = rec.bounds_on_axis(0.0, intervals)
    return (elo, ehi), (nlo, nhi)


def _extreme_sample_angles(
    intervals: Sequence[tuple], axis_azimuth: float
) -> list[float]:
    """
    Angles sufficient to find the extrema of an ellipse width.

    The width squared is a period-90-degree cosine.  Its extrema occur at the
    interval endpoints and wherever ``theta - axis_azimuth`` is a multiple of
    90 degrees.
    """

    out: list[float] = []
    for low, high in intervals:
        out.extend((low, high))
        first = math.ceil((low - axis_azimuth) / 90.0) * 90.0 + axis_azimuth
        angle = first
        while angle <= high + _EPS:
            if angle >= low - _EPS:
                out.append(max(low, min(high, angle)))
            angle += 90.0
    return sorted(set(round(angle, 12) for angle in out))


def _classify(
    x_bounds: tuple, y_bounds: tuple, limit: float | None
) -> tuple[QualityStatus, str | None]:
    """Classify a record's local-axis bounds against a limit."""

    if limit is None:
        return QualityStatus.UNDETERMINED, "no limit supplied"
    if max(x_bounds[1], y_bounds[1]) <= limit + _EPS:
        return QualityStatus.PASS, None
    if x_bounds[0] > limit + _EPS or y_bounds[0] > limit + _EPS:
        return QualityStatus.FAIL, None
    return QualityStatus.UNDETERMINED, "limit lies within the possible bounds"


def _split_halfturn(interval: tuple[float, float]) -> list[tuple]:
    """
    Wrap an interval into ``[0, 180)``, splitting at the seam.

    A ``high`` below ``low`` denotes an interval crossing north and is
    interpreted with ``high + 360``.  Widths of at least 180 degrees cover
    every orientation.
    """

    low, high = float(interval[0]), float(interval[1])
    if high < low:
        high += _FULL_TURN
    width = high - low
    if width >= _HALF_TURN - _EPS:
        return [(0.0, _HALF_TURN)]
    start = low % _HALF_TURN
    end = start + width
    if end <= _HALF_TURN + _EPS:
        return [(start, min(_HALF_TURN, end))]
    return [(start, _HALF_TURN), (0.0, end - _HALF_TURN)]


def _allowed_intervals(bounds: tuple[float, float]) -> list[tuple]:
    """
    Resolve an allowed full-circle azimuth range into 0..180 intervals.

    Both azimuths are treated as true bearings.  A range such as ``(300, 40)``
    crosses north and covers ``300..360`` plus ``0..40``.  The second half of
    each full-circle interval is also included because an ellipse is invariant
    after 180 degrees: an orientation of 330 is also an orientation of 150.
    """

    low, high = float(bounds[0]) % _FULL_TURN, float(bounds[1]) % _FULL_TURN
    width = (high - low) % _FULL_TURN
    if abs(width) <= _EPS and abs(float(bounds[1]) - float(bounds[0])) > _EPS:
        width = _FULL_TURN
    intervals: list[tuple] = []
    for high_end, low_end in (
        (low + width, low),
        (low + width + _HALF_TURN, low + _HALF_TURN),
    ):
        intervals.extend(_split_halfturn((low_end, high_end)))
    return _merge_intervals(intervals)


def _shift_intervals(
    intervals: Sequence[tuple], delta: float
) -> list[tuple]:
    """Shift 0..180 azimuth intervals, wrapping at the half-turn seam."""

    out: list[tuple] = []
    for low, high in intervals:
        out.extend(_split_halfturn((low + delta, high + delta)))
    return _merge_intervals(out)


def _merge_intervals(intervals: Iterable[tuple]) -> list[tuple]:
    """Sort and merge overlapping closed intervals."""

    ordered = sorted((float(a), float(b)) for a, b in intervals if a <= b + _EPS)
    if not ordered:
        return []
    out = [[ordered[0][0], ordered[0][1]]]
    for low, high in ordered[1:]:
        if low <= out[-1][1] + _EPS:
            out[-1][1] = max(out[-1][1], high)
        else:
            out.append([low, high])
    return [(low, high) for low, high in out]


def _intersect_interval_sets(
    left: Sequence[tuple], right: Sequence[tuple]
) -> list[tuple]:
    """Intersect two collections of intervals."""

    out = []
    for a in left:
        for b in right:
            low = max(a[0], b[0])
            high = min(a[1], b[1])
            if low <= high + _EPS:
                out.append((low, high))
    return _merge_intervals(out)


def _precision_from_sentence(sentence: str, indices: Sequence[int]) -> Precision:
    """Derive a precision from selected numeric fields of a GST sentence."""

    return Precision(_quantum_from_fields(sentence, indices))


def _quantum_from_fields(sentence: str, indices: Sequence[int]) -> float:
    """Largest decimal quantum among the selected GST fields."""

    parts = _gst_parts(sentence)
    quantum = 0.0
    for idx in indices:
        if idx >= len(parts):
            continue
        txt = parts[idx].strip().lower()
        if not txt:
            continue
        if "e" in txt:
            try:
                quantum = max(quantum, 10.0 ** int(txt.split("e", 1)[1]))
            except ValueError:
                continue
        elif "." in txt:
            quantum = max(quantum, 10.0 ** (-len(txt.split(".", 1)[1])))
        else:
            quantum = max(quantum, 1.0)
    return quantum or _DEFAULT_QUANTUM


def _gst_parts(sentence: str) -> list[str]:
    """Split a GST sentence into payload fields."""

    body = str(sentence).strip().lstrip("$").split("*", 1)[0]
    return body.split(",")


def _identity(message: object) -> str:
    """Best-effort message identity."""

    ident = getattr(message, "identity", None)
    if ident:
        return str(ident)
    return f"{getattr(message, 'talker', '')}{getattr(message, 'msgID', '')}"


def _sentence_from_message(message: object) -> str:
    """Serialise a parsed message when the caller has no raw line."""

    try:
        raw = message.serialize()
    except Exception:  # pylint: disable=broad-except
        return ""
    if isinstance(raw, bytes):
        return raw.decode("ascii", "replace").strip()
    return str(raw).strip()


def _axis_dict(axis: Axis) -> dict:
    """JSON-friendly axis representation."""

    return {
        "name": axis.name,
        "east": axis.east,
        "north": axis.north,
        "azimuth": round(axis.azimuth, 10),
    }


def _conflict_label(rec: QualityRecord) -> str:
    """Use the original sentence for conflict reporting."""

    return rec.sentence if rec.sentence else rec.source


def _clamp_zero(value: float) -> float:
    """Clamp floating-point noise at zero."""

    return 0.0 if abs(value) <= _EPS else value


def _round_angle(value: float) -> float:
    """Remove floating-point noise from an angle without changing its value."""

    rounded = round(value, 10)
    return 0.0 if rounded == _FULL_TURN else rounded


def _opt_float(value: object) -> float | None:
    """Convert an optional value to a finite float, or None."""

    if value is None or value == "":
        return None
    try:
        val = float(value)
    except (TypeError, ValueError):
        return None
    return val if math.isfinite(val) else None


def _finite_nonneg(value: object) -> bool:
    """True if value is a finite, non-negative number."""

    try:
        val = float(value)
    except (TypeError, ValueError):
        return False
    return math.isfinite(val) and val >= 0.0

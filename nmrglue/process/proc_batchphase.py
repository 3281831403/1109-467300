"""
Batch phase certification for complex absorption spectra.

The functions in this module choose one manually approved linear phase
correction, expressed in degrees as

    p0 + p1 * (frequency - f0) / scale

and apply it to a group of spectra.  :func:`autops` optimises a single
spectrum without constraints; certification instead works from an experiment
sheet (``f0``, a positive ``scale`` and peak windows) and a sign-off sheet
(possible ``p1`` values and a continuous allowed ``p0`` interval for each).

Peak acceptance uses trapezoidal integration between adjacent valid samples
in true frequency order.  Invalid or missing samples break the integration;
the length covered by each peak window is recorded separately.  The imaginary
part enters through its absolute value and is limited per unit of covered
length.  The selected phase minimises the largest imaginary-area-to-coverage
ratio over all spectra and all registered peak windows, after every window
has passed its real-part sign, imaginary-area and minimum-coverage
requirements.

:func:`certify_batch` certifies a batch.  :func:`reissue_batch` re-certifies
a batch after raw samples are added or replaced.  If the shared phase changes,
all spectra, including spectra which were already online, are re-phased from
their original complex data.

Single-spectrum :func:`nmrglue.process.proc_autophase.autops` is unchanged.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

import numpy as np
from scipy.optimize import minimize_scalar

_RAD_PER_DEG = np.pi / 180.0
_DEG_PER_RAD = 180.0 / np.pi
_RATIO_TOL = 1e-9
_INTERVAL_EPS = 1e-12


# ---------------------------------------------------------------------------
# Input specifications
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class PeakSpec:
    """Acceptance requirements for one peak window.

    Parameters
    ----------
    window : (float, float)
        Lower and upper frequency limits, given in either order.
    real_sign : int or str
        Expected sign of the real-part trapezoidal integral, ``+1`` or ``-1``.
        Strings ``"+"``, ``"positive"``, ``"-"`` and ``"negative"`` are also
        accepted.
    imag_cap : float
        Maximum absolute imaginary area per unit of covered length.
    min_coverage : float, optional
        Minimum effective covered length.  The default of zero still
        requires at least one valid trapezoidal pair.
    """

    window: tuple
    real_sign: Any = 1
    imag_cap: float = 0.0
    min_coverage: float = 0.0

    def __post_init__(self):
        lo, hi = (float(v) for v in self.window)
        if lo > hi:
            lo, hi = hi, lo
        if not (np.isfinite(lo) and np.isfinite(hi)):
            raise ValueError('peak window limits must be finite')
        object.__setattr__(self, 'window', (lo, hi))
        object.__setattr__(self, 'real_sign', _coerce_sign(self.real_sign))
        cap = float(self.imag_cap)
        if not np.isfinite(cap) or cap < 0:
            raise ValueError('imag_cap must be finite and non-negative')
        coverage = float(self.min_coverage)
        if not np.isfinite(coverage) or coverage < 0:
            raise ValueError('min_coverage must be finite and non-negative')
        object.__setattr__(self, 'imag_cap', cap)
        object.__setattr__(self, 'min_coverage', coverage)


@dataclass(frozen=True)
class ExperimentSheet:
    """Frequencies and peak windows shared by a certification batch.

    ``scale`` is the positive frequency scale used to normalise the linear
    phase; ``f0`` is the pivot frequency.
    """

    f0: float
    scale: float
    peaks: tuple

    def __post_init__(self):
        f0 = float(self.f0)
        scale = float(self.scale)
        if not np.isfinite(f0):
            raise ValueError('f0 must be finite')
        if not np.isfinite(scale) or scale <= 0:
            raise ValueError('scale must be positive and finite')
        peaks = tuple(_coerce_peak(p) for p in self.peaks)
        if not peaks:
            raise ValueError('at least one peak window is required')
        object.__setattr__(self, 'f0', f0)
        object.__setattr__(self, 'scale', scale)
        object.__setattr__(self, 'peaks', peaks)

    def unit(self, frequency):
        """True frequency normalised as ``(f - f0) / scale``."""
        return (np.asarray(frequency, dtype=float) - self.f0) / self.scale


@dataclass(frozen=True)
class PhaseScheme:
    """One signed ``p1`` value and its continuous allowed ``p0`` interval."""

    p1: float
    p0_min: float
    p0_max: float

    def __post_init__(self):
        p1 = float(self.p1)
        p0_min = float(self.p0_min)
        p0_max = float(self.p0_max)
        if not np.isfinite(p1):
            raise ValueError('p1 must be finite')
        if not (np.isfinite(p0_min) and np.isfinite(p0_max)):
            raise ValueError('p0 limits must be finite')
        if p0_min > p0_max:
            raise ValueError('p0_min must not exceed p0_max')
        object.__setattr__(self, 'p1', p1)
        object.__setattr__(self, 'p0_min', p0_min)
        object.__setattr__(self, 'p0_max', p0_max)

    @property
    def p0_interval(self):
        return (self.p0_min, self.p0_max)


@dataclass(frozen=True)
class SignOffSheet:
    """Ordered phase schemes approved by the sign-off sheet."""

    schemes: tuple

    def __post_init__(self):
        schemes = tuple(_coerce_scheme(s) for s in self.schemes)
        if not schemes:
            raise ValueError('at least one phase scheme is required')
        object.__setattr__(self, 'schemes', schemes)

    def __iter__(self):
        return iter(self.schemes)

    def __len__(self):
        return len(self.schemes)

    def __getitem__(self, index):
        return self.schemes[index]


# ---------------------------------------------------------------------------
# Spectrum specification
# ---------------------------------------------------------------------------

class Spectrum:
    """A complex spectrum with a monotonic true-frequency axis.

    Parameters
    ----------
    data : ndarray
        Complex (or real) absorption spectrum, one value per sample.
    frequency : ndarray or sequence
        True frequency of every sample.  It may be increasing or decreasing.
        Repeated frequencies (repeat measurements) are allowed and are
        reduced internally to their arithmetic mean with a matching weight.
    valid : ndarray of bool, optional
        Which samples are usable.  Missing samples are never bridged across.
    name : str, optional
        Label used in the certificate.

    Samples with a non-finite frequency or data value are treated as invalid.
    A jump in the true-frequency axis wider than ``max_gap_ratio`` times the
    median spacing is treated as a missing interval and is never bridged.
    """

    def __init__(self, data, frequency, valid=None, name=None,
                 max_gap_ratio=1.5, nominal_step=None):
        values = np.asarray(data)
        if values.ndim == 0:
            values = values.reshape(1)
        values = values.astype(np.complex128, copy=True)
        freq = np.asarray(frequency, dtype=float)
        if freq.ndim == 0:
            freq = freq.reshape(1)
        if values.shape != freq.shape:
            raise ValueError('data and frequency must have the same shape')
        if values.ndim != 1:
            raise ValueError('a spectrum must be one-dimensional')

        if valid is None:
            mask = np.ones(freq.shape, dtype=bool)
        else:
            mask = np.asarray(valid, dtype=bool)
            if mask.shape != freq.shape:
                raise ValueError('valid must have the same shape as data')
            mask = mask.copy()
        mask &= np.isfinite(freq)
        mask &= np.isfinite(values.real) & np.isfinite(values.imag)

        step = np.diff(freq)
        if step.size and not (
                np.all(step > 0) or np.all(step < 0) or
                np.all(step >= 0) or np.all(step <= 0)):
            raise ValueError(
                'frequency must be monotonic (increasing or decreasing); '
                'repeat measurements at one frequency are allowed')

        frequency_sorted, values, mask, weights = _reduce_repeats(
            freq, values, mask)
        ratio = float(max_gap_ratio)
        if not np.isfinite(ratio) or ratio <= 1:
            raise ValueError('max_gap_ratio must be finite and greater than 1')
        diffs = np.diff(frequency_sorted)
        nominal = float(np.median(np.abs(diffs))) if diffs.size else 0.0
        # A supplied spectrum may already know its true regular spacing.  A
        # partial local readout can have only two usable samples, whose own
        # spacing looks like the whole range; an explicit value keeps real
        # gaps distinguishable from normal sampling.
        self._nominal_hint = None
        if nominal_step is not None:
            hint = float(nominal_step)
            if not np.isfinite(hint) or hint <= 0:
                raise ValueError('nominal_step must be positive and finite')
            nominal = hint
            self._nominal_hint = hint
        self._data = values
        self._frequency = frequency_sorted
        self._valid = mask
        self._weights = weights
        self._nominal_step = nominal
        self._max_gap_ratio = ratio
        self.name = name

    @property
    def data(self):
        return self._data.copy()

    @property
    def frequency(self):
        return self._frequency.copy()

    @property
    def valid(self):
        return self._valid.copy()

    @property
    def weights(self):
        return self._weights.copy()

    def __len__(self):
        return len(self._frequency)

    def with_name(self, name):
        return Spectrum(self._data, self._frequency, self._valid, name=name,
                        max_gap_ratio=self._max_gap_ratio,
                        nominal_step=self._nominal_hint)

    def with_samples(self, frequency, data, valid=True):
        """Return a copy with raw samples inserted or replacing existing ones.

        ``frequency`` and ``data`` (and optionally ``valid``) describe raw
        samples on this spectrum's true frequency axis.  Samples whose
        frequency already exists replace every earlier measurement at that
        frequency; new frequencies are inserted in monotonic order.  This
        fills a missing interval recovered from a reversed-coordinate
        acquisition.
        """
        freq = np.atleast_1d(np.asarray(frequency, dtype=float))
        vals = np.atleast_1d(np.asarray(data, dtype=np.complex128))
        if vals.shape != freq.shape:
            raise ValueError('data and frequency must have the same shape')
        mask = np.atleast_1d(np.asarray(valid, dtype=bool))
        if mask.shape != freq.shape:
            if mask.size == 1:
                mask = np.full(freq.shape, bool(mask.reshape(-1)[0]))
            else:
                raise ValueError(
                    'valid and frequency must have the same shape')
        if not np.all(np.isfinite(freq)):
            raise ValueError('added frequencies must be finite')

        existing_freq = self._frequency
        existing_vals = self._data
        existing_mask = self._valid
        if exists_replacement(freq, existing_freq):
            replaced = np.isin(existing_freq, freq)
            existing_freq = existing_freq[~replaced]
            existing_vals = existing_vals[~replaced]
            existing_mask = existing_mask[~replaced]

        merged_freq = np.concatenate((existing_freq, freq))
        merged_vals = np.concatenate((existing_vals, vals))
        merged_mask = np.concatenate((existing_mask, mask))
        order = np.argsort(merged_freq, kind='stable')
        step_hint = self._nominal_hint
        if step_hint is None and self._nominal_step > 0:
            step_hint = self._nominal_step
        result = Spectrum(merged_vals[order], merged_freq[order],
                          merged_mask[order], name=self.name,
                          max_gap_ratio=self._max_gap_ratio,
                          nominal_step=step_hint)
        return result


def exists_replacement(freq, existing):
    """True when any supplied frequency already exists in ``existing``."""
    return bool(np.any(np.isin(freq, existing)))


def _reduce_repeats(freq, values, valid):
    """Sort by frequency and average repeat measurements.

    Multiple measurements at one frequency are observations of the same
    physical sample; the value used by the trapezoidal rule is their mean.
    Invalid observations are ignored.  The returned weights are the number
    of valid observations at each frequency.
    """
    order = np.argsort(freq, kind='stable')
    freq = freq[order]
    values = values[order]
    valid = valid[order]
    unique_freq, inverse = np.unique(freq, return_inverse=True)
    counts = np.zeros(unique_freq.size, dtype=np.float64)
    sums = np.zeros(unique_freq.size, dtype=np.complex128)
    np.add.at(counts, inverse[valid], 1.0)
    np.add.at(sums, inverse[valid], values[valid])
    reduced_values = np.zeros(unique_freq.size, dtype=np.complex128)
    nonempty = counts > 0
    reduced_values[nonempty] = sums[nonempty] / counts[nonempty]
    return unique_freq, reduced_values, nonempty, counts


# ---------------------------------------------------------------------------
# Certificate records
# ---------------------------------------------------------------------------

@dataclass
class PeakCertificate:
    """Per-peak acceptance record inside a batch certificate."""

    spectrum: str
    window: tuple
    real_area: float
    imaginary_area: float
    coverage: float
    min_coverage: float
    real_sign: int
    imag_cap: float
    passed: bool
    failure: str | None = None
    real_area_unphased: complex = 0j

    @property
    def imaginary_ratio(self):
        if self.coverage <= 0:
            return float('inf')
        return self.imaginary_area / self.coverage

    def as_dict(self):
        return {
            'spectrum': self.spectrum,
            'window': self.window,
            'real_area': self.real_area,
            'imaginary_area': self.imaginary_area,
            'coverage': self.coverage,
            'min_coverage': self.min_coverage,
            'real_sign': self.real_sign,
            'imag_cap': self.imag_cap,
            'passed': self.passed,
            'failure': self.failure,
        }


@dataclass
class PhaseCertificate:
    """Shared phase and per-spectrum results for a certified batch."""

    p0: float
    p1: float
    scheme_index: int | None
    phased: dict
    original: dict
    peaks: list
    selection_ratio: float
    feasible: bool
    conflicts: list = field(default_factory=list)
    conflicts_evidence: list = field(default_factory=list)
    experiment: ExperimentSheet | None = None
    signoff: SignOffSheet | None = None
    reissued: bool = False
    phase_changed: bool = False
    previous_phase: tuple | None = None
    schemes: list = field(default_factory=list)

    @property
    def phases(self):
        return (self.p0, self.p1)

    @property
    def phase(self):
        return (self.p0, self.p1)

    def spectrum(self, name):
        return self.phased[name]

    def reissue(self, spectra=None, updates=None):
        """Re-certify this batch; see :func:`reissue_batch`."""
        return reissue_batch(self, spectra=spectra, updates=updates)

    @property
    def p0_runs(self):
        """Continuous p0 runs still allowed by the selected scheme."""
        if self.scheme_index is None or not self.schemes:
            return []
        return list(self.schemes[self.scheme_index].get('p0_runs', []))

    def as_dict(self):
        return {
            'p0': self.p0,
            'p1': self.p1,
            'scheme_index': self.scheme_index,
            'selection_ratio': self.selection_ratio,
            'feasible': self.feasible,
            'peaks': [p.as_dict() for p in self.peaks],
            'conflicts': self.conflicts,
            'schemes': self.schemes,
            'reissued': self.reissued,
            'phase_changed': self.phase_changed,
        }


# ---------------------------------------------------------------------------
# Coercion helpers
# ---------------------------------------------------------------------------

def _coerce_sign(value):
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ('+', 'positive', 'pos', '+1'):
            return 1
        if text in ('-', 'negative', 'neg', '-1'):
            return -1
        raise ValueError(f'unrecognised real-part sign {value!r}')
    sign = int(value)
    if sign not in (-1, 1):
        raise ValueError(f'unrecognised real-part sign {value!r}')
    return sign


def _coerce_peak(value):
    if isinstance(value, PeakSpec):
        return value
    if isinstance(value, Mapping):
        window = value.get('window', value.get('frequency_window',
                                               value.get('freq_window')))
        if window is None:
            raise ValueError('peak specification lacks a window')
        return PeakSpec(
            window=window,
            real_sign=value.get('real_sign', value.get('sign', 1)),
            imag_cap=value.get(
                'imag_cap', value.get('imag_max',
                value.get('imag_limit', value.get('max_imag', 0.0)))),
            min_coverage=value.get(
                'min_coverage', value.get('min_cov',
                value.get('coverage_min', value.get('min_effective',
                value.get('min_length', 0.0))))),
        )
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        if len(value) == 2:
            return PeakSpec(window=tuple(value))
        if len(value) in (3, 4):
            return PeakSpec(*value)
    raise TypeError(f'cannot interpret peak specification {value!r}')


def _coerce_scheme(value):
    if isinstance(value, PhaseScheme):
        return value
    if isinstance(value, Mapping):
        p1 = value.get('p1', value.get('p1_deg'))
        if p1 is None:
            raise ValueError('phase scheme lacks p1')
        if 'p0_min' in value or 'p0_max' in value:
            return PhaseScheme(p1, value['p0_min'], value['p0_max'])
        interval = value.get(
            'p0', value.get('p0_interval', value.get('p0_bounds',
            value.get('p0_range', value.get('bounds',
            value.get('allowed_p0'))))))
        if interval is None:
            raise ValueError('phase scheme lacks a p0 interval')
        return PhaseScheme(p1, interval[0], interval[1])
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        p1, p0_min, p0_max = value
        return PhaseScheme(p1, p0_min, p0_max)
    raise TypeError(f'cannot interpret phase scheme {value!r}')


def _coerce_experiment(value):
    if isinstance(value, ExperimentSheet):
        return value
    if isinstance(value, Mapping):
        peaks = value.get('peaks', value.get('windows',
                                            value.get('peak_windows')))
        if peaks is None:
            raise ValueError('experiment sheet lacks peak windows')
        return ExperimentSheet(value['f0'], value['scale'], peaks)
    raise TypeError(f'cannot interpret experiment sheet {value!r}')


def _coerce_signoff(value):
    if isinstance(value, SignOffSheet):
        return value
    if isinstance(value, Mapping):
        value = value.get('schemes', value.get('plans',
                                              value.get('options', value)))
    return SignOffSheet(tuple(value))


def _coerce_spectrum(value):
    if isinstance(value, Spectrum):
        return value
    if isinstance(value, Mapping):
        frequency = value.get('frequency', value.get('freq', value.get('f')))
        if frequency is None:
            raise ValueError('spectrum specification lacks a frequency axis')
        return Spectrum(
            data=value['data'],
            frequency=frequency,
            valid=value.get('valid', value.get('mask')),
            name=value.get('name'),
            max_gap_ratio=value.get('max_gap_ratio', 1.5),
            nominal_step=value.get('nominal_step', value.get('step')),
        )
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        if len(value) == 2:
            data, frequency = value
            return Spectrum(data, frequency)
        if len(value) == 3:
            data, frequency, valid = value
            return Spectrum(data, frequency, valid)
    raise TypeError(f'cannot interpret spectrum {value!r}')


def _coerce_spectra(spectra):
    if isinstance(spectra, Mapping):
        items = []
        for name, value in spectra.items():
            if isinstance(value, Spectrum):
                spec = value
            elif isinstance(value, Mapping):
                payload = dict(value)
                payload.setdefault('name', name)
                spec = _coerce_spectrum(payload)
            elif isinstance(value, Sequence) and not isinstance(
                    value, (str, bytes)) and len(value) in (2, 3):
                payload = {'data': value[0], 'frequency': value[1],
                           'name': name}
                if len(value) == 3:
                    payload['valid'] = value[2]
                spec = _coerce_spectrum(payload)
            else:
                raise TypeError(
                    f'cannot interpret spectrum {name!r}: {value!r}')
            items.append((str(name), spec))
        return items
    result = []
    for index, value in enumerate(spectra):
        spec = _coerce_spectrum(value)
        if spec.name is None:
            spec = spec.with_name(str(index))
        result.append((spec.name, spec))
    return result


# ---------------------------------------------------------------------------
# Integration preparation
# ---------------------------------------------------------------------------

@dataclass
class _PeakGeometry:
    """Phase-independent geometry for one spectrum and one peak window."""

    spectrum: str
    peak: PeakSpec
    coverage: float
    pair_weights: np.ndarray    # half of each trapezoid's true width
    pair_bases: np.ndarray      # v_left + v_right with only p1 applied
    pairs: int
    peak_index: int = 0

    @property
    def min_coverage_ok(self):
        return self.pairs > 0 and (
            self.coverage + _INTERVAL_EPS >= self.peak.min_coverage)

    @property
    def real_base(self):
        return complex(np.sum(self.pair_weights * self.pair_bases))


def _prepare_peak(spec, peak, experiment, p1, peak_index=0):
    """Prepare the phase-independent trapezoids for one peak window.

    Each adjacent pair of usable samples contributes one trapezoid.  The
    imaginary part is the absolute value of that trapezoid's imaginary
    integral; the pairs are never joined across a missing sample or a wide
    jump in the true-frequency axis.
    """
    freq = spec._frequency
    values = spec._data
    valid = spec._valid
    lo, hi = peak.window
    if len(freq) < 2:
        return _PeakGeometry(
            spectrum=spec.name, peak=peak, peak_index=peak_index,
            coverage=0.0, pair_weights=np.empty(0),
            pair_bases=np.empty(0, dtype=complex), pairs=0)

    left_freq = freq[:-1]
    right_freq = freq[1:]
    step = right_freq - left_freq
    usable = valid[:-1] & valid[1:] & (step > 0)
    if spec._nominal_step > 0:
        usable &= step <= spec._max_gap_ratio * spec._nominal_step

    left = np.maximum(left_freq, lo)
    right = np.minimum(right_freq, hi)
    inside = (right > left) & (right_freq > lo) & (left_freq < hi)
    selected = usable & inside
    if not np.any(selected):
        return _PeakGeometry(
            spectrum=spec.name, peak=peak, peak_index=peak_index,
            coverage=0.0, pair_weights=np.empty(0),
            pair_bases=np.empty(0, dtype=complex), pairs=0)

    left = left[selected]
    right = right[selected]
    left_freq = left_freq[selected]
    right_freq = right_freq[selected]
    width = right - left
    t_left = (left - left_freq) / (right_freq - left_freq)
    t_right = (right - left_freq) / (right_freq - left_freq)
    v_left_raw = values[:-1][selected] + t_left * (
        values[1:][selected] - values[:-1][selected])
    v_right_raw = values[:-1][selected] + t_right * (
        values[1:][selected] - values[:-1][selected])
    v_left = v_left_raw * np.exp(
        1j * p1 * experiment.unit(left) * _RAD_PER_DEG)
    v_right = v_right_raw * np.exp(
        1j * p1 * experiment.unit(right) * _RAD_PER_DEG)
    return _PeakGeometry(
        spectrum=spec.name,
        peak=peak,
        peak_index=peak_index,
        coverage=float(np.sum(width)),
        pair_weights=0.5 * width,
        pair_bases=v_left + v_right,
        pairs=int(np.sum(selected)),
    )


def _real_area(geom, p0):
    return float(np.real(geom.real_base * np.exp(1j * p0 * _RAD_PER_DEG)))


def _batched_ratios(geoms, p0_array):
    """Worst imaginary ratio for many p0 values at once.

    Returning ``inf`` for a p0 which violates a real-part sign keeps the
    continuous search from treating an invalid boundary as feasible.  The
    matrix product is chunked so large batches do not allocate an
    samples-by-trapezoids cube.
    """
    p0_array = np.asarray(p0_array, dtype=float)
    ratios = np.full(p0_array.shape, -np.inf, dtype=float)
    for geom in geoms:
        if geom.coverage <= 0:
            ratios[:] = np.inf
            return ratios
        total = np.zeros(p0_array.shape, dtype=float)
        pair_count = max(1, geom.pair_bases.size)
        chunk = max(1, min(len(p0_array), 2_000_000 // pair_count))
        for start in range(0, len(p0_array), chunk):
            block = p0_array[start:start + chunk]
            angle = np.exp(1j * block * _RAD_PER_DEG)
            rotated = geom.pair_bases[None, :] * angle[:, None]
            total[start:start + chunk] = np.sum(
                geom.pair_weights[None, :] * np.abs(rotated.imag), axis=1)
        real_areas = np.real(geom.real_base * np.exp(
            1j * p0_array * _RAD_PER_DEG))
        bad = geom.peak.real_sign * real_areas <= 0
        geom_ratio = total / geom.coverage
        geom_ratio[bad] = np.inf
        ratios = np.maximum(ratios, geom_ratio)
    if not np.any(np.isfinite(ratios)):
        return ratios
    return ratios


def _imag_area(geom, p0):
    trapezoids = geom.pair_bases * np.exp(1j * p0 * _RAD_PER_DEG)
    return float(np.sum(geom.pair_weights * np.abs(trapezoids.imag)))


def _peak_certificate(geom, p0, name=None):
    real_area = _real_area(geom, p0)
    imag_area = _imag_area(geom, p0)
    failure = None
    if not geom.min_coverage_ok:
        failure = 'coverage'
    elif geom.peak.real_sign * real_area <= 0:
        failure = 'real_sign'
    passed = failure is None
    if passed and geom.coverage > 0:
        ratio = imag_area / geom.coverage
        if ratio > geom.peak.imag_cap + _RATIO_TOL:
            passed = False
            failure = 'imaginary_area'
    return PeakCertificate(
        spectrum=geom.spectrum if name is None else name,
        window=geom.peak.window,
        real_area=real_area,
        imaginary_area=imag_area,
        coverage=geom.coverage,
        min_coverage=geom.peak.min_coverage,
        real_sign=geom.peak.real_sign,
        imag_cap=geom.peak.imag_cap,
        passed=passed,
        failure=failure,
        real_area_unphased=geom.real_base,
    )


# ---------------------------------------------------------------------------
# Continuous feasible intervals
# ---------------------------------------------------------------------------

def _sign_runs(geom, domain):
    """p0 runs where the peak real-part integral keeps the required sign.

    After applying only ``p1`` the window integral is a complex number
    ``Z = real_base``.  Applying ``p0`` rotates it by ``p0`` degrees, so
    ``Re(Z e^{i p0}) = |Z| cos(p0 + arg Z)``.  The positive-sign set is an
    open half-circle, and the negative-sign set is its complement.  These
    are solved analytically, so a narrow allowed interval cannot be missed
    by a p0 grid.
    """
    if not geom.min_coverage_ok:
        return []
    z = geom.real_base
    if z == 0 or not np.isfinite(z):
        return []
    sign = geom.peak.real_sign
    psi = np.arctan2(z.imag, z.real) * _DEG_PER_RAD
    # cos(p0 + psi) positive on (-90 - psi, 90 - psi); negative on the
    # complementary open half-circle.
    if sign > 0:
        center = -psi
    else:
        center = 180.0 - psi
    low, high = domain
    if high - low <= _INTERVAL_EPS:
        # A fixed p0 is allowed; check that single point directly.
        point = 0.5 * (low + high)
        real_area = _real_area(geom, point)
        if geom.peak.real_sign * real_area > 0:
            return [(low, high)]
        return []
    runs = []
    # Place the half-circle centred at `center` (mod 360) in every 360-degree
    # period which can overlap the domain.
    k_min = int(np.floor((low - center + 90.0) / 360.0)) - 1
    k_max = int(np.ceil((high - center - 90.0) / 360.0)) + 1
    for k in range(k_min, k_max + 1):
        lo = center - 90.0 + 360.0 * k
        hi = center + 90.0 + 360.0 * k
        lo = max(lo, low)
        hi = min(hi, high)
        if hi > lo + _INTERVAL_EPS:
            runs.append((lo, hi))
    return _merge_runs(runs)


def _merge_runs(runs, tol=_INTERVAL_EPS):
    runs = sorted((float(lo), float(hi)) for lo, hi in runs)
    merged = []
    for lo, hi in runs:
        if merged and lo <= merged[-1][1] + tol:
            merged[-1] = (merged[-1][0], max(merged[-1][1], hi))
        else:
            merged.append((lo, hi))
    return merged


def _intersect_runs(a, b, tol=_INTERVAL_EPS):
    result = []
    i = j = 0
    while i < len(a) and j < len(b):
        lo = max(a[i][0], b[j][0])
        hi = min(a[i][1], b[j][1])
        if hi > lo + tol:
            result.append((float(lo), float(hi)))
        elif abs(hi - lo) <= tol and (a[i][1] - a[i][0] <= tol or
                                     b[j][1] - b[j][0] <= tol):
            # A fixed-p0 scheme is a legitimate point interval; keep it
            # when both sides agree on that point.
            point = 0.5 * (lo + hi)
            result.append((point, point))
        if a[i][1] < b[j][1]:
            i += 1
        else:
            j += 1
    return _merge_runs(result)


def _all_sign_runs(geoms, scheme):
    domain = (scheme.p0_min, scheme.p0_max)
    runs = [domain]
    for geom in geoms:
        runs = _intersect_runs(runs, _sign_runs(geom, domain))
        if not runs:
            break
    return runs


# ---------------------------------------------------------------------------
# Minimax ratio search
# ---------------------------------------------------------------------------

def _objective(geoms):
    def value(p0):
        ratios = []
        for geom in geoms:
            if geom.coverage <= 0:
                return float('inf')
            real_area = _real_area(geom, p0)
            if geom.peak.real_sign * real_area <= 0:
                return float('inf')
            ratios.append(_imag_area(geom, p0) / geom.coverage)
        return max(ratios) if ratios else float('inf')
    return value


def _minimize_run(geoms, run):
    """Find the smallest worst ratio on one continuous feasible run.

    The ratio is a maximum of sums of absolute sinusoidal terms, so it can
    have several local minima.  A vectorised scan locates the basins and each
    basin is then refined with bounded scalar minimisation.  The scan density
    is chosen from the number of trapezoids, and a narrow run is scanned just
    as densely in relative terms.
    """
    objective = _objective(geoms)
    lo, hi = run
    if hi < lo:
        return None
    if hi - lo <= _INTERVAL_EPS:
        value = objective(float(lo))
        return (value, float(lo)) if np.isfinite(value) else None

    best = None

    def consider(p0):
        nonlocal best
        p0 = float(min(max(p0, lo), hi))
        value = objective(p0)
        if not np.isfinite(value):
            return
        if best is None or (
                value < best[0] - _RATIO_TOL or
                (abs(value - best[0]) <= _RATIO_TOL and
                 abs(p0) < abs(best[1]))):
            best = (value, p0)

    width = hi - lo
    # Nudge endpoints inward: the exact real-sign boundary is not a valid
    # certificate point.
    consider(lo + min(1e-9, width * 1e-6))
    consider(hi - min(1e-9, width * 1e-6))

    feature_count = 1
    for geom in geoms:
        feature_count = max(feature_count, int(geom.pair_bases.size))
    samples = int(min(4097, max(257, 2 * feature_count + 1)))
    xs = np.linspace(lo, hi, samples)
    values = _batched_ratios(geoms, xs)
    if not np.any(np.isfinite(values)):
        return best
    consider(float(xs[int(np.nanargmin(np.where(np.isfinite(values),
                                               values, np.nan)))]))
    for i in range(samples):
        if not np.isfinite(values[i]):
            continue
        left = values[i - 1] if i > 0 else values[i]
        right = values[i + 1] if i + 1 < samples else values[i]
        if values[i] <= left and values[i] <= right:
            left_bound = float(xs[max(0, i - 1)])
            right_bound = float(xs[min(samples - 1, i + 1)])
            if right_bound <= left_bound:
                consider(float(xs[i]))
                continue
            try:
                res = minimize_scalar(
                    objective, bounds=(left_bound, right_bound),
                    method='bounded',
                    options={'xatol': max(1e-13, width * 1e-13)})
            except ValueError:
                res = None
            if res is not None and np.isfinite(res.fun):
                consider(float(res.x))
            consider(float(xs[i]))
    return best


# ---------------------------------------------------------------------------
# Scheme solving and batch certification
# ---------------------------------------------------------------------------

def _solve_scheme(geoms, scheme):
    """Find the best feasible p0 on one scheme's continuous domain."""
    runs = _all_sign_runs(geoms, scheme)
    details = {
        'scheme_index': None,
        'p1': scheme.p1,
        'p0_interval': (scheme.p0_min, scheme.p0_max),
        'runs': runs,
        'feasible': False,
        'best_ratio': float('inf'),
        'ratio': float('inf'),
        'best_p0': None,
        'reason': None,
    }
    if not runs:
        details['reason'] = 'no common real-sign interval'
        return details
    best = None
    for run in runs:
        candidate = _minimize_run(geoms, run)
        if candidate is None:
            continue
        ratio, p0 = candidate
        if best is None or ratio < best[0] - _RATIO_TOL or (
                abs(ratio - best[0]) <= _RATIO_TOL and
                abs(p0) < abs(best[1])):
            best = (ratio, p0)
    if best is None:
        details['reason'] = 'no finite candidate'
        return details
    ratio, p0 = best
    p0 = _ensure_interior(geoms, p0, runs)
    if p0 is None:
        details['reason'] = 'real-sign boundary only'
        return details
    per_peak = [_peak_certificate(geom, p0) for geom in geoms]
    if not all(cert.passed for cert in per_peak):
        details['reason'] = 'requirements not met'
        return details
    worst = max(cert.imaginary_ratio for cert in per_peak)
    details.update({
        'feasible': True,
        'ratio': float(worst),
        'best_ratio': float(ratio),
        'best_p0': float(p0),
    })
    return details


def _ensure_interior(geoms, p0, runs, cap=None):
    """Move a boundary candidate slightly inside without losing feasibility.

    The real-sign boundary itself is not a certificate point.  Try a few
    diminishing inward steps, then widen the check to the midpoint of the
    feasible run when the optimum sits on a corner.
    """
    for lo, hi in runs:
        if lo - _INTERVAL_EPS <= p0 <= hi + _INTERVAL_EPS:
            width = hi - lo
            if width <= _INTERVAL_EPS:
                point = 0.5 * (lo + hi)
                checks = [_peak_certificate(geom, point) for geom in geoms]
                return float(point) if all(c.passed for c in checks) else None
            margins = [0.0, min(1e-9, width * 0.5),
                       min(1e-7, width * 1e-4),
                       min(1e-5, width * 1e-2)]
            for margin in margins:
                candidates = [min(max(p0, lo + margin), hi - margin)]
                if width > _INTERVAL_EPS * 1e4:
                    candidates.append(lo + width * 1e-7)
                    candidates.append(hi - width * 1e-7)
                else:
                    candidates.extend([lo, hi])
                for candidate in candidates:
                    checks = [_peak_certificate(geom, candidate)
                              for geom in geoms]
                    if all(cert.passed for cert in checks):
                        return float(candidate)
            # Last resort: sweep the run's interior on a fine relative grid.
            for fraction in np.linspace(0.0, 1.0, 101)[1:-1]:
                candidate = lo + fraction * width
                checks = [_peak_certificate(geom, candidate) for geom in geoms]
                if all(cert.passed for cert in checks):
                    return float(candidate)
    return None


def _evaluate_all(geoms, p0):
    return [_peak_certificate(geom, p0)
            for geom in geoms]


def _conflict_record(geoms_by_scheme, scheme_details):
    """Retain per-peak evidence when no common scheme is feasible."""
    reference = geoms_by_scheme[0] if geoms_by_scheme else []
    conflicts = []
    for geom in reference:
        if geom.min_coverage_ok:
            continue
        conflicts.append({
            'spectrum': geom.spectrum,
            'window': geom.peak.window,
            'peak_index': geom.peak_index,
            'reason': 'coverage',
            'coverage': float(geom.coverage),
            'min_coverage': geom.peak.min_coverage,
            'pairs': geom.pairs,
        })

    for scheme_index, details in enumerate(scheme_details):
        if details['feasible']:
            continue
        p0_probe = details['best_p0']
        if p0_probe is None and details['runs']:
            p0_probe = 0.5 * (details['runs'][0][0] + details['runs'][0][1])
        geoms = geoms_by_scheme[scheme_index]
        for geom in geoms:
            if p0_probe is None:
                real_area = float('nan')
                imag_area = float('nan')
                passed_at_candidate = False
                failure_at_candidate = details['reason']
            else:
                real_area = _real_area(geom, p0_probe)
                imag_area = _imag_area(geom, p0_probe)
                probe = _peak_certificate(geom, p0_probe)
                passed_at_candidate = probe.passed
                failure_at_candidate = probe.failure
            conflicts.append({
                'spectrum': geom.spectrum,
                'window': geom.peak.window,
                'scheme_index': scheme_index,
                'p1': details['p1'],
                'p0_interval': details['p0_interval'],
                'candidate_p0': p0_probe,
                'best_ratio': details['best_ratio'],
                'reason': details['reason'],
                'real_area': real_area,
                'imaginary_area': imag_area,
                'coverage': geom.coverage,
                'min_coverage': geom.peak.min_coverage,
                'real_sign': geom.peak.real_sign,
                'imag_cap': geom.peak.imag_cap,
                'passed_at_candidate': passed_at_candidate,
                'failure_at_candidate': failure_at_candidate,
                'real_area_unphased': complex(geom.real_base),
            })
    return conflicts


def _conflict_peak_records(geoms_by_scheme, scheme_details):
    """Per-peak records at each failed scheme's closest candidate point."""
    records = []
    for scheme_index, details in enumerate(scheme_details):
        if details['feasible']:
            continue
        p0_probe = details['best_p0']
        if p0_probe is None:
            if details['runs']:
                p0_probe = 0.5 * (details['runs'][0][0] +
                                  details['runs'][0][1])
            else:
                p0_probe = 0.5 * (details['p0_interval'][0] +
                                  details['p0_interval'][1])
        geoms = geoms_by_scheme[scheme_index]
        for geom in geoms:
            records.append(_peak_certificate(geom, p0_probe))
    return records


def certify_batch(spectra, experiment, signoff):
    """Certify a batch of complex spectra with one shared phase.

    Parameters
    ----------
    spectra : sequence of Spectrum or mapping, or mapping of names
        Each spectrum carries complex data, a strictly monotonic
        true-frequency axis and optionally a validity mask.
    experiment : ExperimentSheet or mapping
        Shared ``f0``, positive ``scale`` and peak windows.
    signoff : SignOffSheet or sequence of PhaseScheme
        Ordered phase schemes, each with a continuous allowed ``p0``
        interval.

    Returns
    -------
    PhaseCertificate
        On success ``feasible`` is True and the certificate contains the
        shared ``p0``, ``p1``, the phased data for every spectrum, and the
        registered peak windows with their real areas, absolute imaginary
        areas, covered lengths and acceptance results.

        If no common scheme is feasible, ``feasible`` is False,
        ``conflicts`` retains the conflicting peak evidence, ``phased`` is
        empty and the original complex data is preserved in ``original``.
    """
    experiment = _coerce_experiment(experiment)
    signoff = _coerce_signoff(signoff)
    items = _coerce_spectra(spectra)
    names = [name for name, _ in items]
    specs = [spec for _, spec in items]
    if len(set(names)) != len(names):
        raise ValueError('spectrum names must be unique')

    geoms_by_scheme = []
    for scheme in signoff.schemes:
        geoms = []
        for spec in specs:
            for peak_index, peak in enumerate(experiment.peaks):
                geoms.append(_prepare_peak(
                    spec, peak, experiment, scheme.p1, peak_index))
        geoms_by_scheme.append(geoms)

    scheme_details = []
    feasible = []
    for scheme_index, (scheme, geoms) in enumerate(
            zip(signoff.schemes, geoms_by_scheme)):
        details = _solve_scheme(geoms, scheme)
        details['scheme_index'] = scheme_index
        scheme_details.append(details)
        if details['feasible']:
            feasible.append((details['ratio'], scheme_index,
                             details['best_p0'], scheme))

    original = {name: spec.data for name, spec in zip(names, specs)}
    if not feasible:
        conflicts = _conflict_record(geoms_by_scheme, scheme_details)
        evidence_peaks = _conflict_peak_records(
            geoms_by_scheme, scheme_details)
        failure = PhaseCertificate(
            p0=float('nan'),
            p1=float('nan'),
            scheme_index=None,
            phased={},
            original=original,
            peaks=evidence_peaks,
            selection_ratio=float('inf'),
            feasible=False,
            conflicts=conflicts,
            conflicts_evidence=conflicts,
            experiment=experiment,
            signoff=signoff,
            schemes=_summarise_schemes(scheme_details),
        )
        failure._spectra = list(specs)
        return failure

    # Lowest worst ratio wins; ties are resolved by sign-off order.
    winner = min(feasible, key=lambda item: (round(item[0], 9), item[1]))
    ratio, scheme_index, p0, scheme = winner
    geoms = geoms_by_scheme[scheme_index]
    certs = _evaluate_all(geoms, p0)
    if not all(cert.passed for cert in certs):
        # Keep the certificate truthful; a numerical boundary candidate is
        # not presented as a passing result.
        conflicts = _conflict_record(geoms_by_scheme, scheme_details)
        evidence_peaks = _conflict_peak_records(
            geoms_by_scheme, scheme_details)
        failure = PhaseCertificate(
            p0=float('nan'), p1=float('nan'), scheme_index=None,
            phased={}, original=original, peaks=evidence_peaks,
            selection_ratio=float('inf'), feasible=False,
            conflicts=conflicts, conflicts_evidence=conflicts,
            experiment=experiment, signoff=signoff,
            schemes=_summarise_schemes(scheme_details),
        )
        failure._spectra = list(specs)
        return failure

    phased = {}
    for spec in specs:
        phased[spec.name] = spec._data * np.exp(
            1j * (p0 + scheme.p1 * experiment.unit(spec._frequency))
            * _RAD_PER_DEG)

    certificate = PhaseCertificate(
        p0=float(p0),
        p1=float(scheme.p1),
        scheme_index=int(scheme_index),
        phased=phased,
        original=original,
        peaks=certs,
        selection_ratio=float(ratio),
        feasible=True,
        conflicts=[],
        experiment=experiment,
        signoff=signoff,
        schemes=_summarise_schemes(scheme_details),
    )
    certificate._spectra = list(specs)
    return certificate


def _summarise_schemes(details):
    return [
        {
            'scheme_index': d['scheme_index'],
            'p1': d['p1'],
            'p0_interval': d['p0_interval'],
            'p0_runs': d['runs'],
            'feasible': d['feasible'],
            'best_ratio': d['best_ratio'],
            'best_p0': d['best_p0'],
            'reason': d['reason'],
        }
        for d in details
    ]


def reissue_batch(certificate, spectra=None, updates=None, additions=None):
    """Re-certify a batch, optionally adding raw samples first.

    This is the entry point for reissuing a whole batch certificate.  Every
    spectrum is re-phased from its original complex data; a previously
    phased spectrum is never kept alongside a new shared phase.

    Parameters
    ----------
    certificate : PhaseCertificate
        Certificate returned by :func:`certify_batch`.
    spectra : sequence or mapping, optional
        Replacement raw spectra.  When omitted, the original spectra stored
        in the certificate are reused.
    updates, additions : mapping, optional
        ``{spectrum_name: (frequency, data) or (frequency, data, valid)}``
        raw samples merged into an existing spectrum before re-certification.
        This fills a missing interval recovered from a reversed-coordinate
        acquisition without changing the experiment or sign-off sheets.

    Returns
    -------
    PhaseCertificate
        A fresh certificate.  ``reissued`` is True and, when the shared phase
        differs from the previous certificate, ``phase_changed`` is True.
        All spectra in ``phased`` reflect the newly selected phase.
    """
    if not isinstance(certificate, PhaseCertificate):
        raise TypeError('certificate must be a PhaseCertificate')
    experiment = certificate.experiment
    signoff = certificate.signoff
    if experiment is None or signoff is None:
        raise ValueError('certificate lacks its experiment and sign-off sheets')

    if updates is None:
        updates = additions
    elif additions:
        merged = dict(updates)
        merged.update(additions)
        updates = merged

    if spectra is None:
        bases = {}
        for spec in getattr(certificate, '_spectra', []):
            bases[spec.name] = spec
        if not bases:
            raise ValueError('certificate does not retain its raw spectra')
    else:
        bases = dict(_coerce_spectra(spectra))

    if updates:
        for name, payload in updates.items():
            if isinstance(payload, Mapping):
                frequency = payload.get(
                    'frequency', payload.get('freq', payload.get('f')))
                data = payload['data']
                valid = payload.get('valid', payload.get('mask', True))
                seed = {
                    'data': np.zeros_like(np.asarray(frequency, dtype=float)),
                    'frequency': frequency,
                    'valid': np.zeros_like(np.asarray(frequency, dtype=bool)),
                    'name': name,
                }
            else:
                if len(payload) == 2:
                    frequency, data = payload
                    valid = True
                else:
                    frequency, data, valid = payload
                seed = {
                    'data': np.zeros_like(np.asarray(frequency, dtype=float)),
                    'frequency': frequency,
                    'valid': np.zeros_like(np.asarray(frequency, dtype=bool)),
                    'name': name,
                }
            if name not in bases:
                # A spectrum may be introduced for the first time when its
                # missing interval is supplied.
                bases[name] = _coerce_spectrum(seed)
            bases[name] = bases[name].with_samples(frequency, data, valid)

    ordered = [bases[name] for name in bases]
    result = certify_batch(ordered, experiment, signoff)
    result.reissued = True
    old_phase = certificate.phases
    if result.feasible and np.all(np.isfinite(old_phase)):
        result.previous_phase = (float(old_phase[0]), float(old_phase[1]))
        result.phase_changed = not (
            np.isclose(result.p0, old_phase[0], atol=1e-9) and
            np.isclose(result.p1, old_phase[1], atol=1e-9))
    else:
        result.previous_phase = None
        result.phase_changed = result.feasible
    return result


# Common entry-point aliases.
autops_batch = certify_batch
batch_autops = certify_batch
reissue_autops_batch = reissue_batch
reissue_certificate = reissue_batch

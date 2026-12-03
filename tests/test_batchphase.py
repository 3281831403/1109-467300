"""
tests/test_batchphase.py — Tests for nmrglue.process.proc_batchphase

Covers the signed-off batch phase certificate: exact p0/p1 selection, the
smallest worst imaginary-area ratio, continuous allowed p0 intervals, peak
coverage/truncation, decreasing-frequency axes, missing intervals, repeat
measurements, reissue from raw samples, and the no-common-scheme conflict
report.  Ordinary autops behaviour is checked separately in
tests/test_autophase.py.
"""
import numpy as np
import pytest

from nmrglue.process.proc_batchphase import (
    ExperimentSheet,
    PeakSpec,
    PhaseScheme,
    SignOffSheet,
    Spectrum,
    certify_batch,
    reissue_batch,
)


# =============================================================================
# Helpers
# =============================================================================

def _spectrum(phase_deg, frequency, name, valid=None, amplitude=1.0):
    """A flat complex peak with the given phase error (degrees)."""
    frequency = np.asarray(frequency, dtype=float)
    data = amplitude * np.exp(1j * np.deg2rad(phase_deg)) * np.ones(
        frequency.shape, dtype=np.complex128)
    return Spectrum(data, frequency, valid, name=name)


def _single_peak_sheet(window=(-1.0, 1.0), sign=1, cap=0.2, coverage=0.0):
    return ExperimentSheet(
        f0=0.0,
        scale=1.0,
        peaks=[PeakSpec(window, sign, cap, coverage)],
    )


FREQ = np.array([-1.0, -0.5, 0.0, 0.5, 1.0])


# =============================================================================
# Acceptance scenario from the task description
# =============================================================================

def test_first_spectrum_chooses_zero_phase():
    """One spectrum with a zero phase error is certified at p0=0 when p1=0."""
    cert = certify_batch(
        [_spectrum(0.0, FREQ, 'first')],
        _single_peak_sheet(),
        SignOffSheet([PhaseScheme(p1=0.0, p0_min=-25.0, p0_max=5.0)]),
    )
    assert cert.feasible
    assert cert.p1 == 0.0
    assert cert.p0 == pytest.approx(0.0, abs=1e-7)
    assert len(cert.peaks) == 1
    assert cert.peaks[0].passed
    assert cert.peaks[0].coverage == pytest.approx(2.0)
    np.testing.assert_allclose(np.abs(cert.phased['first']), 1.0)


def test_two_spectra_choose_minus_ten_degrees():
    """0 and 20 degree spectra share the p0=-10 optimum; error is sin(10)."""
    cert = certify_batch(
        [_spectrum(0.0, FREQ, 'first'), _spectrum(20.0, FREQ, 'second')],
        _single_peak_sheet(),
        SignOffSheet([PhaseScheme(p1=0.0, p0_min=-25.0, p0_max=5.0)]),
    )
    assert cert.feasible
    assert cert.p0 == pytest.approx(-10.0, abs=1e-7)
    assert cert.p1 == 0.0
    assert cert.selection_ratio == pytest.approx(np.sin(np.deg2rad(10.0)),
                                                abs=1e-9)
    for peak in cert.peaks:
        assert peak.passed
        assert peak.imaginary_area / peak.coverage == pytest.approx(
            np.sin(np.deg2rad(10.0)), abs=1e-9)


def test_narrow_allowed_interval_reports_no_common_scheme():
    """Shrinking p0 to [-5, 5] makes the batch infeasible."""
    cert = certify_batch(
        [_spectrum(0.0, FREQ, 'first'), _spectrum(20.0, FREQ, 'second')],
        _single_peak_sheet(),
        SignOffSheet([PhaseScheme(p1=0.0, p0_min=-5.0, p0_max=5.0)]),
    )
    assert not cert.feasible
    assert cert.phased == {}
    assert cert.p0 != cert.p0  # NaN: no shared phase was issued
    np.testing.assert_allclose(np.angle(cert.original['first'][0], deg=True),
                               0.0, atol=1e-9)
    np.testing.assert_allclose(np.angle(cert.original['second'][0], deg=True),
                               20.0, atol=1e-9)
    assert cert.conflicts
    # Each spectrum appears in the conflict evidence with its real-sign
    # window and original amplitude retained.
    spectra = {item['spectrum'] for item in cert.conflicts
               if 'spectrum' in item and 'scheme_index' in item}
    assert {'first', 'second'} <= spectra


def test_narrow_feasible_interval_is_not_missed():
    """A feasible interval narrower than any coarse p0 grid is still found."""
    cert = certify_batch(
        [_spectrum(0.0, FREQ, 'first'), _spectrum(1.0, FREQ, 'second')],
        _single_peak_sheet(),
        SignOffSheet([PhaseScheme(p1=0.0, p0_min=-5.0, p0_max=-4.25)]),
    )
    assert cert.feasible
    assert -5.0 <= cert.p0 <= -4.25
    # The best available compromise is at the upper end: p0 = -4.25 leaves
    # a 4.25 degree error on each spectrum, so the worst ratio is sin(4.25).
    assert cert.selection_ratio == pytest.approx(
        np.sin(np.deg2rad(4.25)), abs=1e-8)
    assert cert.p0 == pytest.approx(-4.25, abs=1e-7)


# =============================================================================
# Peak integration details
# =============================================================================

def test_half_sample_truncation_uses_true_neighbours():
    """Window edges between samples are clipped to the true frequency limits."""
    freq = np.array([-1.5, -0.5, 0.5, 1.5])
    cert = certify_batch(
        [_spectrum(0.0, freq, 'half')],
        _single_peak_sheet(window=(-1.0, 1.0)),
        SignOffSheet([PhaseScheme(0.0, -25.0, 5.0)]),
    )
    assert cert.feasible
    peak = cert.peaks[0]
    # Covered length is 0.5 + 1.0 + 0.5 even though no sample lies exactly
    # at the limits.
    assert peak.coverage == pytest.approx(2.0)
    assert peak.real_area == pytest.approx(2.0)


def test_missing_samples_break_integration():
    """A missing sample splits the trapezoid run; the gap is not bridged."""
    freq = np.array([-1.0, 0.0, 1.0])
    valid = np.array([True, False, True])
    spec = _spectrum(0.0, freq, 'gap', valid=valid)
    cert = certify_batch(
        [spec],
        _single_peak_sheet(window=(-1.0, 1.0)),
        SignOffSheet([PhaseScheme(0.0, -25.0, 5.0)]),
    )
    # No adjacent valid pair remains, so the peak fails its coverage
    # requirement instead of silently integrating across the gap.
    assert not cert.feasible
    assert any(item.get('reason') == 'coverage' for item in cert.conflicts)


def test_peak_coverage_minimum_is_enforced():
    """A peak below its minimum covered length fails even with a good sign."""
    freq = np.array([0.4, 0.6, 0.8])
    cert = certify_batch(
        [_spectrum(0.0, freq, 'short')],
        _single_peak_sheet(window=(0.0, 1.0), coverage=1.0),
        SignOffSheet([PhaseScheme(0.0, -25.0, 5.0)]),
    )
    # Only the pair from 0.4 to 0.6 and 0.6 to 0.8 lies in the window:
    # coverage 0.4, below the requested 1.0.
    assert not cert.feasible


def test_decreasing_frequency_axis_is_supported():
    """A monotonic decreasing axis produces the same per-peak result."""
    increasing = _spectrum(0.0, FREQ, 'up')
    decreasing = Spectrum(
        np.ones(FREQ.size, dtype=np.complex128),
        FREQ[::-1],
        name='down',
    )
    cert = certify_batch(
        [increasing, decreasing],
        _single_peak_sheet(),
        SignOffSheet([PhaseScheme(0.0, -25.0, 5.0)]),
    )
    assert cert.feasible
    assert cert.p0 == pytest.approx(0.0, abs=1e-7)
    for peak in cert.peaks:
        assert peak.coverage == pytest.approx(2.0)
        assert peak.real_area == pytest.approx(2.0)
        assert peak.imaginary_area == pytest.approx(0.0, abs=1e-9)


def test_repeated_frequencies_are_averaged():
    """Repeat measurements at one frequency are reduced, not rejected."""
    freq = np.array([0.0, 0.0, 1.0])
    data = np.array([1.0, 1.0j, 1.0])
    spec = Spectrum(data, freq, name='repeat')
    assert spec.frequency == pytest.approx(np.array([0.0, 1.0]))
    assert spec.weights == pytest.approx(np.array([2.0, 1.0]))
    assert spec.data[0] == pytest.approx(0.5 + 0.5j)


# =============================================================================
# Selection across schemes and peaks
# =============================================================================

def test_lowest_worst_ratio_wins():
    """A scheme with a smaller worst imaginary ratio is selected."""
    sheet = ExperimentSheet(
        f0=0.0,
        scale=1.0,
        peaks=[
            PeakSpec((-1.0, 1.0), 1, 0.2),
            PeakSpec((2.0, 4.0), 1, 0.2),
        ],
    )
    freq = np.array([-1.0, 0.0, 1.0, 2.0, 3.0, 4.0])
    # The second peak has a 10 degree error, the first 0 degrees.
    data = np.ones(freq.size, dtype=np.complex128)
    data[3:] = np.exp(1j * np.deg2rad(10.0))
    spec = Spectrum(data, freq, name='two-peaks')
    cert = certify_batch(
        [spec],
        sheet,
        SignOffSheet([
            PhaseScheme(0.0, -25.0, 5.0),
            PhaseScheme(5.0, -25.0, 5.0),
        ]),
    )
    assert cert.feasible
    # p0 = -5 removes the 10 degree error only if p0 alone can do it; here
    # both peaks share the same flat data, so the best compromise is the
    # midpoint of 0 and 10 degrees.
    assert cert.p0 == pytest.approx(-5.0, abs=1e-6)


def test_sign_off_order_breaks_ties():
    """Equal worst ratios select the earlier sign-off scheme."""
    sheet = ExperimentSheet(
        f0=0.0, scale=1.0,
        peaks=[PeakSpec((-1.0, 1.0), 1, 0.3)])
    cert = certify_batch(
        [_spectrum(0.0, FREQ, 'first')],
        sheet,
        SignOffSheet([
            PhaseScheme(0.0, 0.0, 0.0),
            PhaseScheme(0.0, 0.0, 0.0),
        ]),
    )
    assert cert.feasible
    assert cert.scheme_index == 0


def test_p1_scheme_offsets_the_frequency_dependent_phase():
    """A supplied p1 is applied at each sample's true frequency."""
    freq = np.array([-2.0, -1.0, 0.0, 1.0, 2.0])
    data = np.exp(-1j * np.deg2rad(7.0 + 10.0 * freq / 2.0)) * np.ones(
        freq.size)
    cert = certify_batch(
        [Spectrum(data, freq, name='slope')],
        ExperimentSheet(0.0, 2.0, [PeakSpec((-2.0, 2.0), 1, 0.2)]),
        SignOffSheet([PhaseScheme(p1=10.0, p0_min=7.0, p0_max=7.0)]),
    )
    assert cert.feasible
    assert cert.p1 == 10.0
    assert cert.p0 == pytest.approx(7.0, abs=1e-7)
    # Zero phase error after applying p0=7, p1=10 with scale=2.
    np.testing.assert_allclose(np.angle(cert.phased['slope'], deg=True),
                               0.0, atol=1e-8)


def test_multiple_peaks_each_get_a_certificate():
    """Every registered peak of every spectrum is recorded."""
    freq = np.linspace(-1.0, 1.0, 301)
    data = np.where(freq > 0, -1.0, 1.0).astype(np.complex128)
    cert = certify_batch(
        [Spectrum(data, freq, name='a')],
        ExperimentSheet(0.0, 1.0, [
            PeakSpec((-1.0, -0.2), 1, 0.2),
            PeakSpec((0.2, 1.0), -1, 0.2),
        ]),
        SignOffSheet([PhaseScheme(0.0, -25.0, 5.0)]),
    )
    assert cert.feasible
    assert len(cert.peaks) == 2
    assert [p.spectrum for p in cert.peaks] == ['a', 'a']
    assert [p.window for p in cert.peaks] == [(-1.0, -0.2), (0.2, 1.0)]
    assert [p.passed for p in cert.peaks] == [True, True]


def test_imaginary_cap_is_enforced():
    """A peak whose absolute imaginary ratio exceeds the cap is rejected."""
    # 30 degree error between two spectra gives a 15 degree compromise, whose
    # imaginary ratio sin(15) is above 0.2.
    cert = certify_batch(
        [_spectrum(0.0, FREQ, 'a'), _spectrum(30.0, FREQ, 'b')],
        _single_peak_sheet(cap=0.2),
        SignOffSheet([PhaseScheme(0.0, -25.0, 5.0)]),
    )
    assert not cert.feasible


# =============================================================================
# Reissue behaviour
# =============================================================================

def test_reissue_adds_second_spectrum_and_rephases_first():
    """Filling the second spectrum changes the shared phase for both."""
    sheet = _single_peak_sheet()
    signoff = SignOffSheet([PhaseScheme(0.0, -25.0, 5.0)])
    first = certify_batch([_spectrum(0.0, FREQ, 'first')], sheet, signoff)
    assert first.p0 == pytest.approx(0.0, abs=1e-7)

    second_freq = np.array([-1.0, -0.5, 0.0, 0.5, 1.0])
    reissued = reissue_batch(
        first,
        updates={'second': (second_freq,
                            np.exp(1j * np.deg2rad(20.0))
                            * np.ones(second_freq.size))},
    )
    assert reissued.reissued
    assert reissued.feasible
    assert reissued.p0 == pytest.approx(-10.0, abs=1e-7)
    assert reissued.phase_changed
    assert reissued.previous_phase == pytest.approx((0.0, 0.0))
    # The first spectrum is re-phased from its original complex data; the
    # old 0-degree result is not retained as the new certificate's output.
    assert np.angle(reissued.phased['first'][0], deg=True) == pytest.approx(
        -10.0, abs=1e-7)
    assert first.phased['first'][0] == pytest.approx(
        np.exp(1j * 0.0) * 1.0)


def test_reissue_without_phase_change_keeps_phase():
    """Adding samples which do not move the optimum does not change phase."""
    sheet = _single_peak_sheet()
    signoff = SignOffSheet([PhaseScheme(0.0, -25.0, 5.0)])
    spec = _spectrum(0.0, FREQ, 'first')
    first = certify_batch([spec], sheet, signoff)
    reissued = reissue_batch(
        first, updates={'first': (FREQ, spec.data)})
    assert reissued.feasible
    assert not reissued.phase_changed
    assert reissued.p0 == pytest.approx(first.p0, abs=1e-9)


def test_reissue_fills_missing_interval_locally():
    """A partially readable reverse-axis spectrum is completed locally."""
    freq_up = np.array([-1.0, -0.5, 0.0, 0.5, 1.0])
    first = _spectrum(0.0, freq_up, 'first')

    freq_down = np.array([1.0, 0.75, 0.25, -0.25, -0.75, -1.0])
    valid = np.array([True, True, False, False, True, True])
    partial = _spectrum(20.0, freq_down, 'second', valid=valid)
    sheet = _single_peak_sheet()
    signoff = SignOffSheet([PhaseScheme(0.0, -25.0, 5.0)])
    cert = certify_batch([first, partial], sheet, signoff)
    # The readable local segments alone give 0.5 of covered length; the
    # missing middle is not bridged and contributes no area.
    second = [p for p in cert.peaks if p.spectrum == 'second'][0]
    assert second.coverage == pytest.approx(0.5)

    # Supplying the missing middle from the reverse acquisition completes
    # the window and leaves the shared phase available.
    filled = reissue_batch(
        cert,
        updates={'second': (np.array([0.25, -0.25]),
                            np.exp(1j * np.deg2rad(20.0))
                            * np.ones(2))},
    )
    assert filled.feasible
    assert filled.reissued
    second_filled = [p for p in filled.peaks
                     if p.spectrum == 'second'][0]
    assert second_filled.coverage == pytest.approx(2.0)


def test_reissue_from_infeasible_certificate_after_filling():
    """A failed certificate can still be reissued once samples complete."""
    freq = np.linspace(-1.0, 1.0, 201)
    first = _spectrum(0.0, freq, 'first')
    partial = Spectrum(
        np.exp(1j * np.deg2rad(20.0)) * np.array([1.0, 1.0]),
        np.array([1.0, -1.0]),
        np.array([True, True]),
        name='second',
        nominal_step=freq[1] - freq[0],
    )
    sheet = ExperimentSheet(
        f0=0.0, scale=1.0,
        peaks=[PeakSpec((-1.0, 1.0), 1, 0.3)])
    signoff = SignOffSheet([PhaseScheme(0.0, -25.0, 5.0)])
    failed = certify_batch([first, partial], sheet, signoff)
    assert not failed.feasible
    assert failed._spectra
    filled = reissue_batch(
        failed,
        updates={'second': (freq[50:151],
                            np.exp(1j * np.deg2rad(20.0)) * np.ones(101))},
    )
    assert filled.feasible
    assert filled.p0 == pytest.approx(-10.0, abs=1e-6)
    assert filled.reissued
    assert np.angle(filled.phased['first'][0], deg=True) == pytest.approx(
        -10.0, abs=1e-6)


def test_reissue_preserves_original_on_conflict():
    """When the completed batch has no common scheme, originals survive."""
    freq_up = np.array([-1.0, -0.5, 0.0, 0.5, 1.0])
    first = _spectrum(0.0, freq_up, 'first')
    sheet = _single_peak_sheet()
    narrow = SignOffSheet([PhaseScheme(0.0, -5.0, 5.0)])
    cert = certify_batch([first], sheet, narrow)
    assert cert.feasible
    reissued = reissue_batch(
        cert,
        updates={'second': (freq_up,
                            np.exp(1j * np.deg2rad(20.0))
                            * np.ones(freq_up.size))},
    )
    assert not reissued.feasible
    assert reissued.phased == {}
    np.testing.assert_allclose(
        np.angle(reissued.original['first'][0], deg=True), 0.0, atol=1e-9)
    np.testing.assert_allclose(
        np.angle(reissued.original['second'][0], deg=True), 20.0, atol=1e-9)
    assert reissued.conflicts


# =============================================================================
# Ordinary autops is untouched
# =============================================================================

def test_autops_still_works():
    """The existing single-spectrum autops call remains available."""
    import nmrglue as ng
    t = np.arange(64) / 1000.0
    fid = np.exp(1j * 2 * np.pi * 100.0 * t)
    fid[0] *= 0.5
    data = np.fft.fftshift(np.fft.fft(fid))
    phased = ng.proc_autophase.autops(data, 'acme', disp=False)
    assert phased.shape == data.shape


# =============================================================================
# Input validation
# =============================================================================

def test_non_monotonic_frequency_raises():
    with pytest.raises(ValueError, match='monotonic'):
        Spectrum(np.ones(3, dtype=np.complex128), np.array([0.0, 1.0, 0.0]))


def test_negative_scale_raises():
    with pytest.raises(ValueError, match='scale must be positive'):
        ExperimentSheet(0.0, -1.0, [PeakSpec((-1.0, 1.0))])


def test_peak_sign_string_accepted():
    peak = PeakSpec((-1.0, 1.0), 'negative')
    assert peak.real_sign == -1
    peak = PeakSpec((-1.0, 1.0), 'positive')
    assert peak.real_sign == 1


if __name__ == '__main__':
    import pytest as _pytest
    _pytest.main([__file__, '-v'])

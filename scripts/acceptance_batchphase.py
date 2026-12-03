"""Independent acceptance check for the signed batch phase certificate.

Run from the repository root with ``python scripts/acceptance_batchphase.py``.
The script only uses the public API and reports each task-level requirement
with a PASS/FAIL line.
"""
import sys

import numpy as np

from nmrglue.process.proc_batchphase import (
    ExperimentSheet,
    PeakSpec,
    PhaseScheme,
    SignOffSheet,
    Spectrum,
    certify_batch,
    reissue_batch,
)

FAILURES = []


def check(name, expected, actual, tol=1e-7):
    ok = np.allclose(actual, expected, atol=tol, equal_nan=True)
    print(f'{name}: {"PASS" if ok else "FAIL"} expected={expected!r} '
          f'actual={actual!r}')
    if not ok:
        FAILURES.append(name)


FREQ = np.array([-1.0, -0.5, 0.0, 0.5, 1.0])


def flat(phase, frequency, name):
    return Spectrum(np.exp(1j * np.deg2rad(phase)) * np.ones(frequency.size),
                    frequency, name=name)


sheet = ExperimentSheet(
    f0=0.0,
    scale=1.0,
    peaks=[PeakSpec((-1.0, 1.0), real_sign=1, imag_cap=0.2)],
)
signoff = SignOffSheet([PhaseScheme(p1=0.0, p0_min=-25.0, p0_max=5.0)])

# 1. First spectrum only: p0 = 0.
first = certify_batch([flat(0.0, FREQ, 'first')], sheet, signoff)
check('single spectrum p0', 0.0, first.p0)
check('single spectrum p1', 0.0, first.p1)
check('single spectrum amplitudes', np.ones(FREQ.size),
      np.abs(first.phased['first']))

# 2. Second spectrum with 20 degrees: p0 = -10, worst error sin(10).
both = certify_batch(
    [flat(0.0, FREQ, 'first'), flat(20.0, FREQ, 'second')], sheet, signoff)
check('two spectra p0', -10.0, both.p0, tol=1e-6)
check('two spectra worst ratio', np.sin(np.deg2rad(10.0)),
      both.selection_ratio, tol=1e-8)
check('two spectra peak ratios', np.sin(np.deg2rad(10.0)),
      np.array([p.imaginary_area / p.coverage for p in both.peaks]), tol=1e-8)

# 3. Half-sample truncation: the window [-1, 1] covers 0.5+1+0.5.
half_freq = np.array([-1.5, -0.5, 0.5, 1.5])
half = certify_batch([flat(0.0, half_freq, 'half')], sheet, signoff)
check('half-sample coverage', 2.0, half.peaks[0].coverage)
check('half-sample real area', 2.0, half.peaks[0].real_area)

# 4. Reverse axis with a locally readable window; the gap is not bridged.
reverse_freq = np.array([1.0, 0.75, 0.25, -0.25, -0.75, -1.0])
reverse_valid = np.array([True, True, False, False, True, True])
partial = flat(20.0, reverse_freq, 'second')
partial._valid = reverse_valid
partial_cert = certify_batch(
    [flat(0.0, FREQ, 'first'), partial], sheet, signoff)
second_peak = [p for p in partial_cert.peaks if p.spectrum == 'second'][0]
check('reverse partial coverage', 0.5, second_peak.coverage)

# 5. Reissue with the missing interval: p0 changes and first is re-phased.
reissued = reissue_batch(
    first,
    updates={'second': (FREQ, flat(20.0, FREQ, 'second').data)},
)
check('reissued p0', -10.0, reissued.p0, tol=1e-6)
check('reissue reports phase change', True, reissued.phase_changed)
check('first spectrum re-phased', np.deg2rad(-10.0) * -0.0,
      np.angle(reissued.phased['first'][0]) - np.deg2rad(-10.0))
check('second spectrum re-phased', np.deg2rad(10.0),
      np.angle(reissued.phased['second'][0]))

# 6. Narrow interval [-5, 5] has no common scheme; originals survive.
narrow = SignOffSheet([PhaseScheme(p1=0.0, p0_min=-5.0, p0_max=5.0)])
conflict = certify_batch(
    [flat(0.0, FREQ, 'first'), flat(20.0, FREQ, 'second')], sheet, narrow)
check('narrow interval infeasible', False, conflict.feasible)
check('narrow keeps first original', np.deg2rad(0.0),
      np.angle(conflict.original['first'][0]))
check('narrow keeps second original', np.deg2rad(20.0),
      np.angle(conflict.original['second'][0]))
check('narrow reports conflicts', True, bool(conflict.conflicts))

# 7. A narrow feasible pocket is found without a coarse p0 grid.
pocket = certify_batch(
    [flat(0.0, FREQ, 'first'), flat(1.0, FREQ, 'second')], sheet,
    SignOffSheet([PhaseScheme(p1=0.0, p0_min=-1.0, p0_max=-0.75)]))
check('narrow feasible p0', -0.75, pocket.p0, tol=1e-6)

# 8. Repeated measurements at one frequency are averaged.
repeat = Spectrum(np.array([1.0 + 0j, 1.0j, 1.0]),
                  np.array([0.0, 0.0, 1.0]), name='repeat')
check('repeat frequency reduction', np.array([0.0, 1.0]), repeat.frequency)
check('repeat value mean', 0.5 + 0.5j, repeat.data[0])

print()
if FAILURES:
    print(f'FAILED {len(FAILURES)} checks: {FAILURES}')
    sys.exit(1)
print('All acceptance checks passed.')

"""Witness series for the top-3 discord question.

Scenario reconstructed with this repo's saxpy rules:
  - win_size W=8 sliding windows, znorm_threshold=0.01 (saxpy.znorm:
    a window whose variance < 0.01**2 is only mean-centered, not scaled).
  - First discord D1 is finalized at position P1.
  - Candidate A: a (near-)constant window (SAX word 'bbbb') whose start
    lies inside D1's exclusion zone [P1-W+1, P1+W-1].
  - Candidate B: another constant window (same SAX word 'bbbb'), far away,
    holding repeated identical values; one permitted raw-value correction
    (delta=0.05 on the last sample) pushes its std across 0.01.
  - Witness W1 = values as stored.  Witness W2 = W1 with the single
    permitted correction applied to B's window.

Both witnesses are checked with saxpy's direct lookup
(find_discords_brute_force), which ranks by nearest-neighbor distance over
z-normalized windows at original time positions.

Construction: the series is a constant desert (LEVEL) with a handful of
8-sample event cores LEVEL + AMP*shape.  AMP is chosen in the narrow band
[0.01, 0.0104] so that
  - each full core window crosses the 0.01 std threshold (variance AMP^2),
    hence is z-SCALED and its normalized shape equals `shape` exactly;
  - every partial window touching a core (<=7 deviating samples, shapes
    are built with min sample^2 >= 0.7) stays below the threshold, hence
    is only mean-centered and harmless (NN distance ~0).
As a result the only scaled windows are the event cores (plus B's edited
window in W2), and the nearest-neighbor landscape is exactly the designed
one:
  D1  NN ~ sqrt(8) via constant windows      -> rank 1 in W1 and W2
  B   NN 2.0 via G_B's core (only in W2)     -> rank 2 in W2
  C   NN 1.8 via its cousin                  -> rank 2 in W1, rank 3 in W2
  D   NN 1.5 via its cousin                  -> rank 3 in W1
  G_B, G_B2, C's and D's cousin chains       -> NN <= 1.0, never podium
  A   constant window inside D1's zone       -> excluded, never appears
"""
import random

import numpy as np

from saxpy.discord import find_discords_brute_force
from saxpy.sax import sax_via_window
from saxpy.znorm import znorm

W = 8                 # sliding window size
LEVEL = 5.0           # constant desert level
AMP = 0.0102          # core amplitude: core var 1.04e-4 >= 1e-4 (scaled),
                      # partial windows <= 0.9125*AMP^2 < 1e-4 (unscaled)
DELTA = 0.05          # permitted correction of one raw reading in B's window

P1 = 64               # finalized first discord D1 (core start)
PA = P1 + 7           # A: window start inside D1's exclusion zone
PG, PG2 = 160, 192    # G_B core and its cousin
PC, PC1, PC2 = 224, 256, 288   # C core and its cousins
PD, PD1, PD2 = 320, 352, 384   # D core and its cousins
N = 431               # series length; B's window is the last one
PB = N - W            # B: constant window at the very end

CORES = [P1, PG, PG2, PC, PC1, PC2, PD, PD1, PD2]


def normalize_shape(vec):
    """Mean 0, norm sqrt(W): znorm(LEVEL + AMP * shape) == shape."""
    vec = np.asarray(vec, dtype=float)
    vec = vec - vec.mean()
    return vec * np.sqrt(W) / np.linalg.norm(vec)


def dist(x, y):
    return float(np.linalg.norm(np.asarray(x) - np.asarray(y)))


def spread_ok(shape, min_end_sq=0.7):
    """Endpoint samples^2 >= min_end_sq.

    Partial windows touching a core hold a prefix or suffix of its shape;
    with both endpoints^2 >= 0.7 every proper prefix/suffix sums to
    <= 7.3, so each partial's variance stays <= AMP^2*7.3/8 < 0.95e-4,
    safely below the 1e-4 znorm threshold.
    """
    shape = np.asarray(shape)
    return bool(shape[0] ** 2 >= min_end_sq and shape[-1] ** 2 >= min_end_sq)


def random_shape(rng, min_dists=(), min_end_sq=0.7):
    for _ in range(200000):
        cand = normalize_shape(rng.normal(size=W))
        if not spread_ok(cand, min_end_sq):
            continue
        if all(dist(cand, s) >= md for s, md in min_dists):
            return cand
    raise RuntimeError('no shape found')


def shape_with_dot(base, dot, rng, min_dists=(), away_from=None, min_end_sq=0.7):
    """Shape x: mean 0, ||x|| = sqrt(W), x . base == dot, spread_ok.

    distance(x, base) = sqrt(2*W - 2*dot) since both have norm sqrt(W).
    """
    base = np.asarray(base, dtype=float)
    for _ in range(200000):
        r = rng.normal(size=W)
        r = r - r.mean()
        r = r - base * (r @ base) / (base @ base)
        r = r / np.linalg.norm(r)
        if away_from is not None and r @ away_from > 0:
            r = -r
        alpha = dot / W
        beta = np.sqrt(W - dot ** 2 / W)
        cand = alpha * base + beta * r
        if not spread_ok(cand, min_end_sq):
            continue
        if all(dist(cand, s) >= md for s, md in min_dists):
            return cand
    raise RuntimeError('no shape found')


def build_shapes():
    """Build z-normalized core shapes with designed mutual distances."""
    rng = np.random.RandomState(20261207)

    u1 = normalize_shape([1, -1, 1, -1, 1, -1, 1, -1])       # D1 core
    u_b = normalize_shape([-1, -1, -1, -1, -1, -1, -1, 7])   # B after edit

    far_from_u1 = 2.829   # > sqrt(8): D1's NN comes from constant windows

    # G_B at distance 2.0 from B's post-edit spike; G_B2 at 1.0 from G_B.
    g = shape_with_dot(u_b, (2 * W - 2.0 ** 2) / 2, rng,
                       min_dists=[(u1, far_from_u1)])
    g2 = shape_with_dot(g, (2 * W - 1.0 ** 2) / 2, rng,
                        min_dists=[(u1, far_from_u1), (u_b, 2.2)],
                        away_from=u_b)

    # C with cousin C1 at 1.8 and C2 at 0.5 from C1 (far side of C).
    c = random_shape(rng, min_dists=[(u1, far_from_u1), (u_b, 2.3),
                                     (g, 1.8), (g2, 1.8)])
    c1 = shape_with_dot(c, (2 * W - 1.8 ** 2) / 2, rng,
                        min_dists=[(u1, far_from_u1), (u_b, 2.2)])
    c2 = shape_with_dot(c1, (2 * W - 0.5 ** 2) / 2, rng,
                        min_dists=[(u1, far_from_u1), (u_b, 2.2), (c, 1.8)],
                        away_from=c)

    # D with cousin D1_ at 1.5 and D2_ at 0.5 from D1_ (far side of D).
    d = random_shape(rng, min_dists=[(u1, far_from_u1), (u_b, 2.3),
                                     (g, 1.8), (g2, 1.8),
                                     (c, 1.8), (c1, 1.8), (c2, 1.8)])
    d1 = shape_with_dot(d, (2 * W - 1.5 ** 2) / 2, rng,
                        min_dists=[(u1, far_from_u1), (u_b, 2.2),
                                   (c, 1.8), (c1, 1.8), (c2, 1.8)])
    d2 = shape_with_dot(d1, (2 * W - 0.5 ** 2) / 2, rng,
                        min_dists=[(u1, far_from_u1), (u_b, 2.2), (d, 1.5),
                                   (c, 1.8), (c1, 1.8), (c2, 1.8)],
                        away_from=d)

    shapes = (u1, u_b, g, g2, c, c1, c2, d, d1, d2)
    # B's post-edit nearest neighbor must be g (2.0) and nothing closer.
    for s in shapes:
        if s is u_b or s is g:
            continue
        assert dist(u_b, s) >= 2.0 - 1e-9, dist(u_b, s)
    # C's and D's nearest neighbors must be their own cousins.
    for s in (u1, u_b, g, g2, d, d1, d2):
        assert dist(c, s) >= 1.8 - 1e-9
    for s in (u1, u_b, g, g2, c, c1, c2):
        assert dist(d, s) >= 1.5 - 1e-9
    return shapes


def build_series(shapes, edited):
    u1, u_b, g, g2, c, c1, c2, d, d1, d2 = shapes
    series = np.full(N, LEVEL)
    for pos, shape in zip(CORES, (u1, g, g2, c, c1, c2, d, d1, d2)):
        series[pos:pos + W] = LEVEL + AMP * shape
    if edited:                    # the one permitted correction:
        series[N - 1] = LEVEL + DELTA   # last sample of B's window
    return series


def check_threshold_layout(series, edited):
    """Exactly the designed cores (plus B's window in W2) may be scaled."""
    scaled = {i for i in range(len(series) - W + 1)
              if np.std(series[i:i + W]) >= 0.01}
    expected = set(CORES)
    if edited:
        expected.add(PB)
    assert scaled == expected, (sorted(scaled - expected),
                                sorted(expected - scaled))


def nn_table(series):
    n = len(series) - W + 1
    zn = np.array([znorm(series[i:i + W]) for i in range(n)])
    rows = []
    for i in range(n):
        best, arg = np.inf, -1
        for j in range(n):
            if abs(i - j) < W:
                continue
            cur = dist(zn[i], zn[j])
            if cur < best:
                best, arg = cur, j
        rows.append((best, i, arg))
    rows.sort(reverse=True)
    return rows


def sax_word(series, pos):
    data = sax_via_window(series[pos:pos + W], win_size=W, paa_size=4,
                          alphabet_size=3, nr_strategy=None)
    return next(iter(data.keys()))


def report(name, series):
    print('=' * 74)
    print(name)
    print('=' * 74)
    std_b = float(np.std(series[PB:PB + W]))
    print('B window std = %.5f  (znorm threshold 0.01 -> %s)'
          % (std_b, 'SCALED' if std_b >= 0.01 else 'only mean-centered'))
    print('SAX word of A window (start %d): %s' % (PA, sax_word(series, PA)))
    print('SAX word of B window (start %d): %s' % (PB, sax_word(series, PB)))

    rows = nn_table(series)
    print('largest nearest-neighbor distances (dist, start, nn_start):')
    for best, i, arg in rows[:8]:
        print('  %.4f  start=%3d  nn=%3d' % (best, i, arg))

    random.seed(0)
    discords = find_discords_brute_force(series, W, num_discords=3)
    print('find_discords_brute_force top-3:')
    for pos, dd in discords:
        print('  start=%3d  nn_dist=%.4f' % (pos, dd))

    p_first = discords[0][0]
    zone = range(max(0, p_first - W + 1), p_first + W)
    print('round-1 discord at %d; exclusion zone of starts: [%d, %d];'
          '  A start %d inside: %s'
          % (p_first, zone.start, zone.stop - 1, PA, PA in zone))
    print('A on podium: %s   B on podium: %s'
          % (any(p == PA for p, _ in discords),
             any(p == PB for p, _ in discords)))
    return discords


def main():
    shapes = build_shapes()
    u_b = shapes[1]

    w1 = build_series(shapes, edited=False)
    w2 = build_series(shapes, edited=True)

    # sanity: B's edited window z-normalizes to the designed spike shape
    assert np.allclose(znorm(w2[PB:PB + W]), u_b, atol=1e-8)
    # sanity: the two witnesses differ in exactly one raw reading
    assert np.sum(w1 != w2) == 1
    # sanity: threshold layout is exactly as designed in both witnesses
    check_threshold_layout(w1, edited=False)
    check_threshold_layout(w2, edited=True)

    d1 = report('Witness W1 (values as stored)', w1)
    d2 = report('Witness W2 (one permitted correction in B window)', w2)

    print()
    print('summary')
    print('  W1 podium starts:', [p for p, _ in d1])
    print('  W2 podium starts:', [p for p, _ in d2])
    assert [p for p, _ in d1] == [P1, PC, PD]
    assert [p for p, _ in d2] == [P1, PB, PC]
    assert all(p != PA for p, _ in d1 + d2)
    print('  OK: D1 first in both; A never appears; '
          'B appears only after the threshold-crossing correction.')


if __name__ == '__main__':
    main()

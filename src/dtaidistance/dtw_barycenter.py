# -*- coding: UTF-8 -*-
"""
dtaidistance.dtw_barycenter
~~~~~~~~~~~~~~~~~~~~~~~~~~~

Dynamic Time Warping (DTW) Barycenter

:author: Wannes Meert
:copyright: Copyright 2020-2022 KU Leuven, DTAI Research Group.
:license: Apache License, Version 2.0, see LICENSE for details.

"""
import logging
import math
import array
import random
from collections import namedtuple

from .dtw import warping_path, warping_paths, distance_matrix, DTWSettings
from . import dtw_ndim
from . import ed
from . import util
from . import util_numpy
from .util import SeriesContainer
from .exceptions import NumpyException


DBASupport = namedtuple('DBASupport', ['center', 'weights', 'missing', 'pair_counts'])
DBASupport.__doc__ = """Result of an all-optimal-paths DBA iteration.

:param center: New averaging sequence. Positions without any support keep
    their previous value (see ``missing``).
:param weights: Effective weight of every center position. For a single
    trial the weight of a position is its expected number of pairings when
    one of that trial's optimal alignments is chosen uniformly, so a trial
    with many tied alignments does not outweigh a single-path trial. A value
    above 1 means the position is paired to multiple observation positions
    within an alignment (true multiplicity).
:param missing: Center positions that no legal optimal path of any trial
    passes through (their value is copied from the previous center).
:param pair_counts: Total number of actual template/observation pairings
    accumulated at every center position over all trials, as exact
    arbitrary-precision integers.
"""


logger = logging.getLogger("be.kuleuven.dtai.distance")


dtw_cc = None
try:
    from . import dtw_cc
except ImportError:
    logger.debug('DTAIDistance C library not available')
    dtw_cc = None


try:
    if util_numpy.test_without_numpy():
        raise ImportError()
    import numpy as np
except ImportError:
    np = None


def get_good_c(s, mask, nb_initial_samples, use_c=False, **kwargs):
    if nb_initial_samples > len(s):
        nb_initial_samples = len(s)
    mask_size = np.sum(mask)
    cs = []
    randthr = nb_initial_samples / mask_size
    for i in range(len(s)):
        if mask[i]:
            if random.random() <= randthr:
                cs.append(s[i])
        if len(cs) == nb_initial_samples:
            break
        else:
            randthr = (nb_initial_samples - len(cs)) / (mask_size - i - 1)
    d = distance_matrix(cs, use_c=use_c,  **kwargs)
    d = d.sum(axis=1)
    best_i = np.argmin(d)
    return s[best_i]


def dba_loop(s, c=None, max_it=10, thr=0.001, mask=None,
             keep_averages=False, use_c=False, nb_initial_samples=None, nb_prob_samples=None, **kwargs):
    """Loop around the DTW Barycenter Averaging (DBA) method until convergence.

    :param s: Container of sequences
    :param c: Initial averaging sequence.
        If none is given, the first one is used (unless if nb_initial_samples is set).
        Better performance can be achieved by starting from an informed
        starting point (Petitjean et al. 2011).
    :param max_it: Maximal number of calls to DBA.
    :param thr: Convergence if the DBA is changing less than this value.
    :param mask: Boolean array with the series in s to use. If None, use all.
    :param keep_averages: Keep all DBA values (for visualisation or debugging).
    :param nb_initial_samples: If c is None, and this argument is not None, select
        nb_initial_samples samples and select the series closest to all other samples
        as c.
    :param nb_prob_samples: Probabilistically sample the best path instead of the
        deterministic version.
    :param use_c: Use a fast C implementation instead of a Python version.
    :param kwargs: Arguments for dtw.distance
    """
    if np is None:
        raise NumpyException('The method dba_loop requires Numpy to be available')
    s = SeriesContainer.wrap(s)
    ndim = s.detected_ndim
    avg = None
    avgs = None
    if keep_averages:
        avgs = []
    if mask is None:
        mask = np.full((len(s),), True, dtype=bool)
    if nb_prob_samples is None:
        nb_prob_samples = 0
    if c is None:
        if nb_initial_samples is None:
            curi = 0
            while mask[curi] is False:
                curi += 1
            c = s[curi]
        else:
            c = get_good_c(s, mask, nb_initial_samples, use_c=use_c, **kwargs)

        # You can also use a constant function, but this gives worse performance.
        # After the first iteration, this will be the average of all
        # sequences. The disadvantage is that this might create e.g. multiple
        # peaks for a sequence with only one peak (but shifted) and then the
        # original sequences will map their single peak to the different peaks
        # in the first average and converge to that as a local optimum.
        # t = s.get_avg_length()
        # c = array.array('d', [0] * t)
    if use_c:
        if np is not None and isinstance(mask, np.ndarray):
            # The C code requires a bit array of uint8 (or unsigned char)
            mask_copy = np.packbits(mask, bitorder='little')
        else:
            raise Exception('Mask only implemented for C when passing a Numpy array. '
                            f'Got {type(mask)}')
    else:
        mask_copy = mask

    if not use_c and nb_prob_samples != 0:
        raise Exception('The parameter nb_prob_samples is not available in the Python implementation!')

    for it in range(max_it):
        logger.debug('DBA Iteration {}'.format(it))
        if use_c:
            assert(c is not None)
            c_copy = c.copy()  # The C code reuses this array
            # c_copy = c.flatten()
            if ndim == 1:
                dtw_cc.dba(s, c_copy, mask=mask_copy, nb_prob_samples=nb_prob_samples, **kwargs)
                # avg = c_copy
            else:
                dtw_cc.dba_ndim(s, c_copy, mask=mask_copy, nb_prob_samples=nb_prob_samples, ndim=ndim, **kwargs)
                # avg = c_copy.reshape(-1, ndim)
            avg = c_copy
        else:
            if not nb_prob_samples:
                avg = dba(s, c, mask=mask, use_c=use_c, **kwargs)
            else:
                avg = dba(s, c, mask=mask, nb_prob_samples=nb_prob_samples, use_c=use_c, **kwargs)
        if keep_averages:
            avgs.append(avg)
        if thr is not None and c is not None:
            diff = 0
            # diff = np.sum(np.subtract(avg, c))
            if ndim == 1:
                for av, cv in zip(avg, c):
                    diff += abs(av - cv)
            else:
                for av, cv in zip(avg, c):
                    diff += max(abs(av[d] - cv[d]) for d in range(ndim))
            diff /= len(avg)
            if diff <= thr:
                logger.debug('DBA converged at {} iterations (avg diff={}).'.format(it, diff))
                break
        c = avg
    if keep_averages:
        return avg, avgs
    return avg


def dba(s, c, mask=None, samples=None, use_c=False, nb_initial_samples=None, **kwargs):
    """DTW Barycenter Averaging.

    F. Petitjean, A. Ketterlin, and P. Gan ̧carski.
    A global averaging method for dynamic time warping, with applications to clustering.
    Pattern Recognition, 44(3):678–693, 2011.

    :param s: Container of sequences
    :param c: Initial averaging sequence.
        If none is given, the first one is used (unless if nb_initial_samples is set).
        Better performance can be achieved by starting from an informed
        starting point (Petitjean et al. 2011).
    :param mask: Boolean array with the series in s to use. If None, use all.
    :param nb_initial_samples: If c is None, and this argument is not None, select
        nb_initial_samples samples and select the series closest to all other samples
        as c.
    :param use_c: Use a fast C implementation instead of a Python version.
    :param kwargs: Arguments for dtw.distance
    :return: Bary-center of length len(c).
    """
    if samples is not None and samples > 0:
        # TODO
        raise Exception("Prob sampling for DBA not yet implemented for Python")
    s = SeriesContainer.wrap(s)
    ndim = s.detected_ndim
    if mask is not None and not mask.any():
        # Mask has not selected any series
        print("Empty mask, returning zero-constant average")
        c = array.array('d', [0] * len(s[0]))
        return c
    if mask is None:
        mask = np.full((len(s),), True, dtype=bool)
    if c is None:
        if nb_initial_samples is None:
            curi = 0
            while mask[curi] is False:
                curi += 1
            c = s[curi]
        else:
            c = get_good_c(s, mask, nb_initial_samples, use_c=use_c, **kwargs)
    t = len(c)
    assoctab = [[] for _ in range(t)]
    for idx, seq in enumerate(s):
        if mask is not None and not mask[idx]:
            continue
        if use_c:
            if ndim == 1:
                m = dtw_cc.warping_path(c, seq, **kwargs)
            else:
                m = dtw_cc.warping_path_ndim(c, seq, ndim=ndim, **kwargs)
        else:
            if ndim == 1:
                m = warping_path(c, seq, **kwargs)
            else:
                m = dtw_ndim.warping_path(c, seq, **kwargs)
        for i, j in m:
            assoctab[i].append(seq[j])
    # cp = array.array('d', [0] * t)
    if ndim == 1:
        shape = (t,)
    else:
        shape = (t, ndim)
    cp = np.zeros(shape, dtype=np.double)
    for i, values in enumerate(assoctab):
        if len(values) == 0:
            print('WARNING: zero values in assoctab')
            print(c)
            for seq in s:
                print(seq)
            print(assoctab)
        if ndim == 1:
            cp[i] = sum(values) / len(values)  # barycenter
        else:
            for d in range(ndim):
                cp[i, d] = sum([value[d] for value in values]) / len(values)
    return cp


def _all_optimal_path_flow(matrix, adj_penalty, psi_1b, psi_1e, psi_2b, psi_2e):
    """Count distinct optimal alignments through every match cell.

    Instead of enumerating the (potentially huge) set of equivalent warping
    paths, two dynamic programming passes over the accumulated cost matrix
    count how many distinct optimal alignments enter every cell from the
    relaxed boundary (``fwd``) and how many optimal suffixes leave every cell
    towards an optimal end cell (``back``). The number of optimal alignments
    passing through a cell is ``fwd * back``.

    Counts are Python arbitrary-precision integers, so exponentially many
    equivalent alignments never overflow and the paths themselves are never
    materialized.

    A predecessor edge belongs to an optimal path exactly when its penalty-
    adjusted cost equals the cell's minimum predecessor cost. This uses the
    same strict comparison as the matrix construction, so ties are detected
    with exact floating point equality and no near-tie is merged by a
    tolerance.

    Zero-cost boundary cells introduced by psi-relaxation are collapsed: a
    match cell counts at most one way of entering through the relaxed
    boundary, so skipping different numbers of prefix samples does not
    duplicate the same alignment.

    :return: (flow matrix of Python ints, number of distinct optimal
        alignments as a Python int, optimal end cells)
    """
    r = matrix.shape[0] - 1
    c = matrix.shape[1] - 1
    fwd = [[0] * (c + 1) for _ in range(r + 1)]
    back = [[0] * (c + 1) for _ in range(r + 1)]
    # Minimum penalty-adjusted predecessor cost for every match cell, as
    # used when the accumulated cost matrix was built.
    best_pred = [[None] * (c + 1) for _ in range(r + 1)]

    def boundary_zero(i, j):
        return (i == 0 or j == 0) and matrix[i, j] == 0

    if psi_1e == 0 and psi_2e == 0:
        end_cells = [(r, c)] if np.isfinite(matrix[r, c]) else []
    else:
        candidates = []
        for i in range(max(1, r - psi_1e), r + 1):
            if np.isfinite(matrix[i, c]):
                candidates.append((i, c))
        for j in range(max(1, c - psi_2e), c + 1):
            if np.isfinite(matrix[r, j]):
                candidates.append((r, j))
        # The corner (r, c) is visited by both boundary loops, deduplicate
        # so an optimal alignment ending there is counted only once.
        candidates = list(dict.fromkeys(candidates))
        if candidates:
            best_end = min(matrix[i, j] for i, j in candidates)
            end_cells = [(i, j) for i, j in candidates
                         if matrix[i, j] == best_end]
        else:
            end_cells = []

    for i in range(1, r + 1):
        for j in range(1, c + 1):
            if not np.isfinite(matrix[i, j]):
                continue
            preds = []
            if np.isfinite(matrix[i - 1, j - 1]):
                preds.append((matrix[i - 1, j - 1], i - 1, j - 1))
            if np.isfinite(matrix[i - 1, j]):
                preds.append((matrix[i - 1, j] + adj_penalty, i - 1, j))
            if np.isfinite(matrix[i, j - 1]):
                preds.append((matrix[i, j - 1] + adj_penalty, i, j - 1))
            if not preds:
                continue
            minimum = min(pred_val for pred_val, _, _ in preds)
            best_pred[i][j] = minimum
            count = 0
            starts = False
            for pred_val, pi, pj in preds:
                if pred_val != minimum:
                    continue
                if boundary_zero(pi, pj):
                    starts = True
                elif pi >= 1 and pj >= 1:
                    count += fwd[pi][pj]
            if starts:
                count += 1
            fwd[i][j] = count

    for i, j in end_cells:
        back[i][j] = 1
    for i in range(r, 0, -1):
        for j in range(c, 0, -1):
            if not np.isfinite(matrix[i, j]):
                continue
            # An end cell can also be an intermediate cell of an alignment
            # that ends at another end cell, so keep accumulating successors.
            count = back[i][j]
            if (i < r and j < c and best_pred[i + 1][j + 1] is not None
                    and matrix[i, j] == best_pred[i + 1][j + 1]):
                count += back[i + 1][j + 1]
            if (i < r and best_pred[i + 1][j] is not None
                    and matrix[i, j] + adj_penalty == best_pred[i + 1][j]):
                count += back[i + 1][j]
            if (j < c and best_pred[i][j + 1] is not None
                    and matrix[i, j] + adj_penalty == best_pred[i][j + 1]):
                count += back[i][j + 1]
            back[i][j] = count

    flow = np.empty((r + 1, c + 1), dtype=object)
    n_alignments = 0
    for i in range(r + 1):
        for j in range(c + 1):
            flow[i, j] = fwd[i][j] * back[i][j]
    for i, j in end_cells:
        n_alignments += fwd[i][j]
    return flow, n_alignments, end_cells


def _int_ratio(numerator, denominator):
    """Exact-integer ratio as a float, without overflowing for huge counts."""
    try:
        return numerator / denominator
    except OverflowError:
        shift = max(numerator.bit_length(), denominator.bit_length()) - 900
        if shift > 0:
            return (numerator >> shift) / (denominator >> shift)
        raise


def _trial_support(c, seq, settings, ndim):
    """Support of one trial accumulated over all of its optimal alignments.

    The trial is normalized by its number of distinct optimal alignments, so
    a trial with many tied paths has the same total influence as a trial with
    a single optimal path. Pair counts are arbitrary-precision Python ints.
    """
    t = len(c)
    shape = (t,) if ndim == 1 else (t, ndim)
    value_sum = np.zeros(shape, dtype=np.double)
    weights = np.zeros(t, dtype=np.double)
    pair_counts = [0] * t
    settings.use_c = False
    _, matrix = warping_paths(c, seq, dtw_settings=settings,
                              psi_neg=False, keep_int_repr=True)
    psi_1b, psi_1e, psi_2b, psi_2e = settings.split_psi()
    flow, n_alignments, _ = _all_optimal_path_flow(
        matrix, settings.adj_penalty, psi_1b, psi_1e, psi_2b, psi_2e)
    if n_alignments <= 0:
        return value_sum, weights, pair_counts
    r = matrix.shape[0] - 1
    c_len = matrix.shape[1] - 1
    for i in range(1, r + 1):
        for j in range(1, c_len + 1):
            occurrences = flow[i, j]
            if occurrences <= 0:
                continue
            idx_i, idx_j = i - 1, j - 1
            weight = _int_ratio(occurrences, n_alignments)
            if ndim == 1:
                value_sum[idx_i] += weight * seq[idx_j]
            else:
                value_sum[idx_i] += weight * np.asarray(seq[idx_j], dtype=np.double)
            weights[idx_i] += weight
            pair_counts[idx_i] += occurrences
    return value_sum, weights, pair_counts


def dba_support(s, c=None, mask=None, nb_initial_samples=None, **kwargs):
    """DTW Barycenter Averaging over all optimal warping paths.

    Every trial (series in ``s``) is aligned against the current center
    ``c``. Instead of keeping a single optimal warping path per trial, the
    support of every center position is computed over *all* of its legal
    optimal alignments in polynomial time (the equivalent paths themselves
    are never enumerated).

    Each trial is weighted equally: the per-cell support is divided by the
    number of distinct optimal alignments of that trial, so a trial with 80
    tied paths does not outweigh a trial with a single optimal path. Within a
    single alignment, a center position paired to multiple observation
    positions is counted with its true multiplicity.

    :param s: Container of sequences (the trials/rolls)
    :param c: Current center (template) sequence. If None, the first selected
        series is used (or the best of ``nb_initial_samples`` samples).
    :param mask: Boolean array with the series in s to use. If None, use all.
    :param nb_initial_samples: See :meth:`dba`.
    :param kwargs: Arguments for :class:`DTWSettings` (e.g. ``penalty``,
        ``psi``, ``window``, ``inner_dist``). The ``use_c`` option is not
        supported: aggregating all optimal paths always uses the Python
        implementation.
    :return: A :class:`DBASupport` with the new center, the effective weight
        of every position, the positions without any sample (their value is
        copied from the previous center), and the accumulated pairing counts.
    """
    if np is None:
        raise NumpyException('The method dba_support requires Numpy to be available')
    use_c = kwargs.pop('use_c', False)
    if use_c:
        raise ValueError('dba_support aggregates all optimal warping paths and '
                         'always uses the Python implementation (use_c is not supported).')
    s = SeriesContainer.wrap(s)
    ndim = s.detected_ndim
    if mask is None:
        mask = np.full((len(s),), True, dtype=bool)
    if not mask.any():
        print("Empty mask, returning zero-constant average")
        t = len(s[0])
        shape = (t,) if ndim == 1 else (t, ndim)
        return DBASupport(
            center=np.zeros(shape, dtype=np.double),
            weights=np.zeros(t, dtype=np.double),
            missing=np.arange(t),
            pair_counts=np.zeros(t, dtype=object))
    if c is None:
        if nb_initial_samples is None:
            curi = 0
            while not mask[curi]:
                curi += 1
            c = s[curi]
        else:
            c = get_good_c(s, mask, nb_initial_samples, use_c=False, **kwargs)
    t = len(c)
    shape = (t,) if ndim == 1 else (t, ndim)
    value_sum = np.zeros(shape, dtype=np.double)
    weights = np.zeros(t, dtype=np.double)
    pair_counts = [0] * t
    for idx, seq in enumerate(s):
        if not mask[idx]:
            continue
        settings = DTWSettings.for_dtw(c, seq, **kwargs)
        settings.use_c = False
        if ndim > 1:
            settings.use_ndim = True
        trial_values, trial_weights, trial_pairs = _trial_support(c, seq, settings, ndim)
        value_sum += trial_values
        weights += trial_weights
        for i in range(t):
            pair_counts[i] += trial_pairs[i]
    center = np.array(c, dtype=np.double, copy=True)
    missing = np.flatnonzero(weights <= 0)
    supported = weights > 0
    if ndim == 1:
        center[supported] = value_sum[supported] / weights[supported]
    else:
        center[supported] = value_sum[supported] / weights[supported, None]
    return DBASupport(center=center, weights=weights,
                      missing=missing,
                      pair_counts=np.array(pair_counts, dtype=object))


def dba_loop_support(s, c=None, max_it=10, thr=0.001, mask=None,
                     keep_averages=False, nb_initial_samples=None, **kwargs):
    """Loop :meth:`dba_support` until convergence.

    The single-path :meth:`dba_loop` keeps one arbitrary optimal path per
    trial and therefore biases flat regions towards one side when several
    alignments tie. This loop recomputes the exact all-optimal-paths support
    on every iteration, so changing ``penalty`` or ``psi`` immediately
    produces a center based on the new exact support.

    :param s: Container of sequences
    :param c: Initial averaging sequence (same defaults as :meth:`dba_loop`).
    :param max_it: Maximal number of DBA iterations.
    :param thr: Convergence if the center changes less than this value.
    :param mask: Boolean array with the series in s to use. If None, use all.
    :param keep_averages: Keep the :class:`DBASupport` of every iteration.
    :param nb_initial_samples: See :meth:`dba_loop`.
    :param kwargs: Arguments for :class:`DTWSettings`.
    :return: The final :class:`DBASupport` (or a tuple with all iterations
        when ``keep_averages`` is True).
    """
    if np is None:
        raise NumpyException('The method dba_loop_support requires Numpy to be available')
    use_c = kwargs.pop('use_c', False)
    if use_c:
        raise ValueError('dba_loop_support aggregates all optimal warping paths and '
                         'always uses the Python implementation (use_c is not supported).')
    s = SeriesContainer.wrap(s)
    ndim = s.detected_ndim
    if mask is None:
        mask = np.full((len(s),), True, dtype=bool)
    if c is None:
        if nb_initial_samples is None:
            curi = 0
            while not mask[curi]:
                curi += 1
            c = s[curi]
        else:
            c = get_good_c(s, mask, nb_initial_samples, use_c=False, **kwargs)
    supports = [] if keep_averages else None
    support = None
    for it in range(max_it):
        logger.debug('DBA-support iteration {}'.format(it))
        support = dba_support(s, c, mask=mask, **kwargs)
        if keep_averages:
            supports.append(support)
        if thr is not None and c is not None:
            diff = 0.0
            if ndim == 1:
                for av, cv in zip(support.center, c):
                    diff += abs(av - cv)
            else:
                for av, cv in zip(support.center, c):
                    diff += max(abs(av[d] - cv[d]) for d in range(ndim))
            diff /= len(support.center)
            if diff <= thr:
                logger.debug('DBA-support converged at {} iterations (avg diff={}).'.format(it, diff))
                break
        c = support.center
    if keep_averages:
        return support, supports
    return support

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

from .dtw import warping_path, distance_matrix
from . import dtw_ndim
from . import ed
from . import util
from . import util_numpy
from .util import SeriesContainer
from .exceptions import NumpyException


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


def _time_aware_requested(template=None, samples=None, segments=None, cells=None,
                          coverage=None, requirements=None, constraints=None,
                          time_aware=False):
    return bool(time_aware or template is not None or cells is not None or
                (samples is not None and not isinstance(samples, (int, float))) or
                segments is not None or
                coverage is not None or requirements is not None or
                constraints is not None)


def dba_loop(s, c=None, max_it=10, thr=0.001, mask=None,
             keep_averages=False, use_c=False, nb_initial_samples=None, nb_prob_samples=None,
             template=None, cells=None, samples=None, segments=None,
             coverage=None, requirements=None, constraints=None,
             time_aware=False, return_info=None, **kwargs):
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
    :param template: Enable time-aware DBA with these template cells.  Each cell
        has a half-open time range ``[start, end)``.  See
        :mod:`dtaidistance.dtw_barycenter_time`.
    :param cells: Alias for ``template``.
    :param samples: Corrected original samples with time spans and device ids.
    :param segments: Alias for ``samples``.
    :param coverage: Hard per-device minimum coverage requirements.
    :param requirements: Alias for ``coverage``.
    :param constraints: Alias for ``coverage``.
    :param time_aware: Force the time-aware mode.
    :param return_info: In time-aware mode, return the per-cell report when
        true (the default for that mode) and only the centre when false.
    :param kwargs: Arguments for dtw.distance
    """
    if _time_aware_requested(template=template, cells=cells, samples=samples,
                             segments=segments, coverage=coverage,
                             requirements=requirements, constraints=constraints,
                             time_aware=time_aware):
        from . import dtw_barycenter_time
        if template is None and cells is None:
            raise ValueError("Time-aware DBA requires a template with time ranges")
        return dtw_barycenter_time.dba_loop_time_aware(
            s, c=c, max_it=max_it, thr=thr, mask=mask,
            template=template if template is not None else cells,
            samples=samples if samples is not None else segments,
            requirements=(requirements if requirements is not None else
                          (coverage if coverage is not None else constraints)),
            keep_averages=keep_averages, use_c=use_c,
            nb_initial_samples=nb_initial_samples, nb_prob_samples=nb_prob_samples,
            return_info=True if return_info is None else return_info, **kwargs)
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


def dba(s, c, mask=None, samples=None, use_c=False, nb_initial_samples=None,
        template=None, cells=None, segments=None, coverage=None,
        requirements=None, constraints=None, time_aware=False,
        return_info=None, max_it=1, thr=None, **kwargs):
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
    :param samples: In ordinary DBA mode, probabilistically sample the best path.
        In time-aware mode (when ``template`` is given), this is an alias for the
        corrected original samples; use ``nb_prob_samples`` for the sampling
        option there.
    :param nb_initial_samples: If c is None, and this argument is not None, select
        nb_initial_samples samples and select the series closest to all other samples
        as c.
    :param use_c: Use a fast C implementation instead of a Python version.
    :param template: Enable time-aware DBA for these template cells.  By default
        one round is performed, matching :func:`dba`.
    :param cells: Alias for ``template``.
    :param segments: Alias for ``samples`` in time-aware mode.
    :param coverage: Hard per-device minimum coverage requirements.
    :param requirements: Alias for ``coverage``.
    :param constraints: Alias for ``coverage``.
    :param time_aware: Force the time-aware mode.
    :param return_info: In time-aware mode, return the per-cell report when true.
    :param max_it: Number of time-aware rounds (default 1).
    :param thr: Convergence threshold for time-aware rounds (default None).
    :param kwargs: Arguments for dtw.distance
    :return: Bary-center of length len(c).
    """
    if _time_aware_requested(template=template, cells=cells, samples=samples,
                             segments=segments, coverage=coverage,
                             requirements=requirements, constraints=constraints,
                             time_aware=time_aware):
        from . import dtw_barycenter_time
        if template is None and cells is None:
            raise ValueError("Time-aware DBA requires a template with time ranges")
        return dtw_barycenter_time.dba_loop_time_aware(
            s, c=c, max_it=max_it, thr=thr, mask=mask,
            template=template if template is not None else cells,
            samples=samples if samples is not None else segments,
            requirements=(requirements if requirements is not None else
                          (coverage if coverage is not None else constraints)),
            use_c=use_c, nb_initial_samples=nb_initial_samples,
            nb_prob_samples=None, return_info=return_info, **kwargs)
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

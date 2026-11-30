import os
import sys
import time
import pytest
import logging
import random
from pathlib import Path

from dtaidistance import dtw_barycenter, util_numpy, dtw
import dtaidistance.dtw_visualisation as dtwvis
from dtaidistance.exceptions import MatplotlibException, PyClusteringException
from dtaidistance.clustering.kmeans import KMeans
from dtaidistance.dtw_barycenter import dba_loop, dba, dba_support, dba_loop_support, DTWSettings
from dtaidistance.preprocessing import differencing


logger = logging.getLogger("be.kuleuven.dtai.distance")
directory = None
numpyonly = pytest.mark.skipif("util_numpy.test_without_numpy()")
scipyonly = pytest.mark.skipif("util_numpy.test_without_scipy()")


@pytest.mark.skip
@numpyonly
def test_pair():

    with util_numpy.test_uses_numpy() as np:
        s = np.array([
            [0.5, 1, 2, 3, 2.0, 2.1, 1.0, 0, 0, 0],
            [0.4, 0, 1, 1.5, 1.9, 2.0, 0.9, 1, 0, 0]
        ])

        t = s.shape[1]
        # c = np.array([0.0, 0.5, 1.5, 2.5, 2, 2, 1, 0.5, 0, 0])
        # c = np.zeros((s.shape[1],))
        c = s[0, :]
        max_it = 1
        avgs = [c]

        tic = time.perf_counter()
        avg, avgs = dtw_barycenter.dba_loop(s, c, max_it=max_it, thr=0.0001, keep_averages=True,
                                            use_c=False)
        toc = time.perf_counter()
        print(f'DBA_loop: {toc - tic:0.4f} sec')
        print(avg)

        # tic = time.perf_counter()
        # for it in range(max_it):
        #     avg = dtw_barycenter.dba(s, c, use_c=True)
        #     avgs.append(avg)
        #     c = avg
        # toc = time.perf_counter()
        # print(f'DBA: {toc - tic:0.4f} sec')

        if directory and not dtwvis.test_without_visualization():
            try:
                import matplotlib.pyplot as plt
            except ImportError:
                raise MatplotlibException("No matplotlib available")
            fig, ax = plt.subplots(nrows=max_it, ncols=1)
            fn = directory / "test_pair_barycenter.png"
            for it in range(len(avgs)):
                dtwvis.plot_average(s[0, :], s[1, :], avgs[it], None, None, ax=ax[it])
                ax[it].set_title(f'Iteration {it}')
            fig.savefig(str(fn))
            plt.close()


@numpyonly
def test_trace():
    with util_numpy.test_uses_numpy() as np:
        rsrc_fn = os.path.join(os.path.abspath(os.path.dirname(__file__)), 'rsrc', 'Trace_TRAIN.txt')
        data = np.loadtxt(rsrc_fn)
        labels = data[:, 0]
        # series = data[:, 1:]
        series = data[labels == 1, 1:][:2, :].copy()
        # c = series[0, :]
        print(type(series))
        print(series.shape)

        tic = time.perf_counter()
        avg = dtw_barycenter.dba_loop(series, c=None, max_it=100, thr=0.000001,
                                      nb_initial_samples=4, use_c=True)
        toc = time.perf_counter()
        print(f'DBA: {toc - tic:0.4f} sec')

        if directory and not dtwvis.test_without_visualization():
            try:
                import matplotlib.pyplot as plt
            except ImportError:
                raise MatplotlibException("No matplotlib available")
            fig, ax = plt.subplots(nrows=1, ncols=2, figsize=(10, 4))
            fn = directory / "test_trace_barycenter.png"

            for serie in series:
                ax[0].plot(serie, alpha=0.5)
            ax[1].plot(avg)

            fig.savefig(str(fn))
            plt.close()


@numpyonly
def test_trace_mask():
    with util_numpy.test_uses_numpy() as np:
        rsrc_fn = os.path.join(os.path.abspath(os.path.dirname(__file__)), 'rsrc', 'Trace_TRAIN.txt')
        data = np.loadtxt(rsrc_fn)
        labels = data[:, 0]
        series = data[:, 1:]
        mask = np.full((len(labels),), False, dtype=bool)
        mask[:] = (labels == 1)
        # c = series[0, :]
        print(type(series))
        print(series.shape)

        tic = time.perf_counter()
        avg = dtw_barycenter.dba_loop(series, c=None, max_it=100, thr=0.000001, mask=mask, use_c=True)
        toc = time.perf_counter()
        print(f'DBA: {toc - tic:0.4f} sec')

        if directory and not dtwvis.test_without_visualization():
            try:
                import matplotlib.pyplot as plt
            except ImportError:
                raise MatplotlibException("No matplotlib available")
            fig, ax = plt.subplots(nrows=1, ncols=2, figsize=(10, 4))
            fn = directory / "test_trace_barycenter.png"

            for idx, serie in enumerate(series):
                if mask[idx]:
                    ax[0].plot(serie, alpha=0.5)
            ax[1].plot(avg)

            fig.savefig(str(fn))
            plt.close()


@numpyonly
def test_trace_kmeans():
    with util_numpy.test_uses_numpy() as np:
        k = 4
        max_it = 10
        max_dba_it = 20
        rsrc_fn = os.path.join(os.path.abspath(os.path.dirname(__file__)), 'rsrc', 'Trace_TRAIN.txt')
        data = np.loadtxt(rsrc_fn)
        labels = data[:, 0]
        series = data[:, 1:]
        mask = np.full((len(labels),), False, dtype=bool)
        mask[:] = (labels == 1)
        # c = series[0, :]
        print(type(series))
        print(series.shape)
        window = int(series.shape[1] * 0.5)

        # Z-normalize sequences
        series = (series - series.mean(axis=1)[:, None]) / series.std(axis=1)[:, None]

        # Align start and/or end values
        # avg_start = series[:, :20].mean(axis=1)
        # avg_end = series[:, 20:].mean(axis=1)
        # series = (series - avg_start[:, None])

        # Perform k-means
        tic = time.perf_counter()
        model = KMeans(k=k, max_it=max_it, max_dba_it=max_dba_it, drop_stddev=1,
                       nb_prob_samples=0,
                       dists_options={"window": window, "use_c": True},
                       initialize_with_kmedoids=False,
                       initialize_with_kmeanspp=True)
        try:
            cluster_idx, performed_it = model.fit(series, use_parallel=False)
        except PyClusteringException:
            return
        toc = time.perf_counter()
        print(f'DBA ({performed_it} iterations: {toc - tic:0.4f} sec')

        if directory and not dtwvis.test_without_visualization():
            try:
                import matplotlib.pyplot as plt
            except ImportError:
                raise MatplotlibException("No matplotlib available")
            fig, ax = plt.subplots(nrows=k, ncols=2, figsize=(10, 4),
                                   sharex='all', sharey='all')
            fn = directory / "test_trace_barycenter.png"

            all_idx = set()
            for ki in range(k):
                ax[ki, 0].plot(model.means[ki])
                for idx in cluster_idx[ki]:
                    ax[ki, 1].plot(series[idx], alpha=0.3)
                    if idx in all_idx:
                        raise Exception(f'Series in multiple clusters: {idx}')
                    all_idx.add(idx)
            assert(len(all_idx) == len(series))
            fig.savefig(str(fn))
            plt.close()

            fig, ax = plt.subplots(nrows=k, ncols=1, figsize=(5, 4),
                                   sharex='all', sharey='all')
            fn = directory / "test_trace_barycenter_solution.png"
            for i in range(len(labels)):
                ax[int(labels[i]) - 1].plot(series[i], alpha=0.3)
            fig.savefig(str(fn))
            plt.close()


@numpyonly
@scipyonly
def test_trace_kmeans_differencing():
    with util_numpy.test_uses_numpy() as np, util_numpy.test_uses_scipy() as scipy:
        k = 4
        max_it = 10
        max_dba_it = 20
        nb_prob_samples = 0
        use_c = True
        rsrc_fn = os.path.join(os.path.abspath(os.path.dirname(__file__)), 'rsrc', 'Trace_TRAIN.txt')
        data = np.loadtxt(rsrc_fn)
        labels = data[:, 0]
        series = data[:, 1:]
        mask = np.full((len(labels),), False, dtype=bool)
        mask[:] = (labels == 1)
        # c = series[0, :]
        print(type(series))
        print(series.shape)
        window = int(series.shape[1] * 0.5)

        # Differencing
        # The baseline differences are not relevant thus we cluster based
        # on the result of differencing.
        # Also the high-freq noise dominates the local differences, thus
        # we apply a low-pass filter first.
        series_orig = series.copy()
        # signal = scipy.import_signal()
        # series = np.diff(series, n=1, axis=1)
        # fs = 100  # sample rate, Hz
        # cutoff = 10  # cut off frequency, Hz
        # nyq = 0.5 * fs  # Nyquist frequency
        # b, a = signal.butter(2, cutoff / nyq, btype='low', analog=False, output='ba')
        # series = signal.filtfilt(b, a, series, axis=1)
        series = differencing(series, smooth=0.1)

        # Perform k-means
        tic = time.perf_counter()
        model = KMeans(k=k, max_it=max_it, max_dba_it=max_dba_it, drop_stddev=1,
                       nb_prob_samples=nb_prob_samples,
                       dists_options={"window": window, "use_c": use_c},
                       initialize_with_kmedoids=False,
                       initialize_with_kmeanspp=True)
        try:
            cluster_idx, performed_it = model.fit(series, use_parallel=False)
        except PyClusteringException:
            return
        toc = time.perf_counter()
        print(f'DBA ({performed_it} iterations: {toc - tic:0.4f} sec')

        if directory and not dtwvis.test_without_visualization():
            try:
                import matplotlib.pyplot as plt
            except ImportError:
                raise MatplotlibException("No matplotlib available")
            fig, ax = plt.subplots(nrows=k, ncols=3, figsize=(10, 4),
                                   sharex='all', sharey='all')
            fn = directory / "test_trace_barycenter.png"

            all_idx = set()
            mask = np.full((k, len(series_orig)), False, dtype=bool)
            for ki in range(k):
                ax[ki, 0].plot(model.means[ki])
                for idx in cluster_idx[ki]:
                    ax[ki, 2].plot(series_orig[idx], alpha=0.3)
                    mask[ki, idx] = True
                    if idx in all_idx:
                        raise Exception(f'Series in multiple clusters: {idx}')
                    all_idx.add(idx)

            series_orig = (series_orig - series_orig.mean(axis=1)[:, None]) / series_orig.std(axis=1)[:, None]
            for ki, mean in enumerate(model.means):
                # dba = dba_loop(series_orig, c=None, mask=mask[ki, :],
                #                max_it=max_it, thr=None, use_c=use_c,
                #                nb_prob_samples=nb_prob_samples)
                print(mean.shape)
                dba = np.r_[0, mean].cumsum()
                ax[ki, 1].plot(dba)
            assert(len(all_idx) == len(series))
            ax[0, 0].set_title("DBA Differencing + LP")
            ax[0, 1].set_title("DBA Original series")
            ax[0, 2].set_title("Clustered series")
            fig.savefig(str(fn))
            plt.close()

            fig, ax = plt.subplots(nrows=k, ncols=1, figsize=(5, 4),
                                   sharex='all', sharey='all')
            fn = directory / "test_trace_barycenter_solution.png"
            for i in range(len(labels)):
                ax[int(labels[i]) - 1].plot(series_orig[i], alpha=0.3)
            fig.savefig(str(fn))
            plt.close()


@numpyonly
def test_nparray_kmeans():
    with util_numpy.test_uses_numpy() as np:
        k = 4
        max_it = 10
        max_dba_it = 20

        series = np.array(
            [[0., 0, 1, 2, 1, 0, 1, 0, 0],
             [0., 1, 2, 0, 0, 0, 0, 0, 0],
             [1., 2, 0, 0, 0, 0, 0, 1, 1],
             [0., 0, 1, 2, 1, 0, 1, 0, 0],
             [0., 1, 2, 0, 0, 0, 0, 0, 0],
             [1., 2, 0, 0, 0, 0, 0, 1, 1]]
        )
        print(type(series))
        print(series.shape)
        window = int(series.shape[1] * 1.0)

        # Perform k-means
        tic = time.perf_counter()
        model = KMeans(k=k, max_it=max_it, max_dba_it=max_dba_it,
                       dists_options={"window": window, "use_c": True},
                       initialize_with_kmedoids=False,
                       initialize_with_kmeanspp=True)
        cluster_idx, performed_it = model.fit(series, use_parallel=False)
        toc = time.perf_counter()
        print(f'DBA ({performed_it} iterations: {toc - tic:0.4f} sec')

        if directory and not dtwvis.test_without_visualization():
            try:
                import matplotlib.pyplot as plt
            except ImportError:
                raise MatplotlibException("No matplotlib available")
            fig, ax = plt.subplots(nrows=k, ncols=2, figsize=(10, 4),
                                   sharex='all', sharey='all')
            fn = directory / "test_nparray_barycenter.png"

            all_idx = set()
            for ki in range(k):
                ax[ki, 0].plot(model.means[ki])
                for idx in cluster_idx[ki]:
                    ax[ki, 1].plot(series[idx], alpha=0.3)
                    if idx in all_idx:
                        raise Exception(f'Series in multiple clusters: {idx}')
                    all_idx.add(idx)
            assert(len(all_idx) == len(series))
            fig.savefig(str(fn))
            plt.close()


@numpyonly
def test_barycenter():
    with util_numpy.test_uses_numpy() as np:
        series = np.array(
            [[0., 1, 1, 1],
             [0., 2, 0, 0],
             [1., 0, 0, 0],
             [0., 1, 1, 1],
             [0., 2, 0, 0],
             [1., 0, 0, 0]])
        exp_result = np.array([0.33333333, 1.33333333, 0.25, 0.33333333])
        for use_c in [False, True]:
            result = dba_loop(series, use_c=use_c)
            print(result)
            np.testing.assert_array_almost_equal(result, exp_result)


@numpyonly
def test_ndim_barycenter_single():
    with util_numpy.test_uses_numpy() as np:
        series = np.array(
            [[[0., 0], [1, 2], [1, 0], [1, 0]],
             [[0., 1], [2, 0], [0, 0], [0, 0]],
             [[1., 2], [0, 0], [0, 0], [0, 1]],
             [[0., 0], [1, 2], [1, 0], [1, 0]],
             [[0., 1], [2, 0], [0, 0], [0, 0]],
             [[1., 2], [0, 0], [0, 0], [0, 1]]])
        c = np.array([[0., 0], [1, 2], [1, 0], [1, 0]])
        exp_result = np.array([[0.33333333, 1.],
                               [0.66666667, 1.66666667],
                               [0.6, 0.],
                               [0.33333333, 0.33333333]])
        for use_c in [False, True]:
            result = dba(series, c, use_c=use_c)
            np.testing.assert_array_almost_equal(result, exp_result)

@numpyonly
def test_ndim_barycenter():
    with util_numpy.test_uses_numpy() as np:
        series = np.array(
            [[[0., 0], [1, 2], [1, 0], [1, 0]],
             [[0., 1], [2, 0], [0, 0], [0, 0]],
             [[1., 2], [0, 0], [0, 0], [0, 1]],
             [[0., 0], [1, 2], [1, 0], [1, 0]],
             [[0., 1], [2, 0], [0, 0], [0, 0]],
             [[1., 2], [0, 0], [0, 0], [0, 1]]])
        exp_result = np.array([[0.33333333, 1.],
                               [0.66666667, 1.66666667],
                               [1., 0.],
                               [0.2, 0.2]])
        for use_c in [False, True]:
            result = dba_loop(series, use_c=use_c)
            np.testing.assert_array_almost_equal(result, exp_result)


@numpyonly
def test_ndim_barycenter2():
    with util_numpy.test_uses_numpy() as np:
        series = [np.array([[0., 0], [1, 2], [1, 0], [1, 0]]),
                  np.array([[0., 1], [2, 0], [0, 0], [0, 0]]),
                  np.array([[1., 2], [0, 0], [0, 0], [0, 1]]),
                  np.array([[0., 0], [1, 2], [1, 0], [1, 0]]),
                  np.array([[0., 1], [2, 0], [0, 0], [0, 0]]),
                  np.array([[1., 2], [0, 0], [0, 0], [0, 1]])]
        exp_result = np.array([[0.33333333, 1.],
                               [0.66666667, 1.66666667],
                               [1., 0.],
                               [0.2, 0.2]])
        for use_c in [False, True]:
            result = dba_loop(series, use_c=use_c)
            np.testing.assert_array_almost_equal(result, exp_result)


@numpyonly
@pytest.mark.parametrize("use_c,use_parallel,kmeanspp",
                         [(False,False,False), (True,False,False), (False,True,False), (True,True,False),
                          (False,False,True)])
def test_ndim_kmeans(use_c, use_parallel, kmeanspp):
    with util_numpy.test_uses_numpy() as np:
        random.seed(3980)
        np.random.seed(3980)
        k = 2
        max_it = 10
        max_dba_it = 20
        series = np.array(
            [[[0., 0], [1, 2], [1, 0], [1, 0]],
             [[0., 1], [2, 0], [0, 0], [0, 0]],
             [[1., 2], [0, 0], [0, 0], [0, 1]],
             [[0., 0], [1, 2], [1, 0], [1, 0]],
             [[0., 1], [2, 0], [0, 0], [0, 0]],
             [[1., 2], [0, 0], [0, 0], [0, 1]]])
        window = None
        # Perform k-means
        tic = time.perf_counter()
        model = KMeans(k=k, max_it=max_it, max_dba_it=max_dba_it, drop_stddev=2,
                       dists_options={"window": window, "use_c": use_c},
                       initialize_with_kmedoids=False,
                       initialize_with_kmeanspp=kmeanspp)
        cluster_idx, performed_it = model.fit(series, use_parallel=use_parallel)
        toc = time.perf_counter()
        # print(f'DBA ({performed_it} iterations: {toc - tic:0.4f} sec')
        # for ki in range(k):
        #     print(f'Cluster {ki+1}: {model.cluster_idx[ki]}')
        #     print(model.means[ki])
        if kmeanspp is False:
            assert set(model.cluster_idx[0]) == {1, 2, 4, 5}, f'{model.cluster_idx[0]} != {{1, 2, 4, 5}}'
            assert set(model.cluster_idx[1]) == {0, 3}, f'{model.cluster_idx[1]} != {{0, 3}}'
        else:
            assert set(model.cluster_idx[0]) == {0, 1, 3, 4}, f'{model.cluster_idx[0]} != {{0, 1, 3, 4}}'
            assert set(model.cluster_idx[1]) == {2, 5}, f'{model.cluster_idx[1]} != {{2, 5}}'


@numpyonly
def test_ndim_kmeans2():
    with util_numpy.test_uses_numpy() as np:
        random.seed(3980)
        np.random.seed(3980)
        k = 2
        max_it = 10
        max_dba_it = 20
        series = [np.array([[0., 0], [1, 2], [1, 0], [1, 0]]),
                  np.array([[0., 1], [2, 0], [0, 0], [0, 0]]),
                  np.array([[1., 2], [0, 0], [0, 0], [0, 1]]),
                  np.array([[0., 0], [1, 2], [1, 0], [1, 0]]),
                  np.array([[0., 1], [2, 0], [0, 0], [0, 0]]),
                  np.array([[1., 2], [0, 0], [0, 0], [0, 1]])]
        window = None
        # Perform k-means
        tic = time.perf_counter()
        model = KMeans(k=k, max_it=max_it, max_dba_it=max_dba_it, drop_stddev=2,
                       dists_options={"window": window, "use_c": False},
                       initialize_with_kmedoids=False,
                       initialize_with_kmeanspp=False)
        cluster_idx, performed_it = model.fit(series, use_parallel=False)
        toc = time.perf_counter()
        # print(f'DBA ({performed_it} iterations: {toc - tic:0.4f} sec')
        assert set(model.cluster_idx[0]) == {1, 2, 4, 5}, f'{model.cluster_idx[0]} != {{1, 2, 4, 5}}'
        assert set(model.cluster_idx[1]) == {0, 3}, f'{model.cluster_idx[1]} != {{0, 3}}'


def _brute_force_trial_support(c, seq, **kwargs):
    """Reference implementation: enumerate every distinct optimal alignment.

    Returns per template position the (value sum, effective weight, raw
    pairing count) where the weight of a cell is the fraction of optimal
    alignments that pass through it. This is the exact semantics the
    polynomial-time dba_support is checked against.
    """
    import numpy as np
    settings = DTWSettings.for_dtw(c, seq, **kwargs)
    settings.use_c = False
    _, matrix = dtw.warping_paths(c, seq, dtw_settings=settings,
                                  psi_neg=False, keep_int_repr=True)
    psi_1b, psi_1e, psi_2b, psi_2e = settings.split_psi()
    r, c_len = len(c), len(seq)
    idist, _, _ = settings.inner_dist_fns()
    local = np.full((r + 1, c_len + 1), np.inf)
    for i in range(1, r + 1):
        for j in range(1, c_len + 1):
            local[i, j] = idist(c[i - 1], seq[j - 1])
    if psi_1e == 0 and psi_2e == 0:
        end_cells = [(r, c_len)]
    else:
        candidates = []
        for i in range(max(1, r - psi_1e), r + 1):
            if np.isfinite(matrix[i, c_len]):
                candidates.append((i, c_len))
        for j in range(max(1, c_len - psi_2e), c_len + 1):
            if np.isfinite(matrix[r, j]):
                candidates.append((r, j))
        candidates = list(dict.fromkeys(candidates))
        best = min(matrix[i, j] for i, j in candidates)
        end_cells = [(i, j) for i, j in candidates if matrix[i, j] == best]
    begin = {(0, 0)}
    for i in range(1, psi_1b + 1):
        if matrix[i, 0] == 0:
            begin.add((i, 0))
    for j in range(1, psi_2b + 1):
        if matrix[0, j] == 0:
            begin.add((0, j))
    alignments = set()

    def rec(i, j, cells):
        current = cells + [(i - 1, j - 1)]
        cost = local[i, j]
        predecessors = ((i - 1, j - 1, matrix[i - 1, j - 1]),
                        (i - 1, j, matrix[i - 1, j] + settings.adj_penalty),
                        (i, j - 1, matrix[i, j - 1] + settings.adj_penalty))
        for pi, pj, pred_cost in predecessors:
            if not np.isfinite(pred_cost) or matrix[i, j] - cost != pred_cost:
                continue
            if (pi, pj) in begin:
                alignments.add(tuple(current))
            elif pi != 0 and pj != 0:
                rec(pi, pj, current)

    for end in end_cells:
        rec(end[0], end[1], [])
    n_alignments = len(alignments)
    t = len(c)
    value_sum = np.zeros(t, dtype=np.double)
    weights = np.zeros(t, dtype=np.double)
    pair_counts = [0] * t
    for alignment in alignments:
        for i, j in alignment:
            value_sum[i] += seq[j] / n_alignments
            weights[i] += 1.0 / n_alignments
            pair_counts[i] += 1
    return value_sum, weights, pair_counts, n_alignments


@numpyonly
@pytest.mark.parametrize("seed", [0, 1, 7, 42])
def test_dba_support_bruteforce(seed):
    with util_numpy.test_uses_numpy() as np:
        rng = np.random.default_rng(seed)
        for _ in range(60):
            t = int(rng.integers(2, 6))
            n = int(rng.integers(2, 6))
            c = rng.integers(0, 4, size=t).astype(float)
            k = int(rng.integers(2, 5))
            rolls = [rng.integers(0, 4, size=n).astype(float) for _ in range(k)]
            penalty = rng.choice([0.0, 0.0, 0.5, 1.0])
            psi = tuple(int(x) for x in rng.integers(0, 3, size=4))
            kwargs = dict(penalty=penalty if penalty > 0 else None, psi=psi)
            result = dba_support(rolls, c=c.copy(), **kwargs)
            exp_values = np.zeros(t)
            exp_weights = np.zeros(t)
            exp_pairs = [0] * t
            for seq in rolls:
                values, weights, pairs, _ = _brute_force_trial_support(c, seq, **kwargs)
                exp_values += values
                exp_weights += weights
                for i in range(t):
                    exp_pairs[i] += pairs[i]
            np.testing.assert_allclose(result.weights, exp_weights, atol=1e-9)
            assert list(result.pair_counts) == exp_pairs
            supported = exp_weights > 0
            expected_center = c.copy()
            expected_center[supported] = exp_values[supported] / exp_weights[supported]
            np.testing.assert_allclose(result.center, expected_center, atol=1e-9)
            assert set(result.missing.tolist()) == set(np.flatnonzero(~supported).tolist())


@numpyonly
def test_dba_support_tied_paths_equal_weight():
    with util_numpy.test_uses_numpy() as np:
        # psi lets the first observation match either of two equal template
        # positions, producing multiple tied optimal alignments.
        c = np.array([1.0, 1.0, 5.0])
        roll_tied = np.array([1.0, 5.0])
        result = dba_support([roll_tied], c=c.copy(), psi=1)
        # The tied first position is split evenly, the trial never outweighs
        # a single-path trial (every per-cell weight is at most 1).
        np.testing.assert_allclose(result.weights, [0.5, 1.0, 1.0])
        assert np.all(result.weights <= 1.0 + 1e-12)
        # Support is additive across trials.
        roll_other = np.array([9.0, 5.0])
        combined = dba_support([roll_tied, roll_other], c=c.copy(), psi=1)
        other = dba_support([roll_other], c=c.copy(), psi=1)
        np.testing.assert_allclose(combined.weights, result.weights + other.weights)


@numpyonly
def test_dba_support_multiplicity():
    with util_numpy.test_uses_numpy() as np:
        # One template position pairs with three observation positions in
        # the single optimal alignment and is counted with that multiplicity.
        result = dba_support([np.array([1.0, 1.0, 1.0, 5.0])],
                             c=np.array([1.0, 5.0]))
        assert list(result.pair_counts) == [3, 1]


@numpyonly
def test_dba_support_psi_missing_keeps_old_value():
    with util_numpy.test_uses_numpy() as np:
        # Head template position is skipped by every optimal alignment.
        head = dba_support([np.array([1.0, 2.0])],
                           c=np.array([9.0, 1.0, 2.0]), psi=1)
        assert 0 in head.missing.tolist()
        assert head.center[0] == 9.0
        np.testing.assert_allclose(head.center[1:], [1.0, 2.0])
        # Tail template position is never reached by any optimal alignment.
        tail = dba_support([np.array([1.0, 2.0])],
                           c=np.array([1.0, 2.0, 99.0]), psi=(0, 1, 0, 0))
        assert 2 in tail.missing.tolist()
        assert tail.center[2] == 99.0
        # A head covered by only one roll is updated from that real support
        # and is not diluted by the other roll that skips it.
        c = np.array([7.0, 1.0, 2.0])
        partial = dba_support(
            [np.array([1.0, 2.0]), np.array([7.0, 1.0, 2.0])],
            c=c.copy(), psi=1)
        np.testing.assert_allclose(partial.weights, [1.0, 2.0, 2.0])
        assert partial.center[0] == 7.0 and partial.missing.size == 0


@numpyonly
def test_dba_support_penalty_breaks_ties():
    with util_numpy.test_uses_numpy() as np:
        c = np.array([1.0, 1.0, 5.0])
        roll = np.array([1.0, 5.0])
        without_penalty = dba_support([roll], c=c.copy(), psi=1)
        with_penalty = dba_support([roll], c=c.copy(), psi=1, penalty=10.0)
        assert not np.allclose(without_penalty.weights, with_penalty.weights)
        np.testing.assert_allclose(with_penalty.weights, [0.0, 1.0, 1.0])


@numpyonly
def test_dba_support_matches_single_path_without_ties():
    with util_numpy.test_uses_numpy() as np:
        rng = np.random.default_rng(7)
        for _ in range(50):
            t = int(rng.integers(3, 7))
            k = int(rng.integers(2, 5))
            c = rng.normal(size=t)
            rolls = [c + rng.normal(scale=0.01, size=t) for _ in range(k)]
            single = dba(rolls, c.copy(), use_c=False)
            aggregated = dba_support(rolls, c=c.copy())
            np.testing.assert_allclose(single, aggregated.center, atol=1e-8)


@numpyonly
def test_dba_support_does_not_enumerate_or_overflow():
    with util_numpy.test_uses_numpy() as np:
        # Identical series give exponentially many equivalent alignments.
        size = 120
        result = dba_support([np.ones(size)], c=np.ones(size))
        # Arbitrary-precision pairing counts never overflow.
        assert isinstance(result.pair_counts[0], int)
        assert result.pair_counts[0] > 2 ** 63
        # Every cell is on some optimal path, none are missing.
        assert result.missing.size == 0
        np.testing.assert_allclose(result.weights, result.weights[0])


@numpyonly
def test_dba_support_ndim():
    with util_numpy.test_uses_numpy() as np:
        c = np.array([[0.0, 0.0], [1.0, 1.0], [5.0, 5.0]])
        rolls = [np.array([[0.0, 0.0], [5.0, 5.0]]),
                 np.array([[2.0, 2.0], [5.0, 5.0]])]
        result = dba_support(rolls, c=c.copy())
        assert result.center.shape == (3, 2)
        # Every monotone path visits each template row, so two single-path
        # trials give a weight of 2 at every position.
        np.testing.assert_allclose(result.weights, [2.0, 2.0, 2.0])


@numpyonly
def test_dba_loop_support_converges():
    with util_numpy.test_uses_numpy() as np:
        series = np.array([[0., 1, 1, 1], [0., 2, 0, 0], [1., 0, 0, 0],
                           [0., 1, 1, 1], [0., 2, 0, 0], [1., 0, 0, 0]])
        final, history = dba_loop_support(
            series, c=series[0].copy(), max_it=20, thr=1e-6, keep_averages=True)
        assert len(history) <= 20
        assert hasattr(final, "weights") and hasattr(final, "pair_counts")
        single = dba_loop_support(series, c=series[0].copy(), max_it=5, thr=1e-6)
        assert hasattr(single, "center")


@numpyonly
def test_dba_support_rejects_c_and_mask():
    with util_numpy.test_uses_numpy() as np:
        series = np.array([[0., 1, 1, 1], [0., 2, 0, 0]])
        with pytest.raises(ValueError):
            dba_support(series, c=series[0].copy(), use_c=True)
        mask = np.array([True, False])
        masked = dba_support(series, c=series[0].copy(), mask=mask)
        full_first = dba_support([series[0]], c=series[0].copy())
        np.testing.assert_allclose(masked.center, full_first.center)


@numpyonly
def test_dba_support_euclidean_inner_distance():
    with util_numpy.test_uses_numpy() as np:
        rng = np.random.default_rng(3)
        for _ in range(40):
            t = int(rng.integers(2, 6))
            n = int(rng.integers(2, 6))
            c = rng.integers(0, 4, size=t).astype(float)
            rolls = [rng.integers(0, 4, size=n).astype(float) for _ in range(3)]
            kwargs = dict(inner_dist="euclidean",
                          psi=tuple(int(x) for x in rng.integers(0, 3, size=4)))
            result = dba_support(rolls, c=c.copy(), **kwargs)
            expected = sum(_brute_force_trial_support(c, seq, **kwargs)[1]
                           for seq in rolls)
            np.testing.assert_allclose(result.weights, expected, atol=1e-9)


if __name__ == "__main__":
    logger.setLevel(logging.DEBUG)
    logger.addHandler(logging.StreamHandler(sys.stdout))
    directory = Path(os.environ.get('TESTDIR', Path(__file__).parent))
    print("Saving files to {}".format(directory))
    # test_pair()
    # test_trace()
    # test_trace_mask()
    # test_trace_kmeans()
    # test_trace_kmeans_differencing()
    # test_nparray_kmeans()
    # test_barycenter()
    test_ndim_barycenter_single()
    # test_ndim_barycenter()
    # test_ndim_barycenter2()
    # test_ndim_kmeans(use_c=False, use_parallel=False, kmeanspp=True)
    # test_ndim_kmeans2()

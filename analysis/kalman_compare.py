"""Independent Kalman cross-checks for the three streams.

* pykalman 0.11.2 reproduces the legacy ``masked`` and the naive ``stuffed``
  smoothers (whole-row skip whenever one channel is unavailable).
* A hand-written standard Kalman filter/RTS smoother supports partial rows
  (use whichever channels are present) and, when given only complete rows,
  must match pykalman to machine precision.
* The equality-conditioned Gaussian posterior inside :mod:`engine` is then
  checked against these Kalman posteriors.
"""
from __future__ import annotations

import numpy as np
from pykalman import KalmanFilter

import engine


def obs_arrays(model: engine.Model, packets, stream: str):
    """Build (values, mask) following each stream's convention."""
    T = model.T
    vals = np.zeros((T, 2))
    mask = np.zeros((T, 2), dtype=bool)
    for t, pkt in enumerate(packets):
        flags = [ch["flag"] for ch in pkt["channels"]]
        row_bad = any(f != "exact" for f in flags)
        for j, ch in enumerate(pkt["channels"]):
            flag = ch["flag"]
            if flag == "exact":
                vals[t, j] = ch["v"]
            elif flag == "missing":
                mask[t, j] = True
                vals[t, j] = 0.0
            else:
                ep = engine.endpoint_value(model, t, flag)
                if stream == "stuffed":
                    vals[t, j] = ep
                    mask[t, j] = False
                else:  # masked / censored legacy representation both skip rows
                    vals[t, j] = ep
                    mask[t, j] = True
        if stream == "masked" and row_bad:
            mask[t, :] = True
    return vals, mask


def run_pykalman(model: engine.Model, packets, stream: str):
    vals, mask = obs_arrays(model, packets, stream)
    Z = np.ma.array(vals, mask=mask)
    kf = KalmanFilter(
        transition_matrices=np.array([[1.0]]),
        transition_offsets=np.array([model.drift]),
        transition_covariance=np.array([[model.q]]),
        observation_matrices=np.array([[1.0], [1.0]]),
        observation_offsets=np.zeros(2),
        observation_covariance=model.R,
        initial_state_mean=np.array([model.mu0]),
        initial_state_covariance=np.array([[model.v0]]),
    )
    sm, sc = kf.smooth(Z)
    fm, fc = kf.filter(Z)
    return {
        "smooth_mean": sm[:, 0],
        "smooth_var": sc[:, 0, 0],
        "filter_mean": fm[:, 0],
        "filter_var": fc[:, 0, 0],
    }


def run_partial_kalman(model: engine.Model, packets):
    """Hand-written KF/RTS that uses available exact channels independently.

    Censored channels are treated as absent here (their inequality information
    is outside the linear-Gaussian machinery).
    """
    T = model.T
    m = np.array([model.mu0])
    P = np.array([[model.v0]])
    fm, fP, pm, pP = [], [], [], []
    for t, pkt in enumerate(packets):
        if t > 0:
            m = m + model.drift
            P = P + model.q
        pm.append(m.copy())
        pP.append(P.copy())
        rows, ys = [], []
        for j, ch in enumerate(pkt["channels"]):
            if ch["flag"] == "exact":
                row = np.zeros((1, 1))
                row[0, 0] = 1.0
                rows.append(row)
                ys.append(ch["v"])
        if rows:
            H = np.vstack(rows)
            y = np.array(ys)
            Rsub = np.array([[model.R[a, b] for b in _avail(pkt)] for a in _avail(pkt)])
            S = H @ P @ H.T + Rsub
            K = P @ H.T @ np.linalg.inv(S)
            m = m + K @ (y - H @ m)
            P = P - K @ H @ P
        fm.append(m.copy())
        fP.append(P.copy())

    sm, sP = [None] * T, [None] * T
    sm[-1], sP[-1] = fm[-1], fP[-1]
    for t in range(T - 2, -1, -1):
        Pp = pP[t + 1]
        J = fP[t] @ np.linalg.inv(Pp)
        sm[t] = fm[t] + J @ (sm[t + 1] - pm[t + 1])
        sP[t] = fP[t] + J @ (sP[t + 1] - Pp) @ J.T
    return {
        "smooth_mean": np.array([v[0] for v in sm]),
        "smooth_var": np.array([v[0, 0] for v in sP]),
    }


def _avail(pkt):
    return [j for j, ch in enumerate(pkt["channels"]) if ch["flag"] == "exact"]


def engine_posterior(model, packets, stream):
    mean, cov = engine.latent_joint(model)
    A_eq, c_eq, A_in, lo, hi = engine.build_constraints(model, packets, stream)
    m2, c2 = engine.condition_on_equalities(mean, cov, A_eq, c_eq)
    return m2[: model.T], np.diag(c2)[: model.T]

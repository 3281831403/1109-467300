"""Engine for the level-gauge first-crossing study.

A single known linear-Gaussian state chain with two correlated probes,
right/left censored packets, a range change (two thresholds kept in the old
table), one single-probe packet and one no-data packet.

Three observation-processing streams are compared:

* ``masked``   : pykalman semantics -- any row with a missing/censored channel
                 has the *whole* row ignored (masked).
* ``stuffed``  : censored channels are replaced by the gauge endpoint value and
                 fed in as if they were exact Gaussian readings.
* ``censored`` : censored channels keep their one-sided inequality; exact
                 channels enter as equalities. This is the statistically
                 correct truncated-likelihood calculation.

All first-crossing probabilities are path-level (joint) events estimated with a
deterministic GHK (Geweke-Hajivassiliou-Keane) importance sampler on the joint
Gaussian of the latent level path and the latent probe readings.
"""

from __future__ import annotations

import json
from dataclasses import dataclass

import numpy as np
from scipy import stats

# ---------------------------------------------------------------------------
# Model / record structures
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Model:
    t_times: tuple          # explicit sampling instants (hours), length T
    mu0: float              # initial state mean
    v0: float               # initial state variance
    drift: float            # b in x_t = x_{t-1} + b + w_t
    q: float                # process noise variance Q
    sig1: float             # probe 1 observation noise std
    sig2: float             # probe 2 observation noise std
    rho: float              # cross-probe noise correlation
    limit_old: float        # old gauge high censor endpoint
    limit_new: float        # new gauge high censor endpoint (range change)
    floor_old: float        # old gauge low censor endpoint
    alarm_limit: float      # audited first-crossing threshold, fixed over time
    change_idx: int         # first index using the new gauge

    @property
    def T(self) -> int:
        return len(self.t_times)

    @property
    def R(self) -> np.ndarray:
        s1, s2, r = self.sig1, self.sig2, self.rho
        return np.array([[s1**2, r * s1 * s2], [r * s1 * s2, s2**2]])


def load_record(path: str):
    with open(path) as fh:
        raw = json.load(fh)
    model = Model(
        t_times=tuple(raw["model"]["t_times_h"]),
        mu0=raw["model"]["mu0"],
        v0=raw["model"]["v0"],
        drift=raw["model"]["drift"],
        q=raw["model"]["q"],
        sig1=raw["model"]["sig1"],
        sig2=raw["model"]["sig2"],
        rho=raw["model"]["rho"],
        limit_old=raw["model"]["limit_old"],
        limit_new=raw["model"]["limit_new"],
        floor_old=raw["model"]["floor_old"],
        alarm_limit=raw["model"]["alarm_limit"],
        change_idx=raw["model"]["change_idx"],
    )
    return model, raw["packets"]


# Packet entry, per channel j in {0,1}:
#   {"v": float, "flag": "exact" | "high" | "low" | "missing"}
#   high -> latent reading >= endpoint; low -> latent reading <= endpoint


def endpoint_value(model: Model, t: int, flag: str) -> float:
    new_gauge = t >= model.change_idx
    if flag == "high":
        return model.limit_new if new_gauge else model.limit_old
    if flag == "low":
        return model.floor_old
    raise ValueError(flag)


# ---------------------------------------------------------------------------
# Joint Gaussian of the latent path and latent probe readings
# ---------------------------------------------------------------------------


def path_prior(model: Model):
    """Mean and dense covariance of the level path x_0..x_{T-1}."""
    T = model.T
    mean = np.empty(T)
    mean[0] = model.mu0
    for t in range(1, T):
        mean[t] = mean[t - 1] + model.drift
    # F x = e, e ~ N(e_mean, diag(V0, Q, ...)); build covariance directly.
    F = np.zeros((T, T))
    F[0, 0] = 1.0
    for t in range(1, T):
        F[t, t] = 1.0
        F[t, t - 1] = -1.0
    Qd = np.diag([model.v0] + [model.q] * (T - 1))
    cov = np.linalg.inv(F.T @ np.linalg.solve(Qd, F))
    cov = 0.5 * (cov + cov.T)
    return mean, cov


def latent_joint(model: Model):
    """Stacked Gaussian y = [x (T), z flattened (2T)] with z_{t,j}=x_t+n."""
    T = model.T
    pm, pK = path_prior(model)
    G = np.zeros((2 * T, T))
    Rbig = np.zeros((2 * T, 2 * T))
    for t in range(T):
        G[2 * t, t] = 1.0
        G[2 * t + 1, t] = 1.0
        Rbig[2 * t:2 * t + 2, 2 * t:2 * t + 2] = model.R
    n = T + 2 * T
    mean = np.zeros(n)
    mean[:T] = pm
    mean[T:] = G @ pm
    cov = np.zeros((n, n))
    cov[:T, :T] = pK
    cov[:T, T:] = pK @ G.T
    cov[T:, :T] = G @ pK
    cov[T:, T:] = G @ pK @ G.T + Rbig
    cov = 0.5 * (cov + cov.T)
    return mean, cov


def z_index(t: int, j: int, T: int) -> int:
    return T + 2 * t + j


# ---------------------------------------------------------------------------
# Constraint construction
# ---------------------------------------------------------------------------


def build_constraints(model: Model, packets, stream: str):
    """Return (A_eq, c_eq, A_ineq, lo, hi) acting on the stacked latent y.

    Inequalities satisfy lo <= A_ineq y <= hi with +/- inf bounds.
    """
    T = model.T
    eq_rows, eq_vals = [], []
    in_rows, in_lo, in_hi = [], [], []
    for t, pkt in enumerate(packets):
        chs = pkt["channels"]
        flags = [ch["flag"] for ch in chs]
        if stream == "masked" and any(f != "exact" for f in flags):
            continue  # pykalman ignores the whole row
        if stream == "stuffed" and any(f == "missing" for f in flags):
            continue  # pykalman skips any row carrying a missing channel
        for j, ch in enumerate(chs):
            flag = ch["flag"]
            row = np.zeros(T + 2 * T)
            row[z_index(t, j, T)] = 1.0
            if flag == "exact":
                eq_rows.append(row)
                eq_vals.append(float(ch["v"]))
            elif flag == "missing":
                continue
            else:
                ep = endpoint_value(model, t, flag)
                if stream == "stuffed":
                    eq_rows.append(row)
                    eq_vals.append(ep)
                elif stream == "censored":
                    in_rows.append(row)
                    if flag == "high":
                        in_lo.append(ep)
                        in_hi.append(np.inf)
                    else:
                        in_lo.append(-np.inf)
                        in_hi.append(ep)
                elif stream == "masked":
                    continue
                else:
                    raise ValueError(stream)
    return (
        np.asarray(eq_rows).reshape(-1, T + 2 * T),
        np.asarray(eq_vals),
        np.asarray(in_rows).reshape(-1, T + 2 * T),
        np.asarray(in_lo),
        np.asarray(in_hi),
    )


def condition_on_equalities(mean, cov, A_eq, c_eq):
    if A_eq.shape[0] == 0:
        return mean.copy(), cov.copy()
    SigA = cov @ A_eq.T
    ASigA = A_eq @ SigA
    gain = np.linalg.solve(ASigA, SigA.T)
    m2 = mean + SigA @ np.linalg.solve(ASigA, c_eq - A_eq @ mean)
    c2 = cov - SigA @ gain
    c2 = 0.5 * (c2 + c2.T)
    return m2, c2


# ---------------------------------------------------------------------------
# GHK importance sampler (general one-/two-sided Gaussian rectangle)
# ---------------------------------------------------------------------------


def ghk_rectangle(mean, cov, A, lo, hi, n_draws, seed, antithetic=True):
    """Estimate P(lo <= A y <= hi) for y~N(mean,cov) and draw y samples.

    Returns dict with probability, standard error, and stacked-y draws.
    Deterministic for a fixed seed and draw count.
    """
    rng = np.random.default_rng(seed)
    m = n_draws
    nu = A @ mean
    S = A @ cov @ A.T
    k = S.shape[0]
    S = S + np.eye(k) * 1e-12
    L = np.linalg.cholesky(S)

    eps = np.zeros((m, k))
    logw = np.zeros(m)
    for i in range(k):
        cond = nu[i] + eps[:, :i] @ L[i, :i]
        sd = L[i, i]
        z_lo = (lo[i] - cond) / sd
        z_hi = (hi[i] - cond) / sd
        Phi_lo = stats.norm.cdf(z_lo)
        Phi_hi = stats.norm.cdf(z_hi)
        acc = np.clip(Phi_hi - Phi_lo, 1e-300, 1.0)
        logw += np.log(acc)
        u = rng.random(m)
        if antithetic:
            u[1::2] = 1.0 - u[0::2]
        eps[:, i] = stats.norm.ppf(Phi_lo + u * acc)

    w = np.exp(logw)
    u_draw = nu[None, :] + eps @ L.T

    # recover full-y draws conditional on the u = A y draws
    SigAt = cov @ A.T
    S_inv = np.linalg.inv(S)
    B = SigAt @ S_inv
    cond_mean = mean[None, :] + (u_draw - nu[None, :]) @ B.T
    cond_cov = cov - B @ S @ B.T
    cond_cov = 0.5 * (cond_cov + cond_cov.T)
    # cond_cov is singular with range inside null(A); eigen-sample only the
    # positive directions so A y == u holds to machine precision.
    evals, evecs = np.linalg.eigh(cond_cov)
    pos = evals > 1e-12
    scale = evecs[:, pos] * np.sqrt(evals[pos])
    residual = rng.standard_normal((m, pos.sum())) @ scale.T
    y_draw = cond_mean + residual

    return {
        "prob": float(w.mean()),
        "se": float(w.std(ddof=1) / np.sqrt(m)),
        "weights": w,
        "y_draw": y_draw,
    }


# ---------------------------------------------------------------------------
# First-crossing distribution for one stream
# ---------------------------------------------------------------------------


def first_crossing(model: Model, packets, stream: str, n_draws=400_000, seed=20261206):
    mean, cov = latent_joint(model)
    A_eq, c_eq, A_in, lo, hi = build_constraints(model, packets, stream)
    mean, cov = condition_on_equalities(mean, cov, A_eq, c_eq)
    T = model.T
    threshold = np.full(T, model.alarm_limit, dtype=float)

    if A_in.shape[0] == 0:
        # pure Gaussian: draw directly from the equality-conditioned posterior
        rng = np.random.default_rng(seed)
        Lc = np.linalg.cholesky(cov + np.eye(cov.shape[0]) * 1e-12)
        y_draw = mean[None, :] + rng.standard_normal((n_draws, cov.shape[0])) @ Lc.T
        ghk = None
        exact_rect = 1.0
    else:
        ghk = ghk_rectangle(mean, cov, A_in, lo, hi, n_draws, seed)
        y_draw = ghk["y_draw"]
        nu = A_in @ mean
        S = A_in @ cov @ A_in.T
        exact_rect = (
            mvn_rectangle_prob(nu, S, lo, hi) if A_in.shape[0] <= 4 else None
        )

    x = y_draw[:, :T]
    crossed = x >= threshold[None, :]
    any_cross = crossed.any(axis=1)
    first = np.where(any_cross, crossed.argmax(axis=1), T)  # T == never
    counts = np.bincount(first, minlength=T + 1)
    probs = counts / n_draws

    # marginals P(x_t >= alarm) under the same posterior
    marginal = 1.0 - stats.norm.cdf(
        (threshold - mean[:T]) / np.sqrt(np.diag(cov)[:T])
    )
    return {
        "stream": stream,
        "probs_first_at": probs[:T].tolist(),
        "prob_never": float(probs[T]),
        "marginal_cross": marginal.tolist(),
        "posterior_mean": mean[:T].tolist(),
        "posterior_sd": np.sqrt(np.diag(cov)[:T]).tolist(),
        "rectangle_prob": ghk["prob"] if ghk else 1.0,
        "rectangle_se": ghk["se"] if ghk else 0.0,
        "rectangle_prob_exact_scipy": exact_rect,
        "n_draws": n_draws,
        "seed": seed,
    }


def naive_independence_product(marginal, limits_change_note=None):
    """Wrong benchmark: multiply per-time marginal no-cross probabilities."""
    m = np.asarray(marginal)
    no = 1.0 - m
    first = []
    surv = 1.0
    for p in m:
        first.append(surv * p)
        surv *= (1.0 - p)
    return np.asarray(first), surv


def mvn_rectangle_prob(mean, S, lo, hi):
    """Public-precision exact rectangle probability via scipy + inclusion-exclusion.

    Practical only for a small number of inequality rows (here: two censored
    channels). Used as an independent check of the GHK likelihood estimate.
    """
    import itertools
    from scipy.stats import multivariate_normal as mvn

    mean = np.asarray(mean, dtype=float)
    lo = np.asarray(lo, dtype=float)
    hi = np.asarray(hi, dtype=float)
    k = len(mean)
    total = 0.0
    for r in range(k + 1):
        for subset in itertools.combinations(range(k), r):
            upper = hi.copy()
            upper[list(subset)] = lo[list(subset)]
            term = mvn.cdf(upper, mean=mean, cov=np.asarray(S),
                           allow_singular=True, abseps=1e-10, releps=1e-10)
            total += (-1.0) ** r * term
    return float(total)

"""Numerical correctness checks (no test framework, plain asserts)."""
import numpy as np

import engine
import kalman_compare as kc

mvn_rectangle = engine.mvn_rectangle_prob


def approx(a, b, tol=1e-8):
    return np.max(np.abs(np.asarray(a) - np.asarray(b))) < tol


def check_gaussian_streams(model, packets):
    pk_masked = kc.run_pykalman(model, packets, "masked")
    pk_stuffed = kc.run_pykalman(model, packets, "stuffed")
    for stream, pk in [("masked", pk_masked), ("stuffed", pk_stuffed)]:
        m, v = kc.engine_posterior(model, packets, stream)
        assert approx(m, pk["smooth_mean"], 1e-7), stream
        assert approx(v, pk["smooth_var"], 1e-7), stream
    print("[ok] engine equality-conditioned posterior == pykalman smoother"
          " (masked & stuffed)")

    # hand-written RTS using exactly pykalman's whole-row-skip semantics
    row_skip = []
    for p in packets:
        if all(ch["flag"] == "exact" for ch in p["channels"]):
            row_skip.append(p)
        else:
            row_skip.append({"t": p["t"], "channels": [
                {"j": ch["j"], "v": None, "flag": "missing"}
                for ch in p["channels"]]})
    hand = kc.run_partial_kalman(model, row_skip)
    assert approx(hand["smooth_mean"], pk_masked["smooth_mean"], 1e-9)
    assert approx(hand["smooth_var"], pk_masked["smooth_var"], 1e-9)
    print("[ok] hand-written RTS smoother matches pykalman on the same rows")


def check_ghk_against_scipy(seed=7):
    rng = np.random.default_rng(seed)
    d = 4
    A = np.eye(d)
    mean = rng.normal(size=d) * 0.3
    M = rng.normal(size=(d, d))
    cov = M @ M.T / d + np.eye(d) * 0.5
    lo = np.full(d, -0.8)
    hi = np.full(d, 1.1)
    exact = mvn_rectangle(mean, cov, lo, hi)
    res = engine.ghk_rectangle(mean, cov, A, lo, hi, 400_000, seed=20261206)
    z = abs(res["prob"] - exact) / exact
    print(f"[ghk] exact={exact:.6f} ghk={res['prob']:.6f} "
          f"relerr={z:.2e} se={res['se']:.2e}")
    assert z < 5e-3 and abs(res["prob"] - exact) < 3 * res["se"] + 1e-4


def check_draws_satisfy_constraints(model, packets, stream):
    mean, cov = engine.latent_joint(model)
    A_eq, c_eq, A_in, lo, hi = engine.build_constraints(model, packets, stream)
    mean, cov = engine.condition_on_equalities(mean, cov, A_eq, c_eq)
    if A_in.shape[0] == 0:
        return
    res = engine.ghk_rectangle(mean, cov, A_in, lo, hi, 200_000, 99)
    u = res["y_draw"] @ A_in.T
    inside = np.all((u >= lo - 1e-9) & (u <= hi + 1e-9), axis=1)
    assert inside.mean() == 1.0
    print(f"[ok] {stream}: 100% of GHK draws satisfy the censoring inequalities")


def check_real_censored_rectangle(model, packets):
    mean, cov = engine.latent_joint(model)
    A_eq, c_eq, A_in, lo, hi = engine.build_constraints(model, packets, "censored")
    mean, cov = engine.condition_on_equalities(mean, cov, A_eq, c_eq)
    nu = A_in @ mean
    S = A_in @ cov @ A_in.T
    exact = engine.mvn_rectangle_prob(nu, S, lo, hi)
    res = engine.ghk_rectangle(mean, cov, A_in, lo, hi, 400_000, 20261206)
    print(f"[ghk] real record: exact rect={exact:.6f} ghk={res['prob']:.6f} "
          f"relerr={abs(res['prob']-exact)/exact:.2e} se={res['se']:.2e}")
    assert abs(res["prob"] - exact) < 3 * res["se"] + 1e-5


def main():
    model, packets = engine.load_record("record_main.json")
    check_gaussian_streams(model, packets)
    check_ghk_against_scipy()
    check_draws_satisfy_constraints(model, packets, "censored")
    check_real_censored_rectangle(model, packets)
    print("all checks passed")


if __name__ == "__main__":
    main()

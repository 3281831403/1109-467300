"""Search for a natural latent path that realizes all required packet events.

Layout (T=8, gauge range change between t=4 and t=5):
  t0 both exact
  t1 probe1 exact, probe2 LOW-censor (old gauge bottom endpoint)
  t2 both exact
  t3 both missing
  t4 probe1 HIGH-censor at old top limit 8, probe2 exact
  --- range change: new gauge high limit 10 ---
  t5 both exact (ordinary post-change packet)
  t6 only probe 2
  t7 both exact (ordinary post-change packet, close to the t5 packet)
"""
import json
import numpy as np

import engine

T = 8
TIMES = tuple(range(T))
CHANGE = 5
L_OLD, L_NEW = 8.0, 10.0
FLOOR_OLD = 4.0
SIG1, SIG2, RHO = 0.45, 0.40, 0.35


def make_model(mu0, v0, drift, q):
    return engine.Model(
        t_times=TIMES, mu0=mu0, v0=v0, drift=drift, q=q,
        sig1=SIG1, sig2=SIG2, rho=RHO,
        limit_old=L_OLD, limit_new=L_NEW, floor_old=FLOOR_OLD,
        alarm_limit=L_OLD, change_idx=CHANGE,
    )


def simulate(model, seed):
    rng = np.random.default_rng(seed)
    x = np.empty(T)
    x[0] = model.mu0 + np.sqrt(model.v0) * rng.standard_normal()
    for t in range(1, T):
        x[t] = x[t - 1] + model.drift + np.sqrt(model.q) * rng.standard_normal()
    L = np.linalg.cholesky(model.R)
    n = rng.standard_normal((T, 2)) @ L.T
    z = x[:, None] + n
    return x, z


def qualifies(x, z):
    # low censor at t1: probe2 at/below floor, probe1 still in range
    if not z[1, 1] <= FLOOR_OLD:
        return False
    if z[1, 0] <= FLOOR_OLD:
        return False
    # high censor at t4: probe1 at/above old top, probe2 still in range
    if not z[4, 0] >= L_OLD:
        return False
    if z[4, 1] >= L_OLD:
        return False
    # exact packets must sit strictly inside every active range
    for t in (0, 2, 5, 7):
        hi = L_OLD if t < CHANGE else L_NEW
        if np.any(z[t] >= hi) or np.any(z[t] <= FLOOR_OLD):
            return False
    if np.any(z[6, 1] >= L_NEW) or z[6, 1] <= FLOOR_OLD:
        return False
    # the two post-change ordinary packets look nearly identical
    if abs(z[5].mean() - z[7].mean()) > 0.30:
        return False
    return True


def build_packets(z):
    packets = []
    for t in range(T):
        if t == 3:
            chs = [
                {"j": 1, "v": None, "flag": "missing"},
                {"j": 2, "v": None, "flag": "missing"},
            ]
        elif t == 6:
            chs = [
                {"j": 1, "v": None, "flag": "missing"},
                {"j": 2, "v": round(float(z[t, 1]), 4), "flag": "exact"},
            ]
        elif t == 1:
            chs = [
                {"j": 1, "v": round(float(z[t, 0]), 4), "flag": "exact"},
                {"j": 2, "v": FLOOR_OLD, "flag": "low"},
            ]
        elif t == 4:
            chs = [
                {"j": 1, "v": L_OLD, "flag": "high"},
                {"j": 2, "v": round(float(z[t, 1]), 4), "flag": "exact"},
            ]
        else:
            chs = [
                {"j": 1, "v": round(float(z[t, 0]), 4), "flag": "exact"},
                {"j": 2, "v": round(float(z[t, 1]), 4), "flag": "exact"},
            ]
        packets.append({"t": t, "channels": chs})
    return packets


def main(target_seed=738109):
    model = make_model(mu0=4.6, v0=0.8**2, drift=0.55, q=0.45**2)
    x, z = simulate(model, target_seed)
    if not qualifies(x, z):
        raise RuntimeError(f"seed {target_seed} no longer qualifies")
    seed = target_seed
    print("selected seed", seed, "x=", np.round(x, 2),
          "pkt5/7 mean=", round(z[5].mean(), 2), round(z[7].mean(), 2))
    out = {
        "model": {
            "t_times_h": list(TIMES),
            "mu0": model.mu0, "v0": model.v0, "drift": model.drift, "q": model.q,
            "sig1": SIG1, "sig2": SIG2, "rho": RHO,
            "limit_old": L_OLD, "limit_new": L_NEW, "floor_old": FLOOR_OLD,
            "alarm_limit": L_OLD,
            "change_idx": CHANGE,
        },
        "truth_path_seed": seed,
        "truth_path": [round(float(v), 6) for v in x],
        "latent_readings": [[round(float(a), 6), round(float(b), 6)] for a, b in z],
        "packets": build_packets(z),
    }
    with open("record_main.json", "w") as fh:
        json.dump(out, fh, indent=1, ensure_ascii=False)
    print("saved record_main.json; seed", seed)


if __name__ == "__main__":
    main()

"""Single entry point: regenerate every number in the study report.

Run with the repo venv:  ../.venv/bin/python run_study.py
Inputs : record_main.json, record_control.json
Outputs: results.json (machine-readable), stdout tables
"""
from __future__ import annotations

import json
import platform

import numpy as np
import scipy

import engine
import kalman_compare as kc

N_DRAWS = 800_000
SEED = 20261206
STREAMS = ("masked", "stuffed", "censored")
STREAM_CN = {
    "masked": "旧 masked 流（整行按缺测跳过）",
    "stuffed": "截断值硬装端点流",
    "censored": "保截断条件流（正确）",
}


def mc_se(p, n):
    return float(np.sqrt(max(p * (1.0 - p), 0.0) / n))


def analyze_main():
    model, packets = engine.load_record("record_main.json")
    out = {"model": model.__dict__.copy(), "truth_path_seed": None,
           "streams": {}, "naive_product": {}}
    raw = json.load(open("record_main.json"))
    out["truth_path_seed"] = raw["truth_path_seed"]
    out["truth_path"] = raw["truth_path"]
    out["latent_readings"] = raw["latent_readings"]
    out["packets"] = packets

    pk_masked = kc.run_pykalman(model, packets, "masked")
    pk_stuffed = kc.run_pykalman(model, packets, "stuffed")
    out["pykalman_smoothed_mean"] = {
        "masked": pk_masked["smooth_mean"].tolist(),
        "stuffed": pk_stuffed["smooth_mean"].tolist(),
    }

    for stream in STREAMS:
        r = engine.first_crossing(model, packets, stream, N_DRAWS, SEED)
        n = r["n_draws"]
        pmf = np.array(r["probs_first_at"])
        se = [mc_se(p, n) for p in pmf] + [mc_se(r["prob_never"], n)]
        nf, nsurv = engine.naive_independence_product(r["marginal_cross"])
        out["streams"][stream] = {
            "label": STREAM_CN[stream],
            "posterior_mean": r["posterior_mean"],
            "posterior_sd": r["posterior_sd"],
            "marginal_cross": r["marginal_cross"],
            "first_cross_pmf": pmf.tolist(),
            "first_cross_se": se,
            "prob_never": r["prob_never"],
            "censoring_rectangle_likelihood": r["rectangle_prob"],
            "rectangle_se": r["rectangle_se"],
            "rectangle_likelihood_exact_scipy": r["rectangle_prob_exact_scipy"],
        }
        out["naive_product"][stream] = {
            "first_cross_pmf": nf.tolist(),
            "prob_never": float(nsurv),
            "pmf_abs_error_vs_joint": float(np.max(np.abs(nf - pmf))),
            "never_abs_error": float(abs(nsurv - r["prob_never"])),
        }

    # mean closeness: why matching means still give different first-crossing
    means = {s: np.array(out["streams"][s]["posterior_mean"]) for s in STREAMS}
    out["mean_closeness"] = {
        "masked_vs_censored_max_abs": float(np.max(np.abs(means["masked"] - means["censored"]))),
        "stuffed_vs_censored_max_abs": float(np.max(np.abs(means["stuffed"] - means["censored"]))),
        "stuffed_vs_censored_per_time": np.abs(means["stuffed"] - means["censored"]).tolist(),
    }

    # independent GHK seed: every PMF entry should move by only a few MCSE
    stability = {}
    for stream in STREAMS:
        r2 = engine.first_crossing(model, packets, stream, N_DRAWS, SEED + 17)
        pmf2 = np.array(r2["probs_first_at"] + [r2["prob_never"]])
        pmf1 = np.array(out["streams"][stream]["first_cross_pmf"]
                        + [out["streams"][stream]["prob_never"]])
        stability[stream] = float(np.max(np.abs(pmf1 - pmf2)))
    out["independent_seed_max_pmf_shift"] = stability
    return model, packets, out


def analyze_control():
    raw = json.load(open("record_control.json"))
    common = raw["model_common"]
    packets = raw["packets"]

    def make(cfg):
        return engine.Model(
            t_times=tuple(common["t_times_h"]), mu0=common["mu0"], v0=common["v0"],
            drift=common["drift"], q=common["q"], sig1=cfg["sig1"], sig2=cfg["sig2"],
            rho=common["rho"], limit_old=common["limit_old"],
            limit_new=common["limit_new"], floor_old=common["floor_old"],
            alarm_limit=common["alarm_limit"], change_idx=common["change_idx"])

    out = {"configs": {}, "packets": packets, "common": common}
    for name, key in (("A", "config_A"), ("B", "config_B")):
        model = make(raw[key])
        rows = {}
        for stream in STREAMS:
            r = engine.first_crossing(model, packets, stream, N_DRAWS, SEED)
            rows[stream] = r
        # the record is exact-only: all three streams must coincide
        ref = np.array(rows["censored"]["probs_first_at"])
        for stream in ("masked", "stuffed"):
            assert np.max(np.abs(np.array(rows[stream]["probs_first_at"]) - ref)) < 5e-3
        r = rows["censored"]
        out["configs"][name] = {
            "sig1": raw[key]["sig1"], "sig2": raw[key]["sig2"],
            "first_cross_pmf": r["probs_first_at"],
            "prob_never": r["prob_never"],
            "mode_time": int(np.argmax(r["probs_first_at"])),
            "posterior_mean": r["posterior_mean"],
        }
    a = out["configs"]["A"]
    b = out["configs"]["B"]
    out["average_probe_variance_A"] = (a["sig1"] ** 2 + a["sig2"] ** 2) / 2
    out["average_probe_variance_B"] = (b["sig1"] ** 2 + b["sig2"] ** 2) / 2
    out["mode_flips"] = a["mode_time"] != b["mode_time"]
    return out


def main():
    model, packets, main_out = analyze_main()
    control_out = analyze_control()
    results = {
        "environment": {
            "python": platform.python_version(),
            "numpy": np.__version__, "scipy": scipy.__version__,
            "draws_per_estimate": N_DRAWS, "ghk_seed": SEED,
            "antithetic": True,
        },
        "main_record": main_out,
        "control_record": control_out,
    }
    with open("results.json", "w") as fh:
        json.dump(results, fh, indent=2, ensure_ascii=False)
    print("wrote results.json")
    print_summary(results)


def print_summary(r):
    m = r["main_record"]
    T = len(m["truth_path"])
    print("\n=== 主记录：真值首次 > 8 时刻 =",
          int(np.argmax(np.array(m["truth_path"]) >= 8.0)),
          " 真值路径 =", np.round(m["truth_path"], 3))
    hdr = "流".ljust(10) + "".join(f"t{t}".rjust(9) for t in range(T)) + "从未越".rjust(9)
    print(hdr)
    for s in STREAMS:
        d = m["streams"][s]
        row = s.ljust(10) + "".join(f"{p:.4f}".rjust(9) for p in d["first_cross_pmf"]) \
            + f"{d['prob_never']:.4f}".rjust(9)
        print(row)
        print("  (MCSE)".ljust(10) + "".join(f"{e:.2e}".rjust(9) for e in d["first_cross_se"][:-1])
              + f"{d['first_cross_se'][-1]:.2e}".rjust(9))
    for s in STREAMS:
        n = m["naive_product"][s]
        print(f"naive乘积[{s}] 最大PMF误差={n['pmf_abs_error_vs_joint']:.4f} "
              f"never误差={n['never_abs_error']:.4f}")
    print("均值最大差 masked-censored=%.4f stuffed-censored=%.4f"
          % (m["mean_closeness"]["masked_vs_censored_max_abs"],
             m["mean_closeness"]["stuffed_vs_censored_max_abs"]))
    c = r["control_record"]
    print("\n=== 翻转对照（同读数，仅探头间噪声再分配；平均方差 A=%.5f B=%.5f）"
          % (c["average_probe_variance_A"], c["average_probe_variance_B"]))
    for name in ("A", "B"):
        d = c["configs"][name]
        print(f"配置{name}: sig1={d['sig1']} sig2={d['sig2']} "
              f"first@t3={d['first_cross_pmf'][3]:.4f} first@t4={d['first_cross_pmf'][4]:.4f} "
              f"众数=t{d['mode_time']} never={d['prob_never']:.4f}")
    print("众数是否翻转:", c["mode_flips"])


if __name__ == "__main__":
    main()

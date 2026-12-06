#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""GSB1109-PERSONAL-62798 附卷：用 speclite 原有读口复核同一晚两张光谱的补样冲突。

题面约定的两种出数口径，严格各走各的原生读口，互不换用：

1. 原卷积比票（“原积分的两份”，题面注明按当时加权 + 梯形读口）：
       FilterResponse.convolve_with_array(
           wavelength, values, photon_weighted=False, method="trapz")
   即关闭光子加权（单位权 omega=1），scipy trapezoid 梯形积分；
   签票比值 = I_A / I_B，全程不引入 AB 零点，也不做任何归一。

2. AB 票（题面注明照原生 get_ab_maggies）：
       FilterResponse.get_ab_maggies(spectrum, wavelength)
   该方法内部固定 photon_weighted=True 的梯形卷积，并除以该滤镜自身的
   ab_zeropoint（构造时按 ab_reference_flux 同读口算出）。返回的 maggies
   已经是“相对 AB 标准源的归一化比值”；跨滤镜比较时只做 m_A / m_B，
   绝不再除 zeropoint，也不对已经归一的比值二次归一。

题面冻结数据（四个等距波长点；响应直接给在这四个点上）：
       w = [lambda0, lambda0+h, lambda0+2h, lambda0+3h]
       R_A = (0, 0, 0.5, 0)
       R_B = (0, 0.5, 1, 0)
       两份谱共用的第一个中间点（第一个内点 lambda1）补值 x ∈ {1,2,3}；
       两份的两个中间点合计分别为 S1=4（签 A/B=3/7，要求 x=1）、
       S2=5（签 A/B=2/7，要求 x=3）。

绝对波长原点与间距 h 只影响卷积绝对值，不影响关闭光子加权后的 A/B 比
（h 与公共尺度约去），故本附卷取正波长实现 [4000,4100,4200,4300] Angstrom、
h=100 Angstrom，以避免 AB 参考通量在 lambda=0 处发散。

运行：
    .venv/bin/python gsb62798/verify_reconciliation.py
    .venv/bin/python gsb62798/verify_reconciliation.py --shifts=-0.01,0,0.01
（`--shifts` 后以空格直接跟负号逗号表的写法也会被归一化为等号形式。）

产物：stdout 中文审计表；同目录 reconciliation_result.json。
退出码：读口一致性 / 题面工程事实自检全部通过为 0，否则为 1。
本附卷要报告的核心事实是“不存在单一共同补样”，这是被验证出的冲突，不是脚本失败。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import speclite  # noqa: E402
import speclite.filters as sf  # noqa: E402

# ---------------------------------------------------------------------------
# 冻结题面常量
# ---------------------------------------------------------------------------

WAVELENGTH = np.array([4000.0, 4100.0, 4200.0, 4300.0])  # Angstrom，四点等距
SPACING = float(np.diff(WAVELENGTH)[0])

RESP_A = (0.0, 0.0, 0.5, 0.0)
RESP_B = (0.0, 0.5, 1.0, 0.0)

X_CANDIDATES = (1, 2, 3)          # 坏点（共用原探测点）许可补值范围
X_CONTINUOUS = (1.0, 3.0)         # 即使按连续区间理解也是 [1, 3]

TICKETS = [
    {
        "id": "T1",
        "spectrum": "S1",
        "interior_sum": 4,
        "signed_ratio": "3/7",
        "target": 3.0 / 7.0,
        "required_x": 1,
        "convention": "original-convolution (photon_off, trapz)",
    },
    {
        "id": "T2",
        "spectrum": "S2",
        "interior_sum": 5,
        "signed_ratio": "2/7",
        "target": 2.0 / 7.0,
        "required_x": 3,
        "convention": "original-convolution (photon_off, trapz)",
    },
]

# 位移档敏感性演示用的 speclite band_shift 分数档（lambda' = lambda/(1+delta)）。
# 题面未在文字中给出接件档位的具体数值；签票的冻结读口就是四点对齐档 delta=0。
# 档案员若持有实际允许档位表，用 --shifts 原样传入，脚本按同一原生位移读口复算。
DEFAULT_SENSITIVITY_SHIFTS = (-0.01, 0.0, 0.01)

TOL = 1e-9


def line(char="=", n=78):
    print(char * n)


def header(title):
    print()
    line()
    print(title)
    line()


def make_filters(wavelength=WAVELENGTH, resp_a=RESP_A, resp_b=RESP_B,
                 group="gsb62798", band_a="A", band_b="B"):
    """按题面响应构造两只 speclite 滤镜（走构造器自带的端点零修剪）。"""
    meta_a = dict(group_name=group, band_name=band_a)
    meta_b = dict(group_name=group, band_name=band_b)
    filter_a = sf.FilterResponse(wavelength, resp_a, meta_a)
    filter_b = sf.FilterResponse(wavelength, resp_b, meta_b)
    return filter_a, filter_b


def spectrum_values(interior_sum, x, endpoint_left=0.0, endpoint_right=0.0):
    """四点谱值：[lambda0, lambda1=x(共用原点), lambda2=S-x, lambda3]。

    两端点处 A/B 响应均为 0（B 端点也是 0），故端点取值不进入任一读口，
    对应题面中不参与比值的边缘/坏点位置；本附卷取 0。
    """
    return np.array([
        float(endpoint_left),
        float(x),
        float(interior_sum - x),
        float(endpoint_right),
    ], dtype=float)


def raw_convolution(filter_a, filter_b, flux, wavelength=WAVELENGTH):
    """原卷积比读口：关闭光子加权 + 梯形，返回 (I_A, I_B, I_A/I_B)。"""
    integral_a = filter_a.convolve_with_array(
        wavelength, flux, photon_weighted=False, method="trapz")
    integral_b = filter_b.convolve_with_array(
        wavelength, flux, photon_weighted=False, method="trapz")
    ratio = integral_a / integral_b if integral_b != 0 else np.nan
    return float(integral_a), float(integral_b), float(ratio)


def ab_native_maggies(filter_obj, flux, wavelength):
    """照原生 get_ab_maggies 读口取 AB maggies（已含单次 AB 零点归一）。"""
    return float(filter_obj.get_ab_maggies(flux, wavelength))


def ab_maggies_direct_port(filter_obj, flux, wavelength):
    """独立复算 get_ab_maggies 内部的原生读口：光子加权梯形 / 自身 ab_zeropoint。

    与 speclite 源码同一单归一动作：有量纲卷积取 .value 后除以
    ab_zeropoint.value；无量纲输入时卷积本身就是数值。
    """
    convolution = filter_obj.convolve_with_array(
        wavelength, flux, photon_weighted=True, interpolate=True,
        method="trapz", units=sf.default_flux_unit)
    try:
        ratio = convolution.value / filter_obj.ab_zeropoint.value
    except AttributeError:
        ratio = convolution / filter_obj.ab_zeropoint.value
    return float(ratio)


def bisect_root(function, target, low, high, tol=1e-12, max_iter=200):
    """在 [low, high] 上求 function(x)=target 的根（要求端点异号）。"""
    f_low = function(low) - target
    f_high = function(high) - target
    if f_low == 0.0:
        return float(low)
    if f_high == 0.0:
        return float(high)
    if f_low * f_high > 0:
        return None
    for _ in range(max_iter):
        mid = 0.5 * (low + high)
        f_mid = function(mid) - target
        if abs(f_mid) <= tol or 0.5 * (high - low) < tol:
            return float(mid)
        if f_low * f_mid <= 0:
            high, f_high = mid, f_mid
        else:
            low, f_low = mid, f_mid
    return float(0.5 * (low + high))


def raw_required_x(interior_sum, target):
    """解析根：r(x)=(S-x)/(2S-x)，解 r(x)=target 得 x=S(1-2t)/(1-t)。"""
    s = interior_sum
    return float(s * (1.0 - 2.0 * target) / (1.0 - target))


def shifted_cell_ratio(filter_a0, filter_b0, delta, convention,
                       interior_sum, x, wavelength=WAVELENGTH):
    """某一位移档下的比值：位移滤镜走 create_shifted，谱按原生 pad_spectrum 补零覆盖。

    补零只加在位移后滤镜新露出的端点外节点上，且这些节点响应为 0 或谱值为 0，
    不改变四点冻结数据的梯形读数。
    """
    filter_a = filter_a0.create_shifted(delta)
    filter_b = filter_b0.create_shifted(delta)
    flux = spectrum_values(interior_sum, x)
    if convention == "raw":
        flux_a, wave_a = filter_a.pad_spectrum(flux, wavelength, method="zero")
        flux_b, wave_b = filter_b.pad_spectrum(flux, wavelength, method="zero")
        integral_a = filter_a.convolve_with_array(
            wave_a, flux_a, photon_weighted=False, interpolate=True, method="trapz")
        integral_b = filter_b.convolve_with_array(
            wave_b, flux_b, photon_weighted=False, interpolate=True, method="trapz")
        if integral_b == 0:
            return None
        return float(integral_a / integral_b)
    flux_a, wave_a = filter_a.pad_spectrum(flux, wavelength, method="zero")
    flux_b, wave_b = filter_b.pad_spectrum(flux, wavelength, method="zero")
    maggie_a = filter_a.get_ab_maggies(flux_a, wave_a)
    maggie_b = filter_b.get_ab_maggies(flux_b, wave_b)
    if maggie_b == 0:
        return None
    return float(maggie_a / maggie_b)


def main(argv=None):
    # 兼容 `--shifts -0.02,0,0.02` 这种负号逗号表被 argparse 误判为选项的写法。
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    normalized_argv = []
    index = 0
    while index < len(raw_argv):
        token = raw_argv[index]
        if (token == "--shifts" and index + 1 < len(raw_argv)
                and raw_argv[index + 1].startswith("-") and "," in raw_argv[index + 1]):
            normalized_argv.append("--shifts=" + raw_argv[index + 1])
            index += 2
        else:
            normalized_argv.append(token)
            index += 1

    parser = argparse.ArgumentParser(description="GSB62798 speclite 补样冲突附卷")
    parser.add_argument("--shifts", default=",".join(str(d) for d in DEFAULT_SENSITIVITY_SHIFTS),
                        help="逗号分隔的滤镜波长位移档（speclite band_shift 分数），"
                             "建议用 --shifts=-0.01,0,0.01 等号形式")
    args = parser.parse_args(normalized_argv)
    shifts = [float(item) for item in args.shifts.split(",") if item.strip()]

    result = {"question_id": "GSB1109-PERSONAL-62798",
              "wavelength_angstrom": WAVELENGTH.tolist(),
              "spacing_angstrom": SPACING,
              "responses": {"A": list(RESP_A), "B": list(RESP_B)},
              "tickets": [], "shift_matrix": [], "ab_pair": {},
              "zero_denominator": [], "checks": [], "verdict": None}

    checks_failed = []

    def check(name, condition, detail=""):
        result["checks"].append({"name": name, "passed": bool(condition), "detail": detail})
        mark = "PASS" if condition else "FAIL"
        print(f"  [{mark}] {name}" + (f" — {detail}" if detail else ""))
        if not condition:
            checks_failed.append(name)

    header("0. speclite 读口与滤镜构造")
    print(f"  speclite 版本/路径: {getattr(speclite, '__version__', 'unknown')}  {sf.__file__}")
    filter_a, filter_b = make_filters()
    print(f"  A 构造后保留波长 {filter_a.wavelength.tolist()} 响应 {filter_a.response.tolist()}")
    print("    （构造器自动修剪首尾零：题面 A=(0,0,0.5,0) 的首点零被作为前导零裁掉，"
          "梯形读数与四点全列一致）")
    print(f"  B 构造后保留波长 {filter_b.wavelength.tolist()} 响应 {filter_b.response.tolist()}")
    print(f"  A.ab_zeropoint = {filter_a.ab_zeropoint:.6f}")
    print(f"  B.ab_zeropoint = {filter_b.ab_zeropoint:.6f}")
    check("A 修剪为 [4100,4200,4300] 且响应 [0,0.5,0]",
          np.allclose(filter_a.wavelength, [4100.0, 4200.0, 4300.0])
          and np.allclose(filter_a.response, [0.0, 0.5, 0.0]))
    check("B 四点原样保留",
          np.allclose(filter_b.wavelength, WAVELENGTH)
          and np.allclose(filter_b.response, RESP_B))

    # 手算梯形公式（h 约去）：r(x) = F2/(F1+2F2) = (S-x)/(2S-x)
    print()
    print("  梯形读口展开（四点等距间距 h，端点响应为零）：")
    print("    I_A = h/2 * (2 * 0.5 * F2) = h * F2 / 2")
    print("    I_B = h/2 * (2 * 0.5 * F1 + 2 * 1 * F2) = h * (F1/2 + F2)")
    print("    A/B = F2 / (F1 + 2 F2)，其中共用原点 F1 = x，本谱中间点合计 F1+F2 = S")
    print("        => r_S(x) = (S - x) / (2S - x)")

    # ------------------------------------------------------------------
    header("1. 原卷积口径：x=1..3 全枚举与两张签票核对")
    joint_matches = {x: [] for x in X_CANDIDATES}
    for ticket in TICKETS:
        s = ticket["interior_sum"]
        target = ticket["target"]
        print()
        print(f"  回单 {ticket['id']} / 谱 {ticket['spectrum']}: 中间点合计 S={s}，"
              f"签 A/B={ticket['signed_ratio']}={target:.10f}")
        ticket_record = dict(ticket)
        ticket_record["enumeration"] = []
        ticket_record["required_x_analytic"] = None
        ticket_record["required_x_speclite"] = None
        ticket_record["match_at_required"] = None
        required_analytic = raw_required_x(s, target)
        ticket_record["required_x_analytic"] = required_analytic
        print(f"    解析要求 x = S(1-2t)/(1-t) = {required_analytic:.12f}")
        check(f"{ticket['id']} 解析根等于题面要求 x={ticket['required_x']}",
              abs(required_analytic - ticket["required_x"]) < 1e-12,
              f"root={required_analytic:.6f}")

        # 用 speclite 原生梯形读口反解 x（数值二分），与解析根互证
        root_speclite = bisect_root(
            lambda xx: raw_convolution(filter_a, filter_b, spectrum_values(s, xx))[2],
            target, 0.0, float(s))
        ticket_record["required_x_speclite"] = root_speclite
        print(f"    speclite trapz 读口反解 x = {root_speclite:.12f}")
        check(f"{ticket['id']} speclite 读口反解与解析根一致",
              root_speclite is not None and abs(root_speclite - required_analytic) < 1e-8,
              f"speclite_root={root_speclite}")

        print(f"    {'x':>3} | {'F=[F0,F1=x,F2=S-x,F3]':<28} | {'I_A':>10} | {'I_B':>10} | "
              f"{'A/B (speclite)':>15} | {'与签票差':>12} | 命中")
        for x in X_CANDIDATES:
            flux = spectrum_values(s, x)
            ia, ib, ratio = raw_convolution(filter_a, filter_b, flux)
            delta_ratio = abs(ratio - target)
            hit = delta_ratio < TOL
            if hit:
                joint_matches[x].append(ticket["id"])
            ticket_record["enumeration"].append(
                {"x": x, "flux": flux.tolist(), "I_A": ia, "I_B": ib,
                 "ratio": ratio, "abs_diff": delta_ratio, "hit": hit})
            print(f"    {x:>3} | {str(flux.tolist()):<28} | {ia:>10.3f} | {ib:>10.3f} | "
                  f"{ratio:>15.10f} | {delta_ratio:>12.2e} | {'YES' if hit else ''}")

        # 题面指定的重开补样必须由 speclite 读口精确复现签票
        x_star = ticket["required_x"]
        flux_star = spectrum_values(s, x_star)
        ia_star, ib_star, ratio_star = raw_convolution(filter_a, filter_b, flux_star)
        ticket_record["match_at_required"] = {"x": x_star, "flux": flux_star.tolist(),
                                             "I_A": ia_star, "I_B": ib_star, "ratio": ratio_star}
        check(f"{ticket['id']} 在 x={x_star} 时 speclite 读出 {ticket['signed_ratio']}",
              abs(ratio_star - target) < TOL and abs(ia_star / ib_star -
              (int(ticket["signed_ratio"].split("/")[0]) /
               int(ticket["signed_ratio"].split("/")[1]))) < TOL,
              f"I_A={ia_star:g}, I_B={ib_star:g}, A/B={ratio_star:.10f}")
        result["tickets"].append(ticket_record)

    print()
    print("  同一原点只补一个数：两张票共用 x，联合可行集 = 两个命中集合的交集")
    joint = [x for x, ids in joint_matches.items() if len(ids) == 2]
    for x in X_CANDIDATES:
        print(f"    x={x}: 命中回单 {joint_matches[x] or '—'}")
    print(f"  整数许可域 {{1,2,3}} 内同时解释两张签票的共同 x = {joint or '空集'}")
    # 连续区间也核一遍：两个根分别落在端点 1 与 3
    root_t1 = raw_required_x(4, 3.0 / 7.0)
    root_t2 = raw_required_x(5, 2.0 / 7.0)
    continuous_joint = abs(root_t1 - root_t2) < 1e-12 and X_CONTINUOUS[0] <= root_t1 <= X_CONTINUOUS[1]
    check("连续区间 [1,3] 下两根仍不重合（根分别为 1 与 3）",
          abs(root_t1 - 1.0) < 1e-12 and abs(root_t2 - 3.0) < 1e-12,
          f"root_T1={root_t1:g}, root_T2={root_t2:g}")
    check("不存在单一共同补样（整数域交集为空）", joint == [])
    result["joint_x_integer"] = joint
    result["required_x_by_ticket"] = {"T1": root_t1, "T2": root_t2}

    # ------------------------------------------------------------------
    header("2. AB 口径：原生 get_ab_maggies 读回与口径隔离")
    print("  2a. 主 A/B 两只滤镜上，两份重开补样走原生 AB 归一：")
    ab_rows = []
    for ticket in TICKETS:
        s = ticket["interior_sum"]
        x_star = ticket["required_x"]
        flux = spectrum_values(s, x_star)
        maggie_a = ab_native_maggies(filter_a, flux, WAVELENGTH)
        maggie_b = ab_native_maggies(filter_b, flux, WAVELENGTH)
        direct_a = ab_maggies_direct_port(filter_a, flux, WAVELENGTH)
        direct_b = ab_maggies_direct_port(filter_b, flux, WAVELENGTH)
        ab_ratio = maggie_a / maggie_b
        mag_a = filter_a.get_ab_magnitude(flux, WAVELENGTH)
        mag_b = filter_b.get_ab_magnitude(flux, WAVELENGTH)
        check(f"{ticket['id']} A 滤镜 get_ab_maggies 与原生卷积/ab_zeropoint 单归一复算一致",
              np.isclose(maggie_a, direct_a, rtol=1e-12, atol=0))
        check(f"{ticket['id']} B 滤镜 get_ab_maggies 与原生卷积/ab_zeropoint 单归一复算一致",
              np.isclose(maggie_b, direct_b, rtol=1e-12, atol=0))
        check(f"{ticket['id']} get_ab_magnitude = -2.5log10(maggies)",
              np.isclose(mag_a, -2.5 * np.log10(maggie_a), rtol=1e-12)
              and np.isclose(mag_b, -2.5 * np.log10(maggie_b), rtol=1e-12))
        print(f"    {ticket['id']} 重开补样 x={x_star} F={flux.tolist()}")
        print(f"      m_A={maggie_a:.8e}  m_B={maggie_b:.8e}  (无量纲；题面通量为抽象整数值，"
              f"绝对值随默认通量尺度缩放)")
        print(f"      AB 跨滤镜比 m_A/m_B = {ab_ratio:.6f} ；对应 AB 星等 "
              f"m_A_Band={mag_a:.3f}, m_B_Band={mag_b:.3f}")
        print(f"      原卷积签票值 {ticket['signed_ratio']}={ticket['target']:.6f} "
              f"（原口径在 x={x_star} 精确命中）")
        ab_rows.append({"ticket": ticket["id"], "x": x_star, "maggies_A": maggie_a,
                        "maggies_B": maggie_b, "ab_ratio": ab_ratio,
                        "signed_target_raw": ticket["target"]})
        # 口径隔离：AB 比不得被用来“顶替”原卷积签票
        check(f"{ticket['id']} AB 原生比不等于其原卷积签票（不得单换口径）",
              abs(ab_ratio - ticket["target"]) > 1e-3,
              f"ab_ratio={ab_ratio:.4f} vs signed={ticket['target']:.4f}")
    result["ab_main"] = ab_rows

    print()
    print("  2b. AB 口径下反解签票所需 x（证明即便整张票改用 AB，也超出许可域 1..3）：")
    for ticket in TICKETS:
        s = ticket["interior_sum"]
        target = ticket["target"]
        ab_root = bisect_root(
            lambda xx: (ab_native_maggies(filter_a, spectrum_values(s, xx), WAVELENGTH)
                         / ab_native_maggies(filter_b, spectrum_values(s, xx), WAVELENGTH)),
            target, 0.0, float(s))
        in_range = ab_root is not None and X_CANDIDATES[0] <= ab_root <= X_CANDIDATES[-1]
        print(f"    {ticket['id']} S={s} 目标 {ticket['signed_ratio']}: AB 口径根 x={ab_root:.6f}"
              f"（许可 1..3 内？ {in_range}）")
        result.setdefault("ab_required_x", []).append(
            {"ticket": ticket["id"], "root": ab_root, "within_1_3": bool(in_range)})
        check(f"{ticket['id']} AB 换口径根不在许可补值域 [1,3]", not in_range,
              f"ab_root={ab_root:.6f}")

    # 非同零点的两只滤镜：波长原点不同、AB zeropoint 不同的独立 AB 对
    print()
    print("  2c. 非同零点双滤镜 AB 版试读（C 格点 [5000..5300]，D 格点 [6100..6400]，"
          "zeropoint 不同）：")
    wave_c = np.array([5000.0, 5100.0, 5200.0, 5300.0])
    wave_d = np.array([6100.0, 6200.0, 6300.0, 6400.0])
    filter_c = sf.FilterResponse(wave_c, RESP_A, dict(group_name="gsbab", band_name="C"))
    filter_d = sf.FilterResponse(wave_d, RESP_B, dict(group_name="gsbab", band_name="D"))
    zc = float(filter_c.ab_zeropoint.value)
    zd = float(filter_d.ab_zeropoint.value)
    print(f"    C.ab_zeropoint={zc:.6f}  D.ab_zeropoint={zd:.6f}  "
          f"非同零点: {not np.isclose(zc, zd)}")
    check("C/D 两只滤镜 AB 零点确实不同", not np.isclose(zc, zd))
    ab_pair_records = {"filters": {"C": {"wavelength": wave_c.tolist(), "response": list(RESP_A),
                                        "ab_zeropoint_value": zc},
                                  "D": {"wavelength": wave_d.tolist(), "response": list(RESP_B),
                                        "ab_zeropoint_value": zd}},
                       "spectra": []}
    flux_scale = 1e-17 * sf.default_flux_unit
    for ticket in TICKETS:
        s = ticket["interior_sum"]
        x_star = ticket["required_x"]
        shape = spectrum_values(s, x_star)
        flux_c = shape * flux_scale
        flux_d = shape * flux_scale
        m_c = float(filter_c.get_ab_maggies(flux_c, wave_c))
        m_d = float(filter_d.get_ab_maggies(flux_d, wave_d))
        direct_c = ab_maggies_direct_port(filter_c, flux_c, wave_c)
        direct_d = ab_maggies_direct_port(filter_d, flux_d, wave_d)
        mag_c = float(filter_c.get_ab_magnitude(flux_c, wave_c))
        mag_d = float(filter_d.get_ab_magnitude(flux_d, wave_d))
        rec = {"ticket": ticket["id"], "x": x_star, "shape": shape.tolist(),
               "maggies_C": m_c, "maggies_D": m_d, "magnitude_C": mag_c,
               "magnitude_D": mag_d, "readback_ok": bool(
                   np.isclose(m_c, direct_c, rtol=1e-10) and np.isclose(m_d, direct_d, rtol=1e-10)
                   and np.isfinite(m_c) and np.isfinite(m_d) and m_c > 0 and m_d > 0)}
        ab_pair_records["spectra"].append(rec)
        print(f"    {ticket['id']}（{ticket['spectrum']} 重开补样 x={x_star}，带单位通量 "
              f"{1e-17:.0e} 档）:")
        print(f"      C: maggies={m_c:.6e} 直读复算={direct_c:.6e} 星等={mag_c:.3f}")
        print(f"      D: maggies={m_d:.6e} 直读复算={direct_d:.6e} 星等={mag_d:.3f}")
        check(f"AB 对 {ticket['id']} 两份谱均能按本版原生归一化读回（C/D）", rec["readback_ok"])
    result["ab_pair"] = ab_pair_records
    print("    规则核对：以上跨滤镜 AB 比一律 m_C/m_D、m_A/m_B 直接相除；"
          "maggies 已由 get_ab_maggies 完成唯一一次 AB 零点归一，"
          "附卷未对任何已归一比值再除零点或二次归一。")

    # ------------------------------------------------------------------
    header("3. 位移档 × 两种口径：可能范围分列（不跨档合并）")
    print("  每个位移档 delta 独立成列；签票读口冻结在四点对齐档 delta=0。"
          "非零档仅作机制性范围扫描，不能用来挑选有利档位合并补样。")
    shift_records = []
    for delta in shifts:
        row = {"delta_band_shift": delta, "cells": []}
        print(f"\n  -- band_shift = {delta:+.4f}（lambda' = lambda/(1+delta)）--")
        for convention, label in [("raw", "原卷积/trapz(光子关)"), ("AB", "get_ab_maggies 原生")]:
            for ticket in TICKETS:
                s = ticket["interior_sum"]
                target = ticket["target"]
                per_x = []
                hit_x = []
                for x in X_CANDIDATES:
                    try:
                        ratio = shifted_cell_ratio(
                            filter_a, filter_b, delta, convention, s, x)
                    except Exception as exc:  # 位移后覆盖/插值异常如实记录
                        ratio = None
                        err = f"{type(exc).__name__}: {exc}"
                    else:
                        err = None
                    hit = ratio is not None and abs(ratio - target) < 1e-8
                    if hit:
                        hit_x.append(x)
                    per_x.append({"x": x, "ratio": ratio, "hit": hit, "error": err})
                    ratio_txt = "None" if ratio is None else f"{ratio:.6f}"
                    print(f"    [{label}] {ticket['id']} S={s} 签={ticket['signed_ratio']} "
                          f"x={x}: r={ratio_txt} {'<== 命中' if hit else ''}"
                          + (f"  ERROR {err}" if err else ""))
                row["cells"].append({"convention": convention, "ticket": ticket["id"],
                                     "interior_sum": s, "target": target,
                                     "hit_x_in_1_3": hit_x, "per_x": per_x})
        shift_records.append(row)
    result["shift_matrix"] = shift_records

    delta0_row = next((r for r in shift_records if abs(r["delta_band_shift"]) < 1e-12), None)
    if delta0_row is not None:
        raw_hits = {cell["ticket"]: cell["hit_x_in_1_3"]
                    for cell in delta0_row["cells"] if cell["convention"] == "raw"}
        check("delta=0 原口径档：T1 仅命中 x=1、T2 仅命中 x=3",
              raw_hits.get("T1") == [1] and raw_hits.get("T2") == [3],
              f"raw_hits={raw_hits}")

    # ------------------------------------------------------------------
    header("4. 分母为零的谱：单列分支")
    zero_cases = [
        ("all-zero 谱", np.array([0.0, 0.0, 0.0, 0.0])),
        ("仅两端点有通量（两端点响应皆 0）", np.array([1.0, 0.0, 0.0, 1.0])),
    ]
    for name, flux in zero_cases:
        ia, ib, ratio = raw_convolution(filter_a, filter_b, flux)
        m_a = ab_native_maggies(filter_a, flux, WAVELENGTH)
        m_b = ab_native_maggies(filter_b, flux, WAVELENGTH)
        denominator_zero = (ib == 0) or not np.isfinite(ib)
        ab_ratio = (m_a / m_b) if m_b != 0 else None
        rec = {"case": name, "flux": flux.tolist(), "I_A": ia, "I_B": ib,
               "raw_A_over_B": ratio if np.isfinite(ratio) else None,
               "maggies_A": m_a, "maggies_B": m_b, "ab_A_over_B": ab_ratio,
               "denominator_zero": bool(denominator_zero)}
        result["zero_denominator"].append(rec)
        print(f"  谱例「{name}」F={flux.tolist()}")
        print(f"    原卷积 I_A={ia:g} I_B={ib:g} -> A/B "
              f"{'分母为零，比值无定义，单列' if denominator_zero else f'{ratio:.6f}'}")
        print(f"    AB maggies m_A={m_a:g} m_B={m_b:g} -> AB 比 "
              f"{'0/0 无定义，单列' if ab_ratio is None else f'{ab_ratio:.6f}'}")
        check(f"零分母分支被识别并单列：{name}", denominator_zero)

    # 两张指定签票谱的分母必须非零（它们不在零分母清单内）
    for ticket in TICKETS:
        flux = spectrum_values(ticket["interior_sum"], ticket["required_x"])
        _, ib, _ = raw_convolution(filter_a, filter_b, flux)
        check(f"{ticket['id']} 指定补样 B 卷积分母非零（{ib:g}）", ib != 0 and np.isfinite(ib))

    # ------------------------------------------------------------------
    header("5. 给档案员的结论")
    verdict = {
        "joint_supplement_exists": False,
        "shared_origin": "四个等距波长点的第一个中间点 lambda1（题面 x；本实现 "
                         f"{WAVELENGTH[1]:g} Angstrom，间距 {SPACING:g} Angstrom；"
                         "绝对位置/间距不影响原卷积比结论）",
        "conflict_tickets": [
            {"ticket": "T1", "spectrum": "S1", "interior_sum": 4,
             "signed_ratio": "A/B=3/7", "required_shared_x": 1,
             "reopened_supplement_flux": spectrum_values(4, 1).tolist()},
            {"ticket": "T2", "spectrum": "S2", "interior_sum": 5,
             "signed_ratio": "A/B=2/7", "required_shared_x": 3,
             "reopened_supplement_flux": spectrum_values(5, 3).tolist()},
        ],
        "explanation": "同一原探测点只能补一个数 x；原卷积梯形读口下两张签票分别"
                       "把 x 钉在 1 与 3，许可域 {1,2,3}（连续 [1,3] 亦然）无交集。"
                       "两份可分别重开（各自补样成立），但不能合在同一份补样里同时解释回单。"
                       "AB 原生口径是另一套出数口径（光子加权 + 各自 AB 零点归一），"
                       "其反解根 x≈3.35 与 x≈4.49 均不在许可域，且不得对单份谱换用口径。",
    }
    result["verdict"] = verdict
    print("  未找到能同时解释两张指定回单的单一实有补样。")
    print(f"  冲突用到的原点: {verdict['shared_origin']}")
    print("  冲突签票:")
    for item in verdict["conflict_tickets"]:
        print(f"    - {item['ticket']}（{item['spectrum']}，中间点合计 "
              f"{item['interior_sum']}）签 {item['signed_ratio']}，"
              f"要求共用原点补值 x={item['required_shared_x']}，"
              f"重开补样四点谱 F={item['reopened_supplement_flux']}")
    print("  处置: T1、T2 分别按各自重开补样归档并标注口径；共用原点的单一补数"
          "在现有签票与许可范围内不存在，需档案员退回核对归档列标签或位移档位记录。")

    out_path = Path(__file__).resolve().parent / "reconciliation_result.json"
    out_path.write_text(json.dumps(result, ensure_ascii=False, indent=2,
                                   default=lambda obj: float(obj) if isinstance(obj, np.floating)
                                   else obj.item() if isinstance(obj, np.integer)
                                   else str(obj)),
                        encoding="utf-8")
    print()
    print(f"  机器可读结果已写入: {out_path}")

    header("自检汇总")
    if checks_failed:
        print(f"  {len(checks_failed)} 项读口/事实自检失败: {checks_failed}")
        return 1
    print(f"  全部 {len(result['checks'])} 项自检通过；冲突结论"
          "（无单一共同补样，原点 x 要求 1 与 3）已由 speclite 原有读口复现。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

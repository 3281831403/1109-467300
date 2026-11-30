"""容量曲线仪表回单的区间核对入口。

测点横坐标 x = (0, 1, 2, 3, 4)，原始读数线
    y = (0, 5-p, 7+q, 8+p, 9+3p)
许可系数范围（按登记的确切数值比较，边界含等号）：
    0 <= p <= 1,  -1/2 <= q <= 1/2
判定方式固定为 KneeLocator(S=1, curve="concave", direction="increasing",
interp_method="interp1d", online=False)，即离线方式返回第一个拐点，
无拐点时返回 None。

全部比较用 fractions.Fraction 完成：登记值是有限小数时必须以 str/int/
Fraction 传入（例如 "0.225"），禁止传 float，避免二进制 ULP 把等号界线
判反（0.1 与 0.225 恰好满足 p+4q=1 时 float 会错判成档位 1）。

分区凭据（结论只可能是档位 1、档位 2、无拐点三种）：
  L1: p = 1/5
  L2: p + 4q = 1
  L3: 4q = 9p - 1
  档位 1（A）：p < 1/5 且 p + 4q < 1
  档位 2（B）：p + 4q >= 1 且 4q > 9p - 1
  无拐点（C）：其余许可点
"""

from __future__ import annotations

import argparse
from fractions import Fraction
from typing import Dict, List, Optional, Sequence, Tuple, Union

Number = Union[int, str, Fraction]

X: Tuple[int, int, int, int, int] = (0, 1, 2, 3, 4)
S = 1
P_BOUNDS: Tuple[Fraction, Fraction] = (Fraction(0), Fraction(1))
Q_BOUNDS: Tuple[Fraction, Fraction] = (Fraction(-1, 2), Fraction(1, 2))

L1_P = Fraction(1, 5)


def _as_fraction(value: Number) -> Fraction:
    if isinstance(value, Fraction):
        return value
    if isinstance(value, int):
        return Fraction(value)
    if isinstance(value, float):
        raise TypeError(
            "有限小数按登记的确切值比较，请用 str/int/Fraction 传入"
            "（例如 '0.225' 而不是 0.225），不要使用 float"
        )
    return Fraction(value)


def curve_points(p: Number, q: Number) -> Tuple[Fraction, ...]:
    """返回许可系数 (p, q) 对应的五条原始读数。"""
    p = _as_fraction(p)
    q = _as_fraction(q)
    return (
        Fraction(0),
        5 - p,
        7 + q,
        8 + p,
        9 + 3 * p,
    )


def validate_coefficients(p: Number, q: Number) -> Tuple[Fraction, Fraction]:
    p = _as_fraction(p)
    q = _as_fraction(q)
    if not P_BOUNDS[0] <= p <= P_BOUNDS[1]:
        raise ValueError(f"p={p} 超出许可范围 [0, 1]")
    if not Q_BOUNDS[0] <= q <= Q_BOUNDS[1]:
        raise ValueError(f"q={q} 超出许可范围 [-1/2, 1/2]")
    return p, q


def locate_knee_exact(p: Number, q: Number) -> Optional[int]:
    """KneeLocator(concave/increasing/interp1d, 离线, S=1) 的精确分数复刻。

    逐步照搬 knee_locator.KneeLocator.find_knee：归一化 -> 差曲线 ->
    argrelextrema(>= / <=) 取局部极值 -> 阈值 Tmx = 极大值 - S*平均步长
    -> 离线遍历时第一个严格下穿阈值即返回对应原曲线 x，否则 None。
    """
    p, q = validate_coefficients(p, q)
    y = curve_points(p, q)
    y_min, y_max = min(y), max(y)
    y_range = y_max - y_min
    x_normalized = [Fraction(i, 4) for i in range(5)]
    y_normalized = [(value - y_min) / y_range for value in y]
    difference = [yn - xn for yn, xn in zip(y_normalized, x_normalized)]

    maxima: List[int] = []
    minima: List[int] = []
    for i in range(5):
        neighbors = [j for j in (i - 1, i + 1) if 0 <= j < 5]
        if all(difference[i] >= difference[j] for j in neighbors):
            maxima.append(i)
        if all(difference[i] <= difference[j] for j in neighbors):
            minima.append(i)
    if not maxima:
        return None

    step = x_normalized[1] - x_normalized[0]
    thresholds = [difference[i] - S * step for i in maxima]

    maxima_threshold_index = 0
    detection_active = True
    threshold: Fraction = Fraction(0)
    threshold_index = 0
    for i in range(5):
        if i < maxima[0]:
            continue
        if i == len(difference) - 1:
            break
        if i in maxima:
            threshold = thresholds[maxima_threshold_index]
            threshold_index = i
            maxima_threshold_index += 1
            detection_active = True
        if i in minima:
            threshold = Fraction(0)
            detection_active = False
        j = i + 1
        if detection_active and difference[j] < threshold:
            return X[threshold_index]
    return None


def classify(p: Number, q: Number) -> Optional[int]:
    """闭式分区判定，返回 1、2 或 None（无拐点）。"""
    p, q = validate_coefficients(p, q)
    if p < L1_P and p + 4 * q < 1:
        return 1
    if p + 4 * q >= 1 and 4 * q > 9 * p - 1:
        return 2
    return None


def check_pair(p: Number, q: Number) -> Dict[str, object]:
    """落表前的单点核对入口，附区域凭据与触发位置。"""
    p, q = validate_coefficients(p, q)
    gear = classify(p, q)
    exact_knee = locate_knee_exact(p, q)
    y = curve_points(p, q)
    boundary_flags = {
        "on_L1_p=1/5": p == L1_P,
        "on_L2_p+4q=1": p + 4 * q == 1,
        "on_L3_4q=9p-1": 4 * q == 9 * p - 1,
        "on_p_bound": p in P_BOUNDS,
        "on_q_bound": q in Q_BOUNDS,
    }
    if gear == 1:
        evidence = "差曲线唯一极大在原曲线 x=1，Tmx>0，遍历到末端前严格下穿"
    elif gear == 2:
        evidence = "差曲线胜出极大在原曲线 x=2（含 x=1、x=2 并列时取后者），Tmx>0"
    else:
        evidence = "所有极大值阈值 Tmx<=0，末端差曲线为 0 不满足严格小于；或检测在局部极小处被关闭"
    return {
        "p": p,
        "q": q,
        "gear": gear,
        "knee_x": exact_knee,
        "curve_y": y,
        "inequalities": {
            "p<1/5": p < L1_P,
            "p+4q<1": p + 4 * q < 1,
            "p+4q>=1": p + 4 * q >= 1,
            "4q>9p-1": 4 * q > 9 * p - 1,
        },
        "boundary_flags": boundary_flags,
        "evidence": evidence,
    }


REGION_CREDENTIALS: Tuple[Dict[str, object], ...] = (
    {
        "conclusion": 1,
        "region": "A: p<1/5 且 p+4q<1",
        "witness": (Fraction(0), Fraction(0)),
        "witness_curve": curve_points(0, 0),
        "knee_x": 1,
        "trigger": "x=1 为差曲线极大，阈值 Tmx=1/18>0，x=4 处差曲线 0 严格下穿，拐点落在原曲线 x=1",
    },
    {
        "conclusion": 2,
        "region": "B2: p+4q>1 且 4q>9p-1（x=2 为唯一极大）",
        "witness": (Fraction(0), Fraction(1, 2)),
        "witness_curve": curve_points(0, Fraction(1, 2)),
        "knee_x": 2,
        "trigger": "x=2 为差曲线唯一极大，Tmx=1/12>0，末端严格下穿，拐点落在原曲线 x=2",
    },
    {
        "conclusion": 2,
        "region": "B1: p+4q=1 且 p<1/5（x=1、x=2 差曲线等高，按原判断顺序取后者）",
        "witness": (Fraction(0), Fraction(1, 4)),
        "witness_curve": curve_points(0, Fraction(1, 4)),
        "knee_x": 2,
        "trigger": "argrelextrema(>=) 把 x=1、x=2 都记为极大，遍历到 x=2 时刷新阈值点，拐点取原曲线 x=2",
    },
    {
        "conclusion": None,
        "region": "C1: p=1/5 且 p+4q<=1（L1 界线上，阈值被步长吃光）",
        "witness": (Fraction(1, 5), Fraction(0)),
        "witness_curve": curve_points(Fraction(1, 5), 0),
        "knee_x": None,
        "trigger": "x=1 极大处 Tmx=0，末端差曲线 0 不满足严格小于，无触发位置，无拐点",
    },
    {
        "conclusion": None,
        "region": "C2: 4q<=9p-1（L3 界线上及其上方，阈值非正或检测被关闭）",
        "witness": (Fraction(3, 10), Fraction(17, 40)),
        "witness_curve": curve_points(Fraction(3, 10), Fraction(17, 40)),
        "knee_x": None,
        "trigger": "该点在 L3 上，x=2 极大处 Tmx=0，末端 0 不下穿；更上方如 (1, 1/2) 阈值为负且在 x=3 局部极小处关闭检测",
    },
)


BOUNDARY_LEDGER: Tuple[Dict[str, object], ...] = (
    {
        "line": "L1: p=1/5",
        "segment": "q ∈ [-1/2, 1/5)",
        "on_line": None,
        "west_side_p<1/5": 1,
        "east_side_p>1/5": None,
    },
    {
        "line": "L1: p=1/5",
        "segment": "q = 1/5（与 L2 相交）",
        "on_line": None,
        "west_side_p<1/5": 1,
        "east_side_p>1/5": None,
    },
    {
        "line": "L1: p=1/5",
        "segment": "q ∈ (1/5, 1/2]",
        "on_line": 2,
        "west_side_p<1/5": 2,
        "east_side_p>1/5": 2,
    },
    {
        "line": "L2: p+4q=1",
        "segment": "p ∈ [0, 1/5)",
        "on_line": 2,
        "below_q_smaller": 1,
        "above_q_larger": 2,
    },
    {
        "line": "L2: p+4q=1",
        "segment": "p = 1/5（与 L1 相交）",
        "on_line": None,
        "below_q_smaller": 1,
        "above_q_larger": 2,
    },
    {
        "line": "L3: 4q=9p-1",
        "segment": "p ∈ [1/5, 1/3]",
        "on_line": None,
        "below_q_smaller": None,
        "above_q_larger": 2,
    },
    {
        "line": "外边界 q=1/2",
        "segment": "p ∈ [0, 1/3) 档位 2；p ∈ [1/3, 1] 无拐点（p=1/3 落在 L3）",
        "on_line": "mixed",
    },
    {
        "line": "外边界 q=-1/2",
        "segment": "p ∈ [0, 1/5) 档位 1；p ∈ [1/5, 1] 无拐点（p=1/5 落在 L1）",
        "on_line": "mixed",
    },
    {
        "line": "外边界 p=0",
        "segment": "q ∈ [-1/2, 1/4) 档位 1；q=1/4 落在 L2 起档位 2；q ∈ (1/4, 1/2] 档位 2",
        "on_line": "mixed",
    },
    {
        "line": "外边界 p=1",
        "segment": "q ∈ [-1/2, 1/2] 全部无拐点",
        "on_line": None,
    },
)


def boundary_report() -> Tuple[Dict[str, object], ...]:
    """返回边线档位台账，供修订员逐线复核。"""
    return BOUNDARY_LEDGER


def _format_fraction(value: Fraction) -> str:
    return str(value)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="容量曲线回单区间核对：KneeLocator(concave/increasing/interp1d, 离线, S=1)"
    )
    parser.add_argument("p", nargs="?", help="校准量 p，有限小数按登记字符串传入，如 0.2")
    parser.add_argument("q", nargs="?", help="校准量 q，有限小数按登记字符串传入，如 0.225")
    args = parser.parse_args(argv)

    if args.p is None or args.q is None:
        for item in REGION_CREDENTIALS:
            witness = item["witness"]
            print(
                f"结论={item['conclusion']}  区域={item['region']}  "
                f"许可凭据系数=({_format_fraction(witness[0])}, {_format_fraction(witness[1])})  "
                f"拐点x={item['knee_x']}"
            )
        print("\n边线台账：")
        for item in BOUNDARY_LEDGER:
            print(f"{item['line']}  {item['segment']}")
        return 0

    report = check_pair(args.p, args.q)
    print(f"p={report['p']}  q={report['q']}")
    print(f"原曲线 y={tuple(str(v) for v in report['curve_y'])}")
    print(f"档位={report['gear']}  拐点 x={report['knee_x']}")
    print(f"界线标记={report['boundary_flags']}")
    print(f"凭据={report['evidence']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

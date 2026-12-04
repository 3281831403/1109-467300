#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
GSB1109-PERSONAL-59505 复检工单：旧报警票能否出自同一次 ADTK 训练
=================================================================

用工作区内的本机原库 ADTK 0.6.2（src/adtk，钉版运行时 .venv：
Python 3.11 + pandas 1.5.3 + numpy 1.26.4）原样复放：

  * DoubleRollingAggregate(window=1, agg="mean", diff="diff", center=True)
    —— 等间隔完整小窗、左右两边算术平均的有符号差；window=1 时库实现
       给出的特征行恰为相邻单点“后减前”。
  * QuantileAD(low=None, high=q)
    —— 只取高阈值；abs_high_ = pandas Series.quantile(q)（默认 linear
       插值），报警判定为严格  s > abs_high_（等号不报警；NaN 标签为 NaN）。

题面给定原采样顺次为 [0, x, 10, 20, 24]，x 为整数 0..10；
相邻差为 [x, 10-x, 10, 4]。

运行：
    .venv/bin/python replay/replay_gsb1109.py
产物：
    replay/replay_results.json   全部表格与结论（机器可读）
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
WORKSPACE = HERE.parent
SRC = WORKSPACE / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

# 钉版 venv 未安装 ADTK 导入链上的重型可选依赖；仅在缺失时注入导入桩，
# 桩只满足无关类（季节分解/回归/绘图）的导入期引用，不触碰本脚本执行的
# 任何 ADTK 数值代码。
def _third_party_ready() -> bool:
    for name in ("statsmodels", "scipy", "sklearn", "matplotlib", "tabulate"):
        try:
            __import__(name)
        except Exception:
            return False
    return True


if not _third_party_ready():
    sys.path.insert(0, str(HERE))
    from adtk_shims import install_shims  # noqa: E402

    install_shims()

from adtk import __version__ as ADTK_VERSION  # noqa: E402
from adtk.transformer import DoubleRollingAggregate  # noqa: E402
from adtk.detector import QuantileAD  # noqa: E402

BASE_TIME = pd.Timestamp("2026-12-05 00:00:00")
FREQ = "h"
X_LO, X_HI = 0, 10
ORIGIN_FIXED = [0, None, 10, 20, 24]  # 第 2 个原点读数为未知整数 x

# 两张原票：题面给出的复现特征值；工单对象是“旧报警票”，故留存标签均为报警。
TICKETS = [("T6", 6.0), ("T8", 8.0)]
RECORDED_ALARM = True

CHECK_LIST = []
RESULTS = {"environment": {}, "tables": {}, "conclusions": {}, "checks": []}


def record_check(name: str, passed: bool, detail: str) -> bool:
    CHECK_LIST.append({"name": name, "passed": bool(passed), "detail": detail})
    RESULTS["checks"].append(
        {"name": name, "passed": bool(passed), "detail": detail}
    )
    flag = "PASS" if passed else "FAIL"
    print(f"  [{flag}] {name} :: {detail}")
    return passed


def py_scalar(value):
    if value is None:
        return None
    if isinstance(value, (np.bool_, bool)):
        return bool(value)
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (np.floating, float)):
        f = float(value)
        return None if np.isnan(f) else f
    if isinstance(value, float) and np.isnan(value):
        return None
    return value


def label_word(label) -> str:
    if label is None or (isinstance(label, float) and np.isnan(label)):
        return "缺失(NaN)"
    return "报警" if bool(label) else "正常(等号/低于界)"


def raw_series(x: int, dtype=np.int64) -> pd.Series:
    values = [ORIGIN_FIXED[0], x, ORIGIN_FIXED[2], ORIGIN_FIXED[3], ORIGIN_FIXED[4]]
    index = pd.date_range(BASE_TIME, periods=len(values), freq=FREQ)
    return pd.Series(values, index=index, dtype=dtype, name="origin_reading")


def ticket_series(features=(6.0, 8.0)) -> pd.Series:
    index = pd.date_range(BASE_TIME + pd.Timedelta(days=1), periods=len(features), freq=FREQ)
    return pd.Series(list(features), index=index, dtype=float, name="ticket_feature")


def fit_high(selected: pd.Series, q: float) -> QuantileAD:
    detector = QuantileAD(low=None, high=q)
    detector.fit(selected)
    return detector


def detect_labels(detector: QuantileAD, features) -> list:
    ts = ticket_series(tuple(float(v) for v in features))
    predicted = detector.detect(ts)
    out = []
    for value in predicted.values:
        if pd.isna(value):
            out.append(None)
        else:
            out.append(bool(value))
    return out


def eq_positions(threshold: float, features) -> list:
    return [f for f in features if f == threshold]


def section(title: str) -> None:
    print("\n" + "=" * 78)
    print(title)
    print("=" * 78)


# ---------------------------------------------------------------------------
# 0. 环境
# ---------------------------------------------------------------------------
section("0. 本机原库环境")
import adtk  # noqa: E402

env = {
    "python": sys.version.split()[0],
    "executable": sys.executable,
    "adtk_version": ADTK_VERSION,
    "adtk_file": adtk.__file__,
    "pandas": pd.__version__,
    "numpy": np.__version__,
    "window": "DoubleRollingAggregate(window=1, agg='mean', diff='diff', center=True)",
    "detector": "QuantileAD(low=None, high=q); threshold=Series.quantile(q), flag=feature>threshold",
}
RESULTS["environment"] = env
for key, value in env.items():
    print(f"  {key}: {value}")

DR_W1 = DoubleRollingAggregate(window=1, agg="mean", diff="diff", center=True)
DR_W2 = DoubleRollingAggregate(window=2, agg="mean", diff="diff", center=True)
DR_W3 = DoubleRollingAggregate(window=3, agg="mean", diff="diff", center=True)

# ---------------------------------------------------------------------------
# 1. 主特征复现：window=1 两边算术平均有符号差 == 相邻后减前
# ---------------------------------------------------------------------------
section("1. 主特征复现（等间隔完整小窗 w=1，两边均值的有符号差）")
w1_table = []
all_match = True
for x in range(X_LO, X_HI + 1):
    raw_int = raw_series(x)
    feat = DR_W1.transform(raw_int)  # 整数原读数 -> 库内 rolling mean 得 float
    got = [None if pd.isna(v) else float(v) for v in feat.values]
    expected = [None, float(x), float(10 - x), 10.0, 4.0]
    match = got == expected
    all_match &= match
    w1_table.append({"x": x, "raw": [0, x, 10, 20, 24], "feature_F": got, "match": match})
    print(
        f"  x={x:2d}  原读数={[0, x, 10, 20, 24]}  "
        f"F=[{', '.join('NaN' if v is None else f'{v:g}' for v in got)}]"
        f"  {'OK' if match else 'MISMATCH'}"
    )
RESULTS["tables"]["w1_features"] = w1_table
record_check(
    "w=1 DoubleRolling 特征逐 x 等于相邻差 [NaN, x, 10-x, 10, 4]",
    all_match,
    "11 个整数 x 全部与库输出一致；首行因左侧无完整窗为 NaN（min_periods=window=1 语义）",
)

# 两侧窗口中间量（x=5），证明“窗口借点”的精确成员
x_demo = 5
raw5 = raw_series(x_demo)
from adtk.transformer import RollingAggregate  # noqa: E402

left_side = RollingAggregate(
    agg="mean", agg_params={}, window=1, min_periods=None, center=False
).transform(raw5.shift(1))
right_side = RollingAggregate(
    agg="mean", agg_params={}, window=1, min_periods=None, center=False
).transform(raw5.iloc[::-1]).iloc[::-1]
print(f"  x=5 两侧均值中间量：left={[None if pd.isna(v) else float(v) for v in left_side.values]}")
print(f"                     right={[float(v) for v in right_side.values]}")
print("  => 特征行 i = right_mean(=原点 i) - left_mean(=原点 i-1)，即后减前。")

# ---------------------------------------------------------------------------
# 2. 第一套训练 T1 = 前三个差 [x, 10-x, 10]：真实结算
# ---------------------------------------------------------------------------
section("2. 第一套训练 T1=[x, 10-x, 10] 的库内真实结算")
t1_rows = []
for q in (1.0, 0.5):
    print(f"  -- QuantileAD(high={q}) --")
    for x in range(X_LO, X_HI + 1):
        feat = DR_W1.transform(raw_series(x))
        train_t1 = feat.iloc[[1, 2, 3]]  # 实际选的行：前三个差
        det = fit_high(train_t1, q)
        h = float(det.abs_high_)
        lab6, lab8 = detect_labels(det, (6.0, 8.0))
        train_labels = [None if pd.isna(v) else bool(v) for v in det.detect(train_t1).values]
        t1_rows.append(
            {
                "q": q, "x": x, "train": [float(v) for v in train_t1.values],
                "threshold": h, "label_T6": lab6, "label_T8": lab8,
                "train_row_labels": train_labels,
            }
        )
        print(
            f"   x={x:2d} train={[f'{v:g}' for v in train_t1.values]} "
            f"H={h:g}  T6={label_word(lab6)} T8={label_word(lab8)} "
            f"训练行自身标签={['N' if v is None else ('A' if v else 'n') for v in train_labels]}"
        )
RESULTS["tables"]["T1"] = t1_rows

h_t1_q1 = {r["x"]: r["threshold"] for r in t1_rows if r["q"] == 1.0}
h_t1_q05 = {r["x"]: r["threshold"] for r in t1_rows if r["q"] == 0.5}
record_check(
    "T1 q=1 高界恒为 10（第三个训练号固定为 10，且 x、10-x<=10）",
    all(abs(h_t1_q1[x] - 10.0) < 1e-12 for x in range(11)),
    "H_T1(q=1)=max(x,10-x,10)=10.0；两张票 6、8 均严格小于界 -> 全部不报警",
)
feas_t1_q1 = [r["x"] for r in t1_rows if r["q"] == 1.0 and r["label_T6"] and r["label_T8"]]
record_check(
    "T1 q=1 无法解释两张旧报警票（留存标签均为报警）",
    feas_t1_q1 == [],
    f"能让 (T6,T8) 同时复现报警的 x 集合={feas_t1_q1}；失配来自训练行选择/阈值设定，不是段合计与范围冲突",
)
feas_t1_q05 = [r["x"] for r in t1_rows if r["q"] == 0.5 and r["label_T6"] and r["label_T8"]]
record_check(
    "T1 q=0.5 下两张报警票仅在 x=5 同时过界（中位数界=max(x,10-x)=5）",
    feas_t1_q05 == [5],
    f"可行 x 集合={feas_t1_q05}；T6 仅 x=5 报警，T8 在 x=3..7 报警，交集为 {{5}}",
)
eq_t1_q05_6 = [x for x in range(11) if h_t1_q05[x] == 6.0]
eq_t1_q05_8 = [x for x in range(11) if h_t1_q05[x] == 8.0]
print(f"  等号位置(T1 q=0.5)：T6=H 在 x={eq_t1_q05_6}（严格>判否，不报警）；"
      f"T8=H 在 x={eq_t1_q05_8}")

# ---------------------------------------------------------------------------
# 3. 第二套训练 T2 = [x, 10-x, 4]，q=1：核心联合可行性
# ---------------------------------------------------------------------------
section("3. 第二套训练 T2=[x, 10-x, 4]，QuantileAD(high=1)")
t2_rows = []
pair_matrix = {}
for x in range(X_LO, X_HI + 1):
    feat = DR_W1.transform(raw_series(x))
    train_t2 = feat.iloc[[1, 2, 4]]  # 第三个训练号换成最后一个差 4
    det = fit_high(train_t2, 1.0)
    h = float(det.abs_high_)
    lab6, lab8 = detect_labels(det, (6.0, 8.0))
    train_labels = [None if pd.isna(v) else bool(v) for v in det.detect(train_t2).values]
    pair = (lab6, lab8)
    pair_matrix[x] = pair
    t2_rows.append(
        {
            "x": x, "train": [float(v) for v in train_t2.values],
            "threshold_q1": h, "label_T6": lab6, "label_T8": lab8,
            "pair": [lab6, lab8], "train_row_labels": train_labels,
        }
    )
    print(
        f"  x={x:2d} train={[f'{v:g}' for v in train_t2.values]} H={h:g}  "
        f"T6(feat=6)={label_word(lab6):>12}  T8(feat=8)={label_word(lab8):>12}  "
        f"联合=({int(lab6) if lab6 is not None else 'NaN'},{int(lab8) if lab8 is not None else 'NaN'})"
    )
RESULTS["tables"]["T2_q1"] = t2_rows

t6_alarm_x = [x for x in range(11) if pair_matrix[x][0] is True]
t8_normal_x = [x for x in range(11) if pair_matrix[x][1] is False]
combo_6alarm_8normal = [x for x in range(11) if pair_matrix[x][0] is True and pair_matrix[x][1] is False]
both_alarm_x = [x for x in range(11) if pair_matrix[x][0] is True and pair_matrix[x][1] is True]
print(f"\n  T6(特征6) 可报警的 x            = {t6_alarm_x}")
print(f"  T8(特征8) 可不报警的 x          = {t8_normal_x}")
print(f"  组合 (T6报警 且 T8不报警) 的 x   = {combo_6alarm_8normal}")
print(f"  两张旧报警票 (都应报警) 的共同 x = {both_alarm_x}")
record_check(
    "T2 q=1：特征6 的票可以报警，且仅在 x=5（H=max(x,10-x,4)=5，6>5）",
    t6_alarm_x == [5],
    f"集合={t6_alarm_x}",
)
record_check(
    "T2 q=1：特征8 的票可以不报警（含等号 x=2,8 与低于界 x=0,1,9,10）",
    set(t8_normal_x) == {0, 1, 2, 8, 9, 10},
    f"集合={t8_normal_x}；x=2/8 时 H=8 与特征严格相等，QuantileAD 用严格 > 故不报警",
)
record_check(
    "T2 q=1：(特征6报警, 特征8不报警) 两张一起不可能出自同一次训练",
    combo_6alarm_8normal == [],
    "两个标签约束的 x 集合不相交：{5} ∩ {0,1,2,8,9,10} = ∅",
)
record_check(
    "T2 q=1：两张旧报警票(留存标签均报警)可出自同一份训练的唯一整数历史 x=5",
    both_alarm_x == [5],
    "x=5 时 T2=[5,5,4]，库拟合 abs_high_=5.0；6>5、8>5 均报警，与两张报警票留存标签一致",
)
eq6_t2 = [r["x"] for r in t2_rows if r["threshold_q1"] == 6.0]
eq8_t2 = [r["x"] for r in t2_rows if r["threshold_q1"] == 8.0]
print(f"  等号位置(T2 q=1)：特征6=H 在 x={eq6_t2}（x=4,6 时 H=6）；"
      f"特征8=H 在 x={eq8_t2}（x=2,8 时 H=8）；等号一律判正常。")
RESULTS["conclusions"]["T2"] = {
    "T6_alarm_x": t6_alarm_x,
    "T8_normal_x": t8_normal_x,
    "combo_T6alarm_T8normal_x": combo_6alarm_8normal,
    "both_alarm_feasible_x": both_alarm_x,
    "equality_T6_threshold_x": eq6_t2,
    "equality_T8_threshold_x": eq8_t2,
}

# 解析约束法（不逐码试 32 位范围）：共同报警要求 6 > H 且 8 > H，强约束为
# 6 > max(x,10-x,4)。整数域下等价于 max(x,10-x) <= 5，而 max(x,10-x) >= 5，
# 故 max(x,10-x)=5 => x=5。
# 宽范围时同样由极值不等式直接求解（不扫描 2^32 个码）；这里仅在题面
# 明确给定的小整数域 0..10 上枚举复核该唯一解。
analytic_x = [
    x
    for x in range(X_LO, X_HI + 1)
    if max(x, 10 - x, 4) < 6 and max(x, 10 - x, 4) < 8
]
record_check(
    "宽范围方法学：用线性/极值不等式直接钉住 x=5，无需枚举整个 32 位范围",
    analytic_x == [5],
    "6>H2(x)（整数严格）=> max(x,10-x,4)≤5；又 max(x,10-x)≥5 => x=5",
)

# ---------------------------------------------------------------------------
# 4. 反事实：剔走所有借过 x 的训练项，仅剩差 4 重训 T3=[4]
# ---------------------------------------------------------------------------
section("4. 剔除所有借过 x 的训练项后，用剩下的 [4] 重训（q=1）")
t3_rows = []
for x in range(X_LO, X_HI + 1):
    det = fit_high(pd.Series([4.0], index=pd.date_range(BASE_TIME, periods=1, freq=FREQ)), 1.0)
    h = float(det.abs_high_)
    lab6, lab8 = detect_labels(det, (6.0, 8.0))
    t3_rows.append({"x": x, "train": [4.0], "threshold_q1": h, "label_T6": lab6, "label_T8": lab8})
print(f"  QuantileAD(high=1).fit([4]) -> abs_high_ = {t3_rows[0]['threshold_q1']!r}（单值 q=1 即最大值）")
print(f"  T6(6>4)={label_word(t3_rows[0]['label_T6'])}；T8(8>4)={label_word(t3_rows[0]['label_T8'])}；与 x 无关")
RESULTS["tables"]["T3_4"] = t3_rows
record_check(
    "T3=[4] q=1：实际阈值 4.0，特征 6 与 8 都过高界（两张都报警）",
    all(r["threshold_q1"] == 4.0 and r["label_T6"] is True and r["label_T8"] is True for r in t3_rows),
    "借 x 的两项 [x,10-x] 被剔后，训练只剩最后一个差 4；6>4 且 8>4",
)

# T2 q=0.5 补充表（题面指定 q=0.5 用于多点窗；这里一并给出单点训练的对照）
section("5. 对照：单点训练 T1/T2 在 q=0.5 下的库内结算与等号")
t2_q05 = []
for x in range(X_LO, X_HI + 1):
    feat = DR_W1.transform(raw_series(x))
    train_t2 = feat.iloc[[1, 2, 4]]
    det = fit_high(train_t2, 0.5)
    h = float(det.abs_high_)
    lab6, lab8 = detect_labels(det, (6.0, 8.0))
    t2_q05.append({"x": x, "threshold_q05": h, "label_T6": lab6, "label_T8": lab8})
    print(f"  x={x:2d} T2 q=0.5 H={h:g}  T6={label_word(lab6)} T8={label_word(lab8)}")
RESULTS["tables"]["T2_q05"] = t2_q05
record_check(
    "T2 q=0.5：三值中位数界 x≠5 时为 4、x=5 时为 5；6、8 对所有 x 都过界",
    all(r["label_T6"] is True and r["label_T8"] is True for r in t2_q05),
    "pandas linear 对 3 点 q=0.5 即中间序统计量；[x,10-x,4] 的中位数除 x=5 外恒为 4",
)

# ---------------------------------------------------------------------------
# 6. 多点均值窗口 w=2，同一原采样，q=0.5，核等号位置
# ---------------------------------------------------------------------------
section("6. 多点均值窗口 w=2（每边 2 点算术平均，完整窗）+ q=0.5")
w2_rows = []
for x in range(X_LO, X_HI + 1):
    f2c = DR_W2.transform(raw_series(x).astype(float))
    f2f = DoubleRollingAggregate(
        window=2, agg="mean", diff="diff", center=False
    ).transform(raw_series(x).astype(float))
    got_c = [None if pd.isna(v) else float(v) for v in f2c.values]
    got_f = [None if pd.isna(v) else float(v) for v in f2f.values]
    valid = f2c.dropna()
    det = fit_high(valid, 0.5)
    h = float(det.abs_high_)
    row_labels = [bool(v) for v in det.detect(valid).values]
    w2_rows.append(
        {
            "x": x, "F2_centerTrue": got_c, "F2_centerFalse": got_f,
            "complete_rows": [float(v) for v in valid.values],
            "threshold_q05_on_complete_rows": h,
            "complete_row_labels": row_labels,
        }
    )
    print(
        f"  x={x:2d} F2(c=True) =[{', '.join('NaN' if v is None else f'{v:g}' for v in got_c)}] "
        f"完整行={[f'{v:g}' for v in valid.values]} q0.5 H={h:g} 行标签={row_labels}"
    )
RESULTS["tables"]["w2_q05"] = w2_rows

x5_w2 = w2_rows[5]
a5, b5 = x5_w2["complete_rows"]
h5_w2 = x5_w2["threshold_q05_on_complete_rows"]
record_check(
    "w=2 c=True 在 x=5 的完整特征行为 [12.5, 14.5]（库输出），q=0.5 线性插值界=13.5",
    abs(a5 - 12.5) < 1e-9 and abs(b5 - 14.5) < 1e-9 and abs(h5_w2 - 13.5) < 1e-9,
    "H=(12.5+14.5)/2=13.5；严格判定下 12.5 正常、14.5 报警（阈值恰在两行中点，无等号）",
)
# 一般式核对：完整行 A=15-x/2, B=17-x/2；q0.5 对 2 点线性插值 = (A+B)/2 = 16-x/2
formula_ok = True
for r in w2_rows:
    x = r["x"]
    a, b = r["complete_rows"]
    h = r["threshold_q05_on_complete_rows"]
    if not (abs(a - (15 - x / 2)) < 1e-9 and abs(b - (17 - x / 2)) < 1e-9
            and abs(h - (16 - x / 2)) < 1e-9):
        formula_ok = False
record_check(
    "w=2 多点窗特征一般式 A=15-x/2、B=17-x/2，q=0.5 界=16-x/2（与库逐 x 一致）",
    formula_ok,
    "等号审计：A/B 与界恒差 ±1，不发生相等；外部票特征 6、8 落在界 [11,16] 之下，亦无等号",
)
# 等号位置总审计（所有配置）
equality_audit = {
    "T1_q1_threshold_is_10_for_all_x": {
        "ticket6_equal_x": [], "ticket8_equal_x": [],
        "training_row_value_equals_threshold": "第三个训练号 10 == H(=10) 对全部 x 成立（训练行自身被判正常）",
    },
    "T1_q05": {"ticket6_equal_x": eq_t1_q05_6, "ticket8_equal_x": eq_t1_q05_8},
    "T2_q1": {"ticket6_equal_x": eq6_t2, "ticket8_equal_x": eq8_t2},
    "T2_q05": {"ticket6_equal_x": [], "ticket8_equal_x": [], "note": "H∈{4,5}，6/8 均严格大于"},
    "T3_q1_[4]": {"ticket6_equal_x": [], "ticket8_equal_x": [], "note": "H=4"},
    "w2_q05_complete_rows": {"row_equal_threshold": [], "ticket6_equal": False, "ticket8_equal": False},
}
RESULTS["conclusions"]["equality_audit"] = equality_audit
print("  等号位置总审计已写入 results.json -> conclusions.equality_audit")

# ---------------------------------------------------------------------------
# 7. 全段不够形成训练特征时的真实库结果
# ---------------------------------------------------------------------------
section("7. 段/窗不足以形成完整训练特征时的真实结果（不臆造阈值）")
f3 = DR_W3.transform(raw_series(5).astype(float))
f3_cf = DoubleRollingAggregate(
    window=3, agg="mean", diff="diff", center=False
).transform(raw_series(5).astype(float))
print(f"  w=3 c=True  在 5 点采样上的特征: {[None if pd.isna(v) else float(v) for v in f3.values]}")
print(f"  w=3 c=False 在 5 点采样上的特征: {[None if pd.isna(v) else float(v) for v in f3_cf.values]}")
insufficient = bool(f3.notna().sum() == 0 and f3_cf.notna().sum() == 0)

runtime_error = None
try:
    bad_det = QuantileAD(low=None, high=0.5)
    bad_det.fit(f3)
except RuntimeError as exc:
    runtime_error = f"{type(exc).__name__}: {exc}"
print(f"  对全 NaN 训练特征调用 QuantileAD.fit -> {runtime_error}")
record_check(
    "w=3 双侧完整窗在 5 点段上无任何完整特征行（全 NaN），QuantileAD 真实抛出 RuntimeError",
    insufficient and runtime_error is not None and "Valid values are not enough for training." in runtime_error,
    "ADTK _fit_core 先检查 s.count()==0；不会产生 NaN 阈值或静默训练",
)

# 更短的物理段：2 个原读数 + w=2 双侧窗
short = pd.Series([3.0, 9.0], index=pd.date_range(BASE_TIME, periods=2, freq=FREQ))
f_short = DR_W2.transform(short)
short_all_nan = bool(f_short.notna().sum() == 0)
short_err = None
try:
    QuantileAD(high=0.5).fit(f_short)
except RuntimeError as exc:
    short_err = str(exc)
print(f"  2 点短段 w=2 特征={[None if pd.isna(v) else v for v in f_short.values]}；fit -> {short_err}")
record_check(
    "更短复检段（2 点）配 w=2 同样凑不齐两侧完整窗 -> 全 NaN -> 训练被库拒绝",
    short_all_nan and short_err == "Valid values are not enough for training.",
    "这就是‘全段不够形成训练特征’时的真实结果：该段不能作为训练项，应单列/补采样，而非判为分类器误差",
)

# 部分 NaN 训练：quantile 跳过 NaN；NaN 票特征 -> NaN 标签（不是 False）
mixed_train = pd.Series(
    [np.nan, 5.0, 5.0, 4.0],
    index=pd.date_range(BASE_TIME, periods=4, freq=FREQ),
)
mixed_det = fit_high(mixed_train, 1.0)
nan_ticket = pd.Series(
    [6.0, 8.0, np.nan],
    index=pd.date_range(BASE_TIME + pd.Timedelta(days=2), periods=3, freq=FREQ),
)
nan_labels = [None if pd.isna(v) else bool(v) for v in mixed_det.detect(nan_ticket).values]
print(f"  含 NaN 的训练行 q=1 界={mixed_det.abs_high_!r}（quantile skipna）；"
      f"票特征 [6,8,NaN] 标签={nan_labels}")
record_check(
    "部分缺失时库按有效行结算；检测到 NaN 特征的票标签为 NaN（缺失），不会被当成正常",
    float(mixed_det.abs_high_) == 5.0 and nan_labels == [True, True, None],
    f"labels={nan_labels}",
)

# ---------------------------------------------------------------------------
# 8. 证据一致性：原点整数许可范围 vs 互不相交复检段合计
# ---------------------------------------------------------------------------
section("8. 证据一致性核查：原点整数许可范围 × 复检段原读数合计")
origin_ranges = {
    "O0": (0, 0, "题面顺次首点固定 0"),
    "O1": (X_LO, X_HI, "未知整数 x 的许可范围 0..10"),
    "O2": (10, 10, "固定 10"),
    "O3": (20, 20, "固定 20"),
    "O4": (24, 24, "固定 24"),
}
conflicts = []
range_rows = []
for x in range(X_LO, X_HI + 1):
    vals = [0, x, 10, 20, 24]
    in_range = all(
        lo <= v <= hi
        for v, (lo, hi, _note) in zip(vals, origin_ranges.values())
    )
    # 四个互不相交相邻复检段（相邻原点之间）的原读数合计 = 边界后减前
    seg_sums = [vals[i + 1] - vals[i] for i in range(4)]
    telescoping = sum(seg_sums) == vals[-1] - vals[0] == 24
    nonneg = all(s >= 0 for s in seg_sums)
    range_rows.append({"x": x, "origins": vals, "segment_sums": seg_sums,
                       "all_in_ranges": in_range, "telescoping_24": telescoping, "segments_nonneg": nonneg})
    if not (in_range and telescoping and nonneg):
        conflicts.append(x)
print("  原点许可范围：")
for name, (lo, hi, note) in origin_ranges.items():
    print(f"    {name}: 整数范围 [{lo}, {hi}]  ({note})")
print("  各 x 下四个互不相交复检段合计（=相邻差）：")
for r in range_rows:
    print(f"    x={r['x']:2d} 段合计={r['segment_sums']} 范围一致={r['all_in_ranges']} "
          f" telescoping={r['telescoping_24']} 非负={r['segments_nonneg']}")
RESULTS["tables"]["evidence_consistency"] = range_rows
RESULTS["conclusions"]["evidence_conflicts_x"] = conflicts
record_check(
    "本实例中段合计与原点整数范围无冲突（x∈0..10 全部自洽，四段和恒为 24）",
    conflicts == [],
    "若保留的段合计曾固定为与 x∈[0,10] 矛盾的值，应在此单列‘证据冲突’，不得把失配归为分类器误差；本工单不存在该项",
)

# ---------------------------------------------------------------------------
# 9. 可行组整数历史的端到端库复放（x=5，T2 q=1 为主；T3 对照）
# ---------------------------------------------------------------------------
section("9. 可行组复放：一份整数历史 x=5 与库内实际阈值")
x_star = both_alarm_x[0]  # [5]
raw_star = raw_series(x_star)
feat_star = DR_W1.transform(raw_star)
selected_positions = [1, 2, 4]  # 训练时实际选的行（F 的行位置）
train_star = feat_star.iloc[selected_positions]
det_star = fit_high(train_star, 1.0)
print("  整数原历史（DatetimeIndex 等间隔 1h）：")
print(raw_star.to_string())
print("\n  DoubleRollingAggregate(window=1,mean,diff=diff,center=True) 特征 F：")
print(feat_star.to_string())
print(f"\n  实际选行位置 {selected_positions} -> 训练特征 = "
      f"{[float(v) for v in train_star.values]}（即 [x,10-x,4] @ x=5 = [5,5,4]）")
print(f"  QuantileAD 参数: {det_star.get_params()}")
print(f"  库拟合实际高阈值 abs_high_ = {det_star.abs_high_!r}  (type={type(det_star.abs_high_).__name__})")
full_labels = [None if pd.isna(v) else bool(v) for v in det_star.detect(feat_star).values]
ticket_labels_star = detect_labels(det_star, (6.0, 8.0))
print(f"  对完整特征 F 的检测标签: {full_labels}")
print(f"  对两张原票特征 [6,8] 的检测标签: {ticket_labels_star}")
record_check(
    "端到端复放 x=5/T2/q=1：实际阈值 5.0，两张票标签 [报警, 报警]，与旧报警票留存一致",
    float(det_star.abs_high_) == 5.0 and ticket_labels_star == [True, True],
    f"abs_high_={det_star.abs_high_!r}, labels={ticket_labels_star}",
)

# T3 端到端
det_t3 = fit_high(pd.Series([4.0], index=pd.date_range(BASE_TIME, periods=1, freq=FREQ)), 1.0)
t3_labels = detect_labels(det_t3, (6.0, 8.0))
print(f"\n  对照 T3（剔 x 项后 [4] 重训）：abs_high_={det_t3.abs_high_!r}，票标签={t3_labels}")
record_check(
    "端到端对照 T3/[4]/q=1：实际阈值 4.0，两张票均报警",
    float(det_t3.abs_high_) == 4.0 and t3_labels == [True, True],
    f"abs_high_={det_t3.abs_high_!r}, labels={t3_labels}",
)

# 组可行性汇总（任选一组判定）
section("10. 任选组同训判定汇总")
group_summary = {
    "组 {T6,T8}（两张旧报警票，留存标签均=报警）": {
        "T1_q1_[x,10-x,10]": {"feasible_x": feas_t1_q1, "verdict": "不能出自该训练（任何 x 下两票都不报警，H=10）"},
        "T1_q0.5_[x,10-x,10]": {"feasible_x": feas_t1_q05, "verdict": "可出自该训练，唯一整数历史 x=5，H=5.0"},
        "T2_q1_[x,10-x,4]": {"feasible_x": both_alarm_x, "verdict": "可出自该次训练，唯一整数历史 x=5，实际高界 5.0"},
        "T2_q0.5_[x,10-x,4]": {"feasible_x": list(range(11)), "verdict": "任意 x 下两票均过 q=0.5 界"},
        "T3_q1_[4]_剔除x项": {"feasible_x": list(range(11)), "verdict": "重训后 H=4.0，两票都过高界（与 x 历史无关）"},
    },
    "争议标签组合 {T6=报警, T8=不报警}": {
        "T2_q1": {"feasible_x": combo_6alarm_8normal, "verdict": "不可能：不存在任何整数 x 使该组合在同一次 T2 训练下成立"},
    },
}
RESULTS["conclusions"]["group_feasibility"] = group_summary
for group, configs in group_summary.items():
    print(f"  {group}")
    for cfg, info in configs.items():
        print(f"    - {cfg}: feasible_x={info['feasible_x']}；{info['verdict']}")

all_passed = all(c["passed"] for c in CHECK_LIST)
RESULTS["all_checks_passed"] = all_passed
out_json = HERE / "replay_results.json"
out_json.write_text(json.dumps(RESULTS, ensure_ascii=False, indent=2, default=py_scalar), encoding="utf-8")
print("\n" + "=" * 78)
print(f"自检 {sum(1 for c in CHECK_LIST if c['passed'])}/{len(CHECK_LIST)} 项通过；"
      f"结果已写入 {out_json}")
print("=" * 78)
sys.exit(0 if all_passed else 1)

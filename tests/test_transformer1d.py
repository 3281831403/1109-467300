"""Test 1D transformors on some simple cases."""
import sys

import pandas as pd
import pytest
from packaging.version import parse
from pandas.tseries.offsets import CustomBusinessDay

import adtk.transformer as transformer
from adtk._base import _TrainableModel
from adtk._utils import PandasBugError

nan = float("nan")

testCases = [
    {
        "model": transformer.StandardScale,
        "params": {},
        "s": [nan, 0, 1, nan, 2, nan],
        "t": [nan, -1, 0, nan, 1, nan],
        "pandas_bug": False,
    },
    {
        "model": transformer.StandardScale,
        "params": {},
        "s": [nan, 1, 1, nan, 1, nan],
        "t": [nan, 0, 0, nan, 0, nan],
        "pandas_bug": False,
    },
    {
        "model": transformer.RollingAggregate,
        "params": {"agg": "mean", "window": 3, "center": True},
        "s": [0, 1, 2, 3, nan, 5, 6, 7, 8, 9],
        "t": [nan, 1, 2, nan, nan, nan, 6, 7, 8, nan],
        "pandas_bug": False,
    },
    {
        "model": transformer.RollingAggregate,
        "params": {"agg": "mean", "window": 3, "center": False},
        "s": [0, 1, 2, 3, nan, 5, 6, 7, 8, 9],
        "t": [nan, nan, 1, 2, nan, nan, nan, 6, 7, 8],
        "pandas_bug": False,
    },
    {
        "model": transformer.RollingAggregate,
        "params": {
            "agg": "mean",
            "window": 3,
            "center": True,
            "min_periods": 2,
        },
        "s": [0, 1, 2, 3, nan, 5, 6, 7, 8, 9],
        "t": [0.5, 1, 2, 2.5, 4, 5.5, 6, 7, 8, 8.5],
        "pandas_bug": False,
    },
    {
        "model": transformer.RollingAggregate,
        "params": {
            "agg": "mean",
            "window": "3D",
            "center": False,
            "min_periods": 3,
        },
        "s": [0, 1, 2, 3, nan, 5, 6, 7, 8, 9],
        "t": [nan, nan, 1, 2, nan, nan, nan, 6, 7, 8],
        "pandas_bug": False,
    },
    {
        "model": transformer.RollingAggregate,
        "params": {
            "agg": "iqr",
            "window": 3,
            "center": True,
            "min_periods": 1,
        },
        "s": [0, 1, 2, 3, nan, 5, 6, 7, 8, 9],
        "t": [0.5, 1, 1, 0.5, 1, 0.5, 1, 1, 1, 0.5],
        "pandas_bug": False,
    },
    {
        "model": transformer.RollingAggregate,
        "params": {
            "agg": "iqr",
            "window": "3D",
            "center": False,
            "min_periods": 1,
        },
        "s": [0, 1, 2, 3, nan, 5, 6, 7, 8, 9],
        "t": [0, 0.5, 1, 1, 0.5, 1, 0.5, 1, 1, 1],
        "pandas_bug": False,
    },
    {
        "model": transformer.RollingAggregate,
        "params": {
            "agg": "idr",
            "window": 3,
            "center": True,
            "min_periods": 1,
        },
        "s": [0, 1, 2, 3, nan, 5, 6, 7, 8, 9],
        "t": [0.8, 1.6, 1.6, 0.8, 1.6, 0.8, 1.6, 1.6, 1.6, 0.8],
        "pandas_bug": False,
    },
    {
        "model": transformer.RollingAggregate,
        "params": {
            "agg": "nunique",
            "window": 3,
            "center": False,
            "min_periods": 2,
        },
        "s": [1, 2, 2, nan, 3, 3, 4, 4, 4, 4],
        "t": [nan, 2, 2, 1, 2, 1, 2, 2, 1, 1],
        "pandas_bug": False,
    },
    {
        "model": transformer.RollingAggregate,
        "params": {
            "agg": "nnz",
            "window": 3,
            "center": True,
            "min_periods": 3,
        },
        "s": [1, 0, 2, nan, 3, 0, 0, 4, 0, 4],
        "t": [nan, 2, nan, nan, nan, 1, 1, 1, 2, nan],
        "pandas_bug": False,
    },
    {
        "model": transformer.RollingAggregate,
        "params": {
            "agg": "quantile",
            "agg_params": {"q": 0.5},
            "window": 3,
            "center": True,
            "min_periods": 2,
        },
        "s": [0, 1, 2, 3, nan, 5, 6, 7, 8, 9],
        "t": [0.5, 1, 2, 2.5, 4, 5.5, 6, 7, 8, 8.5],
        "pandas_bug": False,
    },
    {
        "model": transformer.RollingAggregate,
        "params": {
            "agg": "quantile",
            "agg_params": {"q": [0.5]},
            "window": 3,
            "center": True,
            "min_periods": 2,
        },
        "s": [0, 1, 2, 3, nan, 5, 6, 7, 8, 9],
        "t": {"q0.5": [0.5, 1, 2, 2.5, 4, 5.5, 6, 7, 8, 8.5]},
        "pandas_bug": False,
    },
    {
        "model": transformer.RollingAggregate,
        "params": {
            "agg": "quantile",
            "agg_params": {"q": [0.25, 0.5]},
            "window": 3,
            "center": True,
            "min_periods": 2,
        },
        "s": [0, 1, 2, 3, nan, 5, 6, 7, 8, 9],
        "t": {
            "q0.25": [0.25, 0.5, 1.5, 2.25, 3.5, 5.25, 5.5, 6.5, 7.5, 8.25],
            "q0.5": [0.5, 1, 2, 2.5, 4, 5.5, 6, 7, 8, 8.5],
        },
        "pandas_bug": False,
    },
    {
        "model": transformer.RollingAggregate,
        "params": {
            "agg": "hist",
            "agg_params": {"bins": [0, 3, 7, 9]},
            "window": 3,
            "center": False,
            "min_periods": 2,
        },
        "s": [0, 1, 2, 3, nan, 5, 6, 7, 8, 9],
        "t": {
            "[0, 3)": [nan, 2, 3, 2, 1, 0, 0, 0, 0, 0],
            "[3, 7)": [nan, 0, 0, 1, 1, 2, 2, 2, 1, 0],
            "[7, 9]": [nan, 0, 0, 0, 0, 0, 0, 1, 2, 3],
        },
        "pandas_bug": False,
    },
    {
        "model": transformer.RollingAggregate,
        "params": {
            "agg": "hist",
            "agg_params": {"bins": 3},
            "window": 3,
            "center": False,
            "min_periods": 1,
        },
        "s": [0, 1, 2, 3, 4, nan, 5, 6, 7, 8, 9],
        "t": {
            "[0.0, 3.0)": [1, 2, 3, 2, 1, 0, 0, 0, 0, 0, 0],
            "[3.0, 6.0)": [0, 0, 0, 1, 2, 2, 2, 1, 1, 0, 0],
            "[6.0, 9.0]": [0, 0, 0, 0, 0, 0, 0, 1, 2, 3, 3],
        },
        "pandas_bug": False,
    },
    {
        "model": transformer.RollingAggregate,
        "params": {
            "agg": lambda x: x.max() - x.min(),
            "window": 3,
            "center": False,
            "min_periods": 3,
        },
        "s": [0, 1, 2, 3, 4, 5, 6, 7, 8, 9],
        "t": [nan, nan, 2, 2, 2, 2, 2, 2, 2, 2],
        "pandas_bug": False,
    },
    {
        "model": transformer.RollingAggregate,
        "params": {
            "agg": lambda x: [x.min(), x.max()],
            "agg_params": {"names": ["min", "max"]},
            "window": 3,
            "center": False,
            "min_periods": 3,
        },
        "s": [0, 1, 2, 3, 4, 5, 6, 7, 8, 9],
        "t": {
            "min": [nan, nan, 0, 1, 2, 3, 4, 5, 6, 7],
            "max": [nan, nan, 2, 3, 4, 5, 6, 7, 8, 9],
        },
        "pandas_bug": False,
    },
    {
        "model": transformer.DoubleRollingAggregate,
        "params": {
            "agg": "mean",
            "window": 2,
            "center": True,
            "diff": "l1",
            "min_periods": 1,
        },
        "s": [0, 1, 2, 3, 4, 5, 6, 7, 8, 9],
        "t": [nan, 1.5, 2, 2, 2, 2, 2, 2, 2, 1.5],
        "pandas_bug": False,
    },
    {
        "model": transformer.DoubleRollingAggregate,
        "params": {
            "agg": "mean",
            "window": 2,
            "center": True,
            "diff": "l1",
            "min_periods": 2,
        },
        "s": [0, 1, 2, 3, 4, 5, 6, 7, 8, 9],
        "t": [nan, nan, 2, 2, 2, 2, 2, 2, 2, nan],
        "pandas_bug": False,
    },
    {
        "model": transformer.DoubleRollingAggregate,
        "params": {
            "agg": "mean",
            "window": 2,
            "center": False,
            "diff": "l1",
            "min_periods": 2,
        },
        "s": [0, 1, 2, 3, 4, 5, 6, 7, 8, 9],
        "t": [nan, nan, nan, 2, 2, 2, 2, 2, 2, 2],
        "pandas_bug": False,
    },
    {
        "model": transformer.DoubleRollingAggregate,
        "params": {
            "agg": "mean",
            "window": 2,
            "center": False,
            "diff": "rel_diff",
            "min_periods": 2,
        },
        "s": [0, 1, 2, 3, 4, 5, 6, 7],
        "t": [nan, nan, nan, 2 / 0.5, 2 / 1.5, 2 / 2.5, 2 / 3.5, 2 / 4.5],
        "pandas_bug": False,
    },
    {
        "model": transformer.DoubleRollingAggregate,
        "params": {
            "agg": "mean",
            "window": "2d",
            "center": False,
            "diff": "l1",
            "min_periods": 2,
        },
        "s": [0, 1, 2, 3, 4, 5, 6, 7, 8, 9],
        "t": [nan, nan, nan, 2, 2, 2, 2, 2, 2, 2],
        "pandas_bug": False,
    },
    {
        "model": transformer.DoubleRollingAggregate,
        "params": {
            "agg": "mean",
            "window": (2, 1),
            "center": True,
            "diff": "l1",
            "min_periods": (2, 1),
        },
        "s": [0, 1, 2, 3, 4, 5, 6, 7, 8, 9],
        "t": [nan, nan, 1.5, 1.5, 1.5, 1.5, 1.5, 1.5, 1.5, 1.5],
        "pandas_bug": False,
    },
    {
        "model": transformer.DoubleRollingAggregate,
        "params": {
            "agg": "mean",
            "window": ("2d", 1),
            "center": True,
            "diff": "l1",
            "min_periods": (2, 1),
        },
        "s": [0, 1, 2, 3, 4, 5, 6, 7, 8, 9],
        "t": [nan, nan, 1.5, 1.5, 1.5, 1.5, 1.5, 1.5, 1.5, 1.5],
        "pandas_bug": True,
    },
    {
        "model": transformer.DoubleRollingAggregate,
        "params": {
            "agg": "mean",
            "window": (2, "1d"),
            "center": True,
            "diff": "l1",
            "min_periods": (2, 1),
        },
        "s": [0, 1, 2, 3, 4, 5, 6, 7, 8, 9],
        "t": [nan, nan, 1.5, 1.5, 1.5, 1.5, 1.5, 1.5, 1.5, 1.5],
        "pandas_bug": False,
    },
    {
        "model": transformer.DoubleRollingAggregate,
        "params": {
            "agg": ("quantile", "median"),
            "agg_params": ({"q": 0.5}, None),
            "window": (2, 1),
            "center": True,
            "diff": "l1",
            "min_periods": (2, 1),
        },
        "s": [0, 1, 2, 3, 4, 5, 6, 7, 8, 9],
        "t": [nan, nan, 1.5, 1.5, 1.5, 1.5, 1.5, 1.5, 1.5, 1.5],
        "pandas_bug": False,
    },
    {
        "model": transformer.DoubleRollingAggregate,
        "params": {
            "agg": ("quantile", "quantile"),
            "agg_params": {"q": 0.5},
            "window": (2, 1),
            "center": True,
            "diff": "l1",
            "min_periods": (2, 1),
        },
        "s": [0, 1, 2, 3, 4, 5, 6, 7, 8, 9],
        "t": [nan, nan, 1.5, 1.5, 1.5, 1.5, 1.5, 1.5, 1.5, 1.5],
        "pandas_bug": False,
    },
    {
        "model": transformer.DoubleRollingAggregate,
        "params": {
            "agg": "quantile",
            "agg_params": ({"q": 0.5}, {"q": 0.5}),
            "window": (2, 1),
            "center": True,
            "diff": "l1",
            "min_periods": (2, 1),
        },
        "s": [0, 1, 2, 3, 4, 5, 6, 7, 8, 9],
        "t": [nan, nan, 1.5, 1.5, 1.5, 1.5, 1.5, 1.5, 1.5, 1.5],
        "pandas_bug": False,
    },
    {
        "model": transformer.DoubleRollingAggregate,
        "params": {
            "agg": "quantile",
            "agg_params": {"q": [0, 1]},
            "window": 2,
            "center": True,
            "diff": "l1",
            "min_periods": 2,
        },
        "s": [0, 1, 2, 3, 4, 5, 6, 7, 8, 9],
        "t": [nan, nan, 4, 4, 4, 4, 4, 4, 4, nan],
        "pandas_bug": False,
    },
    {
        "model": transformer.DoubleRollingAggregate,
        "params": {
            "agg": "quantile",
            "agg_params": {"q": [0, 1]},
            "window": 2,
            "center": True,
            "diff": "l2",
            "min_periods": 2,
        },
        "s": [0, 1, 2, 3, 4, 5, 6, 7, 8, 9],
        "t": [nan, nan] + [8 ** 0.5] * 7 + [nan],
        "pandas_bug": False,
    },
    {
        "model": transformer.DoubleRollingAggregate,
        "params": {
            "agg": "quantile",
            "agg_params": {"q": [0, 1]},
            "window": "2d",
            "center": False,
            "diff": "l2",
            "min_periods": 2,
        },
        "s": [0, 1, 2, 3, 4, 5, 6, 7, 8, 9],
        "t": [nan, nan, nan] + [8 ** 0.5] * 7,
        "pandas_bug": False,
    },
    {
        "model": transformer.DoubleRollingAggregate,
        "params": {
            "agg": "quantile",
            "agg_params": {"q": [0, 1]},
            "window": 2,
            "center": True,
            "diff": lambda x, y: ((x - y) ** 2).sum(skipna=False) ** 0.5,
            "min_periods": 2,
        },
        "s": [0, 1, 2, 3, 4, 5, 6, 7, 8, 9],
        "t": [nan, nan] + [8 ** 0.5] * 7 + [nan],
        "pandas_bug": False,
    },
    {
        "model": transformer.Retrospect,
        "params": {"n_steps": 3, "step_size": 2, "till": 3},
        "s": [0, 1, 2, 3, 4, 5, 6, 7, 8, 9],
        "t": {
            "t-3": [nan] * 3 + list(range(7)),
            "t-5": [nan] * 5 + list(range(5)),
            "t-7": [nan] * 7 + list(range(3)),
        },
        "pandas_bug": False,
    },
    {
        "model": transformer.Retrospect,
        "params": {"n_steps": 3, "step_size": 2, "till": 0},
        "s": [0, 1, 2, 3, 4, 5, 6, 7, 8, 9],
        "t": {
            "t-0": list(range(10)),
            "t-2": [nan] * 2 + list(range(8)),
            "t-4": [nan] * 4 + list(range(6)),
        },
        "pandas_bug": False,
    },
    {
        "model": transformer.Retrospect,
        "params": {"n_steps": 1, "step_size": 2, "till": 2},
        "s": [0, 1, 2, 3, 4, 5, 6, 7, 8, 9],
        "t": {"t-2": [nan] * 2 + list(range(8))},
        "pandas_bug": False,
    },
    {
        "model": transformer.ClassicSeasonalDecomposition,
        "params": {},
        "s": [0, 1, 2, 3, 2, 1] * 5,
        "t": [0] * 30,
        "pandas_bug": False,
    },
    {
        "model": transformer.ClassicSeasonalDecomposition,
        "params": {"freq": 12},
        "s": [0, 1, 2, 3, 2, 1] * 5,
        "t": [0] * 30,
        "pandas_bug": False,
    },
    {
        "model": transformer.CustomizedTransformer1D,
        "params": {"transform_func": lambda x: x > 0},
        "s": [0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0],
        "t": [0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0],
        "pandas_bug": False,
    },
    {
        "model": transformer.CustomizedTransformer1D,
        "params": {
            "transform_func": lambda x, a: x > a,
            "transform_func_params": {"a": 0},
        },
        "s": [0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0],
        "t": [0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0],
        "pandas_bug": False,
    },
    {
        "model": transformer.CustomizedTransformer1D,
        "params": {
            "transform_func": lambda x, a: x > a,
            "fit_func": lambda x: {"a": x.median()},
        },
        "s": [0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0],
        "t": [0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0],
        "pandas_bug": False,
    },
    {
        "model": transformer.CustomizedTransformer1D,
        "params": {
            "transform_func": lambda x, a: x > a,
            "fit_func": lambda x, q: {"a": x.quantile(q)},
            "fit_func_params": {"q": 0.5},
        },
        "s": [0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0],
        "t": [0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0],
        "pandas_bug": False,
    },
    {
        "model": transformer.CustomizedTransformer1D,
        "params": {
            "transform_func": lambda x, a, b: (x > a) | (x < b),
            "transform_func_params": {"b": -0.5},
            "fit_func": lambda x: {"a": x.median()},
        },
        "s": [0, 0, 0, 0, 0, 1, 0, 0, 0, -1, 0],
        "t": [0, 0, 0, 0, 0, 1, 0, 0, 0, 1, 0],
        "pandas_bug": False,
    },
    {
        "model": transformer.CustomizedTransformer1D,
        "params": {
            "transform_func": lambda x, a, b: (x > a) | (x < b),
            "transform_func_params": {"b": -0.5},
            "fit_func": lambda x, q: {"a": x.quantile(q)},
            "fit_func_params": {"q": 0.5},
        },
        "s": [0, 0, 0, 0, 0, 1, 0, 0, 0, -1, 0],
        "t": [0, 0, 0, 0, 0, 1, 0, 0, 0, 1, 0],
        "pandas_bug": False,
    },
]


@pytest.mark.parametrize("testCase", testCases)
def test_fit_transform(testCase):
    """Test fit_transform the transformer."""
    s = pd.Series(
        testCase["s"],
        pd.date_range(start="2017-1-1", periods=len(testCase["s"]), freq="D"),
    )
    model = testCase["model"](**testCase["params"])
    if testCase["pandas_bug"] and (parse(pd.__version__) < parse("0.25")):
        with pytest.raises(PandasBugError):
            if isinstance(model, _TrainableModel):
                t = model.fit_transform(s)
            else:
                t = model.transform(s)
    else:
        if isinstance(model, _TrainableModel):
            t = model.fit_transform(s)
        else:
            t = model.transform(s)
        if not isinstance(testCase["t"], dict):
            t_true = pd.Series(testCase["t"], index=s.index)
            pd.testing.assert_series_equal(t, t_true, check_dtype=False)
        else:
            t_true = pd.DataFrame(testCase["t"], index=s.index)
            if sys.version_info[1] >= 6:
                pd.testing.assert_frame_equal(t, t_true, check_dtype=False)
            else:
                pd.testing.assert_frame_equal(
                    t.sort_index(axis=1),
                    t_true.sort_index(axis=1),
                    check_dtype=False,
                )


@pytest.mark.parametrize("testCase", testCases)
def test_fit_and_transform(testCase):
    """Test fit the transformer and then transform."""
    s = pd.Series(
        testCase["s"],
        pd.date_range(start="2017-1-1", periods=len(testCase["s"]), freq="D"),
    )
    model = testCase["model"](**testCase["params"])
    if testCase["pandas_bug"] and (parse(pd.__version__) < parse("0.25")):
        with pytest.raises(PandasBugError):
            if isinstance(model, _TrainableModel):
                model.fit(s)
            t = model.transform(s)
    else:
        if isinstance(model, _TrainableModel):
            model.fit(s)
        t = model.transform(s)
        if not isinstance(testCase["t"], dict):
            t_true = pd.Series(testCase["t"], index=s.index)
            pd.testing.assert_series_equal(t, t_true, check_dtype=False)
        else:
            t_true = pd.DataFrame(testCase["t"], index=s.index)
            if sys.version_info[1] >= 6:
                pd.testing.assert_frame_equal(t, t_true, check_dtype=False)
            else:
                pd.testing.assert_frame_equal(
                    t.sort_index(axis=1),
                    t_true.sort_index(axis=1),
                    check_dtype=False,
                )


@pytest.mark.parametrize("testCase", testCases)
def test_dataframe(testCase):
    """Test apply the transformer to dataframe."""
    s = pd.Series(
        testCase["s"],
        pd.date_range(start="2017-1-1", periods=len(testCase["s"]), freq="D"),
    )
    df = pd.concat([s.rename("A"), s.rename("B")], axis=1)
    model = testCase["model"](**testCase["params"])
    if testCase["pandas_bug"] and (parse(pd.__version__) < parse("0.25")):
        with pytest.raises(PandasBugError):
            if isinstance(model, _TrainableModel):
                t = model.fit_transform(df)
            else:
                t = model.transform(df)

    else:
        if isinstance(model, _TrainableModel):
            t = model.fit_transform(df)
        else:
            t = model.transform(df)
        if not isinstance(testCase["t"], dict):
            t_true = pd.Series(testCase["t"], index=s.index)
            t_true = pd.concat(
                [t_true.rename("A"), t_true.rename("B")], axis=1
            )
        else:
            t_true = pd.DataFrame(testCase["t"], index=s.index)
            t_true = pd.concat(
                [
                    t_true.rename(
                        columns={
                            col: "A_{}".format(col) for col in t_true.columns
                        }
                    ),
                    t_true.rename(
                        columns={
                            col: "B_{}".format(col) for col in t_true.columns
                        }
                    ),
                ],
                axis=1,
            )
        if sys.version_info[1] >= 6:
            pd.testing.assert_frame_equal(t, t_true, check_dtype=False)
        else:
            pd.testing.assert_frame_equal(
                t.sort_index(axis=1),
                t_true.sort_index(axis=1),
                check_dtype=False,
            )


def test_seasonal_transformer_shift():
    s_train = pd.Series(
        [0, 1, 2, 3, 4] * 8,
        index=pd.date_range(start="2017-1-1 00:05:00", periods=40, freq="min"),
    )

    model = transformer.ClassicSeasonalDecomposition(freq=5, trend=False)
    model.fit(s_train)

    s_test = pd.Series(
        [2, 3, 4.1, 0, 1, 2, 2.9, 4, 0, 1],
        index=pd.date_range(start="2017-1-1 00:02:00", periods=10, freq="min"),
    )

    pd.testing.assert_series_equal(
        model.transform(s_test),
        pd.Series(
            [0, 0, 0.1, 0, 0, 0, -0.1, 0, 0, 0],
            index=pd.date_range(
                start="2017-1-1 00:02:00", periods=10, freq="min"
            ),
        ),
        check_dtype=False,
    )

    s_test = pd.Series(
        [2, 3, 4.1, 0, 1, 2, 2.9, 4, 0, 1],
        index=pd.date_range(start="2017-1-1 00:52:00", periods=10, freq="min"),
    )

    pd.testing.assert_series_equal(
        model.transform(s_test),
        pd.Series(
            [0, 0, 0.1, 0, 0, 0, -0.1, 0, 0, 0],
            index=pd.date_range(
                start="2017-1-1 00:52:00", periods=10, freq="min"
            ),
        ),
        check_dtype=False,
    )


def _workday_calendar(holidays=None):
    """Build the Mon-Fri custom business-day calendar used in these cases."""
    return CustomBusinessDay(
        weekmask="Mon Tue Wed Thu Fri", holidays=holidays or []
    )


def _fit_workday_seasonal_model():
    """Fit a freq-2 model on Mon Jan 5 to Thu Jan 8, 2026, with Jan 9 off."""
    calendar = _workday_calendar(["2026-01-09"])
    s_train = pd.Series(
        [10, 20, 10, 20],
        pd.date_range(start="2026-01-05", periods=4, freq=calendar),
    )
    model = transformer.ClassicSeasonalDecomposition(freq=2, trend=False)
    model.fit(s_train)
    return model


def test_seasonal_transformer_keeps_sampling_calendar():
    """A workday calendar should drive phases, not elapsed calendar days."""
    model = _fit_workday_seasonal_model()

    for dates in (
        ["2026-01-12", "2026-01-14"],
        ["2026-01-14", "2026-01-12"],
    ):
        s_test = pd.Series([100, 100], pd.DatetimeIndex(dates))
        transformed = model.transform(s_test)
        pd.testing.assert_series_equal(
            transformed,
            pd.Series([90, 90], pd.DatetimeIndex(dates)),
            check_dtype=False,
        )

    s_test = pd.Series(
        [100, 100, 100],
        pd.DatetimeIndex(["2026-01-12", "2026-01-13", "2026-01-14"]),
    )
    pd.testing.assert_series_equal(
        model.transform(s_test),
        pd.Series(
            [90, 80, 90],
            pd.DatetimeIndex(
                ["2026-01-12", "2026-01-13", "2026-01-14"]
            ),
        ),
        check_dtype=False,
    )


def test_seasonal_transformer_contiguous_calendar_page_matches_sparse():
    """A contiguous page of allowed dates should use the same phases."""
    model = _fit_workday_seasonal_model()
    calendar = _workday_calendar(["2026-01-09"])
    s_page = pd.Series(
        [100] * 5,
        pd.date_range(start="2026-01-12", periods=5, freq=calendar),
    )
    pd.testing.assert_series_equal(
        model.transform(s_page),
        pd.Series([90, 80, 90, 80, 90], s_page.index),
        check_dtype=False,
    )


def test_seasonal_transformer_rejects_dates_outside_calendar():
    """Dates the training calendar does not sample must not participate."""
    model = _fit_workday_seasonal_model()

    for dates in (["2026-01-09"], ["2026-01-10"], ["2026-01-11"]):
        with pytest.raises(ValueError, match="not sampling dates"):
            model.transform(
                pd.Series([100] * len(dates), pd.DatetimeIndex(dates))
            )


def test_seasonal_transformer_rejects_different_calendar_same_freq_name():
    """Same literal freq 'C' with a different holiday set is a new calendar."""
    model = _fit_workday_seasonal_model()
    other_calendar = _workday_calendar([])
    s_open_on_jan_9 = pd.Series(
        [100, 100],
        pd.date_range(start="2026-01-12", periods=2, freq=other_calendar),
    )
    assert s_open_on_jan_9.index.freqstr == model._series_freq
    with pytest.raises(RuntimeError, match="sampling calendar"):
        model.transform(s_open_on_jan_9)


def test_seasonal_transformer_calendar_far_away_page():
    """A far-away page should be handled without expanding the full range."""
    model = _fit_workday_seasonal_model()
    s_far = pd.Series(
        [100, 100],
        pd.date_range(
            start="2126-01-04",
            periods=2,
            freq=_workday_calendar(["2026-01-09"]),
        ),
    )
    pd.testing.assert_series_equal(
        model.transform(s_far),
        pd.Series([90, 80], s_far.index),
        check_dtype=False,
    )


def test_seasonal_transformer_plain_freq_unchanged():
    """Fixed freq on a plain-frequency index keeps the original phases."""
    s_train = pd.Series(
        [0, 1, 2, 3, 4] * 8,
        pd.date_range(start="2017-1-1 00:05:00", periods=40, freq="min"),
    )
    model = transformer.ClassicSeasonalDecomposition(freq=5, trend=False)
    model.fit(s_train)
    s_test = pd.Series(
        [2, 3, 4.1, 0, 1, 2, 2.9, 4, 0, 1],
        pd.date_range(start="2017-1-1 00:02:00", periods=10, freq="min"),
    )
    pd.testing.assert_series_equal(
        model.transform(s_test),
        pd.Series(
            [0, 0, 0.1, 0, 0, 0, -0.1, 0, 0, 0],
            s_test.index,
        ),
        check_dtype=False,
    )

"""Offline import shims for the pinned replay venv.

The workspace venv (Python 3.11 + pandas 1.5.3 + numpy 1.26.4) ships only the
packages needed to run the numerical core.  Importing ``adtk.detector`` also
imports modules that reference optional heavy dependencies (statsmodels,
scipy, scikit-learn, matplotlib, tabulate) at module import time for classes
that are not used in this replay.  These stubs only satisfy those import-time
references; every executed ADTK implementation (DoubleRollingAggregate,
QuantileAD and their pandas/numpy calls) is the unmodified local source under
src/adtk.
"""
import sys
import types


class _Dummy:
    def __init__(self, *args, **kwargs):
        pass

    def __call__(self, *args, **kwargs):
        return None

    def __getattr__(self, name):
        return _Dummy


class _DummyModule(types.ModuleType):
    def __getattr__(self, name):
        return _Dummy


def _stub(name: str, **attrs):
    module = _DummyModule(name)
    for key, value in attrs.items():
        setattr(module, key, value)
    sys.modules[name] = module
    return module


def install_shims() -> None:
    mpl = _stub("matplotlib")
    mpl_pyplot = _stub("matplotlib.pyplot", Axes=_Dummy)
    mpl_collections = _stub(
        "matplotlib.collections", PatchCollection=_Dummy
    )
    mpl_lines = _stub("matplotlib.lines", Line2D=_Dummy)
    mpl_patches = _stub("matplotlib.patches", Circle=_Dummy)
    mpl.pyplot = mpl_pyplot
    mpl.collections = mpl_collections
    mpl.lines = mpl_lines
    mpl.patches = mpl_patches

    sklearn = _stub("sklearn")
    sklearn_linear = _stub(
        "sklearn.linear_model", LinearRegression=_Dummy
    )
    sklearn_decomp = _stub("sklearn.decomposition", PCA=_Dummy)
    sklearn_svm = _stub("sklearn.svm", SVR=_Dummy)
    sklearn.linear_model = sklearn_linear
    sklearn.decomposition = sklearn_decomp
    sklearn.svm = sklearn_svm

    statsmodels = _stub("statsmodels")
    statsmodels_tsa = _stub("statsmodels.tsa")
    statsmodels_seasonal = _stub(
        "statsmodels.tsa.seasonal",
        seasonal_decompose=lambda *a, **k: None,
    )
    statsmodels_stattools = _stub(
        "statsmodels.tsa.stattools", acf=lambda *a, **k: None
    )
    statsmodels.tsa = statsmodels_tsa
    statsmodels_tsa.seasonal = statsmodels_seasonal
    statsmodels_tsa.stattools = statsmodels_stattools

    scipy = _stub("scipy")
    scipy_stats = _stub("scipy.stats", t=_Dummy)
    scipy.stats = scipy_stats

    _stub("tabulate", tabulate=lambda *a, **k: "")

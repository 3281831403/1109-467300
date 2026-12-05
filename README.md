# Jenkspy: Fast Fisher-Jenks breaks for Python

Compute "natural breaks" (*Fisher-Jenks algorithm*) on list / tuple / array / numpy.ndarray of integers/floats.

The algorithm implemented by this library is also sometimes referred to as *Fisher-Jenks algorithm*, *Jenks Optimisation Method* or *Fisher exact optimization method*. This is a deterministic method to calculate the optimal class boundaries.

Intended compatibility: CPython 3.8+

Wheels are provided via PyPI for Windows / MacOS / Linux users - Also available on conda-forge channel for Anaconda users.

[![](https://github.com/mthh/jenkspy/actions/workflows/wheel.yml/badge.svg)](https://github.com/mthh/jenkspy/actions/workflows/wheel.yml)
[![](https://img.shields.io/pypi/v/jenkspy.svg?color=007ec6)](https://pypi.python.org/pypi/jenkspy)
[![](https://anaconda.org/conda-forge/jenkspy/badges/version.svg)](https://anaconda.org/conda-forge/jenkspy)
[![](https://img.shields.io/pypi/dm/jenkspy.svg)](https://pypi.python.org/pypi/jenkspy)

## Usage

Two ways of using `jenkspy` are available:

- by using the `jenks_breaks` function which takes as input
a [`list`](https://docs.python.org/3/library/stdtypes.html#list)
/ [`tuple`](https://docs.python.org/3/library/stdtypes.html#tuple)
/ [`array.array`](https://docs.python.org/3/library/array.html#array.array)
/ [`numpy.ndarray`](https://numpy.org/doc/stable/reference/generated/numpy.ndarray.html) of integers or floats and returns a list of values that correspond to the limits of the classes (starting with the minimum value of the series - the lower bound of the first class - and ending with its maximum value - the upper bound of the last class).

```python
>>> import jenkspy
>>> import json

>>> with open('tests/test.json', 'r') as f:
...     # Read some data from a JSON file
...     data = json.loads(f.read())
...
>>> jenkspy.jenks_breaks(data, n_classes=5) # Asking for 5 classes
[0.0028109620325267315, 2.0935479691252112, 4.205495140049607, 6.178148351609707, 8.09175917180255, 9.997982932254672]
# ^                      ^                    ^                 ^                  ^                 ^
# Lower bound            Upper bound          Upper bound       Upper bound        Upper bound       Upper bound
# 1st class              1st class            2nd class         3rd class          4th class         5th class
# (Minimum value)                                                                                    (Maximum value)
```

- by using the `JenksNaturalBreaks` class that is inspired by `scikit-learn` classes.

The `.fit` and `.group` behavior is slightly different from `jenks_breaks`,
by accepting value outside the range of the minimum and maximum value of `breaks_`,
retaining the input size. It means that fit and group will use only the `inner_breaks_`.
All value below the min bound will be included in the first group and all value higher than the max bound will be included in the last group.

```python
>>> from jenkspy import JenksNaturalBreaks

>>> x = [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11]

>>> jnb = JenksNaturalBreaks(4) # Asking for 4 clusters

>>> jnb.fit(x) # Create the clusters according to values in 'x'
>>> print(jnb.labels_) # Labels for fitted data
... print(jnb.groups_) # Content of each group
... print(jnb.breaks_) # Break values (including min and max)
... print(jnb.inner_breaks_) # Inner breaks (ie breaks_[1:-1])
[0 0 0 1 1 1 2 2 2 3 3 3]
[array([0, 1, 2]), array([3, 4, 5]), array([6, 7, 8]), array([ 9, 10, 11])]
[0.0, 2.0, 5.0, 8.0, 11.0]
[2.0, 5.0, 8.0]

>>> print(jnb.predict(15)) # Predict the group of a value
3

>>> print(jnb.predict([2.5, 3.5, 6.5])) # Predict the group of several values
[1 1 2]

>>> print(jnb.group([2.5, 3.5, 6.5])) # Group the elements into there groups
[array([], dtype=float64), array([2.5, 3.5]), array([6.5]), array([], dtype=float64)]
```

## Exact integer binning

The historical implementation casts values to `float64` and compares
floating-point costs.  This is wrong for integer readings so close that
`float64` cannot tell them apart (for instance `2**53` and `2**53 + 1` are the
same `double`), and it can merge or shift a one-bin difference.

An explicitly opt-in **integer mode** performs the Fisher-Jenks optimization
with exact arbitrary-precision integer/rational arithmetic:

```python
>>> import jenkspy

>>> N = 2 ** 53
>>> jenkspy.jenks_breaks([N, N + 1, N + 2, N + 100], n_classes=2, integer=True)
[9007199254740992, 9007199254740994, 9007199254741092]
```

The default behavior (`integer=False`) is unchanged and still uses the
float64/C implementation and its results.  Integer mode can be selected with
`integer=True`, `exact=True` or `method="integer"`; it also works through
`JenksNaturalBreaks(n_classes=..., integer=True)` and the dedicated
`jenkspy.IntegerJenksNaturalBreaks` class / `jenkspy.integer_jenks_breaks`.

Semantics of the integer mode:

- The objective is the true within-group sum of squared deviations, compared
  with exact mathematical values (cross-multiplied rational costs, no float).
- Rows with identical values are compressed into distinct values with
  multiplicities and can never be split across classes; the runtime scales
  with the number of distinct readings (divide-and-conquer DP optimization,
  with an optional exact C accelerator and a pure-Python fallback), so
  250,000 distinct readings and up to 10 classes are handled.
- When several partitions have the same minimal cost, the one whose internal
  upper bounds (`breaks[1:-1]`), compared from low to high, are
  lexicographically smallest is returned.
- A value exactly equal to an internal upper bound is assigned to the lower
  class (the class whose upper bound it is), matching the regular
  `JenksNaturalBreaks` labeling rule.
- Returned breaks are exact Python `int` values taken from the input.

### Handover reports and break-only re-classification

The integer workflow can emit a JSON-serializable report containing the exact
break integers, the original row labels (when rows are labeled) and the groups
with their labels/values in original within-group order:

```python
>>> from jenkspy import build_integer_report, IntegerBreaks
>>> rows = [("r1", N), ("r2", N + 1), ("r3", N + 2), ("r4", N + 100)]
>>> report = build_integer_report(rows, n_classes=2)
>>> report["breaks"]
[9007199254740992, 9007199254740994, 9007199254741092]
>>> report["groups"][0]["labels"]
['r1', 'r2', 'r3']
```

The next shift only needs the saved breaks to recover the same bin numbers;
it never recomputes them:

```python
>>> next_shift = IntegerBreaks.from_report(report)  # or IntegerBreaks(report["breaks"])
>>> next_shift.classify([N, N + 1, N + 2, N + 100])
[0, 0, 0, 1]
```

The report can also be written/read with `save_integer_report` /
`load_integer_report`, and `JenksNaturalBreaks.from_integer_breaks(breaks)`
builds a fitted-style classifier from saved breaks alone.

## Installation

- **From pypi**

```shell
pip install jenkspy
```

- **From source**

```shell
git clone http://github.com/mthh/jenkspy
cd jenkspy/
pip install .
```

- **For anaconda users**

```shell
conda install -c conda-forge jenkspy
```

## Requirements

- [Numpy](https://numpy.org)

-  Only for building from source: C compiler, Python C headers, setuptools and Cython.


## Motivation:

-  Making a painless installing C extension so it could be used more easily
   as a dependency in an other package (and so learning how to build wheels
   using *appveyor* / *travis* at first - now it uses *GitHub Actions*).
-  Getting the break values! (and fast!). No fancy functionality provided,
   but contributions/forks/etc are welcome.
-  Other python implementations are currently existing but not as fast or not available on PyPi.

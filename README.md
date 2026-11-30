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

### Linked breaks across several measuring stations

`linked_jenks_breaks` handles several stations (e.g. torque benches) that share
some inspected items. Each station keeps its own break values, but an item
measured on several stations must fall into the same class index on every
station. Class centers pool every station's weighted readings of that class and
the minimized objective is the overall weighted within-class sum of squares
around those pooled centers:

```python
>>> from jenkspy import linked_jenks_breaks

>>> # Rows are (item_id, value) or (item_id, value, weight); the same item_id
>>> # links the readings across stations.
>>> station_a = [("P", 0), ("a2", 2), ("Q", 8), ("a10", 10)]
>>> station_b = [("P", 0), ("Q", 4), ("b6", 6), ("b10", 10)]

>>> result = linked_jenks_breaks([station_a, station_b], n_classes=2)
>>> result.inner_breaks_   # re-readable measured breaks, one tuple per station
{0: (2,), 1: (0,)}
>>> result.means_          # pooled weighted center of each class
(0.6666666666666666, 7.6)
>>> result.weights_        # pooled weight of each class
(3.0, 5.0)
>>> result.cost_           # total weighted within-class sum of squares
29.866666666666656
>>> result.class_items_   # original item ids of each class, for cross-checking
{0: ['P', 'a2'], 1: ['Q', 'a10', 'b6', 'b10']}
```

Inner breaks are always actual measured values and use the same `<=` convention
as `predict`: a value equal to a break enters the lower class, so equal values on
a station can never be split. Stations sharing only some items, repeated rows
with equal values and per-row weights are all supported.

Inner breaks can be locked to re-readable measured values. If two locks force a
shared item into different classes, an `InconsistentConstraintsError` is raised
whose `conflicts` attribute reports both lock conditions and the disagreement:

```python
>>> from jenkspy import InconsistentConstraintsError

>>> linked_jenks_breaks([station_a, station_b], 2, locked_breaks={1: 4}).inner_breaks_
{0: (8,), 1: (4,)}  # locking station B at 4 moves station A to 8; Q is low on both

>>> try:
...     linked_jenks_breaks([station_a, station_b], 2, locked_breaks={0: 2, 1: 4})
... except InconsistentConstraintsError as err:
...     err.conflicts[0].item            # 'Q'
...     err.conflicts[0].conditions      # station 0 lock (2,) -> class 1
...                                     # station 1 lock (4,) -> class 0
```

The solver enumerates each station's partitions independently (an additive cost)
and runs a branch-and-bound search with bit-mask constraint propagation, so the
cartesian product of per-station partitions is never materialized;
`n_search_nodes_` and `n_candidate_states_` on the result expose how much was
pruned.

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

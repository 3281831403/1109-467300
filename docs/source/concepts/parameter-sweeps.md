---
jupytext:
  text_representation:
    extension: .md
    format_name: myst
    format_version: 0.13
    jupytext_version: 1.16.4
kernelspec:
  display_name: Python 3 (ipykernel)
  language: python
  name: python3
---

# Parameter Sweeps

```{try-notebook}
```

```{contents} ToC
:depth: 2
```

The `pipefunc.sweep` module provides a convenient way to contruct parameter sweeps.
It was developed before `pipeline.map` which can perform sweep operations in parallel.
However, by itself {class}`pipefunc.sweep.Sweep` might still be useful for cases where you have a pipeline that has no `mapspec`.

```{code-cell} ipython3
from pipefunc.sweep import Sweep

combos = {
    "a": [0, 1, 2],
    "b": [0, 1, 2],
    "c": [0, 1, 2],
}
# This means a Cartesian product of all the values in the lists
# while zipping ("a", "b").
sweep = Sweep(combos, dims=[("a", "b"), "c"])
sweep.list()[:10]  # show the first 10 combinations
```

The function `set_cache_for_sweep` then enables caching for nodes in the pipeline that are expected to be executed two or more times during the parameter sweep.

```python
from pipefunc.sweep import set_cache_for_sweep

set_cache_for_sweep(output_name, pipeline, sweep, min_executions=2, verbose=True)
```

We can now run the sweep using e.g.,

```python
results = [
    pipeline.run(output_name, kwargs=combo, full_output=True) for combo in sweep.list()
]
```

## Declarative exclusion rules

Sweeps can also reject combinations declaratively with `rules`. Each rule maps
parameter names to finite collections of values; a combination is excluded when
**all** parameters in that rule fall inside their collections.

```python
from pipefunc.sweep import Sweep

items = {
    "station": ["A", "B", "A", "A"],
    "gain": [1, 1, 2, 1],
    "day": ["dry", "wet"],
    "method": ["fast", "exact"],
}
sweep = Sweep(
    items,
    dims=[("station", "gain"), "day", "method"],
    rules=[
        {"station": {"A"}, "day": {"wet"}},
        {"gain": {1}, "method": {"exact"}},
    ],
)
sweep.list()
```

Rules differ from the callable `exclude` in three important ways:

- Rules only use the final parameter values that enter the pipeline, so they
  need no arbitrary Python code.
- A combination that matches several rules is still excluded only once.
- Projected counts are computed analytically with
  {meth}`pipefunc.sweep.Sweep.projected_counts`, so parameters that are not
  projected onto are never enumerated individually.

```python
sweep.projected_counts(["gain"])
# {(1,): 4, (2,): 2}
sweep.projected_counts(["station", "gain"])
# {("A", 1): 2, ("B", 1): 2, ("A", 2): 2}
```

The same projection is used by `count_sweep`, which counts how often each
upstream function is called for every combination of its arguments. This makes
it practical to size cache budgets for very large sweeps. The callable
`exclude` and `derivers` options still work exactly as before, but force
`count_sweep` to enumerate the sweep combinations.

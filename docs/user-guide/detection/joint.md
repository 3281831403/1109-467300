# Joint segmentation (`JointDynp`)

## Description

[`JointDynp`][ruptures.detection.joint.JointDynp] segments several signals that
share one time grid while enforcing a common set of change points. It is meant
for situations where an upper level only accepts a few shared boundaries (for
example, shift changes across production lines), while each line keeps its own
finer-grained changes.

The constraints are stated separately for each line:

- the line's own cost function, unchanged (no stacked or smoothed aggregate
  signal is built);
- a maximum total number of change points for that line (`line_max_bkps`), or
  a maximum for its line-specific change points only
  (`line_own_max_bkps`);
- the positions the line may use (`allowed`, or multiples of `jump`);
- the minimum segment length (`min_size`).

The upper level chooses `n_bkps` shared change points (exactly, by default;
use `max_n_bkps` or `exact=False` for an upper bound). Every shared change
point must appear in every line's segmentation. Each line may add its own
change points within its budget.

The objective is the sum of the lines' native segment costs. For a fixed set
of shared boundaries the lines are independent, so each line is solved by
dynamic programming and the costs are added. Shared tuples are enumerated
exactly, which is practical for the small numbers of upper-level shift changes
this API targets.

Per-line budgets are global: one budget covers the whole line. It is **not**
reset for each interval between shared boundaries.

## Result and tie-breaking

`predict` and `fit_predict` return a
[`JointSegmentationResult`][ruptures.detection.joint.JointSegmentationResult]
with:

- `upper_bkps`: shared change points (the final sample is excluded);
- `line_bkps`: each line's actual boundaries, including the final sample;
- `line_costs`: each line's native segment cost sum;
- `total_cost`: the sum of `line_costs`;
- `line_extra_bkps`: each line's non-shared change points.

The result also unpacks as `(upper_bkps, line_bkps, line_costs)` and converts
to a dictionary with `as_dict()`.

Equal-cost solutions are ordered deterministically: first by the shared
boundary sequence, then by the first line's actual boundary sequence, then by
the second line's, and so on, all in increasing order. `candidates()` returns
all feasible solutions in that order.

If no shared layout satisfies every constraint, `predict` raises
[`NoJointSegmentation`][ruptures.detection.joint.NoJointSegmentation]. Its
`conflicts` attribute lists the concrete requirements that clash, such as a
line budget smaller than the shared count, a minimum segment length that
cannot accommodate the requested number of shared points, or an empty shared
candidate set. `explain_infeasibility()` returns the same structures without
raising.

## Usage

```python
import numpy as np
import ruptures as rpt

# Two lines on the same time grid. 甲 changes near 8, 乙 near 12.
line_a = np.concatenate([np.zeros(7), np.full(3, 5.0), np.full(10, 12.0)])
line_b = np.concatenate([np.zeros(12), np.full(8, 6.0)])

algo = rpt.JointDynp(
    models=["l2", "l2"],
    min_size=2,
    jump=1,
    line_max_bkps=[3, 2],
    allowed=[
        [3, 7, 10, 13],
        [10, 12, 13, 14],
    ],
)
result = algo.fit_predict([line_a, line_b], n_bkps=1)

print(result.upper_bkps)  # [10]
print(result.line_bkps)   # [[7, 10, 13, 20], [10, 12, 20]]
print(result.line_costs)  # native costs for each line
```

The shared boundary is 10, not 8: a boundary at 8 is not an allowed position
for 乙, so it cannot be imposed by looking at an overlay of the two lines.

A functional entry point is also available:

```python
result = rpt.joint_segmentation(
    [line_a, line_b],
    n_bkps=1,
    line_max_bkps=[3, 2],
    allowed=[[3, 7, 10, 13], [10, 12, 13]],
    jump=1,
)
```

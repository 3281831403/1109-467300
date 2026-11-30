# Node-Local Scheduling

Some pipelines stage large intermediates on the local disk of a specific worker
node. A spectral batch is a typical example: the acquisition node writes a
freshly decoded shard to its local scratch disk, and calibration/despiking must
read that shard *on the same node*. Calibration results may be small enough to
be read remotely, but the decoded shard cannot be released until every local
consumer has finished with it.

The regular `Pipeline.map(..., scheduling_strategy="eager")` scheduler only
tracks dependencies between functions. It does not know about node capacity or
where an intermediate file lives. `pipefunc.map.LocalityScheduler` adds that
layer without changing how ordinary eager maps run.

## Declarative scheduling

```python
from pipefunc.map import LocalIntermediate, LocalityScheduler, Task

scheduler = LocalityScheduler(
    nodes={"甲": "3GiB", "乙": "3GiB"},
    tasks=[
        Task("decode-A", local_outputs=[LocalIntermediate("shard-A", "2GiB")],
             preferred_nodes=["甲"]),
        Task("calibrate-A", local_inputs=["shard-A"]),
        Task("despike-A", local_inputs=["shard-A"]),
        Task("decode-B", local_outputs=[LocalIntermediate("shard-B", "2GiB")],
             preferred_nodes=["乙"]),
        Task("qc-B", local_inputs=["shard-B"]),
        Task("decode-C", local_outputs=[LocalIntermediate("shard-C", "2GiB")],
             preferred_nodes=["甲", "乙"]),
    ],
    item_id="batch-1",
)
result = scheduler.run()
```

In this example:

- `decode-A` and `decode-B` reserve 2 GiB on 甲 and 乙 respectively.
- `decode-C` needs 2 GiB, but neither node has room while both shards are held.
- `despike-A` can still start on 甲 because it only reads `shard-A`.
- When `despike-A` finishes, `shard-A` is released and `decode-C` starts on 甲.
- `qc-B` keeps `shard-B` pinned on 乙 until it finishes, even if a remote summary
  of B has already completed.

## Capacity and lifetimes

A task reserves `scratch` bytes plus the local size of every intermediate it
produces. The reservation happens when the task *starts*, because a decoder
writes its output while running. A produced intermediate remains reserved until
its last local consumer finishes, fails, or is blocked.

An intermediate marked `remote_readable=True` is stored on shared storage; it
does not consume local scratch, and its consumers may run on any node.

## Preferences are soft

`preferred_nodes` is only a preference. If the preferred node is full but another
node can accept the task, the task starts there. Placement also avoids stranding
ready work: a flexible task will yield a node that only a later task can use.

## Failures and deadlocks

A failed task marks only its transitive successors as blocked; independent
batches continue. If no remaining task can ever start, the scheduler raises
`SchedulingDeadlockError` (or returns it in `result.deadlock` when
`raise_on_deadlock=False`). The report includes:

- the batch/item id;
- per-node capacity and current usage;
- the intermediates still occupying space and their remaining consumers;
- the work that can never start.

## Using a plan with `Pipeline.map`

A `LocalityPlan` connects a real pipeline to the scheduler:

```python
from pipefunc.map import LocalityPlan

plan = LocalityPlan(
    nodes={"甲": "3GiB", "乙": "3GiB"},
    intermediates={"decoded": "2GiB"},
    preferences={"decode": ["甲"]},
    item_id="batch-1",
)
result = pipeline.map(
    inputs={"x": 1},
    locality=plan,
    scheduling_strategy="eager",
)
```

If the plan contains no local intermediates, `Pipeline.map` delegates to the
regular eager implementation, so ordinary pipelines keep their existing
executor behaviour.

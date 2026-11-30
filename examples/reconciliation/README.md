# Offline reconciliation for `most_recent` boards

`DirectFileStore` with `aggregation: :most_recent` reports the most recently
written value per label set. That decision is made from the timestamp each
worker process writes into its own archive. When workers' clocks have different
offsets, "most recently written" is not automatically "the latest real
observation".

This tool reconciles the archives offline. It never changes a data store, an
archive file, or the normal `most_recent` read path. It only answers:

- Which archived observation could be the final one for a label?
- Can a given complete set of candidate observations really appear on one
  board, under one clock assignment per worker?
- If an independently signed card conflicts with the batch, which constraints
  exactly are in conflict?

## Model

Every worker gets one offset for the whole batch:

    true_time = written_at - offset
    offset_min <= worker_offset <= offset_max

The same worker's offset is shared by every label, so the model cannot pick a
different offset for `jia` and `yi`. All arithmetic is exact (`Rational`), so a
confirmed zero is a real value and never a missing observation.

An observation can be the final one for its label only if its true time is
strictly later than every other observation of that label. Evidence entries are
also strict: `before` happened strictly before `after` in true time. Ties are
not treated as ordered.

## Batch file

    {
      "workers": {
        "A": { "offset_min": "0", "offset_max": "4" },
        "B": { "offset_min": "0", "offset_max": "4" }
      },
      "observations": [
        { "id": "jia-A", "label": "jia", "worker": "A", "written_at": "10", "value": "12" },
        { "id": "jia-B", "label": "jia", "worker": "B", "written_at": "11", "value": "7" }
      ],
      "evidence": [
        { "id": "e1", "before": "jia-A", "after": "jia-B" }
      ]
    }

`written_at` is the reading on that worker's clock. `value` is the value stored
by the gauge. Both accept exact decimal strings. `evidence` is the
field-confirmed ordering, as observation ids. `worker`, `written_at`, and
`value` are required; a zero `value` is legitimate.

## Commands

    ./exe/reconciliation possible examples/reconciliation/board-a-b-open.json
    ./exe/reconciliation verify examples/reconciliation/board-a-b-open.json \
      --evidence examples/reconciliation/evidence-jia.json jia=jia-B yi=yi-B
    ./exe/reconciliation audit examples/reconciliation/board-a-b.json \
      --card examples/reconciliation/card-conflict.json
    ./exe/reconciliation explain examples/reconciliation/board-a-b.json

`possible` treats each label independently. This can overstate what is possible
when several labels are shown together, which is why `verify` exists.

`verify` checks one complete selection against a *single* assignment of worker
offsets and confirms the selection's exact stored values, including zeros. Its
`witness` is one concrete offset assignment that satisfies every constraint; you
can recompute every true time from it and check the board yourself.

`audit` reads independent signature cards without touching the batch file. It
reports the minimal conflicting constraint set, keeping evidence and card
sources distinguishable. A card whose constraints conflict with the frozen
batch makes the joint result infeasible, even if each individual ordering is
plausible on its own.

`--evidence` is accepted by `possible`, `verify`, `audit`, and `explain`, so a
field-confirmed ordering can be kept in its own file instead of editing the
sealed batch. Nothing is ever written back to any input file.

Exit codes: `0` feasible/consistent, `1` infeasible or conflicting, `2` usage or
input error, `3` unknown observation/worker/label.

## Worked A/B case

`board-a-b-open.json` is the sealed batch before the field evidence is applied:
A and B each have offsets in `[0, 4]`, `jia` is at A=10/B=11, and `yi` is at
A=12/B=13.

- With no evidence, each label alone can be either A or B.
- With no evidence, `jia=jia-A` together with `yi=yi-B` is impossible on one
  board: it requires A's offset to be more than 1 second below B's, while `yi`
  requires the opposite.
- With `evidence-jia.json` (B's `jia` happened after A's `jia`), both labels can
  only be B, and `verify` confirms the actual final values `jia=7`, `yi=0`.

`board-a-b.json` is the same batch with that evidence embedded, for convenience.

`card-conflict.json` is an independent signature card claiming B's `yi` happened
after A's `yi`. `audit` reports the conflict as the pair of constraints from
`evidence:e1` and `signature_card:card-1`. Neither file is modified.

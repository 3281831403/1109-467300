---
title: Cross-field references and complete diagnostics (Reference)
---

`load` validates one problem at a time and raises immediately. Editors and
linters usually need the opposite: every problem which can already be
confirmed, plus hints about which fields still have to be fixed before a
conclusion can be reached.

`Reference` declares a relationship between two parts of the same document.
`validate_all` reports it without changing `load`.

```python
from strictyaml import (
    Bool, Enum, Int, Map, Optional, Reference, Seq, Str, load, validate_all,
)

target = Map({
    Optional("warehouse", default="east"): Enum(["east", "west"]),
    "name": Enum(["daily", "raw", "events"]),
    Optional("partitioned", default=True): Bool(),
    Optional("timeout"): Int(),
})

source = Map({
    "warehouse": Enum(["east", "west"]),
    "name": Enum(["daily", "raw", "events"]),
    Optional("partition_key"): Str(),
}, reference=Reference("targets", match=("warehouse", "name")))

schema = Map({"targets": Seq(target), "sources": Seq(source)})
```

`Reference(target, match=...)` means:

- each source item refers to the target item whose `match` fields are equal;
- the matched target must be unique;
- when the matched target is partitioned, the source must supply
  `partition_key` (or whatever `require=` names).

The declaration is ignored by `load`, which keeps its fail-fast behaviour:

```python
load(yaml_snippet, schema)  # raises YAMLValidationError on the first problem
```

Use `validate_all` for a complete picture:

```python
result = validate_all(yaml_snippet, schema)

for problem in result.confirmed:   # definitely present
    print(problem.line, problem.column, problem.message)

for hint in result.pending:        # cannot be concluded yet
    print(hint.message, hint.pending_on)
```

Confirmed problems include scalar errors (`invalid-scalar`), missing required
keys (`missing-field`), unexpected keys (`unexpected-field`),
`missing-target`, `missing-partition-key`, `missing-required-field` and
`ambiguous-target`.

A reference problem is only confirmed when the relevant target fields are
valid:

- if a target which could match has an invalid `warehouse` or `name`, the
  source gets a `reference-pending` hint instead of a wrong
  `missing-target`/`missing-partition-key`;
- `pending_on` contains one entry per field which must be fixed first, with
  its own `path`, `pointer` and `line`;
- when two targets are already confirmed to match, `ambiguous-target` is
  reported and both targets appear in `related`.

Defaults are honoured while matching. When a default is what triggers a rule,
the message says so, for example
`partitioned was omitted and defaults to yes`.

Each `Diagnostic` exposes `code`, `message`, `status`, `path`, `pointer`,
`line`, `column`, `field`, `related`, `pending_on` and `defaulted`.
`Diagnostic.as_dict()` is convenient for editor integrations.

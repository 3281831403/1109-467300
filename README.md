# sqlite-transform

![No longer maintained](https://img.shields.io/badge/no%20longer-maintained-red)
[![PyPI](https://img.shields.io/pypi/v/sqlite-transform.svg)](https://pypi.org/project/sqlite-transform/)
[![Changelog](https://img.shields.io/github/v/release/simonw/sqlite-transform?include_prereleases&label=changelog)](https://github.com/simonw/sqlite-transform/releases)
[![Tests](https://github.com/simonw/sqlite-transform/workflows/Test/badge.svg)](https://github.com/simonw/sqlite-transform/actions?query=workflow%3ATest)
[![License](https://img.shields.io/badge/license-Apache%202.0-blue.svg)](https://github.com/dogsheep/sqlite-transform/blob/main/LICENSE)

Tool for running transformations on columns in a SQLite database.

> **:warning: This tool is no longer maintained**
>
> I added a new tool to [sqlite-utils](https://sqlite-utils.datasette.io/) called [sqlite-utils convert](https://sqlite-utils.datasette.io/en/stable/cli.html#converting-data-in-columns) which provides a super-set of the functionality originally provided here. `sqlite-transform` is no longer maintained, and I recommend switching to using `sqlite-utils convert` instead.

## How to install

    pip install sqlite-transform

## parsedate and parsedatetime

These subcommands will run all values in the specified column through `dateutils.parser.parse()` and replace them with the result, formatted as an ISO timestamp or ISO date.

For example, if a row in the database has an `opened` column which contains `10/10/2019 08:10:00 PM`, running the following command:

    sqlite-transform parsedatetime my.db mytable opened

Will result in that value being replaced by `2019-10-10T20:10:00`.

Using the `parsedate` subcommand here would result in `2019-10-10` instead.

In the case of ambiguous dates such as `03/04/05` these commands both default to assuming American-style `mm/dd/yy` format. You can pass `--dayfirst` to specify that the day should be assumed to be first, or `--yearfirst` for the year.

## jsonsplit

The `jsonsplit` subcommand takes columns that contain a comma-separated list, for example a `tags` column containing records like `"trees,park,dogs"` and converts it into a JSON array `["trees", "park", "dogs"]`.

This is useful for taking advantage of Datasette's [Facet by JSON array](https://docs.datasette.io/en/stable/facets.html#facet-by-json-array) feature.

    sqlite-transform jsonsplit my.db mytable tags

It defaults to splitting on commas, but you can specify a different delimiter character using the `--delimiter` option, for example:

    sqlite-transform jsonsplit \
        my.db mytable tags --delimiter ';'

Values within the array will be treated as strings, so a column containing `123,552,775` will be converted into the JSON array `["123", "552", "775"]`.

You can specify a different type for these values using `--type int` or `--type float`, for example:

    sqlite-transform jsonsplit \
        my.db mytable tags --type int

This will result in that column being converted into `[123, 552, 775]`.

## lambda for executing your own code

The `lambda` subcommand lets you specify Python code which will be executed against the column.

Here's how to convert a column to uppercase:

    sqlite-transform lambda my.db mytable mycolumn --code='str(value).upper()'

The code you provide will be compiled into a function that takes `value` as a single argument. You can break your function body into multiple lines, provided the last line is a `return` statement:

    sqlite-transform lambda my.db mytable mycolumn --code='value = str(value)
    return value.upper()'

You can also specify Python modules that should be imported and made available to your code using one or more `--import` options:

    sqlite-transform lambda my.db mytable mycolumn \
        --code='"\n".join(textwrap.wrap(value, 10))' \
        --import=textwrap

The `--dry-run` option will output a preview of the transformation against the first ten rows, without modifying the database.

## Saving the result to a separate column

Each of these commands accepts optional `--output` and `--output-type` options. These can be used to save the result of the transformation to a separate column, which will be created if the column does not already exist.

To save the result of `jsonsplit` to a new column called `json_tags`, use the following:

    sqlite-transform jsonsplit my.db mytable tags \
      --output json_tags

The type of the created column defaults to `text`, but a different column type can be specified using `--output-type`. This example will create a new floating point column called `float_id` with a copy of each item's ID increased by 0.5:

    sqlite-transform lambda my.db mytable id \
      --code 'float(value) + 0.5' \
      --output float_id \
      --output-type float

You can drop the original column at the end of the operation by adding `--drop`.

## Splitting a column into multiple columns

Sometimes you may wish to convert a single column into multiple derived columns. For example, you may have a `location` column containing `latitude,longitude` values which you wish to split out into separate `latitude` and `longitude` columns.

You can achieve this using the `--multi` option to `sqlite-transform lambda`. This option expects your `--code` function to return a Python dictionary: new columns well be created and populated for each of the keys in that dictionary.

For the `latitude,longitude` example you would use the following:

    sqlite-transform lambda demo.db places location \
      --code 'return {
        "latitude": float(value.split(",")[0]),
        "longitude": float(value.split(",")[1]),
      }' --multi

The type of the returned values will be taken into account when creating the new columns. In this example, the resulting database schema will look like this:

```sql
CREATE TABLE [places] (
    [location] TEXT,
    [latitude] FLOAT,
    [longitude] FLOAT
);
```
The code function can also return `None`, in which case its output will be ignored.

You can drop the original column at the end of the operation by adding `--drop`.

## Batch recoding inventory codes (`recode`)

The `recode` command implements a cleaning-order (清洗单) workflow for replacing a
batch of SQLite rows' inventory primary-key codes with approved final codes.
It has two stages — a read-only **precheck** and a transactional **apply** — and
never drops or relaxes existing uniqueness, `CHECK`, `NOT NULL` or foreign-key
constraints. Child tables that reference the inventory key are left to SQLite's
own `ON UPDATE CASCADE` (enable foreign keys in the applying connection, which
the command does); the tool only issues `UPDATE`s against the one requested
native base table.

### Cleaning-order JSON

The order is a JSON object (a file path or inline JSON accepted by the CLI):

```json
{
  "table": "materials",
  "code_column": "code",
  "key_columns": ["warehouse", "code"],
  "rows": [
    {"label": "B行", "key": {"warehouse": "W", "code": "B"},
     "final": "A", "temps": ["X"]},
    {"label": "A行", "key": {"warehouse": "W", "code": "A"},
     "final": "B", "temps": ["Y"]}
  ]
}
```

- `table` is the native SQLite table whose key codes change. Views and virtual
  tables are refused.
- `key_columns` defaults to the table's primary-key columns (in PK order);
  `code_column` is the key column carrying the inventory code and defaults to
  the single PK column or a column named `code`/`sku`/… .
- Each `rows` entry is in **approval order**. `key` gives the row's current full
  primary key (the changing code may also be supplied as `from`); `final` is the
  approved final code; `temps` is the ordered list of temporary codes the
  repairer granted for that row. Every temp code may exist only as an
  intermediate step of the apply transaction — the committed database contains
  only approved final codes.

### Planning rules

1. **Minimum updates first.** The planner searches the row-assignment state with
   iterative-deepening DFS. Each step is one real key `UPDATE` tried inside a
   rolled-back savepoint on a throwaway backup copy, so SQLite itself adjudicates
   every candidate against the live schema: primary-key/unique indexes (using
   each index column's actual collation, e.g. `COLLATE NOCASE`), `CHECK`
   expressions, `NOT NULL` and foreign keys. The first feasible depth is the
   minimum number of updates.
2. **Deterministic tie-break.** Among minimum-length plans, steps are ordered by
   `(approval row index, candidate rank)` where the row's approved `final` ranks
   first and its granted `temps` follow in listed order.
3. **Constraint explanations.** The precheck reports, for every final and every
   temp candidate, whether it is usable now and which existing constraint blocks
   it (constraint/index name, definition and the evaluated row values). A
   collision caused only by another order row still holding the key is marked as
   an ordering conflict; a `CHECK` that rejects a temp for that row's source
   type is a hard block.
4. **Collation-aware finals.** The hypothetical final state is audited through
   probe tables that use the real index collations. Two approved finals that are
   equal under the column's actual collation (for example `Foo` and `foo` under
   `NOCASE`) make the order infeasible with an explicit collision report instead
   of emitting a plan that can only collide.
5. **Stale-plan protection.** A precheck report carries a SHA-256 fingerprint of
   the target table's schema objects, `schema_version` and full row contents,
   plus the current key list. Applying a saved report re-reads the database
   inside `BEGIN IMMEDIATE`; if anything changed after the precheck (for example a
   new row now occupies temp `Y`), apply refuses with `PlanStaleError`, lists the
   added/removed keys and writes nothing. Re-run precheck to get a fresh plan.

### The A/B swap example

For `PRIMARY KEY (warehouse, code)` with rows `(W,A)` and `(W,B)` swapping,
child details referencing `A` and `B` with `ON UPDATE CASCADE`, B row's temp
`X` rejected by `CHECK (code <> 'X' OR source = 'special')` for its source and
A row's temp `Y` valid, the canonical minimum plan is exactly:

```text
1. 行#2「A行」  'A' → 'Y'  [暂号 #1]
2. 行#1「B行」  'B' → 'A'  [审批最终代码]
3. 行#2「A行」  'Y' → 'B'  [审批最终代码]
```

Details stay attached to their original materials (A's details cascade to `B`,
B's details cascade to `A`); `Y` is finally unused and `X` is never written.

### CLI usage

```bash
# Read-only precheck: human report (Chinese) with the plan and blockers
sqlite-transform recode precheck my.db order.json

# Machine-readable report, and save it for guarded application
sqlite-transform recode precheck my.db order.json --json
sqlite-transform recode precheck my.db order.json --write-plan plan.json

# Apply a fresh plan (precheck runs internally first), one atomic transaction
sqlite-transform recode apply my.db order.json

# Apply a saved precheck report; the snapshot fingerprint is verified first
sqlite-transform recode apply my.db --plan plan.json --json

# Preview the apply path without writing
sqlite-transform recode apply my.db order.json --dry-run
```

Alias command paths are also available: `recode check`/`recode plan` for
precheck, `recode run` for apply, the top-level `recode-precheck` /
`recode-apply` commands, and a `rekey` command group with the same subcommands.

### Python API

```python
from sqlite_transform import recode

report = recode.precheck("warehouse.db", order_dict)  # read-only PrecheckReport
print(recode.render_precheck(report))

result = recode.apply_order("warehouse.db", order_dict)   # fresh precheck + apply
# or, after saving/loading a report:
report = recode.load_report_file("plan.json")
result = recode.apply_report("warehouse.db", report)      # fingerprint-checked
```

The workflow is covered by `tests/test_recode.py`, including the canonical swap,
cascade follow-through, `NOCASE` final collisions, minimum-update cycles,
temp/approval tie-breaking, stale-snapshot refusal with no partial writes,
atomic rollback on a failing step, and preservation of all constraints and
unrelated tables.

## Disabling the progress bar

By default each command will show a progress bar. Pass `-s` or `--silent` to hide that progress bar.

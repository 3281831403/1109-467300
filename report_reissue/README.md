# Grouped report reissue

This package answers one question: given a previously signed grouped report
and an approved parameter-table update, which pages must be reprinted, and
which old pages can be reused byte-for-byte?

## Layout

- `templates/` — the Mako chain. `body.mako` includes `group.mako` per
  customer; `group.mako` includes `row.mako` per detail; `row.mako` includes
  `detail.mako`. `separator.mako` is the no-amount divider published by the
  previous customer's tail or the next customer's opening.
- `filters.py` — the two blank-line filters and the review marker.
- `render.py` — renders with Mako, assigns every body line an owning
  customer, paginates, and stamps each page footer `-- page N of TOTAL`.
- `model.py` — `Customer`, `ReportParams`, `Page`, `Manifest`, `ReissuePlan`,
  and the approved `ParameterTable`.
- `plan.py` — searches separator ownership, enforces locked pages, minimises
  reprints, and breaks ties by the lexicographically smallest page set.
  `approved_reissue()` applies the approved parameter table and returns the
  plan.
- `demo.py` — `python -m report_reissue.demo` prints an example plan.
- `cli.py` — `python -m report_reissue.cli plan input.json`.

## Rules encoded

- Body text is produced by Mako only. `render_body()` is the exact stamped
  content; `page.body_lines` reassemble it line-for-line.
- A page is reusable only when its bytes, page number, and `owners` all match
  (see `Page.reusable_as`). New pages count as one reprint each.
- `Page.samples` is the downstream key `(customer, line_within_page)`;
  `Page.out_bytes` / `byte_hex` are the stamped bytes; `Page.checked_line`
  survives reuse.
- `ReportParams.split_group` / `split_at` make a non-empty group genuinely
  occupy two page sections. The footer of the intermediate page reads the
  full report total.
- `ReportParams.locked_pages` are hard constraints. If no side choice keeps
  them, `plan.feasible` is false and `plan.conflicts` lists each page,
  customer, and line that conflicts.
- `allowed_sides` may be a single side for every separator or one approved
  choice per boundary.

## Example

```python
from report_reissue import Customer, ReportParams
from report_reissue.render import build_manifest
from report_reissue.plan import plan_reissue

customers = [
    Customer("C1", "One", "North", "10.00", ("d1", "d2")),
    Customer("C2", "Two", "South", "20.00", ("d3",)),
]
params = ReportParams(page_size=3, separator_print="mark")
old = build_manifest(customers, params)

updated = [
    Customer(c.code, c.name, "Changed" if c.code == "C2" else c.region,
             c.amount, c.details)
    for c in customers
]
plan = plan_reissue(updated, params, old, ["prev", "next"])
print(plan.reprint_count, plan.reprinted_pages)
```

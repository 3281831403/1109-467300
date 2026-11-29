# Station scheduling workflow regression tests

Run with:

```
.venv/bin/pytest tests/regression -q
```

The suite models the editor flow:

1. `load` the template (one `station`, `endpoint` carries `# 班长签发`,
   `retry: 3`, `window: [4, 5]`) and the manifest (north, south and a
   no-change station with its own commented window) as nested mappings.
2. Assign the *same loaded template station node* into target stations, in
   both orders (north first, south first).
3. Delete north's `retry`, change one south window item and import east from
   the still-open template.

After every operation the harness checks both open documents twice:

- what the application reads now (`.data` on the two open objects);
- what saving and reopening each object would hand the next shift
  (`.as_yaml()` followed by `load`).

`station_workflow.py` is the reusable harness. It renders documents from
`StationData` values, generates operations and classifies failures:

| Category | Meaning |
| --- | --- |
| `wrong_station` | A station changed although the current operation should not touch it. |
| `target_not_updated` | The intended station did not receive the current operation. |
| `import_wrong_snapshot` | A later import received a changed template snapshot. |
| `template_memory_changed` | Template `.data` changed while it must stay fixed. |
| `template_saved_divergence` | Template `.data` still reads the original value but `.as_yaml()` + `load` hands a changed value. |
| `manifest_saved_divergence` | The open manifest and a save/reload of it disagree. |
| `comment_lost` / `comment_changed` | Values are fine but a comment moved or disappeared. |

`test_station_workflow.py` covers:

- the full order x window-length x edited-index x reopen-position matrix;
- import-only, individual north/south edit and interleaved controls;
- the exact canonical brief values (`retry: 3`, `window: [4, 5]`, south
  item 0 -> `9`);
- negative controls that assert wrong-station and comment-loss diagnoses are
  distinct.

The matrix is generated deterministically from explicit parameters, so case
names and values are reproducible. Reopen cases are split into a clean group
and a known-deviation group. The latter marks only the known shared-template
node aliasing as `xfail`, and only after the later east import and all normal
path checks have run.

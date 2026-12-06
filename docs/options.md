# Options

The command line version of migra includes a number of options for getting the diff output you desire. If using the API, similarly named options are available on the Migration object.

## `--unsafe`

Migra refuses to emit statements that really drop objects, drop columns, truncate or delete rows. The check reads SQL syntax, not raw wording: a `COMMENT ON` whose text says "drop", a quoted object name, a string literal or a function body is not a destructive statement. Adding `--unsafe` disables this check. Remember, always review generated statements before running them!

## `migra-precheck` (archive/migration precheck)

`migra-precheck` checks already-generated DDL against a trusted target catalog
summary, the source dependency table and an explicit approval list. It never
connects to a database.

    migra-precheck plan.json --output-dir out/

`plan.json` carries:

- `ddl` (a string or list of statements) or `ddl_file` (the real `Statements.sql`);
- `catalog` — the target catalog summary; each object has a `schema`, `name`,
  `kind` and optional `column`/`arguments`, plus optional `dependents`;
- `dependencies` — source-side `{"dependent": ..., "depends_on": ...}` edges;
- `approvals` — the explicitly approved objects, using the same fields.

Object identity is always the schema-qualified name plus kind (and column or
function arguments where relevant). A view named `report_v` in `archive` is not
the same object as `public.report_v`; an approval for one does not cover the
other. Approvals match exactly: a table approval does not cover a column drop,
and a column approval does not cover a whole-table drop.

The check judges what each statement actually does:

- `drop`/`truncate`/`delete` and `alter table ... drop column` need an approval
  for the exact object (and column, for a column).
- `alter table ... alter column ... type` is reported as `pending`: whether it
  rewrites or truncates stored values cannot be judged from DDL text alone.
- `DROP ... CASCADE` additionally needs approval for every dependent reached
  through the dependency table and the catalog's `dependents`, followed
  transitively.
- Function/procedure bodies, `DO` blocks, `CALL`, and `DROP OWNED BY` are
  reported as `pending` (`opaque_body`); they are never guessed at.
- If no approval table is supplied at all, destructive statements are `pending`,
  not silently allowed.

Exit status is `0` when the plan is allowed, `4` when it is blocked, and `3`
when it has pending items. When allowed, the real input DDL is written to
`Statements.sql`. When blocked, `Statements.sql` is not produced and
`precheck.json` names each original object, the statement text and its
`Statements.sql` line/column.

## `--schema [SCHEMA_NAME]`

Specify a single schema to diff.

## `--exclude_schema [SCHEMA_NAME]`

Specify a single schema to exclude, including all other schemas in the diff.

## `--create-extensions-only`

Only output create extension statements, nothing else. This is useful when you have extensions as part of a setup script for a single schema: Those extensions need to be installed, but extensions are usually not installed in a custom schema.

You'd generate a setup script in two steps:

- Generate the necessary create extension if not exists... statements.
- Generate the schema changes with --schema-only.

Then combine the output of 1 and 2 into a single database sync script.

## `--with-privileges`

This tells migra to spit out permission-related change statements (grant/revoke). This is False by default: Often one is comparing databases from different environments, where the users and permissions are completely different and not something one would want to sync.

## `--force-utf8`

Some folks have reported unicode character output issues on windows command lines. This flag often fixes it!
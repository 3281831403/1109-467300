from __future__ import unicode_literals

import json
import os

import pytest

from migra.precheck import (
    ALLOWED,
    BLOCKED,
    PENDING,
    ApprovalTable,
    CatalogSummary,
    DependencyTable,
    analyze_sql,
    load_json,
    main,
    precheck,
    precheck_plan,
    split_statements,
    statement_is_destructive,
)
from migra.statements import Statements


def statuses(result):
    return {(f.status, f.code) for f in result.findings}


def test_comment_wording_is_not_a_drop():
    sql = "comment on table \"public\".\"report\" is 'drop the stale figures nightly';"
    assert analyze_sql(sql) == []
    assert not statement_is_destructive(sql)


def test_comments_and_literals_are_not_statements():
    sql = "-- drop table x;\nselect 'drop table x';\n/* drop view y; */"
    assert analyze_sql(sql) == []
    assert not statement_is_destructive(sql)


def test_real_drop_inside_function_body_is_opaque_not_drop():
    sql = (
        "create or replace function f() returns void as $$ "
        "begin execute 'drop table x'; end $$ language plpgsql;"
    )
    actions = analyze_sql(sql)
    assert [a.operation for a in actions] == ["opaque"]
    assert actions[0].object.name == "f"
    assert not statement_is_destructive(sql)


def test_drop_at_last_item_of_multi_action_alter_is_found():
    sql = (
        "alter table \"public\".\"ledger\" "
        "add column \"memo\" text, "
        "alter column \"total\" set default 0, "
        "drop column \"legacy_note\";"
    )
    actions = analyze_sql(sql)
    assert [(a.operation, a.object.identity()) for a in actions] == [
        ("drop_column", "public.ledger.legacy_note")
    ]
    assert actions[0].statement.line == 1


def test_final_clause_that_hides_a_drop_is_not_trusted_by_prefix():
    safe_prefix = "alter table public.numbers add column if not exists \"drop_note\" text"
    hidden = safe_prefix + ", drop column \"protected_value\";"
    assert not statement_is_destructive(safe_prefix + ";")
    assert statement_is_destructive(hidden)


def test_same_named_view_in_another_schema_is_a_different_object():
    catalog = CatalogSummary.from_document(
        {
            "objects": [
                {"object": "public.report_v", "kind": "view"},
                {"object": "archive.report_v", "kind": "view"},
            ]
        }
    )
    dependencies = DependencyTable.from_document(
        {
            "edges": [
                {"dependent": "public.reader", "depends_on": "public.report_v"},
                {"dependent": "archive.reader", "depends_on": "archive.report_v"},
            ]
        }
    )
    statements = Statements(
        [
            'drop view if exists "public"."report_v";',
            'drop view if exists "archive"."report_v";',
        ]
    )
    result = precheck(
        statements,
        catalog=catalog,
        dependencies=dependencies,
        approvals=[{"object": "public.report_v", "kind": "view"}],
    )
    assert result.status == BLOCKED
    assert [(f.object.identity(), f.status) for f in result.blocked] == [
        ("archive.report_v", BLOCKED)
    ]


def test_cascade_dependents_need_their_own_approval():
    catalog = CatalogSummary.from_document(
        {"objects": [{"object": "public.report_v", "kind": "view"}]}
    )
    dependencies = DependencyTable.from_document(
        {"edges": [{"dependent": "public.reader", "depends_on": "public.report_v"}]}
    )
    result = precheck(
        ['drop view if exists "public"."report_v" cascade;'],
        catalog=catalog,
        dependencies=dependencies,
        approvals=[{"object": "public.report_v", "kind": "view"}],
    )
    assert [(f.code, f.object.identity(), f.via.identity()) for f in result.blocked] == [
        ("unapproved_cascade", "public.reader", "public.report_v")
    ]


def test_truncate_and_delete_clear_protected_data():
    result = precheck(
        ["truncate table public.orders;", "delete from public.customers where id = 1;"],
        approvals=[{"schema": "public", "name": "orders", "kind": "table"}],
    )
    assert [(f.code, f.object.identity()) for f in result.blocked] == [
        ("unapproved_object", "public.customers")
    ]


def test_unapproved_but_mentioned_word_is_not_blocked():
    result = precheck(
        ["comment on table public.t is 'drop everything';"],
        approvals=[],
    )
    assert result.status == ALLOWED
    assert result.publishable


def test_opaque_bodies_are_pending_not_blocked():
    result = precheck(
        ["do $$ begin execute 'drop table t'; end $$;"],
        approvals=[],
    )
    assert result.status == PENDING
    assert statuses(result) == {(PENDING, "opaque_body")}
    assert result.publishable is False


def test_missing_approval_input_is_pending_not_silent():
    result = precheck(["drop table public.t;"])
    assert result.status == PENDING
    assert statuses(result) == {(PENDING, "approvals_missing")}


def test_index_drop_still_needs_coverage():
    result = precheck(
        ["drop index if exists public.t_a_idx;"],
        approvals=[],
    )
    assert result.status == BLOCKED
    assert result.blocked[0].object.identity() == "public.t_a_idx"


def test_blocked_report_names_object_and_statement(tmp_path):
    plan = load_json("tests/FIXTURES/precheck/sample-blocked.json")
    result = precheck_plan(plan)
    blocked = {f.object.identity(): f for f in result.blocked}
    assert "archive.report_v" in blocked
    finding = blocked["archive.report_v"]
    assert finding.statement.index == 4
    assert finding.statement.text.startswith('drop view if exists "archive"."report_v"')
    assert finding.statement.file == "Statements.sql"
    assert finding.reason


def test_publishable_plan_exports_actual_statements():
    plan = load_json("tests/FIXTURES/precheck/sample-blocked.json")
    plan["approvals"]["approved"].append(
        {"object": "archive.report_v", "kind": "view"}
    )
    result = precheck_plan(plan)
    assert result.status == ALLOWED
    assert result.publishable


def test_cli_writes_ddl_only_when_approved(tmp_path):
    plan = load_json("tests/FIXTURES/precheck/sample-blocked.json")
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(json.dumps(plan), encoding="utf-8")

    out = tmp_path / "blocked"
    assert main([str(plan_path), "--output-dir", str(out)]) == 4
    assert not (out / "Statements.sql").exists()
    report = json.loads((out / "precheck.json").read_text(encoding="utf-8"))
    assert report["status"] == BLOCKED
    object_names = {f["object"]["name"] for f in report["findings"]}
    assert "report_v" in object_names

    plan["approvals"]["approved"].append({"object": "archive.report_v", "kind": "view"})
    plan_path.write_text(json.dumps(plan), encoding="utf-8")
    out = tmp_path / "allowed"
    assert main([str(plan_path), "--output-dir", str(out)]) == 0
    assert (out / "Statements.sql").exists()
    text = (out / "Statements.sql").read_text(encoding="utf-8")
    assert "comment on table" in text
    assert 'drop view if exists "archive"."report_v"' in text


def test_cli_pending_plan_has_explicit_status(tmp_path):
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(
        json.dumps(load_json("tests/FIXTURES/precheck/sample-pending.json")),
        encoding="utf-8",
    )
    out = tmp_path / "pending"
    assert main([str(plan_path), "--output-dir", str(out)]) == 3
    report = json.loads((out / "precheck.json").read_text(encoding="utf-8"))
    assert report["status"] == PENDING
    assert any(f["status"] == PENDING and f["code"] == "opaque_body" for f in report["findings"])
    assert not (out / "Statements.sql").exists()


def test_cli_safe_wording_with_no_changes_is_allowed(tmp_path):
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(
        json.dumps(load_json("tests/FIXTURES/precheck/sample-safe-pending.json")),
        encoding="utf-8",
    )
    out = tmp_path / "safe"
    result = precheck_plan(load_json(str(plan_path)))
    assert result.status == PENDING  # function body is opaque
    assert main([str(plan_path), "--output-dir", str(out)]) == 3
    assert not any(f.code == "unapproved_object" for f in result.findings)


def test_destructive_detection_ignores_comment_wording_but_sees_hidden_column_drop():
    assert not statement_is_destructive(
        "comment on table t is 'drop nothing';"
    )
    assert statement_is_destructive(
        'alter table t add column \"drop_note\" text, drop column \"protected_col\";'
    )


def test_sample_source_blocks_only_the_unapproved_same_name_view(tmp_path):
    plan = load_json("tests/FIXTURES/precheck/sample-source-plan.json")
    result = precheck_plan(plan)
    assert result.status == BLOCKED
    assert result.parsed_count == 3
    identities = {f.object.identity() for f in result.blocked}
    assert "archive.sample_a" in identities
    assert "public.sample_a" not in identities
    assert result.statements.source == "sample-source.sql"

    out = tmp_path / "out"
    assert main(
        ["tests/FIXTURES/precheck/sample-source-plan.json", "--output-dir", str(out)]
    ) == 4
    assert not (out / "Statements.sql").exists()
    report = json.loads((out / "precheck.json").read_text(encoding="utf-8"))
    blocked = {
        (f["object"]["schema"], f["object"]["name"]): f for f in report["findings"]
    }
    archive = blocked[("archive", "sample_a")]
    assert archive["statement"]["line"] == 7
    assert archive["statement"]["text"].startswith('drop view if exists "archive"."sample_a"')


def test_validation_case_hidden_protected_column_is_blocked():
    sql = open(
        "tests/FIXTURES/precheck/hidden-protected-column.sql", encoding="utf-8"
    ).read()
    assert statement_is_destructive(sql)
    result = precheck(
        [sql],
        approvals=[{"schema": "public", "name": "protected_numbers", "kind": "table"}],
    )
    assert result.status == BLOCKED
    assert [(f.code, f.object.identity()) for f in result.blocked] == [
        ("unapproved_object", "public.protected_numbers.protected_value")
    ]


def test_validation_case_dangerous_wording_but_no_change_is_allowed():
    sql = open(
        "tests/FIXTURES/precheck/dangerous-wording-only.sql", encoding="utf-8"
    ).read()
    assert not statement_is_destructive(sql)
    result = precheck([sql], approvals=[])
    assert result.status == ALLOWED
    assert result.publishable
    assert not result.findings


def test_cascade_closure_is_transitive():
    catalog = {"objects": [{"object": "public.root", "kind": "view"}]}
    dependencies = {
        "edges": [
            {"dependent": "public.mid", "depends_on": "public.root"},
            {"dependent": "public.leaf", "depends_on": "public.mid"},
        ]
    }
    result = precheck(
        ['drop view if exists "public"."root" cascade;'],
        catalog=catalog,
        dependencies=dependencies,
        approvals=[{"object": "public.root", "kind": "view"}],
    )
    blocked = {f.object.identity() for f in result.blocked}
    assert blocked == {"public.mid", "public.leaf"}


def test_table_approval_does_not_cover_column_drop():
    result = precheck(
        ["alter table public.t drop column c;"],
        approvals=[{"schema": "public", "name": "t", "kind": "table"}],
    )
    assert result.status == BLOCKED
    assert result.blocked[0].object.identity() == "public.t.c"


def test_ddl_file_preserves_exact_statements_bytes(tmp_path):
    source = tmp_path / "Statements.sql"
    original = (
        "comment on table public.r is 'drop is just a word';\n\n"
        "alter table public.r add column note text;\n\n"
    )
    source.write_text(original, encoding="utf-8")
    plan = {
        "ddl_file": str(source),
        "catalog": {"objects": [{"object": "public.r", "kind": "table"}]},
        "dependencies": {"edges": []},
        "approvals": {"approved": []},
    }
    result = precheck_plan(plan)
    assert result.status == ALLOWED
    out = tmp_path / "out"
    (tmp_path / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    assert main([str(tmp_path / "plan.json"), "--output-dir", str(out)]) == 0
    assert (out / "Statements.sql").read_text(encoding="utf-8") == original
    assert result.statements.source == "Statements.sql"


def test_bare_name_matching_two_schemas_is_pending():
    plan = {
        "ddl": ['drop view if exists "report_v";'],
        "catalog": {
            "objects": [
                {"object": "public.report_v", "kind": "view"},
                {"object": "archive.report_v", "kind": "view"},
            ]
        },
        "dependencies": {"edges": []},
        "approvals": {"approved": [{"object": "public.report_v", "kind": "view"}]},
    }
    result = precheck_plan(plan)
    assert result.status == PENDING
    assert statuses(result) == {(PENDING, "ambiguous_object")}
    assert not result.publishable


def test_unqualified_name_resolves_when_only_one_schema_matches():
    plan = {
        "ddl": ["drop table t;"],
        "catalog": {"objects": [{"object": "public.t", "kind": "table"}]},
        "dependencies": {"edges": []},
        "approvals": {"approved": [{"object": "public.t", "kind": "table"}]},
    }
    result = precheck_plan(plan)
    assert result.status == ALLOWED
    assert result.actions[0].object.identity() == "public.t"


def test_function_approval_must_match_signature():
    base = [{"schema": "public", "name": "f", "kind": "function"}]
    no_signature = precheck(["drop function public.f(int);"], approvals=base)
    assert no_signature.status == BLOCKED
    with_signature = precheck(
        ["drop function public.f(int);"],
        approvals=[{"schema": "public", "name": "f", "kind": "function", "arguments": "(int)"}],
    )
    assert with_signature.status == ALLOWED
    assert with_signature.actions[0].object.identity() == "public.f(int)"


def test_schema_cascade_expands_catalog_membership():
    plan = {
        "ddl": ["drop schema archive cascade;"],
        "catalog": {
            "objects": [
                {"object": "public.t", "kind": "table"},
                {"object": "archive.t", "kind": "table"},
                {"object": "archive.v", "kind": "view"},
            ]
        },
        "dependencies": {"edges": []},
        "approvals": {"approved": [{"object": "archive", "kind": "schema"}]},
    }
    result = precheck_plan(plan)
    assert result.status == BLOCKED
    assert {f.object.identity() for f in result.blocked} == {"archive.t", "archive.v"}

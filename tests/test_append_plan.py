"""Tests for the sealed-TOML append planner (``tomli_w.append``).

These cases encode the task's contract: byte-exact suffix-only edits,
scope/declaration ordering, the two-``[[job]]`` tail, the dotted-closed
vs implicit-parent distinction, rejection of the first-job backfill,
shared headers for dozens of fields, minimal appended bytes and a single
whole-document parse per planning run.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import tomli_w
from tomli_w import append as append_module
from tomli_w.append import (
    CODE_AOT_INDEX_UNREACHABLE,
    CODE_HEADER_ALREADY_DECLARED,
    plan_append,
    scan_structure,
)

if sys.version_info >= (3, 11):
    import tomllib as tomli
else:  # pragma: no cover
    import tomli


WORKSPACE = Path(__file__).resolve().parent.parent
SRC = WORKSPACE / "src"

JOBS_SEALED = """\
# sealed inbox configuration
[meta]
schema_version = 1
inbox = "receiving-desk"

[[job]]
id = "job-001"
name = "first-job"

[job.inputs]
source = "upstream-a"
retries = 1

[[job]]
id = "job-002"
name = "last-job"

[job.inputs]
source = "upstream-b"
timeout_sec = 30
"""

JOBS_CHAIN_ITEMS = [
    {
        "id": "last-inputs-line-queue",
        "target": "job.inputs",
        "fields": {"queue": "inbox"},
        "methods": ["active_scope", "dotted"],
    },
    {
        "id": "last-inputs-line-batch",
        "target": ["job", 1, "inputs"],
        "fields": {"batch_size": 7},
        "methods": ["active_scope"],
    },
    {
        "id": "last-result",
        "target": ["job", 1, "result"],
        "fields": {"status": "succeeded", "duration_ms": 42},
        "methods": ["header", "dotted"],
    },
    {
        "id": "last-result-audit",
        "target": ["job", 1, "result", "audit"],
        "fields": {"written_by": "receiver", "checked": True},
        "methods": ["header"],
    },
]

EXPECTED_CHAIN_PATCH = """\
queue = "inbox"
batch_size = 7
[job.result]
status = "succeeded"
duration_ms = 42
[job.result.audit]
written_by = "receiver"
checked = true
"""

FIRST_JOB_BACKFILL = {
    "id": "first-job-result-backfill",
    "target": ["job", 0, "result"],
    "fields": {"status": "backfilled"},
    "methods": ["header", "dotted", "active_scope"],
}

SCOPE_JOINT_SEALED = """\
dotted.closed.leaf = 1
dotted.closed.label = "dotted-only"

[implicit.child]
deep = 2
"""

DOTTED_ONLY_SEALED = """\
dotted.only.note = "created by dotted keys"
dotted.only.kind = "closed"
"""

IMPLICIT_PARENT_SEALED = """\
[svc.http]
port = 8080
"""


def test_package_exports_planner() -> None:
    assert tomli_w.plan_append is plan_append
    assert append_module.plan is plan_append


def test_scanner_models_job_tail_scope_and_declarations() -> None:
    scan = scan_structure(JOBS_SEALED)
    assert scan.eof_header == ("job", "inputs")
    assert {event.path for event in scan.headers if event.aot} == {("job",)}
    assert ("job", "inputs") in scan.declared
    assert ("meta",) in scan.declared
    # The dotted chain in the scope fixture declares every prefix.
    scope_scan = scan_structure(SCOPE_JOINT_SEALED)
    assert ("dotted",) in scope_scan.declared
    assert ("dotted", "closed") in scope_scan.declared
    assert ("implicit", "child") in scope_scan.declared
    # The implicit parent itself was never header-declared.
    assert ("implicit",) not in scope_scan.declared


def test_jobs_chain_patch_is_exact_minimal_and_verifiable() -> None:
    report = plan_append(JOBS_SEALED, {"items": JOBS_CHAIN_ITEMS})

    assert report.ok is True
    assert report.status == "ok"
    assert report.parse_ok is True
    assert report.preserved is True
    assert report.patch == EXPECTED_CHAIN_PATCH
    assert report.appended_bytes == len(EXPECTED_CHAIN_PATCH.encode("utf-8")) == 140
    assert report.original_bytes == len(JOBS_SEALED.encode("utf-8"))

    original_bytes = JOBS_SEALED.encode("utf-8")
    augmented = original_bytes + report.patch.encode("utf-8")
    assert augmented[: len(original_bytes)] == original_bytes

    obj = tomli.loads(augmented.decode("utf-8"))
    assert len(obj["job"]) == 2
    assert "result" not in obj["job"][0]
    assert obj["job"][0]["inputs"] == {"source": "upstream-a", "retries": 1}
    assert obj["job"][1]["inputs"] == {
        "source": "upstream-b",
        "timeout_sec": 30,
        "queue": "inbox",
        "batch_size": 7,
    }
    assert obj["job"][1]["result"] == {
        "status": "succeeded",
        "duration_ms": 42,
        "audit": {"written_by": "receiver", "checked": True},
    }

    locations = {item_id: entries[0] for item_id, entries in report.locations.items()}
    assert locations["last-inputs-line-queue"]["toml_path"] == "job[1].inputs"
    assert locations["last-inputs-line-batch"]["toml_path"] == "job[1].inputs"
    assert locations["last-result"]["toml_path"] == "job[1].result"
    assert locations["last-result-audit"]["toml_path"] == "job[1].result.audit"
    assert all(
        entry["verified"]
        for entries in report.locations.values()
        for entry in entries
    )

    methods = {block["node"]: block["method"] for block in report.blocks}
    assert methods["job[1].inputs"] == "active_bare"
    assert methods["job[1].result"] == "header"
    assert methods["job[1].result.audit"] == "header"


def test_inputs_lines_precede_result_header_ordering() -> None:
    report = plan_append(JOBS_SEALED, {"items": JOBS_CHAIN_ITEMS})
    patch = report.patch
    assert patch.index('queue = "inbox"') < patch.index("batch_size = 7")
    assert patch.index("batch_size = 7") < patch.index("[job.result]")
    assert patch.index("[job.result]") < patch.index("[job.result.audit]")

    # The documented trap: jump to [job.result] first and then reopen the
    # already-declared [job.inputs] explicit table -> whole append fails.
    wrong_order = (
        JOBS_SEALED
        + '[job.result]\nstatus = "x"\n\n[job.inputs]\nqueue = "y"\n'
    )
    with pytest.raises(tomli.TOMLDecodeError):
        tomli.loads(wrong_order)

    # Bare lines emitted after a result header silently land in result, which
    # is exactly why the active-scope lines must be the suffix prefix.
    misdirected = tomli.loads(JOBS_SEALED + '[job.result]\nqueue = "y"\n')
    assert "queue" in misdirected["job"][1]["result"]
    assert "queue" not in misdirected["job"][1]["inputs"]


def test_first_job_backfill_is_reported_not_appliable() -> None:
    report = plan_append(JOBS_SEALED, {"items": [FIRST_JOB_BACKFILL]})

    assert report.ok is False
    assert report.status == "infeasible"
    assert report.first_failure is not None
    assert report.first_failure["code"] == CODE_AOT_INDEX_UNREACHABLE
    assert report.patch == ""
    assert report.appended_bytes == 0
    assert report.blocks == []
    assert report.locations["first-job-result-backfill"] == []

    augmented = JOBS_SEALED.encode() + report.patch.encode()
    obj = tomli.loads(augmented.decode())
    assert len(obj["job"]) == 2
    assert "result" not in obj["job"][0]
    assert "result" not in obj["job"][1]

    # In a joint batch the feasible last-job chain is still planned at the
    # minimum byte count, while the first-job item is the first failure.
    joint = plan_append(
        JOBS_SEALED,
        {"items": [FIRST_JOB_BACKFILL, *JOBS_CHAIN_ITEMS]},
    )
    assert joint.ok is False
    assert joint.first_failure["item_id"] == "first-job-result-backfill"
    assert joint.first_failure["code"] == CODE_AOT_INDEX_UNREACHABLE
    assert joint.patch == EXPECTED_CHAIN_PATCH
    assert len(joint.failures) == 1
    joint_obj = tomli.loads((JOBS_SEALED + joint.patch).encode().decode())
    assert len(joint_obj["job"]) == 2
    assert "result" in joint_obj["job"][1]
    assert "result" not in joint_obj["job"][0]


def test_dotted_closed_header_rejected_but_implicit_parent_accepted() -> None:
    closed_item = {
        "id": "dotted-closed-open-header",
        "target": "dotted.closed",
        "fields": {"extra": 9},
        "methods": ["header"],
    }
    implicit_item = {
        "id": "implicit-parent-add-header",
        "target": "implicit",
        "fields": {"owner": "receiving-desk", "ttl_sec": 60},
        "methods": ["header"],
    }

    joint = plan_append(SCOPE_JOINT_SEALED, {"items": [closed_item, implicit_item]})
    assert joint.ok is False
    assert joint.first_failure["code"] == CODE_HEADER_ALREADY_DECLARED
    assert joint.first_failure["item_id"] == "dotted-closed-open-header"
    assert [failure["code"] for failure in joint.failures] == [
        CODE_HEADER_ALREADY_DECLARED
    ]

    # The bundle only carries the accepted implicit-parent supplement; the
    # dotted-closed position is never reopened with a header.
    assert joint.patch == (
        '[implicit]\nowner = "receiving-desk"\nttl_sec = 60\n'
    )
    assert "[dotted.closed]" not in joint.patch
    assert joint.locations["implicit-parent-add-header"][0]["verified"] is True
    assert joint.locations["dotted-closed-open-header"] == []

    obj = tomli.loads(SCOPE_JOINT_SEALED + joint.patch)
    assert obj["dotted"]["closed"] == {"leaf": 1, "label": "dotted-only"}
    assert obj["implicit"]["child"] == {"deep": 2}
    assert obj["implicit"]["owner"] == "receiving-desk"
    assert obj["implicit"]["ttl_sec"] == 60

    # The closed position is still supplementable through approved dotted
    # keys, which add to the existing table instead of redeclaring it.
    dotted_report = plan_append(
        DOTTED_ONLY_SEALED,
        {
            "items": [
                {
                    "id": "dotted-continuation",
                    "target": "dotted.only",
                    "fields": {"extra": 9, "tag": "continued"},
                    "methods": ["dotted"],
                }
            ]
        },
    )
    assert dotted_report.ok is True
    assert dotted_report.patch == (
        "dotted.only.extra = 9\ndotted.only.tag = \"continued\"\n"
    )
    dotted_obj = tomli.loads(DOTTED_ONLY_SEALED + dotted_report.patch)
    assert dotted_obj["dotted"]["only"] == {
        "note": "created by dotted keys",
        "kind": "closed",
        "extra": 9,
        "tag": "continued",
    }

    # A genuinely implicit parent (created only by a deeper header) accepts
    # a later explicit header of its own path.
    parent_report = plan_append(
        IMPLICIT_PARENT_SEALED,
        {"items": [{"id": "add-parent", "target": "svc", "fields": {"owner": "x"},
                    "methods": ["header"]}]},
    )
    assert parent_report.ok is True
    parent_obj = tomli.loads(IMPLICIT_PARENT_SEALED + parent_report.patch)
    assert parent_obj["svc"] == {"http": {"port": 8080}, "owner": "x"}


def test_dozens_of_fields_share_one_header_and_active_scope_lines_first() -> None:
    sealed = "[inbox]\nversion = 1\nmode = \"sealed-append\"\n"
    items = [
        {"id": "active-queue-depth", "target": "inbox",
         "fields": {"queue_depth": 12}, "methods": ["active_scope"]},
        {"id": "active-poll-ms", "target": "inbox",
         "fields": {"poll_interval_ms": 250}, "methods": ["active_scope"]},
    ]
    values = [
        ("retention_days", 30), ("max_batch", 128), ("compress", True),
        ("region", "cn-north"), ("endpoint", "https://example.invalid/inbox"),
        ("sample_rate", 0.1), ("locale", "zh-CN"), ("tag", "v1"),
    ] * 5
    assert len(values) == 40
    for index, (key, value) in enumerate(values):
        items.append(
            {
                "id": f"meta-opt-{index:02d}",
                "target": "inbox.meta",
                "fields": {f"opt_{index:02d}_{key}": value},
                "methods": ["header"],
            }
        )

    report = plan_append(sealed, {"items": items})
    assert report.ok is True, report.failures
    header_lines = [line for line in report.patch.splitlines() if line.startswith("[")]
    assert header_lines == ["[inbox.meta]"]
    assert report.patch.startswith(
        "queue_depth = 12\npoll_interval_ms = 250\n[inbox.meta]\n"
    )
    assert len(report.blocks) == 2
    assert report.appended_bytes == len(report.patch.encode())

    obj = tomli.loads(sealed + report.patch)
    assert obj["inbox"]["queue_depth"] == 12
    assert obj["inbox"]["poll_interval_ms"] == 250
    assert len(obj["inbox"]["meta"]) == 40
    for index, (key, value) in enumerate(values):
        assert obj["inbox"]["meta"][f"opt_{index:02d}_{key}"] == value
    assert all(
        entries[0]["verified"]
        for item_id, entries in report.locations.items()
        if item_id.startswith("meta-")
    )


def test_crlf_original_bytes_are_preserved_verbatim() -> None:
    sealed_crlf = b"[inbox]\r\nversion = 1\r\n"
    report = plan_append(
        sealed_crlf,
        {"items": [{"id": "add", "target": "inbox", "fields": {"queue": 3},
                    "methods": ["active_scope"]}]},
    )
    assert report.ok is True
    augmented = sealed_crlf + report.patch.encode("utf-8")
    assert augmented.startswith(sealed_crlf)
    assert b"[inbox]\r\nversion = 1\r\n" in augmented
    tomli.loads(augmented.decode("utf-8"))


def test_planning_parses_only_original_and_final_assembly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = 0
    original_parse = append_module._parse_toml

    def counting_parse(text: str):
        nonlocal calls
        calls += 1
        return original_parse(text)

    monkeypatch.setattr(append_module, "_parse_toml", counting_parse)
    plan_append(JOBS_SEALED, {"items": JOBS_CHAIN_ITEMS})
    # One parse of the sealed document during analysis and one of the chosen
    # assembly; candidate schemes are never re-parsed one by one.
    assert calls == 2


def test_chosen_patch_is_smaller_than_verbose_tomli_w_whole_render() -> None:
    report = plan_append(JOBS_SEALED, {"items": JOBS_CHAIN_ITEMS})
    verbose_result_block = tomli_w.dumps(
        {
            "job": {
                "result": {
                    "status": "succeeded",
                    "duration_ms": 42,
                    "audit": {"written_by": "receiver", "checked": True},
                }
            }
        }
    )
    verbose_patch = (
        'queue = "inbox"\n'
        "batch_size = 7\n"
        + verbose_result_block
    )
    # The verbose whole-document-style render inserts a cosmetic blank line
    # before the child header; the grouped minimal plan does not.
    assert len(verbose_patch.encode()) > report.appended_bytes
    tomli.loads(JOBS_SEALED + verbose_patch)
    assert report.patch != verbose_patch


def test_accepts_json_string_spec_and_method_aliases() -> None:
    spec = json.dumps(
        {
            "items": [
                {
                    "id": "alias-item",
                    "target": "job.result.audit",
                    "fields": {"by": "bot"},
                    "methods": ["dotted-key", "new_table"],
                }
            ]
        }
    )
    # EOF scope is job.inputs; job.result.audit is not a dotted descendant,
    # so the alias-normalized header strategy is the viable one.
    report = plan_append(JOBS_SEALED, spec)
    assert report.ok is True
    assert report.patch.endswith("[job.result.audit]\nby = \"bot\"\n")


def test_aot_item_appends_new_element_after_anchored_headers() -> None:
    spec = {
        "items": [
            {
                "id": "new-job-element",
                "target": "job",
                "fields": {"id": "job-003", "name": "third"},
                "methods": ["aot_item"],
            },
            {
                "id": "last-result",
                "target": ["job", 1, "result"],
                "fields": {"status": "ok"},
                "methods": ["header"],
            },
        ]
    }
    report = plan_append(JOBS_SEALED, spec)
    assert report.ok is True, report.failures
    # The header anchored to the existing last element is emitted before the
    # AoT append that creates index 2.
    assert report.patch.index("[job.result]") < report.patch.index("[[job]]")
    obj = tomli.loads(JOBS_SEALED + report.patch)
    assert len(obj["job"]) == 3
    assert obj["job"][1]["result"] == {"status": "ok"}
    assert obj["job"][2] == {"id": "job-003", "name": "third"}
    location = report.locations["new-job-element"][0]
    assert location["toml_path"] == "job[2]"
    assert location["verified"] is True


def test_missing_trailing_newline_is_covered_by_boundary_byte() -> None:
    sealed = JOBS_SEALED.rstrip("\n")
    report = plan_append(
        sealed,
        {"items": [{"id": "add-z", "target": "job.inputs",
                    "fields": {"z": 1}, "methods": ["active_scope"]}]},
    )
    assert report.ok is True
    assert report.patch.startswith("\n")
    assert report.appended_bytes == len(report.patch.encode("utf-8"))
    augmented = sealed.encode("utf-8") + report.patch.encode("utf-8")
    assert augmented.startswith(sealed.encode("utf-8"))
    obj = tomli.loads(augmented.decode("utf-8"))
    assert obj["job"][1]["inputs"]["z"] == 1


def test_cli_module_and_root_wrapper(tmp_path: Path) -> None:
    toml_path = tmp_path / "sealed.toml"
    approvals_path = tmp_path / "approvals.json"
    report_path = tmp_path / "report.json"
    augmented_path = tmp_path / "augmented.toml"
    toml_path.write_text(JOBS_SEALED, encoding="utf-8")
    approvals_path.write_text(
        json.dumps({"items": JOBS_CHAIN_ITEMS}), encoding="utf-8"
    )

    env = dict(os.environ)
    env["PYTHONPATH"] = str(SRC) + os.pathsep + env.get("PYTHONPATH", "")
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "tomli_w.append",
            "--toml",
            str(toml_path),
            "--approvals",
            str(approvals_path),
            "--report",
            str(report_path),
            "--write",
            str(augmented_path),
        ],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    stdout_report = json.loads(result.stdout)
    assert stdout_report["status"] == "ok"
    assert stdout_report["appended_bytes"] == 140
    assert report_path.is_file()
    assert augmented_path.read_bytes() == toml_path.read_bytes() + stdout_report[
        "patch"
    ].encode("utf-8")

    # --strict turns an infeasible batch into exit code 2 but still emits JSON.
    neg_approvals = tmp_path / "negative.json"
    neg_approvals.write_text(
        json.dumps({"items": [FIRST_JOB_BACKFILL]}), encoding="utf-8"
    )
    neg = subprocess.run(
        [
            sys.executable,
            "-m",
            "tomli_w.append",
            "--toml",
            str(toml_path),
            "--approvals",
            str(neg_approvals),
            "--strict",
        ],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert neg.returncode == 2
    neg_report = json.loads(neg.stdout)
    assert neg_report["first_failure"]["code"] == CODE_AOT_INDEX_UNREACHABLE

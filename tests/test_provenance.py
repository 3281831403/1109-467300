import json
import subprocess
from pathlib import Path

import pytest
from click.testing import CliRunner

from git_history import provenance
from git_history.cli import cli
from git_history.provenance import (
    ABSENT,
    Query,
    build_receipt,
    combine_receipts,
    open_repo,
    pack_bundle,
    trace_query,
    verify_receipt,
)

GIT_ENV = [
    "git",
    "-c",
    "user.name=Tests",
    "-c",
    "user.email=actions@users.noreply.github.com",
    "-c",
    "commit.gpgsign=false",
]


def run_git(repo, *args, input=None):
    payload = input.encode("utf-8") if isinstance(input, str) else input
    return subprocess.check_output(
        GIT_ENV + list(args), cwd=str(repo), input=payload
    ).decode().strip()


class DagRepo:
    """Build arbitrary commit DAGs (including multi-parent merges) via plumbing."""

    def __init__(self, path, filename="pricing.json"):
        self.path = Path(path)
        self.path.mkdir()
        run_git(self.path, "init")
        self.refs = {}
        self.filename = filename

    def _tree(self, records):
        if records is None:
            return run_git(self.path, "mktree", input="")
        content = json.dumps(records)
        blob = run_git(self.path, "hash-object", "-w", "--stdin", input=content)
        entry = "100644 blob {}\t{}\n".format(blob, self.filename)
        return run_git(self.path, "mktree", input=entry)

    def commit(self, name, parents=(), records=None):
        tree = self._tree(records)
        args = ["commit-tree", tree]
        for parent in parents:
            args += ["-p", self.refs[parent]]
        sha = run_git(self.path, *args)
        self.refs[name] = sha
        return sha

    def git(self, *args):
        return open_repo(self.path)


def record(price=None, with_field=True, id_value="P"):
    if not with_field:
        return {"id": id_value}
    return {"id": id_value, "price": price}


@pytest.fixture
def merge_repo(tmpdir):
    """Left branch writes 12; right branch deletes then re-adds 12; merge keeps 12."""
    repo = DagRepo(tmpdir / "merge")
    c0 = repo.commit("c0", records=[record(10)])
    left = repo.commit("left", parents=["c0"], records=[record(12)])
    right1 = repo.commit("right1", parents=["c0"], records=[])
    right2 = repo.commit("right2", parents=["right1"], records=[record(12)])
    merge = repo.commit(
        "merge", parents=["left", "right2"], records=[record(12)]
    )
    return repo


def test_merge_has_two_distinct_origins(merge_repo):
    repo = open_repo(merge_repo.path)
    trace = trace_query(
        repo,
        "pricing.json",
        ["id"],
        Query(item={"id": "P"}, field="price", at=merge_repo.refs["merge"]),
    )
    origins = {origin.commit: origin.reason for origin in trace.origins}
    assert origins == {
        merge_repo.refs["left"]: "write",
        merge_repo.refs["right2"]: "write",
    }
    # The old 10 and the deleted state never appear as origins of the 12.
    assert merge_repo.refs["c0"] not in origins
    assert merge_repo.refs["right1"] not in origins


def test_receipt_keeps_parent_edges_distinct(merge_repo):
    sheet = {
        "path": "pricing.json",
        "id": ["id"],
        "queries": [
            {
                "item": {"id": "P"},
                "field": "price",
                "at": merge_repo.refs["merge"],
            }
        ],
    }
    receipt = build_receipt(open_repo(merge_repo.path), sheet)
    query_receipt = receipt["queries"][0]
    packed = query_receipt["packed_paths"]
    assert len(packed) == 2
    edges_by_origin = {proof["origin"]: proof["edges"] for proof in packed}
    left_edges = edges_by_origin[merge_repo.refs["left"]]
    right_edges = edges_by_origin[merge_repo.refs["right2"]]
    assert left_edges == [
        {
            "child": merge_repo.refs["merge"],
            "parent_index": 0,
            "parent": merge_repo.refs["left"],
        }
    ]
    assert right_edges == [
        {
            "child": merge_repo.refs["merge"],
            "parent_index": 1,
            "parent": merge_repo.refs["right2"],
        }
    ]
    # Full origin set is reported separately from the packed paths.
    assert {o["commit"] for o in query_receipt["origins"]} == set(
        edges_by_origin
    )


def test_bundle_charges_each_commit_once(merge_repo):
    sheet = {
        "path": "pricing.json",
        "id": ["id"],
        "queries": [
            {
                "item": {"id": "P"},
                "field": "price",
                "at": merge_repo.refs["merge"],
            }
        ],
    }
    receipt = build_receipt(open_repo(merge_repo.path), sheet)
    artifacts = {unit["commit"] for unit in receipt["bundle"]["artifacts"]}
    assert artifacts == {
        merge_repo.refs["merge"],
        merge_repo.refs["left"],
        merge_repo.refs["right2"],
    }
    assert receipt["bundle"]["total_weight"] == 3
    assert verify_receipt(open_repo(merge_repo.path), receipt)["ok"] is True


def test_missing_null_and_zero_are_separate_states(tmpdir):
    repo = DagRepo(tmpdir / "states")
    s0 = repo.commit("s0", records=[{"id": "P"}])
    s1 = repo.commit("s1", parents=["s0"], records=[{"id": "P", "price": None}])
    s2 = repo.commit("s2", parents=["s1"], records=[{"id": "P", "price": 0}])

    git_repo = open_repo(repo.path)
    trace2 = trace_query(
        git_repo,
        "pricing.json",
        ["id"],
        Query(item={"id": "P"}, field="price", at=s2),
    )
    assert [o.commit for o in trace2.origins] == [s2]
    assert trace2.state == ("value", 0)

    trace1 = trace_query(
        git_repo,
        "pricing.json",
        ["id"],
        Query(item={"id": "P"}, field="price", at=s1),
    )
    assert [o.commit for o in trace1.origins] == [s1]
    assert trace1.state == ("value", None)

    trace0 = trace_query(
        git_repo,
        "pricing.json",
        ["id"],
        Query(item={"id": "P"}, field="price", at=s0),
    )
    assert [o.commit for o in trace0.origins] == [s0]
    assert trace0.state == ABSENT
    assert trace0.origins[0].reason == "root"


def test_delete_then_readd_same_value_is_new_origin(tmpdir):
    repo = DagRepo(tmpdir / "readd")
    old = repo.commit("old", records=[record(12)])
    deleted = repo.commit("deleted", parents=["old"], records=[])
    readded = repo.commit("readded", parents=["deleted"], records=[record(12)])
    head = repo.commit(
        "head", parents=["readded"], records=[record(12)]
    )
    trace = trace_query(
        open_repo(repo.path),
        "pricing.json",
        ["id"],
        Query(item={"id": "P"}, field="price", at=head),
    )
    assert [o.commit for o in trace.origins] == [readded]
    assert old not in [o.commit for o in trace.origins]


def test_same_write_via_two_merge_routes_is_one_origin(tmpdir):
    repo = DagRepo(tmpdir / "diamond")
    root = repo.commit("root", records=[record(12)])
    # A second product keeps the two branch commits content-distinct while
    # the traced product/field state stays 12 on both sides.
    left = repo.commit(
        "left",
        parents=["root"],
        records=[record(12), {"id": "Q", "price": 1}],
    )
    right = repo.commit(
        "right",
        parents=["root"],
        records=[record(12), {"id": "Q", "price": 2}],
    )
    merge = repo.commit(
        "merge",
        parents=["left", "right"],
        records=[record(12), {"id": "Q", "price": 3}],
    )
    trace = trace_query(
        open_repo(repo.path),
        "pricing.json",
        ["id"],
        Query(item={"id": "P"}, field="price", at=merge),
    )
    assert [o.commit for o in trace.origins] == [root]
    paths = trace.candidate_paths[root]
    assert len(paths) == 2
    merge_edges = sorted(
        edge.parent_index
        for path in paths
        for edge in path
        if edge.child == merge
    )
    assert merge_edges == [0, 1]
    # One origin only needs one complete proof.
    bundle = pack_bundle([trace])
    assert len(bundle["proofs"]) == 1
    assert verify_receipt(open_repo(repo.path), build_receipt(
        open_repo(repo.path),
        {
            "path": "pricing.json",
            "id": ["id"],
            "queries": [
                {"item": {"id": "P"}, "field": "price", "at": merge}
            ],
        },
    ))["ok"] is True


def test_shared_bridge_beats_two_private_paths(tmpdir):
    # Private proofs: 3 exclusive units each. Bridge proofs: 4 units each,
    # three of them one shared batch, so the joint optimum is 5 units.
    repo = DagRepo(tmpdir / "bridge")
    both = lambda a, b: [
        {"id": "A", "price": a},
        {"id": "B", "price": b},
    ]
    # Fork leaves: each open for exactly one price, blocked for the other.
    la = repo.commit("la", records=both(1, 2))
    lb = repo.commit("lb", records=both(2, 1))
    # Shared bridge batch: a merge joining the leaves, then a quiet commit.
    sy = repo.commit("sy", parents=["la", "lb"], records=both(1, 1))
    sx = repo.commit("sx", parents=["sy"], records=both(1, 1))
    # Private three-unit trunks, each open for one price only.
    repo.commit("xa1", records=both(1, 2))
    repo.commit("xa2", parents=["xa1"], records=both(1, 2))
    xa3 = repo.commit("xa3", parents=["xa2"], records=both(1, 2))
    repo.commit("xb1", records=both(2, 1))
    repo.commit("xb2", parents=["xb1"], records=both(2, 1))
    xb3 = repo.commit("xb3", parents=["xb2"], records=both(2, 1))
    head = repo.commit(
        "head",
        parents=["sx", "xa3", "xb3"],
        records=both(1, 1),
    )

    git_repo = open_repo(repo.path)
    traces = [
        trace_query(
            git_repo,
            "pricing.json",
            ["id"],
            Query(item={"id": "A"}, field="price", at=head),
        ),
        trace_query(
            git_repo,
            "pricing.json",
            ["id"],
            Query(item={"id": "B"}, field="price", at=head),
        ),
    ]
    origins_a = {o.commit for o in traces[0].origins}
    origins_b = {o.commit for o in traces[1].origins}
    assert origins_a == {repo.refs["la"], repo.refs["xa1"]}
    assert origins_b == {repo.refs["lb"], repo.refs["xb1"]}

    bundle = pack_bundle(traces)
    used = set()
    for proof in bundle["proofs"]:
        used.update(proof["commits"])
    # Joint choice goes over the shared bridge: head, sx, sy once, two leaves.
    assert {repo.refs["head"], repo.refs["sx"], repo.refs["sy"]} <= used
    assert {repo.refs["la"], repo.refs["lb"]} <= used
    assert len(used) == 5
    assert bundle["total_weight"] == 5
    # Private-only would have needed seven units (head plus six exclusives).
    assert repo.refs["xa2"] not in used
    assert repo.refs["xb2"] not in used
    # Each bridge proof really is four pieces, three from the shared batch.
    bridge_proofs = [
        proof for proof in bundle["proofs"] if repo.refs["sy"] in proof["commits"]
    ]
    assert sorted(len(proof["commits"]) for proof in bridge_proofs) == [4, 4]
    shared = set(bridge_proofs[0]["commits"]) & set(bridge_proofs[1]["commits"])
    assert shared == {
        repo.refs["head"],
        repo.refs["sx"],
        repo.refs["sy"],
    }


def test_bridge_delete_readd_cannot_sign_later_path(tmpdir):
    repo = DagRepo(tmpdir / "bridgebreak")
    old = repo.commit("old", records=[record(12)])
    deleted = repo.commit("deleted", parents=["old"], records=[])
    readded = repo.commit(
        "readded", parents=["deleted"], records=[record(12)]
    )
    quiet = repo.commit(
        "quiet", parents=["readded"], records=[record(12)]
    )
    head = repo.commit(
        "head", parents=["quiet"], records=[record(12)]
    )
    trace = trace_query(
        open_repo(repo.path),
        "pricing.json",
        ["id"],
        Query(item={"id": "P"}, field="price", at=head),
    )
    assert [o.commit for o in trace.origins] == [readded]
    packed_commits = {
        commit
        for proof in pack_bundle([trace])["proofs"]
        for commit in proof["commits"]
    }
    assert old not in packed_commits


def test_authorization_weights_shared_commit_counted_once(tmpdir):
    repo = DagRepo(tmpdir / "auth")
    root = repo.commit("root", records=[record(12)])
    left = repo.commit("left", parents=["root"], records=[record(12)])
    right = repo.commit("right", parents=["root"], records=[record(12)])
    merge = repo.commit(
        "merge", parents=["left", "right"], records=[record(12)]
    )
    sheet = {
        "path": "pricing.json",
        "id": ["id"],
        "authorization": [
            {"commit": merge, "kind": "sealed-readback", "weight": 5}
        ],
        "queries": [
            {"item": {"id": "P"}, "field": "price", "at": merge}
        ],
    }
    receipt = build_receipt(open_repo(repo.path), sheet)
    units = {u["commit"]: u for u in receipt["bundle"]["artifacts"]}
    assert units[merge]["kind"] == "sealed-readback"
    # weight 5 for the readback plus two default weight-1 raw commits.
    assert receipt["bundle"]["total_weight"] == 7
    assert verify_receipt(
        open_repo(repo.path), receipt, sheet["authorization"]
    )["ok"] is True


def test_two_sheets_share_one_commit_quota(tmpdir):
    repo = DagRepo(tmpdir / "twosheets")
    root = repo.commit("root", records=[record(12)])
    head = repo.commit("head", parents=["root"], records=[record(12)])
    common_sheet = {
        "path": "pricing.json",
        "id": ["id"],
        "queries": [
            {"item": {"id": "P"}, "field": "price", "at": head}
        ],
    }
    git_repo = open_repo(repo.path)
    receipt_one = build_receipt(git_repo, common_sheet)
    receipt_two = build_receipt(git_repo, common_sheet)
    combined = combine_receipts([receipt_one, receipt_two])
    commits = [u["commit"] for u in combined["bundle"]["artifacts"]]
    assert sorted(commits) == sorted({head, root})
    assert combined["bundle"]["total_weight"] == 2
    assert verify_receipt(git_repo, combined)["ok"] is True


def test_combined_receipt_supports_different_id_fields(tmpdir):
    repo = DagRepo(tmpdir / "mixedids", filename="prices.json")
    root = repo.commit(
        "root",
        records=[{"sku": "S-1", "amount": 12}, {"id": "P", "price": 12}],
    )
    head = repo.commit(
        "head",
        parents=["root"],
        records=[{"sku": "S-1", "amount": 12}, {"id": "P", "price": 12}],
    )
    git_repo = open_repo(repo.path)
    sheet_one = {
        "path": "prices.json",
        "id": ["sku"],
        "queries": [
            {"item": {"sku": "S-1"}, "field": "amount", "at": head}
        ],
    }
    sheet_two = {
        "path": "prices.json",
        "id": ["id"],
        "queries": [
            {"item": {"id": "P"}, "field": "price", "at": head}
        ],
    }
    combined = combine_receipts(
        [
            build_receipt(git_repo, sheet_one),
            build_receipt(git_repo, sheet_two),
        ]
    )
    assert {tuple(q["id"]) for q in combined["queries"]} == {
        ("sku",),
        ("id",),
    }
    assert combined["bundle"]["total_weight"] == 2
    assert verify_receipt(git_repo, combined)["ok"] is True


def test_long_repeated_merge_history_does_not_explode(tmpdir):
    repo = DagRepo(tmpdir / "long")
    repo.commit("c0", records=[record(12)])
    for index in range(1, 120):
        repo.commit(
            "c{}".format(index),
            parents=["c{}".format(index - 1)],
            records=[record(12)],
        )
    # Repeated criss-cross merges on top of the long trunk.
    repo.commit("m1a", parents=["c119"], records=[record(12)])
    repo.commit("m1b", parents=["c119"], records=[record(12)])
    repo.commit(
        "m2", parents=["m1a", "m1b"], records=[record(12)]
    )
    repo.commit("m3a", parents=["m2"], records=[record(12)])
    repo.commit("m3b", parents=["m2"], records=[record(12)])
    head = repo.commit(
        "head", parents=["m3a", "m3b"], records=[record(12)]
    )
    git_repo = open_repo(repo.path)
    trace = trace_query(
        git_repo,
        "pricing.json",
        ["id"],
        Query(item={"id": "P"}, field="price", at=head),
        max_paths=4,
    )
    assert [o.commit for o in trace.origins] == [repo.refs["c0"]]
    assert len(trace.candidate_paths[repo.refs["c0"]]) <= 4
    # Spanning path is always present even with the small cap.
    assert trace.spanning_path[repo.refs["c0"]]
    receipt = build_receipt(
        git_repo,
        {
            "path": "pricing.json",
            "id": ["id"],
            "queries": [
                {"item": {"id": "P"}, "field": "price", "at": head}
            ],
        },
    )
    assert verify_receipt(git_repo, receipt)["ok"] is True


def test_verify_detects_tampered_edge(merge_repo):
    sheet = {
        "path": "pricing.json",
        "id": ["id"],
        "queries": [
            {
                "item": {"id": "P"},
                "field": "price",
                "at": merge_repo.refs["merge"],
            }
        ],
    }
    receipt = build_receipt(open_repo(merge_repo.path), sheet)
    receipt["queries"][0]["packed_paths"][0]["edges"][0]["parent"] = (
        merge_repo.refs["c0"]
    )
    result = verify_receipt(open_repo(merge_repo.path), receipt)
    assert result["ok"] is False
    assert result["errors"]


def test_cli_provenance_and_verify(tmpdir, merge_repo):
    sheet_path = tmpdir / "sheet.json"
    sheet_path.write_text(
        json.dumps(
            {
                "path": "pricing.json",
                "id": ["id"],
                "queries": [
                    {
                        "item": {"id": "P"},
                        "field": "price",
                        "at": merge_repo.refs["merge"],
                    }
                ],
            }
        ),
        "utf-8",
    )
    receipt_path = tmpdir / "receipt.json"
    runner = CliRunner()
    result = runner.invoke(
        cli,
        [
            "provenance",
            "--repo",
            str(merge_repo.path),
            "--sheet",
            str(sheet_path),
            "--output",
            str(receipt_path),
        ],
        catch_exceptions=False,
    )
    assert result.exit_code == 0
    receipt = json.loads(receipt_path.read_text("utf-8"))
    assert len(receipt["queries"][0]["origins"]) == 2

    verify = runner.invoke(
        cli,
        [
            "verify-receipt",
            "--repo",
            str(merge_repo.path),
            "--sheet",
            str(sheet_path),
            str(receipt_path),
        ],
        catch_exceptions=False,
    )
    assert verify.exit_code == 0
    assert '"ok": true' in verify.output

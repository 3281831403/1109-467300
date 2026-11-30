"""Origin tracing and evidence bundling for tracked JSON price lists.

Given a query point (a Git commit, a JSON file holding a list of product
records, one or more ID fields, a product and a value field), this module
finds every *origin* write that the queried value could have come from and
assembles a bundle of original-artifact read receipts sufficient to
re-verify each origin from the raw repository.

Walking rule: an edge from a commit to one of its parents may only be
followed when both the product and the field are in exactly the same
state in the parent.  A delete followed by a re-add of the same value is
therefore a brand new origin: the deletion breaks the chain because the
"absent" state does not equal the value.  A field that is missing, an
explicit JSON ``null`` and a numeric ``0`` are three different states.

The same write reached through two merge routes is one origin (origins are
identified by commit hash), but the receipt keeps the merge parent edges
distinct and separates the full origin set from the paths actually packed
into the evidence bundle.
"""

from __future__ import annotations

import itertools
import json
from dataclasses import dataclass, field
from typing import Optional

import git

# Sentinel for "no value": the product is missing from the file or the
# field is not present on the product.  Distinct from an explicit null.
ABSENT = ("absent",)

# Hard safety stop so a criss-cross merge DAG can never trigger an
# exponential path expansion; beyond this the spanning paths are kept.
DEFAULT_MAX_PATHS = 64
EXHAUSTIVE_COMBINATION_CAP = 20000


@dataclass(frozen=True)
class Edge:
    """One traversed parent edge, keeping merge parent order explicit."""

    child: str
    parent_index: int
    parent: str

    def as_dict(self):
        return {
            "child": self.child,
            "parent_index": self.parent_index,
            "parent": self.parent,
        }


@dataclass
class Origin:
    """A leaf-end bid: a commit where a walk has to stop."""

    commit: str
    reason: str  # "root" (no parents) or "write" (every parent edge blocked)

    def as_dict(self):
        return {"commit": self.commit, "reason": self.reason}


@dataclass
class Query:
    item: dict
    field: str
    at: Optional[str] = None
    path: Optional[str] = None


@dataclass
class QueryTrace:
    item: dict
    field: str
    path: str
    query_commit: str
    state: tuple
    id_fields: list = field(default_factory=list)
    origins: list = field(default_factory=list)
    # origin commit -> every simple open-edge path reaching it (bounded)
    candidate_paths: dict = field(default_factory=dict)
    # origin commit -> one spanning-tree path, always available in O(V+E)
    spanning_path: dict = field(default_factory=dict)

    def as_dict(self):
        return {
            "id": list(self.id_fields),
            "item": self.item,
            "field": self.field,
            "path": self.path,
            "query_commit": self.query_commit,
            "state": _state_as_json(self.state),
            "origins": [origin.as_dict() for origin in self.origins],
            "candidate_path_counts": {
                origin: len(paths)
                for origin, paths in self.candidate_paths.items()
            },
            "packed_paths": [],
        }


def _state_as_json(state):
    if state == ABSENT:
        return {"kind": "absent"}
    return {"kind": "value", "value": state[1]}


def _item_key(item, id_fields):
    return tuple(item.get(id_field, ABSENT) for id_field in id_fields)


def load_index(repo, commit, path, id_fields):
    """Return {item_key: record} for the JSON file at one commit."""
    try:
        blob = commit.tree[path]
    except KeyError:
        return {}
    raw = blob.data_stream.read()
    if not raw.strip():
        return {}
    records = json.loads(raw)
    index = {}
    for record in records:
        index[_item_key(record, id_fields)] = record
    return index


def _field_state(index, key, field_name):
    record = index.get(key)
    if record is None or field_name not in record:
        return ABSENT
    return ("value", record[field_name])


def trace_query(repo, path, id_fields, query, max_paths=DEFAULT_MAX_PATHS):
    """Trace one query, returning origins and bounded candidate paths."""
    start = repo.commit(query.at)
    key = tuple(query.item[id_field] for id_field in id_fields)
    effective_path = query.path or path

    state_cache = {}

    def state_of(commit):
        if commit.hexsha not in state_cache:
            index = load_index(repo, commit, effective_path, id_fields)
            state_cache[commit.hexsha] = _field_state(index, key, query.field)
        return state_cache[commit.hexsha]

    def open_parents(commit):
        current = state_of(commit)
        return [
            (parent_index, parent)
            for parent_index, parent in enumerate(commit.parents)
            if state_of(parent) == current
        ]

    # Single O(V+E) traversal over open edges: the full origin set plus a
    # spanning parent pointer, without expanding every root path up front.
    pointer = {start.hexsha: None}
    visited = []
    stack = [start]
    while stack:
        commit = stack.pop()
        visited.append(commit)
        for parent_index, parent in open_parents(commit):
            if parent.hexsha not in pointer:
                pointer[parent.hexsha] = (commit, parent_index)
                stack.append(parent)

    origin_commits = []
    for commit in visited:
        if not open_parents(commit):
            reason = "root" if not commit.parents else "write"
            origin_commits.append((commit.hexsha, reason))
    origin_commits.sort()

    def reconstruct(origin_hexsha):
        edges = []
        cursor = origin_hexsha
        while pointer[cursor] is not None:
            child, parent_index = pointer[cursor]
            edges.append(Edge(child.hexsha, parent_index, cursor))
            cursor = child.hexsha
        edges.reverse()
        return edges

    spanning = {origin: reconstruct(origin) for origin, _ in origin_commits}

    # Bounded enumeration of alternative simple paths, used by the packer
    # to spot shared-bridge savings.  Each origin keeps at most max_paths.
    candidates = {origin: [] for origin, _ in origin_commits}
    caps = {origin: max_paths for origin, _ in origin_commits}

    def caps_full():
        return all(
            len(found) >= caps[origin] for origin, found in candidates.items()
        )

    stack = [(start, [], frozenset({start.hexsha}))]
    while stack:
        commit, edges, on_path = stack.pop()
        open_edges = open_parents(commit)
        if not open_edges:
            origin = commit.hexsha
            if len(candidates[origin]) < caps[origin]:
                candidates[origin].append(edges)
            continue
        for parent_index, parent in reversed(open_edges):
            if caps_full():
                break
            if parent.hexsha in on_path:
                continue
            edge = Edge(commit.hexsha, parent_index, parent.hexsha)
            stack.append(
                (parent, edges + [edge], on_path | {parent.hexsha})
            )

    for origin, found in candidates.items():
        if not found:
            found.append(spanning[origin])

    origins = [Origin(commit, reason) for commit, reason in origin_commits]
    return QueryTrace(
        item=query.item,
        field=query.field,
        path=effective_path,
        query_commit=start.hexsha,
        state=state_of(start),
        id_fields=list(id_fields),
        origins=origins,
        candidate_paths=candidates,
        spanning_path=spanning,
    )


def _path_commits(edges, query_commit):
    commits = [query_commit]
    for edge in edges:
        commits.append(edge.parent)
    return frozenset(commits)


def _authorization_index(authorization):
    table = {}
    for entry in authorization or []:
        table[entry["commit"]] = entry
    return table


def _unit_for(commit_hexsha, authorization):
    entry = authorization.get(commit_hexsha)
    if entry is None:
        # Raw Git commits are always available straight from the repository.
        return {"commit": commit_hexsha, "kind": "commit", "weight": 1}
    return {
        "commit": commit_hexsha,
        "kind": entry.get("kind", "commit"),
        "weight": int(entry.get("weight", 1)),
    }


def _bundle_weight(commits, authorization):
    units = [_unit_for(commit, authorization) for commit in sorted(commits)]
    weight = sum(unit["weight"] for unit in units)
    return units, weight


def pack_bundle(traces, authorization=None):
    """Choose one proof per listed origin, minimising the union of units.

    Shared commits, including an ancestor bridge reused by two prices, are
    charged once.  Exhaustive over the candidate product while it stays
    small; otherwise a marginal-cost greedy fallback is used.
    """
    authorization = _authorization_index(authorization)

    requirements = []
    for trace in traces:
        for origin in trace.candidate_paths:
            choices = [
                _path_commits(edges, trace.query_commit)
                for edges in trace.candidate_paths[origin]
            ]
            requirements.append(
                {
                    "trace": trace,
                    "origin": origin,
                    "query_commit": trace.query_commit,
                    "choices": choices,
                }
            )

    combination_count = 1
    for requirement in requirements:
        combination_count *= len(requirement["choices"])

    if combination_count <= EXHAUSTIVE_COMBINATION_CAP:
        best = None
        for combo in itertools.product(
            *(requirement["choices"] for requirement in requirements)
        ):
            union = frozenset().union(*combo) if combo else frozenset()
            _, weight = _bundle_weight(union, authorization)
            key = (weight, len(union), tuple(sorted(union)))
            if best is None or key < best[0]:
                best = (key, combo)
        chosen_sets = list(best[1]) if best else []
    else:
        chosen_sets = _greedy_pack(requirements, authorization)

    packed = []
    global_commits = set()
    for requirement, chosen_set in zip(requirements, chosen_sets):
        trace = requirement["trace"]
        edges = _match_edges(trace, requirement["origin"], chosen_set)
        packed.append(
            {
                "item": trace.item,
                "field": trace.field,
                "path": trace.path,
                "query_commit": requirement["query_commit"],
                "origin": requirement["origin"],
                "edges": [edge.as_dict() for edge in edges],
                "commits": sorted(chosen_set),
            }
        )
        global_commits.update(chosen_set)

    units, total_weight = _bundle_weight(global_commits, authorization)
    return {
        "proofs": packed,
        "artifacts": units,
        "total_weight": total_weight,
    }


def _greedy_pack(requirements, authorization):
    ordered = sorted(requirements, key=lambda r: len(r["choices"]))
    covered = set()
    chosen_by_id = {}
    for requirement in ordered:
        best = None
        for choice in requirement["choices"]:
            marginal = choice - covered
            _, weight = _bundle_weight(marginal, authorization)
            key = (weight, len(choice), tuple(sorted(choice)))
            if best is None or key < best[0]:
                best = (key, choice)
        chosen_by_id[id(requirement)] = best[1]
        covered.update(best[1])
    return [chosen_by_id[id(r)] for r in requirements]


def _match_edges(trace, origin, chosen_commits):
    for edges in trace.candidate_paths[origin]:
        if _path_commits(edges, trace.query_commit) == chosen_commits:
            return edges
    return trace.spanning_path[origin]


def build_receipt(repo, sheet):
    """Run a full verification sheet and return the serializable receipt."""
    default_path = sheet["path"]
    id_fields = list(sheet["id"])
    authorization = sheet.get("authorization", [])
    default_ref = sheet.get("ref", "main")

    traces = []
    for raw_query in sheet["queries"]:
        query = Query(
            item=raw_query["item"],
            field=raw_query["field"],
            at=raw_query.get("at", default_ref),
            path=raw_query.get("path", default_path),
        )
        traces.append(trace_query(repo, query.path, id_fields, query))

    bundle = pack_bundle(traces, authorization)

    receipts = []
    for trace in traces:
        receipt = trace.as_dict()
        receipt["packed_paths"] = [
            proof
            for proof in bundle["proofs"]
            if proof["query_commit"] == trace.query_commit
            and proof["item"] == trace.item
            and proof["field"] == trace.field
            and proof["path"] == trace.path
        ]
        receipts.append(receipt)

    return {
        "ref": default_ref,
        "id": id_fields,
        "queries": receipts,
        "bundle": {
            "artifacts": bundle["artifacts"],
            "total_weight": bundle["total_weight"],
        },
    }


def verify_receipt(repo, receipt, authorization=None):
    """Replay the packed proofs against raw Git objects and the auth table."""
    authorization = _authorization_index(authorization)
    errors = []

    listed_origins = set()
    packed_origin_keys = set()
    all_commits = set()

    def origin_key(query_receipt, origin_commit):
        return (
            query_receipt["query_commit"],
            json.dumps(query_receipt["item"], sort_keys=True, default=str),
            query_receipt["field"],
            origin_commit,
        )

    for query_receipt in receipt["queries"]:
        query_commit = query_receipt["query_commit"]
        id_fields = query_receipt.get("id", receipt.get("id", []))
        keyed = tuple(query_receipt["item"][id_field] for id_field in id_fields)
        start = repo.commit(query_commit)

        state_cache = {}

        def state_of(commit):
            if commit.hexsha not in state_cache:
                index = load_index(
                    repo, commit, query_receipt["path"], id_fields
                )
                state_cache[commit.hexsha] = _field_state(
                    index, keyed, query_receipt["field"]
                )
            return state_cache[commit.hexsha]

        if _state_as_json(state_of(start)) != query_receipt["state"]:
            errors.append(
                "query state mismatch at {}".format(query_commit)
            )

        for origin in query_receipt["origins"]:
            listed_origins.add(origin_key(query_receipt, origin["commit"]))

        for proof in query_receipt["packed_paths"]:
            packed_origin_keys.add(origin_key(query_receipt, proof["origin"]))
            commits = _replay_proof(repo, proof, state_of, errors)
            all_commits.update(commits)

    for origin in listed_origins:
        if origin not in packed_origin_keys:
            errors.append(
                "listed origin {} has no packed proof".format(origin[-1])
            )

    authorized = {unit["commit"] for unit in receipt["bundle"]["artifacts"]}
    if all_commits != authorized:
        errors.append(
            "bundle artifacts do not match proofs: extra={}, missing={}".format(
                sorted(authorized - all_commits), sorted(all_commits - authorized)
            )
        )

    _, recomputed_weight = _bundle_weight(all_commits, authorization)
    if recomputed_weight != receipt["bundle"]["total_weight"]:
        errors.append(
            "weight {} does not recompute to {}".format(
                receipt["bundle"]["total_weight"], recomputed_weight
            )
        )

    return {"ok": not errors, "errors": errors}


def _replay_proof(repo, proof, state_of, errors):
    commits = [proof["query_commit"]]
    cursor = repo.commit(proof["query_commit"])
    for edge in proof["edges"]:
        if edge["child"] != cursor.hexsha:
            errors.append(
                "broken edge chain at {} in proof of {}".format(
                    edge["child"], proof["origin"]
                )
            )
            return commits
        if edge["parent_index"] >= len(cursor.parents):
            errors.append(
                "parent index {} out of range at {}".format(
                    edge["parent_index"], cursor.hexsha
                )
            )
            return commits
        parent = cursor.parents[edge["parent_index"]]
        if parent.hexsha != edge["parent"]:
            errors.append(
                "parent edge {}[{}] does not point at {}".format(
                    cursor.hexsha, edge["parent_index"], edge["parent"]
                )
            )
            return commits
        if state_of(parent) != state_of(cursor):
            errors.append(
                "edge {} -> {} crosses a state change".format(
                    cursor.hexsha, parent.hexsha
                )
            )
        commits.append(parent.hexsha)
        cursor = parent

    if cursor.hexsha != proof["origin"]:
        errors.append(
            "proof ends at {} not origin {}".format(
                cursor.hexsha, proof["origin"]
            )
        )
    open_parents = [
        parent
        for parent in cursor.parents
        if state_of(parent) == state_of(cursor)
    ]
    if open_parents:
        errors.append(
            "claimed origin {} still has an equal-state parent".format(
                cursor.hexsha
            )
        )
    return commits


def combine_receipts(receipts, authorization=None):
    """Merge receipts from separate price sheets, charging commits once."""
    authorization = _authorization_index(authorization)
    combined_queries = []
    all_commits = set()
    for receipt in receipts:
        for query_receipt in receipt["queries"]:
            combined_queries.append(query_receipt)
            for proof in query_receipt["packed_paths"]:
                all_commits.update(proof["commits"])
    units, total_weight = _bundle_weight(all_commits, authorization)
    return {
        "queries": combined_queries,
        "bundle": {
            "artifacts": units,
            "total_weight": total_weight,
        },
    }


def open_repo(repo_path):
    return git.Repo(str(repo_path))

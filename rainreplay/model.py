"""Core data model for the frozen original graph and incoming materials."""

from __future__ import annotations

import dataclasses
import hashlib
import json
import re
from typing import Any, Dict, List, Optional, Tuple

SCHEMA_VERSION = "1.0"
VOLUME_TOL = 1e-9


def canonical_json(obj: Any) -> str:
    """Deterministic JSON text used for graph/receipt hashing."""
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def clean_volume(value: float, ndigits: int = 9) -> float:
    """Round tiny floating-point noise so ledger numbers stay复核-friendly."""
    if value is None:
        return 0.0
    value = float(value)
    if abs(value) < 1e-12:
        return 0.0
    return round(value, ndigits)


def natural_sort_key(source_id: str) -> Tuple[Any, ...]:
    """Natural ordering for source numbers such as A, B, S2, S10."""
    parts = re.split(r"(\d+)", str(source_id))
    key: List[Any] = []
    for part in parts:
        if part.isdigit():
            key.append((1, int(part)))
        elif part:
            key.append((0, part.upper()))
    return tuple(key)


@dataclasses.dataclass(frozen=True)
class Node:
    node_id: str
    kind: str
    label: str = ""
    capacity_per_minute: Optional[float] = None

    def __post_init__(self) -> None:
        if self.kind not in {"source", "port", "junction", "outlet"}:
            raise ValueError(f"unknown node kind {self.kind!r} for node {self.node_id!r}")
        if self.kind == "port":
            if self.capacity_per_minute is None or self.capacity_per_minute < 0:
                raise ValueError(
                    f"port {self.node_id!r} requires a non-negative capacity_per_minute"
                )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.node_id,
            "kind": self.kind,
            "label": self.label,
            "capacity_per_minute": self.capacity_per_minute,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Node":
        return cls(
            node_id=data["id"],
            kind=data["kind"],
            label=data.get("label", ""),
            capacity_per_minute=data.get("capacity_per_minute"),
        )


@dataclasses.dataclass(frozen=True)
class Edge:
    edge_id: str
    src: str
    dst: str
    minutes: int
    proportion: float = 1.0
    proportion_source: Optional[Dict[str, Any]] = None

    def __post_init__(self) -> None:
        if not isinstance(self.minutes, int) or self.minutes < 1:
            raise ValueError(f"edge {self.edge_id!r} minutes must be a positive integer")
        if not (0.0 <= float(self.proportion) <= 1.0):
            raise ValueError(f"edge {self.edge_id!r} proportion must lie in [0, 1]")
        if self.src == self.dst:
            raise ValueError(f"edge {self.edge_id!r} is a self-loop")

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.edge_id,
            "src": self.src,
            "dst": self.dst,
            "minutes": self.minutes,
            "proportion": self.proportion,
            "proportion_source": self.proportion_source,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Edge":
        return cls(
            edge_id=data["id"],
            src=data["src"],
            dst=data["dst"],
            minutes=int(data["minutes"]),
            proportion=float(data.get("proportion", 1.0)),
            proportion_source=data.get("proportion_source"),
        )


@dataclasses.dataclass
class Graph:
    """The frozen original graph. This period never mutates it."""

    case_id: str
    nodes: Dict[str, Node]
    edges: List[Edge]
    duty_order: Dict[str, int] = dataclasses.field(default_factory=dict)
    schema_version: str = SCHEMA_VERSION

    def node(self, node_id: str) -> Node:
        if node_id not in self.nodes:
            raise KeyError(f"graph {self.case_id!r} has no node {node_id!r}")
        return self.nodes[node_id]

    def outgoing(self, node_id: str) -> List[Edge]:
        return [edge for edge in self.edges if edge.src == node_id]

    def duty_rank(self, source_id: str) -> int:
        if source_id in self.duty_order:
            return int(self.duty_order[source_id])
        source_ids = [node.node_id for node in self.nodes.values() if node.kind == "source"]
        ordered = sorted(source_ids, key=natural_sort_key)
        return ordered.index(source_id) + 1

    def validate(self) -> None:
        if not self.nodes:
            raise ValueError(f"graph {self.case_id!r} has no nodes")
        edge_ids = set()
        for edge in self.edges:
            if edge.edge_id in edge_ids:
                raise ValueError(f"duplicate edge id {edge.edge_id!r}")
            edge_ids.add(edge.edge_id)
            if edge.src not in self.nodes:
                raise ValueError(f"edge {edge.edge_id!r} references unknown src {edge.src!r}")
            if edge.dst not in self.nodes:
                raise ValueError(f"edge {edge.edge_id!r} references unknown dst {edge.dst!r}")
        for node_id, node in self.nodes.items():
            out = self.outgoing(node_id)
            if node.kind in {"port", "junction", "source"} and out:
                total = sum(edge.proportion for edge in out)
                if abs(total - 1.0) > 1e-6:
                    raise ValueError(
                        f"outgoing proportions at {node_id!r} sum to {total:.9f}, expected 1"
                    )
            if node.kind == "outlet" and out:
                raise ValueError(f"outlet node {node_id!r} must have no outgoing edges")
        self._validate_dag()
        for source_id, rank in self.duty_order.items():
            if source_id not in self.nodes or self.nodes[source_id].kind != "source":
                raise ValueError(f"duty_order references non-source {source_id!r}")
            if rank < 1:
                raise ValueError(f"duty rank for {source_id!r} must be >= 1")
        ranks = list(self.duty_order.values())
        if len(set(ranks)) != len(ranks):
            raise ValueError("duty_order ranks must be unique")

    def _validate_dag(self) -> None:
        indegree = {node_id: 0 for node_id in self.nodes}
        adjacency: Dict[str, List[str]] = {node_id: [] for node_id in self.nodes}
        for edge in self.edges:
            adjacency[edge.src].append(edge.dst)
            indegree[edge.dst] += 1
        queue = [node_id for node_id, degree in indegree.items() if degree == 0]
        visited = 0
        while queue:
            current = queue.pop()
            visited += 1
            for nxt in adjacency[current]:
                indegree[nxt] -= 1
                if indegree[nxt] == 0:
                    queue.append(nxt)
        if visited != len(self.nodes):
            raise ValueError(f"graph {self.case_id!r} contains a directed cycle")

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "case_id": self.case_id,
            "nodes": [self.nodes[node_id].to_dict() for node_id in sorted(self.nodes)],
            "edges": [edge.to_dict() for edge in self.edges],
            "duty_order": dict(sorted(self.duty_order.items(), key=lambda kv: kv[1])),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Graph":
        nodes = {item["id"]: Node.from_dict(item) for item in data["nodes"]}
        edges = [Edge.from_dict(item) for item in data.get("edges", [])]
        graph = cls(
            case_id=data.get("case_id", "case"),
            nodes=nodes,
            edges=edges,
            duty_order={key: int(value) for key, value in data.get("duty_order", {}).items()},
            schema_version=data.get("schema_version", SCHEMA_VERSION),
        )
        graph.validate()
        return graph

    def content_hash(self) -> str:
        return sha256_text(canonical_json(self.to_dict()))


@dataclasses.dataclass(frozen=True)
class SourceInput:
    """Effective rain amount for one source in one issuance."""

    source_id: str
    amount: float
    rain_minute: int = 0
    duty_rank: Optional[int] = None
    page_id: Optional[str] = None
    page_sha256: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return dataclasses.asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "SourceInput":
        return cls(
            source_id=data["source_id"],
            amount=float(data["amount"]),
            rain_minute=int(data.get("rain_minute", 0)),
            duty_rank=data.get("duty_rank"),
            page_id=data.get("page_id"),
            page_sha256=data.get("page_sha256"),
        )


@dataclasses.dataclass(frozen=True)
class Correction:
    """One correction page: corrected source with its old and new amounts."""

    correction_id: str
    source_id: str
    old_amount: float
    new_amount: float
    page_id: Optional[str] = None
    file_sha256: Optional[str] = None
    note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return dataclasses.asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Correction":
        return cls(
            correction_id=data["correction_id"],
            source_id=data["source_id"],
            old_amount=float(data["old_amount"]),
            new_amount=float(data["new_amount"]),
            page_id=data.get("page_id"),
            file_sha256=data.get("file_sha256"),
            note=data.get("note", ""),
        )


def load_corrections(paths: List[str]) -> List[Correction]:
    corrections: List[Correction] = []
    for path in paths:
        with open(path, "r", encoding="utf-8") as handle:
            payload = json.load(handle)
        if isinstance(payload, dict) and "corrections" in payload:
            records = payload["corrections"]
        elif isinstance(payload, dict) and "correction_id" in payload:
            records = [payload]
        else:
            records = payload
        file_hash = sha256_file(path)
        for record in records:
            correction = Correction.from_dict(record)
            if correction.file_sha256 is None:
                object.__setattr__(correction, "file_sha256", file_hash)
            corrections.append(correction)
    ids = [item.correction_id for item in corrections]
    if len(set(ids)) != len(ids):
        raise ValueError(f"duplicate correction ids in {paths}: {ids}")
    return corrections

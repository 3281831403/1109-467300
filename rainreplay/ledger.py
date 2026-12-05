"""Immutable receipt ledger (回条) persistence and sealed-run loading."""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from .engine import SimulationResult
from .model import Graph, SourceInput, canonical_json, sha256_file, sha256_text

RECEIPTS_NAME = "receipts.jsonl"
SNAPSHOT_NAME = "ledger_snapshot.json"
GRAPH_NAME = "graph_snapshot.json"
SOURCES_NAME = "sealed_sources.json"
MANIFEST_NAME = "seal_manifest.json"
ATTACHMENT_DB_NAME = "attachments.sqlite"


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def write_jsonl(path: Path, records: List[Dict[str, Any]]) -> None:
    with open(path, "w", encoding="utf-8") as handle:
        for record in records:
            handle.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")


def read_jsonl(path: Path) -> List[Dict[str, Any]]:
    records: List[Dict[str, Any]] = []
    with open(path, "r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if line:
                records.append(json.loads(line))
    return records


def save_run(run_dir: str | os.PathLike[str],
             result: SimulationResult,
             graph: Graph,
             sources: List[SourceInput],
             *,
             issuance_kind: str = "first",
             base_issuance: Optional[str] = None,
             corrections: Optional[List[Dict[str, Any]]] = None,
             input_files: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """Write the sealed receipt bundle for one issuance."""
    directory = Path(run_dir)
    directory.mkdir(parents=True, exist_ok=True)

    receipts_path = directory / RECEIPTS_NAME
    write_jsonl(receipts_path, result.events)

    snapshot = result.snapshot()
    snapshot_path = directory / SNAPSHOT_NAME
    with open(snapshot_path, "w", encoding="utf-8") as handle:
        json.dump(snapshot, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")

    graph_dict = graph.to_dict()
    graph_path = directory / GRAPH_NAME
    with open(graph_path, "w", encoding="utf-8") as handle:
        json.dump(graph_dict, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")

    sources_payload = {
        "issuance": result.issuance,
        "note": "封档回条所载原入雨源；后续更正轮只读取本文件与 receipts.jsonl，不再打开原雨量页",
        "sources": [source.to_dict() for source in sources],
    }
    sources_path = directory / SOURCES_NAME
    with open(sources_path, "w", encoding="utf-8") as handle:
        json.dump(sources_payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")

    artifact_files = {
        RECEIPTS_NAME: sha256_file(str(receipts_path)),
        SNAPSHOT_NAME: sha256_file(str(snapshot_path)),
        GRAPH_NAME: sha256_file(str(graph_path)),
        SOURCES_NAME: sha256_file(str(sources_path)),
    }
    manifest = {
        "task_id": "GSB1109-PERSONAL-62766",
        "engine": "rainreplay",
        "engine_schema": graph.schema_version,
        "issuance": result.issuance,
        "label": result.label,
        "issuance_kind": issuance_kind,
        "base_issuance": base_issuance,
        "sealed_at": utc_now_iso(),
        "graph_sha256": graph.content_hash(),
        "graph_file_sha256": artifact_files[GRAPH_NAME],
        "receipts_sha256": artifact_files[RECEIPTS_NAME],
        "snapshot_sha256": artifact_files[SNAPSHOT_NAME],
        "sealed_sources_sha256": artifact_files[SOURCES_NAME],
        "corrections": corrections or [],
        "input_files": input_files or {},
        "event_count": len(result.events),
        "signing_count": len(result.signings),
        "handover_count": len(result.handovers),
        "conservation": result.conservation,
        "artifact_files": artifact_files,
    }
    manifest_path = directory / MANIFEST_NAME
    with open(manifest_path, "w", encoding="utf-8") as handle:
        json.dump(manifest, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")
    return manifest


class LoadedRun:
    def __init__(self, run_dir: Path, manifest: Dict[str, Any], graph: Graph,
                 sources: List[SourceInput], events: List[Dict[str, Any]],
                 snapshot: Dict[str, Any]) -> None:
        self.run_dir = run_dir
        self.manifest = manifest
        self.graph = graph
        self.sources = sources
        self.events = events
        self.snapshot = snapshot
        self.issuance = manifest["issuance"]
        self.label = manifest.get("label", "")


def load_run(run_dir: str | os.PathLike[str]) -> LoadedRun:
    directory = Path(run_dir)
    with open(directory / MANIFEST_NAME, "r", encoding="utf-8") as handle:
        manifest = json.load(handle)
    with open(directory / GRAPH_NAME, "r", encoding="utf-8") as handle:
        graph = Graph.from_dict(json.load(handle))
    with open(directory / SOURCES_NAME, "r", encoding="utf-8") as handle:
        sources_payload = json.load(handle)
    sources = [SourceInput.from_dict(item) for item in sources_payload["sources"]]
    events = read_jsonl(directory / RECEIPTS_NAME)
    with open(directory / SNAPSHOT_NAME, "r", encoding="utf-8") as handle:
        snapshot = json.load(handle)
    return LoadedRun(directory, manifest, graph, sources, events, snapshot)


def next_issuance_id(previous_issuance: str) -> str:
    text = str(previous_issuance)
    if text.upper().startswith("V") and text[1:].isdigit():
        return f"V{int(text[1:]) + 1}"
    return text + "-NEXT"


def receipts_fingerprint(events: List[Dict[str, Any]]) -> str:
    return sha256_text(canonical_json(events))

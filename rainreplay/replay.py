"""High-level workflow: first issuance from a complete bundle and correction
rounds that start from the previous sealed receipts only."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from .attachments import build_combined_db, export_combined_csvs, write_run_attachments
from .diff import compare_runs, write_diff_artifacts
from .engine import simulate
from .ledger import LoadedRun, load_run, next_issuance_id, save_run
from .model import (Correction, Graph, SourceInput, clean_volume,
                   load_corrections, sha256_file)
from .report import write_diff_report, write_first_report


def load_bundle(bundle_dir: str | Path) -> tuple[Graph, List[SourceInput], Dict[str, str]]:
    """Read a complete first-version incoming bundle.

    Layout::

        bundle_dir/
            graph.json            # frozen original graph (nodes/edges/duty)
            rain_pages/           # one JSON page per original rain source
                <page_id>.json    # {source_id, amount, rain_minute, page_id?}

    Returns the graph, the source inputs and a mapping of page file -> sha256.
    """
    directory = Path(bundle_dir)
    with open(directory / "graph.json", "r", encoding="utf-8") as handle:
        graph = Graph.from_dict(json.load(handle))

    pages_dir = directory / "rain_pages"
    sources: List[SourceInput] = []
    input_files: Dict[str, str] = {}
    if pages_dir.is_dir():
        page_paths = sorted(path for path in pages_dir.glob("*.json") if path.name != "index.json")
        for page_path in page_paths:
            with open(page_path, "r", encoding="utf-8") as handle:
                page = json.load(handle)
            page_hash = sha256_file(str(page_path))
            input_files[f"rain_pages/{page_path.name}"] = page_hash
            sources.append(SourceInput(
                source_id=page["source_id"],
                amount=float(page["amount"]),
                rain_minute=int(page.get("rain_minute", 0)),
                duty_rank=page.get("duty_rank"),
                page_id=page.get("page_id", page_path.stem),
                page_sha256=page_hash,
            ))
    else:
        with open(directory / "rain_pages.json", "r", encoding="utf-8") as handle:
            payload = json.load(handle)
        pages = payload["pages"] if isinstance(payload, dict) and "pages" in payload else payload
        for page in pages:
            sources.append(SourceInput(
                source_id=page["source_id"],
                amount=float(page["amount"]),
                rain_minute=int(page.get("rain_minute", 0)),
                duty_rank=page.get("duty_rank"),
                page_id=page.get("page_id"),
                page_sha256=page.get("page_sha256"),
            ))

    source_ids = {source.source_id for source in sources}
    graph_source_ids = {node_id for node_id, node in graph.nodes.items() if node.kind == "source"}
    if source_ids != graph_source_ids:
        raise ValueError(
            f"rain pages sources {sorted(source_ids)} do not match graph source nodes {sorted(graph_source_ids)}"
        )
    return graph, sources, input_files


def run_first(bundle_dir: str | Path,
               out_dir: str | Path,
               *,
               issuance: str = "V1",
               label: str = "首版原签发",
               checkpoint_minutes: Optional[List[int]] = None) -> LoadedRun:
    graph, sources, input_files = load_bundle(bundle_dir)
    result = simulate(graph, sources, issuance=issuance, label=label)
    manifest = save_run(
        out_dir, result, graph, sources,
        issuance_kind="first",
        input_files=input_files,
    )
    write_run_attachments(out_dir, result, graph, sources, manifest,
                           checkpoint_minutes=checkpoint_minutes)
    run = load_run(out_dir)
    write_first_report(run, bundle_dir=str(bundle_dir))
    return run


def run_correction(previous_dir: str | Path,
                   correction_paths: Sequence[str | Path],
                   out_dir: str | Path,
                   *,
                   issuance: Optional[str] = None,
                   label: str = "更正签发",
                   combined_db: Optional[str | Path] = None,
                   checkpoint_minutes: Optional[List[int]] = None) -> tuple[LoadedRun, Any]:
    """Produce a new issuance from the previous sealed receipts + correction
    pages only. The original rain-page directory is never touched here."""
    previous = load_run(previous_dir)
    corrections = load_corrections([str(path) for path in correction_paths])
    if issuance is None:
        issuance = next_issuance_id(previous.issuance)

    amounts = {source.source_id: float(source.amount) for source in previous.sources}
    rain_minutes = {source.source_id: source.rain_minute for source in previous.sources}
    ranks = {source.source_id: source.duty_rank for source in previous.sources}
    page_ids = {source.source_id: source.page_id for source in previous.sources}
    page_hashes = {source.source_id: source.page_sha256 for source in previous.sources}

    for correction in corrections:
        if correction.source_id not in amounts:
            raise ValueError(
                f"correction {correction.correction_id} references unknown source {correction.source_id!r}"
            )
        current = amounts[correction.source_id]
        if abs(current - correction.old_amount) > 1e-7:
            raise ValueError(
                f"correction {correction.correction_id} for {correction.source_id} states old amount "
                f"{correction.old_amount}, but previous sealed receipt carries {current}; "
                "更正页旧量必须与上一版回条一致"
            )
        amounts[correction.source_id] = float(correction.new_amount)

    new_sources = [
        SourceInput(
            source_id=source_id,
            amount=amounts[source_id],
            rain_minute=rain_minutes[source_id],
            duty_rank=ranks[source_id],
            page_id=page_ids[source_id],
            page_sha256=page_hashes[source_id],
        )
        for source_id in sorted(amounts, key=lambda sid: previous.graph.duty_rank(sid))
    ]

    result = simulate(previous.graph, new_sources, issuance=issuance, label=label)
    correction_payload = [correction.to_dict() for correction in corrections]
    correction_files = {
        str(path): sha256_file(str(path)) for path in correction_paths
    }
    manifest = save_run(
        out_dir, result, previous.graph, new_sources,
        issuance_kind="correction",
        base_issuance=previous.issuance,
        corrections=correction_payload,
        input_files=correction_files,
    )
    write_run_attachments(out_dir, result, previous.graph, new_sources, manifest,
                           checkpoint_minutes=checkpoint_minutes)
    new_run = load_run(out_dir)

    diff = compare_runs(previous, new_run, corrections)
    write_diff_artifacts(diff, Path(out_dir) / "diff")
    write_diff_report(diff, new_run, correction_paths=[str(path) for path in correction_paths])

    correction_summary = "；".join(
        f"{item.correction_id}: {item.source_id} {clean_volume(item.old_amount)}→{clean_volume(item.new_amount)}"
        for item in corrections
    )
    write_first_report(
        new_run,
        extra_notes=[
            f"本版为更正轮 {previous.issuance} → {issuance}，仅依据上一版封存回条与更正页续核，未打开任何原雨量页。",
            f"本批更正：{correction_summary}。去向与交接量差异见 `diff/diff_report.md`。",
        ],
    )

    if combined_db is not None:
        db_path = build_combined_db(combined_db, [previous, new_run], diff_payload=diff.to_dict())
        export_combined_csvs(db_path, Path(combined_db).parent / "attachments_csv")

    return new_run, diff


def publish_combined(run_dirs: Sequence[str | Path], db_path: str | Path,
                     diff_json: Optional[str | Path] = None) -> Path:
    runs = [load_run(directory) for directory in run_dirs]
    diff_payload = None
    if diff_json is not None:
        with open(diff_json, "r", encoding="utf-8") as handle:
            diff_payload = json.load(handle)
    db = build_combined_db(db_path, runs, diff_payload=diff_payload)
    export_combined_csvs(db, Path(db_path).parent / "attachments_csv")
    return db

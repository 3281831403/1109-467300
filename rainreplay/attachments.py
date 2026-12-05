"""Queryable attachments: per-issuance SQLite databases, CSV mirrors, and a
combined two-issuance database with comparison views."""

from __future__ import annotations

import csv
import json
import sqlite3
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence

from .engine import SimulationResult, state_at_minute
from .ledger import LoadedRun, utc_now_iso
from .model import Graph, SourceInput, clean_volume

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS issuances (
    issuance TEXT PRIMARY KEY,
    label TEXT,
    issuance_kind TEXT,
    base_issuance TEXT,
    sealed_at TEXT,
    graph_sha256 TEXT,
    corrections_json TEXT
);
CREATE TABLE IF NOT EXISTS sources (
    issuance TEXT,
    source_id TEXT,
    duty_rank INTEGER,
    amount_effective REAL,
    rain_minute INTEGER,
    page_id TEXT,
    page_sha256 TEXT,
    PRIMARY KEY (issuance, source_id)
);
CREATE TABLE IF NOT EXISTS signings (
    issuance TEXT,
    sign_id TEXT,
    seq INTEGER,
    minute INTEGER,
    port_id TEXT,
    source_id TEXT,
    duty_rank INTEGER,
    amount REAL,
    parcel_id TEXT,
    lineage TEXT,
    capacity REAL,
    cap_used_before REAL,
    cap_used_after REAL,
    PRIMARY KEY (issuance, sign_id)
);
CREATE TABLE IF NOT EXISTS handovers (
    issuance TEXT,
    handover_id TEXT,
    seq INTEGER,
    edge_id TEXT,
    from_node TEXT,
    to_node TEXT,
    source_id TEXT,
    parcel_id TEXT,
    parent_parcel_id TEXT,
    lineage TEXT,
    volume REAL,
    proportion REAL,
    depart_minute INTEGER,
    travel_minutes INTEGER,
    arrive_minute INTEGER,
    proportion_source_json TEXT,
    PRIMARY KEY (issuance, handover_id)
);
CREATE TABLE IF NOT EXISTS outlets (
    issuance TEXT,
    outlet_id TEXT,
    minute INTEGER,
    node_id TEXT,
    source_id TEXT,
    amount REAL,
    parcel_id TEXT,
    lineage TEXT,
    PRIMARY KEY (issuance, outlet_id, parcel_id)
);
CREATE TABLE IF NOT EXISTS events (
    issuance TEXT,
    seq INTEGER,
    minute INTEGER,
    type TEXT,
    payload_json TEXT,
    PRIMARY KEY (issuance, seq)
);
CREATE TABLE IF NOT EXISTS state_checkpoints (
    issuance TEXT,
    checkpoint_minute INTEGER,
    source_id TEXT,
    effective_amount REAL,
    signed_amount REAL,
    in_transit_amount REAL,
    outlet_amount REAL,
    uninjected_amount REAL,
    residual_amount REAL,
    PRIMARY KEY (issuance, checkpoint_minute, source_id)
);
"""


def _connect(db_path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(str(db_path))
    connection.row_factory = sqlite3.Row
    connection.executescript(SCHEMA_SQL)
    return connection


def _write_csv(path: Path, rows: Sequence[Dict[str, Any]], fieldnames: Optional[List[str]] = None) -> None:
    if not rows:
        path.write_text("", encoding="utf-8")
        return
    fields = fieldnames or list(rows[0].keys())
    with open(path, "w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)


def write_run_attachments(run_dir: str | Path,
                           result: SimulationResult,
                           graph: Graph,
                           sources: List[SourceInput],
                           manifest: Dict[str, Any],
                           *,
                           checkpoint_minutes: Optional[List[int]] = None) -> Path:
    directory = Path(run_dir)
    csv_dir = directory / "csv"
    csv_dir.mkdir(parents=True, exist_ok=True)
    db_path = directory / "attachments.sqlite"

    signing_rows = [
        {
            "issuance": result.issuance,
            "sign_id": item.sign_id,
            "minute": item.minute,
            "port_id": item.port_id,
            "source_id": item.source_id,
            "duty_rank": item.duty_rank,
            "amount": clean_volume(item.amount),
            "parcel_id": item.parcel_id,
            "lineage": ">".join(item.lineage),
            "capacity": item.capacity,
            "cap_used_before": item.cap_used_before,
            "cap_used_after": item.cap_used_after,
        }
        for item in result.signings
    ]
    handover_rows = [
        {
            "issuance": result.issuance,
            "handover_id": item.handover_id,
            "edge_id": item.edge_id,
            "from_node": item.from_node,
            "to_node": item.to_node,
            "source_id": item.source_id,
            "parcel_id": item.parcel_id,
            "parent_parcel_id": item.parent_parcel_id,
            "lineage": ">".join(item.lineage),
            "volume": clean_volume(item.volume),
            "proportion": item.proportion,
            "depart_minute": item.depart_minute,
            "travel_minutes": item.travel_minutes,
            "arrive_minute": item.arrive_minute,
        }
        for item in result.handovers
    ]
    outlet_rows = [
        {
            "issuance": result.issuance,
            "outlet_id": item.outlet_id,
            "minute": item.minute,
            "node_id": item.node_id,
            "source_id": item.source_id,
            "amount": clean_volume(item.amount),
            "parcel_id": item.parcel_id,
            "lineage": ">".join(item.lineage),
        }
        for item in result.outlets
    ]
    source_rows = [
        {
            "issuance": result.issuance,
            "source_id": source.source_id,
            "duty_rank": source.duty_rank if source.duty_rank is not None else graph.duty_rank(source.source_id),
            "amount_effective": clean_volume(source.amount),
            "rain_minute": source.rain_minute,
            "page_id": source.page_id or "",
            "page_sha256": source.page_sha256 or "",
        }
        for source in sources
    ]

    _write_csv(csv_dir / "signings.csv", signing_rows)
    _write_csv(csv_dir / "handovers.csv", handover_rows)
    _write_csv(csv_dir / "sources.csv", source_rows)
    _write_csv(csv_dir / "outlets.csv", outlet_rows)

    checkpoint_rows: List[Dict[str, Any]] = []
    minutes = checkpoint_minutes or list(range(0, result.horizon_minute + 1))
    for minute in minutes:
        for row in state_at_minute(result, minute):
            checkpoint_rows.append({"issuance": result.issuance, "checkpoint_minute": minute, **row})
    _write_csv(csv_dir / "state_checkpoints.csv", checkpoint_rows)

    connection = _connect(db_path)
    try:
        connection.execute(
            "INSERT OR REPLACE INTO issuances VALUES (?,?,?,?,?,?,?)",
            (
                result.issuance,
                result.label,
                manifest.get("issuance_kind", "first"),
                manifest.get("base_issuance"),
                manifest.get("sealed_at", utc_now_iso()),
                result.graph_hash,
                json.dumps(manifest.get("corrections", []), ensure_ascii=False),
            ),
        )
        connection.executemany(
            "INSERT OR REPLACE INTO sources VALUES (?,?,?,?,?,?,?)",
            [tuple(row[key] for key in ("issuance", "source_id", "duty_rank", "amount_effective",
                                        "rain_minute", "page_id", "page_sha256")) for row in source_rows],
        )
        connection.executemany(
            "INSERT OR REPLACE INTO signings VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [
                (row["issuance"], row["sign_id"], index + 1, row["minute"], row["port_id"],
                 row["source_id"], row["duty_rank"], row["amount"], row["parcel_id"], row["lineage"],
                 row["capacity"], row["cap_used_before"], row["cap_used_after"])
                for index, row in enumerate(signing_rows)
            ],
        )
        connection.executemany(
            "INSERT OR REPLACE INTO handovers VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [
                (row["issuance"], row["handover_id"], index + 1, row["edge_id"], row["from_node"],
                 row["to_node"], row["source_id"], row["parcel_id"], row["parent_parcel_id"],
                 row["lineage"], row["volume"], row["proportion"], row["depart_minute"],
                 row["travel_minutes"], row["arrive_minute"],
                 json.dumps(next((h.proportion_source for h in result.handovers
                                  if h.handover_id == row["handover_id"]), None), ensure_ascii=False))
                for index, row in enumerate(handover_rows)
            ],
        )
        connection.executemany(
            "INSERT OR REPLACE INTO outlets VALUES (?,?,?,?,?,?,?,?)",
            [tuple(row[key] for key in ("issuance", "outlet_id", "minute", "node_id", "source_id",
                                        "amount", "parcel_id", "lineage")) for row in outlet_rows],
        )
        connection.executemany(
            "INSERT OR REPLACE INTO events VALUES (?,?,?,?,?)",
            [(event["issuance"], event["seq"], event["minute"], event["type"],
              json.dumps({key: value for key, value in event.items()
                          if key not in {"seq", "issuance", "minute", "type"}},
                         ensure_ascii=False, sort_keys=True))
             for event in result.events],
        )
        connection.executemany(
            "INSERT OR REPLACE INTO state_checkpoints VALUES (?,?,?,?,?,?,?,?,?)",
            [tuple(row[key] for key in ("issuance", "checkpoint_minute", "source_id",
                                        "effective_amount", "signed_amount", "in_transit_amount",
                                        "outlet_amount", "uninjected_amount", "residual_amount"))
             for row in checkpoint_rows],
        )
        connection.commit()
    finally:
        connection.close()
    return db_path


def build_combined_db(db_path: str | Path, runs: Sequence[LoadedRun],
                      diff_payload: Optional[Dict[str, Any]] = None) -> Path:
    """Combine two or more sealed runs into one queryable attachment."""
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()
    connection = _connect(path)
    try:
        for run in runs:
            manifest = run.manifest
            result_like_events = run.events
            connection.execute(
                "INSERT OR REPLACE INTO issuances VALUES (?,?,?,?,?,?,?)",
                (run.issuance, run.label, manifest.get("issuance_kind", "first"),
                 manifest.get("base_issuance"), manifest.get("sealed_at"),
                 run.graph.content_hash(),
                 json.dumps(manifest.get("corrections", []), ensure_ascii=False)),
            )
            for source in run.sources:
                rank = source.duty_rank if source.duty_rank is not None else run.graph.duty_rank(source.source_id)
                connection.execute(
                    "INSERT OR REPLACE INTO sources VALUES (?,?,?,?,?,?,?)",
                    (run.issuance, source.source_id, rank, clean_volume(source.amount),
                     source.rain_minute, source.page_id or "", source.page_sha256 or ""),
                )
            for signing in run.snapshot.get("signings", []):
                connection.execute(
                    "INSERT OR REPLACE INTO signings VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (run.issuance, signing["sign_id"], signing["order"], signing["minute"],
                     signing["port_id"], signing["source_id"], signing["duty_rank"],
                     signing["amount"], signing["parcel_id"], ">".join(signing["lineage"]),
                     signing["capacity"], signing["cap_used_before"], signing["cap_used_after"]),
                )
            for handover in run.snapshot.get("handovers", []):
                connection.execute(
                    "INSERT OR REPLACE INTO handovers VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (run.issuance, handover["handover_id"], handover["order"], handover["edge_id"],
                     handover["from_node"], handover["to_node"], handover["source_id"],
                     handover["parcel_id"], handover["parent_parcel_id"],
                     ">".join(handover["lineage"]), handover["volume"], handover["proportion"],
                     handover["depart_minute"], handover["travel_minutes"],
                     handover["arrive_minute"],
                     json.dumps(handover.get("proportion_source"), ensure_ascii=False)),
                )
            for outlet in run.snapshot.get("outlets", []):
                connection.execute(
                    "INSERT OR REPLACE INTO outlets VALUES (?,?,?,?,?,?,?,?)",
                    (run.issuance, outlet["outlet_id"], outlet["minute"], outlet["node_id"],
                     outlet["source_id"], outlet["amount"], outlet["parcel_id"],
                     ">".join(outlet["lineage"])),
                )
            for event in result_like_events:
                payload = {key: value for key, value in event.items()
                           if key not in {"seq", "issuance", "minute", "type"}}
                connection.execute(
                    "INSERT OR REPLACE INTO events VALUES (?,?,?,?,?)",
                    (run.issuance, event["seq"], event["minute"], event["type"],
                     json.dumps(payload, ensure_ascii=False, sort_keys=True)),
                )
            for minute in range(0, run.snapshot.get("horizon_minute", 0) + 1):
                reconstructed = _result_from_snapshot(run)
                for row in state_at_minute(reconstructed, minute):
                    connection.execute(
                        "INSERT OR REPLACE INTO state_checkpoints VALUES (?,?,?,?,?,?,?,?,?)",
                        (run.issuance, minute, row["source_id"], row["effective_amount"],
                         row["signed_amount"], row["in_transit_amount"], row["outlet_amount"],
                         row["uninjected_amount"], row["residual_amount"]),
                    )

        connection.executescript(COMPARISON_VIEWS_SQL)
        if diff_payload is not None:
            _write_diff_tables(connection, diff_payload)
        connection.commit()
    finally:
        connection.close()
    return path


def _result_from_snapshot(run: LoadedRun) -> SimulationResult:
    from .engine import Handover, OutletReach, Signing

    snapshot = run.snapshot
    signings = [Signing(**{key: item[key] for key in Signing.__dataclass_fields__})
                for item in snapshot.get("signings", [])]
    handovers = [Handover(**{key: item[key] for key in Handover.__dataclass_fields__})
                 for item in snapshot.get("handovers", [])]
    outlets = [OutletReach(**{key: item[key] for key in OutletReach.__dataclass_fields__})
               for item in snapshot.get("outlets", [])]
    return SimulationResult(
        issuance=run.issuance,
        label=run.label,
        graph_hash=snapshot.get("graph_sha256", run.graph.content_hash()),
        horizon_minute=snapshot.get("horizon_minute", 0),
        events=run.events,
        signings=signings,
        handovers=handovers,
        outlets=outlets,
        source_amounts=snapshot.get("source_amounts", {}),
        conservation=snapshot.get("conservation", {}),
    )


COMPARISON_VIEWS_SQL = """
CREATE VIEW IF NOT EXISTS v_two_issuance_signings AS
WITH agg AS (
    SELECT issuance, source_id,
           GROUP_CONCAT(port_id || '@' || minute || 'min x' || printf('%.6f', amount), '; ') AS allocation,
           SUM(amount) AS signed_total,
           MIN(minute) AS first_sign_minute,
           MIN(port_id) AS first_port
    FROM signings
    GROUP BY issuance, source_id
)
SELECT COALESCE(a.source_id, b.source_id) AS source_id,
       a.issuance AS v1_issuance, a.allocation AS v1_allocation,
       a.first_port AS v1_port, a.first_sign_minute AS v1_sign_minute, a.signed_total AS v1_amount,
       b.issuance AS v2_issuance, b.allocation AS v2_allocation,
       b.first_port AS v2_port, b.first_sign_minute AS v2_sign_minute, b.signed_total AS v2_amount
FROM (SELECT DISTINCT source_id FROM agg) s
LEFT JOIN agg a ON a.source_id = s.source_id AND a.issuance = (SELECT issuance FROM issuances ORDER BY sealed_at ASC, rowid ASC LIMIT 1)
LEFT JOIN agg b ON b.source_id = s.source_id AND b.issuance = (SELECT issuance FROM issuances ORDER BY sealed_at DESC, rowid DESC LIMIT 1);

CREATE VIEW IF NOT EXISTS v_issuance_signing_rows AS
SELECT i.label AS issuance_label, s.issuance, s.source_id, s.duty_rank,
       s.port_id AS receiving_port, s.minute AS sign_minute, s.amount AS signed_amount,
       s.sign_id, s.lineage
FROM signings s JOIN issuances i ON i.issuance = s.issuance
ORDER BY s.issuance, s.minute, s.duty_rank, s.port_id;

CREATE VIEW IF NOT EXISTS v_edge_handover_rows AS
SELECT i.label AS issuance_label, h.issuance, h.edge_id, h.from_node, h.to_node,
       h.source_id, h.volume AS handover_volume, h.proportion AS dinf_proportion,
       h.depart_minute AS diversion_minute, h.travel_minutes AS edge_minutes,
       h.arrive_minute AS arrival_minute, h.lineage
FROM handovers h JOIN issuances i ON i.issuance = h.issuance
ORDER BY h.issuance, h.depart_minute, h.edge_id, h.source_id;

CREATE VIEW IF NOT EXISTS v_state_at_each_minute AS
SELECT i.label AS issuance_label, c.issuance, c.checkpoint_minute, c.source_id,
       c.effective_amount, c.signed_amount AS already_first_received,
       c.in_transit_amount AS in_transit, c.outlet_amount AS actually_plotted,
       c.uninjected_amount AS not_yet_injected, c.residual_amount
FROM state_checkpoints c JOIN issuances i ON i.issuance = c.issuance
ORDER BY c.issuance, c.checkpoint_minute, c.source_id;
"""


def _write_diff_tables(connection: sqlite3.Connection, diff: Dict[str, Any]) -> None:
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS destination_changes (
            source_id TEXT,
            old_amount REAL,
            new_amount REAL,
            status TEXT,
            corrected INTEGER,
            propagated INTEGER,
            old_allocation TEXT,
            new_allocation TEXT,
            detail TEXT,
            PRIMARY KEY (source_id)
        );
        CREATE TABLE IF NOT EXISTS edge_handover_diff (
            edge_id TEXT,
            source_id TEXT,
            depart_minute INTEGER,
            travel_minutes INTEGER,
            arrive_minute INTEGER,
            proportion REAL,
            v1_volume REAL,
            v2_volume REAL,
            delta REAL,
            PRIMARY KEY (edge_id, source_id, depart_minute)
        );
        CREATE TABLE IF NOT EXISTS carry_forward (
            source_id TEXT PRIMARY KEY,
            identical INTEGER,
            in_blast_radius INTEGER,
            v1_signing_refs TEXT,
            v2_signing_refs TEXT,
            detail TEXT
        );
        CREATE TABLE IF NOT EXISTS blast_radius (
            source_id TEXT PRIMARY KEY,
            in_blast_radius INTEGER
        );
        """
    )
    connection.executemany(
        "INSERT OR REPLACE INTO destination_changes VALUES (?,?,?,?,?,?,?,?,?)",
        [(row["source_id"], row["old_amount"], row["new_amount"], row["status"],
          1 if row["corrected"] else 0, 1 if row["propagated"] else 0,
          json.dumps(row["old_allocation"], ensure_ascii=False),
          json.dumps(row["new_allocation"], ensure_ascii=False), row["detail"])
         for row in diff.get("destination_changes", [])],
    )
    connection.executemany(
        "INSERT OR REPLACE INTO edge_handover_diff VALUES (?,?,?,?,?,?,?,?,?)",
        [(row["edge_id"], row["source_id"], row["depart_minute"], row["travel_minutes"],
          row["arrive_minute"], row["proportion"], row["v1_volume"], row["v2_volume"], row["delta"])
         for row in diff.get("edge_handover_deltas", [])],
    )
    connection.executemany(
        "INSERT OR REPLACE INTO carry_forward VALUES (?,?,?,?,?,?)",
        [(row["source_id"], 1 if row["identical"] else 0,
          1 if row["in_blast_radius"] else 0,
          json.dumps(row["v1_signing_refs"], ensure_ascii=False),
          json.dumps(row["v2_signing_refs"], ensure_ascii=False), row["detail"])
         for row in diff.get("carry_forward", [])],
    )
    connection.executemany(
        "INSERT OR REPLACE INTO blast_radius VALUES (?,?)",
        [(source_id, 1) for source_id in diff.get("blast_radius_sources", [])],
    )
    connection.commit()


def query_sqlite(db_path: str | Path, sql: str, params: Sequence[Any] = ()) -> List[Dict[str, Any]]:
    connection = _connect(Path(db_path))
    try:
        rows = connection.execute(sql, params).fetchall()
        return [dict(row) for row in rows]
    finally:
        connection.close()


def export_combined_csvs(db_path: str | Path, out_dir: str | Path) -> List[Path]:
    directory = Path(out_dir)
    directory.mkdir(parents=True, exist_ok=True)
    exported = []
    exports = {
        "two_issuance_signings.csv": "SELECT * FROM v_two_issuance_signings",
        "issuance_signing_rows.csv": "SELECT * FROM v_issuance_signing_rows",
        "edge_handover_rows.csv": "SELECT * FROM v_edge_handover_rows",
        "state_checkpoints.csv": "SELECT * FROM v_state_at_each_minute",
        "destination_changes.csv": "SELECT * FROM destination_changes ORDER BY source_id",
        "edge_handover_diff.csv": "SELECT * FROM edge_handover_diff ORDER BY edge_id, source_id, depart_minute",
        "carry_forward.csv": "SELECT * FROM carry_forward ORDER BY source_id",
        "blast_radius.csv": "SELECT * FROM blast_radius ORDER BY source_id",
    }
    for filename, sql in exports.items():
        try:
            rows = query_sqlite(db_path, sql)
        except sqlite3.Error:
            continue
        path = directory / filename
        _write_csv(path, rows)
        exported.append(path)
    return exported

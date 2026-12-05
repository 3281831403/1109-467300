"""Query helpers for the SQLite attachments and sealed run directories."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from .attachments import query_sqlite


def render_table(rows: Sequence[Dict[str, Any]], columns: Optional[List[str]] = None,
                 max_width: int = 72) -> str:
    if not rows:
        return "(no rows)"
    headers = columns or list(rows[0].keys())
    string_rows = [[_cell(row.get(column, "")) for column in headers] for row in rows]
    widths = [len(header) for header in headers]
    for row in string_rows:
        for index, cell in enumerate(row):
            widths[index] = max(widths[index], min(len(cell), max_width))
    border = "  "
    header_line = "  ".join(_pad(header, widths[index]) for index, header in enumerate(headers))
    separator = "  ".join("-" * widths[index] for index in range(len(headers)))
    body = [
        "  ".join(_pad(cell[:max_width], widths[index]) if len(cell) > max_width else _pad(cell, widths[index])
                  for index, cell in enumerate(row))
        for row in string_rows
    ]
    return "\n".join([header_line, separator, *body])


def _cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, float):
        if abs(value - round(value)) < 1e-9:
            return str(int(round(value)))
        return f"{value:.6f}".rstrip("0").rstrip(".")
    return str(value)


def _pad(text: str, width: int) -> str:
    return text + " " * max(0, width - len(text))


def query_signings(db_path: str | Path, *, issuance: Optional[str] = None,
                   source_id: Optional[str] = None, port_id: Optional[str] = None) -> List[Dict[str, Any]]:
    sql = [
        "SELECT i.label AS issuance_label, s.issuance, s.source_id, s.duty_rank,",
        "       s.port_id AS receiving_port, s.minute AS sign_minute,",
        "       s.amount AS signed_amount, s.sign_id, s.lineage",
        "FROM signings s JOIN issuances i ON i.issuance = s.issuance WHERE 1=1",
    ]
    params: List[Any] = []
    if issuance:
        sql.append("AND s.issuance = ?")
        params.append(issuance)
    if source_id:
        sql.append("AND s.source_id = ?")
        params.append(source_id)
    if port_id:
        sql.append("AND s.port_id = ?")
        params.append(port_id)
    sql.append("ORDER BY s.issuance, s.minute, s.duty_rank, s.port_id")
    return query_sqlite(db_path, " ".join(sql), params)


def query_state_at(db_path: str | Path, minute: int, *, issuance: Optional[str] = None) -> List[Dict[str, Any]]:
    sql = """
        SELECT i.label AS issuance_label, c.issuance, c.checkpoint_minute, c.source_id,
               c.effective_amount, c.signed_amount AS already_first_received,
               c.in_transit_amount AS in_transit, c.outlet_amount AS actually_plotted,
               c.uninjected_amount AS not_yet_injected, c.residual_amount
        FROM state_checkpoints c JOIN issuances i ON i.issuance = c.issuance
        WHERE c.checkpoint_minute = ?
    """
    params: List[Any] = [minute]
    if issuance:
        sql += "AND c.issuance = ?"
        params.append(issuance)
    sql += "ORDER BY c.issuance, c.source_id"
    return query_sqlite(db_path, sql, params)


def query_two_issuances(db_path: str | Path) -> List[Dict[str, Any]]:
    return query_sqlite(db_path, "SELECT * FROM v_two_issuance_signings ORDER BY source_id")


def query_timeline(db_path: str | Path, source_id: str,
                   *, issuance: Optional[str] = None) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    signing_sql = """
        SELECT s.issuance, s.minute, 'sign' AS kind, s.port_id AS node,
               s.amount AS volume, s.lineage AS detail
        FROM signings s WHERE s.source_id = ?
    """
    handover_sql = """
        SELECT h.issuance, h.depart_minute AS minute, 'handover' AS kind,
               h.edge_id AS node, h.volume AS volume,
               h.from_node || '->' || h.to_node || ' arrive@' || h.arrive_minute AS detail
        FROM handovers h WHERE h.source_id = ?
    """
    outlet_sql = """
        SELECT o.issuance, o.minute, 'outlet' AS kind, o.node_id AS node,
               o.amount AS volume, o.parcel_id AS detail
        FROM outlets o WHERE o.source_id = ?
    """
    params_sign: List[Any] = [source_id]
    if issuance:
        signing_sql += "AND s.issuance = ?"
        params_sign.append(issuance)
    for sql, params in ((signing_sql, params_sign),
                        (handover_sql + (" AND h.issuance = ?" if issuance else ""),
                         [source_id] + ([issuance] if issuance else [])),
                        (outlet_sql + (" AND o.issuance = ?" if issuance else ""),
                         [source_id] + ([issuance] if issuance else []))):
        try:
            rows.extend(query_sqlite(db_path, sql, params))
        except sqlite3.Error:
            continue
    rows.sort(key=lambda row: (row.get("issuance", ""), int(row["minute"]), row["kind"]))
    return rows


def query_edge_handovers(db_path: str | Path, *, edge_id: Optional[str] = None,
                         issuance: Optional[str] = None) -> List[Dict[str, Any]]:
    sql = """
        SELECT i.label AS issuance_label, h.issuance, h.edge_id, h.from_node, h.to_node,
               h.source_id, h.volume AS handover_volume, h.proportion AS dinf_proportion,
               h.depart_minute AS diversion_minute, h.travel_minutes AS edge_minutes,
               h.arrive_minute AS arrival_minute, h.lineage
        FROM handovers h JOIN issuances i ON i.issuance = h.issuance WHERE 1=1
    """
    params: List[Any] = []
    if edge_id:
        sql += "AND h.edge_id = ?"
        params.append(edge_id)
    if issuance:
        sql += "AND h.issuance = ?"
        params.append(issuance)
    sql += "ORDER BY h.issuance, h.depart_minute, h.edge_id, h.source_id"
    return query_sqlite(db_path, sql, params)

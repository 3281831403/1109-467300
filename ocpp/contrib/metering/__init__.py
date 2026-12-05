"""Local charging-record reconciliation across an OCPP 1.6 / 2.0.1 meter swap.

Public entry points:

* :func:`load_archive` - load maintenance book, frame documents and group caps.
* :func:`reconcile_station` - run the full reconciliation and return a report.
"""
import json
from typing import Any, Dict, List, Optional

from ocpp.contrib.metering.engine import reconcile
from ocpp.contrib.metering.models import GroupCap, MaintenanceBook

__all__ = ["load_archive", "reconcile_station", "MaintenanceBook", "GroupCap"]


def _load_json(path: str) -> Any:
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def load_archive(maintenance_path: str, frame_paths: List[str],
                 caps_path: Optional[str] = None):
    """Load the station archive from local JSON files."""
    book = MaintenanceBook.from_dict(_load_json(maintenance_path))
    frame_docs = [_load_json(path) for path in frame_paths]
    group_caps: List[GroupCap] = []
    if caps_path is not None:
        caps_doc = _load_json(caps_path)
        entries = caps_doc.get("group_caps", caps_doc)
        if isinstance(entries, dict):
            entries = [entries]
        group_caps = [GroupCap.from_dict(entry) for entry in entries]
    return book, frame_docs, group_caps


def reconcile_station(maintenance_path: str, frame_paths: List[str],
                      caps_path: Optional[str] = None) -> Dict[str, Any]:
    """Convenience wrapper returning the report as plain dictionaries."""
    book, frame_docs, group_caps = load_archive(
        maintenance_path, frame_paths, caps_path)
    return reconcile(book, frame_docs, group_caps).to_dict()

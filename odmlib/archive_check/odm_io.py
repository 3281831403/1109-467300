"""Read manual records from ODM XML/JSON documents via odmlib.

The receiver never parses data files with ad-hoc XML/JSON code for ODM
documents: :func:`load_odm_root` goes through odmlib's
``XMLODMLoader``/``JSONODMLoader`` so XML and JSON readings of the same
manual record normalize to the same :class:`~odmlib.archive_check.records.ManualRecord`.

A small receiver-side "manual record" JSON dialect is also accepted for
hand-entered tables::

    {"source_id": "manual-v1", "rows": [
      {"visit": "VE.V1", "form": "F.MIN", "repeat": "1",
       "fields": {"STATUS": "complete", "TYPE": null}}]}

Omitted field keys are *unread* (absent); JSON ``null`` is an explicit null.
"""

from __future__ import annotations

import json
import os
from typing import Any, Optional

import odmlib.loader as LD
import odmlib.odm_loader as OL

from .records import InstanceRow, ManualRecord, normalize_repeat_key
from .tri import Cell


ARCHIVE_CHECK_NAMESPACE = "https://gsb.example/archive-check/v1"


def load_odm_root(path: str) -> Any:
    """Load an ODM 1.3.2 XML or JSON document with odmlib and return its root."""
    suffix = os.path.splitext(path)[1].lower()
    if suffix == ".json":
        loader = LD.ODMLoader(OL.JSONODMLoader(model_package="odm_1_3_2"))
    elif suffix in {".xml", ".xsd"}:
        loader = LD.ODMLoader(OL.XMLODMLoader(model_package="odm_1_3_2"))
    else:
        raise ValueError(f"unsupported record file extension for {path!r} (expected .xml or .json)")
    loader.open_odm_document(path)
    return loader.root()


def _cell_from_item_data(item: Any, source_id: str) -> tuple[str, Cell, dict[str, Any]]:
    item_oid = item.ItemOID
    is_null = getattr(item, "IsNull", None)
    value = getattr(item, "Value", None)
    raw = {"value": value, "is_null": is_null}
    if is_null and str(is_null).strip().lower() == "yes":
        return item_oid, Cell.null(source_id=source_id, raw=raw), raw
    if value is not None:
        return item_oid, Cell.from_value(value, source_id=source_id, raw=raw), raw
    # An ItemData element without a value and without IsNull carries no
    # readable registered value: treat it as unread.
    return item_oid, Cell.absent(source_id=source_id), raw


def records_from_odm_root(root: Any, source_id: Optional[str] = None, path: Optional[str] = None) -> ManualRecord:
    """Flatten a loaded ODM root's ClinicalData into manual record rows."""
    source_id = source_id or (os.path.basename(path) if path else "odm-record")
    record = ManualRecord(source_id=source_id, kind="odm", path=path)
    clinical_data = getattr(root, "ClinicalData", None) or []
    for clinical in clinical_data:
        for subject in getattr(clinical, "SubjectData", None) or []:
            subject_key = getattr(subject, "SubjectKey", None)
            for event in getattr(subject, "StudyEventData", None) or []:
                visit_oid = event.StudyEventOID
                for form in getattr(event, "FormData", None) or []:
                    form_oid = form.FormOID
                    form_repeat = getattr(form, "FormRepeatKey", None)
                    for group in getattr(form, "ItemGroupData", None) or []:
                        repeat_key = normalize_repeat_key(
                            form_repeat or getattr(group, "ItemGroupRepeatKey", None)
                        )
                        cells: dict[str, Cell] = {}
                        raw_values: dict[str, dict[str, Any]] = {}
                        for item in getattr(group, "ItemData", None) or []:
                            item_oid, cell, raw = _cell_from_item_data(item, source_id)
                            cells[item_oid] = cell
                            raw_values[item_oid] = raw
                        row = InstanceRow(
                            visit_oid=visit_oid,
                            form_oid=form_oid,
                            repeat_key=repeat_key,
                            cells=cells,
                            subject_key=subject_key,
                            source_id=source_id,
                            raw=raw_values,
                        )
                        record.rows.append(row)
    return record


def record_from_manual_dict(data: dict[str, Any], source_id: Optional[str] = None) -> ManualRecord:
    """Build a ManualRecord from the lightweight manual JSON dialect."""
    source_id = source_id or data.get("source_id") or "manual-record"
    record = ManualRecord(
        source_id=source_id,
        kind="manual-json",
        revision=data.get("revision"),
    )
    for row_data in data.get("rows", []) or []:
        visit_oid = row_data["visit"]
        form_oid = row_data["form"]
        repeat_key = normalize_repeat_key(row_data.get("repeat"))
        subject_key = row_data.get("subject")
        cells: dict[str, Cell] = {}
        raw_values: dict[str, Any] = {}
        for field, raw_value in (row_data.get("fields") or {}).items():
            raw_values[field] = raw_value
            if raw_value is None:
                cells[field] = Cell.null(source_id=source_id, raw=None)
            elif isinstance(raw_value, dict) and raw_value.get("state") == "null":
                cells[field] = Cell.null(source_id=source_id, raw=raw_value)
            else:
                cells[field] = Cell.from_value(raw_value, source_id=source_id, raw=raw_value)
        record.rows.append(
            InstanceRow(
                visit_oid=visit_oid,
                form_oid=form_oid,
                repeat_key=repeat_key,
                cells=cells,
                subject_key=subject_key,
                source_id=source_id,
                raw=raw_values,
            )
        )
    return record


def load_manual_record(path: str, source_id: Optional[str] = None) -> ManualRecord:
    """Load a manual record file (ODM XML, ODM JSON, or manual JSON)."""
    suffix = os.path.splitext(path)[1].lower()
    if suffix == ".json":
        with open(path, encoding="utf-8-sig") as handle:
            probe = json.load(handle)
        if isinstance(probe, dict) and "rows" in probe and "ClinicalData" not in probe and "Study" not in probe:
            return record_from_manual_dict(probe, source_id=source_id or os.path.basename(path))
    root = load_odm_root(path)
    return records_from_odm_root(root, source_id=source_id or os.path.basename(path), path=path)


def load_record_store(paths: list[str]) -> "RecordStore":  # noqa: F821 - forward ref
    """Load record files in application (correction) order into a store."""
    from .records import RecordStore

    store = RecordStore()
    for path in paths:
        store.apply_record(load_manual_record(path))
    return store

# -*- coding: utf-8 -*-
"""Handover package model: 交接单 boxes, board versions and prefix registry.

The machine-readable package is a directory containing ``package.json`` plus
the original roll (default ``cabinet.ber``).  The JSON shape mirrors the facts
the handover sheet and board-version notes provide:

* ``grammar``      - original BER tag windows for boxes / records / the shared
                     private tag / version-control records;
* ``versions``     - the two (or few) board generations a box may contain, with
                     the shared tag's meaning and the signed-VC value kind;
* ``boxes``        - per-box allowed board versions (a box is homogeneous);
* ``registration``  - template-scoped longest-prefix registration entries.

The canonical example under ``examples/sensor-cabinet/`` is a complete package
and doubles as the executable specification of the format.
"""

from __future__ import absolute_import

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


DEFAULT_GRAMMAR: Dict[str, Any] = {
    # Outer indefinite-length container of one box (private tag 1, constructed).
    "box_tag": {"class": "private", "number": 1, "constructed": True},
    # Inner container holding the board records (context tag 2, constructed,
    # often indefinite with its own EOC).
    "records_tag": {"class": "context", "number": 2, "constructed": True},
    # One sensor/board record is a universal SEQUENCE.
    "record_tag": {"class": "universal", "number": 16, "constructed": True},
    # Sequence number field: universal INTEGER inside the record.
    "seq_tag": {"class": "universal", "number": 2, "constructed": False},
    # The shared own/context tag whose content is OID-octets or INTEGER-octets.
    "shared_tag": {"class": "context", "number": 7, "constructed": False},
    # Record body (must survive any wrong early version guess).
    "body_tag": {"class": "universal", "number": 4, "constructed": False},
    # Tail version-control / attestation records after the inner EOC.  Each
    # selector carries the role reported in the conflict source.
    "attestation_tags": [
        {"class": "context", "number": 12, "constructed": True,
         "role": "explicit_version_control"},
        {"class": "context", "number": 13, "constructed": True,
         "role": "extra_attestation_visa"},
    ],
    # A signature entry is a SEQUENCE { seq INTEGER, signed OID/INTEGER }.
    "sig_entry_tag": {"class": "universal", "number": 16, "constructed": True},
    "signed_oid_tag": {"class": "universal", "number": 6, "constructed": False},
    "signed_integer_tag": {"class": "universal", "number": 2, "constructed": False},
}


@dataclass
class BoardVersion:
    version_id: str
    label: str
    content_kind: str          # "oid" | "integer"
    template: str
    vc_value_kind: str         # "oid" | "integer"
    shared_tag: Dict[str, Any]
    spec_path: Optional[str] = None
    notes: str = ""


@dataclass
class BoxSpec:
    box_id: str
    ordinal: int
    allowed_versions: List[str]
    title: str = ""
    scenario: str = ""


@dataclass
class RegistrationEntry:
    entry_id: str
    name: str
    template: str
    prefix_arcs: Optional[Tuple[int, ...]] = None
    numeric_exact: Optional[int] = None
    decimal_prefix: Optional[str] = None
    note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        result: Dict[str, Any] = {"entry_id": self.entry_id, "name": self.name,
                                  "template": self.template}
        if self.prefix_arcs is not None:
            result["prefix"] = list(self.prefix_arcs)
        if self.numeric_exact is not None:
            result["numeric_exact"] = self.numeric_exact
        if self.decimal_prefix is not None:
            result["decimal_prefix"] = self.decimal_prefix
        if self.note:
            result["note"] = self.note
        return result


@dataclass
class Package:
    source_dir: Path
    cabinet_id: str
    roll_path: Path
    grammar: Dict[str, Any]
    versions: Dict[str, BoardVersion]
    boxes: List[BoxSpec]
    registrations: Dict[str, List[RegistrationEntry]]
    raw: Dict[str, Any] = field(default_factory=dict)

    def registration_entries(self, template: str) -> List[RegistrationEntry]:
        return self.registrations.get(template, [])

    def validate(self) -> List[str]:
        """Return a list of manifest consistency problems (empty == valid)."""

        problems: List[str] = []
        if not self.roll_path.exists():
            problems.append("roll file not found: %s" % self.roll_path)
        if not self.versions:
            problems.append("package defines no board versions")
        for box in self.boxes:
            for vid in box.allowed_versions:
                if vid not in self.versions:
                    problems.append("box %s references unknown version %s" % (box.box_id, vid))
        for template, entries in self.registrations.items():
            arc_prefixes = [e.prefix_arcs for e in entries if e.prefix_arcs is not None]
            if len(arc_prefixes) != len(set(arc_prefixes)):
                problems.append("duplicate arc prefix in template %s" % template)
            dec_prefixes = [e.decimal_prefix for e in entries if e.decimal_prefix is not None]
            if len(dec_prefixes) != len(set(dec_prefixes)):
                problems.append("duplicate decimal prefix in template %s" % template)
        for vid, version in self.versions.items():
            if version.content_kind not in ("oid", "integer"):
                problems.append("version %s has bad content_kind %r" % (vid, version.content_kind))
            if version.vc_value_kind not in ("oid", "integer"):
                problems.append("version %s has bad vc_value_kind %r" % (vid, version.vc_value_kind))
        return problems


def _parse_registration(data: Dict[str, Any]) -> RegistrationEntry:
    prefix = data.get("prefix")
    prefix_arcs = tuple(int(x) for x in prefix) if prefix else None
    return RegistrationEntry(
        entry_id=str(data["entry_id"]),
        name=str(data.get("name", data["entry_id"])),
        template=str(data["template"]),
        prefix_arcs=prefix_arcs,
        numeric_exact=data.get("numeric_exact"),
        decimal_prefix=data.get("decimal_prefix"),
        note=str(data.get("note", "")),
    )


def load_package(path: str) -> Package:
    """Load a package from a directory or a ``package.json`` file path."""

    path = Path(path)
    manifest_path = path if path.is_file() else path / "package.json"
    source_dir = manifest_path.parent
    with manifest_path.open("r", encoding="utf-8") as handle:
        raw = json.load(handle)

    grammar = dict(DEFAULT_GRAMMAR)
    grammar.update(raw.get("grammar", {}))
    # Deep-merge the attestation tag list when provided wholesale.
    if "attestation_tags" in raw.get("grammar", {}):
        grammar["attestation_tags"] = raw["grammar"]["attestation_tags"]

    roll_name = raw.get("roll_file", "cabinet.ber")
    roll_path = Path(roll_name)
    if not roll_path.is_absolute():
        roll_path = source_dir / roll_path

    versions: Dict[str, BoardVersion] = {}
    for vid, vdata in raw.get("board_versions", {}).items():
        shared = dict(DEFAULT_GRAMMAR["shared_tag"])
        shared.update(vdata.get("shared_tag", {}))
        versions[vid] = BoardVersion(
            version_id=vid,
            label=str(vdata.get("label", vid)),
            content_kind=str(vdata["content_kind"]),
            template=str(vdata.get("template", vid)),
            vc_value_kind=str(vdata.get("vc_value_kind", vdata["content_kind"])),
            shared_tag=shared,
            spec_path=str(vdata["spec_path"]) if vdata.get("spec_path") else None,
            notes=str(vdata.get("notes", "")),
        )

    boxes = [
        BoxSpec(
            box_id=str(b["box_id"]),
            ordinal=int(b.get("ordinal", index + 1)),
            allowed_versions=list(b["allowed_versions"]),
            title=str(b.get("title", "")),
            scenario=str(b.get("scenario", "")),
        )
        for index, b in enumerate(raw.get("boxes", []))
    ]
    boxes.sort(key=lambda b: b.ordinal)

    registrations: Dict[str, List[RegistrationEntry]] = {}
    for entry_data in raw.get("registration", []):
        entry = _parse_registration(entry_data)
        registrations.setdefault(entry.template, []).append(entry)

    return Package(
        source_dir=source_dir,
        cabinet_id=str(raw.get("cabinet_id", source_dir.name)),
        roll_path=roll_path,
        grammar=grammar,
        versions=versions,
        boxes=boxes,
        registrations=registrations,
        raw=raw,
    )

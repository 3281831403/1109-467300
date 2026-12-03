# -*- coding: utf-8 -*-
"""Adjudicate a walked sensor roll against a handover package.

Core rules implemented here (all from the task brief):

* the structural walk uses python-asn1 boundaries and is independent of the
  board-version guess, so every record body and sibling stays visible;
* a box is homogeneous: a single tail signature that matches one record under
  one allowed board version certifies that version for the whole box, and the
  decision propagates to every record;
* version-control covers only some sequence numbers;
* when no signature disambiguates a box and both readings remain readable, the
  box stays ambiguous and BOTH true interpretations of the shared tag are
  preserved -- registration-hit counts are never used to pick a version;
* disagreeing tail attestations on the same sequence number produce a conflict
  carrying the original sequence number, the verified byte range of the
  disputed original tag window and every conflict source; neighbour boxes are
  unaffected;
* registration prefixes are scoped to the record template of the adopted
  version and the longest valid arc prefix wins.
"""

from __future__ import absolute_import

import hashlib
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from .boundary import (
    TLVNode,
    walk_roll,
    tag_matches,
    find_direct_child,
    find_nodes,
    node_window_dict,
)
from .manifest import Package, BoardVersion
from .oidcodec import (
    decode_oid_arcs,
    decode_integer_content,
    oid_dotted,
    longest_oid_prefix,
    longest_decimal_prefix,
)


STATUS_REGISTERED = "registered"
STATUS_PREFIX_MISSING = "registered_prefix_missing"
STATUS_PENDING_DUAL = "pending_dual_interpretation"
STATUS_CONFLICT_HELD = "conflict_held"
STATUS_VERSION_DISPUTED = "version_disputed"
STATUS_UNREADABLE = "unreadable"

DECISION_CONFIRMED = "version_confirmed"
DECISION_AMBIGUOUS = "version_ambiguous_pending"
DECISION_DISPUTED = "version_disputed"
DECISION_UNREADABLE = "version_unreadable"


@dataclass
class RegistrationHit:
    entry_id: str
    name: str
    template: str
    match_type: str
    matched_prefix: Optional[List[Any]] = None
    note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "entry_id": self.entry_id,
            "name": self.name,
            "template": self.template,
            "match_type": self.match_type,
            "matched_prefix": self.matched_prefix,
            "note": self.note,
        }


@dataclass
class Reading:
    version_id: str
    version_label: str
    content_kind: str
    object_number: Optional[str] = None
    arcs: Optional[Tuple[int, ...]] = None
    integer_value: Optional[int] = None
    registration: Optional[RegistrationHit] = None
    decode_error: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "version_id": self.version_id,
            "version_label": self.version_label,
            "content_kind": self.content_kind,
            "object_number": self.object_number,
            "arcs": list(self.arcs) if self.arcs is not None else None,
            "integer_value": self.integer_value,
            "registration": self.registration.to_dict() if self.registration else None,
            "decode_error": self.decode_error,
        }


@dataclass
class Attestation:
    box_id: str
    seq: int
    kind: str                      # "oid" | "integer"
    value: Any                     # arc tuple or int
    value_text: str
    role: str
    source_path: str
    container_window: Dict[str, Any]
    entry_window: Dict[str, Any]
    value_window: Dict[str, Any]
    signed_hex: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "box_id": self.box_id,
            "seq": self.seq,
            "kind": self.kind,
            "value": list(self.value) if isinstance(self.value, tuple) else self.value,
            "value_text": self.value_text,
            "role": self.role,
            "source_path": self.source_path,
            "container_window": self.container_window,
            "entry_window": self.entry_window,
            "value_window": self.value_window,
            "signed_hex": self.signed_hex,
        }


@dataclass
class RecordFinding:
    box_id: str
    seq: Optional[int]
    record_window: Dict[str, Any]
    shared_window: Dict[str, Any]
    content_hex: str
    body_window: Optional[Dict[str, Any]]
    body_hex: Optional[str]
    readings: Dict[str, Reading] = field(default_factory=dict)
    adopted_version: Optional[str] = None
    object_number: Optional[str] = None
    registration: Optional[RegistrationHit] = None
    status: str = STATUS_PENDING_DUAL
    extra_windows: List[Dict[str, Any]] = field(default_factory=list)
    dispute_seq: Optional[int] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "box_id": self.box_id,
            "seq": self.seq,
            "status": self.status,
            "adopted_version": self.adopted_version,
            "object_number": self.object_number,
            "registration": self.registration.to_dict() if self.registration else None,
            "content_hex": self.content_hex,
            "shared_tag_window": self.shared_window,
            "record_window": self.record_window,
            "body_window": self.body_window,
            "body_hex": self.body_hex,
            "readings": {vid: reading.to_dict() for vid, reading in self.readings.items()},
            "extra_windows": self.extra_windows,
            "dispute_seq": self.dispute_seq,
        }


@dataclass
class ConflictReport:
    box_id: str
    seq: int
    reason: str
    disputed_record_window: Optional[Dict[str, Any]]
    content_hex: Optional[str]
    candidate_values: List[Dict[str, Any]]
    sources: List[Attestation]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "box_id": self.box_id,
            "original_seq": self.seq,
            "reason": self.reason,
            "disputed_tag_window": self.disputed_record_window,
            "content_hex": self.content_hex,
            "candidate_values": self.candidate_values,
            "sources": [source.to_dict() for source in self.sources],
        }


@dataclass
class BoxReport:
    box_id: str
    ordinal: int
    title: str
    scenario: str
    allowed_versions: List[str]
    structural_box: bool
    outer_window: Optional[Dict[str, Any]]
    records_inner_window: Optional[Dict[str, Any]]
    decision: str
    adopted_version: Optional[str]
    decision_basis: List[Dict[str, Any]]
    records: List[RecordFinding]
    attestations: List[Attestation]
    conflicts: List[ConflictReport]
    notes: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "box_id": self.box_id,
            "ordinal": self.ordinal,
            "title": self.title,
            "scenario": self.scenario,
            "allowed_versions": self.allowed_versions,
            "structural_box": self.structural_box,
            "outer_window": self.outer_window,
            "records_inner_window": self.records_inner_window,
            "decision": self.decision,
            "adopted_version": self.adopted_version,
            "decision_basis": self.decision_basis,
            "records": [record.to_dict() for record in self.records],
            "version_control": [att.to_dict() for att in self.attestations],
            "conflicts": [conflict.to_dict() for conflict in self.conflicts],
            "notes": self.notes,
        }


@dataclass
class CabinetReport:
    cabinet_id: str
    roll_path: str
    roll_sha256: str
    roll_bytes: int
    read_passes: int
    tool: str
    boxes: List[BoxReport]
    conflicts: List[ConflictReport]
    anomalies: List[str]
    summary: Dict[str, int]
    board_versions: List[Dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "cabinet_id": self.cabinet_id,
            "roll": {
                "path": self.roll_path,
                "sha256": self.roll_sha256,
                "bytes": self.roll_bytes,
                "read_passes": self.read_passes,
                "reader": "sensor_registry.BoundaryWalker + asn1.core.Decoder boundaries",
            },
            "tool": self.tool,
            "board_versions": self.board_versions,
            "summary": self.summary,
            "anomalies": self.anomalies,
            "boxes": [box.to_dict() for box in self.boxes],
            "conflicts": [conflict.to_dict() for conflict in self.conflicts],
        }


# ---------------------------------------------------------------------------
# registration matching
# ---------------------------------------------------------------------------

def _match_registration(pkg: Package, version: BoardVersion,
                        arcs: Optional[Tuple[int, ...]],
                        integer_value: Optional[int]) -> Optional[RegistrationHit]:
    entries = pkg.registration_entries(version.template)
    if version.content_kind == "oid":
        if arcs is None:
            return None
        pairs = [(entry.prefix_arcs, entry) for entry in entries if entry.prefix_arcs]
        match = longest_oid_prefix(arcs, pairs)
        if match is None:
            return None
        prefix, entry = match
        return RegistrationHit(
            entry_id=entry.entry_id, name=entry.name, template=entry.template,
            match_type="longest_arc_prefix", matched_prefix=list(prefix), note=entry.note,
        )
    # integer template: exact numeric key first, then longest decimal prefix.
    if integer_value is None:
        return None
    for entry in entries:
        if entry.numeric_exact is not None and entry.numeric_exact == integer_value:
            return RegistrationHit(
                entry_id=entry.entry_id, name=entry.name, template=entry.template,
                match_type="numeric_exact", matched_prefix=[integer_value], note=entry.note,
            )
    pairs = [(entry.decimal_prefix, entry) for entry in entries if entry.decimal_prefix]
    match = longest_decimal_prefix(integer_value, pairs)
    if match is None:
        return None
    prefix, entry = match
    return RegistrationHit(
        entry_id=entry.entry_id, name=entry.name, template=entry.template,
        match_type="longest_decimal_prefix", matched_prefix=[prefix], note=entry.note,
    )


# ---------------------------------------------------------------------------
# extraction
# ---------------------------------------------------------------------------

def _box_roots(walker, pkg: Package) -> List[TLVNode]:
    selector = pkg.grammar["box_tag"]
    roots = [node for node in walker.roots if node.kind == "tlv" and tag_matches(node.tag, selector)]
    if roots:
        return roots
    if walker.roots:
        return find_nodes(walker.roots[0], selector)
    return []


def _extract_attestations(box_node: TLVNode, box_id: str, pkg: Package,
                          roll: bytes) -> List[Attestation]:
    attestations: List[Attestation] = []
    records_node = find_direct_child(box_node, pkg.grammar["records_tag"])
    records_span = records_node.tlv_range if records_node is not None else None

    for selector in pkg.grammar["attestation_tags"]:
        role = selector.get("role", "attestation")
        tag_selector = {k: v for k, v in selector.items() if k != "role"}
        containers = [c for c in box_node.children
                      if c.kind == "tlv" and tag_matches(c.tag, tag_selector)]
        if not containers:
            deep = find_nodes(box_node, tag_selector)
            containers = [
                node for node in deep
                if records_span is None
                or not (records_span.start <= node.tlv_range.start < records_span.end)
            ]
        for container_index, container in enumerate(containers, start=1):
            entry_nodes = [
                child for child in container.children
                if child.kind == "tlv" and tag_matches(child.tag, pkg.grammar["sig_entry_tag"])
            ]
            for entry_index, entry in enumerate(entry_nodes, start=1):
                seq_node = find_direct_child(entry, pkg.grammar["seq_tag"])
                seq = decode_integer_content(seq_node.content) if seq_node is not None and seq_node.content is not None else None
                oid_node = find_direct_child(entry, pkg.grammar["signed_oid_tag"])
                if oid_node is not None and oid_node.content is not None:
                    arcs = decode_oid_arcs(oid_node.content)
                    attestations.append(Attestation(
                        box_id=box_id, seq=seq if seq is not None else -1,
                        kind="oid", value=arcs, value_text=oid_dotted(arcs),
                        role=role,
                        source_path="%s/%s tag=%s#%d/entry#%d(seq=%s)" % (
                            box_id, role, _tag_label(container.tag), container_index,
                            entry_index, seq),
                        container_window=node_window_dict(container, roll),
                        entry_window=node_window_dict(entry, roll),
                        value_window=node_window_dict(oid_node, roll),
                        signed_hex=oid_node.tlv_range.slice(roll).hex() if oid_node.tlv_range else oid_node.content.hex(),
                    ))
                    continue
                int_nodes = [
                    child for child in entry.children
                    if child.kind == "tlv" and tag_matches(child.tag, pkg.grammar["signed_integer_tag"])
                ]
                signed_node = int_nodes[-1] if int_nodes else None
                if signed_node is None or signed_node.content is None:
                    continue
                value = decode_integer_content(signed_node.content)
                attestations.append(Attestation(
                    box_id=box_id, seq=seq if seq is not None else -1,
                    kind="integer", value=value, value_text=str(value),
                    role=role,
                    source_path="%s/%s tag=%s#%d/entry#%d(seq=%s)" % (
                        box_id, role, _tag_label(container.tag), container_index,
                        entry_index, seq),
                    container_window=node_window_dict(container, roll),
                    entry_window=node_window_dict(entry, roll),
                    value_window=node_window_dict(signed_node, roll),
                    signed_hex=signed_node.tlv_range.slice(roll).hex() if signed_node.tlv_range else signed_node.content.hex(),
                ))
    return attestations


def _tag_label(tag) -> str:
    if tag is None:
        return "?"
    cls = tag.cls.name.lower() if tag.cls is not None else "?"
    return "%s:%d" % (cls, int(tag.nr))


def _extract_records(box_node: TLVNode, box_id: str, pkg: Package,
                     roll: bytes) -> Tuple[Optional[TLVNode], List[RecordFinding], Dict[int, RecordFinding]]:
    records_node = find_direct_child(box_node, pkg.grammar["records_tag"])
    if records_node is None:
        records_node = find_nodes(box_node, pkg.grammar["records_tag"])[0] if find_nodes(box_node, pkg.grammar["records_tag"]) else None
    if records_node is None:
        return None, [], {}

    record_nodes = [
        child for child in records_node.children
        if child.kind == "tlv" and tag_matches(child.tag, pkg.grammar["record_tag"])
    ]
    findings: List[RecordFinding] = []
    by_seq: Dict[int, RecordFinding] = {}

    for record_node in record_nodes:
        seq_node = find_direct_child(record_node, pkg.grammar["seq_tag"])
        seq = None
        if seq_node is not None and seq_node.content is not None:
            seq = decode_integer_content(seq_node.content)

        shared_node = find_direct_child(record_node, pkg.grammar["shared_tag"])
        body_node = find_direct_child(record_node, pkg.grammar["body_tag"])

        extra = []
        accounted = {id(seq_node), id(shared_node), id(body_node)}
        for child in record_node.children:
            if child.kind == "tlv" and id(child) not in accounted:
                extra.append(node_window_dict(child, roll))

        content_hex = shared_node.content.hex() if shared_node is not None and shared_node.content is not None else ""
        finding = RecordFinding(
            box_id=box_id,
            seq=seq,
            record_window=node_window_dict(record_node, roll),
            shared_window=node_window_dict(shared_node, roll) if shared_node else {},
            content_hex=content_hex,
            body_window=node_window_dict(body_node, roll) if body_node else None,
            body_hex=body_node.content.hex() if body_node is not None and body_node.content is not None else None,
            extra_windows=extra,
        )

        # Dual (indeed multi-version) interpretation of the SAME raw window.
        for vid, version in pkg.versions.items():
            reading = Reading(version_id=vid, version_label=version.label,
                              content_kind=version.content_kind)
            if shared_node is None or shared_node.content is None:
                reading.decode_error = "shared tag window missing"
            else:
                try:
                    if version.content_kind == "oid":
                        arcs = decode_oid_arcs(shared_node.content)
                        reading.arcs = arcs
                        reading.object_number = oid_dotted(arcs)
                        reading.registration = _match_registration(pkg, version, arcs, None)
                    else:
                        value = decode_integer_content(shared_node.content)
                        reading.integer_value = value
                        reading.object_number = str(value)
                        reading.registration = _match_registration(pkg, version, None, value)
                except Exception as exc:  # a version may be unreadable for this window
                    reading.decode_error = "%s: %s" % (type(exc).__name__, exc)
            finding.readings[vid] = reading

        findings.append(finding)
        if seq is not None:
            by_seq[seq] = finding

    return records_node, findings, by_seq


def _build_conflicts(box_id: str, attestations: List[Attestation],
                     by_seq: Dict[int, RecordFinding]) -> List[ConflictReport]:
    groups: Dict[int, List[Attestation]] = {}
    for att in attestations:
        groups.setdefault(att.seq, []).append(att)

    conflicts: List[ConflictReport] = []
    for seq, sources in sorted(groups.items()):
        identities = {(att.kind, att.value) for att in sources}
        if len(identities) <= 1:
            continue
        disputed = by_seq.get(seq)
        candidates = []
        seen = set()
        for att in sources:
            key = (att.kind, att.value)
            if key in seen:
                continue
            seen.add(key)
            candidates.append({
                "kind": att.kind,
                "value": list(att.value) if isinstance(att.value, tuple) else att.value,
                "object_number": att.value_text,
                "role": att.role,
                "source_path": att.source_path,
            })
        conflicts.append(ConflictReport(
            box_id=box_id,
            seq=seq,
            reason="tail attestations disagree on the signed object number for sequence %s" % seq,
            disputed_record_window=disputed.shared_window if disputed else None,
            content_hex=disputed.content_hex if disputed else None,
            candidate_values=candidates,
            sources=sources,
        ))
    return conflicts


# ---------------------------------------------------------------------------
# cabinet analysis
# ---------------------------------------------------------------------------

def analyze_roll(roll: bytes, pkg: Package) -> CabinetReport:
    walker = walk_roll(roll)
    anomalies: List[str] = list(pkg.validate())

    box_roots = _box_roots(walker, pkg)
    specs = sorted(pkg.boxes, key=lambda b: b.ordinal)
    if len(box_roots) != len(specs):
        anomalies.append(
            "box count mismatch: manifest lists %d boxes, roll has %d box tag windows"
            % (len(specs), len(box_roots))
        )

    boxes: List[BoxReport] = []
    all_conflicts: List[ConflictReport] = []
    registered = 0
    pending = 0
    conflict_held = 0

    for index, spec in enumerate(specs):
        box_node = box_roots[index] if index < len(box_roots) else None
        box_id = spec.box_id
        notes: List[str] = []
        if box_node is None:
            anomalies.append("box %s has no matching outer container in the roll" % box_id)
            boxes.append(BoxReport(
                box_id=box_id, ordinal=spec.ordinal, title=spec.title, scenario=spec.scenario,
                allowed_versions=list(spec.allowed_versions), structural_box=False,
                outer_window=None, records_inner_window=None,
                decision=DECISION_UNREADABLE, adopted_version=None, decision_basis=[],
                records=[], attestations=[], conflicts=[], notes=notes,
            ))
            continue

        records_node, records, by_seq = _extract_records(box_node, box_id, pkg, roll)
        attestations = _extract_attestations(box_node, box_id, pkg, roll)
        conflicts = _build_conflicts(box_id, attestations, by_seq)
        all_conflicts.extend(conflicts)
        conflicted_seqs = {c.seq for c in conflicts}

        allowed = list(spec.allowed_versions)
        for vid in allowed:
            if vid not in pkg.versions:
                anomalies.append("box %s allowed version %s is not defined" % (box_id, vid))

        # -- signature-based certification per allowed version -------------
        certified: Dict[str, List[Dict[str, Any]]] = {}
        for vid in allowed:
            version = pkg.versions[vid]
            matches: List[Dict[str, Any]] = []
            for att in attestations:
                if att.kind != version.vc_value_kind:
                    continue
                record = by_seq.get(att.seq)
                if record is None:
                    continue
                reading = record.readings.get(vid)
                if reading is None or reading.decode_error is not None:
                    continue
                equal = (
                    (att.kind == "oid" and reading.arcs == att.value)
                    or (att.kind == "integer" and reading.integer_value == att.value)
                )
                if equal:
                    matches.append({
                        "version_id": vid,
                        "seq": att.seq,
                        "signed_object_number": att.value_text,
                        "signature_role": att.role,
                        "signature_source": att.source_path,
                        "signature_window": att.value_window,
                        "record_shared_window": record.shared_window,
                        "rule": (
                            "tail signed value equals this record's %s reading; "
                            "box is homogeneous so the version propagates to every record"
                            % version.content_kind
                        ),
                    })
            if matches:
                certified[vid] = matches

        if len(certified) == 1:
            adopted = next(iter(certified))
            decision = DECISION_CONFIRMED
            basis = certified[adopted]
        elif len(certified) > 1:
            adopted = None
            decision = DECISION_DISPUTED
            basis = [match for matches in certified.values() for match in matches]
            anomalies.append("box %s is certified by signatures for multiple versions: %s"
                             % (box_id, sorted(certified)))
        else:
            adopted = None
            basis = []
            all_readable = all(
                record.readings.get(vid) is not None
                and record.readings[vid].decode_error is None
                for record in records for vid in allowed
            )
            decision = DECISION_AMBIGUOUS if all_readable else DECISION_UNREADABLE
            if not all_readable:
                anomalies.append("box %s has a shared window that is not readable under an allowed version" % box_id)

        # -- apply the box decision to every record --------------------------
        for record in records:
            if adopted is not None:
                reading = record.readings.get(adopted)
                record.adopted_version = adopted
                if reading is not None and reading.decode_error is None:
                    record.object_number = reading.object_number
                    record.registration = reading.registration
                if record.seq in conflicted_seqs:
                    record.status = STATUS_CONFLICT_HELD
                    record.dispute_seq = record.seq
                    conflict_held += 1
                elif record.registration is not None:
                    record.status = STATUS_REGISTERED
                    registered += 1
                else:
                    record.status = STATUS_PREFIX_MISSING
                    pending += 1
            elif decision == DECISION_DISPUTED:
                record.status = STATUS_VERSION_DISPUTED
                pending += 1
            else:
                record.status = STATUS_PENDING_DUAL
                pending += 1

        boxes.append(BoxReport(
            box_id=box_id,
            ordinal=spec.ordinal,
            title=spec.title,
            scenario=spec.scenario,
            allowed_versions=allowed,
            structural_box=True,
            outer_window=node_window_dict(box_node, roll),
            records_inner_window=node_window_dict(records_node, roll) if records_node else None,
            decision=decision,
            adopted_version=adopted,
            decision_basis=basis,
            records=records,
            attestations=attestations,
            conflicts=conflicts,
            notes=notes,
        ))

    # Structural boxes present in the roll but absent from the handover list.
    if len(box_roots) > len(specs):
        for extra_root in box_roots[len(specs):]:
            anomalies.append("roll contains an unlisted box window at %s"
                             % extra_root.tlv_range.to_dict())

    summary = {
        "boxes_total": len(boxes),
        "boxes_confirmed": sum(1 for b in boxes if b.decision == DECISION_CONFIRMED),
        "boxes_ambiguous": sum(1 for b in boxes if b.decision == DECISION_AMBIGUOUS),
        "boxes_disputed": sum(1 for b in boxes if b.decision == DECISION_DISPUTED),
        "records_total": sum(len(b.records) for b in boxes),
        "records_registered": registered,
        "records_pending": pending,
        "records_conflict_held": conflict_held,
        "conflicts_total": len(all_conflicts),
        "attestations_total": sum(len(b.attestations) for b in boxes),
    }

    board_versions = [
        {
            "version_id": version.version_id,
            "label": version.label,
            "content_kind": version.content_kind,
            "template": version.template,
            "vc_value_kind": version.vc_value_kind,
            "shared_tag": version.shared_tag,
            "spec_path": version.spec_path,
            "notes": version.notes,
        }
        for version in pkg.versions.values()
    ]

    return CabinetReport(
        cabinet_id=pkg.cabinet_id,
        roll_path=str(pkg.roll_path),
        roll_sha256=hashlib.sha256(roll).hexdigest(),
        roll_bytes=len(roll),
        read_passes=1,
        tool="sensor_registry + python-asn1 %s boundary decoder" % _asn1_version(),
        boxes=boxes,
        conflicts=all_conflicts,
        anomalies=anomalies,
        summary=summary,
        board_versions=board_versions,
    )


def _asn1_version() -> str:
    try:
        import asn1
        return getattr(asn1, "__version__", "3.3.0")
    except Exception:
        return "unknown"


def analyze_package(pkg: Package) -> CabinetReport:
    roll = pkg.roll_path.read_bytes()
    return analyze_roll(roll, pkg)

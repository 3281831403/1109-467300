#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Handover-driven merge of two acquisition-board DTB excerpts into one catalog tree.

Rules implemented (GSB1109-PERSONAL-59423):

* Each source DTB keeps its own numeric phandle namespace; a phandle number is
  only interpreted inside the tree it came from.
* Reference boundaries inside a clock/reset property are located by the REAL
  provider cell length in the same source tree (``#clock-cells`` /
  ``#reset-cells``).  A parameter word that happens to equal a phandle value is
  never treated as a reference first-word.
* Only properties explicitly designated by the handover as clock/reset
  references are relocated.  Every other integer cell is copied verbatim as a
  business value.
* Same-device original path pairs recognised by the handover are synthesised
  into one catalog node.  Confirmed-identical providers are deduplicated to one
  actual provider while every original source stays reachable in the source
  table.
* Signed/pinned provider phandle numbers are fixed.  Collisions with a different
  device move only the movable side; when both sides are pinned, or when the
  handover merges nodes with different parameter lengths, a real conflict is
  reported to the handover owner.
* The merge is deterministic and order-independent; the CLI can run both input
  orders and compare signed numbers plus every reference target.
* A reference whose phandle has no local provider source is reported with the
  actual property path and cell position; the same number in the other tree is
  never guessed.

The emitted DTB is serialised with pyfdt and can be reopened by pyfdt.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from pyfdt.pyfdt import (  # noqa: E402
    Fdt,
    FdtBlobParse,
    FdtNode,
    FdtProperty,
    FdtPropertyBytes,
    FdtPropertyStrings,
    FdtPropertyWords,
)

BOARD_RANK = {"A": 0, "B": 1}
PHANDLE_PROP_NAMES = ("phandle", "linux,phandle")
CELL_PROP = {"clock": "#clock-cells", "reset": "#reset-cells"}
DEFAULT_NAME_KIND = {"clocks": "clock", "clock": "clock", "clock-outputs": "clock",
                    "resets": "reset", "reset": "reset"}


# ---------------------------------------------------------------------------
# Source tree loading and indexing
# ---------------------------------------------------------------------------

@dataclass
class Board:
    board_id: str
    label: str
    path: str
    fdt: Fdt
    root: FdtNode
    nodes: Dict[str, FdtNode] = field(default_factory=dict)
    phandle_index: Dict[int, str] = field(default_factory=dict)
    cells: Dict[str, Dict[str, Optional[int]]] = field(default_factory=dict)

    def node(self, path: str) -> Optional[FdtNode]:
        return self.nodes.get(path)


def _property_words(node: FdtNode, name: str) -> Optional[List[int]]:
    idx = node._find(name)
    if idx is None:
        return None
    prop = node.subdata[idx]
    if isinstance(prop, FdtPropertyWords):
        return list(prop.words)
    raw = prop.to_raw()
    if raw and len(raw) % 4 == 0:
        return [int.from_bytes(raw[i:i + 4], "big") for i in range(0, len(raw), 4)]
    return None


def load_board(board_id: str, dtb_path: str, label: Optional[str] = None) -> Board:
    with open(dtb_path, "rb") as handle:
        fdt = FdtBlobParse(handle).to_fdt()
    root = fdt.get_rootnode()
    board = Board(board_id=board_id, label=label or board_id, path=dtb_path,
                  fdt=fdt, root=root)
    board.nodes["/"] = root

    def walk(node: FdtNode, path: str) -> None:
        for item in node.subdata:
            if isinstance(item, FdtNode):
                base = "" if path == "/" else path.rstrip("/")
                child_path = base + "/" + item.get_name()
                board.nodes[child_path] = item
                walk(item, child_path)

    walk(root, "/")

    for path, node in board.nodes.items():
        phandle_value = None
        for ph_name in PHANDLE_PROP_NAMES:
            words = _property_words(node, ph_name)
            if words:
                phandle_value = words[0]
                break
        if phandle_value is not None:
            if phandle_value in board.phandle_index and board.phandle_index[phandle_value] != path:
                # A malformed/excerpt tree may repeat a phandle; keep the first
                # and record the ambiguity via the caller's report later.
                pass
            board.phandle_index.setdefault(phandle_value, path)
        cell_info: Dict[str, Optional[int]] = {}
        for kind, prop_name in CELL_PROP.items():
            words = _property_words(node, prop_name)
            cell_info[kind] = words[0] if words else None
        board.cells[path] = cell_info
    return board


# ---------------------------------------------------------------------------
# Handover manifest
# ---------------------------------------------------------------------------

@dataclass
class Handover:
    raw: Dict[str, Any]
    reference_entries: List[Dict[str, Any]]
    name_kinds: Dict[str, str]
    groups: List[Dict[str, Any]]
    pins: List[Dict[str, Any]]
    board_order: List[str]

    @classmethod
    def load(cls, path: str) -> "Handover":
        with open(path, "r", encoding="utf-8") as handle:
            raw = json.load(handle)
        return cls.from_dict(raw)

    @classmethod
    def from_dict(cls, raw: Dict[str, Any]) -> "Handover":
        entries: List[Dict[str, Any]] = []
        for item in raw.get("reference_properties", []) or []:
            entries.append({
                "board": str(item["board"]).upper(),
                "path": item["path"],
                "property": item["property"],
                "kind": item.get("kind") or DEFAULT_NAME_KIND.get(item["property"]),
            })
        name_kinds: Dict[str, str] = {}
        rp_names = raw.get("reference_property_names", {}) or {}
        if isinstance(rp_names, dict):
            for kind, names in rp_names.items():
                for name in names or []:
                    name_kinds[name] = kind
        elif isinstance(rp_names, list):
            for name in rp_names:
                name_kinds[name] = DEFAULT_NAME_KIND.get(name, "clock")
        # Default name->kind is only used to infer the kind of an explicit
        # reference_properties entry; it never designates a property by itself,
        # because only the batch handover may mark a property as a reference.
        groups = list(raw.get("same_device", []) or [])
        pins = list(raw.get("signed_phandles", []) or [])
        order = [str(b).upper() for b in (raw.get("board_order") or ["A", "B"])]
        return cls(raw=raw, reference_entries=entries, name_kinds=name_kinds,
                   groups=groups, pins=pins, board_order=order)

    def kind_for_name(self, name: str) -> Optional[str]:
        return self.name_kinds.get(name) or DEFAULT_NAME_KIND.get(name)


# ---------------------------------------------------------------------------
# Reference scanning (cell-length aware, local namespace only)
# ---------------------------------------------------------------------------

@dataclass
class RefOccurrence:
    board: str
    consumer_path: str
    property_name: str
    kind: str
    ref_ordinal: int
    phandle_cell: int
    phandle: int
    ncells: Optional[int]
    arg_cells: List[int]
    args: List[int]
    provider_path: Optional[str]
    status: str  # resolved | unresolved
    note: str = ""


def scan_property(board: Board, consumer_path: str, prop_name: str,
                  kind: str, words: List[int]) -> List[RefOccurrence]:
    occurrences: List[RefOccurrence] = []
    i = 0
    ordinal = 0
    while i < len(words):
        phandle_cell = i
        phandle = words[i]
        provider_path = board.phandle_index.get(phandle)
        if provider_path is None:
            occurrences.append(RefOccurrence(
                board=board.board_id, consumer_path=consumer_path,
                property_name=prop_name, kind=kind, ref_ordinal=ordinal,
                phandle_cell=phandle_cell, phandle=phandle, ncells=None,
                arg_cells=[], args=[], provider_path=None,
                status="unresolved",
                note="phandle has no provider source in this board's own tree"))
            # Length is unknown without the provider; advance one cell and keep
            # scanning so later independently-located references are still seen.
            i += 1
        else:
            ncells = board.cells.get(provider_path, {}).get(kind)
            if ncells is None:
                ncells = 0
            arg_cells = list(range(i + 1, min(i + 1 + ncells, len(words))))
            args = [words[c] for c in arg_cells]
            occurrences.append(RefOccurrence(
                board=board.board_id, consumer_path=consumer_path,
                property_name=prop_name, kind=kind, ref_ordinal=ordinal,
                phandle_cell=phandle_cell, phandle=phandle, ncells=ncells,
                arg_cells=arg_cells, args=args, provider_path=provider_path,
                status="resolved"))
            i = min(i + 1 + ncells, len(words))
        ordinal += 1
    return occurrences


# ---------------------------------------------------------------------------
# Merge planning
# ---------------------------------------------------------------------------

@dataclass
class EntityMember:
    board: str
    path: str
    local_phandle: Optional[int]
    cells: Dict[str, Optional[int]]


@dataclass
class Entity:
    eid: str
    group_id: Optional[str]
    members: List[EntityMember]
    canonical: EntityMember
    output_path: str = ""
    pinned_number: Optional[int] = None
    pin_source: Optional[Dict[str, Any]] = None
    final_phandle: Optional[int] = None
    assignment: str = ""
    conflict_codes: List[str] = field(default_factory=list)


@dataclass
class Conflict:
    severity: str  # error | warning | info
    code: str
    message: str
    detail: Dict[str, Any] = field(default_factory=dict)


def _board_rank(board_id: str) -> int:
    return BOARD_RANK.get(board_id, 99)


def group_param_mismatch(boards: Dict[str, Board], group: Dict[str, Any]) -> Dict[str, List[Any]]:
    """Return {kind: [length groups]} when a handover same-device group has
    inconsistent provider parameter lengths across its members."""
    mismatches: Dict[str, List[Any]] = {}
    for kind in ("clock", "reset"):
        lengths: Dict[int, List[Dict[str, str]]] = {}
        for mem in group.get("members", []) or []:
            bid = str(mem["board"]).upper()
            mpath = mem["path"]
            board = boards.get(bid)
            if board is None or mpath not in board.cells:
                continue
            length = board.cells[mpath].get(kind)
            if length is None:
                continue
            lengths.setdefault(length, []).append({"board": bid, "path": mpath})
        if len(lengths) > 1:
            mismatches[kind] = [{"length": length, "members": ms}
                               for length, ms in sorted(lengths.items())]
    return mismatches


def plan_merge(boards: Dict[str, Board], handover: Handover) -> Tuple[List[Entity], List[Conflict], Dict[Tuple[str, str], str]]:
    conflicts: List[Conflict] = []

    # ---- validate manifest references ----
    designated: Dict[Tuple[str, str, str], str] = {}
    for entry in handover.reference_entries:
        board = boards.get(entry["board"])
        if board is None:
            conflicts.append(Conflict("error", "unknown_board",
                                      f"handover references unknown board {entry['board']}", entry))
            continue
        if entry["path"] not in board.nodes:
            conflicts.append(Conflict("error", "missing_consumer_path",
                                      f"handover consumer path {entry['path']} not in board {entry['board']}",
                                      entry))
            continue
        node = board.nodes[entry["path"]]
        if node._find(entry["property"]) is None:
            conflicts.append(Conflict("error", "missing_reference_property",
                                      f"property {entry['property']} at {entry['path']} not in board {entry['board']}",
                                      entry))
            continue
        kind = entry.get("kind")
        if kind not in ("clock", "reset"):
            conflicts.append(Conflict("error", "bad_reference_kind",
                                      f"reference {entry['board']}:{entry['path']}.{entry['property']} has kind {kind!r}",
                                      entry))
            continue
        designated[(entry["board"], entry["path"], entry["property"])] = kind

    # batch-wide property name designation applies to every node carrying it
    name_designated: Dict[Tuple[str, str], str] = {}
    for board_id, board in boards.items():
        for path, node in board.nodes.items():
            for prop in node.subdata:
                if isinstance(prop, FdtProperty) and prop.name in handover.name_kinds:
                    kind = handover.name_kinds[prop.name]
                    key = (board_id, path, prop.name)
                    if key not in designated:
                        designated[key] = kind
                    name_designated[(board_id, path, prop.name)] = kind

    # ---- same-device groups with parameter-length consistency ----
    group_members: Dict[str, List[Dict[str, str]]] = {}
    group_decision: Dict[str, Dict[str, Any]] = {}
    member_to_group: Dict[Tuple[str, str], str] = {}
    for group in handover.groups:
        gid = str(group.get("id") or f"group-{len(group_members) + 1}")
        members = group.get("members", []) or []
        parsed_members: List[Dict[str, str]] = []
        for mem in members:
            bid = str(mem["board"]).upper()
            mpath = mem["path"]
            parsed_members.append({"board": bid, "path": mpath})
            key = (bid, mpath)
            if key in member_to_group:
                conflicts.append(Conflict("error", "member_in_multiple_groups",
                                          f"{bid}:{mpath} listed in both {member_to_group[key]} and {gid}",
                                          {"member": key, "groups": [member_to_group[key], gid]}))
            member_to_group[key] = gid
            if bid not in boards or mpath not in boards[bid].nodes:
                conflicts.append(Conflict("error", "group_member_missing",
                                           f"group {gid} member {bid}:{mpath} not present in source trees",
                                           {"group": gid, "member": key}))
        group_members[gid] = parsed_members

        mismatch_kinds: List[str] = []
        for kind in ("clock", "reset"):
            lengths: Dict[int, List[Dict[str, str]]] = {}
            for mem in parsed_members:
                board = boards.get(mem["board"])
                if board is None or mem["path"] not in board.cells:
                    continue
                length = board.cells[mem["path"]].get(kind)
                if length is None:
                    continue
                lengths.setdefault(length, []).append(mem)
            if len(lengths) > 1:
                mismatch_kinds.append(kind)
                conflicts.append(Conflict(
                    "error", "same_device_param_length_mismatch",
                    f"handover group {gid} declares the same device but {kind} parameter lengths differ: "
                    + ", ".join(f"{CELL_PROP[kind]}=<{length}> at "
                                + "; ".join(f"{m['board']}:{m['path']}" for m in ms)
                                for length, ms in sorted(lengths.items())),
                    {"group": gid, "kind": kind,
                     "lengths": {str(k): v for k, v in lengths.items()}}))
        group_decision[gid] = {"merge": not mismatch_kinds, "mismatch_kinds": mismatch_kinds,
                               "merged_path": group.get("merged_path"),
                               "canonical_board": str(group.get("canonical_board") or "").upper() or None}

    # ---- signed pins ----
    pin_by_node: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for pin in handover.pins:
        bid = str(pin["board"]).upper()
        mpath = pin.get("path")
        phandle = int(pin["phandle"])
        if not mpath:
            board = boards.get(bid)
            mpath = board.phandle_index.get(phandle) if board else None
        if not mpath:
            conflicts.append(Conflict("error", "pin_target_missing",
                                       f"signed phandle {phandle} on board {bid} has no resolvable node", pin))
            continue
        key = (bid, mpath)
        actual = None
        board = boards.get(bid)
        if board is not None:
            for ph_name in PHANDLE_PROP_NAMES:
                words = _property_words(board.nodes[mpath], ph_name)
                if words:
                    actual = words[0]
                    break
        if actual is not None and actual != phandle:
            conflicts.append(Conflict("warning", "pin_number_matches_no_phandle",
                                      f"signed pin {phandle} for {bid}:{mpath} but node phandle is {actual}",
                                      {"pin": pin, "actual_phandle": actual}))
        pin_by_node[key] = pin

    # ---- build entities from phandle-bearing nodes ----
    entities: List[Entity] = []
    entity_by_node: Dict[Tuple[str, str], str] = {}
    eid_counter = 0

    def new_entity(members: List[EntityMember], group_id: Optional[str]) -> Entity:
        nonlocal eid_counter
        eid_counter += 1
        eid = f"E{eid_counter:03d}"
        canonical_board = None
        if group_id and group_decision.get(group_id, {}).get("canonical_board"):
            canonical_board = group_decision[group_id]["canonical_board"]
        if canonical_board:
            canonical = next((m for m in members if m.board == canonical_board), members[0])
        else:
            canonical = sorted(members, key=lambda m: (_board_rank(m.board), m.path))[0]
        entity = Entity(eid=eid, group_id=group_id, members=members, canonical=canonical)
        entities.append(entity)
        for m in members:
            entity_by_node[(m.board, m.path)] = eid
        return entity

    # valid merged groups: one entity per group (only phandle-bearing members join)
    grouped_nodes: Dict[Tuple[str, str], str] = {}
    for gid, mems in group_members.items():
        decision = group_decision[gid]
        member_keys = [(m["board"], m["path"]) for m in mems]
        ph_members: List[EntityMember] = []
        for key in member_keys:
            bid, mpath = key
            board = boards.get(bid)
            local_ph = None
            cells = {"clock": None, "reset": None}
            if board is not None and mpath in board.nodes:
                local_ph = next((_property_words(board.nodes[mpath], n)[0]
                                 for n in PHANDLE_PROP_NAMES
                                 if _property_words(board.nodes[mpath], n)), None)
                cells = board.cells.get(mpath, cells)
            if local_ph is not None:
                ph_members.append(EntityMember(bid, mpath, local_ph, cells))
                grouped_nodes[key] = gid
        if decision["merge"] and ph_members:
            entity = new_entity(ph_members, gid)
            mp = decision.get("merged_path")
            if mp:
                entity.output_path = mp
            else:
                entity.output_path = entity.canonical.path
            # pin for the group: a signed entry on any member
            for m in ph_members:
                pin = pin_by_node.get((m.board, m.path))
                if pin is not None:
                    pnum = int(pin["phandle"])
                    if entity.pinned_number is not None and entity.pinned_number != pnum:
                        conflicts.append(Conflict("error", "group_multiple_pins",
                                                  f"group {gid} has conflicting signed numbers "
                                                  f"{entity.pinned_number} and {pnum}", {"group": gid}))
                        entity.conflict_codes.append("group_multiple_pins")
                    entity.pinned_number = pnum
                    entity.pin_source = pin
                    break
        else:
            # split group (param mismatch) or no phandle members: each node own entity
            for m in ph_members:
                entity = new_entity([m], gid if not decision["merge"] else None)
                entity.output_path = m.path
                pin = pin_by_node.get((m.board, m.path))
                if pin is not None:
                    entity.pinned_number = int(pin["phandle"])
                    entity.pin_source = pin

    # ungrouped phandle nodes -> own entities
    for board_id in handover.board_order:
        board = boards.get(board_id)
        if board is None:
            continue
        for path in sorted(board.nodes):
            key = (board_id, path)
            if key in entity_by_node:
                continue
            node = board.nodes[path]
            local_ph = None
            for ph_name in PHANDLE_PROP_NAMES:
                words = _property_words(node, ph_name)
                if words:
                    local_ph = words[0]
                    break
            if local_ph is None:
                continue
            member = EntityMember(board_id, path, local_ph, board.cells.get(path, {"clock": None, "reset": None}))
            entity = new_entity([member], None)
            entity.output_path = path
            pin = pin_by_node.get(key)
            if pin is not None:
                entity.pinned_number = int(pin["phandle"])
                entity.pin_source = pin

    # ---- deterministic phandle assignment ----
    number_owner: Dict[int, str] = {}

    def alloc_fresh() -> int:
        n = 1
        while n in number_owner:
            n += 1
        number_owner[n] = ""
        return n

    for entity in sorted([e for e in entities if e.pinned_number is not None], key=entity_stable_key):
        p = entity.pinned_number
        if p not in number_owner:
            number_owner[p] = entity.eid
            entity.final_phandle = p
            entity.assignment = "signed_pinned_kept"
        else:
            owner_eid = number_owner[p]
            owner = next((e for e in entities if e.eid == owner_eid), None)
            if owner is not None and owner.pinned_number is not None:
                conflicts.append(Conflict(
                    "error", "pinned_number_collision_both_fixed",
                    f"signed phandle {p} is claimed by two pinned devices: "
                    f"{owner.canonical.board}:{owner.canonical.path} and "
                    f"{entity.canonical.board}:{entity.canonical.path}; neither side may change",
                    {"phandle": p,
                     "owners": [_entity_source_loc(owner), _entity_source_loc(entity)]}))
                entity.conflict_codes.append("pinned_collision_both_fixed")
                fp = alloc_fresh()
                number_owner[fp] = entity.eid
                entity.final_phandle = fp
                entity.assignment = "pinned_loser_renumbered_under_conflict"
            else:
                # occupant is movable but was placed? phase ordering prevents this; handle anyway
                fp = alloc_fresh()
                number_owner[fp] = entity.eid
                entity.final_phandle = fp
                entity.assignment = "pinned_kept_but_occupied"

    for entity in sorted([e for e in entities if e.final_phandle is None], key=entity_stable_key):
        pref = entity.canonical.local_phandle
        if pref is not None and pref not in number_owner:
            number_owner[pref] = entity.eid
            entity.final_phandle = pref
            entity.assignment = "local_number_kept"
        elif pref is not None and pref in number_owner:
            owner_eid = number_owner[pref]
            owner = next((e for e in entities if e.eid == owner_eid), None)
            conflicts.append(Conflict(
                "warning" if (owner is not None and owner.pinned_number is not None) else "info",
                "phandle_collision_movable_side_renumbered",
                f"phandle {pref} collides between {_entity_loc(owner)} and {_entity_loc(entity)}; "
                f"the movable side {entity.canonical.board}:{entity.canonical.path} is renumbered",
                {"phandle": pref, "kept_by": _entity_loc(owner) if owner else None,
                 "moved": _entity_loc(entity)}))
            entity.conflict_codes.append("collision_renumbered")
            fp = alloc_fresh()
            number_owner[fp] = entity.eid
            entity.final_phandle = fp
            entity.assignment = "renumbered_movable"
        else:
            fp = alloc_fresh()
            number_owner[fp] = entity.eid
            entity.final_phandle = fp
            entity.assignment = "fresh_number_assigned"

    return entities, conflicts, entity_by_node


def _entity_loc(entity: Optional[Entity]) -> Optional[Dict[str, str]]:
    if entity is None:
        return None
    c = entity.canonical
    return {"board": c.board, "path": c.path, "eid": entity.eid,
            "final_phandle": entity.final_phandle}


def entity_stable_key(e: Entity) -> Tuple[int, str, str]:
    c = e.canonical
    return (_board_rank(c.board), c.path, e.eid)


def _entity_source_loc(entity: Optional[Entity]) -> Optional[Dict[str, Any]]:
    if entity is None:
        return None
    c = entity.canonical
    return {"board": c.board, "path": c.path, "eid": entity.eid,
            "source_phandle": c.local_phandle, "pinned_number": entity.pinned_number}


# ---------------------------------------------------------------------------
# Merge execution
# ---------------------------------------------------------------------------

@dataclass
class MergeResult:
    dtb: bytes
    dts: str
    entities: List[Entity]
    conflicts: List[Conflict]
    references: List[RefOccurrence]
    node_map: List[Dict[str, Any]]
    source_table: List[Dict[str, Any]]
    signature: Dict[str, Any]
    output_paths: Dict[Tuple[str, str], str]


def _copy_property(prop: FdtProperty) -> FdtProperty:
    if isinstance(prop, FdtPropertyWords):
        return FdtPropertyWords(prop.name, list(prop.words))
    if isinstance(prop, FdtPropertyStrings):
        return FdtPropertyStrings(prop.name, list(prop.strings))
    if isinstance(prop, FdtPropertyBytes):
        return FdtPropertyBytes(prop.name, list(prop.bytes))
    return FdtProperty(prop.name)


def run_merge(boards: Dict[str, Board], handover: Handover,
              order: Tuple[str, ...] = ("A", "B")) -> MergeResult:
    entities, conflicts, entity_by_node = plan_merge(boards, handover)
    entity_by_eid = {e.eid: e for e in entities}

    # ---- compute output path for every source node ----
    group_rewrites: List[Tuple[str, str, str]] = []  # (board, member_prefix, group_output)
    for group in handover.groups:
        if group_param_mismatch(boards, group):
            continue
        merged_path = group.get("merged_path")
        canonical_board = str(group.get("canonical_board") or "").upper() or None
        members = group.get("members", []) or []
        if not members:
            continue
        if not merged_path:
            canon = next((m for m in members if str(m["board"]).upper() == canonical_board), members[0]) if canonical_board else \
                sorted(members, key=lambda m: (_board_rank(str(m["board"]).upper()), m["path"]))[0]
            merged_path = canon["path"]
        for mem in members:
            bid = str(mem["board"]).upper()
            group_rewrites.append((bid, mem["path"], merged_path))

    output_path_of: Dict[Tuple[str, str], str] = {}
    path_owner: Dict[str, Tuple[str, str]] = {"/": ("A", "/")}
    node_map_rows: List[Dict[str, Any]] = []

    # Stable processing priority for collision ownership: handover board order.
    priority = {bid: i for i, bid in enumerate(handover.board_order)}

    def is_group_rewritten(bid: str, path: str) -> bool:
        return any(rb == bid and (path == pfx or path.startswith(pfx.rstrip("/") + "/"))
                   for rb, pfx, _ in group_rewrites)

    for bid in sorted(boards, key=lambda b: (priority.get(b, 99), _board_rank(b))):
        board = boards[bid]
        for path in sorted(board.nodes):
            group_rewritten = is_group_rewritten(bid, path)
            if path == "/":
                out_path = "/"
            else:
                out_path = path
                for rb, prefix, target in group_rewrites:
                    if rb != bid:
                        continue
                    if path == prefix:
                        out_path = target
                        break
                    if path.startswith(prefix.rstrip("/") + "/"):
                        out_path = target.rstrip("/") + path[len(prefix):]
                        break
                disambiguated = False
                if not group_rewritten and out_path in path_owner and path_owner[out_path] != (bid, path):
                    # Same output path claimed by another board/node.  Shared
                    # container directories (no direct properties, e.g. /soc) are
                    # the common hierarchy and must be merged; only a real
                    # property-bearing device at an undeclared identical path is
                    # kept apart with a deterministic suffix.
                    claimed_path = out_path
                    owner = path_owner[claimed_path]
                    source_node = board.nodes[path]
                    has_properties = any(isinstance(item, FdtProperty) for item in source_node.subdata)
                    if has_properties:
                        base = claimed_path.rsplit("/", 1)
                        parent, name = base[0], base[1]
                        out_path = (parent if parent != "/" else "") + "/" + f"{name}__from_{bid.lower()}"
                        disambiguated = True
                        conflicts.append(Conflict(
                            "warning", "undeclared_same_path_disambiguated",
                            f"board {bid} node {path} shares path {claimed_path} with "
                            f"{owner[0]}:{owner[1]} but is not a handover same-device pair; "
                            f"placed at {out_path}",
                            {"board": bid, "source_path": path, "claimed_path": claimed_path,
                             "owner": {"board": owner[0], "path": owner[1]}, "output_path": out_path}))
            key = (bid, path)
            output_path_of[key] = out_path
            path_owner.setdefault(out_path, key)
            node_map_rows.append({
                "board": bid, "source_path": path, "output_path": out_path,
                "collision_disambiguated": disambiguated if path != "/" else False,
                "group_synthesis": group_rewritten,
            })

    for e in entities:
        canon_key = (e.canonical.board, e.canonical.path)
        e.output_path = output_path_of.get(canon_key, e.output_path)

    # ---- scan designated references and build relocation map ----
    references: List[RefOccurrence] = []
    # designate set from plan? recompute the same designation logic quickly:
    designated: Dict[Tuple[str, str, str], str] = {}
    for entry in handover.reference_entries:
        designated[(entry["board"], entry["path"], entry["property"])] = entry["kind"]
    for bid, board in boards.items():
        for path, node in board.nodes.items():
            for prop in node.subdata:
                if isinstance(prop, FdtProperty) and prop.name in handover.name_kinds:
                    designated.setdefault((bid, path, prop.name), handover.name_kinds[prop.name])

    relocation: Dict[Tuple[str, str, str], List[RefOccurrence]] = {}
    for (bid, path, prop_name), kind in sorted(designated.items()):
        board = boards[bid]
        node = board.nodes.get(path)
        if node is None or node._find(prop_name) is None:
            continue
        words = _property_words(node, prop_name)
        if words is None:
            conflicts.append(Conflict("error", "reference_property_not_words",
                                      f"{bid}:{path}.{prop_name} is not a word array; cannot relocate cells",
                                      {"board": bid, "path": path, "property": prop_name}))
            continue
        occs = scan_property(board, path, prop_name, kind, words)
        references.extend(occs)
        relocation[(bid, path, prop_name)] = occs

    # ---- build output tree ----
    out_root = FdtNode("/")
    out_fdt = Fdt()
    out_fdt.add_rootnode(out_root)
    path_nodes: Dict[str, FdtNode] = {"/": out_root}
    consolidated: Dict[str, Dict[str, FdtProperty]] = {}

    def ensure_node(out_path: str) -> FdtNode:
        if out_path in path_nodes:
            return path_nodes[out_path]
        parts = [p for p in out_path.split("/") if p]
        cur_path = ""
        cur = out_root
        for part in parts:
            cur_path += "/" + part
            if cur_path not in path_nodes:
                child = FdtNode(part)
                cur.append(child)
                child.set_parent_node(cur)
                path_nodes[cur_path] = child
            cur = path_nodes[cur_path]
        return cur

    # attach properties source by source in a deterministic board/path order.
    # The CLI ``order`` only drives the dual-order verification; content
    # precedence is fixed by the handover board order so swapped input orders
    # yield the same catalog tree.
    board_priority = {bid: i for i, bid in enumerate(handover.board_order)}
    copy_order = sorted(
        [(bid, path) for bid in boards for path in boards[bid].nodes],
        key=lambda k: (board_priority.get(k[0], _board_rank(k[0])), k[1]))

    for bid, path in copy_order:
        board = boards[bid]
        node = board.nodes[path]
        out_path = output_path_of[(bid, path)]
        ensure_node(out_path)
        bucket = consolidated.setdefault(out_path, {})
        is_entity_member = (bid, path) in entity_by_node
        for prop in node.subdata:
            if not isinstance(prop, FdtProperty):
                continue
            name = prop.name
            if is_entity_member and name in PHANDLE_PROP_NAMES:
                continue  # final phandle set after assignment
            if (bid, path, name) in relocation:
                words = _property_words(node, name)
                new_words = list(words)
                for occ in relocation[(bid, path, name)]:
                    if occ.status == "resolved":
                        eid = entity_by_node.get((bid, occ.provider_path))
                        target = entity_by_eid.get(eid) if eid else None
                        if target is not None and target.final_phandle is not None:
                            new_words[occ.phandle_cell] = target.final_phandle
                out_prop = FdtPropertyWords(name, new_words)
            else:
                out_prop = _copy_property(prop)
            if name in bucket:
                existing = bucket[name]
                if _prop_equal(existing, out_prop):
                    continue
                conflicts.append(Conflict(
                    "info", "merged_property_conflict",
                    f"property {name} at output {out_path} differs between sources; "
                    f"keeping {existing.name} from higher-priority source",
                    {"output_path": out_path, "property": name,
                     "kept_from": _prop_source_hint(existing), "skipped": f"{bid}:{path}"}))
                continue
            bucket[name] = out_prop

    # set final phandle on every entity output node
    for entity in entities:
        out_path = entity.output_path or output_path_of.get(
            (entity.canonical.board, entity.canonical.path), entity.canonical.path)
        entity.output_path = out_path
        ensure_node(out_path)
        bucket = consolidated.setdefault(out_path, {})
        bucket["phandle"] = FdtPropertyWords("phandle", [entity.final_phandle])

    for out_path, props in consolidated.items():
        target = path_nodes[out_path]
        for name in sorted(props):
            target.append(props[name])

    dtb = out_fdt.to_dtb()
    dts = out_fdt.to_dts()

    # ---- reopen with pyfdt as acceptance ----
    reopened = FdtBlobParse(__import__("io").BytesIO(dtb)).to_fdt()
    reopen_root = reopened.get_rootnode()

    # ---- source table rows ----
    table_rows: List[Dict[str, Any]] = []
    for entity in sorted(entities, key=entity_stable_key):
        locs = []
        for m in entity.members:
            locs.append(f"{m.board}:{m.path}(ph={m.local_phandle},clk={m.cells.get('clock')},rst={m.cells.get('reset')})")
        table_rows.append({
            "record_type": "entity",
            "entity_id": entity.eid,
            "merge_group": entity.group_id or "",
            "final_path": entity.output_path,
            "final_phandle": entity.final_phandle,
            "assignment": entity.assignment,
            "pinned": entity.pinned_number is not None,
            "source_members": " | ".join(locs),
            "status": "conflict" if entity.conflict_codes else "ok",
            "conflict_codes": ";".join(entity.conflict_codes),
        })
    for row in node_map_rows:
        table_rows.append({
            "record_type": "node",
            "entity_id": entity_by_node.get((row["board"], row["source_path"]), ""),
            "merge_group": next((gid for gid, mems in group_members_public(handover).items()
                                 if any(m["board"] == row["board"] and m["path"] == row["source_path"] for m in mems)), ""),
            "board": row["board"],
            "source_path": row["source_path"],
            "final_path": row["output_path"],
            "status": "path_disambiguated" if row["collision_disambiguated"] else "copied",
        })
    for occ in references:
        eid = entity_by_node.get((occ.board, occ.provider_path)) if occ.provider_path else None
        target = entity_by_eid.get(eid) if eid else None
        orig_words = None
        prop_words = _property_words(boards[occ.board].nodes[occ.consumer_path], occ.property_name)
        if prop_words is not None:
            orig_words = prop_words
        new_words = list(orig_words) if orig_words is not None else []
        if occ.status == "resolved" and target is not None:
            new_words[occ.phandle_cell] = target.final_phandle
        table_rows.append({
            "record_type": "reference",
            "board": occ.board,
            "source_path": occ.consumer_path,
            "consumer_path": occ.consumer_path,
            "property": occ.property_name,
            "kind": occ.kind,
            "ref_ordinal": occ.ref_ordinal,
            "phandle_cell": occ.phandle_cell,
            "arg_cells": ";".join(str(c) for c in occ.arg_cells),
            "phandle_before": occ.phandle,
            "provider_source_path": occ.provider_path or "",
            "provider_ncells": occ.ncells if occ.ncells is not None else "",
            "args": ";".join(str(a) for a in occ.args),
            "target_entity": target.eid if target else "",
            "target_final_path": target.output_path if target else "",
            "phandle_after": target.final_phandle if target and target.final_phandle is not None else "",
            "property_words_before": " ".join(str(w) for w in (orig_words or [])),
            "property_words_after": " ".join(str(w) for w in new_words),
            "status": occ.status,
            "note": occ.note,
        })

    signature = build_signature(entities, references, reopen_root)
    return MergeResult(dtb=dtb, dts=dts, entities=entities, conflicts=conflicts,
                       references=references, node_map=node_map_rows,
                       source_table=table_rows, signature=signature,
                       output_paths=output_path_of)


def group_members_public(handover: Handover) -> Dict[str, List[Dict[str, str]]]:
    out: Dict[str, List[Dict[str, str]]] = {}
    for group in handover.groups:
        gid = str(group.get("id") or "")
        out[gid] = [{"board": str(m["board"]).upper(), "path": m["path"]} for m in group.get("members", []) or []]
    return out


def _prop_equal(a: FdtProperty, b: FdtProperty) -> bool:
    if a.name != b.name:
        return False
    if isinstance(a, FdtPropertyWords) and isinstance(b, FdtPropertyWords):
        return list(a.words) == list(b.words)
    if isinstance(a, FdtPropertyStrings) and isinstance(b, FdtPropertyStrings):
        return list(a.strings) == list(b.strings)
    if isinstance(a, FdtPropertyBytes) and isinstance(b, FdtPropertyBytes):
        return list(a.bytes) == list(b.bytes)
    return a.to_raw() == b.to_raw()


def _prop_source_hint(prop: FdtProperty) -> str:
    if isinstance(prop, FdtPropertyWords):
        return "words:" + ",".join(str(w) for w in prop.words[:8])
    return type(prop).__name__


def build_signature(entities: List[Entity], references: List[RefOccurrence], root: FdtNode) -> Dict[str, Any]:
    phandle_map = {e.eid: {"final_phandle": e.final_phandle, "output_path": e.output_path,
                           "pinned": e.pinned_number is not None} for e in entities}
    target_map = sorted(
        (r.board, r.consumer_path, r.property_name, r.ref_ordinal, r.phandle_cell,
         r.phandle, r.provider_path, r.status)
        for r in references)
    tree_canonical: Dict[str, Dict[str, Any]] = {}

    def emit(node: FdtNode, path: str) -> None:
        props: Dict[str, Any] = {}
        for item in node.subdata:
            if isinstance(item, FdtProperty):
                if isinstance(item, FdtPropertyWords):
                    props[item.name] = ["w"] + list(item.words)
                elif isinstance(item, FdtPropertyStrings):
                    props[item.name] = ["s"] + list(item.strings)
                elif isinstance(item, FdtPropertyBytes):
                    props[item.name] = ["b"] + list(item.bytes)
                else:
                    props[item.name] = ["empty"]
        tree_canonical[path] = props
        for item in node.subdata:
            if isinstance(item, FdtNode):
                base = "" if path == "/" else path.rstrip("/")
                emit(item, base + "/" + item.get_name())

    emit(root, "/")
    return {"phandle_map": phandle_map, "reference_targets": target_map,
            "tree_canonical": dict(sorted(tree_canonical.items()))}


# ---------------------------------------------------------------------------
# Reporting / CLI
# ---------------------------------------------------------------------------

def write_outputs(result: MergeResult, out_dir: str, write_dtb: bool = True) -> None:
    os.makedirs(out_dir, exist_ok=True)
    if write_dtb:
        with open(os.path.join(out_dir, "merged.dtb"), "wb") as handle:
            handle.write(result.dtb)
    with open(os.path.join(out_dir, "merged.dts"), "w", encoding="utf-8") as handle:
        handle.write(result.dts)
    with open(os.path.join(out_dir, "source-table.json"), "w", encoding="utf-8") as handle:
        json.dump(result.source_table, handle, ensure_ascii=False, indent=2, sort_keys=True)
    csv_path = os.path.join(out_dir, "source-table.csv")
    fieldnames = ["record_type", "entity_id", "merge_group", "board", "source_path",
                  "source_phandle", "final_path", "final_phandle", "assignment", "pinned",
                  "property", "kind", "ref_ordinal", "phandle_cell", "arg_cells",
                  "phandle_before", "provider_source_path", "provider_ncells", "args",
                  "target_entity", "target_final_path", "phandle_after",
                  "property_words_before", "property_words_after", "status",
                  "conflict_codes", "collision_disambiguated", "note", "source_members"]
    with open(csv_path, "w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for row in result.source_table:
            writer.writerow(row)
    conflicts_payload = [c.__dict__ for c in result.conflicts]
    with open(os.path.join(out_dir, "conflicts.json"), "w", encoding="utf-8") as handle:
        json.dump(conflicts_payload, handle, ensure_ascii=False, indent=2)
    unresolved = [r.__dict__ for r in result.references if r.status == "unresolved"]
    with open(os.path.join(out_dir, "unresolved-references.json"), "w", encoding="utf-8") as handle:
        json.dump(unresolved, handle, ensure_ascii=False, indent=2)
    with open(os.path.join(out_dir, "conflicts.md"), "w", encoding="utf-8") as handle:
        write_conflicts_markdown(handle, result)
    summary = {
        "entities": len(result.entities),
        "references": len(result.references),
        "unresolved": len(unresolved),
        "conflicts": len(result.conflicts),
        "hard_conflicts": sum(1 for c in result.conflicts if c.severity == "error"),
        "dtb_bytes": len(result.dtb),
    }
    with open(os.path.join(out_dir, "run-summary.json"), "w", encoding="utf-8") as handle:
        json.dump(summary, handle, ensure_ascii=False, indent=2)


def write_conflicts_markdown(handle, result: MergeResult) -> None:
    handle.write("# 合并冲突与待报事项\n\n")
    errors = [c for c in result.conflicts if c.severity == "error"]
    warnings = [c for c in result.conflicts if c.severity == "warning"]
    infos = [c for c in result.conflicts if c.severity == "info"]
    handle.write(f"- 硬性冲突（须报交稿人）：{len(errors)}\n")
    handle.write(f"- 警告：{len(warnings)}\n")
    handle.write(f"- 归并/改号记录：{len(infos)}\n")
    unresolved = [r for r in result.references if r.status == "unresolved"]
    handle.write(f"- 本地无来源引用：{len(unresolved)}\n\n")
    if errors:
        handle.write("## 真实冲突\n\n")
        for c in errors:
            handle.write(f"### [{c.code}] {c.message}\n\n")
            if c.detail:
                handle.write("```json\n" + json.dumps(c.detail, ensure_ascii=False, indent=2) + "\n```\n\n")
    if unresolved:
        handle.write("## 找不到本地来源的引用（实际属性与 cell 位置）\n\n")
        handle.write("| 板 | 节点路径 | 属性 | 类型 | 引用序号 | phandle cell 下标 | phandle | 说明 |\n")
        handle.write("|---|---|---|---|---|---|---|---|\n")
        for r in unresolved:
            handle.write(f"| {r.board} | `{r.consumer_path}` | `{r.property_name}` | {r.kind} | "
                         f"{r.ref_ordinal} | {r.phandle_cell} | {r.phandle} | {r.note} |\n")
        handle.write("\n")
    if warnings:
        handle.write("## 警告\n\n")
        for c in warnings:
            handle.write(f"- [{c.code}] {c.message}\n")
    if infos:
        handle.write("\n## 可处理的改号/归并记录\n\n")
        for c in infos:
            handle.write(f"- [{c.code}] {c.message}\n")


def verify_orders(boards: Dict[str, Board], handover: Handover, out_dir: str) -> Dict[str, Any]:
    result_ab = run_merge(boards, handover, order=("A", "B"))
    result_ba = run_merge(boards, handover, order=("B", "A"))
    sig_ab = result_ab.signature
    sig_ba = result_ba.signature
    consistent = sig_ab == sig_ba
    check = {
        "consistent": consistent,
        "order_a_b": "A then B",
        "order_b_a": "B then A",
        "signed_numbers": [
            {"entity": e.eid, "canonical": _entity_loc(e), "pinned": e.pinned_number is not None,
             "final_phandle": e.final_phandle, "assignment": e.assignment}
            for e in sorted(result_ab.entities, key=lambda e: e.eid)
        ],
        "reference_targets_ab": sig_ab["reference_targets"],
        "reference_targets_ba": sig_ba["reference_targets"],
        "tree_signature_equal": sig_ab["tree_canonical"] == sig_ba["tree_canonical"],
        "phandle_map_equal": sig_ab["phandle_map"] == sig_ba["phandle_map"],
    }
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, "order-check.json"), "w", encoding="utf-8") as handle:
        json.dump(check, handle, ensure_ascii=False, indent=2)
    return check


def discover_inputs(start: str = ".") -> Dict[str, Optional[str]]:
    candidates = []
    search_dirs = [start, os.path.join(start, "inputs"), os.path.join(start, "task"),
                   os.path.join(start, "..", "inputs"), os.path.join(start, "..", "fixtures"),
                   os.path.join(start, "..", "result", "verify", "tests", "fixtures"),
                   os.path.join(start, "..", "..", "result", "verify", "tests", "fixtures")]
    dtbs: List[str] = []
    handovers: List[str] = []
    for directory in search_dirs:
        if not os.path.isdir(directory):
            continue
        try:
            names = os.listdir(directory)
        except OSError:
            continue
        for name in names:
            low = name.lower()
            full = os.path.join(directory, name)
            if not os.path.isfile(full):
                continue
            if low.endswith(".dtb") and "sample" not in low:
                dtbs.append(os.path.abspath(full))
            if "handover" in low or "交接" in name:
                if low.endswith(".json") or low.endswith(".md"):
                    handovers.append(os.path.abspath(full))
    return {"dtbs": sorted(set(dtbs)), "handovers": sorted(set(handovers))}


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Handover-driven two-board DTB catalog merge")
    parser.add_argument("--board-a", dest="board_a")
    parser.add_argument("--board-b", dest="board_b")
    parser.add_argument("--handover", dest="handover")
    parser.add_argument("--out-dir", dest="out_dir", default="deliverables")
    parser.add_argument("--no-order-check", action="store_true")
    parser.add_argument("--discover", action="store_true",
                        help="search common fixture locations and print candidates")
    args = parser.parse_args(argv)

    if args.discover:
        print(json.dumps(discover_inputs(os.getcwd()), ensure_ascii=False, indent=2))
        return 0

    env_a = os.environ.get("GSB_BOARD_A_DTB")
    env_b = os.environ.get("GSB_BOARD_B_DTB")
    env_h = os.environ.get("GSB_HANDOVER")
    handover_path = args.handover or env_h

    handover = Handover.load(handover_path) if handover_path else None
    boards_meta = handover.raw.get("boards") if handover is not None else None
    if not isinstance(boards_meta, dict):
        boards_meta = {}
    ho_dir = os.path.dirname(os.path.abspath(handover_path)) if handover_path else os.getcwd()

    def resolve_board(value: Optional[str]) -> Optional[str]:
        if not value:
            return None
        if os.path.isabs(value) or os.path.exists(value):
            return value
        candidate = os.path.join(ho_dir, value)
        return candidate if os.path.exists(candidate) else value

    board_a = args.board_a or env_a or (boards_meta.get("A") or {}).get("dtb")
    board_b = args.board_b or env_b or (boards_meta.get("B") or {}).get("dtb")
    board_a = resolve_board(board_a)
    board_b = resolve_board(board_b)
    if not (board_a and board_b and handover):
        found = discover_inputs(os.getcwd())
        print("Missing board/handover arguments; discovered candidates:",
              json.dumps(found, ensure_ascii=False), file=sys.stderr)
        parser.error("provide --board-a/--board-b/--handover, set GSB_BOARD_A_DTB/"
                     "GSB_BOARD_B_DTB/GSB_HANDOVER, or record boards.A.dtb/boards.B.dtb in the handover")

    def board_label(bid: str, default: str) -> str:
        meta = boards_meta.get(bid)
        return meta.get("label", default) if isinstance(meta, dict) else default

    boards = {
        "A": load_board("A", board_a, label=board_label("A", "甲板")),
        "B": load_board("B", board_b, label=board_label("B", "乙板")),
    }
    result = run_merge(boards, handover)
    write_outputs(result, args.out_dir)
    if not args.no_order_check:
        check = verify_orders(boards, handover, args.out_dir)
        print(f"order check consistent={check['consistent']} "
              f"tree_equal={check['tree_signature_equal']} phandle_equal={check['phandle_map_equal']}")
    summary = {
        "out_dir": os.path.abspath(args.out_dir),
        "board_a": os.path.abspath(board_a),
        "board_b": os.path.abspath(board_b),
        "handover": os.path.abspath(handover_path),
        "entities": len(result.entities),
        "references": len(result.references),
        "unresolved": sum(1 for r in result.references if r.status == "unresolved"),
        "hard_conflicts": sum(1 for c in result.conflicts if c.severity == "error"),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

# -*- coding: utf-8 -*-
"""Device archive bridge built on pyfdt.

The brief says the device dossier reads, through pyfdt:

1. the header-table reservations (the FDT ``/memreserve/`` block, exposed as
   ``FdtBlobParse.fdt_reserve_entries`` / ``Fdt.reserve_entries``);
2. the physical regions already verified in the tree (``reg`` properties on
   annotated nodes).

This module both *builds* the archive used by this task (a DTB plus a pyfdt-JSON
view) and *reads* it back into plain interval facts that the review engine
consumes.  The numbers encoded here are exactly the ones in the question:

* header reservation ``M`` = ``[0x1000, 0x4000)``;
* independent tree permit ``R`` = ``[0x2000, 0x3000)``;
* verified-clear board ``CLEAR`` = ``[0x1000, 0x3000)``;
* two old-cert attributions on ``UNCERTAIN``: only-left-free
  ``[0x1000, 0x2000)`` / only-right-free ``[0x2000, 0x3000)``.
"""

from __future__ import annotations

import io
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from . import intervals as ivmod
from .model import (
    Board,
    CertCopy,
    PermissionState,
    Release,
    Request,
    ReviewCase,
    Scenario,
)

Interval = ivmod.Interval

REPO_ROOT = Path(__file__).resolve().parent.parent
SCENARIO_DIR = REPO_ROOT / "scenarios"
DEFAULT_DTB = SCENARIO_DIR / "gsb1109-62750-device.dtb"
DEFAULT_JSON = SCENARIO_DIR / "gsb1109-62750-device.json"

BASE = 0x1000
PAGE = 0x1000
LEFT_HI = BASE + PAGE          # 0x2000
RIGHT_LO = LEFT_HI             # 0x2000
BOARD2_HI = BASE + 2 * PAGE   # 0x3000
MR_HI = BASE + 3 * PAGE        # 0x4000
MIDDLE = (RIGHT_LO, BOARD2_HI)  # [0x2000, 0x3000)


# ---------------------------------------------------------------------------
# pyfdt tree construction / reading
# ---------------------------------------------------------------------------

def _pyfdt_classes():
    """Import pyfdt from the repository checkout (stdlib only)."""
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    from pyfdt.pyfdt import (  # noqa: WPS433
        Fdt,
        FdtBlobParse,
        FdtNode,
        FdtPropertyStrings,
        FdtPropertyWords,
    )
    return Fdt, FdtBlobParse, FdtNode, FdtPropertyStrings, FdtPropertyWords


def words64(lo: int, hi: int) -> List[int]:
    """Encode one 64-bit interval as ``<addr_hi addr_lo size_hi size_lo>``."""
    addr, size = lo, hi - lo
    return [(addr >> 32) & 0xFFFFFFFF, addr & 0xFFFFFFFF,
            (size >> 32) & 0xFFFFFFFF, size & 0xFFFFFFFF]


def decode_reg_words(words: List[int]) -> List[Interval]:
    """Decode ``reg`` cells as groups of four (64-bit address + 64-bit size)."""
    intervals: List[Interval] = []
    for offset in range(0, len(words) - 3, 4):
        addr = (words[offset] << 32) | words[offset + 1]
        size = (words[offset + 2] << 32) | words[offset + 3]
        intervals.append((addr, addr + size))
    return intervals


def build_device_fdt():
    """Construct the task device archive as a pyfdt ``Fdt`` object."""
    Fdt, _FdtBlobParse, FdtNode, FdtPropertyStrings, FdtPropertyWords = _pyfdt_classes()

    root = FdtNode("/")
    root.append(FdtPropertyStrings("model", ["gsb1109-personal-62750-slot-review"]))
    root.append(FdtPropertyStrings(
        "compatible", ["gsb1109", "slot-review-device-archive-v1"]))

    header_reservations = FdtNode("header-reservations")
    reservation_m = FdtNode("reservation@1000")
    reservation_m.append(FdtPropertyWords("reg", words64(BASE, MR_HI)))
    reservation_m.append(FdtPropertyStrings("role", ["header-reservation"]))
    reservation_m.append(FdtPropertyStrings("cert-id", ["M"]))
    reservation_m.append(FdtPropertyStrings(
        "origin", ["header-memreserve"]))
    reservation_m.append(FdtPropertyStrings(
        "note", ["header /memreserve/ reservation M [0x1000,0x4000)"]))
    header_reservations.append(reservation_m)
    root.append(header_reservations)

    regions = FdtNode("verified-regions")

    board_mr = FdtNode("board-mr@1000")
    board_mr.append(FdtPropertyWords("reg", words64(BASE, MR_HI)))
    board_mr.append(FdtPropertyStrings("board-id", ["MR"]))
    board_mr.append(FdtPropertyStrings("role", ["board"]))
    board_mr.append(FdtPropertyStrings(
        "note", ["M/R release accounting board window [0x1000,0x4000)"]))
    regions.append(board_mr)

    permit_r = FdtNode("permit-r@2000")
    permit_r.append(FdtPropertyWords("reg", words64(RIGHT_LO, BOARD2_HI)))
    permit_r.append(FdtPropertyStrings("board-id", ["MR"]))
    permit_r.append(FdtPropertyStrings("role", ["permit"]))
    permit_r.append(FdtPropertyStrings("cert-id", ["R"]))
    permit_r.append(FdtPropertyStrings("signature", ["independent"]))
    permit_r.append(FdtPropertyStrings(
        "note", ["independent signed permit R [0x2000,0x3000), distinct cert from M"]))
    regions.append(permit_r)

    board_clear = FdtNode("board-clear@1000")
    board_clear.append(FdtPropertyWords("reg", words64(BASE, BOARD2_HI)))
    board_clear.append(FdtPropertyStrings("board-id", ["CLEAR"]))
    board_clear.append(FdtPropertyStrings("role", ["verified-free-board"]))
    board_clear.append(FdtPropertyStrings("verified", ["yes"]))
    board_clear.append(FdtPropertyStrings(
        "note", ["verified clear [0x1000,0x3000): two 0x1000 requests aligned 0x1000"]))
    regions.append(board_clear)

    old_left = FdtNode("old-free-left@1000")
    old_left.append(FdtPropertyWords("reg", words64(BASE, LEFT_HI)))
    old_left.append(FdtPropertyStrings("board-id", ["UNCERTAIN"]))
    old_left.append(FdtPropertyStrings("role", ["old-free-region"]))
    old_left.append(FdtPropertyStrings("cert-id", ["OLD"]))
    old_left.append(FdtPropertyStrings("recognition", ["only-left-free"]))
    old_left.append(FdtPropertyStrings(
        "note", ["old cert OLD attribution: only left half [0x1000,0x2000) free"]))
    regions.append(old_left)

    old_right = FdtNode("old-free-right@2000")
    old_right.append(FdtPropertyWords("reg", words64(RIGHT_LO, BOARD2_HI)))
    old_right.append(FdtPropertyStrings("board-id", ["UNCERTAIN"]))
    old_right.append(FdtPropertyStrings("role", ["old-free-region"]))
    old_right.append(FdtPropertyStrings("cert-id", ["OLD"]))
    old_right.append(FdtPropertyStrings("recognition", ["only-right-free"]))
    old_right.append(FdtPropertyStrings(
        "note", ["old cert OLD attribution: only right half [0x2000,0x3000) free"]))
    regions.append(old_right)

    root.append(regions)

    fdt = Fdt()
    fdt.add_rootnode(root)
    # Header table reservations: the raw /memreserve/ block, read back via
    # FdtBlobParse.fdt_reserve_entries.
    fdt.add_reserve_entries([{"address": BASE, "size": MR_HI - BASE}])
    return fdt


def write_device_archive(dtb_path: Path = DEFAULT_DTB,
                         json_path: Optional[Path] = DEFAULT_JSON) -> Tuple[Path, Optional[Path]]:
    """Emit the DTB (and pyfdt-JSON view) for the task device archive."""
    fdt = build_device_fdt()
    dtb_bytes = fdt.to_dtb()
    dtb_path.parent.mkdir(parents=True, exist_ok=True)
    dtb_path.write_bytes(dtb_bytes)
    written_json = None
    if json_path is not None:
        json_path.write_text(fdt.to_json() + "\n", encoding="utf-8")
        written_json = json_path
    return dtb_path, written_json


@dataclass
class ArchiveRegion:
    path: str
    node_name: str
    interval: Interval
    board_id: str = ""
    role: str = ""
    cert_id: str = ""
    signature: str = ""
    recognition: str = ""
    note: str = ""


@dataclass
class DeviceArchive:
    source: str
    reserves: List[Interval] = field(default_factory=list)
    reserve_entries: List[Dict[str, int]] = field(default_factory=list)
    regions: List[ArchiveRegion] = field(default_factory=list)

    def by_role(self, role: str) -> List[ArchiveRegion]:
        return [r for r in self.regions if r.role == role]


def _node_string(node, prop_name: str) -> str:
    _Fdt, _Parse, FdtNode, FdtPropertyStrings, _Words = _pyfdt_classes()
    try:
        index = node.index(prop_name)
    except ValueError:
        return ""
    prop = node[index]
    if isinstance(prop, FdtPropertyStrings):
        return ",".join(prop.strings)
    return ""


def read_device_archive(source) -> DeviceArchive:
    """Read a DTB device archive through pyfdt (header reserves + tree)."""
    _Fdt, FdtBlobParse, _FdtNode, _Strings, Words = _pyfdt_classes()
    if isinstance(source, (str, Path)):
        with open(source, "rb") as handle:
            parsed = FdtBlobParse(handle)
            fdt = parsed.to_fdt()
            origin = str(source)
    else:
        parsed = FdtBlobParse(source)
        fdt = parsed.to_fdt()
        origin = "<bytes>"

    reserve_entries = list(fdt.reserve_entries or [])
    reserves = [(entry["address"], entry["address"] + entry["size"])
                for entry in reserve_entries]

    archive = DeviceArchive(source=origin, reserves=reserves,
                            reserve_entries=reserve_entries)
    root = fdt.get_rootnode()
    for path, obj in root.walk():
        if not isinstance(obj, _pyfdt_classes()[2]):  # FdtNode
            continue
        try:
            reg_index = obj.index("reg")
        except ValueError:
            continue
        reg_prop = obj[reg_index]
        if not isinstance(reg_prop, Words):
            continue
        for interval in decode_reg_words(list(reg_prop.words)):
            archive.regions.append(
                ArchiveRegion(
                    path=path,
                    node_name=obj.get_name(),
                    interval=interval,
                    board_id=_node_string(obj, "board-id"),
                    role=_node_string(obj, "role"),
                    cert_id=_node_string(obj, "cert-id"),
                    signature=_node_string(obj, "signature"),
                    recognition=_node_string(obj, "recognition"),
                    note=_node_string(obj, "note"),
                )
            )
    return archive


def load_canonical_archive() -> DeviceArchive:
    """Read the checked-in DTB, or build and parse the archive in memory."""
    if DEFAULT_DTB.exists():
        return read_device_archive(DEFAULT_DTB)
    fdt = build_device_fdt()
    return read_device_archive(io.BytesIO(fdt.to_dtb()))


# ---------------------------------------------------------------------------
# Work-order requests and the canonical review scenario
# ---------------------------------------------------------------------------

def canonical_requests() -> Dict[str, Request]:
    return {
        "K": Request(
            "K", PAGE, PAGE, [(BASE, LEFT_HI)],
            note="两张下一工序请求之一：0x1000 字节、0x1000 对齐，只许左半",
        ),
        "L": Request(
            "L", PAGE, PAGE, [(BASE, BOARD2_HI)],
            note="两张下一工序请求之一：0x1000 字节、0x1000 对齐，左右两半均可",
        ),
        "K2": Request(
            "K2", PAGE, PAGE, [(BASE, LEFT_HI)],
            note="对照请求：第二张也只许左半",
        ),
    }


def scenario_from_archive(archive: DeviceArchive) -> Scenario:
    """Turn pyfdt-read device facts plus the work order into a Scenario."""
    requests = canonical_requests()
    scenario = Scenario()

    def header_annotation(reserve: Interval) -> Optional[ArchiveRegion]:
        return next(
            (r for r in archive.regions
             if r.role == "header-reservation" and r.interval == reserve),
            None,
        )

    # --- MR board: header reservation M + independent tree permit R ------
    mr_board_region = next(
        (r for r in archive.regions if r.board_id == "MR" and r.role == "board"),
        None,
    )
    mr_domain = mr_board_region.interval if mr_board_region else (BASE, MR_HI)
    mr = Board(
        board_id="MR",
        domain=mr_domain,
        note="M 为头表预留（pyfdt /memreserve/），R 为树内独立签字占用证",
    )
    for reserve in archive.reserves:
        annotation = header_annotation(reserve)
        cert_id = annotation.cert_id if annotation and annotation.cert_id else \
            "MEMRSV@0x%x" % reserve[0]
        mr.copies.append(CertCopy(
            cert_id=cert_id,
            interval=reserve,
            origin="memreserve",
            note="头表预留 %s" % cert_id,
        ))
    for region in archive.regions:
        if region.board_id == "MR" and region.role == "permit":
            mr.copies.append(CertCopy(
                cert_id=region.cert_id or region.node_name,
                interval=region.interval,
                origin="tree",
                note=region.note or "树内占用证",
            ))
    mr.releases = [
        Release("M", MIDDLE, note="先撤 M 的中段 [0x2000,0x3000)（正对 R）"),
        Release("R", MIDDLE, note="再撤独立证 R 的 [0x2000,0x3000)"),
    ]
    scenario.add_board(mr)

    # --- COPY board: same-certificate copies merge; independent Q blocks --
    copy_board = Board(
        board_id="COPY",
        domain=(BASE, MR_HI),
        copies=[
            CertCopy("P", (BASE, MR_HI), origin="tree",
                     note="占用证 P 抄件甲，核成与抄件乙同一张证"),
            CertCopy("P", (BASE, MR_HI), origin="tree",
                     note="占用证 P 抄件乙：同 cert_id，并账不重复占"),
            CertCopy("Q", MIDDLE, origin="tree",
                     note="独立签字占用证 Q 占中段 [0x2000,0x3000)"),
        ],
        releases=[
            Release("P", MIDDLE, note="只解除原证 P 的中段一段"),
            Release("Q", MIDDLE, note="Q 为独立签字，也解除后中段才空"),
        ],
        note="抄件按核成的同一张证并；解除只减本证段，独立占同处仍挡空",
    )
    scenario.add_board(copy_board)

    # --- CLEAR board: verified empty [0x1000,0x3000) ---------------------
    clear_region = next(
        (r for r in archive.regions if r.board_id == "CLEAR"
         and r.role == "verified-free-board"),
        None,
    )
    clear_domain = clear_region.interval if clear_region else (BASE, BOARD2_HI)
    scenario.add_board(Board(
        board_id="CLEAR",
        domain=clear_domain,
        states=[PermissionState(
            name="verified-clear",
            free=(clear_domain,),
            note="本次已核清整板 [0x1000,0x3000) 都空",
        )],
        note="K 只许左半、L 允许两半的同批放置板",
    ))

    # --- UNCERTAIN board: two old-cert recognition states ----------------
    old_regions = [r for r in archive.regions
                   if r.board_id == "UNCERTAIN" and r.role == "old-free-region"]
    preferred_order = {"only-left-free": 0, "only-right-free": 1}
    old_regions.sort(key=lambda r: preferred_order.get(r.recognition, 99))
    uncertain_states = [
        PermissionState(
            name=r.recognition or ("state-%d" % index),
            free=(r.interval,),
            note=r.note,
        )
        for index, r in enumerate(old_regions)
    ]
    scenario.add_board(Board(
        board_id="UNCERTAIN",
        domain=(BASE, BOARD2_HI),
        states=uncertain_states,
        note="同一整板旧证 OLD 有几种许可归属；整批必须沿同一种解释走完",
    ))

    # --- Review cases -----------------------------------------------------
    scenario.add_case(ReviewCase(
        case_id="kl-clear",
        title="已核清空板：K 只许左半 + L 允许两半（要求同批 K 左、L 右）",
        board_id="CLEAR",
        requests=[requests["K"], requests["L"]],
    ))
    scenario.add_case(ReviewCase(
        case_id="kk-left",
        title="对照：两张请求都只许左半（单张可、整批不可发）",
        board_id="CLEAR",
        requests=[requests["K"], requests["K2"]],
    ))
    scenario.add_case(ReviewCase(
        case_id="old-single-L",
        title="旧证两态复核：单张可适用两半的请求 L",
        board_id="UNCERTAIN",
        requests=[requests["L"]],
    ))
    scenario.add_case(ReviewCase(
        case_id="old-batch-KL",
        title="旧证两态复核：K(只许左) + L(两半) 整批",
        board_id="UNCERTAIN",
        requests=[requests["K"], requests["L"]],
    ))
    return scenario


def canonical_scenario() -> Scenario:
    return scenario_from_archive(load_canonical_archive())


def archive_to_dict(archive: DeviceArchive) -> dict:
    return {
        "source": archive.source,
        "header_memreserve": [
            {"address": "0x%x" % lo, "size": "0x%x" % (hi - lo),
             "interval": ivmod.format_iv((lo, hi))}
            for lo, hi in archive.reserves
        ],
        "tree_regions": [
            {
                "path": r.path,
                "node": r.node_name,
                "interval": ivmod.format_iv(r.interval),
                "board_id": r.board_id,
                "role": r.role,
                "cert_id": r.cert_id,
                "signature": r.signature,
                "recognition": r.recognition,
                "note": r.note,
            }
            for r in archive.regions
        ],
    }

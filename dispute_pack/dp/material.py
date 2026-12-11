"""真实记录与附件的加载、体积/行数/哈希/inode 测量。

所有测量都是运行时独立复跑的结果；不依赖任何缓存的“事实文件”。
"""

from __future__ import annotations

import csv
import hashlib
import os
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import paths


def sha256_file(path: Path, chunk_size: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(chunk_size)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def physical_line_count(data: bytes) -> int:
    """物理行数：按换行符计数，末行无换行也算一行。"""
    if not data:
        return 0
    return data.count(b"\n") + (0 if data.endswith(b"\n") else 1)


def file_facts(path: Path, *, rel_to: Optional[Path] = None) -> Dict[str, Any]:
    """返回一个文件的实际体积、SHA-256、物理行数、inode 等可核对事实。"""
    path = Path(path)
    st = path.stat()
    data = path.read_bytes()
    rel = str(path.relative_to(rel_to)) if rel_to and path.is_relative_to(rel_to) else str(path)
    return {
        "path": rel,
        "absolute_path": str(path.resolve()),
        "size_bytes": st.st_size,
        "sha256": hashlib.sha256(data).hexdigest(),
        "physical_lines": physical_line_count(data),
        "inode": st.st_ino,
        "device": st.st_dev,
        "mode": oct(st.st_mode & 0o777),
        "is_symlink": path.is_symlink(),
    }


@dataclass
class Record:
    record_id: str
    case_ref: str
    received_at: str
    registrar: str
    evidence_title: str
    attachment_ref: str
    attachment_sha256: str
    source_line: int  # 在 records.csv 中的物理行号（含表头）

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def load_records(csv_path: Optional[Path] = None) -> List[Record]:
    """加载 canonical records.csv，并记录每条记录的物理源行号。"""
    csv_path = Path(csv_path or paths.RECORDS_CSV)
    records: List[Record] = []
    with open(csv_path, "r", encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            line_no = reader.line_num  # 当前记录结束时的物理行号
            records.append(
                Record(
                    record_id=row["record_id"].strip(),
                    case_ref=row["case_ref"].strip(),
                    received_at=row["received_at"].strip(),
                    registrar=row["registrar"].strip(),
                    evidence_title=row["evidence_title"].strip(),
                    attachment_ref=row["attachment_ref"].strip(),
                    attachment_sha256=row["attachment_sha256"].strip(),
                    source_line=int(line_no),
                )
            )
    return records


def attachment_sharing_index(records: List[Record]) -> Dict[str, Any]:
    """按附件引用汇总：被哪些记录引用、是否同一物理文件（inode/哈希）。"""
    index: Dict[str, Dict[str, Any]] = {}
    for rec in records:
        resolved = paths.attachment_path(rec.attachment_ref)
        facts = file_facts(resolved, rel_to=paths.DATA_DIR)
        entry = index.setdefault(
            rec.attachment_ref,
            {
                "ref": rec.attachment_ref,
                "resolved_path": facts["path"],
                "size_bytes": facts["size_bytes"],
                "sha256": facts["sha256"],
                "physical_lines": facts["physical_lines"],
                "inode": facts["inode"],
                "device": facts["device"],
                "referenced_by_records": [],
                "declared_sha256_match": True,
            },
        )
        entry["referenced_by_records"].append(
            {"record_id": rec.record_id, "source_line": rec.source_line}
        )
        if rec.attachment_sha256 != facts["sha256"]:
            entry["declared_sha256_match"] = False
    for entry in index.values():
        entry["reference_count"] = len(entry["referenced_by_records"])
        entry["single_physical_file"] = len({(entry["device"], entry["inode"])}) == 1
    return index


def scan_files_for_hashes(root: Path, forbidden_hashes) -> List[Dict[str, Any]]:
    """递归扫描 root 下所有普通文件，返回哈希命中 forbidden_hashes 的文件。

    用于“不可披露内容不得进入出件”的字节级审计（按内容哈希，而非文件名）。
    """
    forbidden = {h.lower() for h in forbidden_hashes if h}
    hits: List[Dict[str, Any]] = []
    root = Path(root)
    if not root.exists():
        return hits
    for dirpath, _dirnames, filenames in os.walk(root):
        for name in filenames:
            p = Path(dirpath) / name
            try:
                if p.is_symlink() or not p.is_file():
                    continue
                digest = sha256_file(p)
            except OSError:
                continue
            if digest.lower() in forbidden:
                hits.append({"path": str(p), "sha256": digest, "size_bytes": p.stat().st_size})
    return hits

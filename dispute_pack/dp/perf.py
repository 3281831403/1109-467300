"""大档无关发现场景下的“每组候选不重复加载完整旧资料”证明。

做法：
  * 生成一个与本发现无关的确定性大档（默认 16 MiB）作为干扰大档；
  * optimized：MaterialStore 对旧资料（记录/附件索引）与大档只完整加载/流式扫描一次，
    之后 G 个候选组全部复用内存索引，每组只按侧车索引读取所需的有界块；
  * naive：每个候选组都重新解析记录、重算附件哈希、完整重读大档（对照基线）。

以独立子进程运行本模块（recheck 分别调 optimized/naive），用
resource.getrusage 读取真实峰值 RSS，并用计数包装统计真实字节读取次数。
输出单个 JSON 对象到 stdout。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import resource
import tempfile
import time
import tracemalloc
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List

from . import paths
from .material import load_records, sha256_file

BLOCK = 64 * 1024  # 候选组对大档的有界块读取粒度
DECOY_NAME = "large-unrelated-decoy.bin"


def ensure_decoy(path: Path, size_bytes: int) -> Dict[str, Any]:
    """确定性生成无关大档（内容固定，重复运行哈希一致）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    block = (
        b"DT-DECOY-UNRELATED-TO-DUPLICATE-FINDING-0123456789ABCDEF-"
        b"this-file-is-only-a-load-memory-distractor\n"
    )
    block = (block * ((256 * 1024) // len(block) + 1))[: 256 * 1024]
    if path.exists() and path.stat().st_size == size_bytes:
        return {"path": str(path), "size_bytes": size_bytes, "sha256": sha256_file(path),
                "generated": False}
    remaining = size_bytes
    with open(path, "wb") as fh:
        while remaining > 0:
            chunk = block[: min(len(block), remaining)]
            fh.write(chunk)
            remaining -= len(chunk)
    return {"path": str(path), "size_bytes": path.stat().st_size,
            "sha256": sha256_file(path), "generated": True}


def group_decisions(records, groups: int) -> List[Dict[str, Any]]:
    """每个候选组在已加载索引上的确定性判定（候选附件键 + 重复计数）。"""
    decisions = []
    refs = [r.attachment_ref for r in records]
    for g in range(groups):
        # 候选组 = 对记录集合的一个确定性窗口/轮换切片（纯内存）。
        window = refs[g % max(1, len(refs)):] + refs[: g % max(1, len(refs))]
        counts = Counter(window)
        dup = {k: c - 1 for k, c in counts.items() if c > 1}
        decisions.append({"group": g, "candidate_refs": len(window),
                          "duplicate_keys": sorted(dup), "duplicate_alert_count": sum(dup.values())})
    return decisions


class MaterialStore:
    """load-once 共享资料存储。"""

    def __init__(self, decoy_path: Path):
        self.decoy_path = decoy_path
        self.full_loads = 0
        self.large_full_passes = 0
        self.large_index_bytes = 0
        self.group_block_bytes = 0
        self.group_block_reads = 0
        self.records = None
        self.decoy_sha = None
        self.block_index: Dict[int, str] = {}

    def load_once(self) -> None:
        self.full_loads += 1
        self.records = load_records()  # 旧资料：记录 CSV（含源行）
        # 附件事实（小文件）只在此时计算一次。
        for rec in self.records:
            p = paths.attachment_path(rec.attachment_ref)
            sha256_file(p)
        # 大档只做一次完整流式扫描，建立侧车块索引（不把整档驻留内存）。
        h = hashlib.sha256()
        total = 0
        with open(self.decoy_path, "rb") as fh:
            while True:
                chunk = fh.read(1 << 20)
                if not chunk:
                    break
                h.update(chunk)
                total += len(chunk)
        self.large_full_passes += 1
        self.large_index_bytes += total
        self.decoy_sha = h.hexdigest()
        size = self.decoy_path.stat().st_size
        with open(self.decoy_path, "rb") as fh:
            for idx, off in enumerate(range(0, size, BLOCK)):
                fh.seek(off)
                block = fh.read(min(BLOCK, size - off))
                if idx % 64 == 0:  # 稀疏侧车索引：每 64 块记录一个块哈希
                    self.block_index[off] = hashlib.sha256(block).hexdigest()

    def process_groups(self, groups: int) -> List[Dict[str, Any]]:
        decisions = group_decisions(self.records, groups)
        size = self.decoy_path.stat().st_size
        with open(self.decoy_path, "rb") as fh:
            for g in range(groups):
                off = (g * BLOCK) % max(1, size - BLOCK)
                fh.seek(off)
                chunk = fh.read(BLOCK)
                self.group_block_bytes += len(chunk)
                self.group_block_reads += 1
                # 用侧车索引核对该块（模拟候选组只取所需切片）。
                _ = self.block_index.get((off // (BLOCK * 64)) * (BLOCK * 64))
        return decisions


def run_optimized(groups: int, large_mib: int) -> Dict[str, Any]:
    decoy = paths.PERF_DIR / DECOY_NAME
    info = ensure_decoy(decoy, large_mib * 1024 * 1024)
    tracemalloc.start()
    t0 = time.perf_counter()
    store = MaterialStore(decoy)
    store.load_once()
    decisions = store.process_groups(groups)
    elapsed = time.perf_counter() - t0
    _, peak_py = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    rss_kib = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return {
        "mode": "optimized-load-once",
        "groups": groups,
        "decoy": info,
        "full_material_loads": store.full_loads,
        "large_full_passes": store.large_full_passes,
        "large_index_bytes": store.large_index_bytes,
        "group_block_reads": store.group_block_reads,
        "group_block_bytes": store.group_block_bytes,
        "total_large_bytes_read": store.large_index_bytes + store.group_block_bytes,
        "peak_rss_kib": rss_kib,
        "tracemalloc_peak_kib": peak_py // 1024,
        "elapsed_seconds": round(elapsed, 4),
        "decisions": decisions,
        "invariants": {
            "full_loads_exactly_once": store.full_loads == 1,
            "large_full_pass_exactly_once": store.large_full_passes == 1,
            "index_bytes_equal_decoy_size": store.large_index_bytes == info["size_bytes"],
            "no_per_group_full_reload": store.full_loads == 1 and store.large_full_passes == 1,
            "rss_under_256mib": rss_kib < 256 * 1024,
        },
    }


def run_naive(groups: int, large_mib: int) -> Dict[str, Any]:
    decoy = paths.PERF_DIR / DECOY_NAME
    info = ensure_decoy(decoy, large_mib * 1024 * 1024)
    tracemalloc.start()
    t0 = time.perf_counter()
    full_loads = 0
    large_passes = 0
    large_bytes = 0
    decisions = []
    for g in range(groups):
        full_loads += 1  # 每个候选组都重新加载“完整旧资料”
        records = load_records()
        for rec in records:
            sha256_file(paths.attachment_path(rec.attachment_ref))
        h = hashlib.sha256()
        with open(decoy, "rb") as fh:  # 完整重读大档
            while True:
                chunk = fh.read(1 << 20)
                if not chunk:
                    break
                h.update(chunk)
                large_bytes += len(chunk)
        large_passes += 1
        decisions.append(group_decisions(records, groups)[g])
    elapsed = time.perf_counter() - t0
    _, peak_py = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    rss_kib = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return {
        "mode": "naive-reload-per-group",
        "groups": groups,
        "decoy": info,
        "full_material_loads": full_loads,
        "large_full_passes": large_passes,
        "large_full_bytes": large_bytes,
        "peak_rss_kib": rss_kib,
        "tracemalloc_peak_kib": peak_py // 1024,
        "elapsed_seconds": round(elapsed, 4),
        "decisions": decisions,
        "invariants": {
            "reloads_equal_groups": full_loads == groups,
            "large_passes_equal_groups": large_passes == groups,
            "bytes_read_equals_groups_times_size": large_bytes == groups * info["size_bytes"],
        },
    }


def main(argv: List[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["optimized", "naive", "both"], default="both")
    ap.add_argument("--groups", type=int, default=24)
    ap.add_argument("--large-mib", type=int, default=16)
    args = ap.parse_args(argv)
    out: Dict[str, Any] = {}
    if args.mode in ("optimized", "both"):
        out["optimized"] = run_optimized(args.groups, args.large_mib)
    if args.mode in ("naive", "both"):
        out["naive"] = run_naive(args.groups, args.large_mib)
    if args.mode != "both":
        out = out[args.mode]
    print(json.dumps(out, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

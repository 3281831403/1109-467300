"""核对工作区（= 真实原签名树）中实际存在的原始许可声明。

任务提示允许在解释无解时“查相冲突的两项原许可”。本模块不臆造许可，
而是从基线树中定位真实的许可仪器、记录文件:行锚点、块文本哈希，
并核对工作区文件与 git 基线 blob 一致。

真实许可 landscape（均在 tree 5a4ae658 内）：
  * LICENSE                         —— datatest 项目自身 Apache-2.0 短声明（NCEC 2014-2021）
  * datatest/_compatibility/collections/__init__.py
        L9-L12   —— namedtuple 回填片段：Python Software Foundation License（Hettinger 2007）
        L108-L111—— Counter 回填片段：MIT License（Hettinger 2009）
  * tests/discover.py L2-L7        —— Michael Foord discover.py：BSD License（2009-2010）
  * datatest/requirements.py L92  —— deephash 改编自 Shawn Brown，Apache-2.0
  * setup.py L148-L153              —— license='Apache 2.0' 与 classifier
"""

from __future__ import annotations

import hashlib
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import paths
from .material import sha256_file


@dataclass
class LicenseBlock:
    instrument_id: str
    license_id: str
    file_rel: str
    start_line: int
    end_line: int
    block_text: str
    block_sha256: str
    file_sha256: str
    working_matches_git_blob: bool
    note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "instrument_id": self.instrument_id,
            "license_id": self.license_id,
            "file": self.file_rel,
            "lines": [self.start_line, self.end_line],
            "block_sha256": self.block_sha256,
            "file_sha256": self.file_sha256,
            "working_matches_git_blob": self.working_matches_git_blob,
            "note": self.note,
            "quoted_block": self.block_text.strip(),
        }


def _git_blob_sha(rel: str) -> Optional[str]:
    p = subprocess.run(
        ["git", "-C", str(paths.REPO_ROOT), "rev-parse", f"HEAD:{rel}"],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
    )
    return p.stdout.strip() if p.returncode == 0 else None


def _git_hash_object(rel_path: Path) -> Optional[str]:
    p = subprocess.run(
        ["git", "hash-object", str(rel_path)],
        cwd=str(paths.REPO_ROOT), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
    )
    return p.stdout.strip() if p.returncode == 0 else None


def _extract_block(rel: str, start_marker: str, end_marker: str,
                   instrument_id: str, license_id: str, note: str = "") -> LicenseBlock:
    path = paths.REPO_ROOT / rel
    lines = path.read_text(encoding="utf-8").splitlines()
    start = next(i for i, ln in enumerate(lines) if start_marker in ln)
    end = next(i for i in range(start, len(lines)) if end_marker in lines[i])
    block_lines = lines[start:end + 1]
    block_text = "\n".join(block_lines) + "\n"
    file_sha = sha256_file(path)
    blob_sha = _git_blob_sha(rel)
    work_hash = _git_hash_object(path)
    return LicenseBlock(
        instrument_id=instrument_id,
        license_id=license_id,
        file_rel=rel,
        start_line=start + 1,
        end_line=end + 1,
        block_text=block_text,
        block_sha256=hashlib.sha256(block_text.encode("utf-8")).hexdigest(),
        file_sha256=file_sha,
        working_matches_git_blob=(blob_sha is not None and work_hash == blob_sha),
        note=note,
    )


def audit_real_licenses() -> Dict[str, Any]:
    blocks: List[LicenseBlock] = []

    # 1) 项目主许可：整个 LICENSE 文件。
    lic_path = paths.REPO_ROOT / "LICENSE"
    lic_text = lic_path.read_text(encoding="utf-8")
    blocks.append(LicenseBlock(
        instrument_id="LICENSE-project-apache2",
        license_id="Apache-2.0 (short notice)",
        file_rel="LICENSE",
        start_line=1,
        end_line=len(lic_text.splitlines()),
        block_text=lic_text,
        block_sha256=hashlib.sha256(lic_text.encode("utf-8")).hexdigest(),
        file_sha256=sha256_file(lic_path),
        working_matches_git_blob=(_git_hash_object(lic_path) == _git_blob_sha("LICENSE")),
        note="datatest 项目原始许可声明；完整条款指向 http://www.apache.org/licenses/LICENSE-2.0",
    ))

    # 2) 同一兼容层文件中的两项原始第三方许可（任务提示所称“两项原许可”的真实落点）。
    blocks.append(_extract_block(
        "datatest/_compatibility/collections/__init__.py",
        "Copyright 2007 Raymond Hettinger", "Python-2.0",
        "LIC-PSF-hetty-2007-namedtuple", "Python-2.0/PSF License",
        "namedtuple 回填片段的原始许可（ActivateState recipe 500261）",
    ))
    blocks.append(_extract_block(
        "datatest/_compatibility/collections/__init__.py",
        "Copyright 2009 Raymond Hettinger", "opensource.org/licenses/MIT",
        "LIC-MIT-hetty-2009-counter", "MIT License",
        "Counter 回填片段的原始许可（ActivateState recipe 576611）",
    ))

    # 3) 测试发现工具的 BSD 许可。
    blocks.append(_extract_block(
        "tests/discover.py",
        "Copyright Michael Foord 2009-2010", "pypi.org/project/discover",
        "LIC-BSD-discover-foord", "BSD License",
        "tests/discover.py 测试发现脚本的原始许可",
    ))

    # 4) deephash 改编声明（单行）。
    blocks.append(_extract_block(
        "datatest/requirements.py",
        "Adapted from \"deephash\"", "Apache License 2.0.",
        "LIC-APACHE-deephash-attribution", "Apache-2.0 attribution",
        "RequiredUnique 所在模块中 deephash 的来源与许可署名",
    ))

    resolution = {
        "conflicting_pair_identified": [
            "Python-2.0/PSF License (datatest/_compatibility/collections/__init__.py:L9-L12)",
            "MIT License (datatest/_compatibility/collections/__init__.py:L108-L111)",
        ],
        "conflict_nature": "两者是同一兼容回填文件中不同片段的不同原始许可条款；均为宽松许可，与 datatest 主项目 Apache-2.0 兼容，并非互相排斥的授权。",
        "disclosure_decision": (
            "最小披露包只引用这些许可声明的文件:行锚点与短引文（保留署名），"
            "不再分发第三方源代码或任何无权限原件字节，因此不触发许可冲突。"
            "对短案 3 中被撤销的配套原件，早期配套授权与后续明确撤销文书冲突时，"
            "以明确、可核验、时间在后的撤销记录 REV-DT-2026-0712-01 为准。"
        ),
        "apache_redistribution_condition": "Apache-2.0 要求再分发时保留许可与 NOTICE/署名；本出件满足于引用与元数据层面。",
    }
    all_match = all(b.working_matches_git_blob for b in blocks)
    return {
        "tree_anchor": paths.IDENTICAL_TREE_SHA,
        "instruments": [b.to_dict() for b in blocks],
        "all_anchor_files_match_git_baseline_blob": all_match,
        "resolution": resolution,
    }

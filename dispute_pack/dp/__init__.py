"""Datatest 争议包最小披露 —— 独立复跑工具包。

本包只使用 Python 标准库 + 工作区中真实的 datatest 0.12.0.dev1 源码。
所有事实均由 ``recheck.py`` 每次运行时重新测量，不硬编码运行结果
（授权单中的声明值会被拿来与实测值逐项核对）。
"""

from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path

DP_DIR = _Path(__file__).resolve().parents[1]          # .../dispute_pack
REPO_ROOT = DP_DIR.parent                               # 任务仓库根
if str(REPO_ROOT) not in _sys.path:
    _sys.path.insert(0, str(REPO_ROOT))

__all__ = ["DP_DIR", "REPO_ROOT"]

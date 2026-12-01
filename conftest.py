# -*- coding: utf-8 -*-
"""根级 conftest：保证仓库根目录在 sys.path 上，使 unioncatalog 可被导入。"""
import os
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

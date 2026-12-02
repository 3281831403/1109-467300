from __future__ import annotations

from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = REPO_ROOT / "data" / "GSB1109-PERSONAL-59346"
MANIFEST_PATH = DATA_DIR / "manifest.json"
FIXTURES_DIR = DATA_DIR / "fixtures"


@pytest.fixture(scope="session")
def repo_root() -> Path:
    return REPO_ROOT


@pytest.fixture(scope="session")
def data_dir() -> Path:
    return DATA_DIR


@pytest.fixture(scope="session")
def manifest_path() -> Path:
    return MANIFEST_PATH

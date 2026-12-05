import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

PROMPT_CASE = REPO_ROOT / "case" / "prompt_example"
DINF_CASE = REPO_ROOT / "case" / "dinf_pysheds"
DEM_PATH = REPO_ROOT / "data" / "dem.tif"

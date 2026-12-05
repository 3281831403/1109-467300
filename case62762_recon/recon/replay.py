"""Replay a exported timeline bundle and verify it reproduces the archive.

Usage:
    python -m recon.replay out/timeline_A.json
    python recon/replay.py out/timeline_A.json     # from case62762_recon/

A timeline bundle contains the complete ordered operation script (``ops``) and
the expected window signature.  Replaying rebuilds the canonical case and runs
the engine from the preserved original settings, then asserts the regenerated
wire signature matches the bundle.  This makes each of the two timelines a
genuinely replayable artifact rather than a narrative.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from . import case_spec
from .engine import Engine
from .reconcile import wire_signature
from .registry import DeviceRegistry


def replay_bundle(bundle: dict, registry_path: str | Path | None = None) -> dict:
    archive = case_spec.build_archive()
    registry = DeviceRegistry.load(
        registry_path or (case_spec.case_data_dir() / "device_registry.json"),
        registry_id=case_spec.REGISTRY_ID,
    )
    engine = Engine(archive, registry, horizon=case_spec.HORIZON,
                    config_fragment_ids=case_spec.CONFIG_FRAGMENT_IDS)
    result = engine.run(bundle["timeline_id"], bundle["ops"])
    signature = wire_signature(result)
    expected = bundle.get("signature")
    ok = expected is None or signature == expected
    return {
        "timeline_id": bundle["timeline_id"],
        "replay_ok": ok,
        "signature": signature,
        "wire_byte_count": len(result.wire),
        "sunk": [
            {"fragment_id": tag.fragment_id, "byte_index": tag.byte_index,
             "cleared_by": tag.cleared_by}
            for tag in result.cleared
        ],
    }


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: python -m recon.replay <timeline.json>")
        return 2
    bundle = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
    report = replay_bundle(bundle)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["replay_ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))

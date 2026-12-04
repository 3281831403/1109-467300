"""Run the GSB-1109 inspection scenario and write the requested deliverables.

Run with::

    .venv/bin/python run_scenario.py

Outputs go to ``deliverables/``:

* ``inspection_v1.kml`` / ``inspection_v2.kml`` -- the two published KMLs
* ``original-locators-v1.csv`` / ``original-locators-v2.csv`` -- both locator versions
* ``locator-query.json`` -- cross-version A..D lookups
* ``publication-1.json`` / ``publication-2.json`` -- evidence manifests
* ``recovery.json`` -- interrupted-publication recovery proof
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import inspection_publisher as pub
from inspection_publisher import Ledger, Publisher, SimulatedInterruption


ROOT = Path(__file__).resolve().parent
OUT = ROOT / "deliverables"
STATE = OUT / "ledger"

LAT = 31.2
LON = 121.5
WHEN_FIRST = "2026-12-05T14:30:00Z"
WHEN_GAP = "2026-12-05T14:34:00Z"
WHEN_LAST = "2026-12-05T14:40:00Z"
WATERMARK = "2026-12-05T15:00:00Z"


def pos(offset: float, alt: float = 4.0) -> list[float]:
    return [round(LON + offset, 3), round(LAT + offset, 3), alt]


def revision(msg_id: str, sample: str, field: str, number: int, value, **extra):
    message = {
        "msg_id": msg_id,
        "sample": sample,
        "field": field,
        "revision": number,
        "value": value,
    }
    message.update(extra)
    return message


def correction(msg_id: str, sample: str, field: str, number: int, value, replaces: int):
    return revision(
        msg_id, sample, field, number, value, status="confirmed",
        supersedes={"sample": sample, "revision": replaces},
    )


def build_messages():
    """The shift before the watermark, then the post-watermark corrections."""
    pre = [
        revision("in-a-time-1", "A", "time", 1, WHEN_FIRST, order=0, segment=1, index_in_segment=0),
        revision("in-a-position-1", "A", "position", 1, pos(0.000)),
        revision("in-b-time-1", "B", "time", 1, WHEN_FIRST, order=1, segment=1, index_in_segment=1),
        revision("in-b-position-1", "B", "position", 1, pos(0.010)),
        revision("in-b-concentration-1", "B", "concentration", 1, 3.2),
        revision("in-c-time-1", "C", "time", 1, WHEN_GAP, order=2, segment=2, index_in_segment=0),
        revision("in-c-position-1", "C", "position", 1, None, reported=False),
        revision("in-c-concentration-1", "C", "concentration", 1, 5.5),
        revision("in-d-time-1", "D", "time", 1, WHEN_LAST, order=3, segment=2, index_in_segment=1),
        revision("in-d-position-1", "D", "position", 1, pos(0.030)),
    ]
    post = [
        # C's qualifying position fills its own slot at 14:35, joining the
        # second block to the first without renumbering A or B.
        revision(
            "post-c-position-2",
            "C",
            "position",
            2,
            pos(0.020),
            status="confirmed",
            supersedes={"sample": "C", "revision": 1},
        ),
        # B's concentration is corrected from 3.2 to 0, naming r1.
        correction("post-b-concentration-2", "B", "concentration", 2, 0.0, 1),
    ]
    return pre, post


def run():
    if STATE.exists():
        shutil.rmtree(STATE)
    OUT.mkdir(parents=True, exist_ok=True)
    ledger = Ledger(STATE / "ledger.jsonl", fsync=False)
    publisher = Publisher(ledger, OUT)

    pre, post = build_messages()
    for message in pre:
        ledger.ingest(message)

    ledger.ingest_watermark(
        {
            "msg_id": "in-watermark-shift",
            "watermark_id": "shift-2026-12-05",
            "as_of": WATERMARK,
            "shift": "白班",
        }
    )

    # Publication 1: A and B share 14:30; C has concentration only; D is
    # visible.  The two same-time points form segment 1 and D forms segment 2.
    manifest1 = publisher.publish()

    # Post-watermark recovery messages.
    for message in post:
        result = ledger.ingest(message)
        assert result["status"] in ("applied", "duplicate"), result

    # Publication 2 must connect the two pieces: C's backfill fills the 14:30
    # slot and B's correction is applied at B's own point.
    manifest2 = publisher.publish()

    # Recover an interrupted publication: drop the intent just before commit
    # by re-running publish in a fresh ledger with a crash hook, then replaying.
    recovery_dir = OUT / "recovery"
    if recovery_dir.exists():
        shutil.rmtree(recovery_dir)
    recovery_ledger = Ledger(recovery_dir / "ledger.jsonl", fsync=False)
    for message in pre:
        recovery_ledger.ingest(message)
    recovery_ledger.ingest_watermark(
        {
            "msg_id": "in-watermark-shift",
            "watermark_id": "shift-2026-12-05",
            "as_of": WATERMARK,
            "shift": "白班",
        }
    )
    recovery_publisher = Publisher(recovery_ledger, recovery_dir)
    crashed_manifest = None
    try:
        recovery_publisher.publish(
            interrupt_after_render=lambda manifest: (_ for _ in ()).throw(
                SimulatedInterruption(manifest)
            )
        )
    except SimulatedInterruption as exc:
        crashed_manifest = exc.manifest

    recovered_manifests = Publisher(recovery_ledger, recovery_dir).recover()
    assert recovered_manifests, "recovery did not produce a commit"
    recovered = recovered_manifests[0]
    assert recovered["publication"] == crashed_manifest["publication"]
    assert recovered["evidence_hash"] == crashed_manifest["evidence_hash"]

    # Duplicate replay of the same revision after recovery is idempotent.
    duplicate = recovery_ledger.ingest(pre[0])
    assert duplicate["status"] == "duplicate", duplicate

    lookup = pub.write_locator_query(ledger, OUT / "locator-query.json")
    for publication in ledger.publications:
        for sample in ("A", "B", "C", "D"):
            matches = pub.lookup_locator(publication["locators"], sample=sample)
            assert len(matches) == 1, (publication["publication"], sample, matches)

    # Old version must remain queryable exactly as published.
    for sample, segment, index in (("A", 1, 0), ("B", 1, 1)):
        match = pub.lookup_locator(ledger.publications[0]["locators"], sample=sample)
        assert match[0]["segment"] == segment and match[0]["index_in_segment"] == index

    recovery_report = {
        "publication": recovered["publication"],
        "evidence_hash": recovered["evidence_hash"],
        "same_evidence": recovered["evidence_hash"] == crashed_manifest["evidence_hash"],
        "kml_sha256": recovered["kml_sha256"],
        "locators_sha256": recovered["locators_sha256"],
        "arrays": recovered["segments"],
        "duplicate_after_recovery": duplicate,
        "kml_before_crash_sha256": crashed_manifest["kml_sha256"],
        "locators_before_crash_sha256": crashed_manifest["locators_sha256"],
    }
    (OUT / "recovery.json").write_text(
        json.dumps(recovery_report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return ledger, manifest1, manifest2, recovered, lookup


if __name__ == "__main__":
    ledger, m1, m2, recovered, lookup = run()
    print(json.dumps({"publication_1": m1["publication"], "publication_2": m2["publication"], "recovered": recovered["publication"], "queries": len(lookup["queries"])}, ensure_ascii=False, indent=2))

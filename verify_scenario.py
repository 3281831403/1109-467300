"""Focused checks for GSB-1109 conflict, sign-off, and recovery invariants."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import inspection_publisher as pub
from inspection_publisher import Ledger, Publisher


BASE = Path(__file__).resolve().parent / "deliverables" / "verification"


def fresh(name):
    path = BASE / name
    if path.exists():
        shutil.rmtree(path)
    path.mkdir(parents=True)
    return Ledger(path / "ledger.jsonl", fsync=False)


def revision(msg_id, sample, field, number, value, **extra):
    message = {
        "msg_id": msg_id,
        "sample": sample,
        "field": field,
        "revision": number,
        "value": value,
    }
    message.update(extra)
    return message


def base_messages():
    return [
        revision("a-t", "A", "time", 1, "2026-12-05T14:30:00Z", segment=1, index_in_segment=0),
        revision("a-p", "A", "position", 1, [121.5, 31.2, 4.0]),
        revision("b-t", "B", "time", 1, "2026-12-05T14:30:00Z", segment=1, index_in_segment=1),
        revision("b-p", "B", "position", 1, [121.51, 31.21, 4.0]),
        revision("b-c", "B", "concentration", 1, 3.2),
        revision("c-t", "C", "time", 1, "2026-12-05T14:34:00Z", segment=2, index_in_segment=0),
        revision("c-c", "C", "concentration", 1, 5.5),
        revision("d-t", "D", "time", 1, "2026-12-05T14:40:00Z", segment=2, index_in_segment=1),
        revision("d-p", "D", "position", 1, [121.53, 31.23, 4.0]),
    ]


def watermark(ledger):
    return ledger.ingest_watermark(
        {
            "msg_id": "wm",
            "watermark_id": "shift",
            "as_of": "2026-12-05T15:00:00Z",
        }
    )


def main():
    BASE.mkdir(parents=True, exist_ok=True)
    checks = {}

    # 1. C is missing at the watermark.  Two different coordinates for the
    #    same revision must both go to review, and must not bridge the track.
    ledger = fresh("conflict")
    for message in base_messages():
        ledger.ingest(message)
    watermark(ledger)
    first = revision("c-p-x", "C", "position", 1, [121.52, 31.22, 4.0])
    second = revision("c-p-y", "C", "position", 1, [121.529, 31.229, 4.0])
    r1 = ledger.ingest(first)
    r2 = ledger.ingest(second)
    checks["conflict_statuses"] = [r1["status"], r2["status"]]
    checks["conflict_second_pending"] = r2["status"] == "pending_review"
    rows, excluded = pub.visible_rows(ledger)
    checks["conflict_c_excluded"] = any(item["sample"] == "C" for item in excluded)
    snapshot = pub.build_snapshot(ledger)
    checks["conflict_tracks"] = len(snapshot["segments"])
    checks["conflict_merged_early"] = len(snapshot["segments"]) == 1
    checks["conflict_c_locator"] = [
        row for row in snapshot["locators"] if row["sample"] == "C"
    ]

    # 2. B-only signoff remains independently publishable.
    ledger2 = fresh("b_only")
    for message in base_messages():
        ledger2.ingest(message)
    watermark(ledger2)
    correction = revision(
        "b-c-2", "B", "concentration", 2, 0.0,
        supersedes={"sample": "B", "revision": 1},
    )
    ledger2.ingest(correction)
    signoff = {
        "msg_id": "signoff-b",
        "signoff_id": "correct-B-only",
        "items": [{"sample": "B", "field": "concentration", "revision": 2, "confirmed": True}],
    }
    checks["b_signoff"] = ledger2.ingest_signoff(signoff)
    snap = pub.build_snapshot(ledger2)
    checks["b_only_publish"] = any(
        row["sample"] == "B" and row["concentration"] == "0.0" for row in snap["locators"]
    )

    # 3. Without a later C position there is no bridge; once C r1 arrives the
    #    point fills its own segment slot without moving D.
    ledger3 = fresh("no_bridge")
    for message in base_messages():
        ledger3.ingest(message)
    watermark(ledger3)
    before = pub.build_snapshot(ledger3)
    checks["no_bridge_before"] = (
        all(
            row["sample"] != "C" or row.get("status") in ("excluded", "missing_position")
            for row in before["locators"]
        )
        and all(row["sample"] != "C" for segment in before["segments"] for row in segment)
        and len(before["segments"]) == 2
    )
    ledger3.ingest(revision("c-p-old", "C", "position", 1, [121.52, 31.22, 4.0]))
    after = pub.build_snapshot(ledger3)
    checks["bridge_after"] = {
        "C": [row for row in after["locators"] if row["sample"] == "C"],
        "D": [row for row in after["locators"] if row["sample"] == "D"],
    }

    (BASE / "checks.json").write_text(
        json.dumps(checks, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(checks, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

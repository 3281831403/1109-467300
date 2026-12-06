"""Build the reproducible forensic fixture for the "last hour spike" ticket.

The ticket is data-led, so this script materialises the described artifacts
from scratch using the *real* Whisper implementation in this repository:

* two fine-layer disks (``fine-a.wsp`` = first look, ``fine-b.wsp`` = the
  later fine copy that already holds the backfilled sample);
* two coarse-layer disks (``coarse-a.wsp`` = before the backfill,
  ``coarse-b.wsp`` = after it);
* receipts, each with a finite legal ``now`` range, the original timestamps
  delivered and the value actually replayed;
* confirmed raw samples, including duplicate backup records of one sample
  and one sample known only as an integer range;
* a long sealed repeat recorded once as a value range plus a seal count;
* two observation windows that cross a full retention period and land on the
  same physical coarse slots.

All timestamps are anchored at ``BASE`` (2026-11-30 00:00:00 UTC), so the
fixture never depends on the wall clock.  Run this script once; it writes
``case.json`` next to the ``.wsp`` files under ``fixtures/``.
"""

from __future__ import annotations

import json
import os
import sys

import whisper

BASE = 1795996800  # 2026-11-30 00:00:00 UTC
HERE = os.path.dirname(os.path.abspath(__file__))
FIXTURE_DIR = os.path.join(HERE, "fixtures")

SERIES = {
    "aggregation": "max",
    "x_files_factor": 0.5,
    "archives": [
        {"step": 60, "points": 20},
        {"step": 300, "points": 36},
    ],
}

FINE_STEP = SERIES["archives"][0]["step"]
COARSE_STEP = SERIES["archives"][1]["step"]
FINE_RETENTION = FINE_STEP * SERIES["archives"][0]["points"]
COARSE_RETENTION = COARSE_STEP * SERIES["archives"][1]["points"]

SPIKE_TIME = BASE + 3 * 60          # minute 3, inside the BASE coarse bucket
SLOW_NEIGHBOUR = BASE + 16 * 60     # minute 16, another bucket
BUCKET = BASE                        # coarse bucket holding the spike


def create(path: str) -> None:
    if os.path.exists(path):
        os.unlink(path)
    whisper.create(
        path,
        [(a["step"], a["points"]) for a in SERIES["archives"]],
        xFilesFactor=SERIES["x_files_factor"],
        aggregationMethod=SERIES["aggregation"],
    )


def write_points(path: str, points, now: int) -> None:
    with open(path, "r+b", buffering=0) as handle:
        for timestamp, value in points:
            whisper.file_update(handle, float(value), int(timestamp), now=now)


def copy(src: str, dst: str) -> None:
    with open(src, "rb") as reader, open(dst, "wb") as writer:
        writer.write(reader.read())


def build() -> dict:
    os.makedirs(FIXTURE_DIR, exist_ok=True)
    paths = {
        "fine_a": os.path.join(FIXTURE_DIR, "fine-a.wsp"),
        "fine_b": os.path.join(FIXTURE_DIR, "fine-b.wsp"),
        "coarse_a": os.path.join(FIXTURE_DIR, "coarse-a.wsp"),
        "coarse_b": os.path.join(FIXTURE_DIR, "coarse-b.wsp"),
    }

    # ---- first look: two fine samples in the spike bucket ------------------
    # 2 of 5 slots are known, below the 0.5 xFilesFactor (3 needed), so the
    # coarse bucket is not propagated and stays empty.
    first_look = os.path.join(FIXTURE_DIR, "state-first-look.wsp")
    create(first_look)
    write_points(first_look, [(BASE, 10), (BASE + 60, 11)], now=BASE + 300)
    copy(first_look, paths["fine_a"])
    copy(first_look, paths["fine_b"])   # long-term duplicate of the same sampling
    copy(first_look, paths["coarse_a"])

    # ---- history A state: the backfill passes through the fine layer -------
    # The spike arrives while it is still inside the fine retention, becomes
    # the third known slot of the bucket and lets it propagate max = 90.
    fine_after = os.path.join(FIXTURE_DIR, "state-fine-after.wsp")
    create(fine_after)
    write_points(fine_after, [(BASE, 10), (BASE + 60, 11)], now=BASE + 300)
    write_points(fine_after, [(SPIKE_TIME, 90)], now=SPIKE_TIME + 61)
    write_points(fine_after, [(SLOW_NEIGHBOUR, 7)], now=SLOW_NEIGHBOUR + 61)
    copy(fine_after, paths["coarse_b"])

    # ---- history B state: the same spike goes straight into the coarse layer
    # The other legal `now` endpoint pushes the spike past the fine retention,
    # so whisper routes it directly into the coarse archive.  The coarse bytes
    # end up identical (same value, same slot); only the fine layer differs.
    coarse_direct = os.path.join(FIXTURE_DIR, "state-coarse-direct.wsp")
    create(coarse_direct)
    write_points(coarse_direct, [(BASE, 10), (BASE + 60, 11)], now=BASE + 300)
    write_points(coarse_direct, [(SPIKE_TIME, 90)], now=SPIKE_TIME + 1201)
    write_points(coarse_direct, [(SLOW_NEIGHBOUR, 7)], now=SLOW_NEIGHBOUR + 61)

    return paths


def case_description(paths: dict) -> dict:
    return {
        "id": "GSB1109-PERSONAL-62808-last-hour-spike",
        "series": SERIES,
        "snapshots": [
            {
                "id": "fine-first-look",
                "layer": "fine",
                "stage": 1,
                "now": BASE + 300,
                "role": "first look, fine layer only",
                "path": os.path.relpath(paths["fine_a"], HERE),
            },
            {
                "id": "fine-backfill",
                "layer": "fine",
                "stage": 1,
                "now": BASE + 300,
                "role": "duplicate backup of the first look",
                "path": os.path.relpath(paths["fine_b"], HERE),
            },
            {
                "id": "coarse-before",
                "layer": "coarse",
                "stage": 1,
                "now": BASE + 300,
                "role": "coarse layer before the backfill",
                "path": os.path.relpath(paths["coarse_a"], HERE),
            },
            {
                "id": "coarse-after",
                "layer": "coarse",
                "stage": 2,
                "now": SLOW_NEIGHBOUR + 61,
                "role": "coarse layer after the backfill",
                "path": os.path.relpath(paths["coarse_b"], HERE),
            },
        ],
        "receipts": [
            {
                "id": "R1-first-look",
                "stage": 1,
                "now_range": [BASE + 61, BASE + 300],
                "points": [
                    {"timestamp": BASE, "value": 10},
                    {"timestamp": BASE + 60, "value": 11},
                ],
            },
            {
                "id": "R2-backfill",
                "stage": 2,
                "now_range": [SPIKE_TIME + 61, SPIKE_TIME + FINE_RETENTION + 300],
                "points": [
                    {"timestamp": SPIKE_TIME, "value": 90},
                    {"timestamp": SLOW_NEIGHBOUR, "value": 7},
                ],
            },
        ],
        "confirmed_raw": [
            {"timestamp": SPIKE_TIME, "value": 90, "source": "phys-sample"},
            {"timestamp": SPIKE_TIME, "value": 90, "source": "backup-copy"},
            {"timestamp": BASE, "value": 10, "source": "phys-sample"},
            {"timestamp": BASE, "value": 10, "source": "backup-copy"},
            {"timestamp": SLOW_NEIGHBOUR, "value_range": [6, 8],
             "source": "range-sample"},
        ],
        "sealed_repeats": [
            {"source": "sealed-run-a", "start": BASE - 60 * 1000,
             "step": 60, "count": 1000, "value": 1},
            {"source": "sealed-run-b", "start": BASE - 60 * 1000 + 600,
             "step": 60, "count": 980, "value": 1},
        ],
        "recorded_valid_counts": [
            {"archive_index": 1, "interval": BUCKET, "known": 2, "stage": 1},
            {"archive_index": 1, "interval": BUCKET, "known": 3, "stage": 2},
        ],
        "source_types": [
            "empty",
            "direct_raw",
            "propagated_aggregate",
            "raw_sample_present",
            "stale_preserved",
        ],
        "claims": [
            {
                "id": "propagated-from-two-known",
                "archive_index": 1,
                "interval": BUCKET,
                "explanation": "propagated_aggregate",
                "recorded_known": 2,
                "observed": 90,
                "note": "first look claims the coarse bucket was propagated "
                        "although only 2 of 5 slots were known",
            },
            {
                "id": "final-value-alone-confirms-raw",
                "archive_index": 1,
                "interval": BUCKET,
                "explanation": "final_value_confirms_raw",
                "recorded_known": 3,
                "observed": 90,
                "note": "the final coarse value 90 is identical under both "
                        "histories, so it cannot by itself confirm the spike "
                        "was captured raw",
            },
        ],
        "checks": [
            {"snapshot": "fine-first-look", "step": 60, "interval": BASE},
            {"snapshot": "fine-first-look", "step": 60, "interval": BASE + 60},
            {"snapshot": "fine-backfill", "step": 60, "interval": BASE},
            {"snapshot": "coarse-before", "step": 300, "interval": BUCKET,
             "records_only": True},
            {"snapshot": "coarse-after", "step": 300, "interval": BUCKET,
             "records_only": True},
        ],
        "observation_windows": [
            {
                "archive_index": 1,
                "windows": [
                    {"from": BASE + 300, "until": BASE + 3300},
                    {"from": BASE + 300 + COARSE_RETENTION,
                     "until": BASE + 3300 + COARSE_RETENTION},
                ],
            }
        ],
    }


def main() -> None:
    paths = build()
    case = case_description(paths)
    case_path = os.path.join(FIXTURE_DIR, "case.json")
    with open(case_path, "w", encoding="utf-8") as handle:
        json.dump(case, handle, indent=2, ensure_ascii=False)
    print("fixtures written to %s" % FIXTURE_DIR)


if __name__ == "__main__":
    sys.exit(main())

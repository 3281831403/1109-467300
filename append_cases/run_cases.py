#!/usr/bin/env python3
"""Run every canonical append-planning case under ``append_cases/``.

For each case directory containing ``sealed.toml`` and ``approvals.json`` the
runner computes the minimal append, writes ``reports/<case>.report.json``
and materializes ``reports/<case>.augmented.toml``.  It prints the exact
appended bytes, re-parsed object locations and the first failed approval
constraint for each small piece.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from tomli_w.append import plan_append  # noqa: E402


def main() -> int:
    cases_dir = Path(__file__).resolve().parent
    reports_dir = cases_dir / "reports"
    reports_dir.mkdir(exist_ok=True)
    summary: list[dict] = []

    for case_dir in sorted(p for p in cases_dir.iterdir() if p.is_dir()):
        toml_path = case_dir / "sealed.toml"
        approvals_path = case_dir / "approvals.json"
        if not toml_path.is_file() or not approvals_path.is_file():
            continue
        original = toml_path.read_bytes()
        approvals = json.loads(approvals_path.read_text(encoding="utf-8"))
        report = plan_append(original, approvals)
        data = report.to_dict()
        (reports_dir / f"{case_dir.name}.report.json").write_text(
            json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        augmented = original + report.patch.encode("utf-8")
        (reports_dir / f"{case_dir.name}.augmented.toml").write_bytes(augmented)

        first = data["first_failure"]
        summary.append(
            {
                "case": case_dir.name,
                "status": data["status"],
                "ok": data["ok"],
                "original_bytes": data["original_bytes"],
                "appended_bytes": data["appended_bytes"],
                "parse_ok": data["parse_ok"],
                "blocks": len(data["blocks"]),
                "first_failure": None
                if first is None
                else {"item_id": first["item_id"], "code": first["code"]},
            }
        )
        print(f"== {case_dir.name}")
        print(f"   status={data['status']} ok={data['ok']} "
              f"original={data['original_bytes']}B appended={data['appended_bytes']}B "
              f"blocks={len(data['blocks'])} parse={data['parse_ok']}")
        if data["patch"]:
            print("   --- patch begin ---")
            for line in data["patch"].splitlines():
                print(f"   | {line}")
            print("   --- patch end ---")
        if first is not None:
            print(
                f"   first_failure: [{first['code']}] "
                f"{first['item_id']}: {first['message']}"
            )
        for item_id, entries in data["locations"].items():
            for entry in entries:
                print(f"   location {item_id} -> {entry['toml_path']} "
                      f"verified={entry['verified']} fields={sorted(entry['fields'])}")

    (reports_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print("\n== summary ==")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

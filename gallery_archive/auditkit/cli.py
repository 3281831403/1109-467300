"""Command line entry point.

Usage (from the workspace root)::

    .venv/bin/python -m gallery_archive.auditkit.cli audit gallery_archive/packs/series_d
    .venv/bin/python -m gallery_archive.auditkit.cli all gallery_archive/packs
    .venv/bin/python -m gallery_archive.build_packs
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .reconcile import audit_pack
from .render import render_combined_report, render_pack_markdown, write_json


def _audit_one(pack_dir: Path) -> None:
    audit = audit_pack(pack_dir)
    markdown = render_pack_markdown(audit)
    (pack_dir / "LEDGER.md").write_text(markdown, encoding="utf-8")
    write_json(audit, str(pack_dir / "ledger.json"))
    print(f"[audit] {audit.case_id}: {len(audit.receipts)} receipts, "
          f"{len(audit.physical_groups)} fingerprint groups, "
          f"{len(audit.cycles)} cycle(s) -> {pack_dir/'LEDGER.md'}")
    for check in audit.checks:
        mark = "PASS" if check["ok"] else "FAIL"
        print(f"    [{mark}] {check['id']}: {check['detail']}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Gallery XMP provenance ledger")
    sub = parser.add_subparsers(dest="command", required=True)

    audit_parser = sub.add_parser("audit", help="Audit one pack directory")
    audit_parser.add_argument("pack_dir", type=Path)

    all_parser = sub.add_parser("all", help="Audit every pack with manifest.json under a root")
    all_parser.add_argument("packs_root", type=Path, nargs="?", default=Path("gallery_archive/packs"))

    args = parser.parse_args(argv)

    if args.command == "audit":
        _audit_one(args.pack_dir)
        return 0

    packs_root: Path = args.packs_root
    pack_dirs = sorted(p.parent for p in packs_root.glob("*/manifest.json"))
    if not pack_dirs:
        print(f"No packs with manifest.json found under {packs_root}", file=sys.stderr)
        return 1
    audits = []
    for pack_dir in pack_dirs:
        audit = audit_pack(pack_dir)
        (pack_dir / "LEDGER.md").write_text(render_pack_markdown(audit), encoding="utf-8")
        write_json(audit, str(pack_dir / "ledger.json"))
        audits.append(audit)
        print(f"[audit] {audit.case_id}: {len(audit.receipts)} receipts, "
              f"{len(audit.physical_groups)} groups, {len(audit.cycles)} cycle(s)")
        for check in audit.checks:
            print(f"    [{'PASS' if check['ok'] else 'FAIL'}] {check['id']}")

    report = render_combined_report(audits)
    report_path = packs_root.parent / "REPORT.md"
    report_path.write_text(report, encoding="utf-8")
    print(f"[report] combined report -> {report_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

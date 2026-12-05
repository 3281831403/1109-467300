"""Render the re-checkable sign-off allocation report.

Outputs for each candidate scenario:

* a JSON report with every receipt, its status and, for each actual
  allocation, the original mail file, MIME path, on-disk encoding location and
  both digest bases;
* a Markdown review table separating allocations, conflicts and items still
  awaiting proof;
* extracted evidence bytes (decoded content and exact representation) so a
  reviewer can recompute the hashes without the library.

Earlier signings are preserved: history snapshots are written once and never
overwritten, and an append-only ledger records every allocation event.
"""

import json
from pathlib import Path

from audit.allocation import ALLOCATED, CONFLICT, UNPROVEN, run_audit
from audit.hashing import sha256_hex
from audit.index_mail import index_all, physical_key

ROOT = Path(__file__).resolve().parents[1]

SCENARIOS = ("baseline", "a_outer_only")


def _safe_name(value):
    """Turn a file/path string into a safe evidence file stem."""
    return (
        value.replace("/", "_")
        .replace(".", "-")
        .replace("<", "")
        .replace(">", "")
    )


def _write_evidence(occurrences, evidence_dir, root):
    """Dump content and representation bytes for every occurrence.

    Args:
        occurrences (list[dict]): indexed attachment occurrences.
        evidence_dir (Path): directory to write evidence files into.
        root (Path): package root for relative path references.

    Returns:
        dict: physical key -> evidence file reference and re-hashed digests.
    """
    evidence_dir.mkdir(parents=True, exist_ok=True)
    manifest = {}
    for occurrence in occurrences:
        stem = "_".join(
            [
                _safe_name(occurrence["source_file"]),
                _safe_name(occurrence["message_id"]),
                occurrence["mime_path"].replace(".", "-"),
            ]
        )
        content_path = evidence_dir / f"{stem}.content.bin"
        representation_path = evidence_dir / f"{stem}.representation.txt"
        content_path.write_bytes(occurrence["content_bytes"])
        representation_path.write_bytes(occurrence["representation_bytes"])
        manifest[json.dumps(physical_key(occurrence))] = {
            "content_evidence": str(content_path.relative_to(root)),
            "representation_evidence": str(
                representation_path.relative_to(root)
            ),
            "rehashed_content": sha256_hex(occurrence["content_bytes"]),
            "rehashed_representation": sha256_hex(
                occurrence["representation_bytes"]
            ),
        }
    return manifest


def _occurrence_detail(occurrences):
    """Index full occurrence detail by physical key for report embedding."""
    detail = {}
    for occurrence in occurrences:
        detail[json.dumps(physical_key(occurrence))] = {
            "source_file": occurrence["source_file"],
            "message_id": occurrence["message_id"],
            "mime_path": occurrence["mime_path"],
            "filename": occurrence["filename"],
            "content_type": occurrence["content_type"],
            "transfer_encoding": occurrence["transfer_encoding"],
            "encoding_location": occurrence["encoding_location"],
            "digests": occurrence["digests"],
        }
    return detail


def _markdown(result):
    """Render a Markdown review table for one scenario.

    Args:
        result (dict): the audit result dictionary.

    Returns:
        str: Markdown document text.
    """
    lines = [
        f"# Sign-off allocation — scenario `{result['scenario']}`",
        "",
        "## Batch summary",
        "",
        "| Batch | Receipts | Status | Allocated occurrence |",
        "| ----- | -------- | ------ | -------------------- |",
    ]
    for summary in result["batch_summaries"]:
        chosen = summary["chosen_occurrence"]
        if chosen:
            location = f"{chosen['source_file']} {chosen['mime_path']}"
        else:
            location = "—"
        lines.append(
            f"| {summary['sign_batch']} | {', '.join(summary['receipts'])} "
            f"| {summary['status']} | {location} |"
        )

    lines += [
        "",
        "## Receipt detail",
        "",
        "| Receipt | Batch | Basis | Digest passes alone | Status | "
        "Source file | MIME path |",
        "| ------- | ----- | ----- | ------------------- | ------ | "
        "----------- | --------- |",
    ]
    for report in result["receipt_reports"]:
        allocation = report["allocation"]
        source = allocation["source_file"] if allocation else "—"
        path = allocation["mime_path"] if allocation else "—"
        lines.append(
            f"| {report['receipt_id']} | {report['sign_batch']} "
            f"| {report['basis']} | {report['individual_digest_pass']} "
            f"| {report['status']} | {source} | {path} |"
        )

    conflicts = [
        report
        for report in result["receipt_reports"]
        if report["status"] == CONFLICT
    ]
    if conflicts:
        lines += ["", "## Conflict detail", ""]
        for report in conflicts:
            lines.append(
                f"- {report['receipt_id']}: verifies against "
                f"{len(report['matching_occurrences'])} candidate(s) but no "
                "single attachment serves the whole batch"
            )

    unproven = [
        report
        for report in result["receipt_reports"]
        if report["status"] == UNPROVEN
    ]
    if unproven:
        lines += ["", "## Awaiting proof", ""]
        for report in unproven:
            lines.append(f"- {report['receipt_id']} ({report['basis']}):")
            for reason in report["rejected_candidate_reasons"]:
                lines.append(f"  - {reason}")

    if result["reuse_findings"]:
        lines += ["", "## Unauthorised reuse", ""]
        for finding in result["reuse_findings"]:
            shared = finding["shared_occurrence"]
            lines.append(
                f"- batches {finding['batches']} both take "
                f"{shared['source_file']} {shared['mime_path']}: "
                f"{finding['reason']}"
            )
    lines.append("")
    return "\n".join(lines)


def _append_history(history_dir, ledger_path, scenario, result):
    """Write an immutable history snapshot and append the ledger.

    The snapshot is written once and never overwritten, and the append-only
    ledger skips an event it already recorded, so re-running the audit keeps
    the earlier sign history rather than duplicating it.

    Args:
        history_dir (Path): directory holding snapshots and the ledger.
        ledger_path (Path): append-only JSONL ledger path.
        scenario (str): candidate scenario name.
        result (dict): the audit result dictionary.
    """
    history_dir.mkdir(parents=True, exist_ok=True)
    snapshot = history_dir / f"snapshot_{scenario}.json"
    if not snapshot.exists():
        snapshot.write_text(json.dumps(result, indent=2) + "\n")

    existing = set()
    if ledger_path.exists():
        for line in ledger_path.read_text().splitlines():
            if line.strip():
                existing.add(line)

    with ledger_path.open("a", encoding="utf-8") as handle:
        for summary in result["batch_summaries"]:
            if summary["status"] != ALLOCATED:
                continue
            event = {
                "scenario": scenario,
                "sign_batch": summary["sign_batch"],
                "chosen_occurrence": summary["chosen_occurrence"],
            }
            line = json.dumps(event, sort_keys=True)
            if line not in existing:
                handle.write(line + "\n")
                existing.add(line)


def build_reports(root=ROOT):
    """Generate evidence, per-scenario reports and the history ledger.

    Args:
        root (Path): package root containing ``mail``, ``receipts`` and
            ``tables`` and receiving the ``audit`` output directory.

    Returns:
        list[Path]: the Markdown report files written.
    """
    root = Path(root)
    mail_dir = root / "mail"
    receipt_dir = root / "receipts"
    table_dir = root / "tables"
    report_dir = root / "audit" / "reports"
    evidence_dir = report_dir / "evidence"
    history_dir = root / "audit" / "history"
    ledger_path = history_dir / "ledger.jsonl"

    occurrences = index_all(sorted(mail_dir.glob("*.eml")))
    evidence_manifest = _write_evidence(occurrences, evidence_dir, root)
    detail = _occurrence_detail(occurrences)

    report_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for scenario in SCENARIOS:
        result = run_audit(mail_dir, receipt_dir, table_dir, scenario)
        result["occurrence_detail"] = detail
        result["evidence_manifest"] = evidence_manifest

        json_path = report_dir / f"allocation_{scenario}.json"
        md_path = report_dir / f"allocation_{scenario}.md"
        json_path.write_text(json.dumps(result, indent=2) + "\n")
        md_path.write_text(_markdown(result))
        written.append(md_path)
        _append_history(history_dir, ledger_path, scenario, result)
    return written


if __name__ == "__main__":
    for path in build_reports():
        print(path.relative_to(ROOT))

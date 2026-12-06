"""Render the forensic report for the preserved fixture.

Usage::

    python report.py            # writes REPORT.md and report.json
    python report.py --print    # writes nothing, prints the report

The report is generated from :mod:`whisper_forensics`, not typed by hand,
so every number in it can be reproduced by re-running the engine.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile

import whisper_forensics as forensics

HERE = os.path.dirname(os.path.abspath(__file__))
CASE_PATH = os.path.join(HERE, "fixtures", "case.json")
REPORT_JSON = os.path.join(HERE, "report.json")
REPORT_MD = os.path.join(HERE, "REPORT.md")


def _fmt_range(value):
    if value is None:
        return "n/a"
    low, high = value
    if low == high:
        return "%.0f" % low
    return "%.0f..%.0f" % (low, high)


def build_report(case: dict) -> dict:
    scratch = tempfile.mkdtemp(prefix="whisper-forensics-report-")
    try:
        return forensics.analyze_case(case, workdir=scratch)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def render_markdown(report: dict, case: dict) -> str:
    lines = []
    lines.append("# Last-hour spike: archive provenance report")
    lines.append("")
    lines.append("Series: `%s` aggregation, xFilesFactor `%.2f`, archives %s."
                 % (
                     report["series"]["aggregation"],
                     report["series"]["x_files_factor"],
                     ", ".join(
                         "%ds/%d" % (a["step"], a["points"])
                         for a in report["series"]["archives"]
                     ),
                 ))
    lines.append("")
    lines.append("## Snapshots")
    lines.append("")
    lines.append("| id | layer | role | now | step-60 live | step-300 live |")
    lines.append("|---|---|---|---|---|---|")
    for snapshot in report["snapshots"]:
        per_step = {a["step"]: a["live_points"] for a in snapshot["archives"]}
        lines.append("| %s | %s | %s | %d | %d | %d |" % (
            snapshot["id"], snapshot["layer"], snapshot["role"],
            snapshot["now"], per_step.get(60, 0), per_step.get(300, 0),
        ))
    lines.append("")
    lines.append("## Source types")
    lines.append("")
    lines.append("| snapshot | layer | step | interval | value | explanations |")
    lines.append("|---|---|---|---|---|---|")
    for row in report["point_provenance"]:
        explanations = "; ".join(
            e["kind"] + (
                " (%d known)" % e["detail"]["known_count"]
                if "known_count" in e["detail"] else ""
            )
            for e in row["explanations"]
        )
        lines.append("| %s | %s | %d | %d | %.0f | %s |" % (
            row["snapshot"], row["layer"], row["step"], row["timestamp"],
            row["value"], explanations,
        ))
    lines.append("")
    lines.append("## First-look gate")
    lines.append("")
    lines.append("The first look exposes only the fine layer, so the coarse "
                 "bucket's valid count is counted from the fine slots alone.")
    lines.append("")
    lines.append("| bucket | total slots | required | visible first look | "
                 "visible after backfill |")
    lines.append("|---|---|---|---|---|")
    for row in report["gate_table"]:
        lines.append("| %d | %d | %d | %d | %d |" % (
            row["interval"], row["total_slots"], row["required_known"],
            row["first_look_known"], row["after_known"],
        ))
    lines.append("")
    lines.append("## Small value ranges")
    lines.append("")
    lines.append("| interval | recorded range | observed | verdict |")
    lines.append("|---|---|---|---|")
    for note in report["small_ranges"]:
        lines.append("| %d | %s | %.0f | %s |" % (
            note["interval"], _fmt_range(note["recorded_range"]),
            note["observed"], note["verdict"],
        ))
    lines.append("")
    lines.append("## Write histories")
    lines.append("")
    lines.append("| variant | fits snapshots | reason |")
    lines.append("|---|---|---|")
    for history in report["histories"]:
        lines.append("| %d | %s | %s |" % (
            history["variant"],
            "yes" if history["consistent"] else "no",
            history.get("reason") or
            ("" if history["consistent"] else json.dumps(history["differences"])),
        ))
    lines.append("")
    for history in report["histories"]:
        if not history["consistent"]:
            continue
        lines.append("History %d:" % history["variant"])
        for choice in history["choices"]:
            lines.append("- `%s` at %d routes to step %d under now=%d "
                         "(legal now range %d..%d)." % (
                             choice["receipt_id"], choice["timestamp"],
                             choice["archive_index"], choice["now"],
                             choice["now_low"], choice["now_high"],
                         ))
        lines.append("")
    lines.append("## Confirmed raw peak")
    lines.append("")
    peak = report["confirmed_peak"]
    lines.append("- interval `%d`, value `%s`, exact: `%s`, source `%s`."
                 % (peak["timestamp"], _fmt_range(peak["value_range"]),
                    peak["exact"], peak["source"]))
    lines.append("- duplicate backup records collapsed: `%d`."
                 % peak["duplicates_collapsed"])
    lines.append("")
    lines.append("## Written cells")
    lines.append("")
    lines.append("A cell is listed only when its bytes actually changed.")
    lines.append("")
    lines.append("| step | slot | histories | receipt | before | after |")
    lines.append("|---|---|---|---|---|---|")
    for cell in report["written_cells"]:
        seen = set()
        for entry in cell["entries"]:
            key = (entry["history"], entry["stage"],
                   entry["before"]["timestamp"], entry["before"]["value"],
                   entry["after"]["timestamp"], entry["after"]["value"])
            if key in seen:
                continue
            seen.add(key)
            lines.append("| %d | %d | %d | %s | %s | %s |" % (
                cell["step"], cell["slot"], entry["history"],
                ",".join(entry["receipts"]),
                "%d/%.0f" % (entry["before"]["timestamp"], entry["before"]["value"]),
                "%d/%.0f" % (entry["after"]["timestamp"], entry["after"]["value"]),
            ))
    lines.append("")
    lines.append("## Claims")
    lines.append("")
    for claim in report["claims"]:
        lines.append("- `%s`: **%s**%s" % (
            claim["claim"]["id"], claim["status"],
            (" -- " + claim["reason"]) if claim.get("reason") else "",
        ))
    lines.append("")
    lines.append("## Distinguishing follow-up")
    lines.append("")
    query = report["distinguishing_query"]
    if query is None:
        lines.append("No surviving history pair needs separating.")
    else:
        lines.append("- Fetch step `%d` at interval `%d`."
                     % (query["step"], query["interval"]))
        predictions = query["history_predictions"]
        lines.append("- History %d predicts value `%s`."
                     % (predictions[0]["history"],
                        _fmt_range([predictions[0]["value"]] * 2
                                   if predictions[0]["value"] is not None
                                   else None)))
        lines.append("- History %d predicts value `%s`."
                     % (predictions[1]["history"],
                        _fmt_range([predictions[1]["value"]] * 2
                                   if predictions[1]["value"] is not None
                                   else None)))
        lines.append("- Discriminator: %s." % query["discriminator"])
    lines.append("")
    lines.append("## Wrap-around alias")
    lines.append("")
    for entry in report["wrap_alias"]:
        lines.append("- step `%d`, %d slots over %d s; windows `%s`."
                     % (entry["step"], entry["points"], entry["step"] * entry["points"],
                        entry["windows"]))
        for collision in entry["collisions"]:
            lines.append("  - slots `%d..%d` shared; example `%s`."
                         % (collision["slot"], collision["slot"],
                            collision["example_intervals"]))
    lines.append("")
    lines.append("## Sealed repeats")
    lines.append("")
    summary = report["sealed_repeat_summary"]
    lines.append("- distinct intervals: `%d`; sum bounds `%s`; value bounds `%s`."
                 % (summary["distinct_intervals"],
                    _fmt_range(summary["sum_bounds"]),
                    _fmt_range(summary["value_bounds"])))
    lines.append("- computed by an endpoint sweep over %d sealed records; no "
                 "per-second volume was materialised." % len(case["sealed_repeats"]))
    lines.append("")
    lines.append("## Warnings")
    lines.append("")
    for warning in report["warnings"]:
        lines.append("- " + warning)
    lines.append("")
    return "\n".join(lines)


def main(argv):
    case = forensics.load_case(CASE_PATH)
    report = build_report(case)
    text = render_markdown(report, case)
    if "--print" in argv:
        print(text)
        return 0
    with open(REPORT_JSON, "w", encoding="utf-8") as handle:
        json.dump(report, handle, indent=2, ensure_ascii=False, sort_keys=True)
    with open(REPORT_MD, "w", encoding="utf-8") as handle:
        handle.write(text)
    print("wrote %s and %s" % (REPORT_JSON, REPORT_MD))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

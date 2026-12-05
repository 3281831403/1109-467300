"""Command line entry point: ``python -m ocpp.contrib.metering``."""
import argparse
import json
import sys
from typing import Any, Dict, List

from ocpp.contrib.metering import load_archive
from ocpp.contrib.metering.engine import reconcile


def _line(text: str = "") -> None:
    print(text)


def render_text(report: Dict[str, Any]) -> str:
    lines: List[str] = []

    def emit(text: str = "") -> None:
        lines.append(text)

    emit(f"Station {report['station_id']} - local meter reconciliation")
    emit("=" * 64)
    emit(f"Booked energy (cumulative register growth only): "
         f"{report['known_energy_wh']:.3f} Wh")
    if report["station_max_wh"] is None:
        emit("Station total band: minimum "
             f"{report['station_min_wh']:.3f} Wh, maximum open (no group cap)")
    else:
        emit(f"Station total band: {report['station_min_wh']:.3f} Wh .. "
             f"{report['station_max_wh']:.3f} Wh "
             "(group cap bounds the whole station, not a sum of per-vehicle "
             "maxima)")
    emit(f"Duplicate physical samples dropped: {report['duplicates_dropped']}")
    emit(f"Instantaneous readings excluded from billing: "
         f"{report['instantaneous_dropped']}")
    counts = report.get("reading_counts", {})
    emit(
        f"Ingested samples - total register: "
        f"{counts.get('total_energy', 0)}, "
        f"per-phase register: {counts.get('phase_energy', 0)}, "
        f"instantaneous: {counts.get('instantaneous', 0)}, "
        f"other: {counts.get('other', 0)}")

    for cap in report["group_caps"]:
        emit(f"Group cap {cap['window_start']} .. {cap['window_end']}: "
             f"{cap['energy_cap_wh']:.3f} Wh - {cap['note']}")

    for session in report["sessions"]:
        emit("")
        emit(f"Session {session['session_id']} (connector "
             f"{session['connector_id']})")
        emit("-" * 64)
        emit("Ledger (only cumulative Energy.Active.Import.Register growth):")
        for entry in session["ledger"]:
            delta = entry["delta_wh"]
            delta_text = "n/a" if delta is None else f"{delta:+.3f} Wh"
            emit(f"  {entry['timestamp']}  {entry['source']:<11} "
                 f"frame={entry['frame_id']:<12} "
                 f"meter={entry['meter_serial']:<10} "
                 f"register={entry['register_wh']:>10.3f} Wh  "
                 f"delta={delta_text:>12}  {entry['note']}")
        emit(f"Booked for this session: {session['billed_energy_wh']:.3f} Wh")
        if session["gap_min_wh"] or session["gap_max_wh"] is not None:
            max_text = ("open" if session["gap_max_wh"] is None
                        else f"{session['gap_max_wh']:.3f} Wh")
            emit(f"Unconfirmed swap gap band: {session['gap_min_wh']:.3f} Wh "
                 f".. {max_text}")

        if session["phase_checks"]:
            emit("Total/phase cross checks (never billed):")
            for check in session["phase_checks"]:
                total = "n/a" if check["total_wh"] is None \
                    else f"{check['total_wh']:.3f}"
                emit(f"  {check['timestamp']}  status={check['status']:<15} "
                     f"total={total:>10} Wh  "
                     f"phase_sum={check['phase_sum_wh']:.3f} Wh "
                     f"phases={','.join(check['phases'])} - {check['detail']}")

        for warning in session["warnings"]:
            emit(f"  ! {warning}")

    emit("")
    emit("Minute summary (original sampling time boundaries preserved):")
    emit("-" * 64)
    for bucket in report["minute_summary"]:
        emit(f"  {bucket['minute_start']}  window {bucket['window_start']} .. "
             f"{bucket['window_end']}  +{bucket['delta_wh']:.3f} Wh  "
             f"sources={','.join(bucket['sources'])}")

    if report["warnings"]:
        emit("")
        emit("Frame warnings:")
        for warning in report["warnings"]:
            emit(f"  ! {warning}")

    return "\n".join(lines)


def main(argv: List[str] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Recompute charging records across an OCPP 1.6/2.0.1 "
                    "meter swap using local message samples.")
    parser.add_argument("--maintenance", required=True,
                        help="path to the maintenance book JSON")
    parser.add_argument("--frames", required=True, nargs="+",
                        help="one or more OCPP frame sample JSON files "
                             "(v1.6 and v2.0.1 may be mixed)")
    parser.add_argument("--caps",
                        help="optional archive file with station-wide energy "
                             "caps")
    parser.add_argument("--out", help="write JSON report to this path")
    parser.add_argument("--format", choices=("text", "json"), default="text")
    args = parser.parse_args(argv)

    book, frame_docs, group_caps = load_archive(
        args.maintenance, args.frames, args.caps)
    report = reconcile(book, frame_docs, group_caps).to_dict()

    if args.out:
        with open(args.out, "w", encoding="utf-8") as handle:
            json.dump(report, handle, indent=2, ensure_ascii=False)
            handle.write("\n")

    if args.format == "json":
        _line(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        _line(render_text(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())

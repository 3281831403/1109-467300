"""Command line entry point for archived LL-HLS switch-over reconstruction."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from forensics.reconstruct import CaseError, analyze_case, analyze_preload


def _print_case(result: dict) -> None:
    print(f"case: {result['case_id']}")
    print(f"verdict: {result['verdict']}")
    print()
    for target in result["targets"]:
        timing = target["timing"]
        bracket = timing["publication_bracket"]
        access = timing["access_window"]
        print(
            f"target {target['id']} ({target['camera']} epoch={target['epoch']} "
            f"msn={target['msn']} part={target['part']})"
        )
        print(f"  confirmed pullable: {timing['confirmed_pullable']}")
        print(f"  reopenable URI: {timing['pullable_uri']}")
        print(
            "  publication bracket: "
            f"after {bracket['strictly_after_utc']} through {bracket['through_utc']}"
        )
        print(
            "  proven access window: "
            f"{access['earliest_proven_utc']} .. {access['latest_proven_utc']}"
        )
        print(
            "  next archived absence after last declaration: "
            f"{timing['next_absence_after_last_declaration_utc']}"
        )
        if target["counterparts"]:
            print("  same-numbered counterparts (distinct objects):")
            for counterpart in target["counterparts"]:
                print(
                    f"    {counterpart['camera']} msn={counterpart['msn']} "
                    f"part={counterpart['part']} same_msn={counterpart['same_media_number']}"
                )
        print("  declarations:")
        for declaration in target["declarations"]:
            print(
                f"    {declaration['captured_at_utc']} {declaration['uri']} "
                f"pullable={declaration['pullable']} "
                f"program={declaration['program_date_time_utc']} "
                f"aligned={declaration['program_aligned']}"
            )
        print("  reports:")
        for report in target["reports"]:
            print(
                f"    {report['captured_at_utc']} from {report['declaring_camera']} "
                f"LAST-MSN={report['last_msn']} LAST-PART={report['last_part']} "
                f"supports={report['supports_target']} "
                f"({report['reason'] or 'supports'})"
            )
        print()
    for timeline in result["timelines"]:
        print(f"timeline: {timeline['name']}")
        print(f"  fits because: {timeline['fits_because']}")
        for step in timeline["timeline"]:
            print(f"  - {step}")
        print()
    for camera, audit in result.get("program_audit", {}).items():
        print(
            f"program audit ({camera}): "
            f"all aligned parts declared={audit['all_confirmable_parts_have_declaration']}"
        )
        for piece in audit["parts"]:
            if not piece["has_pullable_declaration"]:
                print(
                    f"  missing declaration: msn={piece['msn']} "
                    f"part={piece['part']} program={piece['program_date_time_utc']}"
                )
        print()
    if result["retrieve"]:
        retrieve = result["retrieve"]
        print("retrieve the missing old manifest:")
        print(f"  camera: {retrieve['camera']}")
        upper = "at or before" if retrieve["upper_inclusive"] else "strictly before"
        print(
            f"  window: after {retrieve['strictly_after_utc']} "
            f"{upper} {retrieve['through_utc']}"
        )
        print(f"  what: {retrieve['what']}")
        print(f"  why: {retrieve['why']}")


def _print_preload(result: dict) -> None:
    print(f"manifest: {result['manifest']}")
    print(f"has preload hint: {result['has_preload_hint']}")
    print(f"has rendition report: {result.get('has_rendition_report')}")
    print(f"hint URI: {result.get('hint_uri')}")
    print(f"declared part URIs: {result.get('declared_part_uris')}")
    print(f"hint confirmed pullable: {result.get('hint_confirmed_pullable')}")
    print(f"any confirmed pullable declaration: {result.get('any_confirmed_pullable')}")
    print(f"reason: {result.get('reason')}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Reconstruct LL-HLS switch-over timing from archived playlists."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    case_parser = subparsers.add_parser("analyze", help="analyze a switch case")
    case_parser.add_argument("case", type=Path, help="case JSON file")
    case_parser.add_argument("--json", action="store_true", help="emit full JSON")

    preload_parser = subparsers.add_parser(
        "preload", help="check whether a preload hint is a declaration"
    )
    preload_parser.add_argument("manifest", type=Path, help="LL-HLS media playlist")
    preload_parser.add_argument("--json", action="store_true", help="emit full JSON")

    args = parser.parse_args(argv)
    try:
        if args.command == "analyze":
            result = analyze_case(args.case.resolve())
            if args.json:
                print(json.dumps(result, ensure_ascii=False, indent=2))
            else:
                _print_case(result)
        else:
            result = analyze_preload(args.manifest.resolve())
            if args.json:
                print(json.dumps(result, ensure_ascii=False, indent=2))
            else:
                _print_preload(result)
    except CaseError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

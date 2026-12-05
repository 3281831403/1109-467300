"""Reconstruct LL-HLS switch-over timing from archived playlist snapshots.

The module deliberately keeps two kinds of evidence apart:

* a playlist declaration, which lists a part URI and can therefore be reopened;
* a rendition report, which only states where the peer said it was when the
  declaring playlist was captured, and carries no part URI.

A report can tighten a publication bound.  It cannot confirm that the desk had
a reopenable declaration.  Media sequence numbers are scoped by camera and
epoch so a report from before a sequence reset can never support a new part.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

import m3u8


class CaseError(ValueError):
    pass


def parse_utc(value: str) -> datetime:
    if not isinstance(value, str):
        raise CaseError(f"expected an ISO-8601 UTC time, got {value!r}")
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        raise CaseError(f"time lacks a UTC offset: {value!r}")
    return parsed.astimezone(timezone.utc)


def format_utc(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace(
        "+00:00", "Z"
    )


def _truthy_gap(value: Any) -> bool:
    return str(value).upper() == "YES" if value is not None else False


@dataclass
class Part:
    uri: str | None
    msn: int
    index: int
    duration: float | None
    program_date_time: datetime | None
    gap: bool


@dataclass
class Report:
    uri: str | None
    last_msn: int | None
    last_part: int | None
    peer: str | None
    epoch: str | None
    epoch_binding: str


@dataclass
class Snapshot:
    camera: str
    snapshot_id: str
    captured_at: datetime
    epoch: str
    manifest: Path
    media_sequence: int | None
    discontinuity_sequence: int | None
    parts: dict[tuple[int, int], Part] = field(default_factory=dict)
    reports: list[Report] = field(default_factory=list)


@dataclass
class Target:
    target_id: str
    label: str
    camera: str
    epoch: str
    msn: int
    part: int
    program_time: datetime | None = None
    counterparts: dict[str, dict[str, Any]] = field(default_factory=dict)


def _load_manifest(path: Path) -> m3u8.M3U8:
    if not path.exists():
        raise CaseError(f"manifest not found: {path}")
    return m3u8.loads(path.read_text(encoding="utf-8"), uri=path.as_uri())


def _parts_for_manifest(obj: m3u8.M3U8) -> dict[tuple[int, int], Part]:
    """Index parts by (segment media sequence, part index).

    Segment media sequences come from the playlist's media sequence offset, not
    from a URI name or from another camera's numbering.  Program times are
    reconstructed from an explicit segment program-date-time plus each part's
    duration; this avoids trusting the parser's running clock across part tags.
    """
    result: dict[tuple[int, int], Part] = {}
    running_program_time: datetime | None = None
    for segment in obj.segments:
        if segment.program_date_time is not None:
            running_program_time = segment.program_date_time
        segment_start = running_program_time
        part_clock = segment_start
        for index, part in enumerate(segment.parts):
            gap = _truthy_gap(part.gap) or _truthy_gap(segment.gap_tag)
            result[(segment.media_sequence, index)] = Part(
                uri=part.uri,
                msn=segment.media_sequence,
                index=index,
                duration=part.duration,
                program_date_time=part_clock,
                gap=gap,
            )
            if part_clock is not None and part.duration is not None:
                part_clock += timedelta(seconds=float(part.duration))
        if segment_start is not None and segment.duration is not None:
            running_program_time = segment_start + timedelta(
                seconds=float(segment.duration)
            )
        elif segment_start is not None:
            running_program_time = part_clock
    return result


def _report_peer(
    uri: str | None, source_camera: str, cameras: dict[str, Any]
) -> str | None:
    if not uri:
        return None
    for camera, config in cameras.items():
        if camera == source_camera:
            continue
        for mapping in config.get("report_peers", []):
            if re.search(mapping["uri_regex"], uri):
                return mapping["peer"]
    if len(cameras) == 2:
        return next(camera for camera in cameras if camera != source_camera)
    return None


def _assign_epochs(
    camera: str, config: dict[str, Any], parsed: list[dict[str, Any]]
) -> None:
    """Assign an epoch to each snapshot, refusing to guess across a reset.

    Explicit ``epoch`` fields win.  Otherwise a new epoch starts when the
    discontinuity sequence changes or the media sequence moves backwards.
    """
    explicit = [bool(item.get("epoch")) for item in parsed]
    if any(explicit) and not all(explicit):
        raise CaseError(f"{camera}: use explicit epoch on every snapshot or none")
    if all(explicit):
        return

    parsed.sort(key=lambda item: item["captured_at"])
    index = 0
    previous_msn: int | None = None
    previous_dseq: int | None = None
    for item in parsed:
        obj = item["obj"]
        msn = obj.media_sequence
        dseq = obj.discontinuity_sequence or 0
        if previous_msn is not None and (dseq != previous_dseq or msn < previous_msn):
            index += 1
        item["epoch"] = f"{camera}-e{index}"
        previous_msn = msn
        previous_dseq = dseq


def _load_case(case_path: Path) -> tuple[dict[str, Any], dict[str, list[Snapshot]]]:
    raw = json.loads(case_path.read_text(encoding="utf-8"))
    cameras = raw.get("cameras")
    if not cameras:
        raise CaseError("case has no cameras")
    base = case_path.parent

    parsed_by_camera: dict[str, list[dict[str, Any]]] = {}
    for camera, config in cameras.items():
        parsed: list[dict[str, Any]] = []
        for entry in config.get("snapshots", []):
            manifest = (base / entry["manifest"]).resolve()
            obj = _load_manifest(manifest)
            parsed.append(
                {
                    "captured_at": parse_utc(entry["captured_at_utc"]),
                    "snapshot_id": entry["id"],
                    "manifest": manifest,
                    "obj": obj,
                    "entry": entry,
                    "epoch": entry.get("epoch"),
                }
            )
        _assign_epochs(camera, config, parsed)
        parsed_by_camera[camera] = parsed

    snapshots: dict[str, list[Snapshot]] = {}
    for camera, parsed in parsed_by_camera.items():
        camera_snapshots: list[Snapshot] = []
        for item in parsed:
            obj = item["obj"]
            entry = item["entry"]
            reports: list[Report] = []
            for report in obj.rendition_reports:
                peer = _report_peer(report.uri, camera, cameras)
                override = entry.get("report_epochs", {}).get(peer)
                peer_epochs = {
                    other.get("epoch") for other in parsed_by_camera.get(peer, [])
                }
                if override:
                    epoch = override
                    binding = "declared"
                elif peer and len(peer_epochs) == 1:
                    epoch = next(iter(peer_epochs))
                    binding = "single_peer_epoch"
                else:
                    epoch = None
                    binding = "unbound_across_epochs"
                reports.append(
                    Report(
                        uri=report.uri,
                        last_msn=report.last_msn,
                        last_part=report.last_part,
                        peer=peer,
                        epoch=epoch,
                        epoch_binding=binding,
                    )
                )
            camera_snapshots.append(
                Snapshot(
                    camera=camera,
                    snapshot_id=item["snapshot_id"],
                    captured_at=item["captured_at"],
                    epoch=item["epoch"],
                    manifest=item["manifest"],
                    media_sequence=obj.media_sequence,
                    discontinuity_sequence=obj.discontinuity_sequence,
                    parts=_parts_for_manifest(obj),
                    reports=reports,
                )
            )
        snapshots[camera] = sorted(
            camera_snapshots, key=lambda snapshot: snapshot.captured_at
        )
    return raw, snapshots


def _load_targets(raw: dict[str, Any]) -> list[Target]:
    entries = raw.get("targets")
    if entries is None and "target" in raw:
        entries = [raw["target"]]
    if not entries:
        raise CaseError("case has no targets")
    targets: list[Target] = []
    for entry in entries:
        target = Target(
            target_id=entry["id"],
            label=entry.get("label", entry["id"]),
            camera=entry["camera"],
            epoch=entry["epoch"],
            msn=int(entry["msn"]),
            part=int(entry.get("part", 0)),
            program_time=(
                parse_utc(entry["program_time_utc"])
                if entry.get("program_time_utc")
                else None
            ),
            counterparts=entry.get("counterparts", {}),
        )
        targets.append(target)
    return targets


def _in_allowed_gap(raw: dict[str, Any], camera: str, at: datetime) -> bool:
    for gap in raw.get("allowed_log_gaps", []):
        if gap.get("camera") not in (None, camera):
            continue
        start = parse_utc(gap["from_utc"])
        end = parse_utc(gap["to_utc"])
        if start <= at <= end:
            return True
    return False


def _covers(report: Report, target: Target) -> bool:
    if report.last_msn is None:
        return False
    if report.last_msn > target.msn:
        return True
    if report.last_msn < target.msn:
        return False
    last_part = report.last_part if report.last_part is not None else -1
    return target.part <= last_part


def _trusted_program(raw: dict[str, Any], camera: str, at: datetime | None) -> bool | None:
    if at is None:
        return None
    ranges = raw["cameras"].get(camera, {}).get("alignment")
    if not ranges:
        return None
    for item in ranges:
        if parse_utc(item["from_utc"]) <= at <= parse_utc(item["to_utc"]):
            return True
    return False


def _analysis_for_target(
    raw: dict[str, Any],
    snapshots: dict[str, list[Snapshot]],
    target: Target,
) -> dict[str, Any]:
    target_snapshots = snapshots.get(target.camera, [])
    declarations: list[dict[str, Any]] = []
    reports: list[dict[str, Any]] = []
    absences: list[Snapshot] = []

    for snapshot in target_snapshots:
        if snapshot.epoch != target.epoch:
            continue
        part = snapshot.parts.get((target.msn, target.part))
        if part is None:
            absences.append(snapshot)
            continue
        trusted = _trusted_program(raw, target.camera, part.program_date_time)
        aligned = None
        if target.program_time is not None and part.program_date_time is not None:
            tolerance = float(raw.get("program_tolerance_s", 0.5))
            aligned = (
                abs(part.program_date_time - target.program_time)
                <= timedelta(seconds=tolerance)
            )
            if trusted is False:
                aligned = False
        declarations.append(
            {
                "snapshot": snapshot.snapshot_id,
                "captured_at_utc": format_utc(snapshot.captured_at),
                "_time": snapshot.captured_at,
                "epoch": snapshot.epoch,
                "msn": target.msn,
                "part": target.part,
                "uri": part.uri,
                "gap": part.gap,
                "pullable": bool(part.uri) and not part.gap,
                "program_date_time_utc": format_utc(part.program_date_time),
                "program_trusted": trusted,
                "program_aligned": aligned,
            }
        )

    for declaring_camera, camera_snapshots in snapshots.items():
        for snapshot in camera_snapshots:
            for report in snapshot.reports:
                if report.peer != target.camera:
                    continue
                supports = (
                    report.epoch == target.epoch and _covers(report, target)
                )
                reason = None
                if report.epoch != target.epoch:
                    reason = (
                        "epoch unbound"
                        if report.epoch is None
                        else f"epoch {report.epoch} != target {target.epoch}"
                    )
                elif not _covers(report, target):
                    reason = "report position is behind target"
                reports.append(
                    {
                        "declaring_snapshot": snapshot.snapshot_id,
                        "declaring_camera": declaring_camera,
                        "captured_at_utc": format_utc(snapshot.captured_at),
                        "_time": snapshot.captured_at,
                        "report_uri": report.uri,
                        "peer": report.peer,
                        "report_epoch": report.epoch,
                        "epoch_binding": report.epoch_binding,
                        "last_msn": report.last_msn,
                        "last_part": report.last_part,
                        "supports_target": supports,
                        "reason": reason,
                    }
                )

    pullable = [item for item in declarations if item["pullable"]]
    supporting_reports = [item for item in reports if item["supports_target"]]

    first_decl = min((item["_time"] for item in pullable), default=None)
    last_decl = max((item["_time"] for item in pullable), default=None)
    earliest_report = min(
        (item["_time"] for item in supporting_reports), default=None
    )
    latest_report = max(
        (item["_time"] for item in supporting_reports), default=None
    )
    latest_explicit_presence = max(
        (
            item["_time"]
            for item in declarations
            if item["program_date_time_utc"] is not None and not item["gap"]
        ),
        default=None,
    )

    publication_upper = None
    publication_upper_basis = []
    if first_decl is not None:
        publication_upper = first_decl
        publication_upper_basis.append(f"first reopenable declaration {format_utc(first_decl)}")
    if earliest_report is not None and (
        publication_upper is None or earliest_report < publication_upper
    ):
        publication_upper = earliest_report
        publication_upper_basis = [
            f"rendition report proves peer had it at {format_utc(earliest_report)}"
        ]
    elif earliest_report is not None:
        publication_upper_basis.append(
            f"rendition report proves peer had it at {format_utc(earliest_report)}"
        )

    prior_absences = [
        snapshot
        for snapshot in absences
        if publication_upper is not None
        and snapshot.captured_at < publication_upper
        and snapshot.media_sequence is not None
        and not _in_allowed_gap(raw, target.camera, snapshot.captured_at)
    ]
    publication_lower = None
    lower_basis = None
    if prior_absences:
        publication_lower = max(snapshot.captured_at for snapshot in prior_absences)
        lower_basis = (
            "latest archived, gap-free absence below the first publication "
            "proof"
        )
    elif publication_upper is not None:
        refresh = raw["cameras"].get(target.camera, {}).get("refresh_interval_s")
        archive_start = target_snapshots[0].captured_at if target_snapshots else None
        if refresh is not None:
            publication_lower = publication_upper - timedelta(seconds=float(refresh))
            lower_basis = (
                "signed refresh interval; no archived absence below the proof "
                "after the excluded log gap"
            )
        if (
            publication_lower is not None
            and archive_start is not None
            and publication_lower < archive_start
        ):
            publication_lower = archive_start
            lower_basis = "archive start; no earlier observation exists"

    if publication_lower is None and target_snapshots:
        publication_lower = target_snapshots[0].captured_at
        lower_basis = lower_basis or "archive start; no earlier observation exists"

    next_absence = None
    if last_decl is not None:
        for snapshot in absences:
            if snapshot.captured_at <= last_decl:
                continue
            if snapshot.media_sequence is None:
                continue
            if _in_allowed_gap(raw, target.camera, snapshot.captured_at):
                continue
            next_absence = snapshot.captured_at
            break

    counterparts = []
    for camera, reference in target.counterparts.items():
        same_msn = int(reference["msn"]) == target.msn
        counterparts.append(
            {
                "camera": camera,
                "epoch": reference.get("epoch"),
                "msn": reference.get("msn"),
                "part": reference.get("part", 0),
                "same_media_number": same_msn,
                "distinct_object": camera != target.camera,
                "note": (
                    "same-numbered media on another camera is a different object"
                    if same_msn
                    else "different media numbering"
                ),
            }
        )

    return {
        "id": target.target_id,
        "label": target.label,
        "camera": target.camera,
        "epoch": target.epoch,
        "msn": target.msn,
        "part": target.part,
        "program_time_utc": format_utc(target.program_time),
        "counterparts": counterparts,
        "declarations": [
            {key: value for key, value in item.items() if key != "_time"}
            for item in sorted(declarations, key=lambda item: item["_time"])
        ],
        "reports": [
            {key: value for key, value in item.items() if key != "_time"}
            for item in sorted(reports, key=lambda item: item["_time"])
        ],
        "timing": {
            "confirmed_pullable": bool(pullable),
            "pullable_uri": pullable[0]["uri"] if pullable else None,
            "publication_bracket": {
                "strictly_after_utc": format_utc(publication_lower),
                "through_utc": format_utc(publication_upper),
                "lower_basis": lower_basis,
                "upper_basis": publication_upper_basis,
            },
            "access_window": {
                "earliest_proven_utc": format_utc(first_decl),
                "latest_proven_utc": format_utc(last_decl),
                "basis": "only a playlist declaration supplies a reopenable part URI",
            },
            "next_absence_after_last_declaration_utc": format_utc(next_absence),
            "latest_program_aligned_utc": format_utc(latest_explicit_presence),
            "earliest_report_utc": format_utc(earliest_report),
            "latest_report_utc": format_utc(latest_report),
        },
    }


def _timelines(
    analysis: dict[str, Any],
    join: dict[str, Any],
    raw: dict[str, Any],
) -> tuple[str, list[dict[str, Any]]]:
    join_time = parse_utc(join["at_utc"])
    target = analysis
    timing = target["timing"]
    first_decl = (
        parse_utc(timing["access_window"]["earliest_proven_utc"])
        if timing["access_window"]["earliest_proven_utc"]
        else None
    )
    earliest_report = (
        parse_utc(timing["earliest_report_utc"])
        if timing["earliest_report_utc"]
        else None
    )
    publication_upper = (
        parse_utc(timing["publication_bracket"]["through_utc"])
        if timing["publication_bracket"]["through_utc"]
        else None
    )
    publication_lower = (
        parse_utc(timing["publication_bracket"]["strictly_after_utc"])
        if timing["publication_bracket"]["strictly_after_utc"]
        else None
    )
    uri = timing["pullable_uri"]
    delay = join.get("observed_replay_delay_s")

    local_slow = {
        "name": "local acquisition/consumption was late",
        "fits_because": (
            "the archive leaves a window in which the peer could already have "
            "published the part before the switch, but the desk has no "
            "reopenable declaration at that time"
        ),
        "timeline": [
            f"after {format_utc(publication_lower) or 'last archived absence'} "
            f"and through {format_utc(join_time)}: target part is treated as "
            "published but unlogged or declared only in a playlist the desk "
            "had not fetched",
            f"{format_utc(join_time)}: switch to {target['camera']} occurs; "
            "no archived declaration for the target is available yet",
            (
                f"{format_utc(first_decl)}: the first reopenable declaration "
                f"({uri}) arrives; pull starts"
                if first_decl
                else "no archived reopenable declaration exists"
            ),
        ],
    }
    peer_late = {
        "name": "peer had not published the part at switch time",
        "fits_because": (
            "the last archived pre-switch observations do not contain the "
            "target, so publication can lie after the switch without "
            "contradicting the archive"
        ),
        "timeline": [
            f"through {format_utc(join_time)}: no archived {target['camera']} "
            "declaration contains the target part",
            f"{format_utc(join_time)}: switch occurs while the peer has not "
            "published the target",
            (
                f"between {format_utc(join_time)} and {format_utc(first_decl)}: "
                f"peer publishes and declares it; desk pulls at {format_utc(first_decl)}"
                if first_decl
                else "publication is not visible in this archive"
            ),
        ],
    }

    if first_decl is not None and first_decl <= join_time:
        return "available_by_join", [
            {
                "name": "part was declared before the switch",
                "fits_because": (
                    "a reopenable declaration exists at or before the switch; "
                    "the two-second replay delay then comes from local "
                    "consumption, playlist selection or another stage, not "
                    "from a missing peer part"
                ),
                "timeline": [
                    f"through {format_utc(first_decl)}: target already has a "
                    f"reopenable URI ({uri})",
                    f"{format_utc(join_time)}: switch could select that URI; "
                    f"observed replay delay {delay!r}s remains local",
                ],
            }
        ]

    if earliest_report is not None and earliest_report <= join_time:
        return "peer_published_desk_not_ready", [
            {
                "name": "peer published but desk had not reopened it",
                "fits_because": (
                    "a rendition report proves the peer had reached the target "
                    "by the switch, yet no declaration at or before the switch "
                    "supplies its URI"
                ),
                "timeline": [
                    f"through {format_utc(earliest_report)}: peer report proves "
                    "the target was already published",
                    f"{format_utc(join_time)}: switch occurs; desk lacks a "
                    "reopenable declaration",
                    (
                        f"{format_utc(first_decl)}: declaration arrives; pull "
                        "starts"
                        if first_decl
                        else "declaration remains missing from this archive"
                    ),
                ],
            }
        ]

    return "ambiguous", [local_slow, peer_late]


def _program_audit(
    raw: dict[str, Any],
    snapshots: list[Snapshot],
    epoch: str,
) -> dict[str, Any]:
    """Every program-aligned part must have at least one reopenable declaration."""
    observed: dict[tuple[int, int], dict[str, Any]] = {}
    declaring: dict[tuple[int, int], set[str]] = {}
    for snapshot in snapshots:
        if snapshot.epoch != epoch:
            continue
        for key, part in snapshot.parts.items():
            if part.program_date_time is None:
                continue
            if _trusted_program(raw, snapshot.camera, part.program_date_time) is False:
                continue
            observed.setdefault(
                key,
                {
                    "msn": key[0],
                    "part": key[1],
                    "program_date_time_utc": format_utc(part.program_date_time),
                },
            )
            if part.uri and not part.gap:
                declaring.setdefault(key, set()).add(snapshot.snapshot_id)

    pieces = []
    for key in sorted(observed):
        item = observed[key]
        item["has_pullable_declaration"] = key in declaring
        item["declaring_snapshots"] = sorted(declaring.get(key, set()))
        pieces.append(item)
    return {
        "scope": "parts with a trusted program date-time in this epoch",
        "parts": pieces,
        "all_confirmable_parts_have_declaration": all(
            piece["has_pullable_declaration"] for piece in pieces
        )
        if pieces
        else None,
    }


def _retrieval(
    analysis: dict[str, Any], join: dict[str, Any], raw: dict[str, Any]
) -> dict[str, Any]:
    target = analysis
    timing = target["timing"]
    join_time = parse_utc(join["at_utc"])
    first_decl = (
        parse_utc(timing["access_window"]["earliest_proven_utc"])
        if timing["access_window"]["earliest_proven_utc"]
        else None
    )
    earliest_report = (
        parse_utc(timing["earliest_report_utc"])
        if timing["earliest_report_utc"]
        else None
    )
    lower = (
        parse_utc(timing["publication_bracket"]["strictly_after_utc"])
        if timing["publication_bracket"]["strictly_after_utc"]
        else None
    )
    refresh = raw["cameras"].get(target["camera"], {}).get("refresh_interval_s")

    if earliest_report is not None and earliest_report <= join_time and (
        first_decl is None or first_decl > earliest_report
    ):
        at_or_before = earliest_report
        rationale = (
            "This report proves the peer had the part but carries no URI.  The "
            "peer playlist at that report time is the one that decides whether "
            "the desk could already reopen it."
        )
    elif lower is not None and first_decl is not None and lower < first_decl:
        at_or_before = first_decl
        rationale = (
            "The archive jumps from an absence at "
            f"{format_utc(lower)} to a declaration at {format_utc(first_decl)}.  "
            "The unarchived camera playlist in that interval decides whether "
            "the first declaration was already available before the jump."
        )
    elif first_decl is not None and first_decl > join_time:
        at_or_before = join_time
        rationale = (
            "This is the last peer playlist at or before the switch.  It is the "
            "single old manifest that separates 'peer had not published' from "
            "'desk had not fetched a part that was already declared'."
        )
    else:
        at_or_before = join_time
        rationale = (
            "This snapshot is the one that proves whether the part remained "
            "reopenable at the switch."
        )

    window_start = lower
    if window_start is None and refresh is not None:
        window_start = at_or_before - timedelta(seconds=float(refresh))
    inclusive = at_or_before == join_time
    return {
        "camera": target["camera"],
        "strictly_after_utc": format_utc(window_start),
        "through_utc": format_utc(at_or_before),
        "upper_inclusive": inclusive,
        "what": (
            f"{target['camera']} media playlist covering "
            f"epoch={target['epoch']} msn={target['msn']} part={target['part']}"
        ),
        "why": rationale,
    }


def analyze_case(case_path: str | Path) -> dict[str, Any]:
    case_path = Path(case_path)
    raw, snapshots = _load_case(case_path)
    targets = _load_targets(raw)
    join = raw.get("join", {})
    analyses = [
        _analysis_for_target(raw, snapshots, target) for target in targets
    ]
    primary_id = join.get("primary_target", targets[0].target_id)
    primary = next(
        (item for item in analyses if item["id"] == primary_id), analyses[0]
    )

    verdict, timelines = ("not_enough_archive", [])
    retrieval = None
    if join:
        verdict, timelines = _timelines(primary, join, raw)
        retrieval = _retrieval(primary, join, raw)

    program_audit = {
        camera: _program_audit(raw, items, target.epoch)
        for target in targets
        for camera, items in [(target.camera, snapshots.get(target.camera, []))]
    }

    return {
        "case_id": raw.get("case_id"),
        "archive": {
            "cameras": {
                camera: len(items) for camera, items in snapshots.items()
            },
            "note": (
                "Only snapshots supplied in the case are used.  Reports are "
                "point-in-time statements and are never treated as current "
                "positions at receipt."
            ),
        },
        "program_audit": program_audit,
        "targets": analyses,
        "join": join,
        "verdict": verdict,
        "timelines": timelines,
        "retrieve": retrieval,
    }


def analyze_preload(manifest_path: str | Path) -> dict[str, Any]:
    """A preload hint announces a future part; it does not declare it pullable."""
    path = Path(manifest_path)
    obj = _load_manifest(path)
    parts = _parts_for_manifest(obj)
    declared_uris = {part.uri for part in parts.values() if part.uri and not part.gap}
    hint = obj.preload_hint
    if hint is None:
        return {
            "manifest": str(path),
            "has_preload_hint": False,
            "hint_uri": None,
            "has_rendition_report": bool(obj.rendition_reports),
            "declared_part_uris": sorted(declared_uris),
            "hint_confirmed_pullable": False,
            "any_confirmed_pullable": bool(declared_uris),
            "reason": "no preload hint; pullability follows declared parts only",
        }
    return {
        "manifest": str(path),
        "has_preload_hint": True,
        "hint_type": hint.hint_type,
        "hint_uri": hint.uri,
        "has_rendition_report": bool(obj.rendition_reports),
        "declared_part_uris": sorted(declared_uris),
        "hint_is_declared": hint.uri in declared_uris,
        "hint_confirmed_pullable": hint.uri in declared_uris,
        "any_confirmed_pullable": bool(declared_uris),
        "reason": (
            "PRELOAD-HINT is a prediction, not a playlist declaration"
            if hint.uri not in declared_uris
            else "the hinted URI is also declared as a part"
        ),
    }

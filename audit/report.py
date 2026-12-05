# Copyright (c) 2026. Offline diagnostic toolkit for page-billing audits.
"""Deterministic report rendering.

Every report is produced from the same :class:`LifecycleLedger`, so every
table shares one allowed lifecycle record. Reports never invent readings:
quarantined items are listed explicitly and bounds only cite attestations.
"""

from __future__ import annotations

from fractions import Fraction
from typing import Any

from .engine import AuditEngine
from .engine import Bound
from .lifecycle import LifecycleLedger
from .schema import AuditInput
from .schema import to_dict


def _fraction_text(value: Fraction) -> str:
    if value.denominator == 1:
        return str(value.numerator)
    return f"{value.numerator}/{value.denominator}"


def build_report(archive: AuditInput) -> dict[str, Any]:
    """Return the full machine-readable report."""
    ledger = LifecycleLedger.build(archive)
    engine = AuditEngine(archive, ledger)
    instants = archive.report_instants or [
        (left + right) / 2 for left, right in ledger.segments()
    ]
    instant_rows = []
    for instant in instants:
        bound = engine.bound_at(instant)
        instant_rows.append(
            {
                "instant": instant,
                "feasible": bound.feasible,
                "physical_pages": {"low": bound.low, "high": bound.high},
                "billed_share_pages": {
                    "low": _fraction_text(bound.billed_low),
                    "high": _fraction_text(bound.billed_high),
                },
                "overage": engine.overage_verdict(bound),
                "has_evidence": bound.has_evidence,
                "rounding_only_bound": bound.rounding_only,
                "witnesses": list(bound.witnesses),
                "branch_spread": {
                    key: list(value) for key, value in bound.branch_spread.items()
                },
                "alive_processes": sorted(engine._alive(instant)),
                "co_valid_samples": sorted(
                    {
                        att.sample_id
                        for att in ledger.attestations_at(instant)
                    }
                ),
            }
        )
    return {
        "archive": to_dict(archive),
        "lifecycle": {
            "attestations": [
                {
                    "process": att.process,
                    "mapping": att.mapping,
                    "counters": att.counters,
                    "window": [att.window.start, att.window.end],
                    "strength": att.strength,
                    "sample_id": att.sample_id,
                }
                for att in ledger.attestations
            ],
            "quarantined": [
                {
                    "sample_id": item.sample_id,
                    "process": item.process,
                    "mapping": item.mapping,
                    "reason": item.reason,
                }
                for item in ledger.quarantined
            ],
            "events": [
                {
                    "sample_id": event.sample_id,
                    "process": event.process,
                    "event": event.kind,
                    "at": event.at,
                    "mapping": event.mapping,
                }
                for event in ledger.events
            ],
        },
        "instants": instant_rows,
        "segments": [
            {
                "window": [row["window"].start, row["window"].end],
                "physical_pages": {
                    "low": row["bound"].low,
                    "high": row["bound"].high,
                },
                "billed_share_pages": {
                    "low": _fraction_text(row["bound"].billed_low),
                    "high": _fraction_text(row["bound"].billed_high),
                },
                "overage": row["verdict"],
            }
            for row in engine.segment_bounds()
        ],
    }


def render_text(report: dict[str, Any]) -> str:
    """Render the human-readable diagnostic text."""
    archive = report["archive"]
    lines: list[str] = []
    lines.append("PAGE-BILLING OFFLINE DIAGNOSTIC")
    lines.append("=" * 60)
    lines.append(f"page_size={archive['page_size']} bytes  "
                 f"share_rounding={archive['share_rounding']}")
    lines.append(
        "outside holders allowed: "
        f"{archive['external_sharers_min']}..{archive['external_sharers_max']}"
    )
    lines.append("billing group: " + ", ".join(archive["billing_group"]))
    quota = archive["quota_pages"]
    lines.append(f"quota: {quota if quota is not None else 'n/a'} pages")
    lines.append("")

    lifecycle = report["lifecycle"]
    lines.append(f"LIFECYCLE LEDGER ({len(lifecycle['attestations'])} "
                 f"attestations, {len(lifecycle['quarantined'])} quarantined)")
    lines.append("-" * 60)
    for att in lifecycle["attestations"]:
        counters = ", ".join(f"{k}={v}" for k, v in att["counters"].items())
        lines.append(
            f"  [{att['strength']:7s}] {att['sample_id']:8s} "
            f"{att['process']} / {att['mapping']}  {counters}  "
            f"on [{att['window'][0]}, {att['window'][1]})"
        )
    for item in lifecycle["quarantined"]:
        lines.append(
            f"  [PENDING] {item['sample_id']} {item['process']}/"
            f"{item['mapping']}: {item['reason']}"
        )
    lines.append("")

    lines.append("INSTANT BOUNDS")
    lines.append("-" * 60)
    for row in report["instants"]:
        pages = row["physical_pages"]
        billed = row["billed_share_pages"]
        lines.append(
            f"  t={row['instant']}: distinct physical pages "
            f"[{pages['low']}, {pages['high']}], billed share "
            f"[{billed['low']}, {billed['high']}] pages, "
            f"overage={row['overage']}"
        )
        lines.append(
            "    co-valid samples: "
            + (", ".join(row["co_valid_samples"]) or "none")
        )
        if not row["has_evidence"]:
            lines.append(
                "    bound basis: no co-valid reading (all items quarantined "
                "or outside the interval) -- nothing confirmable"
            )
        elif row["rounding_only_bound"]:
            lines.append(
                "    bound basis: share rounding only (no raw PSS page "
                "relation available)"
            )
        for witness in row["witnesses"]:
            lines.append(f"    witness: {witness}")
        for branch, span in row["branch_spread"].items():
            lines.append(
                f"    unresolved branch {branch}: physical pages "
                f"{span[0]}..{span[1]}"
            )
    lines.append("")

    lines.append("SEGMENT BOUNDS (constant attestation set per segment)")
    lines.append("-" * 60)
    for row in report["segments"]:
        pages = row["physical_pages"]
        billed = row["billed_share_pages"]
        lines.append(
            f"  [{row['window'][0]}, {row['window'][1]}): physical pages "
            f"[{pages['low']}, {pages['high']}], billed share "
            f"[{billed['low']}, {billed['high']}], overage={row['overage']}"
        )
    return "\n".join(lines)

"""Exhaustive legal-ordering enumeration for the GSB1109-62762 case.

For every candidate ordering the engine replays the full byte-level scenario.
Candidates are filtered against the archived wire signature (the disk record
at sampling-window resolution).  Matching worlds are grouped by the
unobservable device-internal fate (sink map + residual queues); each group is
one genuinely distinct reconstruction that the archive cannot separate and is
exported as a replayable timeline.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from . import case_spec
from .engine import Engine
from .reconcile import evaluate_timeline, wire_signature
from .registry import DeviceRegistry
from .model import Archive


@dataclass
class Enumeration:
    archive: Archive
    registry: DeviceRegistry
    reference_id: str
    archive_signature: dict[str, dict[str, str]]
    outcomes: list[dict[str, Any]]
    matching: list[dict[str, Any]]
    timeline_classes: list[dict[str, Any]]


def _world_key(outcome: dict[str, Any]) -> str:
    """Equivalence key for the state the wire archive cannot see."""
    pending = outcome["pending_and_sinks"]
    sink_key = sorted(
        (item["fragment_id"], item["byte_index"], item["cleared_by"])
        for item in pending["sunk_bytes"]
    )
    residual_key = sorted(
        (queue_name, frag_id, spec["byte_index_range"], spec["count"])
        for queue_name, queue in (
            ("host_tx", pending["end_host_tx_pending_H2D"]),
            ("dev_tx", pending["end_device_tx_pending_D2H"]),
            ("dev_rx", pending["end_device_rx_unconsumed"]),
            ("host_rx", pending["end_host_rx_held"]),
        )
        for frag_id, spec in queue.items()
    )
    return f"sinks={sink_key}|residual={residual_key}"


def run_enumeration(archive: Archive | None = None,
                    registry: DeviceRegistry | None = None,
                    registry_path: str | None = None) -> Enumeration:
    archive = archive or case_spec.build_archive()
    if registry is None:
        registry = DeviceRegistry.load(
            registry_path or (case_spec.case_data_dir() / "device_registry.json"),
            registry_id=case_spec.REGISTRY_ID,
        )
    engine = Engine(archive, registry, horizon=case_spec.HORIZON,
                    config_fragment_ids=case_spec.CONFIG_FRAGMENT_IDS)

    reference = case_spec.reference_candidate()
    ref_result = engine.run(reference["timeline_id"], reference["ops"])
    archive_signature = wire_signature(ref_result)

    outcomes: list[dict[str, Any]] = []
    for candidate in case_spec.candidate_schedules():
        result = engine.run(candidate["timeline_id"], candidate["ops"])
        outcome = evaluate_timeline(archive, registry, candidate, result, archive_signature)
        outcome["world_key"] = _world_key(outcome)
        outcomes.append(outcome)

    matching = [outcome for outcome in outcomes if outcome["archive_signature_match"]]

    classes: dict[str, dict[str, Any]] = {}
    for outcome in matching:
        key = outcome["world_key"]
        if key not in classes:
            classes[key] = {
                "class_key": key,
                "representative_id": outcome["timeline_id"],
                "members": [],
                "outcome": outcome,
            }
        classes[key]["members"].append(outcome["timeline_id"])

    return Enumeration(
        archive=archive,
        registry=registry,
        reference_id=reference["timeline_id"],
        archive_signature=archive_signature,
        outcomes=outcomes,
        matching=matching,
        timeline_classes=list(classes.values()),
    )

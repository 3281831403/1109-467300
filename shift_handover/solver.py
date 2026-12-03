"""Check and rewrite pass for shift-export handover tables.

The solver enumerates every candidate writing combination declared by the
handover table, enforces the signed passphrase equality across linked copies,
and verifies each candidate rewrite with the real collector
(``parsedatetime.Calendar.nlp``) using the note's new anchor.  A candidate is
legal only when every original collector occurrence -- the exact time point or
time range group that was really parsed under the old anchor -- is reproduced
in order by the rewrite under the new anchor, with the same resolved datetime
and the same real grouping.  Candidates that merge two original groups into
one or introduce an extra collector-understandable group are rejected.

Among all legal assignments the minimum total declared cost wins.  When no
assignment is legal the report carries the stuck passphrase literal and the
original note text for every blocked position.
"""

from __future__ import annotations

import itertools
from datetime import datetime
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import parsedatetime as pdt

from .collector import Collector, GroupObservation
from .model import (
    HandoverTable,
    Note,
    Occurrence,
    load_table,
)
from .rewrite import RewriteResult, assemble


DEFAULT_MAX_ASSIGNMENTS = 200_000


class ShiftHandoverError(RuntimeError):
    """The handover problem cannot be solved by the bounded enumeration."""


def _num(value: float) -> Any:
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def _iso(value: datetime) -> str:
    return value.isoformat(timespec="seconds")


def _datetime_equal(expected: datetime, actual: datetime) -> bool:
    return expected.replace(microsecond=0) == actual.replace(microsecond=0)


def _overlap(start_a: int, end_a: int, start_b: int, end_b: int) -> int:
    return max(0, min(end_a, end_b) - max(start_a, start_b))


def verify_note(
    note: Note, rewrite: RewriteResult, collector: Collector
) -> Dict[str, Any]:
    """Re-parse the original and the rewrite with their own anchors and
    compare the resolved dates and the real NLP grouping."""
    old_groups = collector.groups(note.original, note.old_anchor)
    new_groups = collector.groups(rewrite.text, note.new_anchor)

    reasons: List[Dict[str, Any]] = []
    correspondence: List[Dict[str, Any]] = []

    old_count = len(old_groups)
    new_count = len(new_groups)

    if old_count == 0 and new_count > 0:
        reasons.append(
            {
                "code": "unexpected_collector_time",
                "message": (
                    f"original note {note.id!r} had no collector time but the "
                    f"rewrite yields {new_count} NLP group(s)"
                ),
                "note_id": note.id,
            }
        )
    elif old_count > 0 and new_count == 0:
        reasons.append(
            {
                "code": "lost_collector_time",
                "message": (
                    f"original note {note.id!r} yielded {old_count} NLP "
                    f"group(s) but the rewrite yields none"
                ),
                "note_id": note.id,
            }
        )
    elif old_count != new_count:
        if new_count < old_count:
            code = "grouping_merged"
            message = (
                f"Calendar.nlp fused the {old_count} real original group(s) "
                f"of note {note.id!r} into {new_count} group(s) after rewrite"
            )
        else:
            code = "grouping_extra"
            message = (
                f"Calendar.nlp returns {new_count} group(s) for the rewrite "
                f"of note {note.id!r} but the original has {old_count} real "
                f"occurrence(s); an extra collector-understandable time may "
                f"have been introduced"
            )
        reasons.append(
            {
                "code": code,
                "message": message,
                "note_id": note.id,
                "old_group_count": old_count,
                "new_group_count": new_count,
            }
        )

    paired = min(old_count, new_count)
    for index in range(paired):
        old_group: GroupObservation = old_groups[index]
        new_group: GroupObservation = new_groups[index]

        date_ok = _datetime_equal(old_group.value, new_group.value)
        mapped_new_span_old = rewrite.map_new_span(new_group.span)
        mapped_old_span_new = rewrite.map_old_span(old_group.span)
        span_overlap = _overlap(
            old_group.start,
            old_group.end,
            mapped_new_span_old[0],
            mapped_new_span_old[1],
        )
        span_ok = span_overlap > 0

        pair_report = {
            "index": index,
            "date_ok": date_ok,
            "grouping_ok": span_ok if old_count == new_count else False,
            "original": old_group.to_dict(),
            "rewritten": new_group.to_dict(),
            "old_group_span_in_new_text": [
                mapped_old_span_new[0],
                mapped_old_span_new[1],
            ],
            "new_group_span_mapped_to_old": [
                mapped_new_span_old[0],
                mapped_new_span_old[1],
            ],
            "span_overlap_chars": span_overlap,
        }
        correspondence.append(pair_report)

        if not date_ok:
            reasons.append(
                {
                    "code": "date_mismatch",
                    "message": (
                        f"note {note.id!r} group #{index}: original resolves "
                        f"to {old_group.value.isoformat(sep=' ')} under old "
                        f"anchor {_iso(note.old_anchor)}; rewrite resolves to "
                        f"{new_group.value.isoformat(sep=' ')} under new anchor "
                        f"{_iso(note.new_anchor)}"
                    ),
                    "note_id": note.id,
                    "index": index,
                    "expected": old_group.value.isoformat(sep=" ", timespec="minutes"),
                    "actual": new_group.value.isoformat(sep=" ", timespec="minutes"),
                    "original_matched": old_group.matched,
                    "rewritten_matched": new_group.matched,
                }
            )

        if old_count == new_count and not span_ok:
            reasons.append(
                {
                    "code": "grouping_span_mismatch",
                    "message": (
                        f"note {note.id!r} group #{index}: rewritten group "
                        f"span {list(new_group.span)} does not correspond to "
                        f"original group span {list(old_group.span)} after "
                        f"position mapping"
                    ),
                    "note_id": note.id,
                    "index": index,
                }
            )

    return {
        "note_id": note.id,
        "title": note.title,
        "original": note.original,
        "old_anchor": _iso(note.old_anchor),
        "new_anchor": _iso(note.new_anchor),
        "rewritten": rewrite.text,
        "position_map": rewrite.to_dict(),
        "original_groups": [group.to_dict() for group in old_groups],
        "rewritten_groups": [group.to_dict() for group in new_groups],
        "correspondence": correspondence,
        "reasons": reasons,
        "legal": not reasons,
    }


def check_passphrase_consistency(
    table: HandoverTable, choices: Mapping[str, str]
) -> List[Dict[str, Any]]:
    reasons: List[Dict[str, Any]] = []
    groups: Dict[str, List[Occurrence]] = {}
    for occurrence in table.all_occurrences:
        if occurrence.passphrase:
            groups.setdefault(occurrence.passphrase, []).append(occurrence)

    for passphrase_id, members in groups.items():
        writings: Dict[str, List[str]] = {}
        for member in members:
            writing = choices.get(member.id)
            if writing is None:
                continue
            writings.setdefault(writing, []).append(member.id)
        if len(writings) > 1:
            detail = ", ".join(
                f"{writing!r} at {member_ids}"
                for writing, member_ids in sorted(writings.items())
            )
            reasons.append(
                {
                    "code": "passphrase_writing_mismatch",
                    "message": (
                        f"passphrase {passphrase_id!r} copies must be rewritten "
                        f"to the same writing but got {detail}"
                    ),
                    "passphrase": passphrase_id,
                    "writings": {
                        writing: list(member_ids)
                        for writing, member_ids in writings.items()
                    },
                }
            )
    return reasons


def assignment_cost(
    table: HandoverTable, choices: Mapping[str, str]
) -> float:
    total = 0.0
    for occurrence in table.all_occurrences:
        writing = choices[occurrence.id]
        cost = occurrence.cost_for(writing)
        if cost is None:
            raise ShiftHandoverError(
                f"choice {writing!r} is not declared for {occurrence.id!r}"
            )
        total += cost
    return total


def evaluate_assignment(
    table: HandoverTable,
    choices: Mapping[str, str],
    collector: Collector,
    assignment_id: Optional[str] = None,
    include_note_details: bool = True,
) -> Dict[str, Any]:
    passphrase_reasons = check_passphrase_consistency(table, choices)
    note_reports: List[Dict[str, Any]] = []
    note_reasons: List[Dict[str, Any]] = []

    for note in table.notes:
        note_choices = {
            occurrence.id: choices[occurrence.id] for occurrence in note.occurrences
        }
        rewrite = assemble(note, note_choices)
        report = verify_note(note, rewrite, collector)
        if not include_note_details:
            report = {
                key: value
                for key, value in report.items()
                if key
                in (
                    "note_id",
                    "original",
                    "rewritten",
                    "reasons",
                    "legal",
                    "original_groups",
                    "rewritten_groups",
                )
            }
        note_reports.append(report)
        note_reasons.extend(report["reasons"])

    reasons = list(passphrase_reasons) + note_reasons
    total_cost = assignment_cost(table, choices)
    return {
        "assignment_id": assignment_id,
        "choices": dict(choices),
        "total_cost": _num(total_cost),
        "passphrase_ok": not passphrase_reasons,
        "legal": not reasons,
        "reasons": reasons,
        "note_reports": note_reports,
    }


def iter_choice_products(
    table: HandoverTable, max_assignments: int = DEFAULT_MAX_ASSIGNMENTS
) -> Tuple[Tuple[Occurrence, ...], List[Tuple[str, ...]]]:
    occurrences = table.all_occurrences
    option_lists: List[List[str]] = [
        [candidate.text for candidate in occurrence.candidates]
        for occurrence in occurrences
    ]
    product_size = 1
    for options in option_lists:
        product_size *= len(options)
        if product_size > max_assignments:
            raise ShiftHandoverError(
                f"enumeration would evaluate {product_size} assignments, "
                f"above the limit {max_assignments}; narrow the handover table "
                f"or raise max_assignments"
            )
    return occurrences, option_lists


def enumerate_assignments(
    table: HandoverTable,
    collector: Collector,
    max_assignments: int = DEFAULT_MAX_ASSIGNMENTS,
) -> List[Dict[str, Any]]:
    occurrences, option_lists = iter_choice_products(table, max_assignments)
    results: List[Dict[str, Any]] = []
    for index, combo in enumerate(itertools.product(*option_lists)):
        choices = {
            occurrence.id: writing
            for occurrence, writing in zip(occurrences, combo)
        }
        assignment_id = f"A{index:04d}"
        results.append(
            evaluate_assignment(
                table, choices, collector, assignment_id=assignment_id
            )
        )
    return results


def best_legal_assignment(
    evaluations: Sequence[Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    legal = [evaluation for evaluation in evaluations if evaluation["legal"]]
    if not legal:
        return None
    return min(
        legal,
        key=lambda evaluation: (
            float(evaluation["total_cost"]),
            evaluation["assignment_id"] or "",
        ),
    )


def cheapest_note_local_plan(
    table: HandoverTable, collector: Collector
) -> Dict[str, Any]:
    """Independently cheapest note-local fix, ignoring cross-note
    passphrase equality -- the tempting but signed-passphrase-breaking plan.

    When a note has no locally legal assignment the best-effort assignment
    (fewest verification reasons, then lowest cost) is returned so callers
    still get a complete choice map and the concrete failures.
    """
    combined_choices: Dict[str, str] = {}
    per_note: List[Dict[str, Any]] = []
    for note in table.notes:
        single = HandoverTable(notes=(note,), passphrases={}, raw={})
        occurrences = tuple(note.occurrences)
        option_lists = [
            [candidate.text for candidate in occurrence.candidates]
            for occurrence in occurrences
        ]
        best_legal: Optional[Dict[str, Any]] = None
        best_legal_key: Optional[Tuple[int, float]] = None
        best_effort: Optional[Dict[str, Any]] = None
        best_effort_key: Optional[Tuple[int, float]] = None
        for combo in itertools.product(*option_lists):
            choices = {
                occurrence.id: writing
                for occurrence, writing in zip(occurrences, combo)
            }
            evaluation = evaluate_assignment(single, choices, collector)
            cost = float(evaluation["total_cost"])
            if evaluation["legal"]:
                legal_key = (0, cost)
                if best_legal_key is None or legal_key < best_legal_key:
                    best_legal = evaluation
                    best_legal_key = legal_key
            effort_key = (len(evaluation["reasons"]), cost)
            if best_effort_key is None or effort_key < best_effort_key:
                best_effort = evaluation
                best_effort_key = effort_key

        chosen = best_legal or best_effort
        assert chosen is not None
        combined_choices.update(chosen["choices"])
        note_report = chosen["note_reports"][0]
        per_note.append(
            {
                "note_id": note.id,
                "legal": bool(best_legal),
                "choices": chosen["choices"],
                "total_cost": chosen["total_cost"],
                "rewritten": note_report["rewritten"],
                "reasons": chosen["reasons"],
            }
        )

    evaluation = evaluate_assignment(table, combined_choices, collector)
    return {
        "choices": combined_choices,
        "total_cost": evaluation["total_cost"],
        "legal": evaluation["legal"],
        "evaluation": _compact_evaluation(evaluation),
        "per_note": per_note,
        "warning": (
            "cheapest per-note fixes chosen independently; this may split "
            "copies of one signed shift passphrase into different writings"
        ),
    }


def _compact_evaluation(evaluation: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "assignment_id": evaluation.get("assignment_id"),
        "choices": evaluation["choices"],
        "total_cost": evaluation["total_cost"],
        "passphrase_ok": evaluation["passphrase_ok"],
        "legal": evaluation["legal"],
        "reasons": evaluation["reasons"],
    }


def build_blockers(
    table: HandoverTable,
    evaluations: Sequence[Dict[str, Any]],
    collector: Collector,
) -> List[Dict[str, Any]]:
    blockers: List[Dict[str, Any]] = []

    consistent = [
        evaluation for evaluation in evaluations if evaluation["passphrase_ok"]
    ]
    if consistent:
        closest = min(
            consistent,
            key=lambda evaluation: (
                float(evaluation["total_cost"]),
                evaluation["assignment_id"] or "",
            ),
        )
        blockers.append(
            {
                "kind": "best_passphrase_consistent_attempt",
                "assignment_id": closest["assignment_id"],
                "choices": closest["choices"],
                "total_cost": closest["total_cost"],
                "reasons": closest["reasons"],
            }
        )

    passphrase_ids = sorted(
        {
            occurrence.passphrase
            for occurrence in table.all_occurrences
            if occurrence.passphrase
        }
    )
    for passphrase_id in passphrase_ids:
        members = table.passphrase_members(passphrase_id)
        actual_writings = sorted({member.text for member in members})
        common_writings = set(
            candidate.text for candidate in members[0].candidates
        )
        for member in members[1:]:
            common_writings &= {
                candidate.text for candidate in member.candidates
            }

        options_report: List[Dict[str, Any]] = []
        for writing in sorted(common_writings):
            diagnostic_choices: Dict[str, str] = {}
            group_cost = 0.0
            for member in members:
                diagnostic_choices[member.id] = writing
                group_cost += member.cost_for(writing) or 0.0
            for occurrence in table.all_occurrences:
                if occurrence.passphrase == passphrase_id:
                    continue
                if occurrence.id not in diagnostic_choices:
                    cheapest = min(
                        occurrence.candidates, key=lambda candidate: candidate.cost
                    )
                    diagnostic_choices[occurrence.id] = cheapest.text

            evaluation = evaluate_assignment(
                table, diagnostic_choices, collector, include_note_details=False
            )
            member_note_ids = sorted({member.note_id for member in members})
            failures = [
                {
                    "note_id": report["note_id"],
                    "original": report["original"],
                    "rewritten": report["rewritten"],
                    "reasons": report["reasons"],
                }
                for report in evaluation["note_reports"]
                if report["note_id"] in member_note_ids and report["reasons"]
            ]
            options_report.append(
                {
                    "writing": writing,
                    "group_cost": _num(group_cost),
                    "legal": evaluation["legal"],
                    "failures": failures,
                }
            )

        blockers.append(
            {
                "kind": "passphrase",
                "passphrase_id": passphrase_id,
                "actual_passphrase": actual_writings[0]
                if len(actual_writings) == 1
                else actual_writings,
                "copies": [
                    {
                        "note_id": member.note_id,
                        "occurrence_id": member.id,
                        "original_text": member.text,
                        "old_span": [member.start, member.end],
                        "note_original": table.note(member.note_id).original,
                    }
                    for member in members
                ],
                "shared_writing_options": options_report,
            }
        )

    for note in table.notes:
        local = cheapest_note_local_plan(
            HandoverTable(notes=(note,), passphrases={}, raw={}), collector
        )
        if not local["legal"]:
            blockers.append(
                {
                    "kind": "note",
                    "note_id": note.id,
                    "original": note.original,
                    "old_anchor": _iso(note.old_anchor),
                    "new_anchor": _iso(note.new_anchor),
                    "message": (
                        "no declared candidate combination preserves every "
                        "real collector group for this note"
                    ),
                }
            )

    return blockers


def solve_table(
    source: Any,
    collector: Optional[Collector] = None,
    max_assignments: int = DEFAULT_MAX_ASSIGNMENTS,
    table_source: Optional[str] = None,
) -> Dict[str, Any]:
    """Load a handover table and run the full check-and-rewrite pass.

    Returns a JSON-serializable report dict.  ``source`` accepts everything
    :func:`shift_handover.model.load_table` accepts.
    """
    table = load_table(source)
    collector = collector or Collector()

    evaluations = enumerate_assignments(table, collector, max_assignments)
    best = best_legal_assignment(evaluations)
    naive = cheapest_note_local_plan(table, collector)

    if best is not None:
        status = "solved"
        selected = best
        blockers: List[Dict[str, Any]] = []
    else:
        status = "blocked"
        constrained = [
            evaluation for evaluation in evaluations if evaluation["passphrase_ok"]
        ]
        selected = (
            min(
                constrained,
                key=lambda evaluation: (
                    float(evaluation["total_cost"]),
                    evaluation["assignment_id"] or "",
                ),
            )
            if constrained
            else min(
                evaluations,
                key=lambda evaluation: (
                    sum(
                        len(reason["code"]) for reason in evaluation["reasons"]
                    ),
                    float(evaluation["total_cost"]),
                    evaluation["assignment_id"] or "",
                ),
            )
        )
        blockers = build_blockers(table, evaluations, collector)

    report_notes = selected["note_reports"]

    cost_comparison = [
        {
            "assignment_id": evaluation["assignment_id"],
            "choices": evaluation["choices"],
            "total_cost": evaluation["total_cost"],
            "passphrase_ok": evaluation["passphrase_ok"],
            "legal": evaluation["legal"],
            "reasons": [
                {
                    "code": reason["code"],
                    "message": reason["message"],
                    **(
                        {k: v for k, v in reason.items() if k not in ("code", "message")}
                    ),
                }
                for reason in evaluation["reasons"]
            ],
        }
        for evaluation in evaluations
    ]

    legal_count = sum(1 for evaluation in evaluations if evaluation["legal"])

    return {
        "task_id": table.raw.get("task_id"),
        "schema": table.schema_version,
        "tool": "shift_handover",
        "status": status,
        "table_source": table_source,
        "collector": {
            "call": "parsedatetime.Calendar.nlp(text, sourceTime=anchor)",
            "package": "parsedatetime",
            "version": getattr(pdt, "__version__", "unknown"),
        },
        "objective": (
            "minimize total declared rewrite cost over every candidate "
            "assignment, subject to identical writing for linked passphrase "
            "copies and exact preservation of every real NLP date/group "
            "under the new anchor"
        ),
        "summary": {
            "note_count": len(table.notes),
            "occurrence_count": len(table.all_occurrences),
            "passphrase_group_count": len(
                {
                    occ.passphrase
                    for occ in table.all_occurrences
                    if occ.passphrase
                }
            ),
            "assignment_count": len(evaluations),
            "legal_assignment_count": legal_count,
            "best_total_cost": best["total_cost"] if best else None,
        },
        "best_assignment": _compact_evaluation(best) if best else None,
        "selected_assignment": (
            _compact_evaluation(selected) if status == "blocked" else None
        ),
        "notes": report_notes,
        "cost_comparison": cost_comparison,
        "naive_independent_plan": naive,
        "blockers": blockers,
    }

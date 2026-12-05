"""Allocate actual attachment occurrences to sign-batch receipts.

Rules enforced (from the warehouse review policy):

1. A receipt matches an occurrence only when its candidate references that
   physical occurrence (source file, enclosing Message-ID and MIME path), the
   filename agrees and the receipt digest equals the occurrence digest on the
   receipt's own basis (``content`` or ``representation``).
2. One sign batch must complete every one of its receipts against a single
   actual attachment occurrence. If each receipt matches something but no one
   occurrence satisfies them all, the batch is in conflict, even though every
   digest verifies in isolation.
3. Two batches may not consume the same occurrence unless a trusted transit
   relation explicitly authorises reuse. Identical Message-IDs never imply
   reuse on their own.
4. A receipt whose candidate occurrence is absent (a missing MIME layer or an
   outer-envelope-only file) is reported as unproven, naming the candidate that
   could not be established.
"""

import json
from pathlib import Path

from audit.hashing import CONTENT, REPRESENTATION
from audit.index_mail import index_all, physical_key

ALLOCATED = "allocated"
CONFLICT = "conflict"
UNPROVEN = "unproven"


def _load_json(path):
    """Load a JSON file."""
    return json.loads(Path(path).read_text())


def _key_ref(candidate):
    """Return the (source_file, message_id, mime_path) reference tuple."""
    return (
        candidate.get("source_file"),
        candidate["message_id"],
        candidate["mime_path"],
    )


def _resolve_occurrence(candidate, occurrences):
    """Resolve a candidate reference to indexed physical occurrences.

    Args:
        candidate (dict): candidate reference from the receipt table.
        occurrences (list[dict]): indexed attachment occurrences.

    Returns:
        list[dict]: all occurrences matching the reference, possibly empty.
    """
    matches = []
    for occurrence in occurrences:
        if occurrence["message_id"] != candidate["message_id"]:
            continue
        if occurrence["mime_path"] != candidate["mime_path"]:
            continue
        source = candidate.get("source_file")
        if source is not None and occurrence["source_file"] != source:
            continue
        matches.append(occurrence)
    return matches


def _receipt_matches(receipt, candidates, occurrences):
    """Find every occurrence satisfying one receipt.

    Args:
        receipt (dict): the receipt record.
        candidates (list[dict]): candidate references for the receipt.
        occurrences (list[dict]): indexed attachment occurrences.

    Returns:
        list[dict]: matching occurrences.
    """
    matches = []
    for candidate in candidates:
        for occurrence in _resolve_occurrence(candidate, occurrences):
            if occurrence["filename"] != receipt["filename"]:
                continue
            digest = occurrence["digests"][receipt["basis"]]
            if digest == receipt["digest"]:
                matches.append(occurrence)
    return matches


def _missing_candidate_reasons(receipt, candidates, occurrences):
    """Explain why each non-matching candidate could not be established.

    Args:
        receipt (dict): the receipt record.
        candidates (list[dict]): its candidate references.
        occurrences (list[dict]): indexed attachment occurrences.

    Returns:
        list[str]: human-readable reasons, one per unresolved candidate.
    """
    reasons = []
    for candidate in candidates:
        resolved = _resolve_occurrence(candidate, occurrences)
        ref = _key_ref(candidate)
        if not resolved:
            reasons.append(
                f"candidate {ref} not present: the referenced MIME layer is "
                "missing from that source file"
            )
            continue
        for occurrence in resolved:
            digest = occurrence["digests"][receipt["basis"]]
            if digest != receipt["digest"]:
                reasons.append(
                    f"candidate {ref} present but {receipt['basis']} digest "
                    "does not match the receipt"
                )
    return reasons


def _reuse_allowed(relations, message_id_left, message_id_right):
    """Whether a trusted relation explicitly permits reuse between messages.

    Args:
        relations (list[dict]): transit relation records.
        message_id_left (str): one enclosing Message-ID.
        message_id_right (str): the other enclosing Message-ID.

    Returns:
        bool: True only when a trusted relation authorises reuse.
    """
    for relation in relations:
        if not relation.get("trusted") or not relation.get("allows_reuse"):
            continue
        endpoints = {relation["from_message"], relation["to_message"]}
        if {message_id_left, message_id_right} <= endpoints:
            return True
    return False


def _batch_reports(receipts, candidate_map, occurrences):
    """Evaluate every sign batch and its receipts independently.

    Args:
        receipts (list[dict]): all receipt records.
        candidate_map (dict): receipt id to candidate reference list.
        occurrences (list[dict]): indexed attachment occurrences.

    Returns:
        tuple[list[dict], list[dict]]: receipt reports and batch summaries.
    """
    batches = {}
    for receipt in receipts:
        batches.setdefault(receipt["sign_batch"], []).append(receipt)

    receipt_reports = []
    batch_summaries = []
    for batch_id in sorted(batches):
        batch_receipts = sorted(
            batches[batch_id], key=lambda item: item["receipt_id"]
        )
        per_receipt = []
        for receipt in batch_receipts:
            candidates = candidate_map[receipt["receipt_id"]]
            matches = _receipt_matches(receipt, candidates, occurrences)
            per_receipt.append(
                {
                    "receipt": receipt,
                    "candidates": candidates,
                    "matches": matches,
                }
            )

        match_sets = [
            set(map(physical_key, item["matches"])) for item in per_receipt
        ]
        common = set.intersection(*match_sets) if match_sets else set()

        chosen_key = None
        if common:
            chosen_key = sorted(common)[0]
        status = ALLOCATED if common else CONFLICT
        unproven = [
            item
            for item in per_receipt
            if not item["matches"]
        ]
        if unproven:
            status = UNPROVEN

        for item in per_receipt:
            receipt = item["receipt"]
            individual_pass = bool(item["matches"])
            if chosen_key and physical_key_in(item["matches"], chosen_key):
                allocation = chosen_key
                receipt_status = ALLOCATED
            elif status == UNPROVEN and not item["matches"]:
                allocation = None
                receipt_status = UNPROVEN
            else:
                allocation = None
                receipt_status = status
            receipt_reports.append(
                {
                    "receipt_id": receipt["receipt_id"],
                    "sign_batch": receipt["sign_batch"],
                    "date": receipt["date"],
                    "filename": receipt["filename"],
                    "basis": receipt["basis"],
                    "digest": receipt["digest"],
                    "mime_path_on_receipt": receipt.get("mime_path"),
                    "individual_digest_pass": individual_pass,
                    "status": receipt_status,
                    "allocation": _allocation_ref(allocation, occurrences),
                    "matching_occurrences": [
                        _occurrence_ref(occ) for occ in item["matches"]
                    ],
                    "rejected_candidate_reasons": _missing_candidate_reasons(
                        receipt, item["candidates"], occurrences
                    ),
                }
            )

        batch_summaries.append(
            {
                "sign_batch": batch_id,
                "receipts": [
                    item["receipt"]["receipt_id"] for item in per_receipt
                ],
                "status": status,
                "chosen_occurrence": _allocation_ref(chosen_key, occurrences),
                "note": _batch_note(status, per_receipt),
            }
        )

    return receipt_reports, batch_summaries


def physical_key_in(matches, key):
    """Whether a physical key occurs among matched occurrences."""
    return any(physical_key(occurrence) == key for occurrence in matches)


def _occurrence_ref(occurrence):
    """Serialize the identifying reference of one occurrence."""
    return {
        "source_file": occurrence["source_file"],
        "message_id": occurrence["message_id"],
        "mime_path": occurrence["mime_path"],
    }


def _allocation_ref(key, occurrences):
    """Build the full allocation record for a chosen physical key."""
    if key is None:
        return None
    for occurrence in occurrences:
        if physical_key(occurrence) == key:
            return {
                "source_file": occurrence["source_file"],
                "message_id": occurrence["message_id"],
                "mime_path": occurrence["mime_path"],
                "filename": occurrence["filename"],
                "encoding_location": occurrence["encoding_location"],
                "content_digest": occurrence["digests"][CONTENT],
                "representation_digest": occurrence["digests"][REPRESENTATION],
            }
    return None


def _batch_note(status, per_receipt):
    """Produce a short explanation for a batch status."""
    if status == ALLOCATED:
        return "all receipts resolve to one shared actual attachment"
    if status == UNPROVEN:
        ids = [
            item["receipt"]["receipt_id"]
            for item in per_receipt
            if not item["matches"]
        ]
        return "no provable occurrence for receipt(s): " + ", ".join(ids)
    return (
        "each receipt verifies separately but no single attachment "
        "serves all"
    )


def run_audit(mail_dir, receipt_dir, table_dir, scenario):
    """Run the full allocation audit for one candidate scenario.

    Args:
        mail_dir (str | Path): directory of original EML files.
        receipt_dir (str | Path): directory of receipt JSON files.
        table_dir (str | Path): directory holding reference tables.
        scenario (str): key into ``receipt_candidates.json``.

    Returns:
        dict: receipt reports, batch summaries and reuse findings.
    """
    mail_paths = sorted(Path(mail_dir).glob("*.eml"))
    occurrences = index_all(mail_paths)

    receipts = [
        _load_json(path)
        for path in sorted(Path(receipt_dir).glob("*.json"))
    ]
    candidate_table = _load_json(Path(table_dir) / "receipt_candidates.json")
    candidate_map = {
        receipt_id: candidates
        for receipt_id, candidates in candidate_table[scenario].items()
    }
    relations = _load_json(Path(table_dir) / "transit_relations.json")

    receipt_reports, batch_summaries = _batch_reports(
        receipts, candidate_map, occurrences
    )

    reuse_findings = _reuse_findings(batch_summaries, relations)
    return {
        "scenario": scenario,
        "receipt_reports": receipt_reports,
        "batch_summaries": batch_summaries,
        "reuse_findings": reuse_findings,
    }


def _reuse_findings(batch_summaries, relations):
    """Detect two batches consuming the same occurrence without permission.

    Args:
        batch_summaries (list[dict]): per-batch evaluation results.
        relations (list[dict]): trusted transit relations.

    Returns:
        list[dict]: one finding per unauthorised shared occurrence.
    """
    chosen = [
        (summary["sign_batch"], summary["chosen_occurrence"])
        for summary in batch_summaries
        if summary["chosen_occurrence"]
    ]
    findings = []
    for index, (batch_left, ref_left) in enumerate(chosen):
        for batch_right, ref_right in chosen[index + 1:]:
            if (
                ref_left["source_file"],
                ref_left["message_id"],
                ref_left["mime_path"],
            ) != (
                ref_right["source_file"],
                ref_right["message_id"],
                ref_right["mime_path"],
            ):
                continue
            if _reuse_allowed(
                relations, ref_left["message_id"], ref_right["message_id"]
            ):
                continue
            findings.append(
                {
                    "status": CONFLICT,
                    "batches": [batch_left, batch_right],
                    "shared_occurrence": ref_left,
                    "reason": "no trusted transit relation authorises reuse",
                }
            )
    return findings

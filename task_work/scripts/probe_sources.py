"""Probe every registered reader against the sources and solve slot allocation."""
import json
import os
import sys

from fontTools.ttLib import TTFont

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from recognizer import lookup_name, field_name_id  # noqa: E402

FONTS = os.path.abspath(os.path.join(HERE, "..", "fonts"))
OUT = os.path.abspath(os.path.join(HERE, "..", "out"))


def load_registry():
    with open(os.path.join(HERE, "registry.json"), encoding="utf-8") as fp:
        return json.load(fp)


def open_sources(registry):
    return {
        name: TTFont(os.path.join(FONTS, name))
        for name in sorted({field["source"] for field in registry["fields"]})
    }


def resolve_for_report(font, field, order):
    resolved = field_name_id(font, field)
    if isinstance(resolved, dict):
        return {
            key: lookup_name(font["name"], name_id, order)
            for key, name_id in resolved.items()
        }
    return lookup_name(font["name"], resolved, order)


def probe_sources(registry, sources):
    report = {}
    for field in registry["fields"]:
        font = sources[field["source"]]
        entry = {
            "field": field["id"],
            "source": field["source"],
            "source_nameid": field["source_nameid"],
            "reads": {},
        }
        for machine_id in field["machines"]:
            order = registry["machines"][machine_id]["search_order"]
            entry["reads"][machine_id] = resolve_for_report(font, field, order)
        report[field["id"]] = entry
    return report


def approved_index(field):
    return {
        (platform_id, plat_enc_id, lang_id): string
        for platform_id, plat_enc_id, lang_id, string in field["approved_records"]
    }


def first_hit(records, order):
    for triplet in map(tuple, order):
        if triplet in records:
            return triplet, records[triplet]
    return None


def compatibility_blockers(field, machines, slot_records, incumbents):
    """Return rejection reasons, or [] when the field may share the slot.

    The merged slot must keep every affected reader on its approved actual
    record, including readers of fields already sharing the slot.
    """
    expected = approved_index(field)
    blockers = []

    # Same platform/encoding/language must never carry two different strings.
    for triplet, string in expected.items():
        if triplet in slot_records and slot_records[triplet] != string:
            blockers.append(
                f"record conflict on {triplet}: slot has {slot_records[triplet]!r}, "
                f"field requires {string!r}"
            )

    merged = dict(slot_records)
    merged.update(expected)

    affected = [field] + incumbents
    for incumbent in affected:
        incumbent_expected = approved_index(incumbent)
        for machine_id in incumbent["machines"]:
            order = machines[machine_id]["search_order"]
            expected_hit = first_hit(incumbent_expected, order)
            actual_hit = first_hit(merged, order)
            if expected_hit is None:
                blockers.append(
                    f"{incumbent['id']}@{machine_id}: no approved record in search order"
                )
            elif actual_hit is None:
                blockers.append(f"{incumbent['id']}@{machine_id}: no record exists after merge")
            elif actual_hit != expected_hit:
                blockers.append(
                    f"{incumbent['id']}@{machine_id}: merged slot resolves "
                    f"{actual_hit[0]}={actual_hit[1]!r}, approved read is "
                    f"{expected_hit[0]}={expected_hit[1]!r}"
                )
    return blockers


def solve(registry):
    machines = registry["machines"]
    allowlist = registry["custom_nameid_allowlist"]
    fields = registry["fields"]
    priority = registry["handover_priority"]
    ordered = sorted(fields, key=lambda f: priority.index(f["id"]))

    slots = {name_id: {} for name_id in allowlist}
    slot_incumbents = {name_id: [] for name_id in allowlist}
    assignment = {}
    decisions = []

    for field in ordered:
        if field["frozen"] or not field["redirect_approved"]:
            candidates = [field["source_nameid"]]
        else:
            candidates = list(allowlist)

        placed = None
        for name_id in candidates:
            blockers = compatibility_blockers(
                field, machines, slots[name_id], slot_incumbents[name_id]
            )
            if not blockers:
                placed = name_id
                break
            decisions.append(
                {
                    "field": field["id"],
                    "slot_tried": name_id,
                    "verdict": "rejected",
                    "reasons": blockers,
                }
            )

        if placed is None:
            raise RuntimeError(
                f"no allowlisted slot fits field {field['id']}; "
                f"last reasons: {decisions[-1]}"
            )

        for triplet, string in approved_index(field).items():
            existing = slots[placed].get(triplet)
            if existing is not None and existing != string:
                raise RuntimeError(
                    f"slot {placed} triplet {triplet} conflict: {existing!r} vs {string!r}"
                )
            slots[placed][triplet] = string
        slot_incumbents[placed].append(field)
        assignment[field["id"]] = placed
        decisions.append(
            {
                "field": field["id"],
                "slot_tried": placed,
                "verdict": "placed",
                "reasons": [],
            }
        )

    used = set(assignment.values())
    return {
        "assignment": assignment,
        "slot_records": {
            str(name_id): [
                {"platformID": p, "platEncID": e, "langID": l, "string": s}
                for (p, e, l), s in sorted(records.items())
            ]
            for name_id, records in slots.items()
            if name_id in used
        },
        "decisions": decisions,
        "used_slot_count": len(used),
        "used_slots": sorted(used),
    }


def main():
    registry = load_registry()
    sources = open_sources(registry)
    report = probe_sources(registry, sources)
    solution = solve(registry)
    os.makedirs(OUT, exist_ok=True)
    payload = {"source_reads": report, "solution": solution}
    with open(os.path.join(OUT, "analysis.json"), "w", encoding="utf-8") as fp:
        json.dump(payload, fp, ensure_ascii=False, indent=2)
    print(json.dumps(payload, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

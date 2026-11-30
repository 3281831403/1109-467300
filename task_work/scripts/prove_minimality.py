"""Exhaustive proof that fewer than the greedy slot count cannot work."""
import itertools
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from probe_sources import approved_index, compatibility_blockers, first_hit, load_registry  # noqa: E402

OUT = os.path.abspath(os.path.join(HERE, "..", "out"))


def evaluate(registry, assignment):
    machines = registry["machines"]
    slots = {name_id: {} for name_id in registry["custom_nameid_allowlist"]}
    incumbents = {name_id: [] for name_id in registry["custom_nameid_allowlist"]}
    for field in registry["fields"]:
        name_id = assignment[field["id"]]
        blockers = compatibility_blockers(field, machines, slots[name_id], incumbents[name_id])
        if blockers:
            return False, blockers
        for triplet, string in approved_index(field).items():
            slots[name_id][triplet] = string
        incumbents[name_id].append(field)
    return True, []


def main():
    registry = load_registry()
    allowlist = registry["custom_nameid_allowlist"]
    movable = [
        field["id"]
        for field in registry["fields"]
        if not field["frozen"] and field["redirect_approved"]
    ]
    fixed = {
        field["id"]: field["source_nameid"]
        for field in registry["fields"]
        if field["frozen"] or not field["redirect_approved"]
    }

    feasible = []
    total = 0
    for combo in itertools.product(allowlist, repeat=len(movable)):
        total += 1
        assignment = dict(fixed)
        assignment.update(dict(zip(movable, combo)))
        ok, _ = evaluate(registry, assignment)
        if ok:
            feasible.append((len(set(assignment.values())), assignment))

    feasible.sort(key=lambda item: item[0])
    minimum = feasible[0][0]
    result = {
        "assignments_evaluated": total,
        "feasible_count": len(feasible),
        "minimum_distinct_slots": minimum,
        "greedy_uses": len(set(
            json.load(open(os.path.join(OUT, "analysis.json")))["solution"]["assignment"].values()
        )),
        "sample_minimal_assignment": feasible[0][1],
        "two_slot_feasible": any(count < 3 for count, _ in feasible),
    }
    with open(os.path.join(OUT, "minimality.json"), "w", encoding="utf-8") as fp:
        json.dump(result, fp, ensure_ascii=False, indent=2)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if result["two_slot_feasible"] or minimum != 3:
        raise SystemExit("minimality proof failed")


if __name__ == "__main__":
    main()

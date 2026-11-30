"""Audit a sheet reorder against the shift's lift rules.

A move lifts one contiguous block of tickets that is currently on the table and
re-inserts it, order intact, into a different gap.  A move may lift at most
``max_lift`` tickets and may not contain a ticket carrying the original-position
stamp (stamped tickets never leave the table, though other blocks may be moved
across them).

Given the start order and the target order this computes the minimum number of
moves and, for every ticket, whether some minimum-move replay lifts it and
whether some minimum-move replay leaves it on the table the whole time.  If the
target is unreachable under the rules it says so instead of guessing.
"""

import argparse
import csv
import json
import sys
from collections import deque
from dataclasses import dataclass, replace


@dataclass(frozen=True)
class Ticket:
    uid: str
    name: str
    sealed: bool = False


@dataclass(frozen=True)
class Move:
    lifted: tuple
    start: int
    gap: int


class TooManyStates(Exception):
    pass


def moves(state, max_lift):
    """Yield (lifted_block, next_state) for every legal move from ``state``."""
    n = len(state)
    for i in range(n):
        if state[i].sealed:
            continue
        for j in range(i + 1, min(n, i + max_lift) + 1):
            if state[j - 1].sealed:
                break
            block = state[i:j]
            rest = state[:i] + state[j:]
            for gap in range(len(rest) + 1):
                if gap == i:
                    continue
                yield block, rest[:gap] + block + rest[gap:]


def distances(start, max_lift, limit):
    dist = {start: 0}
    parent = {start: None}
    queue = deque([start])
    while queue:
        state = queue.popleft()
        for block, nxt in moves(state, max_lift):
            if nxt in dist:
                continue
            dist[nxt] = dist[state] + 1
            parent[nxt] = (state, block)
            if len(dist) > limit:
                raise TooManyStates(len(dist))
            queue.append(nxt)
    return dist, parent


def path_to(parent, state):
    steps = []
    while parent[state] is not None:
        prev, block = parent[state]
        steps.append((prev, block, state))
        state = prev
    steps.reverse()
    return steps


def optimal_edges(start, goal, max_lift, limit):
    """Return (D, forward parent, backward parent, list of optimal edges)."""
    fwd, fwd_parent = distances(start, max_lift, limit)
    if goal not in fwd:
        return None, fwd_parent, None, []
    bwd, bwd_parent = distances(goal, max_lift, limit)
    goal_dist = fwd[goal]
    edges = []
    for state, d in fwd.items():
        if d >= goal_dist:
            continue
        for block, nxt in moves(state, max_lift):
            if bwd.get(nxt, goal_dist + 10) + d + 1 == goal_dist:
                edges.append((state, block, nxt))
    return goal_dist, fwd_parent, bwd_parent, edges


def avoid_item(start, goal, item, max_lift, limit):
    """True if some minimum-length replay never lifts ``item``."""
    fwd, _ = distances(start, max_lift, limit)
    shortest = fwd.get(goal)
    if shortest is None:
        return False
    dist = {start: 0}
    queue = deque([start])
    while queue:
        state = queue.popleft()
        if dist[state] >= shortest:
            continue
        for block, nxt in moves(state, max_lift):
            if any(t.uid == item for t in block):
                continue
            if nxt in dist:
                continue
            dist[nxt] = dist[state] + 1
            queue.append(nxt)
    return dist.get(goal) == shortest


def align(start, goal):
    """Map the goal order onto the start's ticket objects, so sealed flags agree."""
    by_uid = {t.uid: t for t in start}
    if len(by_uid) != len(start):
        raise SystemExit("duplicate material numbers in the start order")
    if sorted(by_uid) != sorted(t.uid for t in goal):
        raise SystemExit("the two exports do not hold the same tickets")
    return tuple(by_uid[t.uid] for t in goal)


def analyse(start, goal, max_lift, limit=2_000_000):
    """Full report for one start/goal pair under one shift rule."""
    goal = align(start, goal)
    shortest, fwd_parent, bwd_parent, edges = optimal_edges(
        start, goal, max_lift, limit
    )
    if shortest is None:
        return {"reachable": False}
    lifted_uid = set()
    for _state, block, _nxt in edges:
        lifted_uid.update(t.uid for t in block)
    tickets = []
    for ticket in start:
        can_lift = (not ticket.sealed) and ticket.uid in lifted_uid
        can_stay = avoid_item(start, goal, ticket.uid, max_lift, limit)
        if ticket.sealed:
            status = "stamped; never lifted"
        elif can_lift and can_stay:
            status = "either"
        elif can_lift:
            status = "must be lifted"
        else:
            status = "never lifted (stays through)"
        tickets.append(
            {
                "uid": ticket.uid,
                "name": ticket.name,
                "sealed": ticket.sealed,
                "can_be_lifted": can_lift,
                "can_stay_all": can_stay,
                "status": status,
            }
        )
    return {
        "reachable": True,
        "moves": shortest,
        "tickets": tickets,
        "edges": edges,
        "fwd_parent": fwd_parent,
        "bwd_parent": bwd_parent,
    }


def witness_for(start, goal, report, predicate, max_lift):
    """Return a shortest replay whose lifted set satisfies ``predicate``."""
    for state, block, nxt in report["edges"]:
        full = (
            path_to(report["fwd_parent"], state)
            + [(state, block, nxt)]
            + path_to(report["bwd_parent"], nxt)
        )
        lifted = [t for _s, b, _n in full for t in b]
        if predicate(lifted):
            return full
    return None


def replay(start, steps):
    state = start
    for _prev, block, nxt in steps:
        state = nxt
    return state


def describe(steps):
    lines = []
    for number, (prev, block, nxt) in enumerate(steps, 1):
        names = ",".join(t.name for t in block)
        lines.append(f"{number}. lift [{names}] -> order {' '.join(t.name for t in nxt)}")
    return lines


def load_csv_orders(previous, current, key, sealed_ids):
    def read(path):
        with open(path, newline="", encoding="utf-8-sig") as fp:
            return list(csv.DictReader(fp))

    before, after = read(previous), read(current)
    if not before or not after:
        raise SystemExit("one of the CSV files is empty")
    key = key or ("物料号" if "物料号" in before[0] else next(iter(before[0])))

    def profile(row):
        return tuple(sorted((k, v) for k, v in row.items() if k != key))

    old = {row[key]: profile(row) for row in before}
    new = {row[key]: profile(row) for row in after}
    if len(old) != len(before) or len(new) != len(after):
        raise SystemExit("the key column is not unique in one of the files")
    if set(old) != set(new):
        raise SystemExit(
            "ticket sets differ between the two exports; that is not a pure reorder"
        )
    changed = [k for k in old if old[k] != new[k]]
    if changed:
        raise SystemExit(
            "ticket contents differ for: " + ", ".join(sorted(changed))
        )
    start = tuple(
        Ticket(uid=row[key], name=row[key], sealed=row[key] in sealed_ids)
        for row in before
    )
    goal = tuple(
        Ticket(uid=row[key], name=row[key], sealed=row[key] in sealed_ids)
        for row in after
    )
    return start, goal


def emit(start, goal, max_lift, as_json, show_witness):
    report = analyse(start, goal, max_lift)
    if as_json:
        print(json.dumps(report, indent=2, ensure_ascii=False, default=str))
        return 0
    if not report["reachable"]:
        print(
            f"UNREACHABLE: no sequence of moves (max {max_lift} per lift) "
            "turns the start order into the target under this rule."
        )
        return 2
    print(f"minimum moves: {report['moves']}")
    print()
    print(f"{'ticket':>8}  {'stamped':>7}  {'can lift':>8}  {'can stay':>8}  status")
    for row in report["tickets"]:
        print(
            f"{row['name']:>8}  {str(row['sealed']):>7}  "
            f"{str(row['can_be_lifted']):>8}  {str(row['can_stay_all']):>8}  "
            f"{row['status']}"
        )
    print()
    lifted = witness_for(
        start, goal, report, lambda got: bool(got), max_lift
    )
    staying = witness_for(
        start, goal, report, lambda got: not got, max_lift
    )
    for title, steps in (("witness (all lifted)", lifted), ("witness (none lifted)", staying)):
        if steps is None:
            continue
        print(title + ":")
        for line in describe(steps):
            print("  " + line)
        print()
    if show_witness:
        for row in report["tickets"]:
            if not row["can_be_lifted"]:
                continue
            steps = witness_for(
                start,
                goal,
                report,
                lambda got, uid=row["uid"]: any(t.uid == uid for t in got),
                max_lift,
            )
            print(f"witness lifting {row['name']}:")
            for line in describe(steps):
                print("  " + line)
            print()
    return 0


def demo():
    def tickets(names, sealed=()):
        return tuple(Ticket(uid=n, name=n, sealed=n in sealed) for n in names)

    start = tickets("abcdef")
    goal = tickets("deabcf")
    print("case 1: start a,b,c,d,e,f -> d,e,a,b,c,f; max 3; no stamp")
    emit(start, goal, 3, False, False)
    print("case 2: same target; a stamped")
    emit(tickets("abcdef", {"a"}), goal, 3, False, False)
    print("case 3: unreachable target a,b,c,d,f,e with max 1")
    emit(start, tickets("abcdfe"), 1, False, False)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("previous", nargs="?", help="CSV before the shift handoff")
    parser.add_argument("current", nargs="?", help="CSV after the shift handoff")
    parser.add_argument("--key", help="column with the material number")
    parser.add_argument(
        "--sealed",
        default="",
        help="comma-separated material numbers carrying the original-position stamp",
    )
    parser.add_argument(
        "--max-lift", type=int, default=3, help="most tickets one lift may take"
    )
    parser.add_argument("--json", action="store_true", help="machine-readable report")
    parser.add_argument(
        "--witness",
        action="store_true",
        help="also print one witness replay per liftable ticket",
    )
    parser.add_argument("--demo", action="store_true", help="run the worked examples")
    parser.add_argument("--limit", type=int, default=2_000_000)
    args = parser.parse_args(argv)
    if args.demo:
        return demo()
    if not args.previous or not args.current:
        parser.error("give two CSV files, or --demo")
    if args.max_lift < 1:
        parser.error("--max-lift must be at least 1")
    sealed = {s.strip() for s in args.sealed.split(",") if s.strip()}
    try:
        start, goal = load_csv_orders(args.previous, args.current, args.key, sealed)
        return emit(start, goal, args.max_lift, args.json, args.witness)
    except TooManyStates as exc:
        print(f"state space too large ({exc} states); tighten --max-lift", file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())

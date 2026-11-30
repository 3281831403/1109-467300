"""End-to-end demonstration for the warehouse label prefix problem.

Run with the repository virtualenv::

    .venv/bin/python demo.py
"""

import time

from hashids import Hashids
from hashid_prefix import (
    BatchRule,
    Warehouse,
    brute_force_hits,
    native_window_audit,
)

SALT = "wh-7"
ALPHABET = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
# Numbers the question asks to compare.
WITNESS = (1, 101, 201)


def section(title):
    print("\n" + "=" * 72)
    print(title)
    print("=" * 72)


def main():
    # Two parameter sets share alphabet and salt; the second raises the
    # minimum printed length so guard/padding characters appear.
    natural = BatchRule(SALT, 0, ALPHABET)
    padded = BatchRule(SALT, 10, ALPHABET)
    guard_group = BatchRule(SALT, 4, ALPHABET)

    section("1. Same parameters encode 1, 101, 201; native encode accepted")
    for number in WITNESS:
        print("n=%3d  natural=%-8s  padded(ml=10)=%s"
              % (number, natural.label(number), padded.label(number)))
    # Small windows are accepted directly against the library's own encode.
    native_window_audit(natural, 0, 400)
    native_window_audit(padded, 0, 400)
    native_window_audit(guard_group, 0, 400)
    print("engine labels == Hashids.encode for every n in [0, 400), all groups")

    section("2. Prefix on a real guard character (no stripping allowed)")
    guard_prefix = guard_group.label(1)[0]
    print("guard alphabet:", guard_group.guards)
    print("prefix %r is a guard; guard chars never occur in the base alphabet"
          % guard_prefix)
    print("natural group count (cannot contain guards):",
          natural.count(0, 260, guard_prefix))
    print("guard group count:", guard_group.count(0, 260, guard_prefix))
    print("guard group earliest/kth:",
          guard_group.earliest(0, 260, guard_prefix),
          guard_group.kth(0, 260, guard_prefix, 3))
    print("matched labels:",
          [(n, guard_group.label(n))
           for n in guard_group.list_hits(0, 260, guard_prefix)[:4]])

    section("3. Prefix on a padding character: same number, two outcomes")
    pad_prefix = padded.label(1)[:2]
    print("prefix %r sits on padding added only by the ml=10 group" % pad_prefix)
    for number in WITNESS:
        n_hit = natural.label(number).startswith(pad_prefix)
        p_hit = padded.label(number).startswith(pad_prefix)
        print("n=%3d natural=%-8s hit=%-5s | padded=%-12s hit=%s"
              % (number, natural.label(number), n_hit,
                 padded.label(number), p_hit))
    print("counts on [0,260): natural=%d padded=%d (both match brute force)"
          % (natural.count(0, 260, pad_prefix),
             padded.count(0, 260, pad_prefix)))
    assert brute_force_hits(natural, 0, 260, pad_prefix) == \
        natural.list_hits(0, 260, pad_prefix)
    assert brute_force_hits(padded, 0, 260, pad_prefix) == \
        padded.list_hits(0, 260, pad_prefix)

    section("4. Carry edge at base b^2 (b = %d, edge = %d)"
            % (natural.base_size, natural.base_size ** 2))
    edge = natural.base_size ** 2
    for number in range(edge - 2, edge + 2):
        print("n=%4d label=%-6s body digits=%d"
              % (number, natural.label(number),
                 len(natural.core(number)) - 1))
    edge_hits = natural.list_hits(edge - 4, edge + 4, natural.label(edge)[:2])
    print("prefix %r hits near the edge (numeric order):"
          % natural.label(edge)[:2],
          [(n, natural.label(n)) for n in edge_hits])

    section("5. Overlapping shifts: one ticket once per parameter set")
    house = Warehouse()
    house.add_batch("previous-shift", natural, 50, 150)
    house.add_batch("this-shift", natural, 100, 250)      # overlaps [100,150)
    house.add_batch("reprinted-ml10", padded, 60, 120)     # other parameters
    prefix = "N"
    natural_merged = natural.count(50, 250, prefix)
    padded_separate = padded.count(60, 120, prefix)
    print("prefix %r: natural piles overlap on [100,150) but merge to [50,250)"
          % prefix)
    print("  natural merged hits =", natural_merged,
          "(not the sum of the two overlapping piles)")
    print("  separate ml=10 receipts =", padded_separate)
    print("  warehouse total =", house.count(prefix),
            "=", natural_merged, "+", padded_separate)
    assert house.count(prefix) == natural_merged + padded_separate
    natural_tickets = natural.list_hits(50, 250, prefix)
    padded_tickets = padded.list_hits(60, 120, prefix)
    print("  natural receipt numbers:", natural_tickets)
    print("  ml=10 receipt numbers:", padded_tickets,
          "(a separate pile even where the numbers overlap)")
    overlap_number = next((n for n in padded_tickets if n in natural_tickets),
                          None)
    if overlap_number is not None:
        print("  ticket n=%d appears once in the merged natural pile and once "
              "in the ml=10 pile: %r | %r"
              % (overlap_number, natural.label(overlap_number),
                 padded.label(overlap_number)))
    else:
        print("  the two piles use different parameters, so each keeps its own "
              "receipt regardless of number")

    section("6. One billion consecutive numbers, no per-label generation")
    big_low, big_high = 0, 10 ** 9
    big_prefix = natural.label(777)[:2]
    started = time.perf_counter()
    big_count = natural.count(big_low, big_high, big_prefix)
    first = natural.earliest(big_low, big_high, big_prefix)
    third = natural.kth(big_low, big_high, big_prefix, 3)
    elapsed = time.perf_counter() - started
    print("range [0, 1e9), prefix %r" % big_prefix)
    print("hits=%d earliest=%s (label %r) 3rd=%s (label %r)"
          % (big_count, first, natural.label(first),
             third, natural.label(third)))
    print("computed in %.4f s using residue/digit interval arithmetic" % elapsed)
    # The billion-number answer is self-consistent when the window is split.
    parts = [natural.count(lo, lo + 10 ** 8, big_prefix)
             for lo in range(0, 10 ** 9, 10 ** 8)]
    assert sum(parts) == big_count
    ordered = natural.list_hits(big_low, big_high, big_prefix, limit=3)
    assert ordered == sorted(ordered) and ordered[0] == first
    print("partition into ten 1e8 windows sums to the same total; "
          "ordering is numeric")


if __name__ == "__main__":
    main()

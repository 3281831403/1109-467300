from reorder_audit import Ticket, analyse, replay, witness_for


def tickets(order, sealed=()):
    return tuple(Ticket(uid=n, name=n, sealed=n in sealed) for n in order)


def summary(report):
    return {row["name"]: row["status"] for row in report["tickets"]}


def test_spec_case_one_move_and_liftable_sets():
    start = tickets("abcdef")
    report = analyse(start, tickets("deabcf"), 3)
    assert report["reachable"]
    assert report["moves"] == 1
    assert summary(report)["f"] == "never lifted (stays through)"
    lifted = {
        row["name"] for row in report["tickets"] if row["can_be_lifted"]
    }
    assert lifted == set("abcde")
    for name in "abcde":
        assert witness_for(
            start,
            tickets("deabcf"),
            report,
            lambda got, n=name: any(t.name == n for t in got),
            3,
        )


def test_spec_case_stamped_a_forces_de_lift():
    start = tickets("abcdef", {"a"})
    report = analyse(start, tickets("deabcf"), 3)
    assert report["moves"] == 1
    assert summary(report) == {
        "a": "stamped; never lifted",
        "b": "never lifted (stays through)",
        "c": "never lifted (stays through)",
        "d": "must be lifted",
        "e": "must be lifted",
        "f": "never lifted (stays through)",
    }
    steps = witness_for(
        start, tickets("deabcf"), report, lambda got: bool(got), 3
    )
    assert [t.name for _p, block, _n in steps for t in block] == ["d", "e"]
    assert [t.name for t in replay(start, steps)] == list("deabcf")


def test_adjacent_swap_needs_one_single_lift():
    report = analyse(tickets("abcd"), tickets("abdc"), 2)
    assert report["moves"] == 1
    assert summary(report)["d"] == "either"
    assert summary(report)["c"] == "either"
    assert summary(report)["a"] == "never lifted (stays through)"


def test_reverse_of_six_is_five_lifts():
    start = tickets("abcdef")
    goal = tickets("fedcba")
    report = analyse(start, goal, 1)
    assert report["reachable"]
    assert report["moves"] == 5
    # Each ticket can be the one left alone in some optimum, but a 5-lift
    # replay lifts exactly five, so not every ticket rides along together.
    assert all(row["can_be_lifted"] for row in report["tickets"])
    assert all(row["can_stay_all"] for row in report["tickets"])


def test_stamped_barrier_can_make_target_unreachable():
    # No legal lift can cross the stamped block here, so the target is refused.
    start = tickets("abc", {"b"})
    report = analyse(start, tickets("bac"), 2)
    assert report["reachable"]
    assert report["moves"] == 1
    stuck = analyse(tickets("abcd", {"b", "c"}), tickets("acbd"), 2)
    assert not stuck["reachable"]


def test_no_zero_move_claim_when_order_already_matches():
    report = analyse(tickets("abc"), tickets("abc"), 2)
    assert report["moves"] == 0
    assert all(row["can_stay_all"] for row in report["tickets"])

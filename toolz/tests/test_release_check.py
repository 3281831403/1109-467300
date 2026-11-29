import time

import pytest

from toolz.functoolz import curry, ReleaseCheck, ReleaseRoute


def _route_map(check):
    return {tuple(sorted(route.switches.items())): route for route in check}


class Worker:
    def __init__(self):
        self.calls = 0

    @curry
    def clean(self, feed, /, *labels, row, ruleset, **meta):
        self.calls += 1
        return (self, feed, labels, row, ruleset, meta)


RECORD = (("night",),
          {"row": "live", "ruleset": "strict", "feed": "manifest"})


def _start(worker=None):
    worker = worker or Worker()
    return worker, worker.clean.bind("north")


def test_release_check_result_types():
    _, stage = _start()
    check = stage.release_check([], RECORD)
    assert isinstance(check, ReleaseCheck)
    assert len(check) == 1
    route = list(check)[0]
    assert isinstance(route, ReleaseRoute)
    assert check.ok
    assert check.failures() == []
    assert route.status == "waiting"
    assert route.step is None


def test_prompt_scenario_early_entry():
    worker, stage = _start()
    plan = [
        ("bind", (), {"row": "sample"},
         {"label": "prefill", "switch": "prefill"}),
        ("call", (), {"ruleset": "strict"},
         {"label": "strict", "switch": "strict"}),
    ]
    check = stage.release_check(plan, RECORD)
    assert not check.ok
    failures = check.failures()
    assert len(failures) == 1
    bad = failures[0]
    assert bad.status == "early_entry"
    assert bad.step == "strict"
    assert bad.switches == {"prefill": True, "strict": True}
    # The other three switch assignments stay waiting and bind the record.
    assert len(check) == 4
    for route in check:
        if route is not bad:
            assert route.status == "waiting"
    # The wrapped function body must never run during the check.
    assert worker.calls == 0


def test_prompt_scenario_binds_only_is_ready_bound():
    worker, stage = _start()
    plan = [
        ("bind", (), {"row": "sample"},
         {"label": "prefill", "switch": "prefill"}),
        ("bind", (), {"ruleset": "strict"},
         {"label": "strict", "switch": "strict"}),
    ]
    check = stage.release_check(plan, RECORD)
    assert check.ok
    routes = _route_map(check)
    both = routes[(("prefill", True), ("strict", True))]
    assert both.status == "ready_bound"
    assert worker.calls == 0


def test_prompt_scenario_mutually_exclusive_switch():
    worker, stage = _start()
    plan = [
        ("bind", (), {"row": "sample"},
         {"label": "prefill", "switch": "prefill"}),
        ("call", (), {"ruleset": "strict"},
         {"label": "strict", "switch": "prefill", "when": False}),
    ]
    check = stage.release_check(plan, RECORD)
    assert check.ok
    assert len(check) == 2
    assert {route.switches["prefill"] for route in check} == {True, False}
    assert worker.calls == 0


def test_record_alone_binds_but_remains_waiting():
    _, stage = _start()
    check = stage.release_check([], RECORD)
    route = list(check)[0]
    assert route.status == "waiting"
    assert check.ok


def test_bound_method_carries_instance_and_positional_only_semantics():
    worker, stage = _start()
    check = stage.release_check(
        [("bind", ("a", "b"), {}, {"label": "labels"})],
        RECORD,
    )
    route = list(check)[0]
    assert route.args[0] is worker
    assert route.args[1:] == ("north", "a", "b")
    # feed="manifest" is metadata absorbed by **meta, not a duplicate feed.
    assert check.ok


def test_keyword_override_replaces_earlier_value():
    @curry
    def f(a, *, row):
        return (a, row)

    check = f.bind(1).release_check([
        ("bind", (), {"row": "sample"}, {"label": "s1"}),
        ("bind", (), {"row": "live"}, {"label": "s2"}),
    ])
    route = list(check)[0]
    assert route.kwargs == {"row": "live"}
    assert route.status == "ready_bound"


def test_ordinary_call_complete_is_early_entry_bind_is_ready_bound():
    @curry
    def add(x, y):
        return x + y

    call_check = add.bind(1).release_check(
        [("call", (2,), {}, {"label": "fill"})])
    bind_check = add.bind(1).release_check(
        [("bind", (2,), {}, {"label": "fill"})])
    assert call_check.failures()[0].status == "early_entry"
    assert list(bind_check)[0].status == "ready_bound"


def test_invalid_too_many_positionals_reports_first_step():
    @curry
    def f(a, b, c):
        return (a, b, c)

    check = f.bind(1).release_check([
        ("call", (2, 3, 4), {}, {"label": "overfill", "switch": "s"}),
    ])
    bad = check.failures()[0]
    assert bad.status == "invalid"
    assert bad.step == "overfill"
    assert bad.switches == {"s": True}
    assert _route_map(check)[(("s", False),)].status == "waiting"


def test_invalid_duplicate_keyword_on_bind():
    @curry
    def f(a, b):
        return a + b

    check = f.bind(1).release_check(
        [("bind", (), {"a": 9}, {"label": "dup"})])
    bad = check.failures()[0]
    assert bad.status == "invalid"
    assert bad.step == "dup"


def test_two_routes_report_their_own_first_problem():
    @curry
    def f(x, y, z):
        return x

    check = f.bind(1).release_check([
        ("bind", (2,), {}, {"label": "ok-step", "switch": "p"}),
        ("call", (3, 4), {}, {"label": "bad-step", "switch": "q"}),
    ])
    failures = {
        (tuple(sorted(r.switches.items())), r.status, r.step)
        for r in check.failures()
    }
    assert failures == {
        ((("p", False), ("q", True)), "early_entry", "bad-step"),
        ((("p", True), ("q", True)), "invalid", "bad-step"),
    }


def test_unbindable_record_duplicate_keyword():
    @curry
    def f(a, b, *, c):
        return a

    check = f.bind(1).release_check([], ((2,), {"c": 3, "a": 9}))
    bad = check.failures()[0]
    assert bad.status == "unbindable"
    assert bad.step == "<record>"


def test_unbindable_record_missing_required_keyword():
    @curry
    def f(a, *, b, c):
        return a

    check = f.bind(1).release_check([], ((), {"b": 2}))
    bad = check.failures()[0]
    assert bad.status == "unbindable"
    assert bad.step == "<record>"


def test_undecidable_without_trustworthy_signature():
    class Opaque:
        @property
        def __signature__(self):
            raise ValueError("no signature")

        def __call__(self, x, y):
            return x + y

    check = curry(Opaque()).release_check(
        [("bind", (1,), {}, {"label": "b"})])
    assert list(check)[0].status == "undecidable"


def test_shared_switch_collapses_to_two_routes():
    @curry
    def f(a, b, c, d):
        return (a, b, c, d)

    check = f.bind(1).release_check([
        ("bind", (2,), {}, {"label": "s1", "switch": "feat"}),
        ("bind", (3,), {}, {"label": "s2", "switch": "feat"}),
    ])
    assert len(check) == 2
    assert {tuple(sorted(r.switches.items())) for r in check} == {
        (("feat", False),), (("feat", True),)}


def test_default_label_is_step_index():
    @curry
    def f(a, b):
        return a + b

    check = f.release_check([("call", (1, 2, 3), {})])
    assert check.failures()[0].step == 0


def test_unsignatured_step_always_runs():
    @curry
    def f(a, b):
        return a + b

    check = f.bind(1).release_check([("bind", (2,), {})])
    assert len(check) == 1
    assert list(check)[0].switches == {}
    assert list(check)[0].status == "ready_bound"


def test_when_false_gates_step_on_switch_off():
    @curry
    def f(a, b):
        return a + b

    check = f.bind(1).release_check([
        ("bind", (2,), {}, {"label": "fill", "switch": "s", "when": False}),
    ])
    routes = _route_map(check)
    assert routes[(("s", False),)].status == "ready_bound"
    assert routes[(("s", True),)].status == "waiting"


def test_conflicting_switch_polarity_prunes_infeasible_route():
    @curry
    def f(a, b, c):
        return (a, b, c)

    # The two steps can never run on the same route, so neither route
    # completes the binding and the body stays unreachable.  Distinct
    # keyword names keep the two routes from merging into one shape.
    check = f.bind(1).release_check([
        ("call", (), {"b": 2},
         {"label": "on", "switch": "s", "when": True}),
        ("call", (), {"c": 3},
         {"label": "off", "switch": "s", "when": False}),
    ])
    assert check.ok
    assert len(check) == 2
    assert all(route.status == "waiting" for route in check)


def test_does_not_enumerate_switch_truth_table():
    @curry
    def big(a, *parts, flag, **meta):
        return a

    steps = []
    for i in range(40):
        steps.append(("bind", ("p%d" % i,), {},
                      {"switch": "sw%d" % i, "label": "b%d" % i}))
        steps.append(("call", ("q%d" % i,), {},
                      {"switch": "sw%d" % i, "when": False,
                       "label": "c%d" % i}))
    start = time.time()
    check = big.bind("root").release_check(steps)
    elapsed = time.time() - start
    assert elapsed < 2.0
    # The frontier is bounded by signature shapes, not 2**40 assignments.
    assert len(check) <= len(steps) + 1
    assert check.ok


def test_reused_switch_keeps_all_later_feasible_routes():
    # A switch referenced again by a later step must not be pinned by an
    # earlier shape merge, otherwise a feasible branch gets dropped.
    @curry
    def f(a, b, /, c, *parts, flag, mode="x"):
        return (a, b, c, parts, flag, mode)

    record = (("rec",), {"flag": "F"})
    check = f.bind("A").release_check([
        ("bind", (), {"flag": "k", "mode": "k"},
         {"label": "cfg", "switch": "s0", "when": False}),
        ("call", (1, 2, 3), {},
         {"label": "fill", "switch": "s1", "when": True}),
    ], record)
    routes = _route_map(check)
    # All four switch assignments remain distinct and correctly classified.
    assert routes[(("s0", False), ("s1", False))].status == "unbindable"
    assert routes[(("s0", False), ("s1", True))].status == "early_entry"
    assert routes[(("s0", True), ("s1", False))].status == "unbindable"
    assert routes[(("s0", True), ("s1", True))].status == "waiting"
    assert routes[(("s0", False), ("s1", True))].step == "fill"
    assert len(check) == 4


def test_witness_assignment_reproduces_the_failure():
    @curry
    def f(a, b, c, d):
        return (a, b, c, d)

    plan = [
        ("call", (2,), {}, {"label": "s1", "switch": "x"}),
        ("call", (3, 4), {}, {"label": "s2", "switch": "y"}),
    ]
    check = f.bind(1).release_check(plan)
    bad = check.failures()[0]
    assert bad.status == "early_entry"
    # Replay the witness with bind, which must yield a complete binding.
    cur = f.bind(1)
    for kind, args, kwargs, options in plan:
        if bad.switches[options["switch"]] == options.get("when", True):
            cur = cur.bind(*args, **kwargs)
    from toolz.functoolz import is_valid_args
    assert is_valid_args(cur.func, cur.args, cur.keywords) is True


def test_invalid_step_tuple_raises():
    @curry
    def f(a):
        return a

    with pytest.raises(TypeError):
        f.release_check([["bind"]])
    with pytest.raises(ValueError):
        f.release_check([("nope", (), {})])
    with pytest.raises(TypeError):
        f.release_check([], record=(1,))


def test_already_invalid_start_reports_invalid():
    @curry
    def f(a, b):
        return a + b

    check = f.bind(1, 2, 3).release_check([])
    assert list(check)[0].status == "invalid"

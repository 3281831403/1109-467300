import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from pipefunc.map._locality import (
    DeadlockError,
    LocalIntermediate,
    LocalityScheduler,
    Node,
    SchedulingDeadlockError,
    Task,
    format_size,
    parse_size,
    run_local_tasks,
)

GIB = 1024**3


def test_parse_size() -> None:
    assert parse_size("2GiB") == 2 * GIB
    assert parse_size("3 GiB") == 3 * GIB
    assert parse_size("1GB") == 1_000_000_000
    assert parse_size(5) == 5
    assert format_size(2 * GIB) == "2.00 GiB"
    with pytest.raises(ValueError):
        parse_size("2XiB")
    with pytest.raises(ValueError):
        parse_size(-1)


def _abc_tasks(events: list[tuple[str, str, str | None]] | None = None) -> list[Task]:
    def record(name: str, value: str):
        def run(task: Task, node: str) -> str:
            if events is not None:
                events.append((name, node, None))
            return value

        return run

    return [
        Task(
            "decode-A",
            preferred_nodes=["甲"],
            local_outputs=[LocalIntermediate("shard-A", "2GiB")],
            action=record("decode-A", "A"),
        ),
        Task(
            "calibrate-A",
            local_inputs=["shard-A"],
            local_outputs=[LocalIntermediate("cal-A", "1GiB", remote_readable=True)],
            action=record("calibrate-A", "CA"),
        ),
        Task(
            "despike-A",
            local_inputs=["shard-A"],
            action=record("despike-A", "DA"),
        ),
        Task(
            "decode-B",
            preferred_nodes=["乙"],
            local_outputs=[LocalIntermediate("shard-B", "2GiB")],
            action=record("decode-B", "B"),
        ),
        Task(
            "qc-B",
            local_inputs=["shard-B"],
            action=record("qc-B", "QB"),
        ),
        Task(
            "decode-C",
            preferred_nodes=["甲", "乙"],
            local_outputs=[LocalIntermediate("shard-C", "2GiB")],
            action=record("decode-C", "C"),
        ),
    ]


def test_a_b_c_capacity_and_release_order() -> None:
    events: list[tuple[str, str, str | None]] = []
    scheduler = LocalityScheduler(
        {"甲": "3GiB", "乙": "3GiB"},
        _abc_tasks(events),
        item_id="batch-1",
    )
    result = scheduler.run()
    assert set(result.completed) == {
        "decode-A",
        "calibrate-A",
        "despike-A",
        "decode-B",
        "qc-B",
        "decode-C",
    }

    starts = [(name, node) for name, node, _ in events]
    start_nodes = dict(starts)
    assert start_nodes["decode-A"] == "甲"
    assert start_nodes["decode-B"] == "乙"
    assert start_nodes["despike-A"] == "甲"
    assert start_nodes["qc-B"] == "乙"
    assert start_nodes["decode-C"] == "甲"

    # decode-C is blocked until despike-A released shard-A.
    assert starts.index(("decode-C", "甲")) > starts.index(("despike-A", "甲"))

    # The remote-readable calibration result does not consume local scratch.
    assert scheduler.node_usage == {"甲": 0, "乙": 0}


def test_local_qc_pins_shard_even_after_remote_work() -> None:
    release_order: list[str] = []

    def track(name: str, value: str):
        def run(task: Task, node: str) -> str:
            return value

        return run

    scheduler = LocalityScheduler(
        {"乙": "3GiB"},
        [
            Task(
                "decode-B",
                local_outputs=[LocalIntermediate("shard-B", "2GiB")],
                action=track("decode-B", "B"),
            ),
            Task(
                "remote-summary",
                remote_inputs=["shard-B"],
                func=lambda: "S",
                preferred_nodes=["乙"],
            ),
            Task(
                "qc-B",
                local_inputs=["shard-B"],
                func=lambda: "Q",
            ),
        ],
        on_event=lambda event: release_order.append(event.artifact)
        if event.kind == "release" and event.artifact is not None
        else None,
    )
    result = scheduler.run()
    assert result.completed == {
        "decode-B": "B",
        "remote-summary": "S",
        "qc-B": "Q",
    }
    # shard-B is released only once, after qc-B required it locally.
    assert release_order == ["shard-B"]
    release_event = next(
        e for e in result.events if e.kind == "release" and e.artifact == "shard-B"
    )
    finish_positions = [
        i for i, e in enumerate(result.events) if e.kind == "finish" and e.task == "qc-B"
    ]
    release_position = result.events.index(release_event)
    assert finish_positions and finish_positions[0] < release_position


def test_remote_readable_result_can_be_consumed_elsewhere() -> None:
    scheduler = LocalityScheduler(
        {"甲": "3GiB", "乙": "3GiB"},
        [
            Task(
                "calibrate-A",
                local_outputs=[LocalIntermediate("cal-A", "2GiB", remote_readable=True)],
                preferred_nodes=["甲"],
                func=lambda: "CA",
            ),
            Task(
                "aggregate",
                local_inputs=["cal-A"],
                preferred_nodes=["乙"],
                func=lambda: "AGG",
            ),
        ],
    )
    result = scheduler.run()
    assert result.completed == {"calibrate-A": "CA", "aggregate": "AGG"}
    started = {e.task: e.node for e in result.events if e.kind == "start"}
    assert started["calibrate-A"] == "甲"
    assert started["aggregate"] == "乙"
    assert scheduler.node_usage == {"甲": 0, "乙": 0}


def test_preference_yields_to_constrained_work() -> None:
    scheduler = LocalityScheduler(
        {"甲": "4GiB", "乙": "4GiB"},
        [
            Task(
                "flex",
                preferred_nodes=["甲"],
                local_outputs=[LocalIntermediate("flex-out", "3GiB")],
                func=lambda: "F",
            ),
            Task(
                "only-jia",
                node="甲",
                local_outputs=[LocalIntermediate("jia-out", "2GiB")],
                func=lambda: "J",
            ),
        ],
    )
    result = scheduler.run()
    started = {e.task: e.node for e in result.events if e.kind == "start"}
    assert started == {"flex": "乙", "only-jia": "甲"}
    assert set(result.completed) == {"flex", "only-jia"}


def test_preference_is_soft_when_preferred_node_is_busy() -> None:
    started: dict[str, str] = {}

    def run_a(task: Task, node: str) -> str:
        started["a"] = node
        return "a"

    scheduler = LocalityScheduler(
        {"甲": "3GiB", "乙": "3GiB"},
        [
            Task(
                "a",
                preferred_nodes=["甲"],
                local_outputs=[LocalIntermediate("a-out", "2GiB")],
                action=run_a,
            ),
            Task(
                "b",
                node="甲",
                depends_on=["a"],
                local_outputs=[LocalIntermediate("b-out", "2GiB")],
                func=lambda: "b",
                preferred_nodes=["甲"],
            ),
        ],
    )
    result = scheduler.run()
    assert result.completed["a"] == "a"
    assert result.completed["b"] == "b"


def test_waits_for_running_task_to_release_space() -> None:
    release = threading.Event()
    started: list[str] = []

    def decode_a(task: Task, node: str) -> str:
        started.append("decode-A")
        return "A"

    def despike_a(task: Task, node: str) -> str:
        started.append("despike-A")
        release.set()
        return "DA"

    scheduler = LocalityScheduler(
        {"甲": "3GiB", "乙": "3GiB"},
        [
            Task(
                "decode-A",
                preferred_nodes=["甲"],
                local_outputs=[LocalIntermediate("shard-A", "2GiB")],
                action=decode_a,
            ),
            Task("despike-A", local_inputs=["shard-A"], action=despike_a),
            Task(
                "decode-B",
                preferred_nodes=["乙"],
                local_outputs=[LocalIntermediate("shard-B", "2GiB")],
                func=lambda: "B",
            ),
            Task(
                "decode-C",
                local_outputs=[LocalIntermediate("shard-C", "2GiB")],
                func=lambda: "C",
            ),
        ],
    )
    with ThreadPoolExecutor(max_workers=3) as executor:
        result = scheduler.run(executor=executor)
    assert release.is_set()
    assert "decode-C" in result.completed
    c_node = next(e.node for e in result.events if e.task == "decode-C" and e.kind == "start")
    assert c_node == "甲"


def test_failure_blocks_only_successors() -> None:
    def boom() -> str:
        msg = "decode failed"
        raise ValueError(msg)

    scheduler = LocalityScheduler(
        {"甲": "3GiB", "乙": "3GiB"},
        [
            Task(
                "decode-A",
                preferred_nodes=["甲"],
                local_outputs=[LocalIntermediate("shard-A", "2GiB")],
                func=boom,
            ),
            Task("despike-A", local_inputs=["shard-A"], func=lambda: "DA"),
            Task(
                "decode-B",
                preferred_nodes=["乙"],
                local_outputs=[LocalIntermediate("shard-B", "2GiB")],
                func=lambda: "B",
            ),
            Task("qc-B", local_inputs=["shard-B"], func=lambda: "QB"),
        ],
        item_id="batch-error",
    )
    result = scheduler.run()
    assert "decode-A" in result.failed
    assert result.blocked == ["despike-A"]
    assert result.completed == {"decode-B": "B", "qc-B": "QB"}
    assert scheduler.node_usage == {"甲": 0, "乙": 0}


def test_failure_does_not_raise_when_other_work_remains() -> None:
    def boom() -> str:
        raise RuntimeError("bad")

    tasks = [
        Task(
            "bad",
            local_outputs=[LocalIntermediate("bad-out", "2GiB")],
            func=boom,
        ),
        Task("good", func=lambda: "ok"),
    ]
    result = run_local_tasks({"甲": "3GiB"}, tasks)
    assert result.failed and "bad" in result.failed
    assert result.completed == {"good": "ok"}


def test_deadlock_report_contents() -> None:
    scheduler = LocalityScheduler(
        {"甲": "3GiB", "乙": "3GiB"},
        [
            Task(
                "decode-A",
                preferred_nodes=["甲"],
                local_outputs=[LocalIntermediate("shard-A", "2GiB")],
                func=lambda: "A",
            ),
            Task(
                "keep-A",
                local_inputs=["shard-A"],
                local_outputs=[LocalIntermediate("dup", "2GiB")],
                func=lambda: "K",
            ),
            Task(
                "decode-B",
                preferred_nodes=["乙"],
                local_outputs=[LocalIntermediate("shard-B", "2GiB")],
                func=lambda: "B",
            ),
            Task(
                "decode-C",
                local_outputs=[LocalIntermediate("shard-C", "2GiB")],
                func=lambda: "C",
            ),
        ],
        item_id="batch-dead",
        raise_on_deadlock=False,
    )
    result = scheduler.run()
    assert result.deadlock is not None
    error = result.deadlock
    assert isinstance(error, SchedulingDeadlockError)
    assert isinstance(error, DeadlockError)
    assert error.batch_id == "batch-dead"
    assert error.unstartable == ("keep-A",)
    details = error.details()
    assert details["nodes"]["甲"]["capacity"] == 3 * GIB
    assert details["nodes"]["甲"]["used"] == 2 * GIB
    assert details["occupied"][0]["name"] == "shard-A"
    assert details["occupied"][0]["node"] == "甲"
    text = str(error)
    assert "batch-dead" in text
    assert "shard-A" in text
    assert "keep-A" in text


def test_deadlock_raises_by_default() -> None:
    scheduler = LocalityScheduler(
        {"甲": "3GiB"},
        [
            Task(
                "decode-A",
                local_outputs=[LocalIntermediate("shard-A", "4GiB")],
                func=lambda: "A",
            ),
        ],
        item_id="too-big",
    )
    with pytest.raises(SchedulingDeadlockError, match="too-big"):
        scheduler.run()


def test_no_nodes_available() -> None:
    scheduler = LocalityScheduler({}, [Task("decode-A", func=lambda: "A")], item_id="empty")
    with pytest.raises(SchedulingDeadlockError) as excinfo:
        scheduler.run()
    assert excinfo.value.unstartable == ("decode-A",)
    assert excinfo.value.details()["nodes"] == {}


def test_conflicting_required_locations() -> None:
    scheduler = LocalityScheduler(
        {"甲": "3GiB", "乙": "3GiB"},
        [
            Task(
                "decode-A",
                node="甲",
                local_outputs=[LocalIntermediate("shard-A", "1GiB")],
                func=lambda: "A",
            ),
            Task(
                "decode-B",
                node="乙",
                local_outputs=[LocalIntermediate("shard-B", "1GiB")],
                func=lambda: "B",
            ),
            Task(
                "join",
                local_inputs=["shard-A", "shard-B"],
                func=lambda: "J",
            ),
        ],
        raise_on_deadlock=False,
    )
    result = scheduler.run()
    assert result.deadlock is not None
    assert result.deadlock.unstartable == ("join",)
    assert "conflicting" in str(result.deadlock)


def test_empty_intermediate_released_immediately() -> None:
    scheduler = LocalityScheduler(
        {"甲": "3GiB"},
        [
            Task(
                "decode-A",
                local_outputs=[LocalIntermediate("shard-A", "2GiB")],
                func=lambda: "A",
            ),
        ],
    )
    result = scheduler.run()
    assert result.completed == {"decode-A": "A"}
    assert scheduler.node_usage == {"甲": 0}


def test_local_intermediate_state_tracks_remaining_consumers() -> None:
    scheduler = LocalityScheduler(
        {"甲": "3GiB"},
        [
            Task(
                "decode-A",
                local_outputs=[LocalIntermediate("shard-A", "2GiB")],
                func=lambda: "A",
            ),
            Task("calibrate", local_inputs=["shard-A"], func=lambda: "CA"),
            Task("despike", local_inputs=["shard-A"], func=lambda: "DA"),
        ],
    )
    result = scheduler.run()
    assert set(result.completed) == {"decode-A", "calibrate", "despike"}
    assert scheduler.node_usage == {"甲": 0}


def test_node_specific_executors() -> None:
    used: list[str] = []

    def make(name: str):
        def run(task: Task, node: str) -> str:
            used.append(name)
            return name

        return run

    ex_a = ThreadPoolExecutor(max_workers=1)
    ex_b = ThreadPoolExecutor(max_workers=1)
    try:
        scheduler = LocalityScheduler(
            [
                Node("甲", "3GiB", executor=ex_a),
                Node("乙", "3GiB", executor=ex_b),
            ],
            [
                Task("a", node="甲", action=make("a")),
                Task("b", node="乙", action=make("b")),
            ],
        )
        result = scheduler.run(executor=ThreadPoolExecutor(max_workers=2))
    finally:
        ex_a.shutdown()
        ex_b.shutdown()
    assert result.completed == {"a": "a", "b": "b"}
    assert sorted(used) == ["a", "b"]


def test_config_roundtrip() -> None:
    from pipefunc.map._locality import LocalityConfig

    config = LocalityConfig(
        nodes={"甲": "2GiB"},
        tasks=[Task("a", func=lambda: "a")],
        item_id="cfg",
    )
    result = config.run()
    assert result.completed == {"a": "a"}

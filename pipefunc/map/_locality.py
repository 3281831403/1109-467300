"""Node-aware scheduling for pipelines with local intermediate files.

The regular :func:`pipefunc.map.run_map` and
:func:`pipefunc.map.run_map_eager` schedulers only know about dependencies
between :class:`~pipefunc.PipeFunc` nodes.  That is sufficient when every
intermediate result lives in a shared store, but it is not sufficient for
pipelines that stage large files on a *particular* machine.  This module adds
the missing scheduling layer:

* every worker node has a bounded amount of local scratch space;
* an intermediate file can be pinned to a node and is only released after its
  last *local* consumer has finished;
* a task that reads a local file must run on the node that owns it;
* tasks that only read remote-readable results can run anywhere.

The scheduler is deliberately independent of ``concurrent.futures`` and of the
``pipefunc`` execution machinery.  It can be used as a small, deterministic
scheduling engine::

    scheduler = LocalityScheduler(
        nodes={"node-a": "3GiB", "node-b": "3GiB"},
        tasks=[
            Task("decode-a", local_outputs=[LocalIntermediate("shard-a", "2GiB")]),
            Task("despike-a", local_inputs=["shard-a"]),
            Task("decode-c", local_outputs=[LocalIntermediate("shard-c", "2GiB")]),
        ],
    )
    result = scheduler.run()

The example above first places ``decode-a`` on ``node-a``.  ``decode-c`` cannot
start because both nodes are full.  ``despike-a`` is still allowed to start on
``node-a``; when it finishes it releases ``shard-a`` and ``decode-c`` can run on
``node-a`` afterwards.

Local lifetime
--------------
Local bytes are reserved when a task *starts*, not when it finishes.  This is
important for decoding tasks: the freshly decoded shard is written while the
decoder runs and therefore needs to fit into the node's scratch budget
immediately.  A produced shard remains reserved until the last local consumer
has finished (or failed/was blocked).  Plain remote-readable outputs do not
keep anything pinned locally.

Failures
--------
A failed task only blocks its transitive successors.  Independent work keeps
being scheduled.  When no progress is possible the scheduler raises
:class:`SchedulingDeadlockError` with a report containing the batch id, node
capacity, pinned shards, and the work that can no longer start.

Backwards compatibility
-----------------------
A pipeline that does not use local intermediates does not have to use this
module at all; ``Pipeline.map`` simply keeps using the existing eager executor
path.  The helpers in this module are opt-in.
"""

from __future__ import annotations

import re
from collections import OrderedDict
from collections.abc import Mapping, Sequence
from concurrent.futures import FIRST_COMPLETED, Executor, Future, wait
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

SizeLike = int | float | str

_SIZE_UNITS = {
    "B": 1,
    "K": 1024,
    "KB": 1000,
    "KIB": 1024,
    "M": 1024**2,
    "MB": 1000**2,
    "MIB": 1024**2,
    "G": 1024**3,
    "GB": 1000**3,
    "GIB": 1024**3,
    "T": 1024**4,
    "TB": 1000**4,
    "TIB": 1024**4,
    "P": 1024**5,
    "PB": 1000**5,
    "PIB": 1024**5,
}
_SIZE_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([A-Za-z]+)?\s*$")


def parse_size(value: SizeLike) -> int:
    """Convert a human readable size into bytes.

    ``2GiB``, ``2 GiB``, ``2GB``, ``512MB`` and plain integers (interpreted as
    bytes) are accepted.
    """
    if isinstance(value, bool):  # bool is an int, but not a meaningful size
        msg = f"Invalid size: {value!r}"
        raise TypeError(msg)
    if isinstance(value, (int, float)):
        if value < 0:
            msg = f"Size cannot be negative: {value!r}"
            raise ValueError(msg)
        return int(value)
    if not isinstance(value, str):
        msg = f"Invalid size: {value!r}"
        raise TypeError(msg)
    match = _SIZE_RE.match(value)
    if match is None:
        msg = f"Invalid size string: {value!r}"
        raise ValueError(msg)
    amount, unit = match.groups()
    number = float(amount)
    if unit is None:
        multiplier = 1
    else:
        try:
            multiplier = _SIZE_UNITS[unit.upper()]
        except KeyError:
            msg = f"Unknown size unit in {value!r}"
            raise ValueError(msg) from None
    return int(number * multiplier)


def format_size(value: int) -> str:
    """Format a number of bytes using binary units."""
    value = int(value)
    if value < 1024:
        return f"{value} B"
    for unit, divisor in (("TiB", 1024**4), ("GiB", 1024**3), ("MiB", 1024**2), ("KiB", 1024)):
        if value >= divisor:
            return f"{value / divisor:.2f} {unit}"
    return f"{value} B"  # pragma: no cover - defensive


def _as_tuple(value: Any) -> tuple[Any, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        return (value,)
    return tuple(value)


def _pick(kwargs: dict[str, Any], *names: str, default: Any = None) -> Any:
    """Pop the first present alias from ``kwargs``."""
    for name in names:
        if name in kwargs:
            return kwargs.pop(name)
    return default


def _unique_strings(values: Any) -> tuple[str, ...]:
    """Coerce an optional iterable to unique strings, preserving order."""
    result: list[str] = []
    for value in _as_tuple(values):
        value = str(value)
        if value not in result:
            result.append(value)
    return tuple(result)


def _optional_str(value: Any) -> str | None:
    return None if value is None else str(value)


class LocalityError(RuntimeError):
    """Base class for locality scheduling errors."""


class SchedulingDeadlockError(LocalityError):
    """Raised when no remaining task can ever start.

    The exception carries structured information in addition to a readable
    message:

    ``batch_id`` / ``item_id``
        Identifier of the incoming batch (if supplied).
    ``nodes``
        Mapping ``node -> {"capacity": int, "used": int, "free": int,
        "running": tuple[str, ...]}``.
    ``occupied``
        Tuple of :class:`LocalIntermediateState` entries still occupying space.
    ``unstartable``
        Task ids that can no longer start.
    ``blocked``
        Task ids blocked because an upstream task failed.
    """

    def __init__(
        self,
        message: str,
        *,
        batch_id: str | None = None,
        nodes: Mapping[str, Mapping[str, Any]] | None = None,
        occupied: Sequence[LocalIntermediateState] = (),
        unstartable: Sequence[str] = (),
        blocked: Sequence[str] = (),
        running: Sequence[str] = (),
        pending: Sequence[str] = (),
    ) -> None:
        super().__init__(message)
        self.batch_id = batch_id
        self.item_id = batch_id
        self.nodes = dict(nodes or {})
        self.occupied = tuple(occupied)
        self.unstartable = tuple(unstartable)
        self.blocked = tuple(blocked)
        self.running = tuple(running)
        self.pending = tuple(pending)
        self.report = message

    def details(self) -> dict[str, Any]:
        """Return the diagnostic information as a plain dictionary."""
        nodes = {}
        for name, info in self.nodes.items():
            entry = dict(info)
            if "capacity" in entry:
                entry.setdefault("capacity_human", format_size(entry["capacity"]))
            if "used" in entry:
                entry.setdefault("used_human", format_size(entry["used"]))
            if "free" in entry:
                entry.setdefault("free_human", format_size(entry["free"]))
            nodes[name] = entry
        occupied = []
        for artifact in self.occupied:
            occupied.append(
                {
                    "name": artifact.name,
                    "size": artifact.size,
                    "size_human": format_size(artifact.size),
                    "node": artifact.node,
                    "producer": artifact.producer,
                    "remaining_consumers": sorted(artifact.remaining_consumers),
                }
            )
        return {
            "batch_id": self.batch_id,
            "item_id": self.item_id,
            "nodes": nodes,
            "occupied": occupied,
            "unstartable": list(self.unstartable),
            "blocked": list(self.blocked),
            "running": list(self.running),
            "pending": list(self.pending),
        }

    @property
    def node_capacities(self) -> dict[str, int]:
        """Configured capacity per node, in bytes."""
        return {name: entry["capacity"] for name, entry in self.nodes.items()}

    @property
    def node_usage(self) -> dict[str, int]:
        """Used capacity per node, in bytes."""
        return {name: entry["used"] for name, entry in self.nodes.items()}


class UnschedulableError(SchedulingDeadlockError):
    """Raised when a task has no legal node even before capacity is considered."""


# Common alternative names used by callers/tests.
InfeasibleScheduleError = SchedulingDeadlockError
DeadlockError = SchedulingDeadlockError


class Node:
    """A worker node with bounded local scratch space.

    Parameters
    ----------
    name
        Node name (e.g. ``"甲"``).
    capacity
        Amount of local scratch space, e.g. ``"3GiB"``.
    executor
        Optional executor used when this node is selected.  Nodes without an
        executor fall back to the scheduler's default executor.
    preference
        Optional numeric preference; lower values are tried first.  If omitted
        the order in which nodes are supplied is used.

    """

    def __init__(
        self,
        name: str | None = None,
        capacity: SizeLike | None = None,
        *,
        executor: Executor | None = None,
        preference: int | None = None,
        **kwargs: Any,
    ) -> None:
        node = _pick(kwargs, "node", "host")
        name = name if name is not None else _pick(kwargs, "name", "node_name", default=node)
        if name is None:
            msg = "A node requires a `name`."
            raise TypeError(msg)
        capacity = capacity if capacity is not None else _pick(
            kwargs,
            "capacity",
            "local_storage",
            "disk",
            "scratch",
            "storage",
            "bytes",
        )
        if capacity is None:
            msg = f"Node {name!r} requires a `capacity`."
            raise TypeError(msg)
        self.name = str(name)
        self.capacity = parse_size(capacity)
        self.executor = executor if executor is not None else _pick(kwargs, "ex")
        self.preference = preference
        self.metadata = dict(_pick(kwargs, "metadata", "meta", default={}) or {})
        if kwargs:
            self.metadata.update(kwargs)

    @property
    def node(self) -> str:
        """Alias for :attr:`name`."""
        return self.name

    @property
    def size(self) -> int:
        """Alias for :attr:`capacity`."""
        return self.capacity

    def __repr__(self) -> str:
        return f"Node(name={self.name!r}, capacity={self.capacity!r})"


# Alias commonly used in configuration code.
NodeCapacity = Node
NodeResources = Node
WorkerNode = Node


class LocalIntermediate:
    """A file that lives on one node's local disk.

    Parameters
    ----------
    name
        Artifact identifier.  This is also the name used in
        :attr:`Task.local_inputs`.
    size
        Size of the file, e.g. ``"2GiB"``.
    node
        If given, the producing task must run on this node.
    remote_readable
        Whether a copy can also be read from other nodes.  This does *not*
        release a local copy while local consumers still need it.  When such an
        artifact is listed in ``Task.local_inputs`` the scheduler may still run
        the reader on another node.
    consumers
        Explicit local consumers.  Normally the scheduler infers consumers from
        ``Task.local_inputs``; this argument is useful when a task graph only
        states dependencies.
    retain
        Keep the local file after all consumers finished.  Retained files still
        count against capacity and can therefore cause a deadlock report.

    """

    def __init__(
        self,
        name: str | None = None,
        size: SizeLike | None = None,
        *,
        node: str | None = None,
        remote_readable: bool = False,
        consumers: Iterable[str] | None = None,
        retain: bool = False,
        **kwargs: Any,
    ) -> None:
        name = name if name is not None else _pick(
            kwargs,
            "name",
            "id",
            "artifact_id",
            "file",
            "path",
        )
        if name is None:
            msg = "A local intermediate requires a `name`."
            raise TypeError(msg)
        size = size if size is not None else _pick(kwargs, "size", "bytes", "storage")
        if size is None:
            msg = f"Local intermediate {name!r} requires a `size`."
            raise TypeError(msg)
        node = node if node is not None else _pick(kwargs, "node", "location", "host")
        if "remote" in kwargs:
            remote_readable = bool(kwargs.pop("remote"))
        remote_readable = bool(
            _pick(kwargs, "remote_readable", "remotely_readable", default=remote_readable),
        )
        consumers = consumers if consumers is not None else _pick(
            kwargs,
            "consumers",
            "readers",
            "local_consumers",
        )
        self.name = str(name)
        self.size = parse_size(size)
        self.node = None if node is None else str(node)
        self.remote_readable = remote_readable
        self.consumers = None if consumers is None else frozenset(map(str, consumers))
        self.retain = bool(retain)
        self.metadata = dict(_pick(kwargs, "metadata", "meta", default={}) or {})
        if kwargs:
            self.metadata.update(kwargs)

    @property
    def id(self) -> str:
        """Alias for :attr:`name`."""
        return self.name

    @property
    def artifact_id(self) -> str:
        """Alias for :attr:`name`."""
        return self.name

    @property
    def bytes(self) -> int:
        """Alias for :attr:`size`."""
        return self.size

    @property
    def local_bytes(self) -> int:
        """Local scratch bytes reserved for this artifact.

        Remotely readable results live on shared storage and therefore do not
        consume a node's local scratch budget.
        """
        return 0 if self.remote_readable else self.size

    @property
    def location(self) -> str | None:
        """Alias for :attr:`node`."""
        return self.node

    def __repr__(self) -> str:
        return (
            f"LocalIntermediate(name={self.name!r}, size={self.size!r}, "
            f"node={self.node!r}, remote_readable={self.remote_readable!r})"
        )


# Common alternative names.
LocalFile = LocalIntermediate
IntermediateFile = LocalIntermediate
LocalArtifact = LocalIntermediate


class Task:
    """A schedulable unit of work.

    Parameters
    ----------
    name
        Task identifier.  For pipeline functions this is normally the output
        name; for batch runs it can be ``"decode:A"``, ``"despike:A"``, etc.
    depends_on
        Task ids that must finish before this task can start.
    local_inputs
        Names of :class:`LocalIntermediate` files that this task must read on
        their owning node.  The scheduler adds an implicit dependency on the
        producing task when it is not listed in ``depends_on``.
    remote_inputs
        Names of local intermediates that are read remotely.  They add a
        dependency on the producer but do not restrict placement and do not keep
        the local copy alive.
    local_outputs
        Local intermediate files produced by this task.  Space is reserved when
        the task starts.
    scratch
        Additional ephemeral local space needed while the task runs.
    node
        Force this task onto a specific node.  When omitted, a node is selected
        from ``preferred_nodes`` and the configured node order.
    preferred_nodes
        Node preference for this task.  This is a preference, not a pin: if no
        preferred node can accept the task, another feasible node is used.
    func
        Zero argument callable executed by the scheduler.  If omitted the task
        is considered successful immediately.
    run
        Callable ``(task, node) -> Any`` executed instead of ``func``.
    item_id
        Optional batch/item id used in reports.

    """

    def __init__(
        self,
        name: str | None = None,
        *,
        depends_on: Iterable[str] | None = None,
        dependencies: Iterable[str] | None = None,
        after: Iterable[str] | None = None,
        local_inputs: Iterable[str] | None = None,
        inputs: Iterable[str] | None = None,
        reads: Iterable[str] | None = None,
        remote_inputs: Iterable[str] | None = None,
        remote_reads: Iterable[str] | None = None,
        remote: Iterable[str] | None = None,
        local_outputs: Iterable[LocalIntermediate | Mapping[str, Any]] | None = None,
        outputs: Iterable[LocalIntermediate | Mapping[str, Any]] | None = None,
        writes: Iterable[LocalIntermediate | Mapping[str, Any]] | None = None,
        scratch: SizeLike = 0,
        scratch_bytes: SizeLike | None = None,
        working_bytes: SizeLike | None = None,
        node: str | None = None,
        required_node: str | None = None,
        preferred_nodes: Iterable[str] | None = None,
        node_preference: Iterable[str] | None = None,
        func: Callable[[], Any] | None = None,
        action: Callable[[Task, str], Any] | None = None,
        run: Callable[[Task, str], Any] | None = None,
        item_id: str | None = None,
        batch_id: str | None = None,
        **kwargs: Any,
    ) -> None:
        name = name if name is not None else _pick(kwargs, "task_id", "id")
        if name is None:
            msg = "A task requires a `name`."
            raise TypeError(msg)
        self.name = str(name)
        if depends_on is None:
            depends_on = dependencies if dependencies is not None else after
        self.depends_on = _unique_strings(depends_on)

        if local_inputs is None:
            local_inputs = inputs if inputs is not None else reads
        self.local_inputs = _unique_strings(local_inputs)

        if remote_inputs is None:
            remote_inputs = remote_reads if remote_reads is not None else remote
        self.remote_inputs = _unique_strings(remote_inputs)

        if local_outputs is None:
            local_outputs = outputs if outputs is not None else writes
        self.local_outputs = tuple(_coerce_artifact(x) for x in _as_tuple(local_outputs))

        if scratch == 0:
            scratch = scratch_bytes if scratch_bytes is not None else working_bytes
            if scratch is None:
                scratch = 0
        self.scratch = parse_size(scratch)

        self.node = _optional_str(node if node is not None else required_node)
        if preferred_nodes is None:
            preferred_nodes = node_preference
        self.preferred_nodes = _unique_strings(preferred_nodes)

        self.func = func
        self.action = action if action is not None else run
        self.item_id = item_id if item_id is not None else batch_id
        self.metadata = dict(_pick(kwargs, "metadata", "meta", default={}) or {})
        if kwargs:
            self.metadata.update(kwargs)

    @property
    def id(self) -> str:
        """Alias for :attr:`name`."""
        return self.name

    @property
    def task_id(self) -> str:
        """Alias for :attr:`name`."""
        return self.name

    @property
    def dependencies(self) -> tuple[str, ...]:
        """Alias for :attr:`depends_on`."""
        return self.depends_on

    @property
    def inputs(self) -> tuple[str, ...]:
        """Alias for :attr:`local_inputs`."""
        return self.local_inputs

    @property
    def reads(self) -> tuple[str, ...]:
        """All local intermediates read by this task, local or remote."""
        return tuple(dict.fromkeys((*self.local_inputs, *self.remote_inputs)))

    @property
    def outputs(self) -> tuple[LocalIntermediate, ...]:
        """Alias for :attr:`local_outputs`."""
        return self.local_outputs

    @property
    def required_node(self) -> str | None:
        """Alias for :attr:`node`."""
        return self.node

    @property
    def node_preference(self) -> tuple[str, ...]:
        """Alias for :attr:`preferred_nodes`."""
        return self.preferred_nodes

    @property
    def scratch_bytes(self) -> int:
        """Alias for :attr:`scratch`."""
        return self.scratch

    @property
    def bytes(self) -> int:
        """Total local bytes needed while this task runs."""
        return self.scratch + sum(output.local_bytes for output in self.local_outputs)

    def __repr__(self) -> str:
        return (
            f"Task(name={self.name!r}, depends_on={self.depends_on!r}, "
            f"local_inputs={self.local_inputs!r}, local_outputs={self.local_outputs!r})"
        )


TaskSpec = Task
LocalTask = Task
ScheduledTask = Task
Job = Task


def _coerce_artifact(value: Any) -> LocalIntermediate:
    if isinstance(value, LocalIntermediate):
        return value
    if isinstance(value, Mapping):
        return LocalIntermediate(**value)
    if isinstance(value, str | int | float):
        # Convenience form: a bare size for an output whose name is supplied by
        # the surrounding task/plan.  A name is required, so callers normally
        # use a mapping or LocalIntermediate here.
        msg = (
            "Expected a LocalIntermediate or mapping for a local output; "
            f"got a bare size {value!r}.  Use LocalIntermediate(name, size)."
        )
        raise TypeError(msg)
    msg = f"Expected a LocalIntermediate or mapping, got {value!r}"
    raise TypeError(msg)


@dataclass
class LocalIntermediateState:
    """Runtime state of one :class:`LocalIntermediate`."""

    spec: LocalIntermediate
    producer: str
    node: str | None = None
    remaining_consumers: set[str] = field(default_factory=set)
    active: bool = False
    released: bool = False

    @property
    def name(self) -> str:
        return self.spec.name

    @property
    def size(self) -> int:
        return self.spec.size

    @property
    def local_size(self) -> int:
        return self.spec.local_bytes

    @property
    def remote_readable(self) -> bool:
        return self.spec.remote_readable

    @property
    def retain(self) -> bool:
        return self.spec.retain


@dataclass(frozen=True)
class SchedulingEvent:
    """An audit event emitted by :class:`LocalityScheduler`."""

    kind: Literal["start", "finish", "fail", "release", "block", "refuse"]
    task: str | None = None
    node: str | None = None
    artifact: str | None = None
    size: int = 0
    detail: str = ""

    @property
    def type(self) -> str:
        """Alias for :attr:`kind`."""
        return self.kind


@dataclass
class ScheduleResult:
    """Outcome of :meth:`LocalityScheduler.run`."""

    completed: dict[str, Any] = field(default_factory=dict)
    failed: dict[str, BaseException] = field(default_factory=dict)
    blocked: list[str] = field(default_factory=list)
    events: list[SchedulingEvent] = field(default_factory=list)
    deadlock: SchedulingDeadlockError | None = None

    @property
    def succeeded(self) -> tuple[str, ...]:
        """Names of successfully completed tasks."""
        return tuple(self.completed)

    @property
    def errors(self) -> dict[str, BaseException]:
        """Alias for :attr:`failed`."""
        return self.failed


@dataclass
class LocalityConfig:
    """Declarative configuration for :class:`LocalityScheduler`."""

    nodes: Mapping[str, SizeLike] | Sequence[Node]
    tasks: Sequence[Task] | Mapping[str, Task]
    item_id: str | None = None
    raise_on_deadlock: bool = True

    def scheduler(self, **kwargs: Any) -> LocalityScheduler:
        """Create a :class:`LocalityScheduler` from this configuration."""
        kwargs.setdefault("item_id", self.item_id)
        kwargs.setdefault("raise_on_deadlock", self.raise_on_deadlock)
        return LocalityScheduler(self.nodes, self.tasks, **kwargs)

    def run(self, executor: Executor | None = None, **kwargs: Any) -> ScheduleResult:
        """Run all configured tasks."""
        return self.scheduler().run(executor=executor, **kwargs)


SchedulingConfig = LocalityConfig
NodeSchedulingConfig = LocalityConfig
LocalSchedulingConfig = LocalityConfig


def _normalize_nodes(nodes: Any, extra: dict[str, Any]) -> list[Node]:
    if isinstance(nodes, LocalityConfig):  # pragma: no cover - defensive
        nodes = nodes.nodes
    if isinstance(nodes, Mapping):
        result = [Node(name, capacity) for name, capacity in nodes.items()]
    else:
        result = []
        for index, item in enumerate(nodes or ()):
            if isinstance(item, Node):
                result.append(item)
            elif isinstance(item, Mapping):
                result.append(Node(**item))
            elif isinstance(item, (tuple, list)):
                if len(item) < 2:
                    msg = f"Node tuple must contain a name and capacity, got {item!r}"
                    raise ValueError(msg)
                result.append(Node(item[0], item[1], **(item[2] if len(item) > 2 else {})))
            else:
                msg = f"Unsupported node specification: {item!r}"
                raise TypeError(msg)
    if not result:
        # No worker node at all is a valid (if unfortunate) configuration: the
        # scheduler will report every task as unstartable instead of failing
        # during construction.
        return result
    names = [node.name for node in result]
    if len(set(names)) != len(names):
        msg = f"Duplicate node names: {names}"
        raise ValueError(msg)
    # If no explicit preference was supplied, use the configured order.
    for index, node in enumerate(result):
        if node.preference is None:
            node.preference = index
    result.sort(key=lambda node: (node.preference, names.index(node.name)))
    for key in ("node_capacities", "capacities", "nodes_capacity"):
        if key in extra:
            extra.pop(key)
    return result


def _normalize_tasks(tasks: Any, extra: dict[str, Any]) -> list[Task]:
    if isinstance(tasks, Mapping):
        tasks = list(tasks.values())
    result = []
    for item in tasks or ():
        if isinstance(item, Task):
            result.append(item)
        elif isinstance(item, Mapping):
            result.append(Task(**item))
        else:
            msg = f"Unsupported task specification: {item!r}"
            raise TypeError(msg)
    names = [task.name for task in result]
    if len(set(names)) != len(names):
        msg = f"Duplicate task names: {names}"
        raise ValueError(msg)
    for key in ("jobs", "work", "items"):
        if key in extra:
            extra.pop(key)
    return result


class LocalityScheduler:
    """Schedule tasks with node capacity and local-file lifetimes.

    Parameters
    ----------
    nodes
        Mapping ``name -> capacity`` or sequence of :class:`Node` objects.
    tasks
        Sequence or mapping of :class:`Task` objects.
    item_id
        Incoming batch id used in diagnostic reports.
    raise_on_deadlock
        If ``True`` (default) raise :class:`SchedulingDeadlockError` when no
        progress is possible.  If ``False`` the deadlock is returned in
        :attr:`ScheduleResult.deadlock`.
    on_event
        Optional callback invoked for every :class:`SchedulingEvent`.

    """

    def __init__(
        self,
        nodes: Mapping[str, SizeLike] | Sequence[Node | Mapping[str, Any] | tuple],
        tasks: Sequence[Task | Mapping[str, Any]] | Mapping[str, Task] | None = None,
        *,
        item_id: str | None = None,
        batch_id: str | None = None,
        raise_on_deadlock: bool = True,
        on_event: Callable[[SchedulingEvent], None] | None = None,
        **kwargs: Any,
    ) -> None:
        self._configure(nodes, tasks, item_id, batch_id, raise_on_deadlock, on_event, kwargs)

    def _configure(
        self,
        nodes: Any,
        tasks: Any,
        item_id: str | None,
        batch_id: str | None,
        raise_on_deadlock: bool,
        on_event: Callable[[SchedulingEvent], None] | None,
        kwargs: dict[str, Any],
    ) -> None:
        if tasks is None:
            tasks = _pick(kwargs, "jobs", "work", "items")
        if tasks is None:
            msg = "`tasks` must be provided."
            raise TypeError(msg)
        if item_id is None:
            item_id = batch_id if batch_id is not None else _pick(kwargs, "id")
        self.item_id = item_id
        self.batch_id = item_id
        self.raise_on_deadlock = raise_on_deadlock
        self.on_event = on_event
        self._node_list = _normalize_nodes(nodes, kwargs)
        self._task_list = _normalize_tasks(tasks, kwargs)
        self.nodes: OrderedDict[str, Node] = OrderedDict(
            (node.name, node) for node in self._node_list
        )
        self.tasks: OrderedDict[str, Task] = OrderedDict(
            (task.name, task) for task in self._task_list
        )
        self._validate_graph()
        self._reset_runtime_state()
        self._configure_graph()

    def _reset_runtime_state(self) -> None:
        self.events: list[SchedulingEvent] = []
        self.completed: dict[str, Any] = {}
        self.failed: dict[str, BaseException] = {}
        self.blocked: list[str] = []
        self.deadlock: SchedulingDeadlockError | None = None
        self._states: dict[str, str] = {}
        self._running: dict[str, str] = {}
        self._ready: list[str] = []
        self._children: dict[str, list[str]] = {name: [] for name in self.tasks}
        self._remaining_deps: dict[str, int] = {name: 0 for name in self.tasks}
        self._node_usage: dict[str, int] = {name: 0 for name in self.nodes}
        self._artifacts: OrderedDict[str, LocalIntermediateState] = OrderedDict()
        self._task_inputs: dict[str, tuple[str, ...]] = {}
        self._initialized = False

    # ------------------------------------------------------------------
    # Graph setup and validation
    # ------------------------------------------------------------------
    def _validate_graph(self) -> None:
        producers: dict[str, str] = {}
        remote_producers: dict[str, str] = {}
        for task in self._task_list:
            for artifact in task.local_outputs:
                if artifact.name in producers:
                    msg = (
                        f"Local intermediate {artifact.name!r} is produced by both "
                        f"{producers[artifact.name]!r} and {task.name!r}."
                    )
                    raise ValueError(msg)
                producers[artifact.name] = task.name
                remote_producers[artifact.name] = task.name
        # Explicit consumers may reference tasks that are not part of this
        # scheduler (e.g. external readers).  They are ignored for lifetime
        # accounting, but invalid task dependencies are not.
        for task in self._task_list:
            for dep in task.depends_on:
                if dep not in self.tasks:
                    msg = f"Task {task.name!r} depends on unknown task {dep!r}."
                    raise ValueError(msg)
            for artifact in task.local_inputs:
                if artifact not in producers:
                    msg = f"Task {task.name!r} reads unknown local intermediate {artifact!r}."
                    raise ValueError(msg)
            for artifact in task.remote_inputs:
                if artifact not in remote_producers:
                    msg = f"Task {task.name!r} reads unknown local intermediate {artifact!r}."
                    raise ValueError(msg)

    def _configure_graph(self) -> None:
        producer: dict[str, str] = {}
        for task in self._task_list:
            for artifact in task.local_outputs:
                producer[artifact.name] = task.name

        for task in self._task_list:
            deps = list(task.depends_on)
            for artifact in task.reads:
                producer_name = producer[artifact]
                if producer_name not in deps:
                    deps.append(producer_name)
            # Preserve order while removing duplicates.
            task_deps = tuple(dict.fromkeys(deps))
            # Keep the public object readable, even though dependencies have
            # been completed with implicit reading dependencies.
            task.depends_on = task_deps
            self._remaining_deps[task.name] = len(task_deps)
            for dep in task_deps:
                self._children[dep].append(task.name)
            self._task_inputs[task.name] = task.local_inputs

        for task in self._task_list:
            for artifact in task.local_outputs:
                consumers: set[str] = set()
                if artifact.consumers is not None:
                    consumers.update(name for name in artifact.consumers if name in self.tasks)
                for other in self._task_list:
                    if artifact.name in other.local_inputs:
                        consumers.add(other.name)
                state = LocalIntermediateState(
                    spec=artifact,
                    producer=task.name,
                    node=artifact.node,
                    remaining_consumers=consumers,
                )
                self._artifacts[artifact.name] = state

    def _initialize(self) -> None:
        if self._initialized:
            return
        self._initialized = True
        for name, count in self._remaining_deps.items():
            if count == 0:
                self._in_memory_ready(name)
            else:
                self._states[name] = "pending"
        self._refresh_ready()

    def _in_memory_ready(self, name: str) -> None:
        if name not in self._states:
            self._states[name] = "ready"
            self._ready.append(name)

    def _refresh_ready(self) -> None:
        # Keep the ready list in task declaration order for deterministic
        # tie-breaking, independent of completion order.
        order = {name: index for index, name in enumerate(self.tasks)}
        self._ready = sorted(
            (name for name, state in self._states.items() if state == "ready"),
            key=order.__getitem__,
        )

    # ------------------------------------------------------------------
    # Public state helpers
    # ------------------------------------------------------------------
    @property
    def node_usage(self) -> dict[str, int]:
        """Currently used local bytes per node."""
        return dict(self._node_usage)

    @property
    def artifacts(self) -> dict[str, LocalIntermediateState]:
        """Runtime state of all local intermediates."""
        return dict(self._artifacts)

    @property
    def running(self) -> dict[str, str]:
        """Currently running tasks mapped to their node."""
        return dict(self._running)

    @property
    def ready(self) -> tuple[str, ...]:
        """Task ids currently ready to run."""
        self._initialize()
        return tuple(self._ready)

    @property
    def unstartable(self) -> tuple[str, ...]:
        """Task ids that cannot start in the current state."""
        if not self._initialized:
            self._initialize()
        result = []
        for name in self._ready:
            if not self._candidate_nodes(self.tasks[name]):
                result.append(name)
        return tuple(result)

    def can_start(self, task: str | Task) -> bool:
        """Return whether ``task`` can be placed on a node right now."""
        task_obj = self.tasks[task] if isinstance(task, str) else task
        return bool(self._candidate_nodes(task_obj))

    # ------------------------------------------------------------------
    # Placement
    # ------------------------------------------------------------------
    def _structural_node(self, task: Task) -> tuple[str | None, str | None]:
        """Return ``(forced_node, error)`` from static requirements."""
        forced: list[str] = []
        if task.node is not None:
            forced.append(task.node)
        for artifact in task.local_outputs:
            if artifact.node is not None:
                forced.append(artifact.node)
        for artifact in task.local_inputs:
            state = self._artifacts[artifact]
            if state.remote_readable:
                continue
            if state.node is not None:
                forced.append(state.node)
            elif state.producer in self.completed or state.active:
                if state.node is None:  # pragma: no cover - active always has node
                    continue
                forced.append(state.node)
            else:
                # A produced-but-unplaced artifact can still be placed later.
                pass
        unique = list(dict.fromkeys(forced))
        if len(unique) > 1:
            msg = (
                f"Task {task.name!r} has conflicting required locations: "
                f"{unique!r}."
            )
            return None, msg
        return (unique[0] if unique else None), None

    def _candidate_nodes(self, task: Task) -> list[tuple[str, int]]:
        """Return feasible ``(node, required_bytes)`` pairs in preference order."""
        forced, error = self._structural_node(task)
        if error is not None:
            return []
        if forced is not None:
            if forced not in self.nodes:
                return []
            candidates = [forced]
        elif task.local_inputs:
            nodes = [
                self._artifacts[name].node
                for name in task.local_inputs
                if not self._artifacts[name].remote_readable
            ]
            nodes = [node for node in nodes if node is not None]
            if not nodes:
                candidates = list(self.nodes)
            elif len(set(nodes)) > 1:
                return []
            else:
                candidates = [nodes[0]]
        else:
            candidates = list(self.nodes)
        if not candidates:
            return []

        preference = list(task.preferred_nodes)
        ordered: list[str] = []
        for node in preference:
            if node in candidates and node not in ordered:
                ordered.append(node)
        for node in candidates:
            if node not in ordered:
                ordered.append(node)
        # Global preference is the configured node order.
        global_order = {name: index for index, name in enumerate(self.nodes)}
        ordered.sort(
            key=lambda name: (
                preference.index(name) if name in preference else len(preference),
                global_order[name],
            ),
        )
        demand = task.bytes
        result = []
        for node in ordered:
            if self._node_usage[node] + demand <= self.nodes[node].capacity:
                result.append((node, demand))
        return result

    def _candidate_node_names(self, task: Task) -> list[str]:
        """Nodes that could host ``task`` ignoring current capacity."""
        forced, error = self._structural_node(task)
        if error is not None:
            return []
        if forced is not None:
            return [forced] if forced in self.nodes else []
        if task.local_inputs:
            nodes = [self._artifacts[name].node for name in task.local_inputs]
            nodes = [node for node in nodes if node is not None]
            if not nodes:
                return list(self.nodes)
            if len(set(nodes)) > 1:
                return []
            return [nodes[0]]
        preference = list(task.preferred_nodes)
        ordered = [node for node in preference if node in self.nodes]
        ordered.extend(node for node in self.nodes if node not in ordered)
        return ordered

    def _select_assignments(self) -> list[tuple[str, str]]:
        """Choose placements for currently ready tasks.

        The placement is recomputed on every scheduling round.  It uses a
        constrained-first order and, for small ready sets, a bounded
        backtracking search that maximises the number of tasks that can start.
        This prevents an earlier, flexible task from occupying the only node
        that a later, constrained task can use.
        """
        self._initialize()
        ready = [name for name in self._ready if self._states[name] == "ready"]
        if not ready:
            return []

        candidates: dict[str, list[str]] = {}
        static_nodes: dict[str, list[str]] = {}
        for name in ready:
            nodes = [node for node, _ in self._candidate_nodes(self.tasks[name])]
            candidates[name] = nodes
            static_nodes[name] = self._candidate_node_names(self.tasks[name])
        viable = [name for name in ready if static_nodes[name]]
        # Tasks with no legal node are surfaced by the deadlock report rather
        # than silently skipped.
        if len(viable) <= 1:
            for name in viable:
                if candidates[name]:
                    return [(name, candidates[name][0])]
            return []

        # Sort by flexibility, then declaration order.
        declaration = {name: index for index, name in enumerate(self.tasks)}
        viable.sort(key=lambda name: (len(static_nodes[name]), declaration[name]))

        # A bounded exhaustive search over small ready sets gives deterministic
        # "don't strand later work" behaviour.
        if len(viable) <= 10:
            best: list[tuple[str, str]] = []
            best_score: tuple[int, int] = (-1, -1)
            budget = 50_000

            def score(assignments: list[tuple[str, str]]) -> tuple[int, int]:
                # More tasks first; then lower preference rank.
                rank = 0
                for name, node in assignments:
                    prefs = self.tasks[name].preferred_nodes
                    node_rank = prefs.index(node) if node in prefs else len(prefs)
                    rank += node_rank
                return (len(assignments), -rank)

            def search(
                index: int,
                usage: dict[str, int],
                assignments: list[tuple[str, str]],
            ) -> None:
                nonlocal best, best_score, budget
                if budget <= 0:
                    return
                budget -= 1
                if index == len(viable):
                    current = score(assignments)
                    if current > best_score:
                        best_score = current
                        best = list(assignments)
                    return
                # Prune if even taking every remaining task cannot beat the best.
                if len(assignments) + (len(viable) - index) < best_score[0]:
                    return
                name = viable[index]
                demand = self.tasks[name].bytes
                for node in candidates[name]:
                    current_usage = usage.get(node, self._node_usage[node])
                    if current_usage + demand > self.nodes[node].capacity:
                        continue
                    usage[node] = current_usage + demand
                    assignments.append((name, node))
                    search(index + 1, usage, assignments)
                    assignments.pop()
                    usage[node] = current_usage
                # Optionally skip this task (it may start in a later round).
                search(index + 1, usage, assignments)

            search(0, {}, [])
            if best:
                return best

        # Fallback greedy for large ready sets.
        result: list[tuple[str, str]] = []
        usage = dict(self._node_usage)
        for name in viable:
            for node in candidates[name]:
                demand = self.tasks[name].bytes
                if usage[node] + demand <= self.nodes[node].capacity:
                    usage[node] += demand
                    result.append((name, node))
                    break
        return result

    # ------------------------------------------------------------------
    # State transitions
    # ------------------------------------------------------------------
    def _emit(self, event: SchedulingEvent) -> None:
        self.events.append(event)
        if self.on_event is not None:
            self.on_event(event)

    def _release_artifact(self, state: LocalIntermediateState, reason: str) -> None:
        if state.released or not state.active:
            return
        state.released = True
        if state.node is not None:
            self._node_usage[state.node] -= state.local_size
            if self._node_usage[state.node] < 0:  # pragma: no cover - invariant
                self._node_usage[state.node] = 0
        self._emit(
            SchedulingEvent(
                kind="release",
                task=state.producer,
                node=state.node,
                artifact=state.name,
                size=state.local_size,
                detail=reason,
            ),
        )

    def _maybe_release(self, state: LocalIntermediateState) -> None:
        if state.active and not state.remaining_consumers and not state.retain:
            self._release_artifact(state, "all local consumers finished")

    def _discard_consumer(self, artifact: str, task: str) -> None:
        state = self._artifacts[artifact]
        state.remaining_consumers.discard(task)
        self._maybe_release(state)

    def _mark_blocked(self, name: str, cause: str) -> None:
        if self._states.get(name) in {"succeeded", "failed", "blocked", "running"}:
            return
        self._states[name] = "blocked"
        self.blocked.append(name)
        # A blocked task will never read its inputs, so it no longer keeps
        # anything alive.
        for artifact in self._task_inputs.get(name, ()):
            self._discard_consumer(artifact, name)
        self._emit(SchedulingEvent(kind="block", task=name, detail=cause))
        self._block_descendants(name, cause)

    def _block_descendants(self, name: str, cause: str) -> None:
        stack = [(child, f"upstream {name!r} {cause}") for child in self._children[name]]
        while stack:
            child, child_cause = stack.pop()
            if self._states.get(child) in {"succeeded", "failed", "blocked", "running"}:
                continue
            self._states[child] = "blocked"
            self.blocked.append(child)
            for artifact in self._task_inputs.get(child, ()):
                self._discard_consumer(artifact, child)
            self._emit(SchedulingEvent(kind="block", task=child, detail=child_cause))
            stack.extend(
                (grandchild, f"upstream {child!r} blocked")
                for grandchild in self._children[child]
            )

    def _start(self, name: str, node: str) -> None:
        task = self.tasks[name]
        demand = task.bytes
        self._states[name] = "running"
        self._running[name] = node
        self._node_usage[node] += demand
        for artifact in task.local_outputs:
            state = self._artifacts[artifact.name]
            # A fixed location was validated by `_structural_node`.
            state.node = node
            state.active = False
            state.released = False
        self._emit(
            SchedulingEvent(
                kind="start",
                task=name,
                node=node,
                size=demand,
                detail=f"{format_size(demand)} reserved",
            ),
        )

    def _finish(self, name: str, value: Any) -> None:
        task = self.tasks[name]
        node = self._running.pop(name)
        self._states[name] = "succeeded"
        self.completed[name] = value
        self._node_usage[node] -= task.scratch
        if self._node_usage[node] < 0:  # pragma: no cover - invariant
            self._node_usage[node] = 0
        self._emit(
            SchedulingEvent(
                kind="finish",
                task=name,
                node=node,
                size=task.scratch,
                detail="scratch released",
            ),
        )
        # Local consumers of input files are now done.
        for artifact in task.local_inputs:
            self._discard_consumer(artifact, name)
        # Produced artifacts become active.  If nobody needs them locally (or
        # they are only read remotely), release them immediately.
        for artifact in task.local_outputs:
            state = self._artifacts[artifact.name]
            if artifact.local_bytes == 0:
                self._emit(
                    SchedulingEvent(
                        kind="finish",
                        task=name,
                        node=node,
                        artifact=artifact.name,
                        size=0,
                        detail="remote-readable result available",
                    ),
                )
                continue
            state.active = True
            self._emit(
                SchedulingEvent(
                    kind="finish",
                    task=name,
                    node=node,
                    artifact=artifact.name,
                    size=artifact.local_bytes,
                    detail="local intermediate materialized",
                ),
            )
            self._maybe_release(state)
        # Wake up children.
        for child in self._children[name]:
            if self._states.get(child) != "pending":
                continue
            self._remaining_deps[child] -= 1
            if self._remaining_deps[child] == 0:
                self._states[child] = "ready"
        self._refresh_ready()

    def _fail(self, name: str, exc: BaseException) -> None:
        task = self.tasks[name]
        node = self._running.pop(name, None)
        self._states[name] = "failed"
        self.failed[name] = exc
        if node is not None:
            # The task had reserved scratch plus all of its local outputs.
            # Release the scratch here; each output is released below.  This
            # avoids subtracting the output bytes twice.
            self._node_usage[node] -= task.scratch
            if self._node_usage[node] < 0:  # pragma: no cover - invariant
                self._node_usage[node] = 0
        self._emit(SchedulingEvent(kind="fail", task=name, node=node, detail=str(exc)))
        # Remove this task from the lifetime of its inputs.
        for artifact in task.local_inputs:
            self._discard_consumer(artifact, name)
        # Reservations for outputs are rolled back.
        for artifact in task.local_outputs:
            state = self._artifacts[artifact.name]
            state.active = True
            state.node = state.node or node
            self._release_artifact(state, "producer failed")
            state.active = False
        for child in self._children[name]:
            self._mark_blocked(child, "failed")
        self._refresh_ready()

    def _terminal(self, name: str) -> bool:
        return self._states.get(name) in {"succeeded", "failed", "blocked"}

    def _all_terminal(self) -> bool:
        return all(self._terminal(name) for name in self.tasks)

    def _execute_inline(self, name: str, node: str) -> tuple[bool, Any]:
        task = self.tasks[name]
        try:
            if task.action is not None:
                value = task.action(task, node)
            elif task.func is not None:
                value = task.func()
            else:
                value = None
        except BaseException as exc:  # noqa: BLE001 - failures are part of scheduling
            return False, exc
        return True, value

    def _node_snapshot(self) -> dict[str, dict[str, Any]]:
        return {
            name: {
                "capacity": node.capacity,
                "used": self._node_usage[name],
                "free": node.capacity - self._node_usage[name],
                "running": tuple(task for task, n in self._running.items() if n == name),
            }
            for name, node in self.nodes.items()
        }

    def _occupied(self) -> list[LocalIntermediateState]:
        return [
            state
            for state in self._artifacts.values()
            if state.active
            and not state.released
            and state.node is not None
            and state.local_size > 0
        ]

    def _unstartable(self) -> list[str]:
        """Tasks that are ready but have no legal node in the current state."""
        result = []
        for name, task in self.tasks.items():
            if self._states.get(name) != "ready":
                continue
            if not self.can_start(task):
                result.append(name)
        return result

    def _deadlock_message(self) -> str:
        lines = []
        title = "Local scheduling deadlock"
        if self.item_id is not None:
            title += f" for batch {self.item_id!r}"
        lines.append(title + ":")
        lines.append("Nodes:")
        for name, info in self._node_snapshot().items():
            running = ", ".join(info["running"]) or "-"
            lines.append(
                f"  - {name}: {format_size(info['used'])} / {format_size(info['capacity'])}"
                f" used (free {format_size(info['free'])}); running: {running}"
            )
        occupied = self._occupied()
        if occupied:
            lines.append("Occupied local intermediates:")
            for state in occupied:
                consumers = ", ".join(sorted(state.remaining_consumers)) or "-"
                lines.append(
                    f"  - {state.name}: {format_size(state.size)} on {state.node}"
                    f" (producer: {state.producer}; waiting on: {consumers})"
                )
        else:
            lines.append("Occupied local intermediates: none")
        unstartable = self._unstartable()
        if unstartable:
            lines.append("Work that can never start:")
            for name in unstartable:
                task = self.tasks[name]
                reason = self._unschedulable_reason(task)
                lines.append(f"  - {name}: {reason}")
        blocked = [name for name, state in self._states.items() if state == "blocked"]
        if blocked:
            lines.append("Blocked by failures:")
            lines.append("  - " + ", ".join(blocked))
        pending = [name for name, state in self._states.items() if state == "pending"]
        if pending:
            lines.append("Waiting on dependencies:")
            lines.append("  - " + ", ".join(pending))
        return "\n".join(lines)

    def _unschedulable_reason(self, task: Task) -> str:
        forced, error = self._structural_node(task)
        if error is not None:
            return error
        if forced is not None and forced not in self.nodes:
            return f"requires node {forced!r}, which is not configured"
        static = self._candidate_node_names(task)
        if not static:
            return "conflicting or missing upstream local locations"
        if self._states.get(task.name) != "ready":
            # Still waiting for dependencies; report what it will need.
            return f"waiting for dependencies; then needs {format_size(task.bytes)}"
        demand = task.bytes
        if all(demand > self.nodes[node].capacity for node in static):
            return (
                f"needs {format_size(demand)}, larger than the capacity of every "
                f"eligible node ({', '.join(static)})"
            )
        return (
            f"needs {format_size(demand)} on one of {', '.join(static)}; "
            "currently occupied local intermediates do not release"
        )

    def _raise_deadlock(self) -> None:
        error = SchedulingDeadlockError(
            self._deadlock_message(),
            batch_id=self.item_id,
            nodes=self._node_snapshot(),
            occupied=self._occupied(),
            unstartable=self._unstartable(),
            blocked=[name for name, state in self._states.items() if state == "blocked"],
            running=list(self._running),
            pending=[name for name, state in self._states.items() if state == "pending"],
        )
        self.deadlock = error
        if self.raise_on_deadlock:
            raise error

    # ------------------------------------------------------------------
    # Main loop
    # ------------------------------------------------------------------
    def run(
        self,
        executor: Executor | None = None,
        *,
        max_steps: int = 1_000_000,
    ) -> ScheduleResult:
        """Run all tasks.

        ``executor`` may be a normal :class:`concurrent.futures.Executor`.  If
        it is omitted tasks are executed inline.  Node-specific executors take
        precedence over the default executor.

        Failures do not abort independent work.  They are returned in
        :attr:`ScheduleResult.failed`; their transitive successors are marked
        as blocked.
        """
        self._initialize()
        steps = 0
        pending_futures: dict[Future, tuple[str, str]] = {}
        while not self._all_terminal():
            steps += 1
            if steps > max_steps:  # pragma: no cover - safety valve
                msg = "Locality scheduler exceeded max_steps."
                raise RuntimeError(msg)
            assignments = self._select_assignments()
            if assignments:
                if executor is None:
                    self._run_inline_round(assignments)
                else:
                    self._run_executor_round(assignments, executor, pending_futures)
                continue

            if pending_futures:
                self._drain_completed(pending_futures)
                continue

            if self._running:  # pragma: no cover - inline tasks always complete
                msg = "Locality scheduler has running tasks but no pending futures."
                raise RuntimeError(msg)

            # No task can start and nothing is running: the remaining work is
            # permanently stuck.
            self._raise_deadlock()
            break
        self._refresh_ready()
        return ScheduleResult(
            completed=dict(self.completed),
            failed=dict(self.failed),
            blocked=list(self.blocked),
            events=list(self.events),
            deadlock=self.deadlock,
        )

    def _run_inline_round(self, assignments: list[tuple[str, str]]) -> None:
        # Start all selected tasks first so that capacity decisions are made
        # against the same state the concurrent scheduler would see.
        for name, node in assignments:
            self._start(name, node)
        for name, _node in assignments:
            node = self._running.get(name)
            if node is None:  # pragma: no cover - invariant
                continue
            ok, value = self._execute_inline(name, node)
            if ok:
                self._finish(name, value)
            else:
                self._fail(name, value)

    def _run_executor_round(
        self,
        assignments: list[tuple[str, str]],
        executor: Executor,
        pending_futures: dict[Future, tuple[str, str]],
    ) -> None:
        for name, node in assignments:
            self._start(name, node)
            task = self.tasks[name]
            node_executor = self.nodes[node].executor or executor
            if task.action is not None:
                future = node_executor.submit(task.action, task, node)
            elif task.func is not None:
                future = node_executor.submit(task.func)
            else:
                future = Future()
                future.set_result(None)
            pending_futures[future] = (name, node)
        if pending_futures:
            self._drain_completed(pending_futures)

    def _drain_completed(self, pending_futures: dict[Future, tuple[str, str]]) -> None:
        done, _ = wait(pending_futures, return_when=FIRST_COMPLETED)
        for future in done:
            name, _node = pending_futures.pop(future)
            try:
                value = future.result()
            except BaseException as exc:  # noqa: BLE001
                self._fail(name, exc)
            else:
                self._finish(name, value)

    # Convenience aliases -------------------------------------------------
    def execute(self, executor: Executor | None = None, **kwargs: Any) -> ScheduleResult:
        """Alias for :meth:`run`."""
        return self.run(executor=executor, **kwargs)

    def run_to_completion(self, executor: Executor | None = None, **kwargs: Any) -> ScheduleResult:
        """Alias for :meth:`run`."""
        return self.run(executor=executor, **kwargs)

    @classmethod
    def from_config(cls, config: LocalityConfig, **kwargs: Any) -> LocalityScheduler:
        """Create a scheduler from a :class:`LocalityConfig`."""
        return config.scheduler(**kwargs)

    def report(self) -> str:
        """Return a human readable state report."""
        if not self._initialized:
            self._initialize()
        return self._deadlock_message()


def run_local_tasks(
    nodes: Mapping[str, SizeLike] | Sequence[Node],
    tasks: Sequence[Task | Mapping[str, Any]] | Mapping[str, Task],
    *,
    item_id: str | None = None,
    executor: Executor | None = None,
    raise_on_deadlock: bool = True,
    on_event: Callable[[SchedulingEvent], None] | None = None,
) -> ScheduleResult:
    """Convenience wrapper around :class:`LocalityScheduler`."""
    scheduler = LocalityScheduler(
        nodes,
        tasks,
        item_id=item_id,
        raise_on_deadlock=raise_on_deadlock,
        on_event=on_event,
    )
    return scheduler.run(executor=executor)


NodeAwareScheduler = LocalityScheduler
LocalScheduler = LocalityScheduler
NodeScheduler = LocalityScheduler
schedule_local_tasks = run_local_tasks
run_node_scheduler = run_local_tasks
NodeAwareSchedulingError = SchedulingDeadlockError


__all__ = [
    "DeadlockError",
    "InfeasibleScheduleError",
    "IntermediateFile",
    "Job",
    "LocalArtifact",
    "LocalFile",
    "LocalIntermediate",
    "LocalScheduler",
    "LocalSchedulingConfig",
    "LocalTask",
    "LocalityConfig",
    "LocalityError",
    "LocalityScheduler",
    "Node",
    "NodeAwareScheduler",
    "NodeAwareSchedulingError",
    "NodeCapacity",
    "NodeResources",
    "NodeScheduler",
    "NodeSchedulingConfig",
    "ScheduleResult",
    "ScheduledTask",
    "SchedulingConfig",
    "SchedulingDeadlockError",
    "SchedulingEvent",
    "Task",
    "TaskSpec",
    "UnschedulableError",
    "WorkerNode",
    "format_size",
    "parse_size",
    "run_local_tasks",
    "run_node_scheduler",
    "schedule_local_tasks",
]

"""Bridge between :class:`pipefunc.Pipeline` and the locality scheduler.

The scheduler in :mod:`pipefunc.map._locality` is intentionally free of any
``pipefunc`` execution details.  This module connects the two:

* :class:`LocalityPlan` describes node capacities, per-output local
  intermediates, and preferences for a pipeline;
* :func:`run_map_locality` prepares a normal ``map`` run and executes the
  pipeline through :class:`~pipefunc.map._locality.LocalityScheduler`.

A map without a plan (``locality=None``) never enters this module and keeps
using the regular eager executor.  A plan that contains no local intermediates
also delegates to the regular eager path.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from pipefunc.map._locality import (
    LocalIntermediate,
    LocalityScheduler,
    Node,
    ScheduleResult,
    SizeLike,
    Task,
    parse_size,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping

    import pydantic

    from pipefunc import PipeFunc, Pipeline
    from pipefunc._pipeline._types import OUTPUT_TYPE
    from pipefunc.map._result import ResultDict


@dataclass
class LocalityPlan:
    """Declarative description of a locality-aware pipeline run.

    Parameters
    ----------
    nodes
        Mapping ``node name -> local scratch capacity`` (e.g.
        ``{"甲": "3GiB", "乙": "3GiB"}``).
    intermediates
        Mapping ``output name -> LocalIntermediate`` (or a size string).  Each
        entry describes a pipeline output that is staged on local disk.  A
        plain size string creates a node-local intermediate named after the
        output that is released after its last local consumer.
    preferences
        Mapping ``output name -> preferred node order``.  Preferences are soft:
        if the preferred node cannot accept the task, another node is used.
    required_nodes
        Mapping ``output name -> node`` for hard placement constraints.
    scratch
        Extra ephemeral local bytes needed per output while it runs.
    remote_outputs
        Output names whose local intermediate is also readable from other
        nodes.  These outputs consume no local scratch and their consumers are
        not pinned.  Equivalent to setting ``remote_readable=True`` on the
        intermediate.
    item_id
        Batch identifier used in deadlock reports.

    """

    nodes: dict[str, SizeLike] | list[Node]
    intermediates: dict[str, LocalIntermediate | SizeLike] = field(default_factory=dict)
    preferences: dict[str, list[str]] = field(default_factory=dict)
    required_nodes: dict[str, str] = field(default_factory=dict)
    scratch: dict[str, SizeLike] = field(default_factory=dict)
    remote_outputs: set[str] = field(default_factory=set)
    item_id: str | None = None

    def __post_init__(self) -> None:
        parsed: dict[str, LocalIntermediate] = {}
        for output_name, spec in self.intermediates.items():
            if isinstance(spec, LocalIntermediate):
                artifact = spec
            else:
                artifact = LocalIntermediate(output_name, spec)
            if artifact.name != output_name:
                msg = (
                    f"Local intermediate {artifact.name!r} must use the pipeline output "
                    f"name {output_name!r}.  Artifact names are the keys used in "
                    "`intermediates` and are matched to producer outputs."
                )
                raise ValueError(msg)
            if output_name in self.remote_outputs:
                artifact = LocalIntermediate(
                    artifact.name,
                    artifact.size,
                    node=artifact.node,
                    remote_readable=True,
                    consumers=artifact.consumers,
                    retain=artifact.retain,
                    metadata=artifact.metadata,
                )
            parsed[output_name] = artifact
        for output_name in self.remote_outputs:
            if output_name not in parsed:
                msg = (
                    f"Output {output_name!r} is marked remote but has no local "
                    "intermediate entry."
                )
                raise ValueError(msg)
        self.intermediates = parsed

    @property
    def has_local_intermediates(self) -> bool:
        """Whether this plan actually uses local intermediate files."""
        return bool(self.intermediates)

    # ------------------------------------------------------------------
    # Plan construction
    # ------------------------------------------------------------------
    @classmethod
    def from_pipeline(
        cls,
        pipeline: Pipeline,
        *,
        node_capacities: Mapping[str, SizeLike] | None = None,
        nodes: Mapping[str, SizeLike] | list[Node] | None = None,
        intermediates: Mapping[str, LocalIntermediate | SizeLike] | None = None,
        preferences: Mapping[str, Iterable[str]] | None = None,
        required_nodes: Mapping[str, str] | None = None,
        scratch: Mapping[str, SizeLike] | None = None,
        remote_outputs: Iterable[str] | None = None,
        item_id: str | None = None,
    ) -> LocalityPlan:
        """Build a plan, validating output names against ``pipeline``."""
        capacities = nodes if nodes is not None else node_capacities
        if capacities is None:
            msg = "Provide `nodes` or `node_capacities`."
            raise TypeError(msg)
        known = {name for func in pipeline.functions for name in _output_names(func)}
        intermediates = dict(intermediates or {})
        unknown = set(intermediates) - known
        if unknown:
            msg = f"Unknown pipeline outputs in `intermediates`: {sorted(unknown)}"
            raise ValueError(msg)
        remote_outputs = set(remote_outputs or ())
        unknown_remote = remote_outputs - set(intermediates)
        if unknown_remote:
            msg = f"`remote_outputs` must also appear in `intermediates`: {sorted(unknown_remote)}"
            raise ValueError(msg)
        return cls(
            nodes=capacities,
            intermediates=intermediates,
            preferences={k: list(v) for k, v in (preferences or {}).items()},
            required_nodes=dict(required_nodes or {}),
            scratch=dict(scratch or {}),
            remote_outputs=remote_outputs,
            item_id=item_id,
        )

    def scheduler_tasks(
        self,
        pipeline: Pipeline,
        *,
        action_factory: Callable[[PipeFunc], Callable[[Task, str], Any]] | None = None,
    ) -> list[Task]:
        """Build scheduler tasks for all functions in ``pipeline``."""
        self._validate_locality_supported(pipeline)
        producer: dict[str, str] = {}
        for func in pipeline.functions:
            for output_name in _output_names(func):
                if self._output_intermediate(output_name) is not None:
                    producer[output_name] = output_name
        tasks: list[Task] = []
        for func in pipeline.functions:
            name = _task_name(func)
            deps = [
                _task_name(parent)
                for parent in pipeline.graph.predecessors(func)
                if parent in pipeline.functions
            ]
            # Parameters that refer to local intermediates add explicit
            # locality dependencies.
            local_inputs: list[str] = []
            remote_inputs: list[str] = []
            for parameter in func.parameters:
                producer_output = producer.get(parameter)
                if producer_output is None:
                    continue
                artifact = self._output_intermediate(producer_output)
                if artifact is None:  # pragma: no cover - producer mapping is consistent
                    continue
                if artifact.remote_readable:
                    remote_inputs.append(artifact.name)
                else:
                    local_inputs.append(artifact.name)

            local_outputs = []
            for artifact in self._output_intermediates(func):
                local_outputs.append(artifact)

            action = None
            if action_factory is not None:
                action = action_factory(func)
            tasks.append(
                Task(
                    name,
                    depends_on=deps,
                    local_inputs=local_inputs,
                    remote_inputs=remote_inputs,
                    local_outputs=local_outputs,
                    preferred_nodes=self.preferences.get(_output_names(func)[0], ()),
                    node=self.required_nodes.get(_output_names(func)[0]),
                    scratch=self.scratch.get(_output_names(func)[0], 0),
                    action=action,
                    item_id=self.item_id,
                ),
            )
        return tasks

    def _validate_locality_supported(self, pipeline: Pipeline) -> None:
        for func in pipeline.functions:
            if func.mapspec is None:
                continue
            local_outputs = [
                name for name in _output_names(func) if name in self.intermediates
            ]
            if len(local_outputs) > 1:
                msg = (
                    f"Function {_task_name(func)!r} has multiple locally stored outputs "
                    "combined with a MapSpec.  Use one local intermediate per function."
                )
                raise ValueError(msg)

    def _artifact_names_for(self, func: PipeFunc) -> list[str]:
        result = []
        for output_name in _output_names(func):
            artifact = self._output_intermediate(output_name)
            if artifact is not None:
                result.append(artifact.name)
        return result

    def _output_intermediate(self, output_name: str) -> LocalIntermediate | None:
        return self.intermediates.get(output_name)

    def _output_intermediates(self, func: PipeFunc) -> list[LocalIntermediate]:
        return [
            artifact
            for name in _output_names(func)
            if (artifact := self._output_intermediate(name)) is not None
        ]


def _output_names(func: PipeFunc) -> tuple[str, ...]:
    from pipefunc._utils import at_least_tuple

    return at_least_tuple(func.output_name)


def _task_name(func: PipeFunc) -> str:
    return "-".join(_output_names(func))


def _prepare_action(
    func: PipeFunc,
    *,
    run_info: Any,
    store: dict[str, Any],
    outputs: Any,
    fixed_indices: dict[str, int | slice] | None,
    chunksizes: Any,
    progress: Any,
    return_results: bool,
    cache: Any,
    node_executors: Mapping[str, Any],
    executor_map: Any,
) -> Callable[[Task, str], Any]:
    from pipefunc.map._run import _executor_for_func, _process_task, _submit_func

    def action(task: Task, node: str) -> Any:
        executor = node_executors.get(node)
        if executor is None:
            executor = _executor_for_func(func, executor_map)
        executor_dict = None if executor is None else {func.output_name: executor}
        kwargs_task = _submit_func(
            func,
            run_info,
            store,
            fixed_indices,
            executor_dict,
            chunksizes,
            progress,
            return_results,
            cache,
        )
        result = _process_task(func, kwargs_task, store, run_info, return_results)
        if return_results and result is not None:
            outputs.update(result)
        return result

    return action


def run_map_locality(
    pipeline: Pipeline,
    inputs: dict[str, Any] | pydantic.BaseModel,
    run_folder: str | Any | None = None,
    internal_shapes: Any | None = None,
    *,
    plan: LocalityPlan,
    output_names: OUTPUT_TYPE | Iterable[OUTPUT_TYPE] | None = None,
    parallel: bool = True,
    executor: Any | None = None,
    chunksizes: Any | None = None,
    storage: Any | None = None,
    persist_memory: bool = True,
    cleanup: bool | None = None,
    resume: bool = False,
    resume_validation: Any = "auto",
    fixed_indices: dict[str, int | slice] | None = None,
    auto_subpipeline: bool = False,
    show_progress: Any | None = None,
    return_results: bool = True,
    error_handling: Any = "raise",
) -> ResultDict:
    """Run a pipeline through the locality scheduler.

    If ``plan`` has no local intermediates the call is delegated to the regular
    eager implementation, preserving the original executor behaviour.
    """
    from pipefunc.map._run import _finalize_run_map, _maybe_executor, prepare_run
    from pipefunc.map._run_eager import run_map_eager

    if not plan.has_local_intermediates and not plan.required_nodes and not plan.preferences:
        return run_map_eager(
            pipeline,
            inputs,
            run_folder,
            internal_shapes,
            output_names=output_names,
            parallel=parallel,
            executor=executor,
            chunksizes=chunksizes,
            storage=storage,
            persist_memory=persist_memory,
            cleanup=cleanup,
            resume=resume,
            resume_validation=resume_validation,
            fixed_indices=fixed_indices,
            auto_subpipeline=auto_subpipeline,
            show_progress=show_progress,
            return_results=return_results,
            error_handling=error_handling,
        )

    prep = prepare_run(
        pipeline=pipeline,
        inputs=inputs,
        run_folder=run_folder,
        internal_shapes=internal_shapes,
        output_names=output_names,
        parallel=parallel,
        executor=executor,
        chunksizes=chunksizes,
        storage=storage,
        cleanup=cleanup,
        resume=resume,
        resume_validation=resume_validation,
        fixed_indices=fixed_indices,
        auto_subpipeline=auto_subpipeline,
        show_progress=show_progress,
        in_async=False,
        error_handling=error_handling,
    )

    with _maybe_executor(prep.executor, prep.parallel) as ex:
        node_executors = _explicit_node_executors(plan)

        def action_factory(func: PipeFunc) -> Callable[[Task, str], Any]:
            return _prepare_action(
                func,
                run_info=prep.run_info,
                store=prep.store,
                outputs=prep.outputs,
                fixed_indices=fixed_indices,
                chunksizes=prep.chunksizes,
                progress=prep.progress,
                return_results=return_results,
                cache=prep.pipeline.cache,
                node_executors=node_executors,
                executor_map=prep.executor,
            )

        tasks = plan.scheduler_tasks(prep.pipeline, action_factory=action_factory)
        scheduler = LocalityScheduler(
            plan.nodes,
            tasks,
            item_id=plan.item_id,
            raise_on_deadlock=True,
        )
        # Actions run inline in the scheduler; each action still uses the
        # configured executor for the map elements of its function.  This
        # avoids submitting scheduler actions into the same executor that the
        # actions themselves use for chunks.
        result = scheduler.run()
        if result.failed and error_handling == "raise":
            raise next(iter(result.failed.values()))
    return _finalize_run_map(prep, persist_memory)


def _explicit_node_executors(plan: LocalityPlan) -> dict[str, Any]:
    """Node-specific executors explicitly configured on ``Node`` objects."""
    if not isinstance(plan.nodes, list):
        return {}
    return {
        node.name: node.executor
        for node in plan.nodes
        if isinstance(node, Node) and node.executor is not None
    }


__all__ = ["LocalityPlan", "run_map_locality"]

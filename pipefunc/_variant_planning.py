"""Planning helpers for :class:`pipefunc.VariantPipeline`.

The helpers in this module answer a question that is deliberately separate from
execution: *given the columns that were actually uploaded, the defaults and bound
inputs of the pipeline, and a set of locked variant groups, which variant
selections can produce the requested outputs?*

No pipeline function is called while planning.
"""

from __future__ import annotations

import itertools
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

import networkx as nx

from pipefunc._utils import at_least_tuple

if TYPE_CHECKING:
    from pipefunc._pipefunc import PipeFunc
    from pipefunc._pipeline._types import OUTPUT_TYPE
    from pipefunc._variant_pipeline import VariantPipeline

ColumnSource = Literal["uploaded", "default", "bound", "produced", "missing"]


@dataclass(frozen=True, slots=True)
class ColumnRead:
    """A single parameter read performed by a function on a planned route.

    Parameters
    ----------
    function
        The name of the function that performs the read.
    function_output
        The output name(s) of that function.
    parameter
        The parameter name as used by the function.
    source
        Where the value comes from: an uploaded column, a function default, a
        bound (locked) input, an output produced by another selected function,
        or ``"missing"`` when the value cannot be obtained from any of those.
    column
        The actual column/output name for ``"uploaded"`` and ``"produced"``
        sources. It is the missing column name for ``"missing"`` reads and
        ``None`` for defaults and bound inputs.
    producer
        For ``"produced"`` reads, the output name(s) of the producing function.

    """

    function: str
    function_output: OUTPUT_TYPE
    parameter: str
    source: ColumnSource
    column: str | None = None
    producer: OUTPUT_TYPE | None = None


@dataclass(frozen=True, slots=True)
class VariantPlan:
    """A fully selected variant route and its input requirements.

    A plan only analyses the functions that are ancestors of the requested
    ``outputs``. Functions on unrelated side branches are intentionally ignored.

    Attributes
    ----------
    selection
        The complete variant selection, mapping variant group to variant name.
        The default group is represented by ``None``.
    outputs
        The requested publish outputs.
    functions
        Output names of the functions that participate in the requested outputs,
        in topological order.
    reads
        Every parameter read performed by those functions, with its provenance.
    missing_outputs
        Requested outputs that are not produced by this selection.
    default_matches
        Number of unlocked variant groups whose selection equals the current
        default. This is used for ordering plans.
    order
        Position of each option in configuration order. This is used as the
        tie-breaker when :attr:`default_matches` is equal.
    error
        A pipeline construction error for this selection, if any.

    """

    selection: dict[str | None, str]
    outputs: tuple[str, ...]
    functions: tuple[OUTPUT_TYPE, ...]
    reads: tuple[ColumnRead, ...]
    missing_outputs: tuple[str, ...]
    default_matches: int
    order: tuple[int, ...]
    error: str | None = None

    @property
    def feasible(self) -> bool:
        """Whether this route can run with the uploaded columns and locked inputs."""
        return not self.missing_outputs and not self.missing and self.error is None

    @property
    def is_feasible(self) -> bool:
        """Alias for :attr:`feasible`."""
        return self.feasible

    @property
    def variant(self) -> dict[str | None, str]:
        """Alias for :attr:`selection`."""
        return self.selection

    @property
    def missing(self) -> tuple[str, ...]:
        """Column names that are unavailable and not produced internally."""
        return _unique(
            read.column
            for read in self.reads
            if read.source == "missing" and read.column is not None
        )

    @property
    def missing_columns(self) -> tuple[str, ...]:
        """Alias for :attr:`missing`."""
        return self.missing

    @property
    def uploaded_columns(self) -> tuple[str, ...]:
        """Uploaded columns that this route actually reads."""
        return _unique(
            read.column
            for read in self.reads
            if read.source == "uploaded" and read.column is not None
        )

    @property
    def columns(self) -> tuple[str, ...]:
        """Alias for :attr:`uploaded_columns`."""
        return self.uploaded_columns

    @property
    def required_columns(self) -> tuple[str, ...]:
        """Uploaded or missing columns needed by this route."""
        columns = (
            read.column
            for read in self.reads
            if read.source in {"uploaded", "missing"} and read.column is not None
        )
        return _unique(columns)

    @property
    def produced_columns(self) -> tuple[str, ...]:
        """Internal outputs read by this route."""
        return _unique(
            read.column
            for read in self.reads
            if read.source == "produced" and read.column is not None
        )

    @property
    def default_parameters(self) -> tuple[str, ...]:
        """Parameters supplied by function defaults on this route."""
        return _unique(read.parameter for read in self.reads if read.source == "default")

    @property
    def bound_parameters(self) -> tuple[str, ...]:
        """Parameters supplied by already locked (bound) inputs on this route."""
        return _unique(read.parameter for read in self.reads if read.source == "bound")

    def reads_for(self, column: str) -> tuple[ColumnRead, ...]:
        """Return the reads that consume ``column`` from any source."""
        return tuple(read for read in self.reads if read.column == column)


@dataclass(frozen=True, slots=True)
class UnlockSuggestion:
    """A set of currently locked variant groups to unlock.

    Attributes
    ----------
    unlock
        Locked variant groups that must be unlocked. Groups not listed here stay
        locked.
    candidates
        All plans for this unlock set, in preferred order. Each plan reports its
        own :attr:`VariantPlan.missing` columns.
    plans
        The feasible subset of :attr:`candidates`.

    """

    unlock: tuple[str | None, ...]
    candidates: tuple[VariantPlan, ...]

    @property
    def groups(self) -> tuple[str | None, ...]:
        """Alias for :attr:`unlock`."""
        return self.unlock

    @property
    def groups_to_unlock(self) -> tuple[str | None, ...]:
        """Alias for :attr:`unlock`."""
        return self.unlock

    @property
    def plans(self) -> tuple[VariantPlan, ...]:
        """Feasible plans after unlocking these groups."""
        return tuple(plan for plan in self.candidates if plan.feasible)

    @property
    def feasible(self) -> bool:
        """Whether at least one feasible plan exists after unlocking."""
        return bool(self.plans)

    @property
    def missing_columns_by_route(self) -> tuple[tuple[dict[str | None, str], tuple[str, ...]], ...]:
        """Map each candidate selection to the columns it still needs."""
        return tuple((plan.selection, plan.missing) for plan in self.candidates)


@dataclass(frozen=True, slots=True)
class VariantPlanResult:
    """The result of a variant planning query.

    Attributes
    ----------
    outputs
        The requested publish outputs.
    available_inputs
        Uploaded columns that were considered available.
    locked
        Variant groups that were locked for this query.
    candidates
        Every variant selection, in preferred order. Infeasible candidates are
        kept so that their missing columns can be inspected.
    unlock_suggestions
        When no feasible plan exists and groups are locked, the minimal sets of
        locked groups to unlock. Each suggestion includes the preferred routes
        and their per-route missing columns.

    """

    outputs: tuple[str, ...]
    available_inputs: tuple[str, ...]
    locked: dict[str | None, str]
    candidates: tuple[VariantPlan, ...]
    unlock_suggestions: tuple[UnlockSuggestion, ...] = ()

    @property
    def plans(self) -> tuple[VariantPlan, ...]:
        """Feasible plans, in preferred order."""
        return tuple(plan for plan in self.candidates if plan.feasible)

    @property
    def feasible_plans(self) -> tuple[VariantPlan, ...]:
        """Alias for :attr:`plans`."""
        return self.plans

    @property
    def options(self) -> tuple[VariantPlan, ...]:
        """Alias for :attr:`plans`."""
        return self.plans

    @property
    def feasible(self) -> bool:
        """Whether at least one feasible plan exists."""
        return bool(self.plans)

    def __bool__(self) -> bool:
        return self.feasible

    @property
    def missing_columns_by_route(self) -> tuple[tuple[dict[str | None, str], tuple[str, ...]], ...]:
        """Map every candidate selection to the columns it still needs."""
        return tuple((plan.selection, plan.missing) for plan in self.candidates)


def plan_variants(
    pipeline: VariantPipeline,
    outputs: OUTPUT_TYPE | Iterable[OUTPUT_TYPE] | None = None,
    *,
    available_inputs: Iterable[str] | Mapping[str, Any] | None = None,
    locked: str | Mapping[str | None, str] | None = None,
) -> VariantPlanResult:
    """Plan feasible variant selections without executing any function.

    Parameters
    ----------
    pipeline
        The :class:`~pipefunc.VariantPipeline` to plan.
    outputs
        The publish output(s) to produce. A string or a tuple that is itself an
        output name is treated as one output. Other iterables are treated as a
        collection of output names.
    available_inputs
        The columns that were actually uploaded. Either an iterable of column
        names or a mapping whose keys are column names. Only names are used.
    locked
        Variant groups that are locked to a specific variant. A string can be
        used when the variant name is unambiguous across groups. A dictionary
        maps group names (possibly ``None`` for the default group) to variant
        names. Groups that are not locked are enumerated.

    Returns
    -------
    VariantPlanResult
        Feasible plans plus all ranked candidates and, when necessary, minimal
        unlock suggestions.

    Notes
    -----
    Candidate ordering follows the pipeline configuration:

    1. Selections that leave more groups at their current default come first.
    2. Ties are broken by the configured group order and then option order.

    Only functions that are ancestors of ``outputs`` are inspected. A missing
    column on a side branch therefore does not make an otherwise publishable
    output infeasible.

    A parameter is sourced from an uploaded column only when no function in the
    *whole variant pipeline* declares that name as an output. This prevents an
    uploaded ``normalized`` column from masquerading as the ``normalized``
    output of a cleaning variant that was not selected.

    """
    if outputs is None:
        msg = "`outputs` must be provided for a planning query."
        raise ValueError(msg)

    requested_outputs = _normalize_outputs(pipeline, outputs)
    available = _normalize_available_inputs(available_inputs)
    locked_selection = _normalize_locked(pipeline, locked)
    group_order, option_order = _ordered_variant_options(pipeline)
    default_selection = _default_selection(pipeline, group_order, option_order)

    candidates = _rank_candidates(
        pipeline,
        requested_outputs,
        available,
        locked_selection,
        default_selection,
        group_order,
        option_order,
    )
    feasible = any(candidate.feasible for candidate in candidates)
    suggestions: tuple[UnlockSuggestion, ...] = ()
    if not feasible and locked_selection:
        suggestions = _unlock_suggestions(
            pipeline,
            requested_outputs,
            available,
            locked_selection,
            default_selection,
            group_order,
            option_order,
        )

    return VariantPlanResult(
        outputs=requested_outputs,
        available_inputs=tuple(sorted(available)),
        locked=dict(locked_selection),
        candidates=candidates,
        unlock_suggestions=suggestions,
    )


def _rank_candidates(
    pipeline: VariantPipeline,
    outputs: tuple[str, ...],
    available: set[str],
    locked: dict[str | None, str],
    default_selection: dict[str | None, str],
    group_order: list[str | None],
    option_order: dict[str | None, list[str]],
) -> tuple[VariantPlan, ...]:
    candidates = [
        _build_plan(
            pipeline,
            selection,
            outputs,
            available,
            default_selection,
            group_order,
            option_order,
            free_groups={group for group in group_order if group not in locked},
        )
        for selection in _enumerate_selections(locked, group_order, option_order)
    ]
    candidates.sort(key=_plan_sort_key)
    return tuple(candidates)


def _plan_sort_key(plan: VariantPlan) -> tuple[int, tuple[int, ...]]:
    # Ranking is exactly: most free groups left at their current default first,
    # then configured group/option order.
    return (-plan.default_matches, plan.order)


def _build_plan(
    pipeline: VariantPipeline,
    selection: dict[str | None, str],
    outputs: tuple[str, ...],
    available: set[str],
    default_selection: dict[str | None, str],
    group_order: list[str | None],
    option_order: dict[str | None, list[str]],
    free_groups: set[str | None],
) -> VariantPlan:
    default_matches = sum(
        1
        for group, variant in selection.items()
        if group in free_groups and default_selection.get(group) == variant
    )
    order = tuple(option_order[group].index(selection[group]) for group in group_order)
    try:
        selected = pipeline.with_variant(select=selection)
    except (KeyError, TypeError, ValueError) as exc:
        return VariantPlan(
            selection=selection,
            outputs=outputs,
            functions=(),
            reads=(),
            missing_outputs=outputs,
            default_matches=default_matches,
            order=order,
            error=str(exc),
        )

    if not hasattr(selected, "output_to_func"):
        msg = f"Variant selection did not resolve to a Pipeline: `{selection}`."
        return VariantPlan(
            selection=selection,
            outputs=outputs,
            functions=(),
            reads=(),
            missing_outputs=outputs,
            default_matches=default_matches,
            order=order,
            error=msg,
        )

    output_to_func = selected.output_to_func
    missing_outputs = tuple(output for output in outputs if output not in output_to_func)
    graph = selected.graph
    relevant: set[PipeFunc] = set()
    for output in outputs:
        if (func := output_to_func.get(output)) is None:
            continue
        relevant.add(func)
        if func in graph:
            relevant.update(nx.ancestors(graph, func))
    functions = [func for func in selected.sorted_functions if func in relevant]

    internal_outputs = {
        name for func in pipeline.functions for name in at_least_tuple(func.output_name)
    }
    defaults = selected.defaults
    reads: list[ColumnRead] = []
    for func in functions:
        for parameter in func.parameters:
            if parameter == func.resources_variable:
                continue
            read = _resolve_parameter(
                func,
                parameter,
                output_to_func,
                defaults,
                internal_outputs,
                available,
            )
            reads.append(read)

    return VariantPlan(
        selection=selection,
        outputs=outputs,
        functions=tuple(func.output_name for func in functions),
        reads=tuple(reads),
        missing_outputs=missing_outputs,
        default_matches=default_matches,
        order=order,
    )


def _resolve_parameter(
    func: PipeFunc,
    parameter: str,
    output_to_func: dict[Any, PipeFunc],
    defaults: Mapping[str, Any],
    internal_outputs: set[str],
    available: set[str],
) -> ColumnRead:
    common = {
        "function": func.__name__,
        "function_output": func.output_name,
        "parameter": parameter,
    }
    if parameter in func.bound:
        return ColumnRead(**common, source="bound")
    if (producer := output_to_func.get(parameter)) is not None:
        return ColumnRead(
            **common,
            source="produced",
            column=parameter,
            producer=producer.output_name,
        )

    has_default = parameter in func.defaults or parameter in defaults
    if parameter not in internal_outputs and parameter in available:
        return ColumnRead(**common, source="uploaded", column=parameter)
    if has_default:
        return ColumnRead(**common, source="default")
    return ColumnRead(**common, source="missing", column=parameter)


def _unlock_suggestions(
    pipeline: VariantPipeline,
    outputs: tuple[str, ...],
    available: set[str],
    locked: dict[str | None, str],
    default_selection: dict[str | None, str],
    group_order: list[str | None],
    option_order: dict[str | None, list[str]],
) -> tuple[UnlockSuggestion, ...]:
    locked_groups = [group for group in group_order if group in locked]
    if not locked_groups:
        return ()

    # Prefer the smallest unlock set that yields a runnable route. If none can
    # run, report the smallest unlock sets that at least resolve the requested
    # outputs, together with each route's missing columns.
    structural: list[UnlockSuggestion] = []
    for size in range(1, len(locked_groups) + 1):
        runnable: list[UnlockSuggestion] = []
        for unlock in itertools.combinations(locked_groups, size):
            remaining_locked = {
                group: variant for group, variant in locked.items() if group not in unlock
            }
            candidates = _rank_candidates(
                pipeline,
                outputs,
                available,
                remaining_locked,
                default_selection,
                group_order,
                option_order,
            )
            routes = tuple(candidate for candidate in candidates if _has_route(candidate))
            if not routes:
                continue
            suggestion = UnlockSuggestion(unlock=unlock, candidates=routes)
            if suggestion.feasible:
                runnable.append(suggestion)
            else:
                structural.append(suggestion)
        if runnable:
            return tuple(runnable)
    if structural:
        return tuple(structural)

    # No combination is structurally viable even after unlocking everything.
    # Report the fully unlocked candidate routes so the missing outputs are clear.
    candidates = _rank_candidates(
        pipeline,
        outputs,
        available,
        {},
        default_selection,
        group_order,
        option_order,
    )
    return (UnlockSuggestion(unlock=tuple(locked_groups), candidates=candidates),)


def _has_route(plan: VariantPlan) -> bool:
    """Whether ``plan`` resolves to a pipeline that produces all requested outputs."""
    return plan.error is None and not plan.missing_outputs


def _enumerate_selections(
    locked: Mapping[str | None, str],
    group_order: list[str | None],
    option_order: dict[str | None, list[str]],
) -> Iterable[dict[str | None, str]]:
    choices = [[locked[group]] if group in locked else option_order[group] for group in group_order]
    for combination in itertools.product(*choices):
        yield dict(zip(group_order, combination))


def _ordered_variant_options(
    pipeline: VariantPipeline,
) -> tuple[list[str | None], dict[str | None, list[str]]]:
    group_order: list[str | None] = []
    option_order: dict[str | None, list[str]] = {}
    for func in pipeline.functions:
        for group, variant in func.variant.items():
            if group not in option_order:
                group_order.append(group)
                option_order[group] = []
            if variant not in option_order[group]:
                option_order[group].append(variant)
    return group_order, option_order


def _default_selection(
    pipeline: VariantPipeline,
    group_order: list[str | None],
    option_order: dict[str | None, list[str]],
) -> dict[str | None, str]:
    default = pipeline.default_variant
    if default is None:
        explicit: dict[str | None, str] = {}
    elif isinstance(default, str):
        explicit = _resolve_variant_name(pipeline, default)
    else:
        explicit = dict(default)
    # Match the selection widget: an explicit default wins, otherwise the first
    # configured option is the effective default.
    return {group: explicit.get(group, option_order[group][0]) for group in group_order}


def _normalize_locked(
    pipeline: VariantPipeline,
    locked: str | Mapping[str | None, str] | None,
) -> dict[str | None, str]:
    if locked is None:
        return {}
    if isinstance(locked, str):
        selection = _resolve_variant_name(pipeline, locked)
    elif isinstance(locked, Mapping):
        selection = dict(locked)
    else:
        msg = f"Invalid `locked` type: `{type(locked)}`. Expected `str` or `dict`."
        raise TypeError(msg)

    group_order, option_order = _ordered_variant_options(pipeline)
    for group, variant in selection.items():
        if group not in option_order:
            groups = ", ".join(str(group) for group in group_order)
            msg = f"Unknown variant group: `{group}`. Use one of: `{groups}`."
            raise ValueError(msg)
        if variant not in option_order[group]:
            variants = ", ".join(option_order[group])
            msg = f"Unknown variant: `{variant}` in group `{group}`. Use one of: `{variants}`."
            raise ValueError(msg)
    return selection


def _resolve_variant_name(pipeline: VariantPipeline, variant: str) -> dict[str | None, str]:
    groups = {
        group
        for func in pipeline.functions
        for group, name in func.variant.items()
        if name == variant
    }
    if len(groups) > 1:
        msg = f"Ambiguous variant: `{variant}`, could be in either `{groups}`."
        raise ValueError(msg)
    if not groups:
        known = _unique(name for func in pipeline.functions for name in func.variant.values())
        msg = f"Unknown variant: `{variant}`, choose one of: `{', '.join(known)}`."
        raise ValueError(msg)
    return {groups.pop(): variant}


def _normalize_outputs(
    pipeline: VariantPipeline,
    outputs: OUTPUT_TYPE | Iterable[OUTPUT_TYPE],
) -> tuple[str, ...]:
    if isinstance(outputs, str):
        return (outputs,)
    tuple_outputs = {at_least_tuple(func.output_name) for func in pipeline.functions}
    if isinstance(outputs, tuple) and outputs in tuple_outputs:
        return outputs  # type: ignore[return-value]
    if isinstance(outputs, tuple):
        return tuple(outputs)  # type: ignore[arg-type]
    normalized = tuple(outputs)  # type: ignore[arg-type]
    if not normalized:
        msg = "At least one output must be provided."
        raise ValueError(msg)
    return normalized


def _normalize_available_inputs(
    available_inputs: Iterable[str] | Mapping[str, Any] | None,
) -> set[str]:
    if available_inputs is None:
        return set()
    if isinstance(available_inputs, str):
        return {available_inputs}
    if isinstance(available_inputs, Mapping):
        return set(available_inputs)
    return set(available_inputs)


def _unique(values: Iterable[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(values))

"""Query-side invariant computation over all legal cross-terminal orders."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from inventory_query.core import (
    ABSENT_STATE,
    CellState,
    Region,
    state_to_dict,
)
from inventory_query.ledger import (
    Manifest,
    OrderSimulation,
    canonical_order_rank,
    enumerate_simulations,
    final_cell,
    order_label,
)


@dataclass(frozen=True, slots=True)
class WorldCell:
    """The state of one shelf in one concrete order."""

    order_index: int
    order_label: str
    order: tuple[str, ...]
    state: CellState
    valid: bool


@dataclass(frozen=True, slots=True)
class IndexVerdict:
    """Invariant verdict for a single critical shelf index."""

    index: int
    guaranteed: bool
    outcomes: list[WorldCell]
    distinct_states: list[CellState]

    def possible_dicts(self) -> list[dict[str, Any]]:
        return [state_to_dict(state) for state in self.distinct_states]


@dataclass(frozen=True, slots=True)
class Row:
    """One compressed row of the query answer (a run of shelves)."""

    start: int
    end: int
    guaranteed: bool
    state: CellState
    verdict: IndexVerdict | None = None

    @property
    def length(self) -> int:
        return self.end - self.start

    def range_label(self) -> str:
        if self.length == 1:
            return f"格{self.start}"
        return f"格{self.start}..{self.end - 1}（{self.length} 个货架）"


@dataclass(frozen=True, slots=True)
class NamedPropertyNote:
    """A non-index array property (e.g. ``"01"``) attached to the object."""

    source: str
    key: str
    value: Any
    raw_repr: str


@dataclass(frozen=True, slots=True)
class CrosscheckOrder:
    """One of the two concrete real orders used to re-check uncertain ranges."""

    order_index: int
    label: str
    order: tuple[str, ...]
    valid: bool
    invalid_reason: str | None
    regions: list[Region]
    steps: list[dict[str, Any]]


@dataclass(frozen=True, slots=True)
class CrosscheckReport:
    base: RangeReport
    orders: list[CrosscheckOrder]


@dataclass(frozen=True, slots=True)
class RangeReport:
    """Result of querying ``[range_start, range_end)`` under a record variant."""

    task_id: str
    variant: str
    range_start: int
    range_end: int
    legal_orders: list[OrderSimulation]
    rejected_orders: list[OrderSimulation]
    all_orders: list[OrderSimulation]
    verdicts: dict[int, IndexVerdict]
    rows: list[Row]
    named_properties: list[NamedPropertyNote]
    reference_labels: dict[str, str]

    def guaranteed_rows(self) -> list[Row]:
        return [row for row in self.rows if row.guaranteed]

    def uncertain_rows(self) -> list[Row]:
        return [row for row in self.rows if not row.guaranteed]


def _critical_indexes(manifest: Manifest) -> set[int]:
    """Indexes that can ever carry a non-absent ledger state.

    Only the decoded original snapshot entries and the explicit (non-hole)
    cells of increments write shelf states.  Increment holes are no-ops and
    non-canonical string properties are not shelves.
    """
    critical: set[int] = set(manifest.decode_snapshot().entries)
    for event in manifest.increment_events():
        critical.update(manifest.decode_increment(event).entries)
    return critical


def build_range_report(
    manifest: Manifest,
    *,
    range_start: int | None = None,
    range_end: int | None = None,
    include_confirmations: bool = False,
    variant: str | None = None,
) -> RangeReport:
    """Compute the answer that holds under every legal order.

    The result is compressed into runs: indexes never touched by any payload
    are emitted as one absent run no matter how large the gap.
    """
    start = manifest.range_start if range_start is None else range_start
    end = manifest.range_end if range_end is None else range_end
    if start < 0 or end < start:
        raise ValueError(f"invalid query range [{start}, {end})")

    variant_name = variant or ("confirmed" if include_confirmations else "base")
    simulations = enumerate_simulations(
        manifest, include_confirmations=include_confirmations
    )
    legal = sorted(
        (sim for sim in simulations if sim.valid),
        key=lambda sim: canonical_order_rank(manifest, sim.order),
    )
    rejected = [sim for sim in simulations if not sim.valid]

    reference_labels = {
        str(index): order_label(manifest, sim.order) for index, sim in enumerate(legal)
    }

    critical = _critical_indexes(manifest)
    in_range_critical = sorted(index for index in critical if start <= index < end)

    verdicts: dict[int, IndexVerdict] = {}
    for index in in_range_critical:
        outcomes: list[WorldCell] = []
        distinct: dict[tuple[str, Any], CellState] = {}
        for order_index, simulation in enumerate(legal):
            state = final_cell(simulation, index)
            label = order_label(manifest, simulation.order)
            outcomes.append(
                WorldCell(
                    order_index=order_index,
                    order_label=label,
                    order=simulation.order,
                    state=state,
                    valid=True,
                )
            )
            key = state.outcome_key()
            distinct.setdefault(key, state)
        distinct_states = list(distinct.values())
        verdicts[index] = IndexVerdict(
            index=index,
            guaranteed=len(distinct_states) == 1,
            outcomes=outcomes,
            distinct_states=distinct_states,
        )

    rows = _build_rows(start, end, in_range_critical, verdicts)

    named_properties: list[NamedPropertyNote] = []
    snapshot = manifest.decode_snapshot()
    for key, value in snapshot.named_properties.items():
        named_properties.append(
            NamedPropertyNote(
                source=manifest.snapshot_payload,
                key=key,
                value=value,
                raw_repr=repr(value),
            )
        )
    for event in manifest.increment_events():
        decoded = manifest.decode_increment(event)
        for key, value in decoded.named_properties.items():
            named_properties.append(
                NamedPropertyNote(
                    source=f"{event.id}:{event.payload}",
                    key=key,
                    value=value,
                    raw_repr=repr(value),
                )
            )

    return RangeReport(
        task_id=manifest.task_id,
        variant=variant_name,
        range_start=start,
        range_end=end,
        legal_orders=legal,
        rejected_orders=rejected,
        all_orders=simulations,
        verdicts=verdicts,
        rows=rows,
        named_properties=named_properties,
        reference_labels=reference_labels,
    )


def _build_rows(
    start: int,
    end: int,
    critical_indexes: list[int],
    verdicts: dict[int, IndexVerdict],
) -> list[Row]:
    """Partition the range into compressed rows.

    Split the range into gap runs and per-critical-shelf rows, then merge
    adjacent rows that share one guaranteed outcome.
    """
    raw_rows: list[Row] = []
    cursor = start
    for index in critical_indexes:
        if index > cursor:
            raw_rows.append(
                Row(start=cursor, end=index, guaranteed=True, state=ABSENT_STATE)
            )
        verdict = verdicts[index]
        if verdict.guaranteed:
            state = verdict.distinct_states[0]
            raw_rows.append(
                Row(
                    start=index,
                    end=index + 1,
                    guaranteed=True,
                    state=state,
                    verdict=verdict,
                )
            )
        else:
            raw_rows.append(
                Row(
                    start=index,
                    end=index + 1,
                    guaranteed=False,
                    state=ABSENT_STATE,
                    verdict=verdict,
                )
            )
        cursor = index + 1
    if cursor < end:
        raw_rows.append(Row(start=cursor, end=end, guaranteed=True, state=ABSENT_STATE))

    merged: list[Row] = []
    for row in raw_rows:
        if (
            merged
            and merged[-1].guaranteed
            and row.guaranteed
            and merged[-1].state.outcome_key() == row.state.outcome_key()
        ):
            previous = merged[-1]
            merged[-1] = Row(
                start=previous.start,
                end=row.end,
                guaranteed=True,
                state=previous.state,
                verdict=None,
            )
        else:
            merged.append(row)
    return merged


def crosscheck_report(manifest: Manifest, **kwargs: Any) -> CrosscheckReport:
    """Build the base invariant report plus one concrete replay per legal order.

    The two (or more) real orderings are the enumerated legal linear
    extensions; each carries its full compressed ledger trace so uncertain
    ranges can be复核 against the exact length declarations and increments.
    """
    base = build_range_report(manifest, include_confirmations=False, **kwargs)
    orders: list[CrosscheckOrder] = []
    for order_index, simulation in enumerate(base.legal_orders):
        steps = [_step_to_dict(step) for step in simulation.steps]
        regions = simulation.ledger.region_view() if simulation.ledger else []
        orders.append(
            CrosscheckOrder(
                order_index=order_index,
                label=order_label(manifest, simulation.order),
                order=simulation.order,
                valid=simulation.valid,
                invalid_reason=simulation.invalid_reason,
                regions=regions,
                steps=steps,
            )
        )
    return CrosscheckReport(base=base, orders=orders)


def _step_to_dict(step: Any) -> dict[str, Any]:
    return {
        "event_id": step.event_id,
        "action": step.action,
        "length_before": step.length_before,
        "length_after": step.length_after,
        "detail": step.detail,
        "removed_spans": [
            {
                "start": span.start,
                "end": span.end,
                "label": _span_label(span.start, span.end),
            }
            for span in step.removed_spans
        ],
        "written": {
            str(index): state_to_dict(state)
            for index, state in sorted(step.written.items())
        },
        "regions_after": [
            {
                "start": region.start,
                "end": region.end,
                "label": region.range_label(),
                **state_to_dict(region.state),
            }
            for region in step.regions_after
        ],
    }


def _span_label(start: int, end: int) -> str:
    if end - start == 1:
        return f"格{start}"
    return f"格{start}..{end - 1}"


def report_to_dict(report: RangeReport) -> dict[str, Any]:
    """JSON-serializable view of a :class:`RangeReport`."""
    return {
        "task_id": report.task_id,
        "variant": report.variant,
        "range": [report.range_start, report.range_end],
        "legal_order_count": len(report.legal_orders),
        "rejected_order_count": len(report.rejected_orders),
        "legal_orders": [
            {
                "index": index,
                "label": order_label_from_report(report, simulation, index),
                "order": list(simulation.order),
                "final_length": simulation.ledger.length if simulation.ledger else None,
                "final_regions": [
                    {
                        "start": region.start,
                        "end": region.end,
                        "label": region.range_label(),
                        **state_to_dict(region.state),
                    }
                    for region in (
                        simulation.ledger.region_view() if simulation.ledger else []
                    )
                ],
            }
            for index, simulation in enumerate(report.legal_orders)
        ],
        "rejected_orders": [
            {
                "order": list(simulation.order),
                "reason": simulation.invalid_reason,
            }
            for simulation in report.rejected_orders
        ],
        "rows": [
            {
                "start": row.start,
                "end": row.end,
                "label": row.range_label(),
                "length": row.length,
                "guaranteed": row.guaranteed,
                "state": state_to_dict(row.state) if row.guaranteed else None,
                "verdict": _verdict_to_dict(row.verdict) if row.verdict else None,
            }
            for row in report.rows
        ],
        "shelf_verdicts": {
            str(index): _verdict_to_dict(verdict)
            for index, verdict in sorted(report.verdicts.items())
        },
        "named_properties": [
            {
                "source": note.source,
                "key": note.key,
                "value": note.value
                if isinstance(note.value, (str, int, float, bool, type(None)))
                else note.raw_repr,
                "raw_repr": note.raw_repr,
            }
            for note in report.named_properties
        ],
    }


def order_label_from_report(
    report: RangeReport, simulation: OrderSimulation, index: int
) -> str:
    return report.reference_labels.get(str(index), " + ".join(simulation.order))


def _verdict_to_dict(verdict: IndexVerdict) -> dict[str, Any]:
    return {
        "index": verdict.index,
        "label": f"格{verdict.index}",
        "guaranteed": verdict.guaranteed,
        "distinct_states": verdict.possible_dicts(),
        "per_order": [
            {
                "order_index": cell.order_index,
                "order_label": cell.order_label,
                "order": list(cell.order),
                "state": state_to_dict(cell.state),
            }
            for cell in verdict.outcomes
        ],
    }


def crosscheck_to_dict(crosscheck: CrosscheckReport) -> dict[str, Any]:
    return {
        "base": report_to_dict(crosscheck.base),
        "reference_orders": [
            {
                "order_index": order.order_index,
                "label": order.label,
                "order": list(order.order),
                "valid": order.valid,
                "invalid_reason": order.invalid_reason,
                "final_regions": [
                    {
                        "start": region.start,
                        "end": region.end,
                        "label": region.range_label(),
                        **state_to_dict(region.state),
                    }
                    for region in order.regions
                ],
                "steps": order.steps,
            }
            for order in crosscheck.orders
        ],
    }


def summarize_status(report: RangeReport) -> dict[str, Any]:
    """Compact headline counts used by the CLI and final answer."""
    guaranteed = [row for row in report.rows if row.guaranteed]
    uncertain = [row for row in report.rows if not row.guaranteed]
    return {
        "variant": report.variant,
        "range": [report.range_start, report.range_end],
        "legal_orders": len(report.legal_orders),
        "rejected_orders": len(report.rejected_orders),
        "guaranteed_rows": len(guaranteed),
        "uncertain_shelves": [row.start for row in uncertain],
        "uncertain_verdict": {
            str(index): [state.status.value for state in verdict.distinct_states]
            for index, verdict in sorted(report.verdicts.items())
            if not verdict.guaranteed
        },
    }

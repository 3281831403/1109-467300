"""Event records, cross-terminal ordering constraints and ledger simulation."""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from inventory_query.core import (
    ABSENT_STATE,
    CellState,
    DecodedArray,
    Region,
    Span,
    compressed_regions,
    decode_v8_array,
)


class InventoryQueryError(ValueError):
    """Base class for manifest / ordering / ledger errors."""


class ManifestError(InventoryQueryError):
    """The scenario manifest is inconsistent."""


class ConstraintCycleError(ManifestError):
    """Ordering constraints contain a cycle."""


class DisabledShelfWrite(InventoryQueryError):
    """An atomic increment writes a shelf that is disabled at that moment."""

    def __init__(self, event_id: str, indexes: list[int], length: int) -> None:
        self.event_id = event_id
        self.indexes = indexes
        self.length = length
        super().__init__(
            f"increment {event_id} writes disabled shelf(s) {indexes} "
            f"while enabled length is {length}"
        )


@dataclass(frozen=True, slots=True)
class Pin:
    """One recorded ordering pin ``before < after``."""

    before: str
    after: str
    source: str = ""
    note: str = ""


@dataclass(frozen=True, slots=True)
class Event:
    """A recorded terminal event.

    ``kind`` is either ``"length_declaration"`` (an administrator whole-array
    length statement) or ``"increment"`` (one atomic V8 sparse-array payload).
    """

    id: str
    kind: str
    terminal: str
    citation: str
    note: str = ""
    new_length: int | None = None
    expected_before: int | None = None
    payload: str | None = None
    atomic: bool = True


@dataclass(frozen=True, slots=True)
class Manifest:
    """The complete recorded scenario: payloads, per-terminal orders and pins."""

    task_id: str
    title: str
    base_dir: Path
    range_start: int
    range_end: int
    snapshot_payload: str
    snapshot_declared_length: int
    snapshot_note: str
    events: list[Event]
    terminal_local_order: dict[str, list[str]]
    handoff_pins: list[Pin]
    confirmations: list[Pin]
    raw: dict[str, Any] = field(default_factory=dict)

    def event_by_id(self, event_id: str) -> Event:
        for event in self.events:
            if event.id == event_id:
                return event
        raise ManifestError(f"unknown event id: {event_id}")

    def payload_path(self, relative: str) -> Path:
        path = Path(relative)
        if path.is_absolute():
            return path
        return self.base_dir / path

    def decode_snapshot(self) -> DecodedArray:
        return decode_v8_array(
            self.payload_path(self.snapshot_payload),
            source=self.snapshot_payload,
        )

    def decode_increment(self, event: Event) -> DecodedArray:
        if event.payload is None:
            raise ManifestError(f"increment event {event.id} has no payload")
        return decode_v8_array(self.payload_path(event.payload), source=event.payload)

    def increment_events(self) -> list[Event]:
        return [event for event in self.events if event.kind == "increment"]

    def length_events(self) -> list[Event]:
        return [event for event in self.events if event.kind == "length_declaration"]


def load_manifest(path: str | Path) -> Manifest:
    """Load and validate a scenario ``manifest.json``."""
    manifest_path = Path(path).resolve()
    raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    base_dir = manifest_path.parent

    try:
        range_values = raw["query"]["range"]
        range_start, range_end = int(range_values[0]), int(range_values[1])
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        raise ManifestError("manifest.query.range must be [start, end)") from exc
    if range_start < 0 or range_end < range_start:
        raise ManifestError(f"invalid query range: {range_values!r}")

    snapshot = raw["snapshot"]
    events: list[Event] = []
    for item in raw.get("events", []):
        kind = item["type"]
        if kind not in {"length_declaration", "increment"}:
            raise ManifestError(f"unsupported event type: {kind}")
        events.append(
            Event(
                id=item["id"],
                kind=kind,
                terminal=item["terminal"],
                citation=item.get("citation", item["id"]),
                note=item.get("note", ""),
                new_length=item.get("new_length"),
                expected_before=item.get("expected_length_before"),
                payload=item.get("payload"),
                atomic=bool(item.get("atomic", True)),
            )
        )

    event_ids = {event.id for event in events}
    if len(event_ids) != len(events):
        raise ManifestError("duplicate event ids in manifest")

    terminal_local_order: dict[str, list[str]] = {}
    for terminal, record in raw.get("terminals", {}).items():
        order = list(record.get("local_order", []))
        for event_id in order:
            if event_id not in event_ids:
                raise ManifestError(
                    f"terminal {terminal} local order references "
                    f"unknown event {event_id}"
                )
            if self_terminal := _event_terminal(events, event_id):
                if self_terminal != terminal:
                    raise ManifestError(
                        f"event {event_id} belongs to terminal {self_terminal}, "
                        f"but is listed under {terminal}"
                    )
        terminal_local_order[terminal] = order

    def parse_pins(items: list[dict[str, Any]], field_name: str) -> list[Pin]:
        pins: list[Pin] = []
        for item in items:
            pin = Pin(
                before=item["before"],
                after=item["after"],
                source=item.get("source", field_name),
                note=item.get("note", ""),
            )
            if pin.before not in event_ids or pin.after not in event_ids:
                raise ManifestError(
                    f"{field_name} pin references unknown event: "
                    f"{pin.before} < {pin.after}"
                )
            pins.append(pin)
        return pins

    handoff_pins = parse_pins(raw.get("handoff_pins", []), "handoff")
    confirmations = parse_pins(raw.get("confirmations", []), "confirmation")

    snapshot_payload = snapshot["payload"]
    snapshot_declared_length = int(snapshot.get("declared_length", -1))

    return Manifest(
        task_id=raw.get("task_id", base_dir.name),
        title=raw.get("title", ""),
        base_dir=base_dir,
        range_start=range_start,
        range_end=range_end,
        snapshot_payload=snapshot_payload,
        snapshot_declared_length=snapshot_declared_length,
        snapshot_note=snapshot.get("note", ""),
        events=events,
        terminal_local_order=terminal_local_order,
        handoff_pins=handoff_pins,
        confirmations=confirmations,
        raw=raw,
    )


def _event_terminal(events: list[Event], event_id: str) -> str | None:
    for event in events:
        if event.id == event_id:
            return event.terminal
    return None


@dataclass(slots=True)
class LedgerStep:
    """One applied event and its effect on the sparse ledger."""

    event_id: str
    action: str
    length_before: int
    length_after: int
    regions_after: list[Region]
    removed_spans: list[Span] = field(default_factory=list)
    written: dict[int, CellState] = field(default_factory=dict)
    detail: str = ""


@dataclass(slots=True)
class Ledger:
    """Mutable sparse shelf ledger: enabled length plus explicit cells."""

    length: int
    cells: dict[int, CellState]
    steps: list[LedgerStep] = field(default_factory=list)

    def region_view(self) -> list[Region]:
        return compressed_regions(self.length, self.cells)


@dataclass(frozen=True, slots=True)
class OrderSimulation:
    """Result of replaying one total order of the recorded events."""

    order: tuple[str, ...]
    valid: bool
    invalid_reason: str | None
    ledger: Ledger | None
    steps: list[LedgerStep]
    constraint_sources: dict[tuple[str, str], str]


def constraint_edges(
    manifest: Manifest, *, include_confirmations: bool
) -> dict[tuple[str, str], str]:
    """Build the partial-order edges (``before < after``) with their sources."""
    edges: dict[tuple[str, str], str] = {}

    for terminal, order in manifest.terminal_local_order.items():
        for before, after in zip(order, order[1:], strict=False):
            edges.setdefault((before, after), f"{terminal} 终端原记顺序")

    for pin in manifest.handoff_pins:
        edges.setdefault((pin.before, pin.after), pin.source or "交接记录")

    if include_confirmations:
        for pin in manifest.confirmations:
            edges.setdefault((pin.before, pin.after), pin.source or "确认记录")

    return edges


def _assert_acyclic(event_ids: set[str], edges: dict[tuple[str, str], str]) -> None:
    indegree = {event_id: 0 for event_id in event_ids}
    adjacency: dict[str, list[str]] = {event_id: [] for event_id in event_ids}
    for before, after in edges:
        if before not in indegree or after not in indegree:
            raise ManifestError(
                f"constraint references unknown event: {before} < {after}"
            )
        adjacency[before].append(after)
        indegree[after] += 1

    remaining = set(event_ids)
    queue = [event_id for event_id in event_ids if indegree[event_id] == 0]
    seen = 0
    while queue:
        node = queue.pop()
        seen += 1
        remaining.discard(node)
        for nxt in adjacency[node]:
            indegree[nxt] -= 1
            if indegree[nxt] == 0:
                queue.append(nxt)
    if seen != len(event_ids):
        cyclic = sorted(remaining)
        raise ConstraintCycleError(f"cycle in ordering constraints involving: {cyclic}")


def iter_topological_orders(
    event_ids: list[str], edges: dict[tuple[str, str], str]
) -> Iterator[tuple[str, ...]]:
    """Yield every linear extension of the constrained partial order."""
    ids = list(event_ids)
    _assert_acyclic(set(ids), edges)

    adjacency: dict[str, set[str]] = {event_id: set() for event_id in ids}
    indegree = {event_id: 0 for event_id in ids}
    for before, after in edges:
        if after not in adjacency[before]:
            adjacency[before].add(after)
            indegree[after] += 1

    def backtrack(remaining: set[str], current: list[str]) -> Iterator[tuple[str, ...]]:
        if not remaining:
            yield tuple(current)
            return
        available = [event_id for event_id in remaining if indegree[event_id] == 0]
        for choice in sorted(available):
            next_remaining = remaining - {choice}
            for nxt in adjacency[choice]:
                indegree[nxt] -= 1
            current.append(choice)
            yield from backtrack(next_remaining, current)
            current.pop()
            for nxt in adjacency[choice]:
                indegree[nxt] += 1

    yield from backtrack(set(ids), [])


def initial_ledger(manifest: Manifest) -> Ledger:
    """Build the baseline ledger from the decoded original snapshot."""
    snapshot = manifest.decode_snapshot()
    if (
        manifest.snapshot_declared_length >= 0
        and snapshot.length != manifest.snapshot_declared_length
    ):
        raise ManifestError(
            f"snapshot {manifest.snapshot_payload} decodes to length "
            f"{snapshot.length}, but manifest declares "
            f"{manifest.snapshot_declared_length}"
        )
    cells = {
        index: CellState(state.status, value=state.value, source="snapshot.original")
        for index, state in snapshot.entries.items()
    }
    ledger = Ledger(length=snapshot.length, cells=cells)
    ledger.steps.append(
        LedgerStep(
            event_id="snapshot.original",
            action="snapshot",
            length_before=0,
            length_after=snapshot.length,
            regions_after=ledger.region_view(),
            written={index: state for index, state in cells.items()},
            detail=manifest.snapshot_note,
        )
    )
    return ledger


def apply_length_declaration(ledger: Ledger, event: Event) -> LedgerStep:
    """Apply an administrator whole-array length declaration.

    Shrinking removes every cell outside the new range; expanding only changes
    the enabled length — removed shelves are never restored.
    """
    if event.new_length is None:
        raise ManifestError(f"length event {event.id} missing new_length")
    new_length = event.new_length
    if new_length < 0:
        raise ManifestError(f"length event {event.id} has negative length {new_length}")

    length_before = ledger.length
    removed_indexes = sorted(index for index in ledger.cells if index >= new_length)
    removed_spans = _indexes_to_spans(removed_indexes)

    if new_length < length_before:
        for index in removed_indexes:
            del ledger.cells[index]
        action = "length_shrink"
        detail = (
            f"长度声明 {length_before} -> {new_length}；移去范围外旧格 "
            f"{[span.range_label() for span in removed_spans] or '（无显式格）'}；"
            "之后扩回也不恢复。"
        )
    elif new_length > length_before:
        action = "length_expand"
        detail = (
            f"长度声明 {length_before} -> {new_length}；新启用格均为洞，"
            "缩短时移去的旧格不恢复。"
        )
    else:
        action = "length_noop"
        detail = f"长度声明保持 {new_length}。"

    ledger.length = new_length
    step = LedgerStep(
        event_id=event.id,
        action=action,
        length_before=length_before,
        length_after=new_length,
        regions_after=ledger.region_view(),
        removed_spans=removed_spans,
        detail=detail,
    )
    ledger.steps.append(step)
    return step


def _indexes_to_spans(indexes: list[int]) -> list[Span]:
    if not indexes:
        return []
    spans: list[Span] = []
    start = previous = indexes[0]
    for index in indexes[1:]:
        if index == previous + 1:
            previous = index
            continue
        spans.append(Span(start, previous + 1))
        start = previous = index
    spans.append(Span(start, previous + 1))
    return spans


def apply_increment(ledger: Ledger, event: Event, decoded: DecodedArray) -> LedgerStep:
    """Apply one atomic increment.

    All explicit cells are written together at the event's single order
    position.  A write targeting an index outside the currently enabled length
    cannot hold, so the whole placement is rejected by the caller.
    """
    disabled = sorted(index for index in decoded.entries if index >= ledger.length)
    if disabled:
        raise DisabledShelfWrite(event.id, disabled, ledger.length)

    written: dict[int, CellState] = {}
    for index, state in decoded.entries.items():
        new_state = CellState(status=state.status, value=state.value, source=event.id)
        ledger.cells[index] = new_state
        written[index] = new_state

    hole_indexes = [
        index for index in range(decoded.length) if index not in decoded.entries
    ]
    step = LedgerStep(
        event_id=event.id,
        action="increment_apply",
        length_before=ledger.length,
        length_after=ledger.length,
        regions_after=ledger.region_view(),
        written=written,
        detail=(
            f"整份增量同时生效：显式写入 {sorted(written)}；"
            f"洞格（本次没写）{hole_indexes}；命名属性不占货架。"
        ),
    )
    ledger.steps.append(step)
    return step


def simulate_order(
    manifest: Manifest,
    order: tuple[str, ...],
    decoded_cache: dict[str, DecodedArray] | None = None,
) -> OrderSimulation:
    """Replay one total order, classifying it as legal or invalid."""
    cache = decoded_cache if decoded_cache is not None else {}
    edges = constraint_edges(manifest, include_confirmations=False)
    sources = {edge: source for edge, source in edges.items()}

    ledger = initial_ledger(manifest)
    try:
        for event_id in order:
            event = manifest.event_by_id(event_id)
            if event.kind == "length_declaration":
                apply_length_declaration(ledger, event)
            elif event.kind == "increment":
                if event.id not in cache:
                    cache[event.id] = manifest.decode_increment(event)
                apply_increment(ledger, event, cache[event.id])
            else:  # pragma: no cover - validated at load
                raise ManifestError(f"unknown event kind: {event.kind}")
        return OrderSimulation(
            order=order,
            valid=True,
            invalid_reason=None,
            ledger=ledger,
            steps=list(ledger.steps),
            constraint_sources=sources,
        )
    except DisabledShelfWrite as exc:
        return OrderSimulation(
            order=order,
            valid=False,
            invalid_reason=str(exc),
            ledger=None,
            steps=list(ledger.steps),
            constraint_sources=sources,
        )


def enumerate_simulations(
    manifest: Manifest, *, include_confirmations: bool = False
) -> list[OrderSimulation]:
    """Enumerate every legal-record-consistent total order and replay it.

    Returns all linear extensions of the constrained partial order, each tagged
    with whether the atomic increments can actually apply given the enabled
    shelf lengths at their position.
    """
    edges = constraint_edges(manifest, include_confirmations=include_confirmations)
    event_ids = [event.id for event in manifest.events]
    cache: dict[str, DecodedArray] = {}
    simulations: list[OrderSimulation] = []
    for order in iter_topological_orders(event_ids, edges):
        if include_confirmations:
            simulation = simulate_order_with_edges(manifest, order, edges, cache)
        else:
            simulation = simulate_order(manifest, order, cache)
        simulations.append(simulation)
    return simulations


def simulate_order_with_edges(
    manifest: Manifest,
    order: tuple[str, ...],
    edges: dict[tuple[str, str], str],
    decoded_cache: dict[str, DecodedArray],
) -> OrderSimulation:
    """Like :func:`simulate_order` but using a caller-provided edge set."""
    sources = dict(edges)
    ledger = initial_ledger(manifest)
    try:
        for event_id in order:
            event = manifest.event_by_id(event_id)
            if event.kind == "length_declaration":
                apply_length_declaration(ledger, event)
            elif event.kind == "increment":
                if event.id not in decoded_cache:
                    decoded_cache[event.id] = manifest.decode_increment(event)
                apply_increment(ledger, event, decoded_cache[event.id])
        return OrderSimulation(
            order=order,
            valid=True,
            invalid_reason=None,
            ledger=ledger,
            steps=list(ledger.steps),
            constraint_sources=sources,
        )
    except DisabledShelfWrite as exc:
        return OrderSimulation(
            order=order,
            valid=False,
            invalid_reason=str(exc),
            ledger=None,
            steps=list(ledger.steps),
            constraint_sources=sources,
        )


def order_label(manifest: Manifest, order: tuple[str, ...]) -> str:
    """Produce a compact Chinese label describing an order's key positions."""
    position = {event_id: index for index, event_id in enumerate(order)}
    increments = manifest.increment_events()
    length_events = manifest.length_events()

    if len(increments) == 1 and len(length_events) >= 2:
        increment = increments[0]
        length_ids = _ordered_length_ids(manifest, length_events)
        shrink = next(
            (event for event in length_events if event.id == length_ids[0]),
            length_events[0],
        )
        expand = next(
            (event for event in length_events if event.id == length_ids[-1]),
            length_events[-1],
        )
        inc_pos = position.get(increment.id)
        shrink_pos = position.get(shrink.id)
        expand_pos = position.get(expand.id)
        shrink_transition = f"{shrink.expected_before}→{shrink.new_length}"
        expand_transition = f"{expand.expected_before}→{expand.new_length}"
        if inc_pos is not None and shrink_pos is not None and inc_pos < shrink_pos:
            return (
                f"增量 {increment.id} 在缩短声明 {shrink.id}"
                f"（长度 {shrink_transition}）之前生效"
            )
        if inc_pos is not None and expand_pos is not None and inc_pos > expand_pos:
            return (
                f"增量 {increment.id} 在扩回声明 {expand.id}"
                f"（长度 {expand_transition}，不恢复）之后生效"
            )
        if (
            inc_pos is not None
            and shrink_pos is not None
            and expand_pos is not None
            and shrink_pos < inc_pos < expand_pos
        ):
            return f"增量 {increment.id} 落在缩短与扩回之间（落地时目标货架未启用）"

    pairs: list[str] = []
    for increment in increments:
        inc_pos = position.get(increment.id)
        if inc_pos is None:
            continue
        for length_event in length_events:
            length_pos = position.get(length_event.id)
            if length_pos is None:
                continue
            relation = "之前" if inc_pos < length_pos else "之后"
            pairs.append(f"{increment.id} 在 {length_event.id} {relation}")
    if pairs:
        return "；".join(pairs)
    return "顺序 " + " < ".join(order)


def _ordered_length_ids(manifest: Manifest, length_events: list[Event]) -> list[str]:
    """Order length declarations by their terminal's recorded local order."""
    by_terminal: dict[str, list[str]] = {}
    for terminal, order in manifest.terminal_local_order.items():
        by_terminal[terminal] = order
    for event in length_events:
        local = by_terminal.get(event.terminal)
        if local and all(
            other.id in local
            for other in length_events
            if other.terminal == event.terminal
        ):
            return [
                event_id
                for event_id in local
                if event_id in {e.id for e in length_events}
            ]
    return [event.id for event in length_events]


def canonical_order_rank(manifest: Manifest, order: tuple[str, ...]) -> tuple[int, str]:
    """Sort reference orders in narrative order: increment before shrink first.

    The two canonical worlds of the scenario are presented as
    "increment before the shrink declaration" (rank 0) and
    "increment after the expand declaration" (rank 2); an increment wedged
    between the two length declarations ranks 1.  Orders outside this shape
    fall back to lexicographic ordering.
    """
    position = {event_id: index for index, event_id in enumerate(order)}
    increments = manifest.increment_events()
    length_ids = _ordered_length_ids(manifest, manifest.length_events())
    if len(increments) == 1 and len(length_ids) >= 2:
        inc_pos = position.get(increments[0].id)
        first_len = position.get(length_ids[0])
        last_len = position.get(length_ids[-1])
        if inc_pos is not None and first_len is not None:
            if inc_pos < first_len:
                return (0, ",".join(order))
            if last_len is not None and inc_pos > last_len:
                return (2, ",".join(order))
            return (1, ",".join(order))
    return (3, ",".join(order))


def final_cell(simulation: OrderSimulation, index: int) -> CellState:
    if simulation.ledger is None:
        return ABSENT_STATE
    return simulation.ledger.cells.get(index, ABSENT_STATE)


def status_counts(simulations: list[OrderSimulation], index: int) -> dict[str, int]:
    counts: dict[str, int] = {}
    for simulation in simulations:
        state = final_cell(simulation, index)
        counts[state.status.value] = counts.get(state.status.value, 0) + 1
    return counts

# -*- coding: utf-8 -*-
"""
Multi-station Fisher-Jenks breaks with shared-item class consistency.

Each station (e.g. a torque bench) keeps its own break values, but an inspection
item measured on several stations must fall into the same class index on every
station it appears on. Class centers are pooled *across* stations using the
measured weights (all readings share the same unit), and the objective is the
overall weighted within-class sum of squares around those pooled centers:

    cost = sum_k [ sum(w * v**2 for rows in class k)
                   - (sum(w * v for rows in class k))**2
                     / sum(w for rows in class k) ]

Equal values on a station are merged into one distinct value (with their weights
summed) so they can never be split across classes, mirroring the ``<=`` inner
break convention used by ``JenksNaturalBreaks.predict``.

The search never builds the cartesian product of the per-station partitions:
per-station candidate states are enumerated independently (an additive cost
``sum_s C(n_s - 1, K - 1)`` in the number of distinct values ``n_s``) and a
branch-and-bound search with bit-mask arc-consistency propagation keeps only the
states that are still compatible with the shared-item labels. The number of
expanded nodes (``n_search_nodes_``) stays far below the multiplicative
``prod_s C(n_s - 1, K - 1)`` cross-product.
"""

import math
from dataclasses import dataclass, field
from itertools import combinations
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union


_COST_EPS = 1e-12


class InconsistentConstraintsError(ValueError):
    """Raised when no class assignment satisfies the shared-item / lock constraints."""

    def __init__(self, message: str, conflicts: Optional[List["ItemConflict"]] = None):
        super().__init__(message)
        self.conflicts = conflicts or []


@dataclass(frozen=True)
class LockCondition:
    """A locked inner-break condition on one station and the class it forces on an item."""

    station: int
    locked_breaks: Tuple[Any, ...]
    label: int


@dataclass(frozen=True)
class ItemConflict:
    """An item that cannot receive a single shared class across stations."""

    item: Any
    conditions: Tuple[LockCondition, ...]
    possible_labels: Dict[int, Tuple[int, ...]] = field(default_factory=dict)


@dataclass(frozen=True)
class LinkedBreaksResult:
    """Optimal linked breaks for a group of stations.

    Attributes
    ----------
    n_classes : int
        Number of classes (same on every station).
    inner_breaks_ : dict
        ``{station_index: (inner break values, ...)}`` — actual re-readable
        measured values (one fewer than ``n_classes`` per station).
    breaks_ : dict
        ``{station_index: [min_value, *inner_breaks, max_value]}``.
    means_ : tuple of float
        Pooled weighted mean of each class (weights merged across stations).
    weights_ : tuple of float
        Pooled weight of each class.
    cost_ : float
        Total weighted within-class sum of squares around the pooled means.
    station_costs_ : dict
        ``{station_index: local weighted within-class sum of squares}``
        (using that station's own class means; kept for reference).
    class_items_ : dict
        ``{class_index: [item ids, ...]}`` — union of the original item ids
        falling in each class, for cross-checking.
    labels_ : dict
        ``{station_index: {item_id: class_index}}``.
    n_search_nodes_ : int
        Number of branch-and-bound nodes actually expanded. Kept far below the
        raw cartesian product ``prod(len(per-station partitions))`` by pruning.
    n_candidate_states_ : dict
        ``{station_index: number of feasible per-station partitions}``.
    """

    n_classes: int
    inner_breaks_: Dict[int, Tuple[Any, ...]]
    breaks_: Dict[int, List[Any]]
    means_: Tuple[float, ...]
    weights_: Tuple[float, ...]
    cost_: float
    station_costs_: Dict[int, float]
    class_items_: Dict[int, List[Any]]
    labels_: Dict[int, Dict[Any, int]]
    n_search_nodes_: int
    n_candidate_states_: Dict[int, int]


@dataclass(frozen=True)
class _State:
    """A feasible partition of one station's distinct values."""

    boundaries: Tuple[int, ...]          # distinct-value index of each class upper bound
    labels: Tuple[int, ...]               # class index of each distinct value
    inner_breaks: Tuple[Any, ...]         # re-readable break values
    aggregates: Tuple[Tuple[float, float, float], ...]  # (weight, sum, sum_squares) per class
    local_cost: float                     # local weighted within-class sum of squares


@dataclass
class _StationModel:
    index: int
    values: List[Any]
    weights: List[float]
    item_values: Dict[Any, set]           # item -> set of distinct-value indices
    value_items: List[set]                # distinct-value index -> items measured there
    prefix_w: List[float]
    prefix_s: List[float]
    prefix_q: List[float]
    states: List[_State]


def _parse_rows(rows: Sequence[Sequence[Any]], station_index: int) -> List[Tuple[Any, Any, float]]:
    parsed = []
    for pos, row in enumerate(rows):
        if len(row) == 2:
            item, value = row
            weight = 1
        elif len(row) == 3:
            item, value, weight = row
        else:
            raise ValueError(
                f"Station {station_index}, row {pos}: expected (item_id, value) "
                f"or (item_id, value, weight), got {row!r}"
            )
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise TypeError(
                f"Station {station_index}, row {pos}: value must be a real number, got {value!r}"
            )
        if not math.isfinite(value):
            raise ValueError(f"Station {station_index}, row {pos}: values must be finite, got {value!r}")
        if isinstance(weight, bool) or not isinstance(weight, (int, float)) or weight <= 0:
            raise ValueError(
                f"Station {station_index}, row {pos}: weight must be a positive number, got {weight!r}"
            )
        try:
            hash(item)
        except TypeError as exc:
            raise TypeError(
                f"Station {station_index}, row {pos}: item id must be hashable, got {item!r}"
            ) from exc
        parsed.append((item, value, float(weight)))
    if not parsed:
        raise ValueError(f"Station {station_index}: no measurements provided")
    return parsed


def _build_model(rows: Sequence[Sequence[Any]], n_classes: int, station_index: int) -> _StationModel:
    parsed = _parse_rows(rows, station_index)
    order = sorted(range(len(parsed)), key=lambda i: parsed[i][1])

    values: List[Any] = []
    weights: List[float] = []
    value_items: List[set] = []
    for row_index in order:
        item, value, weight = parsed[row_index]
        if values and values[-1] == value:
            # Equal measured values stay together (and their weights merge).
            weights[-1] += weight
            value_items[-1].add(item)
        else:
            values.append(value)
            weights.append(weight)
            value_items.append({item})

    n_values = len(values)
    if n_classes > n_values:
        raise ValueError(
            f"Station {station_index}: n_classes={n_classes} but only {n_values} "
            f"distinct measured values are available"
        )

    item_values: Dict[Any, set] = {}
    for value_index, items in enumerate(value_items):
        for item in items:
            item_values.setdefault(item, set()).add(value_index)

    prefix_w = [0.0]
    prefix_s = [0.0]
    prefix_q = [0.0]
    for value, weight in zip(values, weights):
        prefix_w.append(prefix_w[-1] + weight)
        prefix_s.append(prefix_s[-1] + weight * value)
        prefix_q.append(prefix_q[-1] + weight * value * value)

    # Items measured at several distinct values on one station must keep one label.
    multi_value_items = [
        (item, indices) for item, indices in item_values.items() if len(indices) > 1
    ]

    states: List[_State] = []
    if n_classes == 1:
        boundary_sets = [()]
    else:
        boundary_sets = combinations(range(n_values - 1), n_classes - 1)

    for boundaries in boundary_sets:
        starts = [0] + [boundary + 1 for boundary in boundaries] + [n_values]
        labels = tuple(
            class_index
            for class_index in range(n_classes)
            for _ in range(starts[class_index + 1] - starts[class_index])
        )

        if any(len({labels[vi] for vi in indices}) > 1 for item, indices in multi_value_items):
            continue

        aggregates = []
        local_cost = 0.0
        for class_index in range(n_classes):
            left, right = starts[class_index], starts[class_index + 1]
            class_w = prefix_w[right] - prefix_w[left]
            class_s = prefix_s[right] - prefix_s[left]
            class_q = prefix_q[right] - prefix_q[left]
            aggregates.append((class_w, class_s, class_q))
            local_cost += class_q - class_s * class_s / class_w

        states.append(
            _State(
                boundaries=tuple(boundaries),
                labels=labels,
                inner_breaks=tuple(values[boundary] for boundary in boundaries),
                aggregates=tuple(aggregates),
                local_cost=local_cost,
            )
        )

    if not states:
        raise InconsistentConstraintsError(
            f"Station {station_index}: no feasible partition (an item spans values "
            f"that cannot share one class with n_classes={n_classes})"
        )

    return _StationModel(
        index=station_index,
        values=values,
        weights=weights,
        item_values=item_values,
        value_items=value_items,
        prefix_w=prefix_w,
        prefix_s=prefix_s,
        prefix_q=prefix_q,
        states=states,
    )


def _normalize_locks(
    locked_breaks: Optional[Dict[int, Union[Any, Sequence[Any]]]],
    models: Sequence[_StationModel],
    n_classes: int,
) -> Dict[int, Tuple[Any, ...]]:
    if not locked_breaks:
        return {}
    normalized: Dict[int, Tuple[Any, ...]] = {}
    for station, breaks in locked_breaks.items():
        if not isinstance(station, int) or not 0 <= station < len(models):
            raise KeyError(f"Locked break refers to unknown station {station!r}")
        if isinstance(breaks, (list, tuple)):
            break_tuple = tuple(breaks)
        else:
            break_tuple = (breaks,)
        if n_classes == 1 and break_tuple:
            raise ValueError("No inner break can be locked when n_classes=1")
        if len(break_tuple) != n_classes - 1:
            raise ValueError(
                f"Station {station}: expected {n_classes - 1} locked inner break(s), "
                f"got {len(break_tuple)}"
            )
        if len(set(break_tuple)) != len(break_tuple):
            raise ValueError(f"Station {station}: locked inner breaks must be distinct")
        available = set(models[station].values[:-1])
        for break_value in break_tuple:
            if break_value not in available:
                raise ValueError(
                    f"Station {station}: locked inner break {break_value!r} is not an "
                    f"actual measured value (re-readable breaks only)"
                )
        normalized[station] = tuple(sorted(break_tuple))
    return normalized


def _apply_locks(
    models: Sequence[_StationModel], locks: Dict[int, Tuple[Any, ...]]
) -> List[int]:
    """Return one bitmask of feasible state ids per station."""
    feasible: List[int] = []
    for model in models:
        if model.index in locks:
            wanted = locks[model.index]
            mask = 0
            for state_id, state in enumerate(model.states):
                if state.inner_breaks == wanted:
                    mask |= 1 << state_id
            if not mask:
                raise InconsistentConstraintsError(
                    f"Station {model.index}: locked inner breaks {wanted} leave no feasible "
                    f"partition (shared-item constraints cannot be satisfied)"
                )
        else:
            mask = (1 << len(model.states)) - 1
        feasible.append(mask)
    return feasible


def _build_sharing(
    models: Sequence[_StationModel],
) -> Dict[int, Dict[int, List[Tuple[Any, Tuple[int, ...], Tuple[int, ...]]]]]:
    """station -> neighbor station -> list of (item, local value indices, neighbor value indices)."""
    occurrences: Dict[Any, List[Tuple[int, Tuple[int, ...]]]] = {}
    for model in models:
        for item, indices in model.item_values.items():
            occurrences.setdefault(item, []).append((model.index, tuple(sorted(indices))))

    sharing: Dict[int, Dict[int, list]] = {model.index: {} for model in models}
    for item, places in occurrences.items():
        if len(places) < 2:
            continue
        for position, (station_a, indices_a) in enumerate(places):
            for station_b, indices_b in places[position + 1:]:
                sharing[station_a].setdefault(station_b, []).append((item, indices_a, indices_b))
                sharing[station_b].setdefault(station_a, []).append((item, indices_b, indices_a))
    return sharing


def _build_compatibility(
    models: Sequence[_StationModel],
    sharing: Dict[int, Dict[int, list]],
    n_classes: int,
) -> Dict[int, Dict[int, List[int]]]:
    """compat[a][b][state_id_on_a] = bitmask of state ids on b with matching shared labels."""
    # Per station and shared item: which state ids assign that item to each class.
    item_label_masks: Dict[int, Dict[Any, Tuple[int, ...]]] = {}
    for model in models:
        shared_items = set()
        for neighbor_items in sharing[model.index].values():
            for item, _local, _neighbor in neighbor_items:
                shared_items.add(item)
        masks: Dict[Any, List[int]] = {item: [0] * n_classes for item in shared_items}
        for state_id, state in enumerate(model.states):
            for item in shared_items:
                value_index = next(iter(model.item_values[item]))
                masks[item][state.labels[value_index]] |= 1 << state_id
        item_label_masks[model.index] = {item: tuple(bits) for item, bits in masks.items()}

    compat: Dict[int, Dict[int, List[int]]] = {model.index: {} for model in models}
    for station, neighbors in sharing.items():
        for neighbor, shared in neighbors.items():
            neighbor_masks = item_label_masks[neighbor]
            pair_masks: List[int] = []
            for state in models[station].states:
                mask = -1  # all bits set; intersected down per shared item
                for item, local_indices, _neighbor_indices in shared:
                    label = state.labels[local_indices[0]]
                    mask &= neighbor_masks[item][label]
                pair_masks.append(mask)
            compat[station][neighbor] = pair_masks
    return compat


def _search(
    models: Sequence[_StationModel],
    feasible: List[int],
    compat: Dict[int, Dict[int, List[int]]],
    n_classes: int,
    stats: Optional[Dict[str, int]] = None,
) -> Dict[int, _State]:
    n_stations = len(models)
    # State ids ordered by local cost, for cheap minimum over a feasible mask.
    cost_order = [
        sorted(range(len(model.states)), key=lambda i: model.states[i].local_cost)
        for model in models
    ]

    masks = list(feasible)

    def union_allowed(source: int, target: int) -> int:
        """Target-state ids compatible with at least one remaining source state."""
        pair_masks = compat[source][target]
        source_mask = masks[source]
        allowed = 0
        while source_mask:
            low_bit = source_mask & -source_mask
            state_id = low_bit.bit_length() - 1
            source_mask ^= low_bit
            allowed |= pair_masks[state_id]
        return allowed

    def propagate(queue: List[Tuple[int, int]], assigned: Dict[int, int],
                  snapshot: Dict[int, int]) -> bool:
        """Narrow masks to an arc-consistency fixed point (in place).

        ``snapshot`` records the first pre-change mask of every narrowed station,
        so a single restore per station always returns to the entry domain.
        """
        queued = set(queue)
        while queue:
            source, target = queue.pop()
            queued.discard((source, target))
            if target in assigned:
                if not (union_allowed(source, target) & (1 << assigned[target])):
                    return False
                continue
            allowed = union_allowed(source, target)
            narrowed = masks[target] & allowed
            if not narrowed:
                return False
            if narrowed != masks[target]:
                snapshot.setdefault(target, masks[target])
                masks[target] = narrowed
                for neighbor in compat[target]:
                    arc = (target, neighbor)
                    if arc not in queued:
                        queue.append(arc)
                        queued.add(arc)
        return True

    def greedy_incumbent() -> Optional[Dict[int, int]]:
        """Cheap feasible assignment used as an initial branch-and-bound upper bound."""
        saved_masks = list(masks)
        assignment: Dict[int, int] = {}
        pending = set(range(n_stations))
        try:
            while pending:
                station = min(pending, key=lambda s: (masks[s].bit_count(), s))
                chosen_id = None
                for state_id in cost_order[station]:
                    if not (masks[station] & (1 << state_id)):
                        continue
                    snapshot: Dict[int, int] = {}
                    masks[station] = 1 << state_id
                    queue = [(station, neighbor) for neighbor in compat[station]]
                    if propagate(queue, {**assignment, station: state_id}, snapshot):
                        chosen_id = state_id
                        break
                    for neighbor, previous_mask in snapshot.items():
                        masks[neighbor] = previous_mask
                    masks[station] = saved_masks[station]
                if chosen_id is None:
                    return None
                assignment[station] = chosen_id
                pending.discard(station)
            return dict(assignment)
        finally:
            for station, old_mask in enumerate(saved_masks):
                masks[station] = old_mask

    incumbent_ids = greedy_incumbent()
    best_cost = math.inf
    best_assignment: Optional[Dict[int, int]] = None
    if incumbent_ids is not None:
        cost = 0.0
        for class_index in range(n_classes):
            class_w = class_s = class_q = 0.0
            for station, state_id in incumbent_ids.items():
                w, s, q = models[station].states[state_id].aggregates[class_index]
                class_w += w
                class_s += s
                class_q += q
            cost += class_q - class_s * class_s / class_w
        best_cost = cost
        best_assignment = dict(incumbent_ids)

    chosen: Dict[int, int] = {}
    pooled_w = [0.0] * n_classes
    pooled_s = [0.0] * n_classes
    pooled_q = [0.0] * n_classes

    def min_local_cost(station: int) -> float:
        mask = masks[station]
        for state_id in cost_order[station]:
            if mask & (1 << state_id):
                return models[station].states[state_id].local_cost
        return math.inf

    def lower_bound() -> float:
        bound = sum(
            pooled_q[k] - pooled_s[k] * pooled_s[k] / pooled_w[k]
            for k in range(n_classes) if pooled_w[k] > 0
        )
        for station in range(n_stations):
            if station not in chosen:
                bound += min_local_cost(station)
        return bound

    def final_cost() -> float:
        return sum(
            pooled_q[k] - pooled_s[k] ** 2 / pooled_w[k] for k in range(n_classes)
        )

    def depth_first() -> None:
        nonlocal best_cost, best_assignment

        if stats is not None:
            stats["nodes"] = stats.get("nodes", 0) + 1

        if len(chosen) == n_stations:
            cost = final_cost()
            if cost < best_cost - _COST_EPS or (
                abs(cost - best_cost) <= _COST_EPS
                and (best_assignment is None
                     or tuple(models[s].states[chosen[s]].boundaries for s in range(n_stations))
                     < tuple(models[s].states[best_assignment[s]].boundaries
                             for s in range(n_stations)))
            ):
                best_cost = cost
                best_assignment = dict(chosen)
            return

        if lower_bound() >= best_cost - _COST_EPS:
            return

        station = min(
            (s for s in range(n_stations) if s not in chosen),
            key=lambda s: (masks[s].bit_count(), s),
        )
        station_entry_mask = masks[station]

        state_mask = station_entry_mask
        while state_mask:
            low_bit = state_mask & -state_mask
            state_id = low_bit.bit_length() - 1
            state_mask ^= low_bit

            snapshot: Dict[int, int] = {}
            masks[station] = 1 << state_id
            queue = [(station, neighbor) for neighbor in compat[station]]
            if not propagate(queue, {**chosen, station: state_id}, snapshot):
                masks[station] = station_entry_mask
                for neighbor, previous_mask in snapshot.items():
                    masks[neighbor] = previous_mask
                continue

            chosen[station] = state_id
            for class_index, (w, s, q) in enumerate(
                models[station].states[state_id].aggregates
            ):
                pooled_w[class_index] += w
                pooled_s[class_index] += s
                pooled_q[class_index] += q
            depth_first()
            for class_index, (w, s, q) in enumerate(
                models[station].states[state_id].aggregates
            ):
                pooled_w[class_index] -= w
                pooled_s[class_index] -= s
                pooled_q[class_index] -= q
            del chosen[station]

            masks[station] = station_entry_mask
            for neighbor, previous_mask in snapshot.items():
                masks[neighbor] = previous_mask

    depth_first()

    if best_assignment is None:
        raise InconsistentConstraintsError("No linked breaks satisfy the shared-item constraints")
    return {
        station: models[station].states[state_id]
        for station, state_id in best_assignment.items()
    }


def _lock_conflicts(
    models: Sequence[_StationModel],
    feasible: List[int],
    locks: Dict[int, Tuple[Any, ...]],
) -> List[ItemConflict]:
    conflicts: List[ItemConflict] = []
    forced_label: Dict[int, Dict[Any, int]] = {}
    for station, wanted in locks.items():
        state = next(
            (candidate for candidate in models[station].states
             if candidate.inner_breaks == wanted),
            None,
        )
        if state is None:
            continue
        forced_label[station] = {
            item: state.labels[next(iter(indices))]
            for item, indices in models[station].item_values.items()
        }

    shared_items: Dict[Any, Dict[int, int]] = {}
    for station, labels in forced_label.items():
        for item, label in labels.items():
            shared_items.setdefault(item, {})[station] = label
    for item, per_station in shared_items.items():
        if len(set(per_station.values())) > 1:
            conditions = tuple(
                LockCondition(
                    station=station,
                    locked_breaks=locks[station],
                    label=label,
                )
                for station, label in sorted(per_station.items())
            )
            conflicts.append(ItemConflict(item=item, conditions=conditions))

    if conflicts:
        return conflicts

    # General infeasibility: report shared items with no common reachable label.
    item_places: Dict[Any, Dict[int, Tuple[int, ...]]] = {}
    for model in models:
        for item, indices in model.item_values.items():
            item_places.setdefault(item, {})[model.index] = tuple(sorted(indices))
    for item, places in item_places.items():
        if len(places) < 2:
            continue
        possible: Dict[int, set] = {}
        for station, indices in places.items():
            mask = feasible[station]
            reachable = set()
            state_id = 0
            while mask:
                if mask & 1:
                    reachable.add(models[station].states[state_id].labels[indices[0]])
                mask >>= 1
                state_id += 1
            possible[station] = reachable
        common = set.intersection(*possible.values()) if possible else set()
        if not common:
            conflicts.append(
                ItemConflict(
                    item=item,
                    conditions=(),
                    possible_labels={
                        station: tuple(sorted(labels)) for station, labels in possible.items()
                    },
                )
            )
    return conflicts


def _build_result(
    models: Sequence[_StationModel],
    assignment: Dict[int, _State],
    n_classes: int,
    stats: Dict[str, int],
) -> LinkedBreaksResult:
    inner_breaks: Dict[int, Tuple[Any, ...]] = {}
    breaks: Dict[int, List[Any]] = {}
    labels: Dict[int, Dict[Any, int]] = {}
    station_costs: Dict[int, float] = {}
    pooled_w = [0.0] * n_classes
    pooled_s = [0.0] * n_classes
    pooled_q = [0.0] * n_classes

    for model in models:
        state = assignment[model.index]
        inner_breaks[model.index] = state.inner_breaks
        breaks[model.index] = [model.values[0], *state.inner_breaks, model.values[-1]]
        station_costs[model.index] = state.local_cost
        labels[model.index] = {
            item: state.labels[next(iter(indices))]
            for item, indices in model.item_values.items()
        }
        for class_index, (w, s, q) in enumerate(state.aggregates):
            pooled_w[class_index] += w
            pooled_s[class_index] += s
            pooled_q[class_index] += q

    means = tuple(pooled_s[k] / pooled_w[k] for k in range(n_classes))
    cost = sum(pooled_q[k] - pooled_s[k] ** 2 / pooled_w[k] for k in range(n_classes))

    class_items: Dict[int, list] = {class_index: [] for class_index in range(n_classes)}
    seen = set()
    for model in models:
        state = assignment[model.index]
        for value_index, items in enumerate(model.value_items):
            class_index = state.labels[value_index]
            for item in sorted(items, key=str):
                key = (class_index, item)
                if key not in seen:
                    seen.add(key)
                    class_items[class_index].append(item)

    return LinkedBreaksResult(
        n_classes=n_classes,
        inner_breaks_=inner_breaks,
        breaks_=breaks,
        means_=means,
        weights_=tuple(pooled_w),
        cost_=cost,
        station_costs_=station_costs,
        class_items_=class_items,
        labels_=labels,
        n_search_nodes_=stats.get("nodes", 0),
        n_candidate_states_={model.index: len(model.states) for model in models},
    )


def linked_jenks_breaks(
    stations: Sequence[Sequence[Sequence[Any]]],
    n_classes: int,
    locked_breaks: Optional[Dict[int, Union[Any, Sequence[Any]]]] = None,
) -> LinkedBreaksResult:
    """Compute linked Fisher-Jenks breaks for several measuring stations.

    Parameters
    ----------
    stations : sequence of stations
        Each station is a sequence of rows ``(item_id, value)`` or
        ``(item_id, value, weight)``. The same ``item_id`` on several stations
        must be assigned the same class index everywhere it is measured.
    n_classes : int
        Number of classes, identical for every station.
    locked_breaks : dict, optional
        ``{station_index: inner_break_value}`` for two classes or
        ``{station_index: (inner_break_value, ...)}`` in general. Locked values
        must be actual measured values of that station.

    Returns
    -------
    LinkedBreaksResult
        Per-station re-readable breaks, pooled class means/weights, total pooled
        weighted within-class sum of squares and the original item ids per class.

    Raises
    ------
    InconsistentConstraintsError
        When the shared-item constraints (including conflicting locks) cannot be
        satisfied; the ``conflicts`` attribute details each clashing item and the
        lock conditions forcing its different classes.
    """
    if isinstance(n_classes, float) and int(n_classes) == n_classes:
        n_classes = int(n_classes)
    if not isinstance(n_classes, int):
        raise TypeError("n_classes must be a positive integer")
    if n_classes < 1:
        raise ValueError("n_classes must be greater than or equal to 1")
    if not stations:
        raise ValueError("At least one station is required")

    models = [_build_model(rows, n_classes, station) for station, rows in enumerate(stations)]
    locks = _normalize_locks(locked_breaks, models, n_classes)
    feasible = _apply_locks(models, locks)
    sharing = _build_sharing(models)
    compat = _build_compatibility(models, sharing, n_classes)
    stats: Dict[str, int] = {"nodes": 0}

    try:
        assignment = _search(models, feasible, compat, n_classes, stats)
    except InconsistentConstraintsError as exc:
        conflicts = _lock_conflicts(models, feasible, locks)
        if conflicts:
            messages = []
            for conflict in conflicts:
                if conflict.conditions:
                    detail = ", ".join(
                        f"station {condition.station} lock {condition.locked_breaks} "
                        f"forces class {condition.label}"
                        for condition in conflict.conditions
                    )
                else:
                    detail = ", ".join(
                        f"station {station} reachable classes {labels}"
                        for station, labels in conflict.possible_labels.items()
                    )
                messages.append(f"item {conflict.item!r}: {detail}")
            raise InconsistentConstraintsError(
                "Constraints disagree on shared items -> " + "; ".join(messages),
                conflicts,
            ) from exc
        raise

    return _build_result(models, assignment, n_classes, stats)

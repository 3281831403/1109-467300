"""
Constraint-aware reordering for :class:`OrderedSet`.

The old set is the record of positions and must not be disturbed.  A new list is
produced from precedence rules ("``a`` must come before ``b``").  Among all
valid orders, the one with the fewest inversions of the *old* items is chosen.
Ties are broken by comparing the old positions of the resulting sequence, one
position at a time, and taking the earlier result.

Items that appear only in the new rules ("new codes") have no old position.
They take part in the rules and are present in the result, but never contribute
to the inversion count.  When several new codes can be placed equally, they
follow the order in which they were first registered in the rules.
"""
from collections import deque
from functools import lru_cache
from typing import (
    Any,
    Dict,
    Iterable,
    List,
    Mapping,
    Optional,
    Sequence,
    Set,
    Tuple,
)

from . import OrderedSet

# The exact solver's state space is exponential in the number of old items.
# Up to MAX_EXACT_ITEMS every old item enters the dynamic program.  Beyond
# that, the constrained core is solved exactly (up to
# MAX_EXACT_CONSTRAINED_ITEMS) and unconstrained items are inserted; larger
# still falls back to a deterministic old-order-biased topological order.
MAX_EXACT_ITEMS = 20
MAX_EXACT_CONSTRAINED_ITEMS = 18
MAX_EXACT_STATES = 1 << 16

# A normalized precedence rule: ``before`` must precede ``after``.
Rule = Tuple[Any, Any]


class PrecedenceCycleError(ValueError):
    """
    Raised when the precedence rules contradict each other.

    The exception carries a concrete, checkable cycle:

    ``cycle``
        Items along the cycle; the first item is repeated at the end.
    ``rules``
        The ``(before, after)`` rules that make up the cycle.
    ``rule_indices``
        Positions of those rules in the normalized rule list.

    No partial table is produced when this is raised.
    """

    def __init__(
        self,
        cycle: Sequence[Any],
        rules: Sequence[Rule] = (),
        rule_indices: Sequence[int] = (),
    ):
        self.cycle = list(cycle)
        self.rules = [tuple(rule) for rule in rules]
        self.rule_indices = list(rule_indices)
        message = "conflicting precedence rules form a cycle: " + " -> ".join(
            repr(item) for item in self.cycle
        )
        if self.rules:
            message += " (" + ", ".join(
                "%r before %r" % rule for rule in self.rules
            ) + ")"
        super().__init__(message)


class ReorderReport:
    """
    Result of :func:`explain_reorder`.

    Attributes
    ----------
    order
        The new :class:`OrderedSet`.
    old_order
        The old order as a list, unchanged.
    rules
        Normalized ``(before, after)`` rules that were used.
    new_items
        Items that appeared only in the rules and had no old position.
    inverted_pairs
        Inversions of old codes as ``(left, right)`` in result order.
        ``left`` appears before ``right`` but had a later old position.
    inversion_count
        ``len(inverted_pairs)``, the number the solver minimizes.
    causes
        For each inverted pair that is forced by the rules, the shortest chain
        of rules connecting the two codes.
    cause_paths
        The item paths corresponding to ``causes``.
    """

    def __init__(
        self,
        order: OrderedSet,
        old_order: Sequence[Any],
        rules: Sequence[Rule],
        new_items: Sequence[Any],
        inverted_pairs: Sequence[Tuple[Any, Any]],
        causes: Mapping[Tuple[Any, Any], Sequence[Rule]],
        cause_paths: Mapping[Tuple[Any, Any], Sequence[Any]],
    ):
        self.order = order
        self.old_order = list(old_order)
        self.rules = list(rules)
        self.new_items = list(new_items)
        self.inverted_pairs = list(inverted_pairs)
        self.inversion_count = len(self.inverted_pairs)
        self.causes = dict(causes)
        self.cause_paths = dict(cause_paths)

    def __repr__(self) -> str:
        return "ReorderReport(order=%r, inversion_count=%d)" % (
            self.order,
            self.inversion_count,
        )


# Compatibility aliases for the same error.
CycleError = PrecedenceCycleError
RuleCycleError = PrecedenceCycleError
ConflictingRulesError = PrecedenceCycleError


def _is_token(value: Any) -> bool:
    """A single item: a string, scalar, tuple, or any non-iterable value."""
    return isinstance(value, (str, bytes, tuple)) or not isinstance(value, Iterable)


def _is_token_collection(value: Any) -> bool:
    """A flat non-empty collection of single items, such as ``["A", "B"]``."""
    if isinstance(value, (str, bytes, tuple, Mapping)) or _is_token(value):
        return False
    try:
        members = list(value)
    except TypeError:
        return False
    return bool(members) and all(_is_token(member) for member in members)


def _is_endpoint(value: Any) -> bool:
    """Something that can sit on one side of a rule."""
    return _is_token(value) or _is_token_collection(value)


def _is_single_rule(value: Any) -> bool:
    """A two-element list/tuple whose sides are endpoints, e.g. ``("E", "A")``."""
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        return False
    return _is_endpoint(value[0]) and _is_endpoint(value[1])


def _is_rule_list(value: Sequence[Any]) -> bool:
    """A collection where every member is itself a single rule."""
    return bool(value) and all(_is_single_rule(member) for member in value)


def _endpoint_items(value: Any) -> List[Any]:
    if _is_token(value):
        return [value]
    return list(value)


def _expand_rule(before: Any, after: Any) -> List[Rule]:
    befores = _endpoint_items(before)
    afters = _endpoint_items(after)
    return [(left, right) for left in befores for right in afters]


def _normalize_group(group: Any) -> List[Rule]:
    """Turn one rule group into a flat list of ``(before, after)`` pairs."""
    if group is None:
        return []
    if isinstance(group, Mapping):
        rules: List[Rule] = []
        for before, after in group.items():
            rules.extend(_expand_rule(before, after))
        return rules
    if isinstance(group, (str, bytes)):
        raise TypeError(
            "a precedence rule group must be a mapping, a pair, or an iterable "
            "of pairs; got %r" % (group,)
        )
    if isinstance(group, tuple) and len(group) != 2:
        raise TypeError("expected a precedence pair, got %r" % (group,))
    if _is_token(group) and not (
        isinstance(group, tuple)
        and len(group) == 2
        and all(_is_endpoint(side) for side in group)
    ):
        raise TypeError(
            "a precedence rule group must be a mapping, a pair, or an iterable "
            "of pairs; got %r" % (group,)
        )
    members = list(group)
    if not members:
        return []
    if (
        len(members) == 2
        and all(_is_endpoint(member) for member in members)
        and any(_is_token_collection(member) for member in members)
    ):
        # Cross product: (["E", "F"], ["A", "B"]) means E and F both precede
        # both A and B.
        return _expand_rule(members[0], members[1])
    if _is_rule_list(members):
        rules = []
        for before, after in members:
            rules.extend(_expand_rule(before, after))
        return rules
    if len(members) == 2 and all(_is_endpoint(member) for member in members):
        return _expand_rule(members[0], members[1])
    rules = []
    for member in members:
        if isinstance(member, Mapping):
            rules.extend(_normalize_group(member))
        elif _is_single_rule(member):
            rules.extend(_expand_rule(member[0], member[1]))
        elif isinstance(member, (str, bytes)) or _is_token(member):
            raise TypeError("expected a precedence pair, got %r" % (member,))
        else:
            rules.extend(_normalize_group(member))
    return rules


def _normalize_rules(rule_groups: Iterable[Any]) -> List[Rule]:
    rules: List[Rule] = []
    for group in rule_groups:
        rules.extend(_normalize_group(group))
    return rules


def _registration_order(old_items: Sequence[Any], rules: Sequence[Rule]) -> List[Any]:
    """Old items, followed by new items in first-registration order."""
    seen = set(old_items)
    nodes = list(old_items)
    for before, after in rules:
        for item in (before, after):
            if item not in seen:
                seen.add(item)
                nodes.append(item)
    return nodes


def _adjacency(
    nodes: Sequence[Any], rules: Sequence[Rule]
) -> Dict[Any, List[Tuple[Any, int]]]:
    adjacency: Dict[Any, List[Tuple[Any, int]]] = {node: [] for node in nodes}
    for rule_index, (before, after) in enumerate(rules):
        adjacency.setdefault(before, []).append((after, rule_index))
        adjacency.setdefault(after, [])
    return adjacency


def _find_cycle(
    nodes: Sequence[Any], adjacency: Mapping[Any, Sequence[Tuple[Any, int]]]
) -> Optional[Tuple[List[Any], List[int]]]:
    """Return one concrete cycle as ``(nodes, rule_indices)``, if one exists."""
    color: Dict[Any, int] = {}
    for start in nodes:
        if color.get(start, 0):
            continue
        path_nodes = [start]
        path_edges: List[int] = []
        positions = {start: 0}
        color[start] = 1
        cursor: Dict[Any, int] = {start: 0}
        while path_nodes:
            node = path_nodes[-1]
            outgoing = adjacency.get(node, ())
            index = cursor.get(node, 0)
            if index < len(outgoing):
                cursor[node] = index + 1
                target, rule_index = outgoing[index]
                state = color.get(target, 0)
                if state == 0:
                    color[target] = 1
                    positions[target] = len(path_nodes)
                    path_nodes.append(target)
                    path_edges.append(rule_index)
                    cursor[target] = 0
                elif state == 1:
                    start_index = positions[target]
                    return (
                        path_nodes[start_index:] + [target],
                        path_edges[start_index:] + [rule_index],
                    )
            else:
                color[node] = 2
                path_nodes.pop()
                positions.pop(node, None)
                if path_edges:
                    path_edges.pop()
    return None


def _old_predecessors(
    old_items: Sequence[Any],
    adjacency: Mapping[Any, Sequence[Tuple[Any, int]]],
) -> Dict[Any, Set[Any]]:
    """
    For every old item, the old items that must precede it, including
    predecessors reached indirectly through new codes.
    """
    old_set = set(old_items)
    predecessors: Dict[Any, Set[Any]] = {item: set() for item in old_items}
    for source in old_items:
        stack = [source]
        seen = {source}
        while stack:
            node = stack.pop()
            for target, _rule_index in adjacency.get(node, ()):
                if target in seen:
                    continue
                seen.add(target)
                stack.append(target)
                if target in old_set:
                    predecessors[target].add(source)
    return predecessors


def _popcount(value: int) -> int:
    return bin(value).count("1")


def _exact_order(
    items: Sequence[Any],
    positions: Mapping[Any, int],
    predecessors: Mapping[Any, Set[Any]],
) -> List[Any]:
    """
    Exact minimum-inversion linear extension.

    ``items`` must be the constrained core; items not mentioned by any
    transitive old-item constraint are projected out beforehand.

    The dynamic-programming state is the set of already placed items.  Placing
    an item costs the number of already placed items that had a later old
    position, which is exactly the number of new inversions it creates.  A
    second greedy pass selects, at each step, the earliest old position that
    can still reach the optimum.  That implements the lexicographic tie-break.
    """
    items = list(items)
    count = len(items)
    if count == 0:
        return []
    bit = {item: 1 << index for index, item in enumerate(items)}
    full = (1 << count) - 1
    predecessor_masks: List[int] = []
    higher_masks: List[int] = []
    for item in items:
        mask = 0
        for other in predecessors[item]:
            mask |= bit[other]
        predecessor_masks.append(mask)
        higher = 0
        for other in items:
            if positions[other] > positions[item]:
                higher |= bit[other]
        higher_masks.append(higher)

    by_position = sorted(range(count), key=lambda index: positions[items[index]])

    @lru_cache(maxsize=MAX_EXACT_STATES)
    def remaining_cost(mask: int) -> int:
        if mask == full:
            return 0
        best = None
        for index in range(count):
            item_bit = 1 << index
            if mask & item_bit or predecessor_masks[index] & ~mask:
                continue
            cost = _popcount(mask & higher_masks[index])
            total = cost + remaining_cost(mask | item_bit)
            if best is None or total < best:
                best = total
        return 0 if best is None else best

    try:
        result: List[Any] = []
        mask = 0
        while mask != full:
            target_cost = remaining_cost(mask)
            chosen = None
            for index in by_position:
                item_bit = 1 << index
                if mask & item_bit or predecessor_masks[index] & ~mask:
                    continue
                cost = _popcount(mask & higher_masks[index])
                if cost + remaining_cost(mask | item_bit) == target_cost:
                    chosen = index
                    break
            if chosen is None:
                raise PrecedenceCycleError(list(items))
            result.append(items[chosen])
            mask |= 1 << chosen
    finally:
        # The cache is per call; do not retain the state table afterwards.
        remaining_cost.cache_clear()
    return result


def _constrained_core(
    old_items: Sequence[Any], predecessors: Mapping[Any, Set[Any]]
) -> Tuple[List[Any], List[Any]]:
    """Split old items into constrained items and free items."""
    constrained: Set[Any] = set()
    for item in old_items:
        if predecessors[item]:
            constrained.add(item)
            constrained.update(predecessors[item])
    core = [item for item in old_items if item in constrained]
    free = [item for item in old_items if item not in constrained]
    return core, free


def _insert_free_items(
    sequence: List[Any],
    free_items: Sequence[Any],
    positions: Mapping[Any, int],
) -> List[Any]:
    """
    Insert unconstrained items in old order at their earliest cheapest gap.

    Free items have no precedence constraints.  Keeping them in old order costs
    no inversions among themselves, and there is always an optimum of that
    shape.  Each is placed in the earliest gap that adds the minimum number of
    inversions against the already placed items, which is also the
    lexicographically earliest valid placement.
    """
    result = list(sequence)
    minimum_gap = 0
    for item in sorted(free_items, key=lambda candidate: positions[candidate]):
        position = positions[item]
        best_cost = None
        best_gap = minimum_gap
        for gap in range(minimum_gap, len(result) + 1):
            cost = sum(
                positions[other] > position for other in result[:gap]
            ) + sum(positions[other] < position for other in result[gap:])
            if best_cost is None or cost < best_cost:
                best_cost = cost
                best_gap = gap
        result.insert(best_gap, item)
        minimum_gap = best_gap + 1
    return result


def _down_set_count(
    items: Sequence[Any],
    predecessors: Mapping[Any, Set[Any]],
    cap: int = MAX_EXACT_STATES,
) -> int:
    """
    Count down-sets (or stop once above ``cap``), bounding the DP state space.

    Independent items multiply the count, so this correctly reports that a
    large antichain is too expensive even though it has few rules.
    """
    items = list(items)
    index = {item: position for position, item in enumerate(items)}
    masks = [0] * len(items)
    for position, item in enumerate(items):
        for predecessor in predecessors[item]:
            if predecessor in index:
                masks[position] |= 1 << index[predecessor]

    total = 0
    frontier = [0]
    seen = {0}
    while frontier:
        state = frontier.pop()
        total += 1
        if total > cap:
            return total
        for position in range(len(items)):
            if state & (1 << position) or masks[position] & ~state:
                continue
            candidate = state | (1 << position)
            if candidate not in seen:
                seen.add(candidate)
                frontier.append(candidate)
    return total


def _fallback_order(
    old_items: Sequence[Any],
    positions: Mapping[Any, int],
    predecessors: Mapping[Any, Set[Any]],
) -> List[Any]:
    """
    Deterministic fallback for a constrained core too large for the exact
    solver.  It is a valid order biased toward the old sequence, but unlike
    :func:`_exact_order` it does not guarantee the minimum inversion count.
    """
    remaining = {item: set(predecessors[item]) for item in old_items}
    result: List[Any] = []
    placed: Set[Any] = set()
    while len(result) < len(old_items):
        ready = [
            item
            for item in old_items
            if item not in placed and remaining[item] <= placed
        ]
        if not ready:
            raise PrecedenceCycleError(list(old_items))
        choice = min(ready, key=lambda item: positions[item])
        result.append(choice)
        placed.add(choice)
    return result


def _old_sequence(
    old_items: Sequence[Any],
    positions: Mapping[Any, int],
    predecessors: Mapping[Any, Set[Any]],
) -> List[Any]:
    """
    Choose the old-code order.

    The dynamic program's state space is the number of down-sets of the old
    partial order.  When that is small enough, it runs over every old item, so
    the minimum is over the whole old set, unconstrained items included.
    Otherwise the constrained core is solved exactly and unconstrained items
    are inserted at their cheapest positions, and for a very large core a
    deterministic old-order-biased topological order is used.
    """
    if len(old_items) <= MAX_EXACT_ITEMS and _down_set_count(
        old_items, predecessors
    ) <= MAX_EXACT_STATES:
        return _exact_order(old_items, positions, predecessors)
    core, free = _constrained_core(old_items, predecessors)
    if len(core) <= MAX_EXACT_CONSTRAINED_ITEMS and _down_set_count(
        core, predecessors
    ) <= MAX_EXACT_STATES:
        core_sequence = _exact_order(core, positions, predecessors)
        return _insert_free_items(core_sequence, free, positions)
    return _fallback_order(old_items, positions, predecessors)


def _merge_new_items(
    old_sequence: Sequence[Any],
    nodes: Sequence[Any],
    adjacency: Mapping[Any, Sequence[Tuple[Any, int]]],
    registration: Mapping[Any, int],
) -> List[Any]:
    """
    Merge new items into the fixed old sequence.

    Old items are emitted as soon as they are legal, so new codes only occupy
    positions the rules force them into.  Among legal new codes, first
    registration order wins.
    """
    old_set = set(old_sequence)
    incoming: Dict[Any, Set[Any]] = {node: set() for node in nodes}
    for source in nodes:
        for target, _rule_index in adjacency.get(source, ()):
            if target in incoming:
                incoming[target].add(source)

    new_items = sorted(
        (node for node in nodes if node not in old_set),
        key=lambda item: registration[item],
    )

    result: List[Any] = []
    placed: Set[Any] = set()
    old_index = 0

    while len(result) < len(nodes):
        if old_index < len(old_sequence):
            candidate = old_sequence[old_index]
            if incoming[candidate] <= placed:
                result.append(candidate)
                placed.add(candidate)
                old_index += 1
                continue
        ready_new = [
            item
            for item in new_items
            if item not in placed and incoming[item] <= placed
        ]
        if not ready_new:
            raise PrecedenceCycleError(list(nodes))
        choice = min(ready_new, key=lambda item: registration[item])
        result.append(choice)
        placed.add(choice)
    return result


def _shortest_rule_path(
    source: Any,
    target: Any,
    adjacency: Mapping[Any, Sequence[Tuple[Any, int]]],
) -> Optional[Tuple[List[Any], List[int]]]:
    if source == target:
        return [source], []
    previous: Dict[Any, Tuple[Any, int]] = {}
    queue = deque([source])
    seen = {source}
    while queue:
        node = queue.popleft()
        for neighbour, rule_index in adjacency.get(node, ()):
            if neighbour in seen:
                continue
            seen.add(neighbour)
            previous[neighbour] = (node, rule_index)
            if neighbour == target:
                item_path = [target]
                rule_path: List[int] = []
                current = target
                while current != source:
                    parent, index = previous[current]
                    item_path.append(parent)
                    rule_path.append(index)
                    current = parent
                item_path.reverse()
                rule_path.reverse()
                return item_path, rule_path
            queue.append(neighbour)
    return None


def _inversion_details(
    order: Sequence[Any],
    old_positions: Mapping[Any, int],
    adjacency: Mapping[Any, Sequence[Tuple[Any, int]]],
    rules: Sequence[Rule],
) -> Tuple[
    List[Tuple[Any, Any]],
    Dict[Tuple[Any, Any], List[Rule]],
    Dict[Tuple[Any, Any], List[Any]],
]:
    """List old-code inversions, and name the rules forcing each one."""
    inverted: List[Tuple[Any, Any]] = []
    causes: Dict[Tuple[Any, Any], List[Rule]] = {}
    cause_paths: Dict[Tuple[Any, Any], List[Any]] = {}
    for left_index, left in enumerate(order):
        if left not in old_positions:
            continue
        for right in order[left_index + 1 :]:
            if right not in old_positions:
                continue
            if old_positions[left] <= old_positions[right]:
                continue
            pair = (left, right)
            inverted.append(pair)
            path = _shortest_rule_path(left, right, adjacency)
            if path is not None:
                item_path, rule_path = path
                cause_paths[pair] = item_path
                causes[pair] = [rules[index] for index in rule_path]
    return inverted, causes, cause_paths


def _reorder_impl(
    old_order: Any,
    rule_groups: Sequence[Any],
    extra_new: Iterable[Any] = (),
) -> ReorderReport:
    old_set = old_order if isinstance(old_order, OrderedSet) else OrderedSet(old_order)
    old_items = list(old_set)
    positions = {item: index for index, item in enumerate(old_items)}
    rules = _normalize_rules(rule_groups)
    nodes = _registration_order(old_items, rules)
    for item in extra_new:
        if item not in positions and item not in nodes:
            nodes.append(item)
    registration = {node: index for index, node in enumerate(nodes)}
    adjacency = _adjacency(nodes, rules)

    cycle = _find_cycle(nodes, adjacency)
    if cycle is not None:
        cycle_nodes, cycle_rule_indices = cycle
        raise PrecedenceCycleError(
            cycle_nodes,
            [rules[index] for index in cycle_rule_indices],
            cycle_rule_indices,
        )

    predecessors = _old_predecessors(old_items, adjacency)
    ordered_old = _old_sequence(old_items, positions, predecessors)
    full_order = _merge_new_items(ordered_old, nodes, adjacency, registration)

    new_items = [node for node in nodes if node not in positions]
    inverted, causes, cause_paths = _inversion_details(
        full_order, positions, adjacency, rules
    )
    return ReorderReport(
        OrderedSet(full_order),
        old_items,
        rules,
        new_items,
        inverted,
        causes,
        cause_paths,
    )


def _collect_rules(rule_groups: Sequence[Any], kwargs: Dict[str, Any]) -> List[Any]:
    groups: List[Any] = list(rule_groups)
    for key in ("rules", "constraints", "precedence", "precedence_rules"):
        if key in kwargs:
            value = kwargs.pop(key)
            if value is not None:
                groups.append(value)
    if kwargs:
        unexpected = ", ".join(sorted(kwargs))
        raise TypeError("unexpected keyword argument(s): %s" % unexpected)
    return groups


def reorder(old_order: Any, *rule_groups: Any, **kwargs: Any) -> OrderedSet:
    """
    Build a new :class:`OrderedSet` that obeys precedence rules.

    Parameters
    ----------
    old_order
        The old ``OrderedSet`` (or any iterable of items) whose positions are
        the handover record.  It is not modified.
    *rule_groups
        Precedence rules.  A rule is ``(before, after)``.  A group may be a
        mapping (``{"E": ["A", "B"]}``), a single pair (``("E", "A")``), or a
        list of pairs (``[("E", "A"), ("E", "B")]``).  Pass several groups to
        combine the updates from several workshops.

    Keyword Arguments
    -----------------
    rules, constraints, precedence, precedence_rules
        Alternative ways to pass one more rule group.
    explain
        If true, return a :class:`ReorderReport` instead of the OrderedSet.

    The result minimizes the number of inverted pairs of old codes.  Ties are
    broken by taking the sequence that is earlier when old positions are
    compared one by one.  New codes appear in first-registration order when
    they are otherwise interchangeable.

    If the rules form a cycle, :class:`PrecedenceCycleError` is raised and no
    partial table is returned.

    Example:
        >>> old = OrderedSet("ABCDE")
        >>> reorder(old, [("E", "A"), ("E", "B")])
        OrderedSet(['E', 'A', 'B', 'C', 'D'])
    """
    explain = bool(kwargs.pop("explain", False))
    groups = _collect_rules(rule_groups, kwargs)
    report = _reorder_impl(old_order, groups)
    return report if explain else report.order


def explain_reorder(old_order: Any, *rule_groups: Any, **kwargs: Any) -> ReorderReport:
    """
    Like :func:`reorder`, but always return a :class:`ReorderReport`.

    The report names, for every old-code inversion that the rules force, the
    concrete chain of rules responsible.  This includes inversions caused
    indirectly through a new code: for example with old order ``A B C D E`` and
    rules ``B before N``, ``N before A``, the forced ``B``-before-``A``
    inversion reports both rules and the path ``B -> N -> A``.
    """
    kwargs.pop("explain", None)
    groups = _collect_rules(rule_groups, kwargs)
    return _reorder_impl(old_order, groups)


def find_cycle(*rule_groups: Any, **kwargs: Any) -> Optional[List[Any]]:
    """
    Return one concrete rule cycle, or ``None`` if the rules are consistent.

    The returned list repeats its first item at the end, so it can be checked
    rule by rule: ``[A, B, C, A]`` means ``A before B``, ``B before C`` and
    ``C before A``.

    Example:
        >>> find_cycle([("A", "B"), ("B", "C"), ("C", "A")])
        ['A', 'B', 'C', 'A']
        >>> find_cycle([("A", "B"), ("B", "C")]) is None
        True
    """
    groups = _collect_rules(rule_groups, kwargs)
    rules = _normalize_rules(groups)
    nodes = _registration_order([], rules)
    adjacency = _adjacency(nodes, rules)
    cycle = _find_cycle(nodes, adjacency)
    return None if cycle is None else cycle[0]


def reorder_with_new_codes(
    old_order: Any,
    new_codes: Iterable[Any],
    *rule_groups: Any,
    **kwargs: Any,
) -> OrderedSet:
    """
    Reorder while declaring new codes that are not in any rule yet.

    Declaring them keeps their registration order stable for later calls that
    do mention them.  New codes never contribute to the inversion count.

    Example:
        >>> reorder_with_new_codes(OrderedSet("AB"), ["N", "M"], [("N", "A")])
        OrderedSet(['N', 'A', 'B', 'M'])
    """
    kwargs.pop("explain", None)
    new_codes = list(new_codes)
    groups = _collect_rules(rule_groups, kwargs)
    return _reorder_impl(old_order, groups, new_codes).order


# ``reordered`` reads naturally as a function name as well.
reordered = reorder


__all__ = [
    "reorder",
    "reordered",
    "explain_reorder",
    "reorder_with_new_codes",
    "find_cycle",
    "ReorderReport",
    "PrecedenceCycleError",
]

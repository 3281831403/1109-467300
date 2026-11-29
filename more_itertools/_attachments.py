"""Allocate attachments to reviewers.

This module implements :func:`allocate_attachments`, a resumable allocator
for manifests whose attachments compete for reviewer capacity and for one
batch-wide reassignment allowance.

The public helpers are re-exported from :mod:`more_itertools.more`.
"""

from collections.abc import Mapping, Sequence
from time import monotonic

__all__ = [
    'Attachment',
    'AttachmentAllocation',
    'AttachmentAllocationState',
    'AttachmentAllocator',
    'ReviewerPlan',
    'allocate_attachments',
    'attachment_allocation',
    'attachment_allocations',
    'dispatch_attachments',
    'schedule_attachments',
]

_MISSING = object()
_FEASIBLE = 'feasible'
_OPTIMAL = 'optimal'
_INFEASIBLE = 'infeasible'
_PENDING = 'pending'


def _first(mapping, names, default=_MISSING):
    for name in names:
        if name in mapping:
            return mapping[name]
    return default


def _get_field(record, names, default=_MISSING):
    if isinstance(record, Mapping):
        return _first(record, names, default)

    for name in names:
        if hasattr(record, name):
            value = getattr(record, name)
            if value is not None:
                return value
    return default


def _pair_sequence(value, what):
    if isinstance(value, Mapping):
        return tuple(value.items())
    try:
        pairs = tuple(value)
    except TypeError:
        raise TypeError(f'{what} must be a mapping or an iterable of pairs')
    result = []
    for pair in pairs:
        try:
            key, val = pair
        except (TypeError, ValueError):
            raise TypeError(
                f'{what} must be a mapping or an iterable of pairs'
            ) from None
        result.append((key, val))
    return tuple(result)


def _as_allowed(value):
    if isinstance(value, (str, bytes)):
        return (value,)
    try:
        return tuple(value)
    except TypeError:
        return (value,)


def _parse_record(record):
    if isinstance(record, Mapping) or not isinstance(record, (tuple, list)):
        attachment_id = _get_field(
            record, ('id', 'attachment_id', 'attachment', 'name')
        )
        body = _get_field(
            record,
            ('body_size', 'body', 'size', 'length', 'nbytes', 'bytes'),
        )
        dictionary = _get_field(
            record,
            (
                'dictionary_id',
                'dictionary',
                'dict_id',
                'dict',
                'lexicon_id',
            ),
        )
        allowed = _get_field(
            record,
            (
                'allowed',
                'allowed_destinations',
                'destinations',
                'reviewers',
                'options',
                'targets',
            ),
        )
        original = _get_field(
            record,
            (
                'original_destination',
                'original',
                'origin',
                'destination',
                'scheduled',
            ),
        )
        received = _get_field(
            record,
            ('received', 'signed', 'delivered', 'accepted', 'locked'),
            False,
        )
    else:
        fields = tuple(record)
        if len(fields) == 5:
            attachment_id, body, dictionary, allowed, original = fields
            received = False
        elif len(fields) == 6:
            (
                attachment_id,
                body,
                dictionary,
                allowed,
                original,
                received,
            ) = fields
        else:
            raise ValueError(
                'manifest records must be 5- or 6-tuples, mappings, '
                'or objects with named fields'
            )

    if attachment_id is _MISSING:
        raise ValueError('manifest record is missing an attachment id')
    if body is _MISSING:
        raise ValueError(f'attachment {attachment_id!r} is missing its size')
    if dictionary is _MISSING:
        raise ValueError(
            f'attachment {attachment_id!r} is missing its dictionary id'
        )
    if allowed is _MISSING:
        raise ValueError(
            f'attachment {attachment_id!r} is missing its destinations'
        )
    if original is _MISSING:
        raise ValueError(
            f'attachment {attachment_id!r} is missing its original destination'
        )

    return (
        attachment_id,
        int(body),
        dictionary,
        _as_allowed(allowed),
        original,
        bool(received),
    )


class _Item:
    __slots__ = (
        'id',
        'body',
        'dictionary',
        'dictionary_index',
        'allowed',
        'original',
        'received',
        'index',
    )

    def __init__(
        self,
        attachment_id,
        body,
        dictionary,
        dictionary_index,
        allowed,
        original,
        received,
        index,
    ):
        self.id = attachment_id
        self.body = body
        self.dictionary = dictionary
        self.dictionary_index = dictionary_index
        self.allowed = allowed
        self.original = original
        self.received = received
        self.index = index

    def __repr__(self):
        return (
            f'_Item({self.id!r}, {self.body!r}, {self.dictionary!r}, '
            f'{self.allowed!r}, {self.original!r}, {self.received!r})'
        )


class _Problem:
    __slots__ = (
        'items',
        'dict_sizes',
        'dict_size_list',
        'reviewers',
        'capacities',
        'budget',
        'components',
        'component_orders',
        'reviewer_rank',
        'dictionary_indices',
        'n',
        'trivially_infeasible',
    )

    def __init__(
        self,
        items,
        dict_sizes,
        dict_size_list,
        reviewers,
        capacities,
        budget,
        components,
        component_orders,
        reviewer_rank,
        dictionary_indices,
    ):
        self.items = items
        self.dict_sizes = dict_sizes
        self.dict_size_list = dict_size_list
        self.reviewers = reviewers
        self.capacities = capacities
        self.budget = budget
        self.components = components
        self.component_orders = component_orders
        self.reviewer_rank = reviewer_rank
        self.dictionary_indices = dictionary_indices
        self.n = len(items)
        self.trivially_infeasible = any(
            not item.allowed
            or not any(
                item.body + dict_sizes[item.dictionary]
                <= capacities[reviewers[rank]]
                for rank in item.allowed
            )
            for item in items
        )


def _build_problem(manifest, dictionary_sizes, capacities, budget, reviewers):
    if manifest is None:
        raise ValueError('a manifest is required to start an allocation')
    if dictionary_sizes is None:
        dictionary_sizes = {}
    if capacities is None:
        raise ValueError('reviewer capacities are required')

    dict_pairs = _pair_sequence(dictionary_sizes, 'dictionary_sizes')
    dict_sizes = {}
    dict_size_list = []
    dictionary_indices = {}
    for key, value in dict_pairs:
        if key in dictionary_indices:
            raise ValueError(f'duplicate dictionary id {key!r}')
        dictionary_indices[key] = len(dict_size_list)
        dict_sizes[key] = int(value)
        dict_size_list.append(int(value))

    capacity_pairs = _pair_sequence(capacities, 'capacities')
    cap_map = {}
    for key, value in capacity_pairs:
        cap_map[key] = int(value)

    if reviewers is None:
        reviewer_order = tuple(cap_map)
    else:
        reviewer_order = tuple(reviewers)
        seen = set(reviewer_order)
        for reviewer in cap_map:
            if reviewer not in seen:
                reviewer_order += (reviewer,)
                seen.add(reviewer)

    if len(set(reviewer_order)) != len(reviewer_order):
        raise ValueError('reviewer names must be unique')

    for reviewer in reviewer_order:
        if reviewer not in cap_map:
            raise ValueError(f'reviewer {reviewer!r} is missing a capacity')
    if budget is None:
        budget = 0
    budget = int(budget)
    if budget < 0:
        raise ValueError('reassignment budget must be non-negative')

    reviewer_rank = {
        reviewer: rank for rank, reviewer in enumerate(reviewer_order)
    }

    raw_items = []
    seen_ids = set()
    for record in manifest:
        (
            attachment_id,
            body,
            dictionary,
            allowed_raw,
            original_raw,
            received,
        ) = _parse_record(record)

        if body < 0:
            raise ValueError(
                f'attachment {attachment_id!r} has a negative size'
            )
        if attachment_id in seen_ids:
            raise ValueError(f'duplicate attachment id {attachment_id!r}')
        seen_ids.add(attachment_id)

        if dictionary not in dict_sizes:
            raise ValueError(
                f'attachment {attachment_id!r} uses unknown dictionary '
                f'{dictionary!r}'
            )
        if dict_sizes[dictionary] < 0:
            raise ValueError(f'dictionary {dictionary!r} has a negative size')

        if original_raw not in reviewer_rank:
            raise ValueError(
                f'attachment {attachment_id!r} has unknown original '
                f'destination {original_raw!r}'
            )

        if received:
            allowed_raw = (original_raw,)
        else:
            allowed_raw = tuple(allowed_raw)
            if original_raw not in allowed_raw:
                raise ValueError(
                    f'attachment {attachment_id!r} has an original '
                    f'destination outside its allowed destinations'
                )

        allowed = []
        allowed_seen = set()
        for reviewer in allowed_raw:
            if reviewer not in reviewer_rank:
                raise ValueError(
                    f'attachment {attachment_id!r} has unknown '
                    f'destination {reviewer!r}'
                )
            rank = reviewer_rank[reviewer]
            if rank not in allowed_seen:
                allowed_seen.add(rank)
                allowed.append(rank)
        allowed.sort()

        if not allowed:
            raise ValueError(
                f'attachment {attachment_id!r} has no allowed destinations'
            )

        original = reviewer_rank[original_raw]
        raw_items.append(
            _Item(
                attachment_id,
                body,
                dictionary,
                dictionary_indices[dictionary],
                tuple(allowed),
                original,
                received,
                len(raw_items),
            )
        )

    # A reviewer is the only shared resource.  Attachments that can meet at
    # any reviewer can compete for capacity and can therefore be optimized
    # jointly.  Everything else is independent.
    parent = list(range(len(raw_items)))

    def find(index):
        root = index
        while parent[root] != root:
            root = parent[root]
        while parent[index] != index:
            parent[index], index = root, parent[index]
        return root

    def union(left, right):
        left_root = find(left)
        right_root = find(right)
        if left_root != right_root:
            parent[right_root] = left_root

    by_reviewer = {}
    for item in raw_items:
        for rank in item.allowed:
            by_reviewer.setdefault(rank, []).append(item.index)
    for indices in by_reviewer.values():
        first = indices[0]
        for index in indices[1:]:
            union(first, index)

    components = {}
    for item in raw_items:
        components.setdefault(find(item.index), []).append(item.index)
    component_list = tuple(
        tuple(sorted(indices))
        for _, indices in sorted(
            components.items(), key=lambda pair: min(pair[1])
        )
    )

    component_orders = tuple(
        tuple(
            sorted(
                indices,
                key=lambda index: (
                    len(raw_items[index].allowed),
                    -raw_items[index].body,
                    index,
                ),
            )
        )
        for indices in component_list
    )

    return _Problem(
        tuple(raw_items),
        dict_sizes,
        tuple(dict_size_list),
        reviewer_order,
        cap_map,
        budget,
        component_list,
        component_orders,
        reviewer_rank,
        dictionary_indices,
    )


def _usage(problem, assignment):
    body = {}
    dictionaries = {}
    for item, rank in zip(problem.items, assignment):
        if rank < 0:
            return None
        reviewer = problem.reviewers[rank]
        body[reviewer] = body.get(reviewer, 0) + item.body
        dictionaries.setdefault(reviewer, set()).add(item.dictionary)
    dictionary_size = 0
    for reviewer, ids in dictionaries.items():
        dictionary_size += sum(
            problem.dict_sizes[dictionary] for dictionary in ids
        )
    for reviewer in problem.reviewers:
        used = body.get(reviewer, 0) + sum(
            problem.dict_sizes[dictionary]
            for dictionary in dictionaries.get(reviewer, ())
        )
        if used > problem.capacities[reviewer]:
            return None
    return dictionary_size


def _assignment_cost(problem, assignment):
    return sum(
        item.body
        for item, rank in zip(problem.items, assignment)
        if rank != item.original
    )


def _original_assignment(problem):
    assignment = tuple(item.original for item in problem.items)
    if _usage(problem, assignment) is None:
        return None
    if _assignment_cost(problem, assignment) > problem.budget:
        return None
    return assignment


class Attachment:
    """One attachment in a dispatch plan."""

    __slots__ = (
        'id',
        'body_size',
        'dictionary_id',
        'allowed',
        'original_destination',
        'received',
        'destination',
    )

    def __init__(
        self,
        attachment_id,
        body_size,
        dictionary_id,
        allowed,
        original_destination,
        received,
        destination,
    ):
        self.id = attachment_id
        self.body_size = body_size
        self.dictionary_id = dictionary_id
        self.allowed = allowed
        self.original_destination = original_destination
        self.received = received
        self.destination = destination

    @property
    def size(self):
        return self.body_size

    @property
    def body(self):
        return self.body_size

    @property
    def original(self):
        return self.original_destination

    @property
    def reassigned(self):
        return self.destination != self.original_destination

    def __iter__(self):
        return iter(
            (
                self.id,
                self.body_size,
                self.dictionary_id,
                self.allowed,
                self.original_destination,
                self.received,
            )
        )

    def __repr__(self):
        return (
            f'Attachment({self.id!r}, body_size={self.body_size!r}, '
            f'dictionary_id={self.dictionary_id!r}, '
            f'destination={self.destination!r})'
        )


class ReviewerPlan(Sequence):
    """The dispatch order and resource use for one reviewer.

    Iterating a plan yields attachment ids in manifest order.
    """

    __slots__ = (
        'reviewer',
        'attachments',
        'body_size',
        'dictionary_ids',
        'dictionary_size',
        'capacity',
        'remaining',
    )

    def __init__(
        self,
        reviewer,
        attachments,
        body_size,
        dictionary_ids,
        dictionary_size,
        capacity,
        remaining,
    ):
        self.reviewer = reviewer
        self.attachments = tuple(attachments)
        self.body_size = body_size
        self.dictionary_ids = tuple(dictionary_ids)
        self.dictionary_size = dictionary_size
        self.capacity = capacity
        self.remaining = remaining

    @property
    def body(self):
        return self.body_size

    @property
    def dictionaries(self):
        return frozenset(self.dictionary_ids)

    @property
    def dictionary_bytes(self):
        return self.dictionary_size

    @property
    def remaining_capacity(self):
        return self.remaining

    @property
    def ids(self):
        return tuple(attachment.id for attachment in self.attachments)

    def __len__(self):
        return len(self.attachments)

    def __iter__(self):
        return iter(self.ids)

    def __getitem__(self, index):
        if isinstance(index, slice):
            return self.ids[index]
        return self.attachments[index]

    def __repr__(self):
        return (
            f'ReviewerPlan({self.reviewer!r}, ids={self.ids!r}, '
            f'body_size={self.body_size!r}, '
            f'dictionary_ids={self.dictionary_ids!r}, '
            f'remaining={self.remaining!r})'
        )


class AttachmentAllocation:
    """A dispatch plan produced by :func:`allocate_attachments`.

    The *status* is one of ``'pending'``, ``'feasible'``, ``'optimal'`` or
    ``'infeasible'``.  A feasible result is legal but not yet proven optimal;
    an optimal result is both legal and proven optimal; an infeasible result
    proves that no legal plan exists.
    """

    __slots__ = (
        'status',
        'plans',
        'assignments',
        'attachments',
        'dictionary_size',
        'reassigned_size',
        'state',
        'reviewers',
    )

    def __init__(
        self,
        status,
        plans,
        assignments,
        attachments,
        dictionary_size,
        reassigned_size,
        state,
        reviewers,
    ):
        self.status = status
        self.plans = plans
        self.assignments = assignments
        self.attachments = attachments
        self.dictionary_size = dictionary_size
        self.reassigned_size = reassigned_size
        self.state = state
        self.reviewers = reviewers

    @property
    def assignment(self):
        return self.assignments

    @property
    def allocations(self):
        return self.plans

    @property
    def feasible(self):
        return self.status in (_FEASIBLE, _OPTIMAL)

    @property
    def optimal(self):
        return self.status == _OPTIMAL

    @property
    def infeasible(self):
        return self.status == _INFEASIBLE

    @property
    def pending(self):
        return self.status == _PENDING

    @property
    def done(self):
        return self.status in (_OPTIMAL, _INFEASIBLE)

    @property
    def complete(self):
        return self.done

    @property
    def total_dictionary_size(self):
        return self.dictionary_size

    @property
    def total_reassigned_size(self):
        return self.reassigned_size

    @property
    def reassigned_size_total(self):
        return self.reassigned_size

    def rejects(self, reviewer):
        plan = self.plans.get(reviewer)
        return () if plan is None else plan.ids

    @property
    def by_reviewer(self):
        return {reviewer: plan.ids for reviewer, plan in self.plans.items()}

    def plan(self, reviewer):
        return self.plans[reviewer]

    def __getitem__(self, reviewer):
        return self.plans[reviewer]

    def __iter__(self):
        return iter(self.plans.values())

    def __len__(self):
        return len(self.plans)

    def __repr__(self):
        return (
            f'AttachmentAllocation(status={self.status!r}, '
            f'dictionary_size={self.dictionary_size!r}, '
            f'reassigned_size={self.reassigned_size!r})'
        )


class _Frame:
    __slots__ = ('position', 'candidates', 'cursor', 'chosen')

    def __init__(self, position, candidates):
        self.position = position
        self.candidates = candidates
        self.cursor = 0
        self.chosen = None


class AttachmentAllocationState:
    """Opaque continuation state for :func:`allocate_attachments`.

    Pass a state back to :func:`allocate_attachments` (or call
    :meth:`resume`) to continue the same closed manifest.  The state keeps
    the manifest and all search progress, so the original manifest does not
    need to be re-read.
    """

    __slots__ = (
        '_problem',
        '_phase',
        '_component_index',
        '_frontiers',
        '_frames',
        '_seen',
        '_body_used',
        '_dictionary_used',
        '_current_cost',
        '_current_assignment',
        '_options',
        '_dp',
        '_combine_index',
        '_combine_items',
        '_combine_item_pos',
        '_combine_option_pos',
        '_combine_new',
        '_best_assignment',
        '_best_dictionary_size',
        '_best_reassigned_size',
        '_status',
        '_done',
        '_time_spent',
        '_iterations',
    )

    def __init__(self, problem):
        candidate = _original_assignment(problem)
        self._problem = problem
        self._phase = 'enumerate'
        self._component_index = 0
        self._frontiers = []
        self._frames = None
        self._seen = None
        self._body_used = {}
        self._dictionary_used = {}
        self._current_cost = 0
        self._current_assignment = [-1] * problem.n
        self._options = None
        self._dp = {0: (0, tuple(-1 for _ in range(problem.n)))}
        self._combine_index = 0
        self._combine_items = None
        self._combine_item_pos = 0
        self._combine_option_pos = 0
        self._combine_new = None
        self._best_assignment = candidate
        self._best_dictionary_size = (
            None if candidate is None else _usage(problem, candidate)
        )
        self._best_reassigned_size = (
            None if candidate is None else _assignment_cost(problem, candidate)
        )
        self._status = _PENDING if candidate is None else _FEASIBLE
        self._done = False
        self._time_spent = 0.0
        self._iterations = 0

    @property
    def status(self):
        return self._status

    @property
    def done(self):
        return self._done

    @property
    def phase(self):
        return self._phase

    @property
    def reviewers(self):
        return self._problem.reviewers

    @property
    def attachment_count(self):
        return self._problem.n

    @property
    def component_count(self):
        return len(self._problem.components)

    @property
    def time_spent(self):
        return self._time_spent

    @property
    def iterations(self):
        return self._iterations

    def resume(self, time_limit=None):
        """Continue this allocation with an optional time limit."""
        return allocate_attachments(state=self, time_limit=time_limit)

    def __repr__(self):
        return (
            f'AttachmentAllocationState(status={self._status!r}, '
            f'phase={self._phase!r}, done={self._done!r})'
        )


def _component_frontier(state, deadline):
    problem = state._problem
    component = problem.components[state._component_index]
    order = problem.component_orders[state._component_index]
    seen = {}

    if state._frames is None:
        state._frames = [_Frame(0, _candidates(problem, order, 0))]
        state._body_used = {}
        state._dictionary_used = {}
        state._current_cost = 0
        state._options = {}
        state._seen = seen

    frames = state._frames
    while frames:
        state._iterations += 1
        if deadline is not None and monotonic() >= deadline:
            return False

        frame = frames[-1]
        if frame.chosen is not None:
            rank, added_dictionary, previous_cost = frame.chosen
            reviewer = problem.reviewers[rank]
            item = problem.items[order[frame.position]]
            state._body_used[reviewer] -= item.body
            if added_dictionary:
                state._dictionary_used[reviewer].remove(item.dictionary)
            state._current_assignment[item.index] = -1
            state._current_cost = previous_cost
            frame.chosen = None
            frame.cursor += 1

        if frame.cursor >= len(frame.candidates):
            frames.pop()
            continue

        rank = frame.candidates[frame.cursor]
        reviewer = problem.reviewers[rank]
        item = problem.items[order[frame.position]]
        body_used = state._body_used.get(reviewer, 0)
        used_dictionaries = state._dictionary_used.get(reviewer, ())
        added_dictionary = item.dictionary not in used_dictionaries
        dictionary_size = (
            problem.dict_sizes[item.dictionary] if added_dictionary else 0
        )
        used = body_used + sum(
            problem.dict_sizes[dictionary] for dictionary in used_dictionaries
        )
        if used + item.body + dictionary_size > problem.capacities[reviewer]:
            frame.cursor += 1
            continue

        new_cost = state._current_cost + (
            item.body if rank != item.original else 0
        )
        if new_cost > problem.budget:
            frame.cursor += 1
            continue

        next_position = frame.position + 1
        previous_cost = state._current_cost
        state._body_used[reviewer] = body_used + item.body
        if added_dictionary:
            state._dictionary_used.setdefault(reviewer, set()).add(
                item.dictionary
            )
        state._current_assignment[item.index] = rank
        state._current_cost = new_cost

        signature = _signature(problem, state, order, next_position)
        dictionary_now = _component_dictionary_size(problem, state)
        previous = seen.get(signature)
        if (
            previous is not None
            and previous[0] <= new_cost
            and previous[1] <= dictionary_now
            and (previous[0] < new_cost or previous[1] < dictionary_now)
        ):
            state._body_used[reviewer] -= item.body
            if added_dictionary:
                state._dictionary_used[reviewer].remove(item.dictionary)
            state._current_assignment[item.index] = -1
            state._current_cost = previous_cost
            frame.cursor += 1
            continue

        remaining_dictionaries = 0
        seen_remaining = set()
        for index in order[next_position:]:
            dictionary = problem.items[index].dictionary
            if dictionary not in seen_remaining and all(
                dictionary
                not in state._dictionary_used.get(problem.reviewers[rank], ())
                for rank in problem.items[index].allowed
            ):
                seen_remaining.add(dictionary)
                remaining_dictionaries += problem.dict_sizes[dictionary]
        if (
            state._best_dictionary_size is not None
            and dictionary_now + remaining_dictionaries
            > state._best_dictionary_size
        ):
            state._body_used[reviewer] -= item.body
            if added_dictionary:
                state._dictionary_used[reviewer].remove(item.dictionary)
            state._current_assignment[item.index] = -1
            state._current_cost = previous_cost
            frame.cursor += 1
            continue

        frame.chosen = (rank, added_dictionary, previous_cost)
        if previous is None or (new_cost, dictionary_now) < previous:
            seen[signature] = (new_cost, dictionary_now)

        if next_position == len(order):
            dictionary_size = _component_dictionary_size(problem, state)
            assignment = tuple(
                state._current_assignment[index] for index in component
            )
            key = (new_cost, dictionary_size)
            previous = state._options.get(key)
            if previous is None or assignment < previous:
                state._options[key] = assignment
        else:
            frames.append(
                _Frame(
                    next_position,
                    _candidates(problem, order, next_position),
                )
            )

    frontier = []
    best_dictionary_size = None
    by_cost = {}
    for (cost, dictionary_size), assignment in state._options.items():
        previous = by_cost.get(cost)
        if previous is None or (dictionary_size, assignment) < (
            previous[0],
            previous[1],
        ):
            by_cost[cost] = (dictionary_size, assignment)

    for cost in sorted(by_cost):
        dictionary_size, assignment = by_cost[cost]
        if (
            best_dictionary_size is None
            or dictionary_size < best_dictionary_size
        ):
            frontier.append((cost, dictionary_size, assignment))
            best_dictionary_size = dictionary_size

    state._frontiers.append(tuple(frontier))
    state._frames = None
    state._options = None
    state._seen = None
    state._body_used = {}
    state._dictionary_used = {}
    state._current_cost = 0
    for index in component:
        state._current_assignment[index] = -1
    return True


def _candidates(problem, order, position):
    item = problem.items[order[position]]
    return item.allowed


def _signature(problem, state, order, position):
    used = []
    for rank, reviewer in enumerate(problem.reviewers):
        body_used = state._body_used.get(reviewer, 0)
        dictionaries = state._dictionary_used.get(reviewer, ())
        if not body_used and not dictionaries:
            continue
        used.append(
            (
                rank,
                body_used,
                tuple(
                    sorted(
                        problem.dictionary_indices[dictionary]
                        for dictionary in dictionaries
                    )
                ),
            )
        )
    return (position, tuple(used))


def _component_dictionary_size(problem, state):
    return sum(
        problem.dict_sizes[dictionary]
        for dictionaries in state._dictionary_used.values()
        for dictionary in dictionaries
    )


def _candidates(problem, order, position):
    item = problem.items[order[position]]
    return item.allowed


def _combine_frontiers(state, deadline):
    problem = state._problem
    if not state._dp:
        state._combine_index = len(problem.components)
        return True
    while state._combine_index < len(problem.components):
        frontier = state._frontiers[state._combine_index]
        if state._combine_items is None:
            state._combine_items = sorted(state._dp.items())
            state._combine_item_pos = 0
            state._combine_option_pos = 0
            state._combine_new = {}
        while state._combine_item_pos < len(state._combine_items):
            state._iterations += 1
            if deadline is not None and monotonic() >= deadline:
                return False

            cost, (dictionary_size, assignment) = state._combine_items[
                state._combine_item_pos
            ]
            while state._combine_option_pos < len(frontier):
                option_cost, option_dictionary, option_assignment = frontier[
                    state._combine_option_pos
                ]
                state._combine_option_pos += 1
                new_cost = cost + option_cost
                if new_cost > problem.budget:
                    continue
                new_dictionary = dictionary_size + option_dictionary
                new_assignment = list(assignment)
                for local, index in enumerate(
                    problem.components[state._combine_index]
                ):
                    new_assignment[index] = option_assignment[local]
                new_assignment = tuple(new_assignment)
                previous = state._combine_new.get(new_cost)
                if (
                    previous is None
                    or (
                        new_dictionary,
                        new_assignment,
                    )
                    < previous
                ):
                    state._combine_new[new_cost] = (
                        new_dictionary,
                        new_assignment,
                    )
            state._combine_option_pos = 0
            state._combine_item_pos += 1

        state._dp = state._combine_new
        state._combine_new = None
        state._combine_items = None
        state._combine_index += 1
        if not state._dp:
            return True
    return True


def _finish(state):
    if state._dp:
        best_cost, (best_dictionary_size, best_assignment) = min(
            state._dp.items(),
            key=lambda item: (item[1][0], item[0], item[1][1]),
        )
        state._best_assignment = best_assignment
        state._best_dictionary_size = best_dictionary_size
        state._best_reassigned_size = best_cost
        state._status = _OPTIMAL
    else:
        state._best_assignment = None
        state._best_dictionary_size = None
        state._best_reassigned_size = None
        state._status = _INFEASIBLE
    state._done = True
    state._phase = 'done'


def _advance(state, deadline):
    problem = state._problem
    if state._done:
        return
    if state._phase == 'enumerate':
        if problem.trivially_infeasible:
            state._dp = {}
            state._phase = 'combine'
        else:
            while state._component_index < len(problem.components):
                if deadline is not None and monotonic() >= deadline:
                    return
                if not _component_frontier(state, deadline):
                    return
                if not state._frontiers[state._component_index]:
                    state._dp = {}
                    state._phase = 'combine'
                    break
                state._component_index += 1
            else:
                state._phase = 'combine'
                state._combine_index = 0

    if state._phase == 'combine':
        if not _combine_frontiers(state, deadline):
            return
        _finish(state)


def _build_result(state):
    problem = state._problem
    status = state._status
    if state._best_assignment is None:
        return AttachmentAllocation(
            status,
            {},
            {},
            (),
            None,
            None,
            state,
            problem.reviewers,
        )

    assignment = state._best_assignment
    attachments = []
    assignments = {}
    for item, rank in zip(problem.items, assignment):
        reviewer = problem.reviewers[rank]
        attachment = Attachment(
            item.id,
            item.body,
            item.dictionary,
            tuple(problem.reviewers[allowed] for allowed in item.allowed),
            problem.reviewers[item.original],
            item.received,
            reviewer,
        )
        attachments.append(attachment)
        assignments[item.id] = reviewer

    plans = {}
    for reviewer in problem.reviewers:
        plans[reviewer] = ReviewerPlan(
            reviewer,
            (),
            0,
            (),
            0,
            problem.capacities[reviewer],
            problem.capacities[reviewer],
        )

    grouped = {reviewer: [] for reviewer in problem.reviewers}
    for attachment in attachments:
        grouped[attachment.destination].append(attachment)

    for reviewer in problem.reviewers:
        reviewer_attachments = grouped[reviewer]
        body_size = sum(
            attachment.body_size for attachment in reviewer_attachments
        )
        dictionary_ids = []
        seen = set()
        for attachment in reviewer_attachments:
            if attachment.dictionary_id not in seen:
                seen.add(attachment.dictionary_id)
                dictionary_ids.append(attachment.dictionary_id)
        dictionary_size = sum(
            problem.dict_sizes[dictionary] for dictionary in dictionary_ids
        )
        remaining = problem.capacities[reviewer] - body_size - dictionary_size
        plans[reviewer] = ReviewerPlan(
            reviewer,
            reviewer_attachments,
            body_size,
            dictionary_ids,
            dictionary_size,
            problem.capacities[reviewer],
            remaining,
        )

    return AttachmentAllocation(
        status,
        plans,
        assignments,
        tuple(attachments),
        state._best_dictionary_size,
        state._best_reassigned_size,
        state,
        problem.reviewers,
    )


def allocate_attachments(
    manifest=None,
    dictionary_sizes=None,
    capacities=None,
    reassignment_budget=0,
    *,
    reviewers=None,
    time_limit=None,
    state=None,
    **kwargs,
):
    """Allocate a read-once manifest of attachments to reviewers.

    The manifest is an iterable of records in the original dispatch order.
    Each record supplies, in this order, an attachment id, its body size,
    the id of the dictionary it needs, its allowed destinations, and its
    original destination.  A sixth field may mark an attachment as already
    received.  Mappings and objects with named fields are accepted too::

        record = (id, body_size, dictionary_id, allowed, original)
        record = {
            'id': id,
            'body_size': body_size,
            'dictionary_id': dictionary_id,
            'allowed': allowed,
            'original': original,
        }

    *dictionary_sizes* maps dictionary ids to their sizes.  A reviewer pays
    for each distinct dictionary once, no matter how many of its attachments
    share it.  *capacities* maps reviewer names to capacities in the tie-break
    order (the order of *reviewers*, when supplied).  Each attachment pays
    its body size from its destination reviewer's capacity.

    Only attachments whose destination differs from the original destination
    spend from *reassignment_budget*.  That budget is shared by the whole
    batch.

    The result is ordered first by total dictionary bytes, then by
    reassigned body bytes, and finally lexicographically by each attachment's
    destination in manifest order.  Earlier reviewers in the reviewer order
    are preferred.

    ``allocate_attachments(state=previous.state)`` resumes a stopped run.
    A call may also pass a state as its first argument.  *time_limit* is the
    amount of computation allowed for this call; when it expires, the result
    contains the best legal plan found so far, if any, and a continuation
    state.  ``result.status`` is ``'pending'`` when no legal plan is known yet,
    ``'feasible'`` for a legal but not yet proven-optimal plan, ``'optimal'``
    once optimality is proved, and ``'infeasible'`` once no legal plan exists.

    >>> manifest = [
    ...     ('a', 4, 'd', ('r1', 'r2'), 'r2', False),
    ...     ('b', 4, 'd', ('r1',), 'r1', True),
    ... ]
    >>> result = allocate_attachments(
    ...     manifest,
    ...     {'d': 4},
    ...     {'r1': 12, 'r2': 8},
    ...     4,
    ... )
    >>> result.status
    'optimal'
    >>> list(result.plans['r1'])
    ['b', 'a']
    >>> result.dictionary_size
    4
    """
    resuming = isinstance(manifest, AttachmentAllocationState)
    if resuming:
        if state is None:
            state = manifest
        manifest = None

    if not resuming:
        if state is None:
            state = kwargs.pop('resume', None)
    elif kwargs:
        unexpected = next(iter(kwargs))
        raise TypeError(
            f"allocate_attachments() got an unexpected keyword "
            f"argument {unexpected!r}"
        )
    if state is not None:
        if not isinstance(state, AttachmentAllocationState):
            raise TypeError('state must be an AttachmentAllocationState')
        if time_limit is None:
            time_limit = kwargs.pop('max_time', None)
        if time_limit is None:
            time_limit = kwargs.pop('timeout', None)
        if time_limit is None:
            time_limit = kwargs.pop('time_budget', None)
        if time_limit is None:
            time_limit = kwargs.pop('seconds', None)
        if kwargs:
            unexpected = next(iter(kwargs))
            raise TypeError(
                f"allocate_attachments() got an unexpected keyword "
                f"argument {unexpected!r}"
            )
        if time_limit is not None and time_limit < 0:
            raise ValueError('time_limit must be non-negative')
        deadline = None if time_limit is None else monotonic() + time_limit
        start = monotonic()
        _advance(state, deadline)
        state._time_spent += monotonic() - start
        return _build_result(state)

    if kwargs:
        if 'attachments' in kwargs and manifest is None:
            manifest = kwargs.pop('attachments')
        if 'dict_sizes' in kwargs and dictionary_sizes is None:
            dictionary_sizes = kwargs.pop('dict_sizes')
        if 'dictionary_bytes' in kwargs and dictionary_sizes is None:
            dictionary_sizes = kwargs.pop('dictionary_bytes')
        if 'reviewer_capacities' in kwargs and capacities is None:
            capacities = kwargs.pop('reviewer_capacities')
        if 'reviewer_order' in kwargs and reviewers is None:
            reviewers = kwargs.pop('reviewer_order')
        if 'budget' in kwargs:
            reassignment_budget = kwargs.pop('budget')
        if 'reassignment_limit' in kwargs:
            reassignment_budget = kwargs.pop('reassignment_limit')
        if 'reassignment_allowance' in kwargs:
            reassignment_budget = kwargs.pop('reassignment_allowance')
        if 'max_time' in kwargs and time_limit is None:
            time_limit = kwargs.pop('max_time')
        if 'timeout' in kwargs and time_limit is None:
            time_limit = kwargs.pop('timeout')
        if 'time_budget' in kwargs and time_limit is None:
            time_limit = kwargs.pop('time_budget')
        if 'seconds' in kwargs and time_limit is None:
            time_limit = kwargs.pop('seconds')
        if kwargs:
            unexpected = next(iter(kwargs))
            raise TypeError(
                f"allocate_attachments() got an unexpected keyword "
                f"argument {unexpected!r}"
            )

    if time_limit is not None and time_limit < 0:
        raise ValueError('time_limit must be non-negative')

    problem = _build_problem(
        manifest,
        dictionary_sizes,
        capacities,
        reassignment_budget,
        reviewers,
    )
    state = AttachmentAllocationState(problem)
    deadline = None if time_limit is None else monotonic() + time_limit
    start = monotonic()
    _advance(state, deadline)
    state._time_spent += monotonic() - start
    return _build_result(state)


class AttachmentAllocator:
    """Convenience wrapper around :func:`allocate_attachments`.

    The constructor stores the manifest and options.  Call :meth:`run` to
    start, and :meth:`resume` to continue a time-sliced run.
    """

    __slots__ = ('_args', '_kwargs', '_state')

    def __init__(
        self,
        manifest,
        dictionary_sizes,
        capacities,
        reassignment_budget=0,
        *,
        reviewers=None,
    ):
        self._args = (
            manifest,
            dictionary_sizes,
            capacities,
            reassignment_budget,
        )
        self._kwargs = {'reviewers': reviewers}
        self._state = None

    def run(self, time_limit=None):
        result = allocate_attachments(
            *self._args, time_limit=time_limit, **self._kwargs
        )
        self._state = result.state
        return result

    def resume(self, time_limit=None):
        if self._state is None:
            return self.run(time_limit=time_limit)
        result = allocate_attachments(state=self._state, time_limit=time_limit)
        self._state = result.state
        return result

    @property
    def state(self):
        return self._state


attachment_allocation = allocate_attachments
attachment_allocations = allocate_attachments
dispatch_attachments = allocate_attachments
schedule_attachments = allocate_attachments

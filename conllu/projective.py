import typing as T
from collections import defaultdict
from collections.abc import Mapping

from conllu.exceptions import ParseException
from conllu.models import Metadata, Token, TokenList

SentenceInput = T.Union[str, TokenList, T.Sequence[T.Mapping[str, T.Any]]]
ApprovalTable = T.Union[
    Mapping[T.Any, T.Any],
    T.Iterable[T.Tuple[T.Any, T.Any]],
    None,
]


class Edge(T.NamedTuple):
    """A basic dependency edge, written as (dependent, head)."""

    dependent: int
    head: int


class HeadChange(T.NamedTuple):
    """One basic HEAD rewrite, written as (dependent, old_head, new_head)."""

    dependent: int
    old_head: int
    new_head: int


class OriginalHeads(dict):
    """The original basic HEAD values, keyed by ordinary word id."""

    def __eq__(self, other: T.Any) -> bool:
        if isinstance(other, (list, tuple)):
            return list(self.items()) == list(other)
        return super().__eq__(other)

    __hash__ = None


class _ResultSequence(list):
    def __eq__(self, other: T.Any) -> bool:
        if isinstance(other, (list, tuple)):
            return list(self) == list(other)
        return super().__eq__(other)

    __hash__ = None


class ProjectivizationResult:
    """The outcome of building a reversible, projective training view.

    ``training`` is the projective copy on success and ``None`` when the
    approvals do not permit one. ``sentence`` always contains a usable
    sentence: the training copy on success, and the untouched original on
    failure. ``record`` contains every original basic HEAD value and can be
    passed to :func:`restore`. ``head_record`` and ``original_head_record``
    name the same mapping for callers that prefer an explicit label.
    """

    def __init__(
        self,
        original: TokenList,
        record: OriginalHeads,
        training: T.Optional[TokenList] = None,
        changes: T.Sequence[HeadChange] = (),
        blocking_edges: T.Sequence[Edge] = (),
    ):
        self.original = original
        self.record = record
        self.training = training
        self.changes = _ResultSequence(changes)
        self.blocking_edges = _ResultSequence(blocking_edges)

    @property
    def changes_list(self) -> T.List[HeadChange]:
        return _ResultSequence(self.changes)

    @property
    def blocking_edges_list(self) -> T.List[Edge]:
        return _ResultSequence(self.blocking_edges)

    @property
    def ok(self) -> bool:
        return self.training is not None

    @property
    def success(self) -> bool:
        return self.ok

    @property
    def blocked(self) -> bool:
        return not self.ok

    @property
    def feasible(self) -> bool:
        return self.ok

    @property
    def sentence(self) -> TokenList:
        return self.training if self.training is not None else self.original

    @property
    def training_copy(self) -> T.Optional[TokenList]:
        return self.training

    @property
    def original_sentence(self) -> TokenList:
        return self.original

    @property
    def training_view(self) -> T.Optional[TokenList]:
        return self.training

    @property
    def original_heads(self) -> OriginalHeads:
        return self.record

    @property
    def heads(self) -> OriginalHeads:
        return self.record

    @property
    def head_record(self) -> OriginalHeads:
        return self.record

    @property
    def original_head_record(self) -> OriginalHeads:
        return self.record

    @property
    def blockers(self) -> T.Tuple[Edge, ...]:
        return self.blocking_edges

    @property
    def blocking(self) -> T.Tuple[Edge, ...]:
        return self.blocking_edges

    @property
    def changed_original_heads(self) -> OriginalHeads:
        return OriginalHeads((change.dependent, change.old_head) for change in self.changes)

    def serialize(self) -> str:
        """Serialize the training copy, or the original when not feasible."""
        return self.sentence.serialize()

    to_conllu = serialize
    to_conllu_string = serialize

    def training_conllu(self) -> T.Optional[str]:
        return None if self.training is None else self.training.serialize()

    def original_conllu(self) -> str:
        return self.original.serialize()

    def blocking_edge_list(self) -> T.List[T.Tuple[int, int]]:
        return [(edge.dependent, edge.head) for edge in self.blocking_edges]

    def restore(self, sentence: T.Optional[SentenceInput] = None) -> TokenList:
        """Restore the original basic HEAD values in a parsed training copy."""
        if sentence is None:
            if self.training is None:
                return self.original.copy()
            sentence = self.training
        return restore(sentence, self.record)

    def to_dict(self) -> T.Dict[str, T.Any]:
        return {
            "training": self.training,
            "record": self.record,
            "changes": self.changes,
            "blocking_edges": self.blocking_edges,
        }

    as_dict = to_dict

    def keys(self) -> T.Tuple[str, ...]:
        return ("training", "record", "changes", "blocking_edges")

    def training_head_sequence(self) -> T.Optional[T.List[int]]:
        if self.training is None:
            return None
        return basic_head_sequence(self.training)

    def original_head_sequence(self) -> T.List[int]:
        return [self.record[token_id] for token_id in sorted(self.record)]

    def __iter__(self) -> T.Iterator[T.Any]:
        yield self.training
        yield self.record

    def __len__(self) -> int:
        return 2

    def __getitem__(self, key: T.Any) -> T.Any:
        if key in (0, "training", "training_view", "projectivized"):
            return self.training
        if key in (1, "record", "original_heads", "heads", "head_record", "original_head_record"):
            return self.record
        if key == "original":
            return self.original
        if key == "original_sentence":
            return self.original_sentence
        if key == "training_copy":
            return self.training_copy
        if key in ("sentence", "conllu"):
            return self.sentence
        if key in ("ok", "success", "feasible"):
            return self.ok
        if key in ("blocked",):
            return self.blocked
        if key in ("changes",):
            return self.changes
        if key in ("changes_list",):
            return self.changes_list
        if key in ("blocking_edges", "blockers", "blocking"):
            return self.blocking_edges
        if key in ("blocking_edges_list",):
            return self.blocking_edges_list
        if key in ("training_conllu", "training_serialized"):
            return self.training_conllu()
        if key in ("original_conllu",):
            return self.original_conllu()
        raise KeyError(key)

    def __repr__(self) -> str:
        if self.ok:
            changed = len(self.changes)
            return f"ProjectivizationResult<ok, changes={changed}, metadata={self.sentence.metadata!r}>"
        return f"ProjectivizationResult<blocked, blocking_edges={self.blocking_edges!r}>"


def projectivize(sentence: SentenceInput, approvals: ApprovalTable = None) -> ProjectivizationResult:
    """Build the minimum-change projective training copy of one sentence.

    ``approvals`` maps a word id to the original ancestor or ancestors that
    word may be reattached to, for example ``{3: [6], 4: [1]}``. Only approved
    original ancestors are considered. Roots keep their original HEAD.

    The copy is minimal first by the number of changed HEAD values. Ties are
    resolved by the total number of levels lifted along the original ancestor
    path, then by the complete new HEAD sequence in word order.
    """
    original = _coerce_sentence(sentence)
    ordinary = _ordinary_tokens(original)
    heads = _basic_heads(ordinary)
    order = _word_order(ordinary)
    _check_tree(order, heads)

    record = OriginalHeads((token_id, heads[token_id]) for token_id in order)
    depths = _depths(heads)
    candidates = _candidates(heads, approvals, depths)

    best = _best_projective_heads(order, heads, candidates, depths)
    if best is None:
        blockers = _blocking_edges(order, heads)
        return ProjectivizationResult(
            original=_clone(original),
            record=record,
            training=None,
            blocking_edges=blockers,
        )

    new_heads, changes = best
    training = _clone_with_heads(original, new_heads)
    return ProjectivizationResult(
        original=_clone(original),
        record=record,
        training=training,
        changes=changes,
    )


def training_view(sentence: SentenceInput, approvals: ApprovalTable = None) -> ProjectivizationResult:
    """Alias for :func:`projectivize`."""
    return projectivize(sentence, approvals)


projectivize_sentence = projectivize


def restore(sentence: SentenceInput, record: T.Any) -> TokenList:
    """Return a copy of ``sentence`` with the basic HEAD values from ``record``.

    ``record`` may be an :class:`OriginalHeads` mapping, a plain mapping, a
    sequence of ``(dependent, head)`` pairs, or a
    :class:`ProjectivizationResult`. Only basic HEAD values are changed; word
    order, roots, range rows, empty nodes and enhanced dependencies are kept.
    """
    if isinstance(record, ProjectivizationResult):
        record = record.record
    if isinstance(record, Mapping):
        items: T.Iterable[T.Tuple[T.Any, T.Any]] = record.items()
    elif isinstance(record, (list, tuple)):
        items = record
    else:
        raise TypeError("record must be a mapping or a sequence of (id, head) pairs")

    mapping: T.Dict[int, T.Any] = {}
    for raw_token_id, head in items:
        token_id = _coerce_int(raw_token_id)
        if token_id is not None:
            mapping[token_id] = head

    original = _coerce_sentence(sentence)
    restored = _clone(original)
    for token in restored:
        token_id = token.get("id")
        if isinstance(token_id, int) and not isinstance(token_id, bool) and token_id in mapping:
            token["head"] = mapping[token_id]
    return restored


restore_heads = restore


def is_projective(sentence: SentenceInput) -> bool:
    """Return whether every basic subtree is one contiguous word-order span."""
    original = _coerce_sentence(sentence)
    ordinary = _ordinary_tokens(original)
    heads = _basic_heads(ordinary)
    order = _word_order(ordinary)
    _check_tree(order, heads)
    return _is_projective(order, heads)


check_projectivity = is_projective


def basic_head_sequence(sentence: SentenceInput) -> T.List[int]:
    """Return the basic HEAD values of ordinary words in word order."""
    original = _coerce_sentence(sentence)
    ordinary = _ordinary_tokens(original)
    heads = _basic_heads(ordinary)
    return [heads[token_id] for token_id in _word_order(ordinary)]


head_sequence = basic_head_sequence


def non_projective_edges(sentence: SentenceInput) -> T.Tuple[Edge, ...]:
    """Return the basic edges that take part in a crossing, if any.

    If the tree is non-projective but has no crossing pair, the edge of each
    word whose subtree is not contiguous is returned instead.
    """
    original = _coerce_sentence(sentence)
    ordinary = _ordinary_tokens(original)
    heads = _basic_heads(ordinary)
    order = _word_order(ordinary)
    _check_tree(order, heads)
    return _blocking_edges(order, heads)


def _coerce_sentence(sentence: SentenceInput) -> TokenList:
    if isinstance(sentence, TokenList):
        return sentence
    if isinstance(sentence, str):
        from conllu import parse

        sentences = parse(sentence)
        if len(sentences) != 1:
            raise ParseException("Expected exactly one sentence")
        return sentences[0]
    if isinstance(sentence, (list, tuple)):
        return TokenList(sentence)
    raise TypeError("sentence must be CoNLL-U text, a TokenList, or a list of tokens")


def _coerce_int(value: T.Any) -> T.Optional[int]:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        try:
            return int(value)
        except ValueError:
            return None
    return None


def _ordinary_tokens(sentence: TokenList) -> T.List[Token]:
    tokens = []
    seen: T.Set[int] = set()
    for token in sentence:
        token_id = token.get("id")
        if isinstance(token_id, int) and not isinstance(token_id, bool) and token_id > 0:
            if token_id in seen:
                raise ParseException("Duplicate word id {}".format(token_id))
            seen.add(token_id)
            tokens.append(token)
    if not tokens:
        raise ParseException("Can't projectivize a sentence without ordinary words")
    return tokens


def _word_order(ordinary: T.Sequence[Token]) -> T.List[int]:
    return [token["id"] for token in ordinary]


def _basic_heads(ordinary: T.Sequence[Token]) -> T.Dict[int, int]:
    heads: T.Dict[int, int] = {}
    for token in ordinary:
        token_id = token["id"]
        head = token.get("head")
        if not isinstance(head, int) or isinstance(head, bool):
            raise ParseException("Word {} has no valid basic HEAD".format(token_id))
        heads[token_id] = head
    return heads


def _check_tree(order: T.Sequence[int], heads: T.Mapping[int, int]) -> None:
    if not any(head == 0 for head in heads.values()):
        raise ParseException("Found no root word")
    for token_id in order:
        head = heads[token_id]
        if head != 0 and head not in heads:
            raise ParseException("Word {} has unknown HEAD {}".format(token_id, head))
        seen = {token_id}
        current = head
        while current != 0:
            if current in seen:
                raise ParseException("Found cyclic dependency, can't projectivize")
            seen.add(current)
            current = heads[current]


def _depths(heads: T.Mapping[int, int]) -> T.Dict[int, int]:
    depths: T.Dict[int, int] = {0: 0}
    for token_id in heads:
        chain = []
        current = token_id
        while current not in depths:
            chain.append(current)
            current = heads[current]
        depth = depths[current]
        for node in reversed(chain):
            depth += 1
            depths[node] = depth
    return depths


def _ancestors(token_id: int, heads: T.Mapping[int, int]) -> T.List[int]:
    result = []
    current = heads[token_id]
    while current != 0:
        result.append(current)
        current = heads[current]
    result.append(0)
    return result


def _approval_items(approvals: ApprovalTable) -> T.Iterable[T.Tuple[T.Any, T.Any]]:
    if approvals is None:
        return ()
    if isinstance(approvals, Mapping):
        return approvals.items()
    return approvals


def _candidates(
    heads: T.Mapping[int, int],
    approvals: ApprovalTable,
    depths: T.Mapping[int, int],
) -> T.Dict[int, T.Tuple[int, ...]]:
    approved: T.Dict[int, T.List[T.Any]] = defaultdict(list)
    for raw_token_id, raw_heads in _approval_items(approvals):
        token_id = _coerce_int(raw_token_id)
        if token_id is None:
            continue
        if isinstance(raw_heads, Mapping):
            raw_heads = list(raw_heads)
        elif isinstance(raw_heads, (int, str)):
            raw_heads = [raw_heads]
        elif raw_heads is None:
            raw_heads = []
        approved[token_id].extend(raw_heads)

    candidates: T.Dict[int, T.Tuple[int, ...]] = {}
    for token_id, head in heads.items():
        if head == 0:
            continue
        ancestors = set(_ancestors(token_id, heads))
        options = []
        for raw_candidate in approved.get(token_id, ()):
            candidate = _coerce_int(raw_candidate)
            if candidate is None or candidate == head:
                continue
            if candidate == 0 or candidate not in ancestors:
                continue
            options.append(candidate)
        if options:
            candidates[token_id] = tuple(sorted(set(options), key=lambda value: (depths[value], value)))

    return candidates


def _children(order: T.Sequence[int], heads: T.Mapping[int, int]) -> T.Dict[int, T.List[int]]:
    children: T.Dict[int, T.List[int]] = defaultdict(list)
    for token_id in order:
        children[heads[token_id]].append(token_id)
    return children


def _subtree_ranges(
    order: T.Sequence[int],
    heads: T.Mapping[int, int],
) -> T.Dict[int, T.Tuple[int, int, int]]:
    positions = {token_id: index for index, token_id in enumerate(order)}
    children = _children(order, heads)
    remaining = {token_id: len(children[token_id]) for token_id in order}
    ranges: T.Dict[int, T.Tuple[int, int, int]] = {}
    queue = [token_id for token_id in order if remaining[token_id] == 0]
    index = 0
    while index < len(queue):
        token_id = queue[index]
        index += 1
        low = high = positions[token_id]
        count = 1
        for child in children[token_id]:
            child_low, child_high, child_count = ranges[child]
            low = min(low, child_low)
            high = max(high, child_high)
            count += child_count
        ranges[token_id] = (low, high, count)
        parent = heads[token_id]
        if parent != 0:
            remaining[parent] -= 1
            if remaining[parent] == 0:
                queue.append(parent)

    if len(ranges) != len(order):
        raise ParseException("Found cyclic dependency, can't projectivize")
    return ranges


def _is_projective(order: T.Sequence[int], heads: T.Mapping[int, int]) -> bool:
    ranges = _subtree_ranges(order, heads)
    return all(high - low + 1 == count for low, high, count in ranges.values())


def _crossing_edges(order: T.Sequence[int], heads: T.Mapping[int, int]) -> T.List[Edge]:
    positions = {token_id: index for index, token_id in enumerate(order)}
    edges = [
        (token_id, head)
        for token_id in order
        for head in (heads[token_id],)
        if head != 0
    ]
    crossings: T.Set[Edge] = set()
    for first_index, (first_dependent, first_head) in enumerate(edges):
        first_low, first_high = sorted((positions[first_head], positions[first_dependent]))
        for second_dependent, second_head in edges[first_index + 1:]:
            if first_dependent == second_dependent or first_head == second_head:
                continue
            second_low, second_high = sorted((positions[second_head], positions[second_dependent]))
            crosses = (
                first_low < second_low < first_high < second_high
                or second_low < first_low < second_high < first_high
            )
            if crosses:
                crossings.add(Edge(first_dependent, first_head))
                crossings.add(Edge(second_dependent, second_head))
    return sorted(crossings, key=lambda edge: (positions[edge.dependent], edge.dependent))


def _subtree_nodes(
    order: T.Sequence[int],
    heads: T.Mapping[int, int],
) -> T.Dict[int, T.List[int]]:
    children = _children(order, heads)
    remaining = {token_id: len(children[token_id]) for token_id in order}
    nodes: T.Dict[int, T.List[int]] = {}
    queue = [token_id for token_id in order if remaining[token_id] == 0]
    index = 0
    while index < len(queue):
        token_id = queue[index]
        index += 1
        descendants = [token_id]
        for child in children[token_id]:
            descendants.extend(nodes[child])
        nodes[token_id] = descendants
        parent = heads[token_id]
        if parent != 0:
            remaining[parent] -= 1
            if remaining[parent] == 0:
                queue.append(parent)
    return nodes


def _violating_subtrees(
    order: T.Sequence[int],
    heads: T.Mapping[int, int],
) -> T.List[T.Tuple[int, int, int, T.List[int]]]:
    ranges = _subtree_ranges(order, heads)
    nodes = _subtree_nodes(order, heads)
    violations = []
    for token_id in order:
        low, high, count = ranges[token_id]
        if high - low + 1 != count:
            violations.append((low, high, token_id, nodes[token_id]))
    return violations


def _blocking_edges(order: T.Sequence[int], heads: T.Mapping[int, int]) -> T.Tuple[Edge, ...]:
    crossings = _crossing_edges(order, heads)
    if crossings:
        return tuple(crossings)

    positions = {token_id: index for index, token_id in enumerate(order)}
    blockers: T.Set[Edge] = set()
    for low, high, _token_id, subtree in _violating_subtrees(order, heads):
        members = set(subtree)
        for token_id in order:
            head = heads[token_id]
            if token_id in members or head in members or low <= positions[token_id] <= high:
                if head != 0:
                    blockers.add(Edge(token_id, head))
    return tuple(sorted(blockers, key=lambda edge: (positions[edge.dependent], edge.dependent)))


def _best_projective_heads(
    order: T.Sequence[int],
    original: T.Mapping[int, int],
    candidates: T.Mapping[int, T.Tuple[int, ...]],
    depths: T.Mapping[int, int],
) -> T.Optional[T.Tuple[T.Dict[int, int], T.Tuple[HeadChange, ...]]]:
    tokens = list(order)
    count = len(tokens)
    allowed: T.Dict[int, T.FrozenSet[int]] = {}
    for token_id in tokens:
        if original[token_id] == 0:
            allowed[token_id] = frozenset((0,))
        else:
            allowed[token_id] = frozenset((original[token_id],) + candidates.get(token_id, ()))

    base = count + 2
    rank = {token_id: index for index, token_id in enumerate(sorted(tokens), start=1)}
    rank[0] = 0
    weights = [0] * (count + 1)
    weight = 1
    for position in range(count, 0, -1):
        weights[position] = weight
        weight *= base
    sequence_unit = weight
    max_lift = count * count
    lift_unit = sequence_unit
    change_unit = (max_lift + 1) * lift_unit
    infinity = (count + 2) * change_unit

    token_at = [0] + tokens

    def head_id(position: int) -> int:
        return 0 if position == 0 else tokens[position - 1]

    def edge_cost(head_position: int, dependent_position: int) -> int:
        if dependent_position == 0:
            return infinity
        dependent_id = tokens[dependent_position - 1]
        head = head_id(head_position)
        if head not in allowed[dependent_id]:
            return infinity
        change = 0 if head == original[dependent_id] else 1
        lift = depths[original[dependent_id]] - depths[head]
        digit = rank[head] * weights[dependent_position]
        return change * change_unit + lift * lift_unit + digit

    size = count + 1
    complete_left = [[0 if row == column else infinity for column in range(size)] for row in range(size)]
    complete_right = [[0 if row == column else infinity for column in range(size)] for row in range(size)]
    incomplete_right = [[infinity] * size for _ in range(size)]
    incomplete_left = [[infinity] * size for _ in range(size)]
    cl_split = [[-1] * size for _ in range(size)]
    cr_split = [[-1] * size for _ in range(size)]
    ir_split = [[-1] * size for _ in range(size)]
    il_split = [[-1] * size for _ in range(size)]

    for width in range(1, size):
        for start in range(0, size - width):
            end = start + width

            best = infinity
            best_split = -1
            for split in range(start, end):
                cost = complete_right[start][split] + complete_left[split + 1][end]
                if cost < best:
                    best = cost
                    best_split = split
            if best < infinity:
                cost = best + edge_cost(start, end)
                if cost < incomplete_right[start][end]:
                    incomplete_right[start][end] = cost
                    ir_split[start][end] = best_split
                cost = best + edge_cost(end, start)
                if cost < incomplete_left[start][end]:
                    incomplete_left[start][end] = cost
                    il_split[start][end] = best_split

            best = infinity
            best_split = -1
            for split in range(start, end):
                cost = complete_right[start][split] + incomplete_right[split][end]
                if cost < best:
                    best = cost
                    best_split = split
            complete_right[start][end] = best
            cr_split[start][end] = best_split

            best = infinity
            best_split = -1
            for split in range(start + 1, end + 1):
                cost = incomplete_left[start][split] + complete_left[split][end]
                if cost < best:
                    best = cost
                    best_split = split
            complete_left[start][end] = best
            cl_split[start][end] = best_split

    if complete_right[0][count] >= infinity:
        return None

    heads: T.Dict[int, int] = {}
    stack: T.List[T.Tuple[str, int, int]] = [("CR", 0, count)]
    while stack:
        kind, start, end = stack.pop()
        if start == end:
            continue
        if kind == "CR":
            split = cr_split[start][end]
            stack.append(("IR", split, end))
            stack.append(("CR", start, split))
        elif kind == "CL":
            split = cl_split[start][end]
            stack.append(("CL", split, end))
            stack.append(("IL", start, split))
        elif kind == "IR":
            split = ir_split[start][end]
            heads[token_at[end]] = head_id(start)
            stack.append(("CL", split + 1, end))
            stack.append(("CR", start, split))
        else:
            split = il_split[start][end]
            heads[token_at[start]] = head_id(end)
            stack.append(("CL", split + 1, end))
            stack.append(("CR", start, split))

    changes = tuple(
        HeadChange(token_id, original[token_id], heads[token_id])
        for token_id in tokens
        if heads[token_id] != original[token_id]
    )
    return heads, changes


def _clone(sentence: TokenList) -> TokenList:
    return TokenList(
        [Token(token) for token in sentence],
        Metadata(sentence.metadata),
        sentence.default_fields,
    )


def _clone_with_heads(sentence: TokenList, heads: T.Mapping[int, int]) -> TokenList:
    cloned = _clone(sentence)
    for token in cloned:
        token_id = token.get("id")
        if isinstance(token_id, int) and not isinstance(token_id, bool) and token_id in heads:
            token["head"] = heads[token_id]
    return cloned

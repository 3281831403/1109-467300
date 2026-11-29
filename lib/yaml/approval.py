
__all__ = ['ApprovalError', 'ApprovalPlan', 'plan_approved_serialization',
        'serialize_approved', 'ApprovalSerializer', 'ApprovalDumper',
        'SafeApprovalDumper']

import functools

from .error import YAMLError
from .events import *
from .nodes import *
from .emitter import Emitter
from .representer import Representer, SafeRepresenter
from .resolver import Resolver
from .serializer import Serializer


class ApprovalError(YAMLError):
    pass


class ApprovalPlan:
    """The reviewed publishing decision for one representation tree.

    order           the approved top-level column order (column key values)
    inversion_count inversions of ``order`` against the original column order
    body_paths      mapping ``rule_node -> path`` where each shared rule body
                    is expanded in the emitted document
    column_paths    original-order mapping ``column name -> path tuple``
    required_order  the ordering constraints the plan satisfies
    text            the serialized document, or None when a stream was used
    """

    def __init__(self, order, inversion_count, body_paths, column_paths,
            required_order, text=None):
        self.order = order
        self.inversion_count = inversion_count
        self.body_paths = body_paths
        self.column_paths = column_paths
        self.required_order = required_order
        self.text = text

    def __repr__(self):
        return ('ApprovalPlan(order=%r, inversion_count=%r, body_paths=%r)'
                % (self.order, self.inversion_count,
                   {_node_label(rule_node): _format_path(site)
                    for rule_node, site in self.body_paths.items()}))


# -----------------------------------------------------------------------------
# path helpers
# -----------------------------------------------------------------------------

def _scalar_value(node):
    if isinstance(node, ScalarNode):
        return node.value
    return None


def _mapping_value(mapping, segment):
    for key_node, value_node in mapping.value:
        if isinstance(key_node, ScalarNode) and key_node.value == segment:
            return value_node
    return None


def _walk_path(root, path):
    node = root
    for segment in path:
        if isinstance(node, MappingNode):
            node = _mapping_value(node, segment)
        elif isinstance(node, SequenceNode) and isinstance(segment, int):
            node = node.value[segment]
        else:
            return None
        if node is None:
            return None
    return node


def _normalize_path(path):
    if isinstance(path, str):
        return tuple(part for part in path.split('.') if part)
    return tuple(path)


def _format_path(path):
    if not path:
        return '<root>'
    parts = []
    for segment in path:
        if isinstance(segment, int):
            parts.append('[%d]' % segment)
        elif not parts:
            parts.append(str(segment))
        else:
            parts.append('.%s' % segment)
    return ''.join(parts)


def _node_label(node):
    if isinstance(node, ScalarNode):
        return node.value
    return getattr(node, 'tag', node.__class__.__name__)


# -----------------------------------------------------------------------------
# document analysis
# -----------------------------------------------------------------------------

def _collect_columns(root):
    if not isinstance(root, MappingNode):
        raise ApprovalError(
                "approved serialization requires a mapping of top-level columns")
    columns = []
    index = {}
    for key_node, value_node in root.value:
        name = _scalar_value(key_node)
        if name is None:
            raise ApprovalError("top-level column keys must be scalar nodes")
        if name in index:
            raise ApprovalError("duplicate top-level column %r" % name)
        index[name] = len(columns)
        columns.append((name, value_node))
    return columns, index


def _column_dfs(column_name, column_node):
    """DFS of one column following object identity, mirroring the serializer.

    Yields ``(full_path, node, depth_first_index)`` for value positions.
    Mapping keys are visited but carry no path. The result is independent of
    any anchor/alias distinction: after composing, an alias is just another
    reference to the same node.
    """
    seen = set()
    stack = [((), column_node)]
    while stack:
        sub_path, node = stack.pop()
        if id(node) in seen:
            continue
        seen.add(id(node))
        if sub_path is not None:
            yield (column_name,) + sub_path, node
        if isinstance(node, MappingNode):
            children = []
            for key_node, value_node in node.value:
                key_name = _scalar_value(key_node)
                if sub_path is None or key_name is None:
                    value_path = None
                else:
                    value_path = sub_path + (key_name,)
                children.append((value_path, value_node))
            for child in reversed(children):
                stack.append(child)
        elif isinstance(node, SequenceNode):
            for item_index in range(len(node.value) - 1, -1, -1):
                child_path = (sub_path + (item_index,)
                        if sub_path is not None else None)
                stack.append((child_path, node.value[item_index]))


def _has_ordering_cycle(constraints):
    graph = {}
    incoming = {}
    for before, after in constraints:
        graph.setdefault(before, set()).add(after)
        graph.setdefault(after, set())
        incoming.setdefault(after, set()).add(before)
        incoming.setdefault(before, set())
    queue = [name for name, owners in incoming.items() if not owners]
    seen = set()
    while queue:
        name = queue.pop()
        if name in seen:
            continue
        seen.add(name)
        for follower in graph[name]:
            incoming[follower].discard(name)
            if not incoming[follower]:
                queue.append(follower)
    cycled = sorted(name for name in graph if name not in seen)
    return cycled or None


# -----------------------------------------------------------------------------
# planning
# -----------------------------------------------------------------------------

_INF = 10 ** 9


def plan_approved_serialization(node, body_sites, required_order=()):
    """Choose the approved column order and rule body positions.

    ``body_sites`` maps a shared rule (a node, or its definition path in the
    original document such as ``"A.r.q"``) to one or more positions where its
    full body is allowed to be expanded, each a path like ``"B.r.q"``.
    ``required_order`` is a sequence of ``(before, after)`` column pairs.

    Anchor placement follows the serializer exactly: with the chosen column
    order, the graph is walked depth first and the first occurrence of every
    shared node carries its body, later occurrences being aliases whose
    subtrees are not written there. Each designated rule therefore expands
    exactly once, at its first occurrence through direct edges of the
    actually written document.
    """
    columns, column_index = _collect_columns(node)
    positions = dict((name, index) for index, (name, _) in enumerate(columns))

    constraints = _normalize_required_order(required_order, column_index)
    cycle = _has_ordering_cycle(constraints)
    if cycle is not None:
        raise ApprovalError(
                "the required column order is circular; columns %r cannot be "
                "lined up" % (cycle,))

    rule_sites = _normalize_body_sites(body_sites, node, column_index)
    rule_ids = [id(rule_node) for rule_node, _ in rule_sites]
    site_sets = dict((id(rule_node), set(sites))
            for rule_node, sites in rule_sites)

    # Local first-occurrence path of every node reached inside each column,
    # and the set of node ids each column reaches on its own.
    column_entries = {}
    column_root = dict(columns)
    occurrence_columns = {}
    for column_name, column_node in columns:
        entries = []
        firsts = {}
        for full_path, occurrence in _column_dfs(column_name, column_node):
            entries.append((full_path, occurrence))
            if id(occurrence) not in firsts:
                firsts[id(occurrence)] = full_path
            occurrence_columns.setdefault(id(occurrence), set()).add(
                    column_name)
        column_entries[column_name] = (entries, firsts)

    for rule_node, sites in rule_sites:
        rule_id = id(rule_node)
        owners = occurrence_columns.get(rule_id, set())
        if not owners:
            raise ApprovalError(
                    "the registered rule never occurs through a direct edge; "
                    "it has no position where a body could be written")
        for site in sites:
            local_first = column_entries[site[0]][1].get(rule_id)
            if local_first != site:
                raise ApprovalError(
                        "body position %s is not where that rule is first "
                        "written in column %s; the body there would be an "
                        "alias subtree"
                        % (_format_path(site), site[0]))

    # Shared nodes reached by the columns involved: simulating a column only
    # needs to remember which of these have already been defined.
    constrained_names = set()
    for before, after in constraints:
        constrained_names.add(before)
        constrained_names.add(after)
    involved = set(constrained_names)
    for rule_node, _ in rule_sites:
        involved.update(occurrence_columns[id(rule_node)])
    special = [name for name, _ in columns if name in involved]
    ordinary = [name for name, _ in columns if name not in involved]

    shared_ids = set(node_id for node_id, owners
            in occurrence_columns.items() if len(owners) > 1)
    tracked = set(rule_ids)
    for column_name in special:
        for _, occurrence in column_entries[column_name][0]:
            if id(occurrence) in shared_ids:
                tracked.add(id(occurrence))
    tracked = sorted(tracked)
    track_bit = dict((node_id, 1 << index)
            for index, node_id in enumerate(tracked))
    rule_bit = dict((rule_id, track_bit[rule_id]) for rule_id in rule_ids)

    def enter_column(column_name, seen_mask):
        """Simulate the serializer walking one column.

        Returns ``(new_seen_mask, first_paths)`` where ``first_paths`` maps a
        designated rule to its written path when the rule is defined here.
        Nodes already defined are emitted as aliases and never descended.
        """
        first_paths = {}
        local_seen = set()
        for full_path, current in _column_dfs(
                column_name, column_root[column_name]):
            current_id = id(current)
            if current_id in local_seen:
                continue
            local_seen.add(current_id)
            if seen_mask & track_bit.get(current_id, 0):
                continue
            seen_mask |= track_bit.get(current_id, 0)
            if current_id in rule_bit and current_id not in first_paths:
                first_paths[current_id] = full_path
        return seen_mask, first_paths

    bits = dict((name, 1 << index) for index, name in enumerate(special))
    full_mask = (1 << len(special)) - 1

    specials_before = dict((name, sum(1 for other in special
            if positions[other] < positions[name])) for name in special)
    ordinary_before = dict((name, sum(1 for other in ordinary
            if positions[other] < positions[name])) for name in special)
    special_before_ordinary = [sum(1 for other in special
            if positions[other] < positions[name]) for name in ordinary]

    constraints_after = {}
    for before, after in constraints:
        constraints_after.setdefault(after, set()).add(before)

    def special_allowed(mask, name):
        for owner in constraints_after.get(name, ()):
            if not (mask & bits[owner]):
                return False
        return True

    def placement_accepted(seen_mask, column_name):
        new_seen, first_paths = enter_column(column_name, seen_mask)
        if not _sites_allowed(first_paths, site_sets):
            return None
        return new_seen

    def placed_specials_before(mask, name):
        count = 0
        for index, other in enumerate(special):
            if mask & (1 << index) and positions[other] < positions[name]:
                count += 1
        return count

    @functools.lru_cache(maxsize=None)
    def best_cost(mask, seen_mask, ordinary_done):
        if mask == full_mask:
            return 0
        best = None
        if ordinary_done < len(ordinary):
            name = ordinary[ordinary_done]
            tail = best_cost(mask, seen_mask, ordinary_done + 1)
            if tail < _INF:
                added = (special_before_ordinary[ordinary_done]
                        - placed_specials_before(mask, name))
                best = added + tail
        for name in special:
            bit = bits[name]
            if mask & bit or not special_allowed(mask, name):
                continue
            new_seen = placement_accepted(seen_mask, name)
            if new_seen is None:
                continue
            tail = best_cost(mask | bit, new_seen, ordinary_done)
            if tail >= _INF:
                continue
            added = (specials_before[name]
                    - placed_specials_before(mask, name)
                    + max(ordinary_before[name] - ordinary_done, 0))
            cost = added + tail
            if best is None or cost < best:
                best = cost
        if best is None:
            return _INF
        return best

    if best_cost(0, 0, 0) >= _INF:
        raise ApprovalError(_conflict_message(
                rule_sites, occurrence_columns, column_entries, constraints))

    # Greedy reconstruction: at every step take the originally earliest column
    # that still reaches an optimum, which is exactly the lexicographic rule.
    mask = 0
    seen_mask = 0
    ordinary_done = 0
    order = []
    body_paths = {}
    remaining = best_cost(0, 0, 0)
    while mask != full_mask or ordinary_done < len(ordinary):
        candidates = []
        if ordinary_done < len(ordinary):
            candidates.append(ordinary[ordinary_done])
        for name in special:
            if not (mask & bits[name]) and special_allowed(mask, name):
                candidates.append(name)
        candidates.sort(key=lambda name: positions[name])
        for name in candidates:
            if name in bits:
                new_seen, first_paths = enter_column(name, seen_mask)
                if not _sites_allowed(first_paths, site_sets):
                    continue
                added = (specials_before[name]
                        - placed_specials_before(mask, name)
                        + max(ordinary_before[name] - ordinary_done, 0))
                next_mask, next_seen, next_done = (
                        mask | bits[name], new_seen, ordinary_done)
            else:
                added = (special_before_ordinary[ordinary_done]
                        - placed_specials_before(mask, name))
                next_mask, next_seen, next_done = (
                        mask, seen_mask, ordinary_done + 1)
            if added + best_cost(next_mask, next_seen, next_done) != remaining:
                continue
            order.append(name)
            remaining -= added
            mask, seen_mask, ordinary_done = next_mask, next_seen, next_done
            if name in bits:
                for rule_id, written_path in first_paths.items():
                    body_paths.setdefault(rule_id, written_path)
            break
        else:  # pragma: no cover - best_cost already proved feasibility
            raise ApprovalError("internal error while rebuilding the order")

    rule_by_id = dict((id(rule_node), rule_node)
            for rule_node, _ in rule_sites)
    body_by_node = dict((rule_by_id[rule_id], path)
            for rule_id, path in body_paths.items())
    column_paths = dict((name, (name,)) for name, _ in columns)
    return ApprovalPlan(order, best_cost(0, 0, 0), body_by_node, column_paths,
            constraints)


def _sites_allowed(first_paths, site_sets):
    for rule_id, written_path in first_paths.items():
        if written_path not in site_sets[rule_id]:
            return False
    return True


def _normalize_body_sites(body_sites, root, column_index):
    normalized = []
    for rule_ref, sites in body_sites.items():
        if isinstance(rule_ref, Node):
            rule_node = rule_ref
        else:
            rule_path = _normalize_path(rule_ref)
            rule_node = _walk_path(root, rule_path)
            if rule_node is None:
                raise ApprovalError(
                        "rule reference %r does not match a node in the "
                        "document" % _format_path(rule_path))
        if isinstance(sites, (str, int, tuple)):
            sites = (sites,)
        full_sites = []
        for site in sites:
            site_path = _normalize_path(site)
            if not site_path:
                raise ApprovalError("a body position must name a column")
            if site_path[0] not in column_index:
                raise ApprovalError(
                        "body position %r names an unknown column"
                        % _format_path(site_path))
            if _walk_path(root, site_path) is not rule_node:
                raise ApprovalError(
                        "body position %s does not point at the rule it was "
                        "registered for" % _format_path(site_path))
            full_sites.append(site_path)
        if not full_sites:
            raise ApprovalError("rule %r has no permitted body position"
                    % (rule_node,))
        normalized.append((rule_node, tuple(full_sites)))
    return normalized


def _normalize_required_order(required_order, column_index):
    constraints = []
    for pair in required_order:
        try:
            before, after = pair
        except (TypeError, ValueError):
            raise ApprovalError(
                    "ordering constraint %r must be a (before, after) pair"
                    % (pair,))
        if before not in column_index or after not in column_index:
            raise ApprovalError(
                    "ordering constraint %r names an unknown column" % (pair,))
        if before == after:
            raise ApprovalError(
                    "ordering constraint %r references one column twice"
                    % (pair,))
        constraints.append((before, after))
    return constraints


def _conflict_message(rule_sites, occurrence_columns, column_entries,
        constraints):
    blocked = []
    for rule_node, sites in rule_sites:
        rule_id = id(rule_node)
        viable = False
        for site in sites:
            demands = [(site[0], other)
                    for other in occurrence_columns[rule_id]
                    if other != site[0]]
            if _has_ordering_cycle(list(constraints) + demands) is None:
                viable = True
                break
        if not viable:
            blocked.append((rule_node, sites))
    ordering = ", ".join("%s before %s" % pair for pair in constraints)
    if not blocked:
        return ("no approved column order satisfies the review conditions; "
                "the required column order %s cannot be combined with the "
                "permitted body positions" % ordering)
    pieces = []
    for rule_node, sites in blocked:
        origin = None
        for column_name, (_, firsts) in column_entries.items():
            if id(rule_node) in firsts:
                origin = firsts[id(rule_node)]
                break
        pieces.append(
                "the rule defined at %s can only expand its body at %s"
                % (_format_path(origin),
                   ", ".join(_format_path(site) for site in sites)))
    return ("cannot produce an approved draft: %s; these conditions cannot "
            "be combined with the required column order %s"
            % ("; ".join(pieces), ordering))


# -----------------------------------------------------------------------------
# serialization
# -----------------------------------------------------------------------------

class ApprovalSerializer(Serializer):
    """Serializer emitting one document under a reviewed :class:`ApprovalPlan`.

    The node graph is never copied or rebuilt: the reordered top-level mapping
    is the only structural change, so reloading the emitted document keeps
    every reference bound to the same rule object, including a rule's self
    references.
    """

    def __init__(self, approval_plan=None, **kwds):
        super().__init__(**kwds)
        self.approval_plan = approval_plan
        self.approval_root_order = (list(approval_plan.order)
                if approval_plan is not None else None)
        self.approval_root_id = None

    def serialize(self, node):
        self.approval_root_id = id(node)
        try:
            super().serialize(node)
        finally:
            self.approval_root_id = None

    def _approval_items(self, mapping_node):
        if (self.approval_root_order is not None
                and id(mapping_node) == self.approval_root_id):
            by_key = dict((key_node.value, (key_node, value_node))
                    for key_node, value_node in mapping_node.value
                    if isinstance(key_node, ScalarNode))
            if set(by_key) == set(self.approval_root_order):
                return [by_key[name] for name in self.approval_root_order]
        return mapping_node.value

    def anchor_node(self, node):
        if node in self.anchors:
            if self.anchors[node] is None:
                self.anchors[node] = self.generate_anchor(node)
            return
        self.anchors[node] = None
        if isinstance(node, SequenceNode):
            for item in node.value:
                self.anchor_node(item)
        elif isinstance(node, MappingNode):
            for key, value in self._approval_items(node):
                self.anchor_node(key)
                self.anchor_node(value)

    def serialize_node(self, node, parent, index):
        alias = self.anchors[node]
        if node in self.serialized_nodes:
            self.emit(AliasEvent(alias))
            return
        self.serialized_nodes[node] = True
        self.descend_resolver(parent, index)
        if isinstance(node, ScalarNode):
            detected_tag = self.resolve(ScalarNode, node.value, (True, False))
            default_tag = self.resolve(ScalarNode, node.value, (False, True))
            implicit = (node.tag == detected_tag), (node.tag == default_tag)
            self.emit(ScalarEvent(alias, node.tag, implicit, node.value,
                    style=node.style))
        elif isinstance(node, SequenceNode):
            implicit = (node.tag
                        == self.resolve(SequenceNode, node.value, True))
            self.emit(SequenceStartEvent(alias, node.tag, implicit,
                    flow_style=node.flow_style))
            item_index = 0
            for item in node.value:
                self.serialize_node(item, node, item_index)
                item_index += 1
            self.emit(SequenceEndEvent())
        elif isinstance(node, MappingNode):
            implicit = (node.tag
                        == self.resolve(MappingNode, node.value, True))
            self.emit(MappingStartEvent(alias, node.tag, implicit,
                    flow_style=node.flow_style))
            for key, value in self._approval_items(node):
                self.serialize_node(key, node, None)
                self.serialize_node(value, node, key)
            self.emit(MappingEndEvent())
        self.ascend_resolver()


class ApprovalDumper(Emitter, ApprovalSerializer, Representer, Resolver):

    def __init__(self, stream, approval_plan=None, default_style=None,
            default_flow_style=False, canonical=None, indent=None,
            width=None, allow_unicode=None, line_break=None,
            encoding=None, explicit_start=None, explicit_end=None,
            version=None, tags=None, sort_keys=True):
        Emitter.__init__(self, stream, canonical=canonical, indent=indent,
                width=width, allow_unicode=allow_unicode,
                line_break=line_break)
        ApprovalSerializer.__init__(self, approval_plan=approval_plan,
                encoding=encoding, explicit_start=explicit_start,
                explicit_end=explicit_end, version=version, tags=tags)
        Representer.__init__(self, default_style=default_style,
                default_flow_style=default_flow_style, sort_keys=sort_keys)
        Resolver.__init__(self)


class SafeApprovalDumper(Emitter, ApprovalSerializer, SafeRepresenter,
        Resolver):

    def __init__(self, stream, approval_plan=None, default_style=None,
            default_flow_style=False, canonical=None, indent=None,
            width=None, allow_unicode=None, line_break=None,
            encoding=None, explicit_start=None, explicit_end=None,
            version=None, tags=None, sort_keys=True):
        Emitter.__init__(self, stream, canonical=canonical, indent=indent,
                width=width, allow_unicode=allow_unicode,
                line_break=line_break)
        ApprovalSerializer.__init__(self, approval_plan=approval_plan,
                encoding=encoding, explicit_start=explicit_start,
                explicit_end=explicit_end, version=version, tags=tags)
        SafeRepresenter.__init__(self, default_style=default_style,
                default_flow_style=default_flow_style, sort_keys=sort_keys)
        Resolver.__init__(self)


def serialize_approved(node, body_sites, required_order=(), stream=None,
        Dumper=ApprovalDumper, **kwds):
    """Plan and serialize one representation tree for review and ingestion.

    Returns the :class:`ApprovalPlan`; when ``stream`` is None the produced
    YAML text is also attached as ``plan.text``.
    """
    import io
    plan = plan_approved_serialization(node, body_sites, required_order)
    owns_stream = stream is None
    if owns_stream:
        stream = io.StringIO()
    dumper = Dumper(stream, approval_plan=plan, **kwds)
    try:
        dumper.open()
        dumper.serialize(node)
        dumper.close()
    finally:
        dumper.dispose()
    if owns_stream:
        plan.text = stream.getvalue()
    return plan

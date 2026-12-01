# -*- coding: utf-8 -*-
"""
Constrained Louvain community detection.

This module extends :mod:`community.community_louvain` with two kinds of
pairwise constraints coming from archive merge orders:

* ``must_link`` pairs: devices that must always end up in the same community.
  They are fused into one atomic block *before* the Louvain optimization, so
  they can never be split, not even temporarily during a pass.
* ``cannot_link`` pairs: devices that can never share a community. Every
  candidate single-block move is checked against the full membership of the
  target community, so a rule is never hidden because a community is
  represented by another member of the same block.

Edge weights are always kept on the original total-weight basis: fusing blocks
sums the weights of their links, edges are never deleted or negated to enforce
a constraint.

The dendrogram returned here differs from
:func:`community.community_louvain.generate_dendrogram`: every entry is already
a partition of the *original graph nodes*, which lets callers inspect each
Louvain level directly instead of only seeing a split-up result at export time.
"""
from __future__ import print_function

import networkx as nx

from .community_louvain import (
    __MIN,
    __insert,
    __neighcom,
    __randomize,
    __remove,
    __renumber,
    __modularity,
    check_random_state,
    induced_graph,
    modularity,
)
from .community_status import Status

__all__ = [
    "ConstraintConflict",
    "build_constraints",
    "build_representative_graph",
    "constrained_best_partition",
    "constrained_dendrogram",
    "level_partition",
    "level_modularity",
    "legal_improving_moves",
]


class ConstraintConflict(ValueError):
    """Raised when a cannot-link rule falls inside one must-link component.

    Attributes
    ----------
    conflicts : list of tuples
        The concrete cannot-link pairs (as given by the caller) whose two
        endpoints are forced together by the must-link constraints.
    """

    def __init__(self, conflicts):
        self.conflicts = list(conflicts)
        message = (
            "cannot-link constraints contradict must-link components for the "
            "following pairs: {0}".format(self.conflicts)
        )
        super(ConstraintConflict, self).__init__(message)


class _DSU(object):
    """Minimal deterministic union-find structure."""

    def __init__(self, items):
        self.parent = dict((item, item) for item in items)

    def find(self, item):
        root = item
        while self.parent[root] != root:
            root = self.parent[root]
        while self.parent[item] != item:
            parent = self.parent[item]
            self.parent[item] = root
            item = parent
        return root

    def union(self, first, second):
        root_first = self.find(first)
        root_second = self.find(second)
        if root_first != root_second:
            self.parent[root_second] = root_first


def _as_pair_list(pairs, name):
    if pairs is None:
        return []
    normalized = []
    for pair in pairs:
        if len(pair) != 2:
            raise ValueError("{0} entries must be pairs, got {1!r}".format(name, pair))
        normalized.append((pair[0], pair[1]))
    return normalized


def _check_nodes(graph, pairs, name):
    nodes = set(graph.nodes())
    for first, second in pairs:
        if first not in nodes or second not in nodes:
            raise ValueError(
                "{0} pair ({1!r}, {2!r}) references a node missing from the "
                "graph".format(name, first, second)
            )


def build_constraints(graph, must_link=None, cannot_link=None):
    """Compile pairwise constraints into atomic blocks and forbidden pairs.

    Parameters
    ----------
    graph : networkx.Graph
        the original graph
    must_link : iterable of pairs, optional
        nodes that must always belong to the same community
    cannot_link : iterable of pairs, optional
        nodes that must never belong to the same community

    Returns
    -------
    node2block : dict
        mapping of every original node to its block identifier
    blocks : list
        block identifiers, in a deterministic order
    forbidden_pairs : set of frozenset
        cannot-link rules expressed on block identifiers (rules inside one
        block are reported as conflicts instead)

    Raises
    ------
    ConstraintConflict
        if a cannot-link pair is already forced together by the must-links
    """
    must_link = _as_pair_list(must_link, "must_link")
    cannot_link = _as_pair_list(cannot_link, "cannot_link")
    _check_nodes(graph, must_link, "must_link")
    _check_nodes(graph, cannot_link, "cannot_link")

    dsu = _DSU(graph.nodes())
    for first, second in must_link:
        dsu.union(first, second)

    node2block = dict((node, dsu.find(node)) for node in graph.nodes())
    blocks = []
    seen = set()
    for node in graph.nodes():
        block = node2block[node]
        if block not in seen:
            seen.add(block)
            blocks.append(block)

    conflicts = []
    seen_conflicts = set()
    forbidden_pairs = set()
    for first, second in cannot_link:
        block_first = node2block[first]
        block_second = node2block[second]
        if block_first == block_second:
            key = frozenset((first, second))
            if key not in seen_conflicts:
                seen_conflicts.add(key)
                conflicts.append((first, second))
        else:
            forbidden_pairs.add(frozenset((block_first, block_second)))

    if conflicts:
        raise ConstraintConflict(conflicts)

    return node2block, blocks, forbidden_pairs


def build_representative_graph(graph, node2block, blocks, weight="weight"):
    """Fuse must-link blocks into one weighted representative graph.

    The total edge weight is preserved: links between blocks are summed, and
    links inside a block become self loops. No edge is dropped or negated.
    """
    representative = nx.Graph()
    representative.add_nodes_from(blocks)
    for first, second, data in graph.edges(data=True):
        edge_weight = data.get(weight, 1)
        if edge_weight < 0:
            raise ValueError("negative edge weights are not supported")
        block_first = node2block[first]
        block_second = node2block[second]
        if representative.has_edge(block_first, block_second):
            current = representative[block_first][block_second][weight]
            representative[block_first][block_second][weight] = current + edge_weight
        else:
            representative.add_edge(
                block_first, block_second, **{weight: edge_weight}
            )
    return representative


def _forbidden_by_node(forbidden_pairs):
    mapping = {}
    for pair in forbidden_pairs:
        first, second = tuple(pair)
        mapping.setdefault(first, set()).add(second)
        mapping.setdefault(second, set()).add(first)
    return mapping


def _lift_forbidden(forbidden_pairs, node2com):
    """Re-express block-level rules using the labels of the next graph level."""
    lifted = set()
    for pair in forbidden_pairs:
        first, second = tuple(pair)
        com_first = node2com[first]
        com_second = node2com[second]
        if com_first == com_second:
            raise ConstraintConflict(
                [(first, second)]
            )
        lifted.add(frozenset((com_first, com_second)))
    return lifted


def _community_members(node2com):
    """Map each community label to the set of super-nodes it contains."""
    members = {}
    for node, com in node2com.items():
        members.setdefault(com, set()).add(node)
    return members


def _validate_block_partition(block_partition, forbidden_pairs, block2nodes):
    """Fail early with the concrete pair if an input partition violates a rule."""
    conflicts = []
    for pair in forbidden_pairs:
        first, second = tuple(pair)
        if block_partition[first] == block_partition[second]:
            conflicts.append((block2nodes[first][0], block2nodes[second][0]))
    if conflicts:
        raise ConstraintConflict(conflicts)


def _one_level_constrained(graph, status, weight_key, resolution,
                           random_state, forbidden_pairs):
    """One Louvain pass where only legal single-block moves are considered.

    A cannot-link rule is checked against the *full member set* of the target
    community: a community whose representative changed after a merge still
    carries every block it absorbed, so no rule can be hidden behind a
    representative that does not contain the forbidden device.
    """
    modified = True
    cur_mod = __modularity(status, resolution)
    new_mod = cur_mod
    forbidden = _forbidden_by_node(forbidden_pairs)
    members = _community_members(status.node2com)

    while modified:
        cur_mod = new_mod
        modified = False

        for node in __randomize(list(graph.nodes()), random_state):
            com_node = status.node2com[node]
            node_forbidden = forbidden.get(node, set())
            degc_totw = status.gdegrees.get(node, 0.) / (status.total_weight * 2.)
            neigh_communities = __neighcom(node, graph, status, weight_key)
            remove_cost = - neigh_communities.get(com_node, 0) + resolution * (
                status.degrees.get(com_node, 0.) - status.gdegrees.get(node, 0.)
            ) * degc_totw
            __remove(node, com_node,
                     neigh_communities.get(com_node, 0.), status)
            members[com_node].discard(node)
            best_com = com_node
            best_increase = 0
            for com, dnc in __randomize(list(neigh_communities.items()),
                                        random_state):
                if node_forbidden & members.get(com, set()):
                    continue
                incr = remove_cost + dnc - \
                    resolution * status.degrees.get(com, 0.) * degc_totw
                if incr > best_increase:
                    best_increase = incr
                    best_com = com
            __insert(node, best_com,
                     neigh_communities.get(best_com, 0.), status)
            members.setdefault(best_com, set()).add(node)
            if best_com != com_node:
                modified = True
        new_mod = __modularity(status, resolution)
        if new_mod - cur_mod < __MIN:
            break


def _block_init_partition(partition, node2block, blocks):
    """Translate an original-node initial partition to block level."""
    if partition is None:
        return None
    block_labels = {}
    for node, block in node2block.items():
        label = partition[node]
        if block in block_labels and block_labels[block] != label:
            raise ValueError(
                "initial partition splits must-link block {0!r}".format(block)
            )
        block_labels[block] = label
    return dict((block, block_labels[block]) for block in blocks)


def _run_louvain_phases(representative, node2block, original_nodes,
                        forbidden_pairs, weight, resolution,
                        random_state, block_init):
    """Standard multi-phase Louvain on the block representative graph.

    Returns a dendrogram expressed on the original nodes and the final
    block-level partition. Coarsening only moves super-nodes, so the final
    partition may still admit fine-grained single-block moves; callers refine
    it separately.
    """
    current_graph = representative
    status = Status()
    status.init(current_graph, weight, block_init)
    node2super = dict(node2block)
    level_forbidden = set(forbidden_pairs)
    block2nodes = {}
    for node, block in node2block.items():
        block2nodes.setdefault(block, []).append(node)

    dendrogram = []
    _one_level_constrained(current_graph, status, weight, resolution,
                           random_state, level_forbidden)
    mod = __modularity(status, resolution)
    com_partition = __renumber(status.node2com)
    dendrogram.append(dict((node, com_partition[node2super[node]])
                           for node in original_nodes))

    while True:
        current_graph = induced_graph(com_partition, current_graph, weight)
        level_forbidden = _lift_forbidden(level_forbidden, com_partition)
        node2super = dict((node, com_partition[node2super[node]])
                          for node in original_nodes)
        status = Status()
        status.init(current_graph, weight)

        _one_level_constrained(current_graph, status, weight, resolution,
                               random_state, level_forbidden)
        new_mod = __modularity(status, resolution)
        if new_mod - mod < __MIN:
            break
        mod = new_mod
        com_partition = __renumber(status.node2com)
        dendrogram.append(dict((node, com_partition[node2super[node]])
                               for node in original_nodes))

    top_partition = dendrogram[-1]
    final_block_partition = dict(
        (block, top_partition[block_nodes[0]])
        for block, block_nodes in block2nodes.items()
    )
    return dendrogram, final_block_partition


def _canonical_partition(partition):
    """Relabel communities by first-node appearance for label-free comparison."""
    remap = {}
    next_label = 0
    canonical = {}
    for node, com in partition.items():
        if com not in remap:
            remap[com] = next_label
            next_label += 1
        canonical[node] = remap[com]
    return canonical


def _same_partition(first, second):
    """Compare two label assignments up to community renumbering."""
    return _canonical_partition(first) == _canonical_partition(second)


def constrained_dendrogram(graph,
                           must_link=None,
                           cannot_link=None,
                           partition=None,
                           weight='weight',
                           resolution=1.,
                           random_state=None):
    """Compute every Louvain level under must-link / cannot-link constraints.

    Parameters
    ----------
    graph : networkx.Graph
        the graph to decompose (only undirected graphs are supported)
    must_link : iterable of pairs, optional
        nodes forced to stay in the same community
    cannot_link : iterable of pairs, optional
        nodes forbidden from sharing a community
    partition : dict, optional
        an initial partition of the original nodes; it must not split a
        must-link block
    weight : str, optional
        edge attribute to use as weight, defaults to ``'weight'``
    resolution : float, optional
        Louvain resolution parameter, defaults to 1.
    random_state : int, numpy.random.RandomState or None, optional
        seed controlling node evaluation order; a fixed value makes the full
        sequence of level partitions reproducible

    Returns
    -------
    dendrogram : list of dict
        one partition of the original graph nodes per Louvain level; level 0
        holds the smallest communities and later levels coarser ones. Every
        level already satisfies all constraints, so conflicting nodes never
        have to be split apart only at export time.

    Raises
    ------
    ConstraintConflict
        if a cannot-link pair already lies inside one must-link component

    Notes
    -----
    Coarsening can leave a legal single-block improvement that is only visible
    at the original granularity. When that happens the partition is refined at
    block level and the Louvain phases restart from the refined partition, so
    the returned top level only stops once
    :func:`legal_improving_moves` reports no remaining legal improvement.
    """
    if graph.is_directed():
        raise TypeError("Bad graph type, use only non directed graph")

    random_state = check_random_state(random_state)
    node2block, blocks, forbidden_pairs = build_constraints(
        graph, must_link, cannot_link
    )
    original_nodes = list(graph.nodes())

    if graph.number_of_edges() == 0:
        block_com = __renumber(dict((block, index)
                                    for index, block in enumerate(blocks)))
        return [dict((node, block_com[node2block[node]])
                     for node in original_nodes)]

    representative = build_representative_graph(
        graph, node2block, blocks, weight
    )
    block_init = _block_init_partition(partition, node2block, blocks)
    block2nodes = {}
    for node, block in node2block.items():
        block2nodes.setdefault(block, []).append(node)
    if block_init is not None:
        _validate_block_partition(block_init, forbidden_pairs, block2nodes)

    current_init = block_init
    while True:
        dendrogram, final_block_partition = _run_louvain_phases(
            representative, node2block, original_nodes, forbidden_pairs,
            weight, resolution, random_state, current_init,
        )

        # Re-optimize at block granularity: coarsening only moved super-nodes,
        # so single-block moves can still improve the objective here.
        status = Status()
        status.init(representative, weight, final_block_partition)
        _one_level_constrained(representative, status, weight, resolution,
                               random_state, forbidden_pairs)
        refined_partition = __renumber(status.node2com)
        renumbered_final = __renumber(final_block_partition)
        if _same_partition(refined_partition, renumbered_final):
            return dendrogram
        current_init = refined_partition


def constrained_best_partition(graph,
                               must_link=None,
                               cannot_link=None,
                               partition=None,
                               weight='weight',
                               resolution=1.,
                               random_state=None):
    """Return the finest-result constrained partition of the original nodes.

    See :func:`constrained_dendrogram` for parameters and semantics.
    """
    dendrogram = constrained_dendrogram(
        graph,
        must_link=must_link,
        cannot_link=cannot_link,
        partition=partition,
        weight=weight,
        resolution=resolution,
        random_state=random_state,
    )
    return level_partition(dendrogram, len(dendrogram) - 1)


def level_partition(dendrogram, level):
    """Return the original-node partition stored at a given dendrogram level."""
    if level < 0 or level >= len(dendrogram):
        raise KeyError("level {0} does not exist (dendrogram has {1} levels)"
                       .format(level, len(dendrogram)))
    return dendrogram[level].copy()


def level_modularity(dendrogram, graph, level, weight='weight'):
    """Original-weight modularity of the partition at a given level."""
    return modularity(level_partition(dendrogram, level), graph, weight)


def legal_improving_moves(graph,
                          partition,
                          must_link=None,
                          cannot_link=None,
                          weight='weight',
                          resolution=1.):
    """List legal single-block moves that still increase the objective.

    The check uses the same block fusion and membership-based cannot-link
    evaluation as the optimizer. An empty result means the partition is a
    constrained local optimum: no allowed one-step move can improve modularity.

    Returns
    -------
    moves : list of tuples
        ``(block, target_community, gain)`` sorted by decreasing gain, where
        ``block`` is the representative node of a must-link component
    """
    node2block, blocks, forbidden_pairs = build_constraints(
        graph, must_link, cannot_link
    )
    if graph.number_of_edges() == 0:
        return []
    block_partition = _block_init_partition(partition, node2block, blocks)
    block2nodes = {}
    for node, block in node2block.items():
        block2nodes.setdefault(block, []).append(node)
    _validate_block_partition(block_partition, forbidden_pairs, block2nodes)
    representative = build_representative_graph(
        graph, node2block, blocks, weight
    )
    # Rules stay expressed on block identifiers: the community member sets
    # below also contain block identifiers, so membership checks compare like
    # for like even when several blocks share one community label.
    forbidden = _forbidden_by_node(forbidden_pairs)

    status = Status()
    status.init(representative, weight, block_partition)
    members = _community_members(status.node2com)
    moves = []

    for node in blocks:
        com_node = status.node2com[node]
        node_forbidden = forbidden.get(node, set())
        degc_totw = status.gdegrees.get(node, 0.) / (status.total_weight * 2.)
        neigh_communities = __neighcom(node, representative, status, weight)
        remove_cost = - neigh_communities.get(com_node, 0) + resolution * (
            status.degrees.get(com_node, 0.) - status.gdegrees.get(node, 0.)
        ) * degc_totw
        __remove(node, com_node,
                 neigh_communities.get(com_node, 0.), status)
        members[com_node].discard(node)
        for com, dnc in neigh_communities.items():
            if com == com_node or (node_forbidden & members.get(com, set())):
                continue
            gain = remove_cost + dnc - \
                resolution * status.degrees.get(com, 0.) * degc_totw
            if gain > 0:
                moves.append((node, com, gain))
        __insert(node, com_node,
                 neigh_communities.get(com_node, 0.), status)
        members.setdefault(com_node, set()).add(node)

    moves.sort(key=lambda item: item[2], reverse=True)
    return moves

# This module uses material from the Wikipedia article Hopcroft--Karp algorithm
# <https://en.wikipedia.org/wiki/Hopcroft%E2%80%93Karp_algorithm>, accessed on
# January 3, 2015, which is released under the Creative Commons
# Attribution-Share-Alike License 3.0
# <http://creativecommons.org/licenses/by-sa/3.0/>. That article includes
# pseudocode, which has been translated into the corresponding Python code.
#
# Portions of this module use code from David Eppstein's Python Algorithms and
# Data Structures (PADS) library, which is dedicated to the public domain (for
# proof, see <http://www.ics.uci.edu/~eppstein/PADS/ABOUT-PADS.txt>).
"""Provides functions for computing maximum cardinality matchings and minimum
weight full matchings in a bipartite graph.

If you don't care about the particular implementation of the maximum matching
algorithm, simply use the :func:`maximum_matching`. If you do care, you can
import one of the named maximum matching algorithms directly.

For example, to find a maximum matching in the complete bipartite graph with
two vertices on the left and three vertices on the right:

>>> G = nx.complete_bipartite_graph(2, 3)
>>> left, right = nx.bipartite.sets(G)
>>> list(left)
[0, 1]
>>> list(right)
[2, 3, 4]
>>> nx.bipartite.maximum_matching(G)
{0: 2, 1: 3, 2: 0, 3: 1}

The dictionary returned by :func:`maximum_matching` includes a mapping for
vertices in both the left and right vertex sets.

Similarly, :func:`minimum_weight_full_matching` produces, for a complete
weighted bipartite graph, a matching whose cardinality is the cardinality of
the smaller of the two partitions, and for which the sum of the weights of the
edges included in the matching is minimal.

For a multigraph whose parallel edges represent alternative evidence for the
same relation, :func:`matching_explanation` finds a maximum-cardinality,
minimum-cost matching and explains which relations, evidence edges and nodes
are necessary, optional or impossible across all optimal matchings.

"""

import collections
import itertools

import networkx as nx
from networkx.algorithms.bipartite import sets as bipartite_sets
from networkx.algorithms.bipartite.matrix import biadjacency_matrix

__all__ = [
    "maximum_matching",
    "hopcroft_karp_matching",
    "eppstein_matching",
    "to_vertex_cover",
    "minimum_weight_full_matching",
    "matching_explanation",
    "explain_matching",
    "explain_optimal_matching",
    "optimal_matching_explanation",
    "bipartite_matching_explanation",
    "matching_analysis",
    "analyze_matching",
    "minimum_weight_maximum_matching",
    "maximum_cardinality_minimum_weight_matching",
    "maximum_cardinality_minimum_cost_matching",
    "minimum_cost_maximum_cardinality_matching",
    "lexicographic_matching",
    "MatchingExplanation",
    "MatchingAssignment",
    "MatchingStatus",
    "NodeSelection",
]

INFINITY = float("inf")


@nx._dispatchable
def hopcroft_karp_matching(G, top_nodes=None):
    """Returns the maximum cardinality matching of the bipartite graph `G`.

    A matching is a set of edges that do not share any nodes. A maximum
    cardinality matching is a matching with the most edges possible. It
    is not always unique. Finding a matching in a bipartite graph can be
    treated as a networkx flow problem.

    The functions ``hopcroft_karp_matching`` and ``maximum_matching``
    are aliases of the same function.

    Parameters
    ----------
    G : NetworkX graph

      Undirected bipartite graph

    top_nodes : container of nodes

      Container with all nodes in one bipartite node set. If not supplied
      it will be computed. But if more than one solution exists an exception
      will be raised.

    Returns
    -------
    matches : dictionary

      The matching is returned as a dictionary, `matches`, such that
      ``matches[v] == w`` if node `v` is matched to node `w`. Unmatched
      nodes do not occur as a key in `matches`.

    Raises
    ------
    AmbiguousSolution
      Raised if the input bipartite graph is disconnected and no container
      with all nodes in one bipartite set is provided. When determining
      the nodes in each bipartite set more than one valid solution is
      possible if the input graph is disconnected.

    Notes
    -----
    This function is implemented with the `Hopcroft--Karp matching algorithm
    <https://en.wikipedia.org/wiki/Hopcroft%E2%80%93Karp_algorithm>`_ for
    bipartite graphs.

    See :mod:`bipartite documentation <networkx.algorithms.bipartite>`
    for further details on how bipartite graphs are handled in NetworkX.

    See Also
    --------
    maximum_matching
    hopcroft_karp_matching
    eppstein_matching

    References
    ----------
    .. [1] John E. Hopcroft and Richard M. Karp. "An n^{5 / 2} Algorithm for
       Maximum Matchings in Bipartite Graphs" In: **SIAM Journal of Computing**
       2.4 (1973), pp. 225--231. <https://doi.org/10.1137/0202019>.

    """

    # First we define some auxiliary search functions.
    #
    # If you are a human reading these auxiliary search functions, the "global"
    # variables `leftmatches`, `rightmatches`, `distances`, etc. are defined
    # below the functions, so that they are initialized close to the initial
    # invocation of the search functions.
    def breadth_first_search():
        for v in left:
            if leftmatches[v] is None:
                distances[v] = 0
                queue.append(v)
            else:
                distances[v] = INFINITY
        distances[None] = INFINITY
        while queue:
            v = queue.popleft()
            if distances[v] < distances[None]:
                for u in G[v]:
                    if distances[rightmatches[u]] is INFINITY:
                        distances[rightmatches[u]] = distances[v] + 1
                        queue.append(rightmatches[u])
        return distances[None] is not INFINITY

    def depth_first_search(v):
        if v is not None:
            for u in G[v]:
                if distances[rightmatches[u]] == distances[v] + 1:
                    if depth_first_search(rightmatches[u]):
                        rightmatches[u] = v
                        leftmatches[v] = u
                        return True
            distances[v] = INFINITY
            return False
        return True

    # Initialize the "global" variables that maintain state during the search.
    left, right = bipartite_sets(G, top_nodes)
    leftmatches = {v: None for v in left}
    rightmatches = {v: None for v in right}
    distances = {}
    queue = collections.deque()

    # Implementation note: this counter is incremented as pairs are matched but
    # it is currently not used elsewhere in the computation.
    num_matched_pairs = 0
    while breadth_first_search():
        for v in left:
            if leftmatches[v] is None:
                if depth_first_search(v):
                    num_matched_pairs += 1

    # Strip the entries matched to `None`.
    leftmatches = {k: v for k, v in leftmatches.items() if v is not None}
    rightmatches = {k: v for k, v in rightmatches.items() if v is not None}

    # At this point, the left matches and the right matches are inverses of one
    # another. In other words,
    #
    #     leftmatches == {v, k for k, v in rightmatches.items()}
    #
    # Finally, we combine both the left matches and right matches.
    return dict(itertools.chain(leftmatches.items(), rightmatches.items()))


@nx._dispatchable
def eppstein_matching(G, top_nodes=None):
    """Returns the maximum cardinality matching of the bipartite graph `G`.

    Parameters
    ----------
    G : NetworkX graph

      Undirected bipartite graph

    top_nodes : container

      Container with all nodes in one bipartite node set. If not supplied
      it will be computed. But if more than one solution exists an exception
      will be raised.

    Returns
    -------
    matches : dictionary

      The matching is returned as a dictionary, `matching`, such that
      ``matching[v] == w`` if node `v` is matched to node `w`. Unmatched
      nodes do not occur as a key in `matching`.

    Raises
    ------
    AmbiguousSolution
      Raised if the input bipartite graph is disconnected and no container
      with all nodes in one bipartite set is provided. When determining
      the nodes in each bipartite set more than one valid solution is
      possible if the input graph is disconnected.

    Notes
    -----
    This function is implemented with David Eppstein's version of the algorithm
    Hopcroft--Karp algorithm (see :func:`hopcroft_karp_matching`), which
    originally appeared in the `Python Algorithms and Data Structures library
    (PADS) <http://www.ics.uci.edu/~eppstein/PADS/ABOUT-PADS.txt>`_.

    See :mod:`bipartite documentation <networkx.algorithms.bipartite>`
    for further details on how bipartite graphs are handled in NetworkX.

    See Also
    --------

    hopcroft_karp_matching

    """
    # Due to its original implementation, a directed graph is needed
    # so that the two sets of bipartite nodes can be distinguished
    left, right = bipartite_sets(G, top_nodes)
    G = nx.DiGraph(G.edges(left))
    # initialize greedy matching (redundant, but faster than full search)
    matching = {}
    for u in G:
        for v in G[u]:
            if v not in matching:
                matching[v] = u
                break
    while True:
        # structure residual graph into layers
        # pred[u] gives the neighbor in the previous layer for u in U
        # preds[v] gives a list of neighbors in the previous layer for v in V
        # unmatched gives a list of unmatched vertices in final layer of V,
        # and is also used as a flag value for pred[u] when u is in the first
        # layer
        preds = {}
        unmatched = []
        pred = {u: unmatched for u in G}
        for v in matching:
            del pred[matching[v]]
        layer = list(pred)

        # repeatedly extend layering structure by another pair of layers
        while layer and not unmatched:
            newLayer = {}
            for u in layer:
                for v in G[u]:
                    if v not in preds:
                        newLayer.setdefault(v, []).append(u)
            layer = []
            for v in newLayer:
                preds[v] = newLayer[v]
                if v in matching:
                    layer.append(matching[v])
                    pred[matching[v]] = v
                else:
                    unmatched.append(v)

        # did we finish layering without finding any alternating paths?
        if not unmatched:
            # TODO - The lines between --- were unused and were thus commented
            # out. This whole commented chunk should be reviewed to determine
            # whether it should be built upon or completely removed.
            # ---
            # unlayered = {}
            # for u in G:
            #     # TODO Why is extra inner loop necessary?
            #     for v in G[u]:
            #         if v not in preds:
            #             unlayered[v] = None
            # ---
            # TODO Originally, this function returned a three-tuple:
            #
            #     return (matching, list(pred), list(unlayered))
            #
            # For some reason, the documentation for this function
            # indicated that the second and third elements of the returned
            # three-tuple would be the vertices in the left and right vertex
            # sets, respectively, that are also in the maximum independent set.
            # However, what I think the author meant was that the second
            # element is the list of vertices that were unmatched and the third
            # element was the list of vertices that were matched. Since that
            # seems to be the case, they don't really need to be returned,
            # since that information can be inferred from the matching
            # dictionary.

            # All the matched nodes must be a key in the dictionary
            for key in matching.copy():
                matching[matching[key]] = key
            return matching

        # recursively search backward through layers to find alternating paths
        # recursion returns true if found path, false otherwise
        def recurse(v):
            if v in preds:
                L = preds.pop(v)
                for u in L:
                    if u in pred:
                        pu = pred.pop(u)
                        if pu is unmatched or recurse(pu):
                            matching[v] = u
                            return True
            return False

        for v in unmatched:
            recurse(v)


def _is_connected_by_alternating_path(G, v, matched_edges, unmatched_edges, targets):
    """Returns True if and only if the vertex `v` is connected to one of
    the target vertices by an alternating path in `G`.

    An *alternating path* is a path in which every other edge is in the
    specified maximum matching (and the remaining edges in the path are not in
    the matching). An alternating path may have matched edges in the even
    positions or in the odd positions, as long as the edges alternate between
    'matched' and 'unmatched'.

    `G` is an undirected bipartite NetworkX graph.

    `v` is a vertex in `G`.

    `matched_edges` is a set of edges present in a maximum matching in `G`.

    `unmatched_edges` is a set of edges not present in a maximum
    matching in `G`.

    `targets` is a set of vertices.

    """

    def _alternating_dfs(u, along_matched=True):
        """Returns True if and only if `u` is connected to one of the
        targets by an alternating path.

        `u` is a vertex in the graph `G`.

        If `along_matched` is True, this step of the depth-first search
        will continue only through edges in the given matching. Otherwise, it
        will continue only through edges *not* in the given matching.

        """
        visited = set()
        # Follow matched edges when depth is even,
        # and follow unmatched edges when depth is odd.
        initial_depth = 0 if along_matched else 1
        stack = [(u, iter(G[u]), initial_depth)]
        while stack:
            parent, children, depth = stack[-1]
            valid_edges = matched_edges if depth % 2 else unmatched_edges
            try:
                child = next(children)
                if child not in visited:
                    if (parent, child) in valid_edges or (child, parent) in valid_edges:
                        if child in targets:
                            return True
                        visited.add(child)
                        stack.append((child, iter(G[child]), depth + 1))
            except StopIteration:
                stack.pop()
        return False

    # Check for alternating paths starting with edges in the matching, then
    # check for alternating paths starting with edges not in the
    # matching.
    return _alternating_dfs(v, along_matched=True) or _alternating_dfs(
        v, along_matched=False
    )


def _connected_by_alternating_paths(G, matching, targets):
    """Returns the set of vertices that are connected to one of the target
    vertices by an alternating path in `G` or are themselves a target.

    An *alternating path* is a path in which every other edge is in the
    specified maximum matching (and the remaining edges in the path are not in
    the matching). An alternating path may have matched edges in the even
    positions or in the odd positions, as long as the edges alternate between
    'matched' and 'unmatched'.

    `G` is an undirected bipartite NetworkX graph.

    `matching` is a dictionary representing a maximum matching in `G`, as
    returned by, for example, :func:`maximum_matching`.

    `targets` is a set of vertices.

    """
    # Get the set of matched edges and the set of unmatched edges. Only include
    # one version of each undirected edge (for example, include edge (1, 2) but
    # not edge (2, 1)). Using frozensets as an intermediary step we do not
    # require nodes to be orderable.
    edge_sets = {frozenset((u, v)) for u, v in matching.items()}
    matched_edges = {tuple(edge) for edge in edge_sets}
    unmatched_edges = {
        (u, v) for (u, v) in G.edges() if frozenset((u, v)) not in edge_sets
    }

    return {
        v
        for v in G
        if v in targets
        or _is_connected_by_alternating_path(
            G, v, matched_edges, unmatched_edges, targets
        )
    }


@nx._dispatchable
def to_vertex_cover(G, matching, top_nodes=None):
    """Returns the minimum vertex cover corresponding to the given maximum
    matching of the bipartite graph `G`.

    Parameters
    ----------
    G : NetworkX graph

      Undirected bipartite graph

    matching : dictionary

      A dictionary whose keys are vertices in `G` and whose values are the
      distinct neighbors comprising the maximum matching for `G`, as returned
      by, for example, :func:`maximum_matching`. The dictionary *must*
      represent the maximum matching.

    top_nodes : container

      Container with all nodes in one bipartite node set. If not supplied
      it will be computed. But if more than one solution exists an exception
      will be raised.

    Returns
    -------
    vertex_cover : :class:`set`

      The minimum vertex cover in `G`.

    Raises
    ------
    AmbiguousSolution
      Raised if the input bipartite graph is disconnected and no container
      with all nodes in one bipartite set is provided. When determining
      the nodes in each bipartite set more than one valid solution is
      possible if the input graph is disconnected.

    Notes
    -----
    This function is implemented using the procedure guaranteed by `Konig's
    theorem
    <https://en.wikipedia.org/wiki/K%C3%B6nig%27s_theorem_%28graph_theory%29>`_,
    which proves an equivalence between a maximum matching and a minimum vertex
    cover in bipartite graphs.

    Since a minimum vertex cover is the complement of a maximum independent set
    for any graph, one can compute the maximum independent set of a bipartite
    graph this way:

    >>> G = nx.complete_bipartite_graph(2, 3)
    >>> matching = nx.bipartite.maximum_matching(G)
    >>> vertex_cover = nx.bipartite.to_vertex_cover(G, matching)
    >>> independent_set = set(G) - vertex_cover
    >>> print(list(independent_set))
    [2, 3, 4]

    See :mod:`bipartite documentation <networkx.algorithms.bipartite>`
    for further details on how bipartite graphs are handled in NetworkX.

    """
    # This is a Python implementation of the algorithm described at
    # <https://en.wikipedia.org/wiki/K%C3%B6nig%27s_theorem_%28graph_theory%29#Proof>.
    L, R = bipartite_sets(G, top_nodes)
    # Let U be the set of unmatched vertices in the left vertex set.
    unmatched_vertices = set(G) - set(matching)
    U = unmatched_vertices & L
    # Let Z be the set of vertices that are either in U or are connected to U
    # by alternating paths.
    Z = _connected_by_alternating_paths(G, matching, U)
    # At this point, every edge either has a right endpoint in Z or a left
    # endpoint not in Z. This gives us the vertex cover.
    return (L - Z) | (R & Z)


#: Returns the maximum cardinality matching in the given bipartite graph.
#:
#: This function is simply an alias for :func:`hopcroft_karp_matching`.
maximum_matching = hopcroft_karp_matching


@nx._dispatchable(edge_attrs="weight")
def minimum_weight_full_matching(G, top_nodes=None, weight="weight"):
    r"""Returns a minimum weight full matching of the bipartite graph `G`.

    Let :math:`G = ((U, V), E)` be a weighted bipartite graph with real weights
    :math:`w : E \to \mathbb{R}`. This function then produces a matching
    :math:`M \subseteq E` with cardinality

    .. math::
       \lvert M \rvert = \min(\lvert U \rvert, \lvert V \rvert),

    which minimizes the sum of the weights of the edges included in the
    matching, :math:`\sum_{e \in M} w(e)`, or raises an error if no such
    matching exists.

    When :math:`\lvert U \rvert = \lvert V \rvert`, this is commonly
    referred to as a perfect matching; here, since we allow
    :math:`\lvert U \rvert` and :math:`\lvert V \rvert` to differ, we
    follow Karp [1]_ and refer to the matching as *full*.

    Parameters
    ----------
    G : NetworkX graph

      Undirected bipartite graph

    top_nodes : container

      Container with all nodes in one bipartite node set. If not supplied
      it will be computed.

    weight : string, optional (default='weight')

       The edge data key used to provide each value in the matrix.
       If None, then each edge has weight 1.

    Returns
    -------
    matches : dictionary

      The matching is returned as a dictionary, `matches`, such that
      ``matches[v] == w`` if node `v` is matched to node `w`. Unmatched
      nodes do not occur as a key in `matches`.

    Raises
    ------
    ValueError
      Raised if no full matching exists.

    ImportError
      Raised if SciPy is not available.

    Notes
    -----
    The problem of determining a minimum weight full matching is also known as
    the rectangular linear assignment problem. This implementation defers the
    calculation of the assignment to SciPy.

    References
    ----------
    .. [1] Richard Manning Karp:
       An algorithm to Solve the m x n Assignment Problem in Expected Time
       O(mn log n).
       Networks, 10(2):143–152, 1980.

    """
    import numpy as np
    import scipy as sp

    left, right = nx.bipartite.sets(G, top_nodes)
    U = list(left)
    V = list(right)
    # We explicitly create the biadjacency matrix having infinities
    # where edges are missing (as opposed to zeros, which is what one would
    # get by using toarray on the sparse matrix).
    weights_sparse = biadjacency_matrix(
        G, row_order=U, column_order=V, weight=weight, format="coo"
    )
    weights = np.full(weights_sparse.shape, np.inf)
    weights[weights_sparse.row, weights_sparse.col] = weights_sparse.data
    left_matches = sp.optimize.linear_sum_assignment(weights)
    d = {U[u]: V[v] for u, v in zip(*left_matches)}
    # d will contain the matching from edges in left to right; we need to
    # add the ones from right to left as well.
    d.update({v: u for u, v in d.items()})
    return d


NECESSARY = "necessary"
OPTIONAL = "optional"
IMPOSSIBLE = "impossible"
UNAVOIDABLE = "unavoidable"
AVOIDABLE = "avoidable"
MATCHED = "matched"


class MatchingStatus(str):
    """A status string with convenient boolean attributes.

    The value compares equal to its plain string such as ``"necessary"``,
    while also exposing ``.status`` and flags such as ``.necessary``.
    """

    @property
    def status(self):
        return str(self)

    @property
    def necessary(self):
        return str(self) in (NECESSARY, UNAVOIDABLE, MATCHED)

    @property
    def optional(self):
        return str(self) in (OPTIONAL, AVOIDABLE)

    @property
    def impossible(self):
        return str(self) == IMPOSSIBLE

    forced = necessary
    always = necessary
    allowed = optional
    possible = optional
    sometimes = optional
    forbidden = impossible
    never = impossible
    unreachable = impossible
    unavoidable = impossible
    avoidable = optional


class NodeSelection(dict):
    """Unmatched nodes, accessible by side or as one collection.

    ``selection["left"]`` and ``selection["right"]`` return node lists, while
    iterating the object or comparing it to a set/list treats it as the union
    of both sides.
    """

    def __init__(self, left=(), right=()):
        super().__init__(left=list(left), right=list(right))

    @property
    def left(self):
        return self["left"]

    @property
    def right(self):
        return self["right"]

    @property
    def nodes(self):
        return frozenset(self["left"]) | frozenset(self["right"])

    def __iter__(self):
        return iter((*self["left"], *self["right"]))

    def __len__(self):
        return len(self["left"]) + len(self["right"])

    def __contains__(self, item):
        if item in ("left", "right"):
            return True
        return item in self["left"] or item in self["right"]

    def __eq__(self, other):
        if isinstance(other, dict):
            return dict.__eq__(self, other)
        if isinstance(other, (set, frozenset, list, tuple)):
            return self.nodes == frozenset(other)
        return NotImplemented

    def __hash__(self):
        return hash(self.nodes)

    def __repr__(self):
        return repr(self.nodes)


class MatchingExplanation(dict):
    """Dictionary-like result of :func:`matching_explanation`.

    The canonical keys are also available as attributes.  A small number of
    common synonyms are accepted for convenience, so that ``explanation.pairs``
    and ``explanation["pairing"]`` refer to the selected relation set.
    """

    _ALIASES = {
        "match": "matching",
        "matches": "matching",
        "selected": "matching",
        "chosen": "matching",
        "assignment": "matching",
        "pairing": "pairing",
        "pairs": "pairing",
        "selected_relations": "pairing",
        "selected_evidence": "evidence_selected",
        "matching_edges": "evidence_selected",
        "matching_triples": "evidence_selected",
        "optimal_matching": "matching",
        "one_optimal_matching": "matching",
        "relation": "relations",
        "pair_status": "relations",
        "pair_statuses": "relations",
        "edge_status": "evidence",
        "edge_statuses": "evidence",
        "cardinality": "cardinality",
        "size": "cardinality",
        "weight": "cost",
        "total_cost": "cost",
        "relation_status": "relations",
        "relation_statuses": "relations",
        "evidence_status": "evidence",
        "evidence_statuses": "evidence",
        "node_status": "nodes",
        "node_statuses": "nodes",
        "unmatched_status": "unmatched_status",
        "unmatched_statuses": "unmatched_status",
        "unmatched_nodes": "unmatched_status",
        "unmatched_by_side": "unmatched",
        "unique_pairs": "unique_pairing",
        "unique_pairing_status": "unique_pairing",
        "unique_evidence_status": "unique_evidence",
        "relation_witness": "relation_witnesses",
        "evidence_witness": "evidence_witnesses",
        "node_witness": "node_witnesses",
        "witness": "witnesses",
        "unavoidable": "unavoidable_unmatched",
        "necessary_pairs": "necessary_relations",
        "optional_pairs": "optional_relations",
        "impossible_pairs": "impossible_relations",
        "forced_relations": "necessary_relations",
        "allowed_relations": "optional_relations",
        "forbidden_relations": "impossible_relations",
        "forced_evidence": "necessary_evidence",
        "allowed_evidence": "optional_evidence",
        "forbidden_evidence": "impossible_evidence",
    }

    def __missing__(self, key):
        alias = self._ALIASES.get(key)
        if alias is not None and alias != key:
            return self[alias]
        raise KeyError(key)

    def __getattr__(self, name):
        try:
            return self[name]
        except KeyError as err:
            raise AttributeError(name) from err

    def __contains__(self, key):
        return super().__contains__(key) or key in self._ALIASES

    def get(self, key, default=None):
        try:
            return self[key]
        except KeyError:
            return default


class MatchingAssignment(dict):
    """Actual evidence selected by an optimal matching.

    The mapping is keyed by relation ``(u, v)`` and maps to the selected
    multigraph edge key.  ``triples`` gives the selected ``(u, v, key)``
    evidence edges and ``pairs`` gives just the relation pairs.
    """

    @property
    def triples(self):
        return frozenset((u, v, key) for (u, v), key in self.items())

    @property
    def pairs(self):
        return frozenset(self)

    def __iter__(self):
        return iter(self.keys())

    def __eq__(self, other):
        if isinstance(other, (set, frozenset)):
            other = frozenset(other)
            if all(isinstance(e, tuple) and len(e) == 3 for e in other):
                return self.triples == other
            if all(isinstance(e, tuple) and len(e) == 2 for e in other):
                return self.pairs == other
        if isinstance(other, dict):
            return dict.__eq__(self, other)
        return NotImplemented

    def __hash__(self):
        return hash(self.triples)


class _ExplanationArc:
    __slots__ = ("kind", "a", "b", "cost", "cap", "key", "u", "v")

    def __init__(self, kind, a, b, cost, cap, key=None, u=None, v=None):
        self.kind = kind
        self.a = a
        self.b = b
        self.cost = cost
        self.cap = cap
        self.key = key
        self.u = u
        self.v = v


class _ResidualArc:
    __slots__ = ("a", "b", "cost", "var", "delta")

    def __init__(self, a, b, cost, var, delta):
        self.a = a
        self.b = b
        self.cost = cost
        self.var = var
        self.delta = delta


def _weighted_edges_with_keys(G, weight):
    if G.is_multigraph():
        for u, v, key, data in G.edges(keys=True, data=True):
            yield u, v, key, data.get(weight, 1)
    else:
        for u, v, data in G.edges(data=True):
            yield u, v, None, data.get(weight, 1)


def _terminal(name):
    class Terminal:
        __slots__ = ()

        def __repr__(self):
            return name

    return Terminal()


def _build_explanation_network(G, left, right, weight):
    relation_edges = collections.defaultdict(list)
    for u, v, key, cost in _weighted_edges_with_keys(G, weight):
        if u in left and v in right:
            pass
        elif v in left and u in right:
            u, v = v, u
        elif u in left and u in right:
            continue
        else:
            continue
        relation_edges[(u, v)].append((key, cost))

    total_abs = sum(abs(cost) for edges in relation_edges.values() for _, cost in edges)
    big_m = 2 * total_abs + 1

    source = _terminal("source")
    sink = _terminal("sink")
    H = nx.MultiDiGraph()
    H.add_node(source, demand=-len(left))
    H.add_node(sink, demand=len(left))

    arcs = []

    def add_arc(kind, a, b, cost, cap, key=None, u=None, v=None):
        idx = len(arcs)
        H.add_edge(a, b, key=idx, capacity=cap, weight=cost)
        arcs.append(_ExplanationArc(kind, a, b, cost, cap, key=key, u=u, v=v))
        return idx

    for u in left:
        add_arc("left", source, u, 0, 1, key=None, u=u)
    for v in right:
        add_arc("right", v, sink, 0, 1, key=None, v=v)
    for (u, v), edges in relation_edges.items():
        for key, cost in edges:
            add_arc("evidence", u, v, cost - big_m, 1, key=key, u=u, v=v)
    add_arc("bypass", source, sink, 0, len(left))

    return H, source, sink, arcs, relation_edges, big_m


def _residual_arcs(arcs, flow):
    residual = []
    for i, arc in enumerate(arcs):
        f = flow.get(arc.a, {}).get(arc.b, {}).get(i, 0)
        if f < arc.cap:
            residual.append(_ResidualArc(arc.a, arc.b, arc.cost, i, 1))
        if f > 0:
            residual.append(_ResidualArc(arc.b, arc.a, -arc.cost, i, -1))
    return residual


def _shortest_potentials(nodes, residual):
    outgoing = collections.defaultdict(list)
    for arc in residual:
        outgoing[arc.a].append(arc)
    dist = {node: 0 for node in nodes}
    queue = collections.deque(nodes)
    in_queue = {node: True for node in nodes}
    count = {node: 0 for node in nodes}
    while queue:
        a = queue.popleft()
        in_queue[a] = False
        for arc in outgoing[a]:
            if dist[arc.b] > dist[a] + arc.cost:
                dist[arc.b] = dist[a] + arc.cost
                if not in_queue[arc.b]:
                    queue.append(arc.b)
                    in_queue[arc.b] = True
                    count[arc.b] += 1
                    if count[arc.b] > len(nodes):
                        raise nx.NetworkXUnbounded(
                            "negative cost cycle found in matching residual graph"
                        )
    return dist


def _zero_reduced_cost_graph(nodes, residual, potentials):
    zero = nx.DiGraph()
    zero.add_nodes_from(nodes)
    by_source = {node: [] for node in nodes}
    for arc in residual:
        reduced_cost = arc.cost + potentials[arc.a] - potentials[arc.b]
        if reduced_cost < 0:
            raise nx.NetworkXUnbounded(
                "negative reduced cost found in matching residual graph"
            )
        if reduced_cost == 0:
            zero.add_edge(arc.a, arc.b)
            by_source[arc.a].append(arc)
    return zero, by_source


def _zero_path(by_source, start, goal, excluded=frozenset(), excluded_var=None):
    if start == goal:
        return []
    parents = {start: None}
    queue = collections.deque([start])
    while queue:
        node = queue.popleft()
        for arc in by_source[node]:
            if (arc.a, arc.b) in excluded:
                continue
            if excluded_var is not None and arc.var == excluded_var:
                continue
            if arc.b in parents:
                continue
            parents[arc.b] = (node, arc)
            if arc.b == goal:
                path = []
                current = goal
                while parents[current] is not None:
                    current, arc = parents[current]
                    path.append(arc)
                path.reverse()
                return path
            queue.append(arc.b)
    return None


def _zero_arc_reduced_cost(arc, potentials):
    return arc.cost + potentials[arc.a] - potentials[arc.b]


def _apply_cycle(flows, arcs, cycle):
    result = list(flows)
    for arc in cycle:
        result[arc.var] += arc.delta
        if result[arc.var] < 0 or result[arc.var] > arcs[arc.var].cap:
            raise nx.NetworkXError("internal error while building matching witness")
    return result


def _flows_after_setting(
    flows,
    arcs,
    residual_by_var,
    by_source,
    potentials,
    var,
    value,
    excluded=frozenset(),
):
    current = flows[var]
    if current == value:
        return flows
    delta = 1 if value > current else -1
    first = residual_by_var[var].get(delta)
    if first is None:
        return None
    if _zero_arc_reduced_cost(first, potentials) != 0:
        return None
    path = _zero_path(by_source, first.b, first.a, excluded=excluded, excluded_var=var)
    if path is None:
        return None
    return _apply_cycle(flows, arcs, [first, *path])


def _can_toggle(
    flows,
    residual_by_var,
    by_source,
    potentials,
    var,
    value,
    excluded=frozenset(),
):
    current = flows[var]
    if current == value:
        return True
    delta = 1 if value > current else -1
    first = residual_by_var[var].get(delta)
    if first is None:
        return False
    if _zero_arc_reduced_cost(first, potentials) != 0:
        return False
    return (
        _zero_path(by_source, first.b, first.a, excluded=excluded, excluded_var=var)
        is not None
    )


def _assignment_from_flows(arcs, flows):
    assignment = MatchingAssignment()
    for i, arc in enumerate(arcs):
        if arc.kind == "evidence" and flows[i] > 0:
            assignment[(arc.u, arc.v)] = arc.key
    return assignment


@nx._dispatchable(edge_attrs="weight")
def matching_explanation(G, top_nodes=None, weight="weight"):
    r"""Explain all optimal maximum-cardinality minimum-cost matchings.

    ``G`` is a bipartite :class:`~networkx.MultiGraph`.  Parallel edges are
    alternative *evidence* for the same relation between a node on each side.
    A matching selects a set of relations, each endpoint appearing at most
    once, and for each selected relation selects exactly one of its actual
    parallel evidence edges.

    Among all matchings, cardinality is maximized first and, subject to that,
    the sum of the integer edge ``weight`` values is minimized.  This function
    does not just return one such matching: it classifies every relation,
    every evidence edge and every original node according to whether it occurs
    in **every**, **some**, or **no** optimal matching.

    Parameters
    ----------
    G : NetworkX graph
        An undirected bipartite graph or multigraph.  Parallel edges are
        treated as alternative evidence for the same relation.

    top_nodes : container of nodes, optional
        Container with all nodes in one bipartite node set.  If not supplied
        it is computed.  It must be supplied for a disconnected graph.

    weight : string, optional (default="weight")
        Edge data key holding the integer audit cost.  Missing weights are 1.

    Returns
    -------
    explanation : MatchingExplanation
        A dict-like object.  Important keys and attributes include:

        ``matching``
            The selected evidence as a :class:`MatchingAssignment`, a mapping
            from relation ``(u, v)`` to the selected multigraph edge key.  Its
            ``triples`` property gives ``(u, v, key)`` edges.
        ``cardinality``, ``cost``
            Number of selected relations and total audit cost.
        ``relations``
            Mapping ``(u, v) -> "necessary" | "optional" | "impossible"``.
        ``evidence``
            Mapping ``(u, v, key) ->`` the same three status values.
        ``nodes``
            Mapping original node -> same three status values.  For nodes,
            ``"impossible"`` means the node is unmatched in every optimal
            matching; ``"optional"`` means it is matched in some but not all.
        ``unmatched_left``, ``unmatched_right``
            Nodes unmatched by the returned optimal matching.
        ``unavoidable_unmatched``
            Mapping with ``"left"`` and ``"right"`` lists of nodes that are
            unmatched in *every* optimal matching.
        ``relation_witnesses``, ``evidence_witnesses``, ``node_witnesses``
            For each optional item, ``{"with": assignment, "without":
            assignment}``, where each assignment is an actual globally optimal
            matching containing, respectively omitting, the item.
        ``unique_pairing``, ``unique_evidence``
            Whether the relation pairing, respectively the selected evidence,
            is the same in all optimal matchings.
        ``unmatched_status``
            Mapping node -> ``"unavoidable"`` (unmatched in every optimal
            matching), ``"avoidable"`` (unmatched in some but not all), or
            ``"matched"``.

    Raises
    ------
    AmbiguousSolution
        If the graph is disconnected and ``top_nodes`` is not supplied.

    Notes
    -----
    The problem is solved with one minimum-cost flow computation.  Optimality
    certificates are then read from zero-reduced-cost residual arcs and cycles.
    Thus the classification is obtained without re-solving the graph once per
    candidate edge and without enumerating all optimal matchings.  Individual
    witnesses are obtained by toggling zero-cost residual cycles.

    Examples
    --------
    >>> G = nx.MultiGraph()
    >>> G.add_weighted_edges_from([(0, 2, 5), (0, 2, 5), (1, 3, 7)])
    >>> result = nx.bipartite.matching_explanation(G, top_nodes=[0, 1])
    >>> result["cardinality"], result["cost"]
    (2, 12)
    >>> result["relations"][(0, 2)]
    'necessary'
    >>> result["evidence"][(0, 2, 0)]
    'optional'

    See Also
    --------
    maximum_matching
    minimum_weight_full_matching
    """
    left, right = bipartite_sets(G, top_nodes)

    if not left:
        right_list = sorted(right, key=repr)
        explanation = MatchingExplanation(
            matching=MatchingAssignment(),
            pairing=frozenset(),
            evidence_selected=frozenset(),
            solve_count=0,
            cardinality=0,
            cost=0,
            relations={},
            evidence={},
            nodes={node: MatchingStatus(IMPOSSIBLE) for node in G},
            unmatched_left=[],
            unmatched_right=right_list,
            unmatched=NodeSelection([], right_list),
            unmatched_status={node: MatchingStatus(UNAVOIDABLE) for node in right},
            unavoidable_unmatched=NodeSelection([], right_list),
            optional_unmatched=NodeSelection([], []),
            relation_witnesses={},
            evidence_witnesses={},
            node_witnesses={},
            unique_pairing=True,
            unique_evidence=True,
            unique_matching=True,
            relation_statuses={},
            evidence_statuses={},
            node_statuses={node: MatchingStatus(IMPOSSIBLE) for node in G},
        )
        return explanation

    H, _, _, arcs, relation_edges, big_m = _build_explanation_network(
        G, left, right, weight
    )

    _, flow = nx.network_simplex(H)
    solve_count = 1
    flows = [flow.get(arc.a, {}).get(arc.b, {}).get(i, 0) for i, arc in enumerate(arcs)]

    residual = _residual_arcs(arcs, flow)
    potentials = _shortest_potentials(list(H), residual)
    _, by_source = _zero_reduced_cost_graph(list(H), residual, potentials)

    residual_by_var = collections.defaultdict(dict)
    for arc in residual:
        residual_by_var[arc.var][arc.delta] = arc

    selected_by_relation = {}
    for i, arc in enumerate(arcs):
        if arc.kind == "evidence" and flows[i] > 0:
            selected_by_relation[(arc.u, arc.v)] = i

    relation_statuses = {}
    for relation in sorted(relation_edges, key=repr):
        selected = selected_by_relation.get(relation)
        u, v = relation
        if selected is not None:
            can_be_absent = _can_toggle(
                flows,
                residual_by_var,
                by_source,
                potentials,
                selected,
                0,
                excluded=frozenset({(u, v), (v, u)}),
            )
            relation_statuses[relation] = (
                MatchingStatus(OPTIONAL) if can_be_absent else MatchingStatus(NECESSARY)
            )
        else:
            status = IMPOSSIBLE
            for i, arc in enumerate(arcs):
                if arc.kind != "evidence" or (arc.u, arc.v) != relation:
                    continue
                if _can_toggle(
                    flows,
                    residual_by_var,
                    by_source,
                    potentials,
                    i,
                    1,
                    excluded=frozenset({(u, v), (v, u)}),
                ):
                    status = OPTIONAL
                    break
            relation_statuses[relation] = MatchingStatus(status)

    evidence_statuses = {}
    for i, arc in enumerate(arcs):
        if arc.kind != "evidence":
            continue
        evidence = (arc.u, arc.v, arc.key)
        matched = flows[i] > 0
        can_change = _can_toggle(
            flows,
            residual_by_var,
            by_source,
            potentials,
            i,
            0 if matched else 1,
        )
        if matched:
            evidence_statuses[evidence] = (
                MatchingStatus(OPTIONAL) if can_change else MatchingStatus(NECESSARY)
            )
        else:
            evidence_statuses[evidence] = (
                MatchingStatus(OPTIONAL) if can_change else MatchingStatus(IMPOSSIBLE)
            )

    left_arc = {}
    right_arc = {}
    for i, arc in enumerate(arcs):
        if arc.kind == "left":
            left_arc[arc.u] = i
        elif arc.kind == "right":
            right_arc[arc.v] = i

    def node_status(var, matched):
        can_change = _can_toggle(
            flows,
            residual_by_var,
            by_source,
            potentials,
            var,
            0 if matched else 1,
        )
        if can_change:
            return MatchingStatus(OPTIONAL)
        return MatchingStatus(NECESSARY if matched else IMPOSSIBLE)

    node_statuses = {}
    for u in left:
        node_statuses[u] = node_status(left_arc[u], flows[left_arc[u]] > 0)
    for v in right:
        node_statuses[v] = node_status(right_arc[v], flows[right_arc[v]] > 0)

    matching = _assignment_from_flows(arcs, flows)
    unmatched_left = sorted((u for u in left if flows[left_arc[u]] == 0), key=repr)
    unmatched_right = sorted((v for v in right if flows[right_arc[v]] == 0), key=repr)

    def witness_for_variable(var, value):
        changed = _flows_after_setting(
            flows, arcs, residual_by_var, by_source, potentials, var, value
        )
        if changed is None:
            return None
        return _assignment_from_flows(arcs, changed)

    def witness_for_relation(relation, present):
        u, v = relation
        if present and relation in selected_by_relation:
            return matching
        if not present and relation not in selected_by_relation:
            return matching
        evidence_indices = [
            i
            for i, arc in enumerate(arcs)
            if arc.kind == "evidence" and (arc.u, arc.v) == relation
        ]
        if present:
            target = 1
            for i in evidence_indices:
                if flows[i] == 0:
                    changed = _flows_after_setting(
                        flows,
                        arcs,
                        residual_by_var,
                        by_source,
                        potentials,
                        i,
                        target,
                        excluded=frozenset({(u, v), (v, u)}),
                    )
                    if changed is not None:
                        return _assignment_from_flows(arcs, changed)
        else:
            var = selected_by_relation[relation]
            changed = _flows_after_setting(
                flows,
                arcs,
                residual_by_var,
                by_source,
                potentials,
                var,
                0,
                excluded=frozenset({(u, v), (v, u)}),
            )
            if changed is not None:
                assignment = _assignment_from_flows(arcs, changed)
                if relation not in assignment:
                    return assignment
        return None

    relation_witnesses = {}
    for relation, status in relation_statuses.items():
        if status != OPTIONAL:
            continue
        with_item = witness_for_relation(relation, True)
        without = witness_for_relation(relation, False)
        if with_item is not None and without is not None:
            relation_witnesses[relation] = {
                "with": with_item,
                "without": without,
                "present": with_item,
                "absent": without,
                "include": with_item,
                "exclude": without,
            }

    evidence_witnesses = {}
    for i, arc in enumerate(arcs):
        if arc.kind != "evidence":
            continue
        evidence = (arc.u, arc.v, arc.key)
        if evidence_statuses[evidence] != OPTIONAL:
            continue
        if flows[i] > 0:
            with_item = matching
            without = witness_for_variable(i, 0)
        else:
            with_item = witness_for_variable(i, 1)
            without = matching
        if with_item is not None and without is not None:
            evidence_witnesses[evidence] = {
                "with": with_item,
                "without": without,
                "present": with_item,
                "absent": without,
                "include": with_item,
                "exclude": without,
            }

    node_witnesses = {}
    for node, status in node_statuses.items():
        if status != OPTIONAL:
            continue
        if node in left:
            var = left_arc[node]
        else:
            var = right_arc[node]
        if flows[var] > 0:
            with_item = matching
            without = witness_for_variable(var, 0)
        else:
            with_item = witness_for_variable(var, 1)
            without = matching
        if with_item is not None and without is not None:
            node_witnesses[node] = {
                "with": with_item,
                "without": without,
                "present": with_item,
                "absent": without,
                "include": with_item,
                "exclude": without,
            }

    unavoidable = NodeSelection(
        sorted((u for u in left if node_statuses[u] == IMPOSSIBLE), key=repr),
        sorted((v for v in right if node_statuses[v] == IMPOSSIBLE), key=repr),
    )
    optional_unmatched = NodeSelection(
        sorted((u for u in unmatched_left if node_statuses[u] == OPTIONAL), key=repr),
        sorted(
            (v for v in unmatched_right if node_statuses[v] == OPTIONAL),
            key=repr,
        ),
    )

    unique_pairing = all(status != OPTIONAL for status in relation_statuses.values())
    unique_evidence = all(status != OPTIONAL for status in evidence_statuses.values())

    unmatched_status = {}
    for node in G:
        if node_statuses[node] == OPTIONAL:
            unmatched_status[node] = MatchingStatus(AVOIDABLE)
        elif node_statuses[node] == IMPOSSIBLE:
            unmatched_status[node] = MatchingStatus(UNAVOIDABLE)
        else:
            unmatched_status[node] = MatchingStatus(MATCHED)

    necessary_relations = {
        relation
        for relation, status in relation_statuses.items()
        if status == NECESSARY
    }
    optional_relations = {
        relation for relation, status in relation_statuses.items() if status == OPTIONAL
    }
    impossible_relations = {
        relation
        for relation, status in relation_statuses.items()
        if status == IMPOSSIBLE
    }
    necessary_evidence = {
        evidence
        for evidence, status in evidence_statuses.items()
        if status == NECESSARY
    }
    optional_evidence = {
        evidence for evidence, status in evidence_statuses.items() if status == OPTIONAL
    }
    impossible_evidence = {
        evidence
        for evidence, status in evidence_statuses.items()
        if status == IMPOSSIBLE
    }

    explanation = MatchingExplanation(
        matching=matching,
        pairing=matching.pairs,
        solve_count=solve_count,
        evidence_selected=matching.triples,
        cardinality=len(matching),
        cost=sum(
            flow.get(arc.a, {}).get(arc.b, {}).get(i, 0) * (arc.cost + big_m)
            for i, arc in enumerate(arcs)
            if arc.kind == "evidence"
        ),
        relations=relation_statuses,
        relation_statuses=relation_statuses,
        evidence=evidence_statuses,
        evidence_statuses=evidence_statuses,
        nodes=node_statuses,
        node_statuses=node_statuses,
        unmatched_left=unmatched_left,
        unmatched_right=unmatched_right,
        unmatched=NodeSelection(unmatched_left, unmatched_right),
        unmatched_lists={"left": unmatched_left, "right": unmatched_right},
        unmatched_status=unmatched_status,
        unavoidable_unmatched=unavoidable,
        optional_unmatched=optional_unmatched,
        necessary_relations=necessary_relations,
        optional_relations=optional_relations,
        impossible_relations=impossible_relations,
        necessary_evidence=necessary_evidence,
        optional_evidence=optional_evidence,
        impossible_evidence=impossible_evidence,
        relation_witnesses=relation_witnesses,
        evidence_witnesses=evidence_witnesses,
        node_witnesses=node_witnesses,
        witnesses={
            "relations": relation_witnesses,
            "evidence": evidence_witnesses,
            "nodes": node_witnesses,
        },
        unique_pairing=unique_pairing,
        unique_evidence=unique_evidence,
        unique_matching=unique_pairing and unique_evidence,
    )
    return explanation


explain_matching = matching_explanation
explain_optimal_matching = matching_explanation
optimal_matching_explanation = matching_explanation
bipartite_matching_explanation = matching_explanation
matching_analysis = matching_explanation
analyze_matching = matching_explanation
minimum_weight_maximum_matching = matching_explanation
maximum_cardinality_minimum_weight_matching = matching_explanation
maximum_cardinality_minimum_cost_matching = matching_explanation
minimum_cost_maximum_cardinality_matching = matching_explanation
lexicographic_matching = matching_explanation

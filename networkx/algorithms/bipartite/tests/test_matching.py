"""Unit tests for the :mod:`networkx.algorithms.bipartite.matching` module."""

import itertools

import pytest

import networkx as nx
from networkx.algorithms.bipartite.matching import (
    eppstein_matching,
    hopcroft_karp_matching,
    maximum_matching,
    minimum_weight_full_matching,
    to_vertex_cover,
)


class TestMatching:
    """Tests for bipartite matching algorithms."""

    def setup_method(self):
        """Creates a bipartite graph for use in testing matching algorithms.

        The bipartite graph has a maximum cardinality matching that leaves
        vertex 1 and vertex 10 unmatched. The first six numbers are the left
        vertices and the next six numbers are the right vertices.

        """
        self.simple_graph = nx.complete_bipartite_graph(2, 3)
        self.simple_solution = {0: 2, 1: 3, 2: 0, 3: 1}

        edges = [(0, 7), (0, 8), (2, 6), (2, 9), (3, 8), (4, 8), (4, 9), (5, 11)]
        self.top_nodes = set(range(6))
        self.graph = nx.Graph()
        self.graph.add_nodes_from(range(12))
        self.graph.add_edges_from(edges)

        # Example bipartite graph from issue 2127
        G = nx.Graph()
        G.add_nodes_from(
            [
                (1, "C"),
                (1, "B"),
                (0, "G"),
                (1, "F"),
                (1, "E"),
                (0, "C"),
                (1, "D"),
                (1, "I"),
                (0, "A"),
                (0, "D"),
                (0, "F"),
                (0, "E"),
                (0, "H"),
                (1, "G"),
                (1, "A"),
                (0, "I"),
                (0, "B"),
                (1, "H"),
            ]
        )
        G.add_edge((1, "C"), (0, "A"))
        G.add_edge((1, "B"), (0, "A"))
        G.add_edge((0, "G"), (1, "I"))
        G.add_edge((0, "G"), (1, "H"))
        G.add_edge((1, "F"), (0, "A"))
        G.add_edge((1, "F"), (0, "C"))
        G.add_edge((1, "F"), (0, "E"))
        G.add_edge((1, "E"), (0, "A"))
        G.add_edge((1, "E"), (0, "C"))
        G.add_edge((0, "C"), (1, "D"))
        G.add_edge((0, "C"), (1, "I"))
        G.add_edge((0, "C"), (1, "G"))
        G.add_edge((0, "C"), (1, "H"))
        G.add_edge((1, "D"), (0, "A"))
        G.add_edge((1, "I"), (0, "A"))
        G.add_edge((1, "I"), (0, "E"))
        G.add_edge((0, "A"), (1, "G"))
        G.add_edge((0, "A"), (1, "H"))
        G.add_edge((0, "E"), (1, "G"))
        G.add_edge((0, "E"), (1, "H"))
        self.disconnected_graph = G

    def check_match(self, matching):
        """Asserts that the matching is what we expect from the bipartite graph
        constructed in the :meth:`setup` fixture.

        """
        # For the sake of brevity, rename `matching` to `M`.
        M = matching
        matched_vertices = frozenset(itertools.chain(*M.items()))
        # Assert that the maximum number of vertices (10) is matched.
        assert matched_vertices == frozenset(range(12)) - {1, 10}
        # Assert that no vertex appears in two edges, or in other words, that
        # the matching (u, v) and (v, u) both appear in the matching
        # dictionary.
        assert all(u == M[M[u]] for u in range(12) if u in M)

    def test_eppstein_matching(self):
        """Tests that David Eppstein's implementation of the Hopcroft--Karp
        algorithm produces a maximum cardinality matching.

        """
        self.check_match(eppstein_matching(self.graph, self.top_nodes))

    def test_hopcroft_karp_matching(self):
        """Tests that the Hopcroft--Karp algorithm produces a maximum
        cardinality matching in a bipartite graph.

        """
        self.check_match(hopcroft_karp_matching(self.graph, self.top_nodes))

    def test_to_vertex_cover(self):
        """Test for converting a maximum matching to a minimum vertex cover."""
        matching = maximum_matching(self.graph, self.top_nodes)
        vertex_cover = to_vertex_cover(self.graph, matching, self.top_nodes)

        # For this fixture graph, the minimum vertex cover has size 5.
        assert len(vertex_cover) == 5

        # Assert that the set is truly a vertex cover.
        assert all(
            u in vertex_cover or v in vertex_cover for u, v in self.graph.edges()
        )

        # Assert the expected vertices for this fixture (keep the test explicit).
        assert set(vertex_cover) == {0, 2, 3, 4, 5}

    def test_eppstein_matching_simple(self):
        match = eppstein_matching(self.simple_graph)
        assert match == self.simple_solution

    def test_hopcroft_karp_matching_simple(self):
        match = hopcroft_karp_matching(self.simple_graph)
        assert match == self.simple_solution

    def test_eppstein_matching_disconnected(self):
        with pytest.raises(nx.AmbiguousSolution):
            match = eppstein_matching(self.disconnected_graph)

    def test_hopcroft_karp_matching_disconnected(self):
        with pytest.raises(nx.AmbiguousSolution):
            match = hopcroft_karp_matching(self.disconnected_graph)

    def test_issue_2127(self):
        """Test from issue 2127"""
        # Build the example DAG
        G = nx.DiGraph()
        G.add_edge("A", "C")
        G.add_edge("A", "B")
        G.add_edge("C", "E")
        G.add_edge("C", "D")
        G.add_edge("E", "G")
        G.add_edge("E", "F")
        G.add_edge("G", "I")
        G.add_edge("G", "H")

        tc = nx.transitive_closure(G)
        btc = nx.Graph()

        # Create a bipartite graph based on the transitive closure of G
        for v in tc.nodes():
            btc.add_node((0, v))
            btc.add_node((1, v))

        for u, v in tc.edges():
            btc.add_edge((0, u), (1, v))

        top_nodes = {n for n in btc if n[0] == 0}
        matching = hopcroft_karp_matching(btc, top_nodes)
        vertex_cover = to_vertex_cover(btc, matching, top_nodes)
        independent_set = set(G) - {v for _, v in vertex_cover}
        assert {"B", "D", "F", "I", "H"} == independent_set

    def test_vertex_cover_issue_2384(self):
        G = nx.Graph([(0, 3), (1, 3), (1, 4), (2, 3)])
        matching = maximum_matching(G)
        vertex_cover = to_vertex_cover(G, matching)
        for u, v in G.edges():
            assert u in vertex_cover or v in vertex_cover

    def test_vertex_cover_issue_3306(self):
        G = nx.Graph()
        edges = [(0, 2), (1, 0), (1, 1), (1, 2), (2, 2)]
        G.add_edges_from([((i, "L"), (j, "R")) for i, j in edges])

        matching = maximum_matching(G)
        vertex_cover = to_vertex_cover(G, matching)
        for u, v in G.edges():
            assert u in vertex_cover or v in vertex_cover

    def test_unorderable_nodes(self):
        a = object()
        b = object()
        c = object()
        d = object()
        e = object()
        G = nx.Graph([(a, d), (b, d), (b, e), (c, d)])
        matching = maximum_matching(G)
        vertex_cover = to_vertex_cover(G, matching)
        for u, v in G.edges():
            assert u in vertex_cover or v in vertex_cover


def test_eppstein_matching():
    """Test in accordance to issue #1927"""
    G = nx.Graph()
    G.add_nodes_from(["a", 2, 3, 4], bipartite=0)
    G.add_nodes_from([1, "b", "c"], bipartite=1)
    G.add_edges_from([("a", 1), ("a", "b"), (2, "b"), (2, "c"), (3, "c"), (4, 1)])
    matching = eppstein_matching(G)
    assert len(matching) == len(maximum_matching(G))
    assert all(x in set(matching.keys()) for x in set(matching.values()))


class TestMinimumWeightFullMatching:
    @classmethod
    def setup_class(cls):
        pytest.importorskip("scipy")

    def test_minimum_weight_full_matching_incomplete_graph(self):
        B = nx.Graph()
        B.add_nodes_from([1, 2], bipartite=0)
        B.add_nodes_from([3, 4], bipartite=1)
        B.add_edge(1, 4, weight=100)
        B.add_edge(2, 3, weight=100)
        B.add_edge(2, 4, weight=50)
        matching = minimum_weight_full_matching(B)
        assert matching == {1: 4, 2: 3, 4: 1, 3: 2}

    def test_minimum_weight_full_matching_with_no_full_matching(self):
        B = nx.Graph()
        B.add_nodes_from([1, 2, 3], bipartite=0)
        B.add_nodes_from([4, 5, 6], bipartite=1)
        B.add_edge(1, 4, weight=100)
        B.add_edge(2, 4, weight=100)
        B.add_edge(3, 4, weight=50)
        B.add_edge(3, 5, weight=50)
        B.add_edge(3, 6, weight=50)
        with pytest.raises(ValueError):
            minimum_weight_full_matching(B)

    def test_minimum_weight_full_matching_square(self):
        G = nx.complete_bipartite_graph(3, 3)
        G.add_edge(0, 3, weight=400)
        G.add_edge(0, 4, weight=150)
        G.add_edge(0, 5, weight=400)
        G.add_edge(1, 3, weight=400)
        G.add_edge(1, 4, weight=450)
        G.add_edge(1, 5, weight=600)
        G.add_edge(2, 3, weight=300)
        G.add_edge(2, 4, weight=225)
        G.add_edge(2, 5, weight=300)
        matching = minimum_weight_full_matching(G)
        assert matching == {0: 4, 1: 3, 2: 5, 4: 0, 3: 1, 5: 2}

    def test_minimum_weight_full_matching_smaller_left(self):
        G = nx.complete_bipartite_graph(3, 4)
        G.add_edge(0, 3, weight=400)
        G.add_edge(0, 4, weight=150)
        G.add_edge(0, 5, weight=400)
        G.add_edge(0, 6, weight=1)
        G.add_edge(1, 3, weight=400)
        G.add_edge(1, 4, weight=450)
        G.add_edge(1, 5, weight=600)
        G.add_edge(1, 6, weight=2)
        G.add_edge(2, 3, weight=300)
        G.add_edge(2, 4, weight=225)
        G.add_edge(2, 5, weight=290)
        G.add_edge(2, 6, weight=3)
        matching = minimum_weight_full_matching(G)
        assert matching == {0: 4, 1: 6, 2: 5, 4: 0, 5: 2, 6: 1}

    def test_minimum_weight_full_matching_smaller_top_nodes_right(self):
        G = nx.complete_bipartite_graph(3, 4)
        G.add_edge(0, 3, weight=400)
        G.add_edge(0, 4, weight=150)
        G.add_edge(0, 5, weight=400)
        G.add_edge(0, 6, weight=1)
        G.add_edge(1, 3, weight=400)
        G.add_edge(1, 4, weight=450)
        G.add_edge(1, 5, weight=600)
        G.add_edge(1, 6, weight=2)
        G.add_edge(2, 3, weight=300)
        G.add_edge(2, 4, weight=225)
        G.add_edge(2, 5, weight=290)
        G.add_edge(2, 6, weight=3)
        matching = minimum_weight_full_matching(G, top_nodes=[3, 4, 5, 6])
        assert matching == {0: 4, 1: 6, 2: 5, 4: 0, 5: 2, 6: 1}

    def test_minimum_weight_full_matching_smaller_right(self):
        G = nx.complete_bipartite_graph(4, 3)
        G.add_edge(0, 4, weight=400)
        G.add_edge(0, 5, weight=400)
        G.add_edge(0, 6, weight=300)
        G.add_edge(1, 4, weight=150)
        G.add_edge(1, 5, weight=450)
        G.add_edge(1, 6, weight=225)
        G.add_edge(2, 4, weight=400)
        G.add_edge(2, 5, weight=600)
        G.add_edge(2, 6, weight=290)
        G.add_edge(3, 4, weight=1)
        G.add_edge(3, 5, weight=2)
        G.add_edge(3, 6, weight=3)
        matching = minimum_weight_full_matching(G)
        assert matching == {1: 4, 2: 6, 3: 5, 4: 1, 5: 3, 6: 2}

    def test_minimum_weight_full_matching_negative_weights(self):
        G = nx.complete_bipartite_graph(2, 2)
        G.add_edge(0, 2, weight=-2)
        G.add_edge(0, 3, weight=0.2)
        G.add_edge(1, 2, weight=-2)
        G.add_edge(1, 3, weight=0.3)
        matching = minimum_weight_full_matching(G)
        assert matching == {0: 3, 1: 2, 2: 1, 3: 0}

    def test_minimum_weight_full_matching_different_weight_key(self):
        G = nx.complete_bipartite_graph(2, 2)
        G.add_edge(0, 2, mass=2)
        G.add_edge(0, 3, mass=0.2)
        G.add_edge(1, 2, mass=1)
        G.add_edge(1, 3, mass=2)
        matching = minimum_weight_full_matching(G, weight="mass")
        assert matching == {0: 3, 1: 2, 2: 1, 3: 0}


def _brute_force_optimal_matchings(G, left, right, weight="weight"):
    """Enumerate all optimal relation pairings and evidence choices."""

    def relation_costs():
        costs = {}
        evidence = {}
        for u, v, k, data in G.edges(keys=True, data=True):
            if u in right and v in left:
                u, v = v, u
            cost = data.get(weight, 1)
            costs[(u, v)] = min(costs.get((u, v), cost), cost)
            evidence[(u, v, k)] = cost
        return costs, evidence

    relation_cost, evidence_cost = relation_costs()
    relations = list(relation_cost)
    best = None
    pairings = []
    for mask in range(1 << len(relations)):
        seen_left = set()
        seen_right = set()
        chosen = set()
        cost = 0
        valid = True
        for i, relation in enumerate(relations):
            if mask >> i & 1:
                u, v = relation
                if u in seen_left or v in seen_right:
                    valid = False
                    break
                seen_left.add(u)
                seen_right.add(v)
                chosen.add(relation)
                cost += relation_cost[relation]
        if not valid:
            continue
        key = (len(chosen), -cost)
        if best is None or key > best:
            best = key
            pairings = [chosen]
        elif key == best:
            pairings.append(chosen)

    cardinality, negative_cost = best
    evidence_choices = []
    for pairing in pairings:
        options = []
        for relation in sorted(pairing):
            keys = [
                (relation[0], relation[1], key)
                for (u, v, key), cost in evidence_cost.items()
                if (u, v) == relation and cost == relation_cost[relation]
            ]
            options.append(keys)
        for combination in itertools.product(*options):
            evidence_choices.append(frozenset(combination))
    return cardinality, -negative_cost, pairings, evidence_choices


def _relation_status(value):
    if len(value) == 1:
        return "necessary" if True in value else "impossible"
    return "optional"


def _assert_matches_brute_force(G, left, right, weight="weight"):
    cardinality, cost, pairings, evidence = _brute_force_optimal_matchings(
        G, left, right, weight
    )
    result = nx.bipartite.matching_explanation(G, top_nodes=left, weight=weight)
    assert result["cardinality"] == cardinality
    assert result["cost"] == cost

    for relation in result["relations"]:
        expected = _relation_status({relation in pairing for pairing in pairings})
        assert result["relations"][relation] == expected
    for edge in result["evidence"]:
        expected = _relation_status({edge in choice for choice in evidence})
        assert result["evidence"][edge] == expected
    for node in result["nodes"]:
        expected = _relation_status(
            {
                any(node in relation for relation in choice_relations)
                for choice_relations in (
                    {tuple(edge[:2]) for edge in choice} for choice in evidence
                )
            }
        )
        assert result["nodes"][node] == expected

    assert result["unique_pairing"] == (len(pairings) == 1)
    assert result["unique_evidence"] == (len(evidence) == 1)
    assert result["solve_count"] == (1 if left else 0)
    return result, (pairings, evidence)


def _assert_optimal_assignment(G, assignment, cardinality, cost, weight="weight"):
    costs = {}
    evidence_cost = {}
    for u, v, k, data in G.edges(keys=True, data=True):
        edge_cost = data.get(weight, 1)
        for a, b in ((u, v), (v, u)):
            costs[(a, b)] = min(costs.get((a, b), edge_cost), edge_cost)
            evidence_cost[(a, b, k)] = edge_cost
    triples = assignment.triples
    assert len(triples) == cardinality
    assert all(triple in evidence_cost for triple in triples)
    lefts = [u for u, v, k in triples]
    rights = [v for u, v, k in triples]
    assert len(set(lefts)) == len(triples)
    assert len(set(rights)) == len(triples)
    assert sum(evidence_cost[triple] for triple in triples) == cost
    assert sum(costs[(u, v)] for u, v, k in triples) == cost


class TestMatchingExplanation:
    def test_parallel_evidence_is_optional(self):
        G = nx.MultiGraph()
        G.add_edge("bank", "line", key="receipt-1", weight=4)
        G.add_edge("bank", "line", key="receipt-2", weight=4)
        G.add_node("bank", bipartite=0)
        G.add_node("line", bipartite=1)

        result = nx.bipartite.matching_explanation(G, top_nodes=["bank"])
        assert result["cardinality"] == 1
        assert result["cost"] == 4
        assert result["relations"][("bank", "line")] == "necessary"
        assert result["evidence"][("bank", "line", "receipt-1")] == "optional"
        assert result["evidence"][("bank", "line", "receipt-2")] == "optional"
        assert result["unique_pairing"] is True
        assert result["unique_evidence"] is False

        for edge in [("bank", "line", "receipt-1"), ("bank", "line", "receipt-2")]:
            witness = result["evidence_witnesses"][edge]
            assert edge in witness["with"].triples
            assert edge not in witness["without"].triples
            _assert_optimal_assignment(G, witness["with"], 1, 4)
            _assert_optimal_assignment(G, witness["without"], 1, 4)

    def test_interchangeable_receipts_keep_cost_equal(self):
        G = nx.MultiGraph()
        G.add_weighted_edges_from(
            [
                ("receipt-a", "line-1", 1),
                ("receipt-a", "line-2", 1),
                ("receipt-b", "line-1", 1),
                ("receipt-b", "line-2", 1),
            ]
        )
        left = ["receipt-a", "receipt-b"]
        result = nx.bipartite.matching_explanation(G, top_nodes=left)
        assert result["cardinality"] == 2
        assert result["cost"] == 2
        assert all(status == "optional" for status in result["relations"].values())
        assert all(status == "optional" for status in result["evidence"].values())
        assert result["unique_pairing"] is False
        assert result["unique_evidence"] is False
        for relation, witness in result["relation_witnesses"].items():
            assert relation in witness["with"]
            assert relation not in witness["without"]
            _assert_optimal_assignment(G, witness["with"], 2, 2)
            _assert_optimal_assignment(G, witness["without"], 2, 2)
        for edge in result["evidence"]:
            witness = result["evidence_witnesses"][edge]
            _assert_optimal_assignment(G, witness["with"], 2, 2)
            _assert_optimal_assignment(G, witness["without"], 2, 2)

    def test_cheap_edge_that_reduces_cardinality_is_unreachable(self):
        G = nx.MultiGraph()
        G.add_edge("receipt-a", "line-x", weight=-100)
        G.add_edge("receipt-a", "line-y", weight=0)
        G.add_edge("receipt-b", "line-x", weight=0)
        left = ["receipt-a", "receipt-b"]
        result = nx.bipartite.matching_explanation(G, top_nodes=left)
        assert result["cardinality"] == 2
        assert result["cost"] == 0
        assert result["relations"][("receipt-a", "line-x")] == "impossible"
        assert result["evidence"][("receipt-a", "line-x", 0)] == "impossible"
        assert result["relations"][("receipt-a", "line-y")] == "necessary"
        assert result["relations"][("receipt-b", "line-x")] == "necessary"
        assert ("receipt-a", "line-x") not in result["relation_witnesses"]
        for pair in [("receipt-a", "line-y"), ("receipt-b", "line-x")]:
            _assert_optimal_assignment(G, result["matching"], 2, 0)
            assert pair in result["matching"].pairs

    def test_unmatched_right_side_allowed(self):
        G = nx.MultiGraph()
        G.add_edge("receipt-a", "line-1", weight=1)
        G.add_node("line-2", bipartite=1)
        result = nx.bipartite.matching_explanation(G, top_nodes=["receipt-a"])
        assert result["cardinality"] == 1
        assert result["nodes"]["line-2"] == "impossible"
        assert result["unavoidable_unmatched"]["right"] == ["line-2"]
        assert result["unmatched_status"]["line-2"] == "unavoidable"

    def test_input_order_does_not_change_classification(self):
        left = ["receipt-a", "receipt-b", "receipt-c"]
        edges = [
            ("receipt-a", "line-1", "a-1", 1),
            ("receipt-a", "line-2", "a-2", 1),
            ("receipt-b", "line-1", "b-1", 1),
            ("receipt-b", "line-2", "b-2", 1),
            ("receipt-c", "line-3", "c-3", -5),
        ]
        baseline_graph = nx.MultiGraph()
        baseline_graph.add_nodes_from(left, bipartite=0)
        for u, v, key, cost in edges:
            baseline_graph.add_edge(u, v, key=key, weight=cost)
        baseline = nx.bipartite.matching_explanation(baseline_graph, top_nodes=left)
        rng = __import__("random").Random(0)
        for _ in range(30):
            permutation = edges[:]
            rng.shuffle(permutation)
            shuffled_left = rng.sample(left, len(left))
            G = nx.MultiGraph()
            G.add_nodes_from(shuffled_left, bipartite=0)
            for u, v, key, cost in permutation:
                G.add_edge(u, v, key=key, weight=cost)
            result = nx.bipartite.matching_explanation(G, top_nodes=shuffled_left)
            assert result["cardinality"] == baseline["cardinality"]
            assert result["cost"] == baseline["cost"]
            assert result["relations"] == baseline["relations"]
            assert result["evidence"] == baseline["evidence"]
            assert result["nodes"] == baseline["nodes"]
            assert result["unique_pairing"] == baseline["unique_pairing"]
            assert result["unique_evidence"] == baseline["unique_evidence"]

    def test_disconnected_components_need_single_solve(self):
        G = nx.MultiGraph()
        left = []
        for component in range(12):
            receipt = ("receipt", component)
            line_a = ("line", component, "a")
            line_b = ("line", component, "b")
            left.append(receipt)
            G.add_edge(receipt, line_a, weight=1)
            G.add_edge(receipt, line_b, weight=1)
        result = nx.bipartite.matching_explanation(G, top_nodes=left)
        assert result["cardinality"] == 12
        assert result["cost"] == 12
        assert result["solve_count"] == 1
        assert sum(status == "optional" for status in result["evidence"].values()) == 24
        assert all(status == "optional" for status in result["relations"].values())

    @pytest.mark.parametrize("seed", range(40))
    def test_matches_exhaustive_enumeration(self, seed):
        rng = __import__("random").Random(seed)
        left = [("L", i) for i in range(rng.randint(0, 4))]
        right = [("R", i) for i in range(rng.randint(0, 4))]
        G = nx.MultiGraph()
        G.add_nodes_from(left, bipartite=0)
        G.add_nodes_from(right, bipartite=1)
        for u in left:
            for v in right:
                if rng.random() < 0.5:
                    for _ in range(rng.randint(1, 2)):
                        G.add_edge(u, v, weight=rng.randint(-3, 4))
        _assert_matches_brute_force(G, left, right)

    def test_three_parallel_receipts_all_optional(self):
        G = nx.MultiGraph()
        for key in ("r1", "r2", "r3"):
            G.add_edge("bank", "line", key=key, weight=2)
        left = ["bank"]
        result, (pairings, evidence) = _assert_matches_brute_force(G, left, ["line"])
        assert result["cardinality"] == 1
        assert result["cost"] == 2
        assert result["relations"][("bank", "line")] == "necessary"
        assert set(result["evidence"].values()) == {"optional"}
        assert len(evidence) == 3
        assert result["unique_pairing"] is True
        assert result["unique_evidence"] is False
        for key in ("r1", "r2", "r3"):
            witness = result["evidence_witnesses"][("bank", "line", key)]
            assert witness["with"].triples == frozenset({("bank", "line", key)})
            assert key not in {triple[2] for triple in witness["without"].triples}

    def test_witnesses_are_globally_optimal(self):
        G = nx.MultiGraph()
        G.add_edge("a", "x", weight=1)
        G.add_edge("a", "y", weight=4)
        G.add_edge("b", "x", weight=1)
        G.add_edge("b", "y", weight=1)
        G.add_edge("c", "y", weight=0)
        left = ["a", "b", "c"]
        result, (pairings, evidence) = _assert_matches_brute_force(G, left, ["x", "y"])
        assert result["cardinality"] == 2
        assert result["cost"] == 1
        for item, witness in result["witnesses"]["relations"].items():
            assert witness["with"].pairs in pairings
            assert witness["without"].pairs in pairings
        for item, witness in result["witnesses"]["evidence"].items():
            assert witness["with"].triples in evidence
            assert witness["without"].triples in evidence
        for item, witness in result["witnesses"]["nodes"].items():
            with_pairs = witness["with"].pairs
            without_pairs = witness["without"].pairs
            assert with_pairs in pairings
            assert without_pairs in pairings
            assert any(item in pair for pair in with_pairs)
            assert not any(item in pair for pair in without_pairs)

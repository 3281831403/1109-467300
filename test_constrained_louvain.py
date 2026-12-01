# coding=utf-8
"""
Tests for constrained Louvain (must-link / cannot-link) community detection.
"""
import unittest

import networkx as nx

import community as co
from community import constrained_louvain as ccl


SEED = 42


def small_archive_graph():
    """A1/A2 and B1/B2 are same-base devices, A1-B1 is the strongest link."""
    graph = nx.Graph()
    graph.add_weighted_edges_from([
        ("A1", "A2", 10),
        ("B1", "B2", 10),
        ("A1", "B1", 8),
        ("C", "A1", 3),
        ("C", "A2", 2),
        ("C", "B1", 3),
        ("C", "B2", 2),
    ])
    return graph


def multilevel_archive_graph():
    """Graph whose Louvain run naturally produces two hierarchy levels."""
    graph = nx.Graph()

    def clique(prefix, size, weight):
        nodes = ["{0}{1}".format(prefix, i) for i in range(1, size + 1)]
        for i in range(len(nodes)):
            for j in range(i + 1, len(nodes)):
                graph.add_edge(nodes[i], nodes[j], weight=weight)
        return nodes

    x1 = clique("XA", 3, 10)
    x2 = clique("XD", 3, 10)
    y1 = clique("YB", 3, 10)
    y2 = clique("YE", 3, 10)
    z = clique("ZC", 3, 8)
    nx.relabel_nodes(graph, {
        "XA1": "A1", "XA2": "A2",
        "YB1": "B1", "YB2": "B2",
        "ZC1": "C",
    }, copy=False)
    x1 = ["A1" if node == "XA1" else "A2" if node == "XA2" else node
          for node in x1]
    y1 = ["B1" if node == "YB1" else "B2" if node == "YB2" else node
          for node in y1]
    z = ["C" if node == "ZC1" else node for node in z]

    def connect_all(left, right, weight):
        for first in left:
            for second in right:
                graph.add_edge(first, second, weight=weight)

    connect_all(x1, x2, 3)
    connect_all(y1, y2, 3)
    graph.add_edge("A1", "B1", weight=8)
    connect_all(z, y1, 4)
    connect_all(z, y2, 3)
    connect_all(z, x1, 1)
    return graph, z


class ConstraintCompilationTest(unittest.TestCase):
    def test_must_link_builds_blocks(self):
        graph = small_archive_graph()
        node2block, blocks, forbidden = ccl.build_constraints(
            graph,
            must_link=[("A1", "A2"), ("B1", "B2")],
            cannot_link=[("A2", "B2")],
        )
        self.assertEqual(node2block["A1"], node2block["A2"])
        self.assertEqual(node2block["B1"], node2block["B2"])
        self.assertNotEqual(node2block["A1"], node2block["B1"])
        self.assertEqual(len(blocks), 3)
        self.assertEqual(
            forbidden,
            {frozenset((node2block["A2"], node2block["B2"]))},
        )

    def test_conflict_inside_must_link_reports_pair(self):
        graph = small_archive_graph()
        with self.assertRaises(ccl.ConstraintConflict) as context:
            ccl.build_constraints(
                graph,
                must_link=[("A1", "A2")],
                cannot_link=[("A1", "A2")],
            )
        self.assertEqual(context.exception.conflicts, [("A1", "A2")])

    def test_transitive_conflict_reports_original_pair(self):
        graph = small_archive_graph()
        with self.assertRaises(ccl.ConstraintConflict) as context:
            ccl.build_constraints(
                graph,
                must_link=[("A1", "A2"), ("A2", "C")],
                cannot_link=[("A1", "C")],
            )
        self.assertEqual(context.exception.conflicts, [("A1", "C")])

    def test_unknown_node_rejected(self):
        graph = small_archive_graph()
        with self.assertRaises(ValueError):
            ccl.build_constraints(graph, must_link=[("A1", "nope")])
        with self.assertRaises(ValueError):
            ccl.build_constraints(graph, cannot_link=[("A1", "nope")])


class RepresentativeGraphTest(unittest.TestCase):
    def test_weights_keep_original_totals(self):
        graph = small_archive_graph()
        node2block, blocks, _ = ccl.build_constraints(
            graph, must_link=[("A1", "A2"), ("B1", "B2")]
        )
        representative = ccl.build_representative_graph(
            graph, node2block, blocks
        )
        self.assertEqual(
            graph.size(weight="weight"),
            representative.size(weight="weight"),
        )
        # The strong A1-B1 link keeps its full original weight and is not
        # removed, negated or folded into a self loop.
        self.assertEqual(
            representative[node2block["A1"]][node2block["B1"]]["weight"],
            8,
        )
        self.assertEqual(
            representative[node2block["A1"]][node2block["A1"]]["weight"],
            10,
        )

    def test_strongest_link_survives_compression(self):
        graph = small_archive_graph()
        node2block, blocks, _ = ccl.build_constraints(
            graph, must_link=[("A1", "A2"), ("B1", "B2")]
        )
        representative = ccl.build_representative_graph(
            graph, node2block, blocks
        )
        inter_edges = [
            (u, v, data["weight"])
            for u, v, data in representative.edges(data=True)
            if u != v
        ]
        strongest = max(inter_edges, key=lambda edge: edge[2])
        self.assertEqual(
            {strongest[0], strongest[1]},
            {node2block["A1"], node2block["B1"]},
        )


class ConstrainedPartitionTest(unittest.TestCase):
    def test_constraints_hold_at_every_level(self):
        graph = small_archive_graph()
        must_link = [("A1", "A2"), ("B1", "B2")]
        cannot_link = [("A2", "B2")]
        dendrogram = ccl.constrained_dendrogram(
            graph, must_link=must_link, cannot_link=cannot_link,
            random_state=SEED,
        )
        self.assertGreaterEqual(len(dendrogram), 1)
        for level, partition in enumerate(dendrogram):
            self.assertEqual(set(partition), set(graph.nodes()))
            self.assertEqual(partition["A1"], partition["A2"])
            self.assertEqual(partition["B1"], partition["B2"])
            self.assertNotEqual(partition["A2"], partition["B2"])
            self.assertEqual(
                ccl.level_modularity(dendrogram, graph, level),
                co.modularity(ccl.level_partition(dendrogram, level), graph),
            )

    def test_levels_are_original_node_partitions_and_nested(self):
        graph, _ = multilevel_archive_graph()
        must_link = [("A1", "A2"), ("B1", "B2")]
        dendrogram = ccl.constrained_dendrogram(
            graph, must_link=must_link, cannot_link=[("A2", "B2")],
            random_state=SEED,
        )
        self.assertGreater(len(dendrogram), 1)
        for partition in dendrogram:
            self.assertEqual(set(partition), set(graph.nodes()))
        for lower, upper in zip(dendrogram, dendrogram[1:]):
            groups = {}
            for node, com in lower.items():
                groups.setdefault(com, set()).add(upper[node])
            for upper_labels in groups.values():
                self.assertEqual(len(upper_labels), 1)

    def test_new_cannot_link_invalidates_upper_level_advice(self):
        graph, c_nodes = multilevel_archive_graph()
        must_link = [("A1", "A2"), ("B1", "B2")]
        base_rules = [("A2", "B2")]

        without_rule = ccl.constrained_dendrogram(
            graph, must_link=must_link, cannot_link=base_rules,
            random_state=SEED,
        )
        top_without = ccl.level_partition(
            without_rule, len(without_rule) - 1
        )
        # Before the extra rule, C's group joins B2's community at the top.
        self.assertEqual(top_without["C"], top_without["B2"])

        with_rule = ccl.constrained_dendrogram(
            graph, must_link=must_link,
            cannot_link=base_rules + [("C", "B2")],
            random_state=SEED,
        )
        for partition in with_rule:
            self.assertNotEqual(partition["C"], partition["B2"])
            self.assertNotEqual(partition["A2"], partition["B2"])
            for node in c_nodes:
                self.assertNotEqual(partition[node], partition["B2"])

    def test_fixed_seed_is_reproducible(self):
        graph = small_archive_graph()
        kwargs = dict(
            must_link=[("A1", "A2"), ("B1", "B2")],
            cannot_link=[("A2", "B2")],
            random_state=SEED,
        )
        first = ccl.constrained_dendrogram(graph, **kwargs)
        second = ccl.constrained_dendrogram(graph, **kwargs)
        self.assertEqual(first, second)
        self.assertEqual(
            ccl.constrained_best_partition(graph, **kwargs),
            ccl.constrained_best_partition(graph, **kwargs),
        )

    def test_final_partition_has_no_legal_improving_move(self):
        for resolution in (0.5, 1., 2.):
            graph, _ = multilevel_archive_graph()
            rules = dict(
                must_link=[("A1", "A2"), ("B1", "B2")],
                cannot_link=[("A2", "B2"), ("C", "B2")],
            )
            partition = ccl.constrained_best_partition(
                graph, resolution=resolution, random_state=SEED, **rules
            )
            moves = ccl.legal_improving_moves(
                graph, partition, resolution=resolution, **rules
            )
            self.assertEqual(moves, [])

    def test_forbidden_move_is_not_listed_even_if_attractive(self):
        graph = small_archive_graph()
        # Tip the balance so moving C into the B community would genuinely
        # increase modularity if no cannot-link rule were present.
        graph.add_edge("C", "B2", weight=4)
        node2block, _, _ = ccl.build_constraints(
            graph, must_link=[("A1", "A2"), ("B1", "B2")]
        )
        partition = {
            "A1": 0, "A2": 0, "C": 0,
            "B1": 1, "B2": 1,
        }
        unconstrained_moves = ccl.legal_improving_moves(
            graph, partition,
            must_link=[("A1", "A2"), ("B1", "B2")],
        )
        c_block = node2block["C"]
        b_targets = [
            move for move in unconstrained_moves
            if move[0] == c_block and move[1] == partition["B1"]
        ]
        self.assertTrue(b_targets)

        forbidden_moves = ccl.legal_improving_moves(
            graph, partition,
            must_link=[("A1", "A2"), ("B1", "B2")],
            cannot_link=[("C", "B2")],
        )
        self.assertEqual(
            [move for move in forbidden_moves if move[0] == c_block],
            [],
        )

    def test_initial_partition_must_respect_blocks_and_rules(self):
        graph = small_archive_graph()
        rules = dict(
            must_link=[("A1", "A2"), ("B1", "B2")],
            cannot_link=[("A2", "B2")],
        )
        with self.assertRaises(ValueError):
            ccl.constrained_dendrogram(
                graph,
                partition={"A1": 0, "A2": 1, "B1": 2, "B2": 2, "C": 0},
                random_state=SEED, **rules
            )
        with self.assertRaises(ccl.ConstraintConflict):
            ccl.constrained_dendrogram(
                graph,
                partition={"A1": 0, "A2": 0, "B1": 0, "B2": 0, "C": 1},
                random_state=SEED, **rules
            )

    def test_no_constraints_behaves_as_a_valid_partition(self):
        graph, _ = multilevel_archive_graph()
        dendrogram = ccl.constrained_dendrogram(graph, random_state=SEED)
        for partition in dendrogram:
            self.assertEqual(set(partition), set(graph.nodes()))
        final = ccl.constrained_best_partition(graph, random_state=SEED)
        self.assertEqual(
            ccl.legal_improving_moves(graph, final),
            [],
        )

    def test_directed_graph_rejected(self):
        graph = nx.gn_graph(10)
        with self.assertRaises(TypeError):
            ccl.constrained_dendrogram(graph)

    def test_valid_initial_partition_is_honored(self):
        graph, _ = multilevel_archive_graph()
        must = [("A1", "A2"), ("B1", "B2")]
        cannot = [("A2", "B2")]
        initial = dict((node, index) for index, node in enumerate(graph.nodes()))
        for second in ("A2",):
            initial[second] = initial["A1"]
        initial["B2"] = initial["B1"]
        dendrogram = ccl.constrained_dendrogram(
            graph, must_link=must, cannot_link=cannot,
            partition=initial, random_state=SEED,
        )
        for part in dendrogram:
            self.assertEqual(part["A1"], part["A2"])
            self.assertEqual(part["B1"], part["B2"])
            self.assertNotEqual(part["A2"], part["B2"])

    def test_edgeless_graph_keeps_blocks_separate(self):
        graph = nx.Graph()
        graph.add_nodes_from(["A1", "A2", "B1", "B2", "C"])
        dendrogram = ccl.constrained_dendrogram(
            graph,
            must_link=[("A1", "A2"), ("B1", "B2")],
            cannot_link=[("A2", "B2")],
        )
        partition = ccl.level_partition(dendrogram, 0)
        self.assertEqual(partition["A1"], partition["A2"])
        self.assertEqual(partition["B1"], partition["B2"])
        self.assertNotEqual(partition["A2"], partition["B2"])
        self.assertEqual(
            ccl.legal_improving_moves(
                graph, partition,
                must_link=[("A1", "A2"), ("B1", "B2")],
                cannot_link=[("A2", "B2")],
            ),
            [],
        )

    def test_isolated_nodes_and_self_loops_supported(self):
        graph = small_archive_graph()
        graph.add_node("lonely")
        graph.add_edge("A1", "A1", weight=3)
        partition = ccl.constrained_best_partition(
            graph,
            must_link=[("A1", "A2"), ("B1", "B2")],
            cannot_link=[("A2", "B2")],
            random_state=SEED,
        )
        self.assertIn("lonely", partition)
        self.assertEqual(partition["A1"], partition["A2"])
        self.assertNotEqual(partition["A2"], partition["B2"])

    def test_constraints_hold_on_random_graphs(self):
        import random
        rng = random.Random(SEED)
        for _ in range(20):
            graph = nx.gnp_random_graph(20, 0.25, seed=rng.randrange(10 ** 6))
            for edge in graph.edges():
                graph[edge[0]][edge[1]]["weight"] = rng.randint(1, 5)
            nodes = list(graph.nodes())
            must = [(nodes[0], nodes[1]), (nodes[2], nodes[3])]
            cannot = [(nodes[1], nodes[4])]
            dendrogram = ccl.constrained_dendrogram(
                graph, must_link=must, cannot_link=cannot,
                random_state=SEED,
            )
            for part in dendrogram:
                self.assertEqual(part[nodes[0]], part[nodes[1]])
                self.assertEqual(part[nodes[2]], part[nodes[3]])
                self.assertNotEqual(part[nodes[1]], part[nodes[4]])
            final = ccl.level_partition(dendrogram, len(dendrogram) - 1)
            self.assertEqual(
                ccl.legal_improving_moves(
                    graph, final, must_link=must, cannot_link=cannot
                ),
                [],
            )


if __name__ == '__main__':
    unittest.main()

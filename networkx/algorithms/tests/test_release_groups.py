"""Tests for versioned release groups on top of a MultiDiGraph."""

import gc
import types

import pytest

import networkx as nx
from networkx.algorithms.release_groups import (
    ReleaseGroupHistory,
    ReleaseGroupView,
    ReleasePage,
    ReleaseReceipt,
)

COLD_CHAINS = 10_000


def build_initial_graph():
    """Initial publication from the specification.

    A <-> B, C <-> D, D -> A, and two parallel B -> C references (md/doc).
    B also points at ten thousand mutually disjoint cold-chain entries.
    """
    graph = nx.MultiDiGraph()
    graph.add_edges_from(
        [
            ("A", "B", "k"),
            ("B", "A", "k"),
            ("C", "D", "k"),
            ("D", "C", "k"),
            ("D", "A", "k"),
            ("B", "C", "doc", {}),
        ]
    )
    graph.add_edge("B", "C", "md", report=17)
    for index in range(COLD_CHAINS):
        graph.add_edge("B", f"cold{index}", 0)
        graph.add_edge(
            f"cold{index}", f"cold{index}-tail", 0, frozen=index
        )
    return graph


@pytest.fixture
def history():
    return ReleaseGroupHistory(build_initial_graph(), report_attr="report")


def test_initial_groups(history):
    view = history.view(0)
    hot_group = view.group_of("A")
    assert hot_group == view.group_of("B") == view.group_of("C")
    assert view.group_of("D") == hot_group

    cold_group = view.group_of("cold0")
    assert cold_group != hot_group
    assert view.members(cold_group) == ("cold0",)
    assert view.group_of("cold0-tail") != cold_group
    assert view.members(view.group_of("cold0-tail")) == ("cold0-tail",)
    assert len(view.group_ids()) == 1 + 2 * COLD_CHAINS


def test_report_lookup_across_versions(history):
    initial = history.view(0)
    assert initial.report_number("B", "C", "md") == 17

    first = history.publish(
        added=[("A", "D", "k", {})],
        withdrawn=[("B", "C", "md"), ("B", "C", "doc")],
    )
    view_one = history.view(1)
    with pytest.raises(KeyError):
        view_one.report_number("B", "C", "md")

    second = history.publish(
        added=[("B", "C", "md", {"report": 29})],
        withdrawn=[("A", "D", "k"), ("D", "A", "k")],
    )
    latest = history.view(2)
    assert latest.report_number("B", "C", "md") == 29

    assert initial.report_number("B", "C", "md") == 17
    with pytest.raises(KeyError):
        history.view(1).report_number("B", "C", "md")
    assert first.version == 1 and second.version == 2


def test_first_batch_keeps_group_numbers(history):
    receipt = history.publish(
        added=[("A", "D", "k", {})],
        withdrawn=[("B", "C", "md"), ("B", "C", "doc")],
    )
    assert isinstance(receipt, ReleaseReceipt)
    assert receipt.added == (("A", "D", "k"),)
    assert receipt.withdrawn == (
        ("B", "C", "doc"),
        ("B", "C", "md"),
    )
    assert len(receipt.changes) == 3
    assert all(action == "added" for _, action in receipt.changes[:1])
    assert receipt.splits_merges == ()
    assert set(receipt.group_map[history.view(0).group_of("A")]) == {
        history.view(0).group_of("A")
    }

    view = history.view(1)
    assert view.group_of("A") == history.view(0).group_of("A")
    assert view.group_of("D") == history.view(0).group_of("D")
    assert ("A", "B", "k") in view.edges_between(
        view.group_of("A"), view.group_of("A")
    )
    assert view.edge_data("A", "D", "k") == {}


def test_second_batch_splits_groups(history):
    history.publish(
        added=[("A", "D", "k", {})],
        withdrawn=[("B", "C", "md"), ("B", "C", "doc")],
    )
    initial = history.view(0)
    original_group = initial.group_of("A")

    receipt = history.publish(
        added=[("B", "C", "md", {"report": 29})],
        withdrawn=[("A", "D", "k"), ("D", "A", "k")],
    )
    latest = history.view(2)
    ab = latest.group_of("A")
    cd = latest.group_of("C")
    assert ab == latest.group_of("B")
    assert cd == latest.group_of("D")
    assert ab != cd
    assert latest.members(ab) == ("A", "B")
    assert latest.members(cd) == ("C", "D")

    assert set(receipt.group_map[original_group]) == {ab, cd}
    assert set(receipt.splits_merges) == {
        (original_group, ab),
        (original_group, cd),
    }
    assert latest.edges_between(ab, cd) == (("B", "C", "md"),)
    assert latest.edges_between(cd, ab) == ()


def test_pagination_pinned_to_version(history):
    initial = history.view(0)
    hot_group = initial.group_of("A")
    first_page = initial.outgoing_page(hot_group, page=0, page_size=20)
    assert isinstance(first_page, ReleasePage)
    assert len(first_page.edges) == 20
    assert first_page.page == 0
    assert first_page.page_size == 20

    history.publish(
        added=[("A", "D", "k", {})],
        withdrawn=[("B", "C", "md"), ("B", "C", "doc")],
    )
    history.publish(
        added=[("B", "C", "md", {"report": 29})],
        withdrawn=[("A", "D", "k"), ("D", "A", "k")],
    )

    total = initial.outgoing_count(hot_group)
    seen = list(first_page.edges)
    page_index = 1
    while True:
        page = initial.outgoing_page(hot_group, page=page_index, page_size=20)
        if not page.edges:
            break
        seen.extend(page.edges)
        page_index += 1
    assert len(seen) == total
    assert len(set(seen)) == total
    cold_edges = [edge for edge in seen if edge[1].startswith("cold")]
    assert len(cold_edges) == COLD_CHAINS
    assert page_index == first_page.pages


def test_latest_view_regroups_cold_references(history):
    history.publish(
        added=[("A", "D", "k", {})],
        withdrawn=[("B", "C", "md"), ("B", "C", "doc")],
    )
    history.publish(
        added=[("B", "C", "md", {"report": 29})],
        withdrawn=[("A", "D", "k"), ("D", "A", "k")],
    )
    latest = history.view(2)
    ab = latest.group_of("A")
    assert latest.group_of("B") == ab
    page = latest.outgoing_page(ab, page=0, page_size=20)
    assert len(page.edges) == 20
    all_pages = []
    index = 0
    while True:
        chunk = latest.outgoing_page(ab, page=index, page_size=20)
        if not chunk.edges:
            break
        all_pages.extend(chunk.edges)
        index += 1
    assert len(all_pages) == len(set(all_pages))
    assert sum(edge[1].startswith("cold") for edge in all_pages) == COLD_CHAINS
    assert ("B", "C", "md") in all_pages

    initial_cold_group = history.view(0).group_of("cold0")
    assert latest.group_of("cold0") == initial_cold_group
    assert latest.members(initial_cold_group) == ("cold0",)


def test_publish_does_not_scan_cold_adjacency(history):
    graph = history._graph

    class AdjacencySpy:
        def __init__(self, adjacency):
            self._adjacency = adjacency
            self.visited_nodes = []

        def get(self, node, default=None):
            self.visited_nodes.append(node)
            return self._adjacency.get(node, default)

    succ_spy = AdjacencySpy(graph.succ)
    pred_spy = AdjacencySpy(graph.pred)
    history._graph = types.SimpleNamespace(succ=succ_spy, pred=pred_spy)
    try:
        history.publish(
            added=[("A", "D", "k", {})],
            withdrawn=[("B", "C", "md"), ("B", "C", "doc")],
        )
        receipt = history.publish(
            added=[("B", "C", "md", {"report": 29})],
            withdrawn=[("A", "D", "k"), ("D", "A", "k")],
        )
    finally:
        history._graph = graph
    assert receipt.version == 2
    visited = set(succ_spy.visited_nodes) | set(pred_spy.visited_nodes)
    assert visited <= {"A", "B", "C", "D"}

    v0 = history.view(0)._version
    v2 = history.view(2)._version
    cold_run = history._node_run(v0, "cold0")
    assert history._node_run(v2, "cold0") is cold_run
    assert len(history._node_run(v2, "B")) == 1 + COLD_CHAINS + 1


def test_page_does_not_consume_whole_cold_run(history):
    initial = history.view(0)
    hot_group = initial.group_of("A")
    group_list = history._group_list(initial._version, hot_group)
    b_run = history._node_run(initial._version, "B")
    consumed = []

    class CountingSource:
        def __len__(self):
            return len(b_run)

        def __iter__(self):
            def generator():
                for edge in b_run:
                    consumed.append(edge)
                    yield edge

            return generator()

    original_sources = group_list._sources
    counting_sources = tuple(
        CountingSource() if source is b_run else source
        for source in original_sources
    )
    group_list._sources = counting_sources
    try:
        page = initial.outgoing_page(hot_group, page=0, page_size=20)
        assert len(page.edges) == 20
    finally:
        group_list._sources = original_sources
    assert len(consumed) < 100
    assert len(consumed) < len(b_run)


def test_input_graph_is_unchanged():
    graph = build_initial_graph()
    before = nx.to_dict_of_dicts(graph)
    history = ReleaseGroupHistory(graph)
    history.publish(
        added=[("A", "D", "k", {})],
        withdrawn=[("B", "C", "md"), ("B", "C", "doc")],
    )
    history.publish(
        added=[("B", "C", "md", {"report": 29})],
        withdrawn=[("A", "D", "k"), ("D", "A", "k")],
    )
    assert nx.to_dict_of_dicts(graph) == before
    assert graph["B"]["C"]["md"]["report"] == 17
    assert ("B", "C", "md") in set(graph.edges(keys=True))


def test_invalid_publish_inputs(history):
    with pytest.raises(nx.NetworkXError):
        history.publish(added=[("B", "C", "md", {}, "extra")])
    with pytest.raises(nx.NetworkXError):
        history.publish(withdrawn=[("B", "C")])
    with pytest.raises(nx.NetworkXError):
        history.publish(added=[("B", "C", "doc")])
    with pytest.raises(nx.NetworkXError):
        history.publish(withdrawn=[("B", "C", "missing")])
    history.publish(
        added=[("X", "Y", 0, {})],
        withdrawn=[("B", "C", "md")],
    )
    with pytest.raises(nx.NetworkXError):
        history.publish(added=[("X", "Y", 0)])
    with pytest.raises(nx.NetworkXError):
        history.publish(
            added=[("Z", "W", 0)], withdrawn=[("Z", "W", 0)]
        )


def test_requires_multidigraph():
    with pytest.raises(nx.NetworkXError):
        ReleaseGroupHistory(nx.DiGraph())


def test_group_ids_and_unknown_nodes(history):
    view = history.view()
    with pytest.raises(KeyError):
        view.group_of("missing")
    with pytest.raises(KeyError):
        view.members(10**9)
    with pytest.raises(IndexError):
        history.view(99)
    with pytest.raises(nx.NetworkXError):
        history.view("1")
    assert view.version == 0


def test_merge_and_re_split_round_trip():
    graph = nx.MultiDiGraph()
    graph.add_edge("A", "B", 0)
    graph.add_edge("B", "A", 0)
    graph.add_edge("C", "D", 0)
    graph.add_edge("D", "C", 0)
    history = ReleaseGroupHistory(graph)
    first = history.view(0)
    g_ab = first.group_of("A")
    g_cd = first.group_of("C")
    assert g_ab != g_cd

    merge_receipt = history.publish(
        added=[("B", "C", 0), ("C", "B", 0)]
    )
    assert merge_receipt.group_map[g_ab] == merge_receipt.group_map[g_cd]
    merged = merge_receipt.group_map[g_ab][0]
    assert merged not in (g_ab, g_cd)
    assert history.view(1).members(merged) == ("A", "B", "C", "D")

    split_receipt = history.publish(
        withdrawn=[("B", "C", 0), ("C", "B", 0)]
    )
    latest = history.view(2)
    new_groups = {latest.group_of("A"), latest.group_of("C")}
    assert len(new_groups) == 2
    assert all(gid not in (g_ab, g_cd, merged) for gid in new_groups)
    assert split_receipt.group_map[merged] == tuple(sorted(new_groups))
    assert len(split_receipt.splits_merges) == 2

    re_merge = history.publish(
        added=[
            ("B", "C", 0, {"report": 1}),
            ("C", "B", 0, {"report": 2}),
        ]
    )
    assert history.view(3).group_of("A") == history.view(3).group_of("D")
    assert re_merge.added == (("B", "C", 0), ("C", "B", 0))


def test_parallel_edge_keys_between_groups():
    graph = nx.MultiDiGraph()
    graph.add_edge("A", "B", "back")
    graph.add_edge("B", "A", "back")
    graph.add_edge("C", "D", "back")
    graph.add_edge("D", "C", "back")
    history = ReleaseGroupHistory(graph)
    history.publish(
        added=[("B", "C", "md"), ("B", "C", "doc", {})]
    )
    view = history.view(1)
    g_ab, g_cd = view.group_of("A"), view.group_of("C")
    assert g_ab != g_cd
    assert view.edges_between(g_ab, g_cd) == (
        ("B", "C", "doc"),
        ("B", "C", "md"),
    )
    history.publish(withdrawn=[("B", "C", "md")])
    latest = history.view(2)
    assert latest.edges_between(g_ab, g_cd) == (("B", "C", "doc"),)
    assert latest.edges_between(g_cd, g_ab) == ()


def test_page_out_of_range(history):
    view = history.view(0)
    group = view.group_of("A")
    assert view.outgoing_page(group, page=10_000).edges == ()
    with pytest.raises(nx.NetworkXError):
        view.outgoing_page(group, page_size=0)


def test_receipt_changes_content(history):
    receipt = history.publish(
        added=[("A", "D", "k", {})],
        withdrawn=[("B", "C", "md"), ("B", "C", "doc")],
    )
    actions = dict(receipt.changes)
    assert actions[("A", "D", "k")] == "added"
    assert actions[("B", "C", "md")] == "withdrawn"
    assert actions[("B", "C", "doc")] == "withdrawn"


def test_views_are_independent_and_gc_safe(history):
    initial = history.view(0)
    page = initial.outgoing_page(initial.group_of("A"))
    history.publish(
        added=[("A", "D", "k", {})],
        withdrawn=[("B", "C", "md"), ("B", "C", "doc")],
    )
    history.publish(
        added=[("B", "C", "md", {"report": 29})],
        withdrawn=[("A", "D", "k"), ("D", "A", "k")],
    )
    gc.collect()
    again = initial.outgoing_page(initial.group_of("A"), page=1)
    assert len(again.edges) == 20
    assert isinstance(initial, ReleaseGroupView)
    assert page.edges != again.edges

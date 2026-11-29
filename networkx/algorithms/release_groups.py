"""Versioned release groups for normative references in a directed multigraph.

A *release group* is a strongly connected component of the reference graph:
specifications that can reach each other through directed references are
published together.  References that are not part of a mutual-reachability
cycle are the dependencies between release groups.

The module keeps the full history of published batches on top of an
unchanging :class:`networkx.MultiDiGraph`.  Every batch withdraws old
references and adds new references atomically.  A group keeps its number
when its member set does not change; otherwise the affected groups are split
or merged and new group numbers are minted.

Persistence is node based.  Each node owns an immutable sorted run of its
outgoing references; a group's outgoing list is a lazy merge of the runs of
its members.  A batch rebuilds only the runs of the nodes named in the
batch and only the groups containing those nodes.  Runs and groups of
untouched nodes are shared by reference, so large cold parts of the graph
are never scanned, copied or rewritten, and paging never pre-reads the
remaining pages.
"""

from __future__ import annotations

from heapq import merge as _heap_merge
from itertools import islice
from typing import NamedTuple

import networkx as nx
from networkx.exception import NetworkXError

__all__ = [
    "ReleaseGroupHistory",
    "ReleaseGroupView",
    "ReleaseReceipt",
    "ReleasePage",
]

_MISSING = object()


class _SortKey:
    """Total ordering wrapper for node and edge-key values of mixed types."""

    __slots__ = ("value",)

    def __init__(self, value):
        self.value = value

    def __lt__(self, other):
        a, b = self.value, other.value
        ta, tb = type(a).__name__, type(b).__name__
        if ta != tb:
            return ta < tb
        return a < b

    def __eq__(self, other):
        return self.value == other.value


def _edge_sort_key(edge):
    u, v, key = edge[:3]
    return (_SortKey(u), _SortKey(v), _SortKey(key))


class _FilteredSource:
    """Lazily streams a sorted source with a small edge set removed."""

    __slots__ = ("_base", "_excluded")

    def __init__(self, base, excluded):
        self._base = base
        self._excluded = excluded

    def __iter__(self):
        excluded = self._excluded
        return (edge for edge in self._base if edge not in excluded)


class _LazyEdgeList:
    """Sorted edges merged lazily from persistent sorted runs.

    Every source is itself sorted with :func:`_edge_sort_key`.  Merging and
    filtering happen while iterating, so reading one page never materializes
    the edges of the remaining pages.  The length is maintained
    arithmetically instead of being measured by iteration.
    """

    __slots__ = ("_sources", "_length")

    def __init__(self, sources, length):
        self._sources = tuple(sources)
        self._length = length

    def __len__(self):
        return self._length

    def __iter__(self):
        return _heap_merge(*self._sources, key=_edge_sort_key)

    def page(self, index, page_size):
        start = index * page_size
        if start < 0 or start >= self._length:
            return ()
        iterator = iter(self)
        next(islice(iterator, start, start), None)
        return tuple(islice(iterator, page_size))


class _Version:
    __slots__ = (
        "order",
        "added",
        "removed",
        "group_map",
        "gid_of",
        "members",
        "dead",
        "node_runs",
        "group_lists",
        "prev",
    )

    def __init__(self, order, prev):
        self.order = order
        self.added = {}
        self.removed = frozenset()
        self.group_map = {}
        self.gid_of = {}
        self.members = {}
        self.dead = frozenset()
        self.node_runs = {}
        self.group_lists = {}
        self.prev = prev


class ReleaseReceipt(NamedTuple):
    """Result of publishing one batch.

    .. attribute:: version

        Version number created by the batch (the initial graph is version 0).

    .. attribute:: added

        Sorted tuple of ``(u, v, key)`` references introduced by the batch,
        including references that had been withdrawn earlier and are now
        re-reported.

    .. attribute:: withdrawn

        Sorted tuple of ``(u, v, key)`` references withdrawn by the batch.

    .. attribute:: changes

        Sorted tuple of ``(edge, action)`` pairs for every reference that
        actually changed, where ``action`` is ``"added"`` or ``"withdrawn"``.

    .. attribute:: group_map

        Mapping from every release-group number affected by the batch to a
        tuple of group numbers holding its nodes after the batch.  The tuple
        has one element for unchanged or merged groups and several elements
        for a split.  Equal member sets keep their number.

    .. attribute:: splits_merges

        Sorted ``(old_group, new_group)`` pairs from :attr:`group_map` whose
        group numbers differ, describing where old groups were split into or
        merged into new groups.  It is empty when only references changed.
    """

    version: int
    added: tuple
    withdrawn: tuple
    changes: tuple
    group_map: dict
    splits_merges: tuple


class ReleasePage(NamedTuple):
    """One page of a group's outgoing references.

    .. attribute:: edges

        Tuples ``(u, v, key)`` on this page in a stable total order.

    .. attribute:: page

        Zero-based page index.

    .. attribute:: page_size

        Requested page size.

    .. attribute:: total

        Total number of outgoing references of the group at that version.

    .. attribute:: pages

        Number of pages covering the group.
    """

    edges: tuple
    page: int
    page_size: int
    total: int
    pages: int


class ReleaseGroupView:
    """Read-only query interface pinned to one published version."""

    __slots__ = ("_history", "_version")

    def __init__(self, history, version):
        self._history = history
        self._version = version

    @property
    def version(self):
        """Version number this view is pinned to."""
        return self._version.order

    def group_of(self, node):
        """Return the release-group number of ``node`` at this version."""
        return self._history._gid_of(self._version, node)

    def members(self, group):
        """Return the sorted tuple of specification nodes in ``group``."""
        return self._history._members_of(self._version, group)

    def group_ids(self):
        """Return the tuple of release-group numbers alive at this version."""
        return self._history._group_ids(self._version)

    def edge_data(self, u, v, key=0):
        """Return the attribute dict of a reference, or raise ``KeyError``."""
        data = self._history._edge_lookup(self._version, (u, v, key))
        if data is None:
            raise KeyError((u, v, key))
        return data

    def report_number(self, u, v, key=0):
        """Return the report number stored on ``(u, v, key)``.

        Raises ``KeyError`` when the reference does not exist at this version
        or carries no report number.
        """
        data = self.edge_data(u, v, key)
        report_attr = self._history.report_attr
        if report_attr not in data:
            raise KeyError((u, v, key, report_attr))
        return data[report_attr]

    def edges_between(self, source_group, target_group):
        """Return the actual reference keys connecting two groups.

        The direction matters: only outgoing references from
        ``source_group`` to ``target_group`` alive at this version are
        returned, as a sorted tuple of ``(u, v, key)``.  The answer is built
        from direct adjacency lookups between the group members, so cold
        references outside the queried groups are never scanned.
        """
        sources = self._history._members_of(self._version, source_group)
        targets = self._history._members_of(self._version, target_group)
        return self._history._edges_between(
            self._version, sources, targets
        )

    def outgoing_count(self, group):
        """Return the number of outgoing references of ``group``."""
        return len(self._history._group_list(self._version, group))

    def outgoing_page(self, group, page=0, page_size=20):
        """Return one :class:`ReleasePage` of the group's outgoing references.

        Pages are slices of a stable total order over ``(u, v, key)``.
        Reading a page only materializes the references on that page; the
        remaining pages and the runs of other nodes are not pre-read.
        """
        if page_size <= 0:
            raise NetworkXError("page_size must be a positive integer")
        edge_list = self._history._group_list(self._version, group)
        total = len(edge_list)
        pages = (total + page_size - 1) // page_size if total else 0
        return ReleasePage(
            edge_list.page(page, page_size), page, page_size, total, pages
        )


class ReleaseGroupHistory:
    """Versioned release-group queries over a :class:`MultiDiGraph`.

    The input graph is never modified and is only read while building the
    initial version.  Each subsequent :meth:`publish` call processes just the
    edges of the batch, direct adjacency cells of their endpoints, and the
    small per-batch records of the version chain.  Nodes, runs and groups not
    touched by a batch are shared with the previous version unchanged.

    Parameters
    ----------
    graph : MultiDiGraph
        Reference graph of the initial publication.  Nodes are specification
        documents and parallel edges are parallel references distinguished
        by their edge keys.
    report_attr : str
        Edge attribute holding the report number used by
        :meth:`ReleaseGroupView.report_number`.

    Examples
    --------
    >>> G = nx.MultiDiGraph([(1, 2, "md"), (2, 1, "md")])
    >>> history = ReleaseGroupHistory(G)
    >>> view = history.view()
    >>> view.group_of(1) == view.group_of(2)
    True
    """

    def __init__(self, graph, report_attr="report"):
        if not isinstance(graph, nx.MultiDiGraph):
            raise NetworkXError(
                "ReleaseGroupHistory requires a networkx.MultiDiGraph"
            )
        self._graph = graph
        self.report_attr = report_attr
        self._next_id = 0
        self._known_nodes = set()
        self._versions = []
        self._build_initial(graph)

    def _mint_id(self):
        gid = self._next_id
        self._next_id += 1
        return gid

    def _build_initial(self, graph):
        version = _Version(0, None)
        for node in graph.nodes:
            self._known_nodes.add(node)

        components = list(nx.strongly_connected_components(graph))
        min_node = lambda nodes: min(nodes, key=_SortKey)
        components.sort(key=lambda nodes: _SortKey(min_node(nodes)))

        gid_of = {}
        members = {}
        for component in components:
            gid = self._mint_id()
            ordered = tuple(sorted(component, key=_SortKey))
            members[gid] = ordered
            for node in ordered:
                gid_of[node] = gid

        node_runs = {}
        for node in graph.nodes:
            edges = tuple(
                sorted(
                    (
                        (node, other, key)
                        for other, keyed in graph.succ[node].items()
                        for key in keyed
                    ),
                    key=_edge_sort_key,
                )
            )
            node_runs[node] = _LazyEdgeList((edges,), len(edges))

        edge_store = {}
        for u, v, key, data in graph.edges(keys=True, data=True):
            edge_store[(u, v, key)] = dict(data)

        group_lists = {}
        for gid, member_tuple in members.items():
            sources = tuple(node_runs[node] for node in member_tuple)
            length = sum(len(run) for run in sources)
            group_lists[gid] = _LazyEdgeList(sources, length)

        version.added = edge_store
        version.gid_of = gid_of
        version.members = members
        version.node_runs = node_runs
        version.group_lists = group_lists
        self._versions.append(version)

    @property
    def latest_version(self):
        """Version number of the most recent publication."""
        return self._versions[-1].order

    def view(self, version=None):
        """Return a :class:`ReleaseGroupView`.

        Parameters
        ----------
        version : int, optional
            Version to pin the view to.  Defaults to the latest version.
            Older versions remain queryable after newer batches are published.
        """
        if version is None:
            target = self._versions[-1]
        else:
            if not isinstance(version, int) or isinstance(version, bool):
                raise NetworkXError("version must be an integer")
            if version < 0 or version >= len(self._versions):
                raise IndexError("unknown publication version")
            target = self._versions[version]
        return ReleaseGroupView(self, target)

    def publish(self, added=(), withdrawn=()):
        """Atomically withdraw and add references, creating a new version.

        Parameters
        ----------
        added : iterable
            New references as ``(u, v, key)`` or
            ``(u, v, key, attr_dict)`` tuples.  A reference withdrawn in an
            earlier batch may be re-added, possibly with a new report number.
        withdrawn : iterable
            References to withdraw as ``(u, v, key)`` tuples.

        Returns
        -------
        ReleaseReceipt
            The changed references and the old-to-new release-group mapping.
        """
        prev = self._versions[-1]
        previously_known = set(self._known_nodes)

        added_edges = {}
        for item in added:
            edge, data = self._split_edge_input(item)
            if edge in added_edges:
                raise NetworkXError(f"duplicate added reference: {edge}")
            if self._edge_lookup(prev, edge) is not None:
                raise NetworkXError(f"reference already exists: {edge}")
            added_edges[edge] = data

        withdrawn_edges = set()
        for item in withdrawn:
            edge = self._as_edge(item)
            if edge in withdrawn_edges:
                raise NetworkXError(f"duplicate withdrawn reference: {edge}")
            if edge in added_edges:
                raise NetworkXError(
                    f"reference both added and withdrawn: {edge}"
                )
            if self._edge_lookup(prev, edge) is None:
                raise NetworkXError(f"unknown reference to withdraw: {edge}")
            withdrawn_edges.add(edge)

        touched = set()
        for edge in added_edges:
            touched.update((edge[0], edge[1]))
        for edge in withdrawn_edges:
            touched.update((edge[0], edge[1]))

        affected_nodes = self._reverse_reachable(
            prev, touched, added_edges, withdrawn_edges, previously_known
        )
        old_gids = {
            self._gid_of(prev, node)
            for node in affected_nodes
            if node in previously_known
        }

        small = nx.DiGraph()
        small.add_nodes_from(affected_nodes)
        affected_tuple = tuple(affected_nodes)
        for u in affected_tuple:
            for v in affected_tuple:
                if u == v:
                    continue
                if self._pair_has_live_edge_after(
                    prev, u, v, added_edges, withdrawn_edges
                ):
                    small.add_edge(u, v)

        new_groups = []
        for component in nx.strongly_connected_components(small):
            member_nodes = frozenset(component)
            origins = {
                self._gid_of(prev, node)
                for node in component
                if node in previously_known
            }
            new_groups.append((member_nodes, origins))

        gid_map = {}
        members_override = {}
        gid_of_override = {}
        for member_set, origins in new_groups:
            reuse = None
            for gid in old_gids:
                if member_set == frozenset(self._members_of(prev, gid)):
                    reuse = gid
                    break
            new_gid = reuse if reuse is not None else self._mint_id()
            ordered = tuple(sorted(member_set, key=_SortKey))
            members_override[new_gid] = ordered
            for node in ordered:
                gid_of_override[node] = new_gid
                if node not in self._known_nodes:
                    self._known_nodes.add(node)
            for gid in origins:
                gid_map.setdefault(gid, [])
                if new_gid not in gid_map[gid]:
                    gid_map[gid].append(new_gid)

        node_runs = {}
        for node in touched:
            old_run = (
                self._node_run(prev, node)
                if node in previously_known
                else None
            )
            excluded = frozenset(
                edge for edge in withdrawn_edges if edge[0] == node
            )
            new_edges = tuple(
                sorted(
                    (edge for edge in added_edges if edge[0] == node),
                    key=_edge_sort_key,
                )
            )
            sources = []
            length = 0
            if old_run is not None:
                if excluded:
                    sources.append(_FilteredSource(old_run, excluded))
                    length += len(old_run) - len(excluded)
                else:
                    sources.append(old_run)
                    length += len(old_run)
            if new_edges:
                sources.append(new_edges)
                length += len(new_edges)
            node_runs[node] = _LazyEdgeList(sources, length)

        group_lists = {}
        for new_gid, member_tuple in members_override.items():
            sources = tuple(
                self._node_run(version=prev, node=node, override=node_runs)
                for node in member_tuple
            )
            length = sum(len(run) for run in sources)
            group_lists[new_gid] = _LazyEdgeList(sources, length)

        dead = frozenset(
            gid
            for gid, targets in gid_map.items()
            if targets != [gid]
        )

        version = _Version(len(self._versions), prev)
        version.added = {
            edge: dict(data) for edge, data in added_edges.items()
        }
        version.removed = frozenset(withdrawn_edges)
        version.group_map = {
            gid: tuple(sorted(targets)) for gid, targets in gid_map.items()
        }
        version.gid_of = gid_of_override
        version.members = members_override
        version.dead = dead
        version.node_runs = node_runs
        version.group_lists = group_lists
        self._versions.append(version)

        added_tuple = tuple(sorted(added_edges, key=_edge_sort_key))
        withdrawn_tuple = tuple(sorted(withdrawn_edges, key=_edge_sort_key))
        changes = tuple(
            [(edge, "added") for edge in added_tuple]
            + [(edge, "withdrawn") for edge in withdrawn_tuple]
        )
        splits_merges = tuple(
            sorted(
                (old, new)
                for old, targets in version.group_map.items()
                for new in targets
                if old != new
            )
        )
        return ReleaseReceipt(
            version.order,
            added_tuple,
            withdrawn_tuple,
            changes,
            dict(version.group_map),
            splits_merges,
        )

    @staticmethod
    def _split_edge_input(item):
        if len(item) == 3:
            return tuple(item), {}
        if len(item) == 4:
            u, v, key, data = item
            return (u, v, key), dict(data)
        raise NetworkXError(
            "added references must be (u, v, key) or (u, v, key, attr_dict)"
        )

    @staticmethod
    def _as_edge(item):
        if len(item) != 3:
            raise NetworkXError(
                "withdrawn references must be (u, v, key) tuples"
            )
        return tuple(item)

    def _pair_keys(self, version, u, v):
        keys = set()
        cell = self._graph.succ.get(u, {}).get(v)
        if cell is not None:
            keys.update(cell)
        current = version
        while current is not None:
            if current.prev is not None:
                for edge in current.added:
                    if edge[0] == u and edge[1] == v:
                        keys.add(edge[2])
            current = current.prev
        return keys

    def _pair_keys_after(self, version, u, v, added_edges):
        keys = self._pair_keys(version, u, v)
        for edge in added_edges:
            if edge[0] == u and edge[1] == v:
                keys.add(edge[2])
        return keys

    def _pair_has_live_edge_after(
        self, version, u, v, added_edges, withdrawn_edges
    ):
        for key in self._pair_keys_after(version, u, v, added_edges):
            edge = (u, v, key)
            if edge in withdrawn_edges:
                continue
            if edge in added_edges:
                return True
            if self._edge_lookup(version, edge) is not None:
                return True
        return False

    def _live_predecessors_after(
        self, version, target, added_edges, withdrawn_edges
    ):
        candidates = set()
        pred_cell = self._graph.pred.get(target)
        if pred_cell is not None:
            for source, keyed in pred_cell.items():
                for key in keyed:
                    candidates.add((source, target, key))
        current = version
        while current is not None:
            if current.prev is not None:
                for edge in current.added:
                    if edge[1] == target:
                        candidates.add(edge)
            current = current.prev
        for edge in added_edges:
            if edge[1] == target:
                candidates.add(edge)

        predecessors = set()
        for edge in candidates:
            if edge in withdrawn_edges:
                continue
            if edge in added_edges:
                predecessors.add(edge[0])
            elif self._edge_lookup(version, edge) is not None:
                predecessors.add(edge[0])
        return predecessors

    def _reverse_reachable(
        self, version, seeds, added_edges, withdrawn_edges, known_nodes
    ):
        """Nodes that can reach ``seeds`` after the batch is applied.

        The walk follows only predecessor adjacency cells of the nodes it
        actually visits.  A cold node with no reference back into the
        affected region is never visited, so its outgoing references are
        never scanned.
        """
        reached = set(seeds)
        stack = list(seeds)
        while stack:
            node = stack.pop()
            for predecessor in self._live_predecessors_after(
                version, node, added_edges, withdrawn_edges
            ):
                if predecessor not in reached:
                    reached.add(predecessor)
                    if predecessor in known_nodes:
                        stack.append(predecessor)
        return reached

    def _edge_lookup(self, version, edge):
        current = version
        while current is not None:
            if edge in current.removed:
                return None
            data = current.added.get(edge)
            if data is not None:
                return data
            current = current.prev
        return None

    def _gid_of(self, version, node):
        current = version
        while current is not None:
            gid = current.gid_of.get(node, _MISSING)
            if gid is not _MISSING:
                return gid
            current = current.prev
        raise KeyError(node)

    def _members_of(self, version, group):
        current = version
        while current is not None:
            if group in current.members:
                return current.members[group]
            if group in current.dead:
                raise KeyError(group)
            current = current.prev
        raise KeyError(group)

    def _group_ids(self, version):
        alive = set()
        dead = set()
        current = version
        while current is not None:
            alive.update(current.members)
            dead.update(current.dead)
            current = current.prev
        return tuple(sorted(alive - dead))

    def _node_run(self, version, node, override=None):
        if override is not None and node in override:
            return override[node]
        current = version
        while current is not None:
            run = current.node_runs.get(node, _MISSING)
            if run is not _MISSING:
                return run
            current = current.prev
        raise KeyError(node)

    def _group_list(self, version, group):
        self._members_of(version, group)
        current = version
        while current is not None:
            edge_list = current.group_lists.get(group, _MISSING)
            if edge_list is not _MISSING:
                return edge_list
            current = current.prev
        raise KeyError(group)

    def _edges_between(self, version, sources, targets):
        edges = []
        for u in sources:
            for v in targets:
                for key in self._pair_keys(version, u, v):
                    if self._edge_lookup(version, (u, v, key)) is not None:
                        edges.append((u, v, key))
        return tuple(sorted(edges, key=_edge_sort_key))

# SPDX-License-Identifier: MIT

from typing import Dict, Iterable, List, Optional, Sequence, Set


class ClusterMatchIndex:
    """
    Positional index for clusters that share one template token count.

    A template is a candidate for a query only when, at every position, it has
    either the same literal token or a wildcard parameter. Clusters are added in
    prefix-tree DFS order, so candidate iteration preserves the exact ordering
    used by a full search, including tie-breaking.

    The index is a derived view. Building or querying it never modifies clusters
    or their LRU state.
    """

    __slots__ = ["length", "param_str", "literal_postings", "wildcard_postings", "order"]

    def __init__(self, length: int, param_str: str = "<*>") -> None:
        self.length = length
        self.param_str = param_str
        self.literal_postings: List[Dict[str, Set[int]]] = [{} for _ in range(length)]
        self.wildcard_postings: List[Set[int]] = [set() for _ in range(length)]
        self.order: Dict[int, int] = {}

    def add_cluster(self, cluster_id: int, tokens: Sequence[str]) -> None:
        if cluster_id in self.order:
            return
        if len(tokens) != self.length:
            raise ValueError("template length does not match index length")

        self.order[cluster_id] = len(self.order)
        for position, token in enumerate(tokens):
            if token == self.param_str:
                self.wildcard_postings[position].add(cluster_id)
            else:
                postings = self.literal_postings[position]
                ids = postings.get(token)
                if ids is None:
                    ids = set()
                    postings[token] = ids
                ids.add(cluster_id)

    def get_candidate_ids(self, tokens: Sequence[str]) -> Sequence[int]:
        if len(tokens) != self.length:
            return ()
        if not self.order:
            return ()
        if self.length == 0:
            return sorted(self.order, key=self.order.__getitem__)

        candidates: Optional[Set[int]] = None
        for position, token in enumerate(tokens):
            literal_ids = self.literal_postings[position].get(token)
            wildcard_ids = self.wildcard_postings[position]
            if literal_ids is None:
                if not wildcard_ids:
                    return ()
                position_ids: Iterable[int] = wildcard_ids
            elif wildcard_ids:
                position_ids = literal_ids | wildcard_ids
            else:
                position_ids = literal_ids

            if candidates is None:
                candidates = set(position_ids)
            else:
                candidates.intersection_update(position_ids)

            if not candidates:
                return ()

        assert candidates is not None
        return sorted(candidates, key=self.order.__getitem__)


# Aliases for callers that prefer a more explicit component name.
MatchIndex = ClusterMatchIndex
DrainMatchIndex = ClusterMatchIndex
LengthMatchIndex = ClusterMatchIndex

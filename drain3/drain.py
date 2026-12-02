# SPDX-License-Identifier: MIT
# This file implements the Drain algorithm for log parsing.
# Based on https://github.com/logpai/logparser/blob/master/logparser/Drain/Drain.py by LogPAI team

from abc import ABC, abstractmethod
from typing import cast, Callable, Collection, IO, Iterable, List, Mapping, MutableMapping, \
    MutableSequence, NamedTuple, Optional, Sequence, Tuple, TYPE_CHECKING, TypeVar, Union

from cachetools import LRUCache, Cache

from drain3.rejection import (
    CandidateReport,
    TrainingReport,
    DECISION_ACCEPTED,
    DECISION_NOT_SIMILAR,
    DECISION_REJECTION_BLOCKED,
    CHANGE_CREATED,
    CHANGE_TEMPLATE_CHANGED,
    CHANGE_NONE,
)
from drain3.simple_profiler import Profiler, NullProfiler


class LogCluster:
    __slots__ = ["log_template_tokens", "cluster_id", "size"]

    def __init__(self, log_template_tokens: Iterable[str], cluster_id: int) -> None:
        self.log_template_tokens = tuple(log_template_tokens)
        self.cluster_id = cluster_id
        self.size = 1

    def get_template(self) -> str:
        return ' '.join(self.log_template_tokens)

    def __str__(self) -> str:
        return f"ID={str(self.cluster_id).ljust(5)} : size={str(self.size).ljust(10)}: {self.get_template()}"


class _CandidateScore(NamedTuple):
    cluster: LogCluster
    similarity: float
    param_count: int
    order: int


_T = TypeVar("_T")
if TYPE_CHECKING:
    class _LRUCache(LRUCache[int, Optional[LogCluster]]):
        #  see https://github.com/python/mypy/issues/4148 for this hack
        ...
else:
    _LRUCache = LRUCache

class LogClusterCache(_LRUCache):
    """
    Least Recently Used (LRU) cache which allows callers to conditionally skip
    cache eviction algorithm when accessing elements.
    """

    def __missing__(self, key: int) -> None:
        return None

    def get(self, key: int, _: Union[Optional[LogCluster], _T] = None) -> Optional[LogCluster]:
        """
        Returns the value of the item with the specified key without updating
        the cache eviction algorithm.
        """
        return Cache.__getitem__(self, key)


class Node:
    __slots__ = ["key_to_child_node", "cluster_ids"]

    def __init__(self) -> None:
        self.key_to_child_node: MutableMapping[str, Node] = {}
        self.cluster_ids: Sequence[int] = []


class DrainBase(ABC):
    def __init__(self,
                 depth: int = 4,
                 sim_th: float = 0.4,
                 max_children: int = 100,
                 max_clusters: Optional[int] = None,
                 extra_delimiters: Sequence[str] = (),
                 profiler: Profiler = NullProfiler(),
                 param_str: str = "<*>",
                 parametrize_numeric_tokens: bool = True,
                 rejection_examples: Optional[Mapping[int, Sequence[str]]] = None) -> None:
        """
        Create a new Drain instance.

        :param depth: max depth levels of log clusters. Minimum is 3.
            For example, for depth==4, Root is considered depth level 1.
            Token count is considered depth level 2.
            First log token is considered depth level 3.
            Log clusters below first token node are considered depth level 4.
        :param sim_th: similarity threshold - if percentage of similar tokens for a log message is below this
            number, a new log cluster will be created.
        :param max_children: max number of children of an internal node
        :param max_clusters: max number of tracked clusters (unlimited by default).
            When this number is reached, model starts replacing old clusters
            with a new ones according to the LRU policy.
        :param extra_delimiters: delimiters to apply when splitting log message into words (in addition to whitespace).
        :param parametrize_numeric_tokens: whether to treat tokens that contains at least one digit
            as template parameters.
        :param rejection_examples: optional audit sheet mapping cluster id to verified rejected raw
            log messages. These are hard constraints on template widening only; they are never
            trained on and never change cluster sizes.
        """
        if depth < 3:
            raise ValueError("depth argument must be at least 3")

        self.log_cluster_depth = depth
        self.max_node_depth = depth - 2  # max depth of a prefix tree node, starting from zero
        self.sim_th = sim_th
        self.max_children = max_children
        self.root_node = Node()
        self.profiler = profiler
        self.extra_delimiters = extra_delimiters
        self.max_clusters = max_clusters
        self.param_str = param_str
        self.parametrize_numeric_tokens = parametrize_numeric_tokens

        self.id_to_cluster: MutableMapping[int, Optional[LogCluster]] = \
            {} if max_clusters is None else LogClusterCache(maxsize=max_clusters)
        self.clusters_counter = 0

        # Verified rejection counter-examples per designated cluster id.
        # Stored as raw log originals; normalization (masking/delimiters) is
        # applied at check time by the caller-provided tokenizer.
        self.rejection_examples: MutableMapping[int, List[str]] = {}
        if rejection_examples:
            for cluster_id, examples in rejection_examples.items():
                self.rejection_examples[int(cluster_id)] = [str(example) for example in examples]

    def add_rejection_examples(self, cluster_id: int, examples: Sequence[str]) -> None:
        """Attach verified rejection originals to a designated cluster id."""
        bucket = self.rejection_examples.setdefault(int(cluster_id), [])
        for example in examples:
            text = str(example)
            if text not in bucket:
                bucket.append(text)

    def get_rejection_examples(self, cluster_id: int) -> Tuple[str, ...]:
        """Return the registered raw rejection originals for a cluster id."""
        return tuple(self.rejection_examples.get(int(cluster_id), ()))

    @property
    def clusters(self) -> Collection[LogCluster]:
        return cast(Collection[LogCluster], self.id_to_cluster.values())

    @staticmethod
    def has_numbers(s: Iterable[str]) -> bool:
        return any(char.isdigit() for char in s)

    def fast_match(self,
                   cluster_ids: Collection[int],
                   tokens: Sequence[str],
                   sim_th: float,
                   include_params: bool) -> Optional[LogCluster]:
        """
        Find the best match for a log message (represented as tokens) versus a list of clusters
        :param cluster_ids: List of clusters to match against (represented by their IDs)
        :param tokens: the log message, separated to tokens.
        :param sim_th: minimum required similarity threshold (None will be returned in no clusters reached it)
        :param include_params: consider tokens matched to wildcard parameters in similarity threshold.
        :return: Best match cluster or None
        """
        match_cluster = None

        max_sim: Union[int, float] = -1
        max_param_count = -1
        max_cluster = None

        for cluster_id in cluster_ids:
            # Try to retrieve cluster from cache with bypassing eviction
            # algorithm as we are only testing candidates for a match.
            cluster = self.id_to_cluster.get(cluster_id)
            if cluster is None:
                continue
            cur_sim, param_count = self.get_seq_distance(cluster.log_template_tokens, tokens, include_params)
            if cur_sim > max_sim or (cur_sim == max_sim and param_count > max_param_count):
                max_sim = cur_sim
                max_param_count = param_count
                max_cluster = cluster

        if max_sim >= sim_th:
            match_cluster = max_cluster

        return match_cluster

    def print_tree(self, file: Optional[IO[str]] = None, max_clusters: int = 5) -> None:
        self.print_node("root", self.root_node, 0, file, max_clusters)

    def print_node(self, token: str, node: Node, depth: int, file: Optional[IO[str]], max_clusters: int) -> None:
        out_str = '\t' * depth

        if depth == 0:
            out_str += f'<{token}>'
        elif depth == 1:
            if token.isdigit():
                out_str += f'<L={token}>'
            else:
                out_str += f'<{token}>'
        else:
            out_str += f'"{token}"'

        if len(node.cluster_ids) > 0:
            out_str += f" (cluster_count={len(node.cluster_ids)})"

        print(out_str, file=file)

        for token, child in node.key_to_child_node.items():
            self.print_node(token, child, depth + 1, file, max_clusters)

        for cid in node.cluster_ids[:max_clusters]:
            cluster = self.id_to_cluster[cid]
            out_str = '\t' * (depth + 1) + str(cluster)
            print(out_str, file=file)

    def get_content_as_tokens(self, content: str) -> Sequence[str]:
        content = content.strip()
        for delimiter in self.extra_delimiters:
            content = content.replace(delimiter, " ")
        content_tokens = content.split()
        return content_tokens

    def resolve_search_leaf(self, root_node: Node, tokens: Sequence[str]) -> Optional[Node]:
        """Resolve the prefix-tree leaf node that holds the candidate clusters
        for ``tokens`` using the standard Drain traversal.

        This is the node whose ``cluster_ids`` are evaluated by ``tree_search``
        / ``fast_match``. Returns ``None`` when the tree has no compatible
        prefix (which makes the original search return no match).
        """
        # at first level, children are grouped by token (word) count
        token_count = len(tokens)
        cur_node = root_node.key_to_child_node.get(str(token_count))

        # no template with same token count yet
        if cur_node is None:
            return None

        # find the leaf node for this log - a path of nodes matching the first N tokens (N=tree depth)
        cur_node_depth = 1
        for token in tokens:
            # at max depth
            if cur_node_depth >= self.max_node_depth:
                break

            # this is last token
            if cur_node_depth == token_count:
                break

            key_to_child_node = cur_node.key_to_child_node
            next_node = key_to_child_node.get(token)
            if next_node is None:  # no exact next token exist, try wildcard node
                next_node = key_to_child_node.get(self.param_str)
            if next_node is None:  # no wildcard node exist
                return None

            cur_node = next_node
            cur_node_depth += 1

        return cur_node

    def rank_leaf_candidates(self,
                            cluster_ids: Collection[int],
                            tokens: Sequence[str]) -> List[_CandidateScore]:
        """Evaluate every leaf candidate with the original distance rule and
        return them in the original ``fast_match`` selection order:
        descending similarity, then descending wildcard-param count, with the
        leaf ``cluster_ids`` order breaking exact ties.

        No cluster is mutated and cache eviction state is not touched (the
        cache ``get`` override bypasses LRU updates).
        """
        scores: List[_CandidateScore] = []
        for order, cluster_id in enumerate(cluster_ids):
            # Try to retrieve cluster from cache with bypassing eviction
            # algorithm as we are only testing candidates for a match.
            cluster = self.id_to_cluster.get(cluster_id)
            if cluster is None:
                continue
            cur_sim, param_count = self.get_seq_distance(cluster.log_template_tokens, tokens,
                                                          include_params=False)
            scores.append(_CandidateScore(cluster=cluster,
                                          similarity=float(cur_sim),
                                          param_count=int(param_count),
                                          order=order))
        scores.sort(key=lambda score: (-score.similarity, -score.param_count, score.order))
        return scores

    def tokenize_rejection_example(self,
                                  raw_example: str,
                                  rejection_tokenizer: Optional[Callable[[str], Sequence[str]]]
                                  = None) -> Sequence[str]:
        """Normalize a verified rejection original with the same masking and
        delimiter conventions used for training rows.

        ``rejection_tokenizer`` is supplied by ``TemplateMiner`` so that the
        configured masking instructions are applied; when absent (plain
        ``Drain`` usage) only the configured extra delimiters are applied.
        """
        if rejection_tokenizer is not None:
            return list(rejection_tokenizer(raw_example))
        return self.get_content_as_tokens(raw_example)

    def template_covers(self, template_tokens: Sequence[str], message_tokens: Sequence[str]) -> bool:
        """Return True when ``template_tokens`` fully accepts ``message_tokens``:
        equal length and every literal template token matches while wildcard
        (``param_str``) positions absorb any token. This is the perfect-match
        criterion used by template matching (similarity 1.0 with parameters
        included).
        """
        if len(template_tokens) != len(message_tokens):
            return False
        sim, _ = self.get_seq_distance(template_tokens, message_tokens, include_params=True)
        return sim >= 1.0

    def find_blocking_rejection_examples(self,
                                         cluster_id: int,
                                         proposed_template_tokens: Sequence[str],
                                         rejection_tokenizer: Optional[Callable[[str], Sequence[str]]]
                                         = None) -> List[str]:
        """Return the registered rejection originals that the *proposed*
        template widening would newly cover for ``cluster_id``.

        The returned texts are the raw audit-sheet originals, so the training
        report can name the exact counter-example that blocks the update.
        """
        blocking: List[str] = []
        for raw_example in self.rejection_examples.get(int(cluster_id), ()):
            rejection_tokens = self.tokenize_rejection_example(raw_example, rejection_tokenizer)
            if self.template_covers(proposed_template_tokens, rejection_tokens):
                blocking.append(raw_example)
        return blocking

    def add_log_message_detailed(self,
                                 content: str,
                                 rejection_tokenizer: Optional[Callable[[str], Sequence[str]]]
                                 = None) -> TrainingReport:
        """Train one masked log row with rejection-evidence constraints.

        Candidates are evaluated in the original similarity/ranking order.
        A candidate that is below ``sim_th`` is reported as
        ``not_similar``. A candidate above the threshold is tried as a dry
        run: the widened template is computed but not committed; if it would
        cover any rejection example registered for that cluster, the update
        is skipped (``rejection_blocked``, with the specific counter-examples)
        and the next ranked candidate is considered. The first safe candidate
        is committed exactly like the original Drain update (template merge
        and size increment). If no candidate accepts the row, a new cluster
        is created as usual.

        Rejection examples are never trained on and never modify counts.
        """
        content_tokens = list(self.get_content_as_tokens(content))
        guard_active = bool(self.rejection_examples)

        if self.profiler:
            self.profiler.start_section("tree_search")
        leaf_node = self.resolve_search_leaf(self.root_node, content_tokens)
        candidate_scores = self.rank_leaf_candidates(
            leaf_node.cluster_ids if leaf_node is not None else (), content_tokens)
        if self.profiler:
            self.profiler.end_section()

        candidate_reports: List[CandidateReport] = []
        blocking_examples: List[str] = []
        blocked_candidate_ids: List[int] = []
        # Dry-run evaluation of every ranked candidate. Trials never mutate
        # cluster state, so all candidates can be classified for the report
        # before the single winning update is committed.
        pending_accept: Optional[Tuple[_CandidateScore, Tuple[str, ...], Tuple[str, ...], int]] = None
        rank = 0

        for score in candidate_scores:
            rank += 1
            cluster = score.cluster
            threshold_met = score.similarity >= self.sim_th
            template_before = tuple(cluster.log_template_tokens)
            template_before_str = cluster.get_template()

            if not threshold_met:
                candidate_reports.append(CandidateReport(
                    cluster_id=cluster.cluster_id,
                    rank=rank,
                    similarity=score.similarity,
                    param_count=score.param_count,
                    threshold=self.sim_th,
                    threshold_met=False,
                    decision=DECISION_NOT_SIMILAR,
                    change_type=None,
                    template_before=template_before,
                    template_after=template_before,
                    proposed_template=template_before_str,
                    blocking_examples=(),
                    reason=(f"similarity {score.similarity:.4f} is below threshold "
                            f"{self.sim_th:.4f}")))
                continue

            # Dry-run the template widening without mutating the cluster.
            proposed_tokens = tuple(self.create_template(content_tokens,
                                                          cluster.log_template_tokens))
            proposed_template_str = ' '.join(proposed_tokens)
            blockers = self.find_blocking_rejection_examples(
                cluster.cluster_id, proposed_tokens, rejection_tokenizer)

            if blockers:
                blocked_candidate_ids.append(cluster.cluster_id)
                blocking_examples.extend(blockers)
                candidate_reports.append(CandidateReport(
                    cluster_id=cluster.cluster_id,
                    rank=rank,
                    similarity=score.similarity,
                    param_count=score.param_count,
                    threshold=self.sim_th,
                    threshold_met=True,
                    decision=DECISION_REJECTION_BLOCKED,
                    change_type=None,
                    template_before=template_before,
                    template_after=template_before,
                    proposed_template=proposed_template_str,
                    blocking_examples=tuple(blockers),
                    reason=("proposed template widening would match verified rejection "
                            f"example(s): {', '.join(blockers)}; update skipped")))
                continue

            if pending_accept is None:
                report_index = len(candidate_reports)
                pending_accept = (score, proposed_tokens, template_before, report_index)
                candidate_reports.append(CandidateReport(
                    cluster_id=cluster.cluster_id,
                    rank=rank,
                    similarity=score.similarity,
                    param_count=score.param_count,
                    threshold=self.sim_th,
                    threshold_met=True,
                    decision=DECISION_ACCEPTED,
                    change_type=CHANGE_NONE,
                    template_before=template_before,
                    template_after=template_before,
                    proposed_template=proposed_template_str,
                    blocking_examples=(),
                    reason="candidate passes threshold and rejection guard"))
            else:
                # A later candidate also qualifies but the earlier ranked one
                # wins; record it as accepted-eligible but not selected.
                candidate_reports.append(CandidateReport(
                    cluster_id=cluster.cluster_id,
                    rank=rank,
                    similarity=score.similarity,
                    param_count=score.param_count,
                    threshold=self.sim_th,
                    threshold_met=True,
                    decision=DECISION_ACCEPTED,
                    change_type=None,
                    template_before=template_before,
                    template_after=template_before,
                    proposed_template=proposed_template_str,
                    blocking_examples=(),
                    reason="qualifies but an earlier ranked candidate was selected"))

        if pending_accept is not None:
            score, proposed_tokens, template_before, winning_report_index = pending_accept
            cluster = score.cluster

            # Commit the winning candidate's update exactly like the original Drain.
            if self.profiler:
                self.profiler.start_section("cluster_exist")
            if proposed_tokens == template_before:
                update_type = CHANGE_NONE
                template_after = template_before
                reason = "matched and template unchanged"
            else:
                cluster.log_template_tokens = proposed_tokens
                template_after = proposed_tokens
                update_type = CHANGE_TEMPLATE_CHANGED
                reason = "accepted; template widened with new content"
            cluster.size += 1
            # Touch cluster to update its state in the cache.
            # noinspection PyStatementEffect
            self.id_to_cluster[cluster.cluster_id]
            if self.profiler:
                self.profiler.end_section()

            winning = candidate_reports[winning_report_index]
            candidate_reports[winning_report_index] = CandidateReport(
                cluster_id=winning.cluster_id,
                rank=winning.rank,
                similarity=winning.similarity,
                param_count=winning.param_count,
                threshold=winning.threshold,
                threshold_met=winning.threshold_met,
                decision=DECISION_ACCEPTED,
                change_type=update_type,
                template_before=winning.template_before,
                template_after=template_after,
                proposed_template=winning.proposed_template,
                blocking_examples=(),
                reason=reason)

            return TrainingReport(
                cluster=cluster,
                change_type=update_type,
                cluster_id=cluster.cluster_id,
                cluster_size=cluster.size,
                template_mined=cluster.get_template(),
                cluster_count=len(self.clusters),
                created=False,
                selected_cluster_id=cluster.cluster_id,
                candidates=tuple(candidate_reports),
                blocking_examples=tuple(blocking_examples),
                blocked_candidate_ids=tuple(blocked_candidate_ids),
                rejection_guard_active=guard_active,
                tokens=tuple(content_tokens))

        # No existing candidate accepted the row - create a new cluster as usual.
        if self.profiler:
            self.profiler.start_section("create_cluster")
        self.clusters_counter += 1
        cluster_id = self.clusters_counter
        new_cluster = LogCluster(content_tokens, cluster_id)
        self.id_to_cluster[cluster_id] = new_cluster
        self.add_seq_to_prefix_tree(self.root_node, new_cluster)
        if self.profiler:
            self.profiler.end_section()

        return TrainingReport(
            cluster=new_cluster,
            change_type=CHANGE_CREATED,
            cluster_id=cluster_id,
            cluster_size=new_cluster.size,
            template_mined=new_cluster.get_template(),
            cluster_count=len(self.clusters),
            created=True,
            selected_cluster_id=cluster_id,
            candidates=tuple(candidate_reports),
            blocking_examples=tuple(blocking_examples),
            blocked_candidate_ids=tuple(blocked_candidate_ids),
            rejection_guard_active=guard_active,
            tokens=tuple(content_tokens))

    def add_log_message(self, content: str) -> Tuple[LogCluster, str]:
        # The detailed implementation preserves the original Drain behavior
        # (same search, ranking, template merge and count updates) and adds the
        # rejection-evidence guard and per-candidate report.
        report = self.add_log_message_detailed(content)
        return report.cluster, report.change_type

    def get_total_cluster_size(self) -> int:
        size = 0
        for c in self.id_to_cluster.values():
            size += cast(LogCluster, c).size
        return size

    def get_clusters_ids_for_seq_len(self, seq_fir: Union[int, str]) -> Collection[int]:
        """
        seq_fir: int/str - the first token of the sequence
        Return all clusters with the specified count of tokens
        """

        def append_clusters_recursive(node: Node, id_list_to_fill: MutableSequence[int]) -> None:
            id_list_to_fill.extend(node.cluster_ids)
            for child_node in node.key_to_child_node.values():
                append_clusters_recursive(child_node, id_list_to_fill)

        cur_node = self.root_node.key_to_child_node.get(str(seq_fir))

        # no template with same token count
        if cur_node is None:
            return []

        target: MutableSequence[int] = []
        append_clusters_recursive(cur_node, target)
        return target

    @abstractmethod
    def tree_search(self,
                    root_node: Node,
                    tokens: Sequence[str],
                    sim_th: float,
                    include_params: bool) -> Optional[LogCluster]:
        ...

    @abstractmethod
    def add_seq_to_prefix_tree(self, root_node: Node, cluster: LogCluster) -> None:
        ...

    @abstractmethod
    def get_seq_distance(self, seq1: Sequence[str], seq2: Sequence[str], include_params: bool) -> Tuple[float, int]:
        ...

    @abstractmethod
    def create_template(self, seq1: Sequence[str], seq2: Sequence[str]) -> Sequence[str]:
        ...

    @abstractmethod
    def match(self, content: str, full_search_strategy: str = "never") -> Optional[LogCluster]:
        ...


class Drain(DrainBase):

    def tree_search(self,
                    root_node: Node,
                    tokens: Sequence[str],
                    sim_th: float,
                    include_params: bool) -> Optional[LogCluster]:

        # at first level, children are grouped by token (word) count
        token_count = len(tokens)
        cur_node = root_node.key_to_child_node.get(str(token_count))

        # no template with same token count yet
        if cur_node is None:
            return None

        # handle case of empty log string - return the single cluster in that group
        if token_count == 0:
            return self.id_to_cluster.get(cur_node.cluster_ids[0])

        # find the leaf node for this log - a path of nodes matching the first N tokens (N=tree depth)
        cur_node_depth = 1
        for token in tokens:
            # at max depth
            if cur_node_depth >= self.max_node_depth:
                break

            # this is last token
            if cur_node_depth == token_count:
                break

            key_to_child_node = cur_node.key_to_child_node
            cur_node = key_to_child_node.get(token)
            if cur_node is None:  # no exact next token exist, try wildcard node
                cur_node = key_to_child_node.get(self.param_str)
            if cur_node is None:  # no wildcard node exist
                return None

            cur_node_depth += 1

        # get best match among all clusters with same prefix, or None if no match is above sim_th
        cluster = self.fast_match(cur_node.cluster_ids, tokens, sim_th, include_params)
        return cluster

    def add_seq_to_prefix_tree(self, root_node: Node, cluster: LogCluster) -> None:
        token_count = len(cluster.log_template_tokens)
        token_count_str = str(token_count)
        if token_count_str not in root_node.key_to_child_node:
            first_layer_node = Node()
            root_node.key_to_child_node[token_count_str] = first_layer_node
        else:
            first_layer_node = root_node.key_to_child_node[token_count_str]

        cur_node = first_layer_node

        # handle case of empty log string
        if token_count == 0:
            cur_node.cluster_ids = [cluster.cluster_id]
            return

        current_depth = 1
        for token in cluster.log_template_tokens:

            # if at max depth or this is last token in template - add current log cluster to the leaf node
            if current_depth >= self.max_node_depth or current_depth >= token_count:
                # clean up stale clusters before adding a new one.
                new_cluster_ids = []
                for cluster_id in cur_node.cluster_ids:
                    if cluster_id in self.id_to_cluster:
                        new_cluster_ids.append(cluster_id)
                new_cluster_ids.append(cluster.cluster_id)
                cur_node.cluster_ids = new_cluster_ids
                break

            # if token not matched in this layer of existing tree.
            if token not in cur_node.key_to_child_node:
                if self.parametrize_numeric_tokens and self.has_numbers(token):
                    if self.param_str not in cur_node.key_to_child_node:
                        new_node = Node()
                        cur_node.key_to_child_node[self.param_str] = new_node
                        cur_node = new_node
                    else:
                        cur_node = cur_node.key_to_child_node[self.param_str]

                else:
                    if self.param_str in cur_node.key_to_child_node:
                        if len(cur_node.key_to_child_node) < self.max_children:
                            new_node = Node()
                            cur_node.key_to_child_node[token] = new_node
                            cur_node = new_node
                        else:
                            cur_node = cur_node.key_to_child_node[self.param_str]
                    else:
                        if len(cur_node.key_to_child_node) + 1 < self.max_children:
                            new_node = Node()
                            cur_node.key_to_child_node[token] = new_node
                            cur_node = new_node
                        elif len(cur_node.key_to_child_node) + 1 == self.max_children:
                            new_node = Node()
                            cur_node.key_to_child_node[self.param_str] = new_node
                            cur_node = new_node
                        else:
                            cur_node = cur_node.key_to_child_node[self.param_str]

            # if the token is matched
            else:
                cur_node = cur_node.key_to_child_node[token]

            current_depth += 1

    # seq1 is a template, seq2 is the log to match
    def get_seq_distance(self, seq1: Sequence[str], seq2: Sequence[str], include_params: bool) -> Tuple[float, int]:
        assert len(seq1) == len(seq2)

        # sequences are empty - full match
        if len(seq1) == 0:
            return 1.0, 0

        sim_tokens = 0
        param_count = 0

        for token1, token2 in zip(seq1, seq2):
            if token1 == self.param_str:
                param_count += 1
                continue
            if token1 == token2:
                sim_tokens += 1

        if include_params:
            sim_tokens += param_count

        ret_val = float(sim_tokens) / len(seq1)

        return ret_val, param_count

    def create_template(self, seq1: Sequence[str], seq2: Sequence[str]) -> Sequence[str]:
        """
        Loop through two sequences and create a template sequence that
        replaces unmatched tokens with the parameter string.
        
        :param seq1: first sequence
        :param seq2: second sequence
        :return: template sequence with param_str in place of unmatched tokens
        """
        assert len(seq1) == len(seq2)
        return [token2 if token1 == token2 else self.param_str for token1, token2 in zip(seq1, seq2)]

    def match(self, content: str, full_search_strategy: str = "never") -> Optional[LogCluster]:
        """
        Match log message against an already existing cluster.
        Match shall be perfect (sim_th=1.0).
        New cluster will not be created as a result of this call, nor any cluster modifications.

        :param content: log message to match
        :param full_search_strategy: when to perform full cluster search.
            (1) "never" is the fastest, will always perform a tree search [O(log(n)] but might produce
            false negatives (wrong mismatches) on some edge cases;
            (2) "fallback" will perform a linear search [O(n)] among all clusters with the same token count, but only in
            case tree search found no match.
            It should not have false negatives, however tree-search may find a non-optimal match with
            more wildcard parameters than necessary;
            (3) "always" is the slowest. It will select the best match among all known clusters, by always evaluating
            all clusters with the same token count, and selecting the cluster with perfect all token match and least
            count of wildcard matches.
        :return: Matched cluster or None if no match found.
        """

        assert full_search_strategy in ["always", "never", "fallback"]

        required_sim_th = 1.0
        content_tokens = self.get_content_as_tokens(content)

        # consider for future improvement:
        # It is possible to implement a recursive tree_search (first try exact token match and fallback to
        # wildcard match). This will be both accurate and more efficient than the linear full search
        # also fast match can be optimized when exact match is required by early
        # quitting on less than exact cluster matches.
        def full_search() -> Optional[LogCluster]:
            all_ids = self.get_clusters_ids_for_seq_len(len(content_tokens))
            cluster = self.fast_match(all_ids, content_tokens, required_sim_th, include_params=True)
            return cluster

        if full_search_strategy == "always":
            return full_search()

        match_cluster = self.tree_search(self.root_node, content_tokens, required_sim_th, include_params=True)
        if match_cluster is not None:
            return match_cluster

        if full_search_strategy == "never":
            return None

        return full_search()

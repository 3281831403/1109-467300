# Copyright 2026 Tenacity contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
# http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Plumbing for repo-scoped retry rules and optional decision details.

This module is the shared, dependency-free core used by the synchronous
rules in :mod:`tenacity.decision`, the asynchronous rules in
:mod:`tenacity.asyncio.retry` and the instrumented composites in
:mod:`tenacity.retry`. Nothing here is imported unless the feature is
used, and when no decision detail is requested every helper degrades to
a no-op so the historical call order and call counts are preserved.
"""

import contextlib
import dataclasses
import typing as t

if t.TYPE_CHECKING:
    from tenacity import RetryCallState

#: The rule ran and produced a verdict.
STATUS_EVALUATED = "evaluated"
#: The rule actually queried the repository for this attempt.
STATUS_QUERIED = "queried"
#: The rule reused the verdict already recorded for this attempt and repo.
STATUS_REUSED = "reused"
#: The rule was never reached because a sibling short-circuited.
STATUS_SHORT_CIRCUITED = "short_circuited"
#: The rule raised instead of producing a verdict.
STATUS_ERROR = "error"


@dataclasses.dataclass
class DecisionNode:
    """One step of a retry decision.

    ``rule`` names the rule that was considered, ``repo`` the repository
    whose licence was in effect (``None`` when the step is not scoped to
    a repository), ``status`` how the verdict was obtained (one of the
    ``STATUS_*`` constants), ``result`` the verdict if any, ``query``
    and ``value`` what was actually looked up for query rules, and
    ``error`` the exception the step raised, if it did.
    """

    rule: str
    repo: str | None = None
    status: str = STATUS_EVALUATED
    result: bool | None = None
    query: str | None = None
    value: t.Any = None
    error: BaseException | None = None
    children: list["DecisionNode"] = dataclasses.field(default_factory=list)

    def walk(self) -> t.Iterator["DecisionNode"]:
        """Yield this node and every descendant, depth first."""
        yield self
        for child in self.children:
            yield from child.walk()

    def find_all(self, rule: str) -> list["DecisionNode"]:
        """Return every node in the subtree named ``rule``."""
        return [node for node in self.walk() if node.rule == rule]


@dataclasses.dataclass
class DecisionDetail:
    """The decision tree of a single retry evaluation."""

    roots: list[DecisionNode] = dataclasses.field(default_factory=list)

    @property
    def result(self) -> bool | None:
        """The verdict of the last root node, if any."""
        return self.roots[-1].result if self.roots else None

    def walk(self) -> t.Iterator[DecisionNode]:
        """Yield every node of the detail, depth first."""
        for root in self.roots:
            yield from root.walk()

    def find_all(self, rule: str) -> list[DecisionNode]:
        """Return every node named ``rule``."""
        return [node for node in self.walk() if node.rule == rule]

    def format(self) -> str:
        """Render the detail as an indented, human readable tree."""
        lines: list[str] = []

        def visit(node: DecisionNode, depth: int) -> None:
            parts = [node.rule]
            if node.repo is not None:
                parts.append(f"repo={node.repo}")
            parts.append(f"status={node.status}")
            if node.result is not None:
                parts.append(f"result={node.result}")
            if node.query is not None:
                parts.append(f"query={node.query}")
            if node.error is not None:
                parts.append(f"error={node.error!r}")
            lines.append("  " * depth + " ".join(parts))
            for child in node.children:
                visit(child, depth + 1)

        for root in self.roots:
            visit(root, 0)
        return "\n".join(lines)


class DecisionRecorder:
    """Collects :class:`DecisionNode` trees during one retry evaluation."""

    def __init__(self) -> None:
        self.roots: list[DecisionNode] = []
        self._stack: list[DecisionNode] = []

    @property
    def children_count(self) -> int:
        """Number of nodes already recorded at the current depth."""
        if self._stack:
            return len(self._stack[-1].children)
        return len(self.roots)

    def add(self, node: DecisionNode) -> DecisionNode:
        """Append ``node`` at the current depth and return it."""
        if self._stack:
            self._stack[-1].children.append(node)
        else:
            self.roots.append(node)
        return node

    @contextlib.contextmanager
    def node(self, rule: str, repo: str | None = None) -> t.Iterator[DecisionNode]:
        """Open a node so nested recordings become its children."""
        node = self.add(DecisionNode(rule=rule, repo=repo))
        self._stack.append(node)
        try:
            yield node
        finally:
            self._stack.pop()


_RECORDER_ATTR = "_decision_recorder"
_REPO_ATTR = "_decision_current_repo"
_CACHE_ATTR = "_decision_query_cache"


def get_recorder(retry_state: "RetryCallState") -> DecisionRecorder | None:
    """Return the recorder active on ``retry_state``, if any."""
    return getattr(retry_state, _RECORDER_ATTR, None)


@contextlib.contextmanager
def record_decisions(retry_state: "RetryCallState") -> t.Iterator[DecisionRecorder]:
    """Attach a fresh recorder to ``retry_state`` for one evaluation."""
    recorder = DecisionRecorder()
    previous = getattr(retry_state, _RECORDER_ATTR, None)
    setattr(retry_state, _RECORDER_ATTR, recorder)
    try:
        yield recorder
    finally:
        setattr(retry_state, _RECORDER_ATTR, previous)


def repo_key(repo: t.Any) -> t.Any:
    """Return the cache key identifying ``repo``."""
    return getattr(repo, "name", repo)


def repo_name(repo: t.Any) -> str | None:
    """Return the display name of ``repo``."""
    if repo is None:
        return None
    return str(repo_key(repo))


def current_repo(retry_state: "RetryCallState") -> t.Any:
    """Return the repository the evaluation is currently scoped to."""
    return getattr(retry_state, _REPO_ATTR, None)


def current_repo_name(retry_state: "RetryCallState") -> str | None:
    """Return the display name of the current repository, if any."""
    return repo_name(current_repo(retry_state))


@contextlib.contextmanager
def use_repo(retry_state: "RetryCallState", repo: t.Any) -> t.Iterator[None]:
    """Scope the evaluation on ``retry_state`` to ``repo``."""
    previous = getattr(retry_state, _REPO_ATTR, None)
    setattr(retry_state, _REPO_ATTR, repo)
    try:
        yield
    finally:
        setattr(retry_state, _REPO_ATTR, previous)


def query_cache(retry_state: "RetryCallState") -> dict[t.Any, bool]:
    """Return the per-call query cache of ``retry_state``."""
    cache = getattr(retry_state, _CACHE_ATTR, None)
    if cache is None:
        cache = {}
        setattr(retry_state, _CACHE_ATTR, cache)
    return t.cast("dict[t.Any, bool]", cache)


def rule_display_name(rule: t.Any) -> str:
    """Return a human readable name for a rule."""
    name = getattr(rule, "decision_name", None)
    if name:
        return t.cast("str", name)
    name = getattr(rule, "__name__", None)
    if name:
        return t.cast("str", name)
    return type(rule).__name__


def record_plain_result(
    recorder: DecisionRecorder,
    retry_state: "RetryCallState",
    rule: t.Any,
    result: bool,
    children_before: int,
) -> None:
    """Record a generic node for a rule that did not record itself."""
    if recorder.children_count == children_before:
        recorder.add(
            DecisionNode(
                rule=rule_display_name(rule),
                repo=current_repo_name(retry_state),
                result=result,
            )
        )


def record_error(
    recorder: DecisionRecorder,
    retry_state: "RetryCallState",
    rule: t.Any,
    exc: BaseException,
    children_before: int,
) -> None:
    """Record an error node for a rule that did not record itself."""
    if recorder.children_count == children_before:
        recorder.add(
            DecisionNode(
                rule=rule_display_name(rule),
                repo=current_repo_name(retry_state),
                status=STATUS_ERROR,
                error=exc,
            )
        )


def record_short_circuited(
    recorder: DecisionRecorder,
    retry_state: "RetryCallState",
    rules: t.Iterable[t.Any],
) -> None:
    """Record the rules that were never reached as short-circuited."""
    for rule in rules:
        recorder.add(
            DecisionNode(
                rule=rule_display_name(rule),
                repo=current_repo_name(retry_state),
                status=STATUS_SHORT_CIRCUITED,
            )
        )


def run_query(
    retry_state: "RetryCallState",
    owner: t.Any,
    name: str,
    compute: t.Callable[[t.Any], bool],
) -> bool:
    """Run a synchronous repository query with per-attempt caching.

    The same owner querying the same repository within the same attempt
    reuses the first verdict; another repository or another attempt
    triggers a fresh query.
    """
    repo = current_repo(retry_state)
    if repo is None:
        raise RuntimeError(
            f"{name}: no repository selected; scope the rule with "
            "within_repo(...) or repo_selector(...) first"
        )
    cache = query_cache(retry_state)
    key = (id(owner), repo_key(repo), retry_state.attempt_number)
    recorder = get_recorder(retry_state)
    if key in cache:
        result = cache[key]
        if recorder is not None:
            recorder.add(
                DecisionNode(
                    rule=name,
                    repo=repo_name(repo),
                    status=STATUS_REUSED,
                    result=result,
                    query=name,
                    value=result,
                )
            )
        return result
    try:
        result = bool(compute(repo))
    except BaseException as exc:
        if recorder is not None:
            recorder.add(
                DecisionNode(
                    rule=name,
                    repo=repo_name(repo),
                    status=STATUS_ERROR,
                    query=name,
                    error=exc,
                )
            )
        raise
    cache[key] = result
    if recorder is not None:
        recorder.add(
            DecisionNode(
                rule=name,
                repo=repo_name(repo),
                status=STATUS_QUERIED,
                result=result,
                query=name,
                value=result,
            )
        )
    return result


async def arun_query(
    retry_state: "RetryCallState",
    owner: t.Any,
    name: str,
    compute: t.Callable[[t.Any], t.Awaitable[bool]],
) -> bool:
    """Asynchronous variant of :func:`run_query`."""
    repo = current_repo(retry_state)
    if repo is None:
        raise RuntimeError(
            f"{name}: no repository selected; scope the rule with "
            "within_repo(...) or repo_selector(...) first"
        )
    cache = query_cache(retry_state)
    key = (id(owner), repo_key(repo), retry_state.attempt_number)
    recorder = get_recorder(retry_state)
    if key in cache:
        result = cache[key]
        if recorder is not None:
            recorder.add(
                DecisionNode(
                    rule=name,
                    repo=repo_name(repo),
                    status=STATUS_REUSED,
                    result=result,
                    query=name,
                    value=result,
                )
            )
        return result
    try:
        result = bool(await compute(repo))
    except BaseException as exc:
        if recorder is not None:
            recorder.add(
                DecisionNode(
                    rule=name,
                    repo=repo_name(repo),
                    status=STATUS_ERROR,
                    query=name,
                    error=exc,
                )
            )
        raise
    cache[key] = result
    if recorder is not None:
        recorder.add(
            DecisionNode(
                rule=name,
                repo=repo_name(repo),
                status=STATUS_QUERIED,
                result=result,
                query=name,
                value=result,
            )
        )
    return result

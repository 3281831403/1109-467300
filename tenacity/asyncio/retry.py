# Copyright 2016–2021 Julien Danjou
# Copyright 2016 Joshua Harlow
# Copyright 2013-2014 Ray Holder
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
import abc
import typing

from tenacity import _decision, _utils, retry_base
from tenacity._utils import override

if typing.TYPE_CHECKING:
    from tenacity import RetryCallState


class async_retry_base(retry_base):
    """Abstract base class for async retry strategies."""

    @abc.abstractmethod
    @override
    async def __call__(self, retry_state: "RetryCallState") -> bool:  # type: ignore[override]
        pass

    @override
    def __and__(  # type: ignore[override]
        self, other: "retry_base | async_retry_base"
    ) -> "retry_all":
        return retry_all(self, other)

    @override
    def __rand__(  # type: ignore[misc,override]
        self, other: "retry_base | async_retry_base"
    ) -> "retry_all":
        return retry_all(other, self)

    @override
    def __or__(  # type: ignore[override]
        self, other: "retry_base | async_retry_base"
    ) -> "retry_any":
        return retry_any(self, other)

    @override
    def __ror__(  # type: ignore[misc,override]
        self, other: "retry_base | async_retry_base"
    ) -> "retry_any":
        return retry_any(other, self)


RetryBaseT = (
    async_retry_base | typing.Callable[["RetryCallState"], typing.Awaitable[bool]]
)


class retry_if_exception(async_retry_base):
    """Retry strategy that retries if an exception verifies a predicate."""

    def __init__(
        self, predicate: typing.Callable[[BaseException], typing.Awaitable[bool]]
    ) -> None:
        self.predicate = predicate

    @override
    async def __call__(self, retry_state: "RetryCallState") -> bool:  # type: ignore[override]
        if retry_state.outcome is None:
            raise RuntimeError("__call__() called before outcome was set")

        if retry_state.outcome.failed:
            exception = retry_state.outcome.exception()
            if exception is None:
                raise RuntimeError("outcome failed but the exception is None")
            return await self.predicate(exception)
        return False


class retry_if_result(async_retry_base):
    """Retries if the result verifies a predicate."""

    def __init__(
        self, predicate: typing.Callable[[typing.Any], typing.Awaitable[bool]]
    ) -> None:
        self.predicate = predicate

    @override
    async def __call__(self, retry_state: "RetryCallState") -> bool:  # type: ignore[override]
        if retry_state.outcome is None:
            raise RuntimeError("__call__() called before outcome was set")

        if not retry_state.outcome.failed:
            return await self.predicate(retry_state.outcome.result())
        return False


class retry_any(async_retry_base):
    """Retries if any of the retries condition is valid."""

    def __init__(self, *retries: retry_base | async_retry_base) -> None:
        self.retries = retries

    @override
    async def __call__(self, retry_state: "RetryCallState") -> bool:  # type: ignore[override]
        recorder = _decision.get_recorder(retry_state)
        if recorder is None:
            result = False
            for r in self.retries:
                result = result or await _utils.wrap_to_async_func(r)(retry_state)
                if result:
                    break
            return result
        with recorder.node(
            _decision.rule_display_name(self),
            repo=_decision.current_repo_name(retry_state),
        ) as node:
            try:
                result = False
                for index, r in enumerate(self.retries):
                    children_before = recorder.children_count
                    try:
                        child_result = bool(
                            await _utils.wrap_to_async_func(r)(retry_state)
                        )
                    except BaseException as exc:
                        _decision.record_error(
                            recorder, retry_state, r, exc, children_before
                        )
                        raise
                    _decision.record_plain_result(
                        recorder, retry_state, r, child_result, children_before
                    )
                    result = child_result
                    if result:
                        _decision.record_short_circuited(
                            recorder, retry_state, self.retries[index + 1 :]
                        )
                        break
            except BaseException as exc:
                node.error = exc
                raise
            node.result = result
            return result

    @override
    def __ror__(  # type: ignore[misc,override]
        self, other: "retry_base | async_retry_base"
    ) -> "retry_any":
        if isinstance(other, retry_any):
            return retry_any(*other.retries, *self.retries)
        return retry_any(other, *self.retries)


class retry_all(async_retry_base):
    """Retries if all the retries condition are valid."""

    def __init__(self, *retries: retry_base | async_retry_base) -> None:
        self.retries = retries

    @override
    async def __call__(self, retry_state: "RetryCallState") -> bool:  # type: ignore[override]
        recorder = _decision.get_recorder(retry_state)
        if recorder is None:
            result = True
            for r in self.retries:
                result = result and await _utils.wrap_to_async_func(r)(retry_state)
                if not result:
                    break
            return result
        with recorder.node(
            _decision.rule_display_name(self),
            repo=_decision.current_repo_name(retry_state),
        ) as node:
            try:
                result = True
                for index, r in enumerate(self.retries):
                    children_before = recorder.children_count
                    try:
                        child_result = bool(
                            await _utils.wrap_to_async_func(r)(retry_state)
                        )
                    except BaseException as exc:
                        _decision.record_error(
                            recorder, retry_state, r, exc, children_before
                        )
                        raise
                    _decision.record_plain_result(
                        recorder, retry_state, r, child_result, children_before
                    )
                    result = child_result
                    if not result:
                        _decision.record_short_circuited(
                            recorder, retry_state, self.retries[index + 1 :]
                        )
                        break
            except BaseException as exc:
                node.error = exc
                raise
            node.result = result
            return result

    @override
    def __rand__(  # type: ignore[misc,override]
        self, other: "retry_base | async_retry_base"
    ) -> "retry_all":
        if isinstance(other, retry_all):
            return retry_all(*other.retries, *self.retries)
        return retry_all(other, *self.retries)


class async_repo_query(async_retry_base):
    """Asynchronous variant of :class:`tenacity.decision.repo_query`.

    ``query`` is called as ``query(repo, retry_state)`` and may be a
    plain or a coroutine function returning a boolean. Within one
    attempt the same rule queries the same repository at most once;
    another repository or another attempt triggers a fresh query.
    """

    def __init__(
        self,
        name: str,
        query: typing.Callable[
            [typing.Any, "RetryCallState"], typing.Awaitable[bool] | bool
        ],
    ) -> None:
        self.decision_name = name
        self.query = query

    @override
    async def __call__(self, retry_state: "RetryCallState") -> bool:  # type: ignore[override]
        async def compute(repo: typing.Any) -> bool:
            return bool(await _utils.wrap_to_async_func(self.query)(repo, retry_state))

        return await _decision.arun_query(
            retry_state, self, self.decision_name, compute
        )


class repo_selector(async_retry_base):
    """Async plugin that judges a rule against repositories it picks.

    ``repos`` is an iterable of repositories, or a callable taking the
    retry state and returning one, so the candidates can be chosen at
    runtime. The selected ``rule`` is handed to Tenacity together with
    the first repository; if it does not pass there, the next repository
    is selected and the same rule is judged again, and so on. Returns
    True as soon as one repository passes, False when none does.
    """

    def __init__(
        self,
        rule: retry_base | async_retry_base,
        repos: typing.Iterable[typing.Any]
        | typing.Callable[["RetryCallState"], typing.Iterable[typing.Any]],
        name: str = "repo_selector",
    ) -> None:
        self.rule = rule
        self.repos = repos
        self.decision_name = name

    def _select_repos(self, retry_state: "RetryCallState") -> tuple[typing.Any, ...]:
        if callable(self.repos):
            return tuple(self.repos(retry_state))
        return tuple(self.repos)

    @override
    async def __call__(self, retry_state: "RetryCallState") -> bool:  # type: ignore[override]
        repos = self._select_repos(retry_state)
        rule = _utils.wrap_to_async_func(self.rule)
        recorder = _decision.get_recorder(retry_state)
        if recorder is None:
            for repo in repos:
                with _decision.use_repo(retry_state, repo):
                    if await rule(retry_state):
                        return True
            return False
        with recorder.node(
            self.decision_name,
            repo=_decision.current_repo_name(retry_state),
        ) as node:
            try:
                result = False
                for index, repo in enumerate(repos):
                    repo_name = _decision.repo_name(repo)
                    with recorder.node(
                        f"repo[{repo_name}]", repo=repo_name
                    ) as repo_node:
                        try:
                            with _decision.use_repo(retry_state, repo):
                                repo_result = bool(await rule(retry_state))
                        except BaseException as exc:
                            repo_node.error = exc
                            raise
                        repo_node.result = repo_result
                    if repo_result:
                        result = True
                        for rest in repos[index + 1 :]:
                            rest_name = _decision.repo_name(rest)
                            recorder.add(
                                _decision.DecisionNode(
                                    rule=f"repo[{rest_name}]",
                                    repo=rest_name,
                                    status=_decision.STATUS_SHORT_CIRCUITED,
                                )
                            )
                        break
            except BaseException as exc:
                node.error = exc
                raise
            node.result = result
            return result

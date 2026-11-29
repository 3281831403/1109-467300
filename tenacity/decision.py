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

"""Repository-scoped retry rules with optional decision details.

These rules let a retry decision distinguish the licences of several
repositories (for example an official repository and a quarantine one)
while composing with the existing synchronous and asynchronous rules
exactly as before.
"""

import dataclasses
import typing as t

from tenacity import _decision
from tenacity._decision import DecisionDetail, DecisionNode
from tenacity._utils import override
from tenacity.retry import retry_base

if t.TYPE_CHECKING:
    from tenacity import RetryCallState

__all__ = [
    "DecisionDetail",
    "DecisionNode",
    "Repo",
    "repo_query",
    "within_repo",
]


@dataclasses.dataclass(frozen=True)
class Repo:
    """A named repository that repo-aware rules can be scoped to."""

    name: str


class repo_query(retry_base):
    """Retry rule that queries the currently selected repository.

    ``query`` is called as ``query(repo, retry_state)`` and must return
    a boolean. Within one attempt the same rule queries the same
    repository at most once; evaluating it against another repository —
    or on a later attempt — performs a fresh query. When decision
    details are enabled the node records whether the verdict was
    actually queried or reused.
    """

    def __init__(
        self,
        name: str,
        query: t.Callable[[t.Any, "RetryCallState"], bool],
    ) -> None:
        self.decision_name = name
        self.query = query

    @override
    def __call__(self, retry_state: "RetryCallState") -> bool:
        return _decision.run_query(
            retry_state,
            self,
            self.decision_name,
            lambda repo: self.query(repo, retry_state),
        )


class within_repo(retry_base):
    """Scope a synchronous rule to a repository.

    The wrapped rule and every query rule it contains see ``repo`` as
    the currently selected repository while they are evaluated.
    """

    def __init__(self, repo: t.Any, rule: retry_base) -> None:
        self.repo = repo
        self.rule = rule
        self.decision_name = f"within_repo[{_decision.repo_name(repo)}]"

    @override
    def __call__(self, retry_state: "RetryCallState") -> bool:
        recorder = _decision.get_recorder(retry_state)
        if recorder is None:
            with _decision.use_repo(retry_state, self.repo):
                return bool(self.rule(retry_state))
        with (
            recorder.node(
                self.decision_name, repo=_decision.repo_name(self.repo)
            ) as node,
            _decision.use_repo(retry_state, self.repo),
        ):
            try:
                result = bool(self.rule(retry_state))
            except BaseException as exc:
                node.error = exc
                raise
            node.result = result
            return result

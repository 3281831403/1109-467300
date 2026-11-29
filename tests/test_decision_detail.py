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

import asyncio
import unittest
from collections import Counter
from functools import wraps

import pytest

import tenacity
from tenacity import (
    AsyncRetrying,
    Repo,
    Retrying,
    repo_query,
    stop_after_attempt,
    within_repo,
)
from tenacity._decision import (
    STATUS_ERROR,
    STATUS_QUERIED,
    STATUS_REUSED,
    STATUS_SHORT_CIRCUITED,
)
from tenacity.asyncio import (
    async_repo_query,
    repo_selector,
)
from tenacity.asyncio import (
    retry_all as async_retry_all,
)
from tenacity.asyncio import (
    retry_any as async_retry_any,
)


def asynctest(callable_):
    @wraps(callable_)
    def wrapper(*a, **kw):
        return asyncio.run(callable_(*a, **kw))

    return wrapper


class RereadScenario:
    """The two-repository reread rule set shared by the scenario tests.

    ``A`` queries the repository licence, ``B`` verifies credentials,
    ``C`` is the asynchronous release check and ``fallback`` is the
    final synchronous fallback. The whole rule judges the official
    repository with the synchronous ``A & B`` composite first, then
    calls the async repo-selection plugin which judges ``A & C`` in the
    quarantine repository and, if that fails, again in the official
    one, and finally falls back to ``fallback`` when the plugin decides
    against a reread.
    """

    def __init__(self, fallback=None):
        self.official = Repo("official")
        self.quarantine = Repo("quarantine")
        self.licenses = {
            ("north", "official"): True,
            ("north", "quarantine"): False,
            ("south", "official"): False,
            ("south", "quarantine"): True,
        }
        self.query_log = Counter()
        self.c_calls = []
        self.d_calls = []
        self.reads = []
        self.c_waiting = asyncio.Event()
        self.release = asyncio.Event()

        self.A = repo_query("A", self.license_query)
        self.B = repo_query("B", self.credentials_query)
        self.C = async_repo_query("C", self.release_query)
        self.fallback = fallback if fallback is not None else self.fallback_query
        self.rule = async_retry_any(
            within_repo(self.official, self.A & self.B),
            repo_selector(
                async_retry_all(self.A, self.C),
                [self.quarantine, self.official],
            ),
            self.fallback,
        )

    def license_query(self, repo, retry_state):
        sample = retry_state.args[0]
        self.query_log[("A", sample, repo.name)] += 1
        return self.licenses[(sample, repo.name)]

    def credentials_query(self, repo, retry_state):
        sample = retry_state.args[0]
        self.query_log[("B", sample, repo.name)] += 1
        return False

    async def release_query(self, repo, retry_state):
        sample = retry_state.args[0]
        self.c_calls.append((sample, repo.name))
        if (sample, repo.name) == ("north", "official") and not self.release.is_set():
            self.c_waiting.set()
            await self.release.wait()
            return True
        return False

    def fallback_query(self, retry_state):
        sample = retry_state.args[0]
        self.d_calls.append(sample)
        return False

    async def reread(self, sample):
        self.reads.append(sample)
        return f"payload:{sample}"


def nodes_by_repo(detail, rule):
    return {node.repo: node for node in detail.find_all(rule)}


class TestDecisionDetailScenario(unittest.TestCase):
    @asynctest
    async def test_interleaved_samples(self):
        sc = RereadScenario()
        wait_details = []
        stop_details = []

        def wait_cb(retry_state):
            wait_details.append(
                (
                    retry_state.args[0],
                    retry_state.attempt_number,
                    retry_state.decision_detail,
                )
            )
            return 0

        def stop_cb(retry_state):
            stop_details.append(
                (
                    retry_state.args[0],
                    retry_state.attempt_number,
                    retry_state.decision_detail,
                )
            )
            return False

        north = AsyncRetrying(
            retry=sc.rule, wait=wait_cb, stop=stop_cb, decision_detail=True
        )
        south = AsyncRetrying(
            retry=sc.rule, wait=wait_cb, stop=stop_cb, decision_detail=True
        )

        north_task = asyncio.create_task(north(sc.reread, "north"))
        # The northern official-repo release check is now pending; judge
        # the southern sample with another AsyncRetrying instance and the
        # very same rule objects.
        await sc.c_waiting.wait()
        south_result = await south(sc.reread, "south")
        sc.release.set()
        north_result = await north_task

        # The northern sample is reread, the southern one is not.
        self.assertEqual(north_result, "payload:north")
        self.assertEqual(south_result, "payload:south")
        self.assertEqual(sc.reads, ["north", "south", "north"])

        # A queries each repository at most once per attempt and sample,
        # and the actual reread re-queries the licences.
        self.assertEqual(sc.query_log[("A", "north", "official")], 2)
        self.assertEqual(sc.query_log[("A", "north", "quarantine")], 2)
        self.assertEqual(sc.query_log[("A", "south", "official")], 1)
        self.assertEqual(sc.query_log[("A", "south", "quarantine")], 1)

        # B is short-circuited for the southern sample.
        self.assertNotIn(("B", "south", "official"), sc.query_log)
        self.assertEqual(sc.query_log[("B", "north", "official")], 2)

        # The southern sample only calls C in the quarantine repository,
        # and the northern quarantine C never runs either.
        self.assertEqual(
            sc.c_calls,
            [("north", "official"), ("south", "quarantine"), ("north", "official")],
        )

        # The northern passing judgement never calls the fallback.
        self.assertEqual(sc.d_calls, ["south", "north"])

        # wait and stop callbacks only saw the northern sample's details.
        self.assertEqual([entry[0] for entry in wait_details], ["north"])
        self.assertEqual([entry[0] for entry in stop_details], ["north"])
        self.assertEqual([entry[1] for entry in wait_details], [1])
        self.assertIs(wait_details[0][2], stop_details[0][2])

        # The northern detail of the decisive attempt.
        north_detail = wait_details[0][2]
        root = north_detail.roots[0]
        self.assertEqual(root.rule, "retry_any")
        self.assertIs(root.result, True)
        official_branch, selector_node, fallback_node = root.children
        self.assertEqual(official_branch.rule, "within_repo[official]")
        self.assertIs(official_branch.result, False)
        self.assertEqual(selector_node.rule, "repo_selector")
        self.assertIs(selector_node.result, True)
        # D did not run for the northern sample.
        self.assertEqual(fallback_node.status, STATUS_SHORT_CIRCUITED)

        a_nodes = nodes_by_repo(north_detail, "A")
        self.assertEqual(
            {repo: node.status for repo, node in a_nodes.items()},
            # official: queried by A & B, reused by A & C; quarantine: queried.
            {"official": STATUS_REUSED, "quarantine": STATUS_QUERIED},
        )
        official_a = [
            node for node in north_detail.find_all("A") if node.repo == "official"
        ]
        self.assertEqual(
            [node.status for node in official_a], [STATUS_QUERIED, STATUS_REUSED]
        )
        self.assertTrue(all(node.value for node in official_a))

        b_node = north_detail.find_all("B")[0]
        self.assertEqual(
            (b_node.repo, b_node.status, b_node.value),
            ("official", STATUS_QUERIED, False),
        )

        c_nodes = nodes_by_repo(north_detail, "C")
        self.assertEqual(c_nodes["quarantine"].status, STATUS_SHORT_CIRCUITED)
        self.assertEqual(
            (c_nodes["official"].status, c_nodes["official"].value),
            (STATUS_QUERIED, True),
        )

        # The selector tried the quarantine repository first, then the
        # official one.
        self.assertEqual(
            [child.rule for child in selector_node.children],
            ["repo[quarantine]", "repo[official]"],
        )

        # The next attempt re-queried the licences: the final northern
        # detail is a fresh tree whose official A was queried again.
        final_north = north.decision_detail
        self.assertIsNot(final_north, north_detail)
        final_official_a = [
            node for node in final_north.find_all("A") if node.repo == "official"
        ]
        self.assertEqual(
            [node.status for node in final_official_a],
            [STATUS_QUERIED, STATUS_REUSED],
        )

        # The southern detail: B and the official C short-circuited, the
        # official A reused, the fallback evaluated.
        south_detail = south.decision_detail
        self.assertIs(south_detail.result, False)
        south_a = nodes_by_repo(south_detail, "A")
        self.assertEqual(south_a["official"].status, STATUS_REUSED)
        self.assertEqual(south_a["quarantine"].status, STATUS_QUERIED)
        self.assertIs(south_a["official"].value, False)
        self.assertIs(south_a["quarantine"].value, True)
        south_b = south_detail.find_all("B")[0]
        self.assertEqual(south_b.status, STATUS_SHORT_CIRCUITED)
        south_c = nodes_by_repo(south_detail, "C")
        self.assertEqual(south_c["quarantine"].status, STATUS_QUERIED)
        self.assertIs(south_c["quarantine"].value, False)
        self.assertEqual(south_c["official"].status, STATUS_SHORT_CIRCUITED)
        south_fallback = south_detail.find_all("fallback_query")[0]
        self.assertEqual(south_fallback.status, "evaluated")
        self.assertIs(south_fallback.result, False)

    @asynctest
    async def test_fallback_error_is_recorded_and_raised(self):
        error = RuntimeError("fallback blew up")

        def bad_fallback(retry_state):
            raise error

        sc = RereadScenario(fallback=bad_fallback)
        south = AsyncRetrying(retry=sc.rule, decision_detail=True)

        with pytest.raises(RuntimeError) as excinfo:
            await south(sc.reread, "south")
        self.assertIs(excinfo.value, error)

        # The caller can still read the judgements completed before the
        # error, plus the fallback's error itself.
        detail = south.decision_detail
        self.assertIsNotNone(detail)
        a_nodes = nodes_by_repo(detail, "A")
        self.assertEqual(a_nodes["official"].status, STATUS_REUSED)
        self.assertEqual(a_nodes["quarantine"].status, STATUS_QUERIED)
        error_nodes = [node for node in detail.walk() if node.status == STATUS_ERROR]
        self.assertEqual(len(error_nodes), 1)
        self.assertEqual(error_nodes[0].rule, "bad_fallback")
        self.assertIs(error_nodes[0].error, error)
        self.assertIs(detail.roots[0].error, error)

    @asynctest
    async def test_disabled_detail_keeps_call_order_and_counts(self):
        sc = RereadScenario()
        south = AsyncRetrying(retry=sc.rule)
        result = await south(sc.reread, "south")

        self.assertEqual(result, "payload:south")
        self.assertIsNone(south.decision_detail)
        self.assertEqual(sc.query_log[("A", "south", "official")], 1)
        self.assertEqual(sc.query_log[("A", "south", "quarantine")], 1)
        self.assertNotIn(("B", "south", "official"), sc.query_log)
        self.assertEqual(sc.c_calls, [("south", "quarantine")])
        self.assertEqual(sc.d_calls, ["south"])

    @asynctest
    async def test_plain_rules_behave_identically_with_and_without_detail(self):
        def make_rule(calls):
            def first(retry_state):
                calls.append("first")
                return False

            def second(retry_state):
                calls.append("second")
                return True

            return tenacity.retry_all(first, second)

        async def run(decision_detail):
            calls = []
            retrying = AsyncRetrying(
                retry=make_rule(calls), decision_detail=decision_detail
            )
            result = await retrying(lambda: "done")
            return calls, result, retrying.decision_detail

        off_calls, off_result, off_detail = await run(False)
        on_calls, on_result, on_detail = await run(True)

        self.assertEqual(off_calls, ["first"])
        self.assertEqual(on_calls, ["first"])
        self.assertEqual(off_result, on_result)
        self.assertIsNone(off_detail)
        self.assertIsNotNone(on_detail)
        self.assertEqual(
            [node.status for node in on_detail.find_all("second")],
            [STATUS_SHORT_CIRCUITED],
        )

    @asynctest
    async def test_selector_picks_repos_at_runtime_and_skips_the_rest(self):
        sc = RereadScenario()

        def passing_query(repo, retry_state):
            sc.query_log[("passing", retry_state.args[0], repo.name)] += 1
            return True

        selector = repo_selector(
            repo_query("passing", passing_query),
            lambda retry_state: [sc.quarantine, sc.official],
        )
        retrying = AsyncRetrying(
            retry=selector,
            stop=stop_after_attempt(1),
            decision_detail=True,
        )
        with self.assertRaises(tenacity.RetryError):
            await retrying(sc.reread, "north")

        detail = retrying.decision_detail
        selector_node = detail.find_all("repo_selector")[0]
        self.assertEqual(
            [(child.rule, child.status) for child in selector_node.children],
            [
                ("repo[quarantine]", "evaluated"),
                ("repo[official]", STATUS_SHORT_CIRCUITED),
            ],
        )
        self.assertEqual(sc.query_log[("passing", "north", "quarantine")], 1)
        self.assertNotIn(("passing", "north", "official"), sc.query_log)

    @asynctest
    async def test_repo_query_requires_a_selected_repo(self):
        query = repo_query("A", lambda repo, retry_state: True)
        retrying = AsyncRetrying(retry=query, decision_detail=True)
        with self.assertRaises(RuntimeError):
            await retrying(lambda: "done")

    def test_sync_retrying_records_detail(self):
        sc = RereadScenario()
        rule = within_repo(sc.official, sc.A & sc.B)
        retrying = Retrying(retry=rule, decision_detail=True)
        result = retrying(lambda sample: "done", "north")

        self.assertEqual(result, "done")
        detail = retrying.decision_detail
        self.assertIsNotNone(detail)
        a_node = detail.find_all("A")[0]
        self.assertEqual(
            (a_node.repo, a_node.status, a_node.value),
            ("official", STATUS_QUERIED, True),
        )
        b_node = detail.find_all("B")[0]
        self.assertEqual(b_node.status, STATUS_QUERIED)
        self.assertIs(detail.result, False)

    def test_detail_format_renders_tree(self):
        sc = RereadScenario()
        retrying = Retrying(
            retry=within_repo(sc.official, sc.A & sc.B), decision_detail=True
        )
        retrying(lambda sample: "done", "north")
        rendered = retrying.decision_detail.format()
        self.assertIn("within_repo[official]", rendered)
        self.assertIn("A repo=official status=queried", rendered)


if __name__ == "__main__":
    unittest.main()

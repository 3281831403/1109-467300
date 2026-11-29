"""Offline reconciliation tests driven by a local simulated dual-clock source.

The original read function and the business callbacks are long offline, so the
audit only has two kinds of material to work with:

* archived receipts, timestamped on either the worker clock or the vendor clock
  (the vendor clock runs a fixed, run-local offset ahead of the worker clock,
  and only a handful of offset values are still plausible);
* the candidate retry configuration (wait/stop strategies), replayed locally
  through the real ``Retrying`` / ``AsyncRetrying`` controllers.

A candidate may reuse a historical return only when, in *every* timeline still
consistent with the evidence, it issues the corresponding read with the same
ticket at the same worker instant as the original job. When the result can be
confirmed but the exact open time cannot, both conclusions must remain
queryable on the verdict.

West-zone facts exercised here (all times in seconds, worker clock):

* first read opens at ``0`` and delivers a "pending" response with new ticket
  ``p18`` at ``1``;
* one second after the callback ends the job enters a two-second sleep at
  ``2``; the sleep-return record was lost and the worker may only have become
  available again at ``5`` or ``6`` -- the sleep returns once both the waited
  duration and the worker-availability condition are satisfied;
* one second after the sleep returns the next read opens;
* the vendor receipt confirms the second read used ``p18``, opened on the
  vendor clock at ``11`` and delivered the sample at ``12``;
* the only surviving clock offsets are vendor-ahead-by-``4`` and
  vendor-ahead-by-``5``.
"""

import asyncio
import dataclasses
import random
import time
import typing
import unittest
from unittest import mock

import tenacity
from tenacity import (
    AsyncRetrying,
    Retrying,
    retry_if_result,
    stop_after_attempt,
    stop_before_delay,
    wait_chain,
    wait_fixed,
)
from tenacity._utils import override

INITIAL_TICKET = "p0"
P18_TICKET = "p18"
P19_TICKET = "p19"
SAMPLE_PAYLOAD = "proof-sheet"
VENDOR_OPEN = 11.0
VENDOR_DELIVER = 12.0
CANDIDATE_OFFSETS = (4, 5)
RECOVERY_TIMES = (5, 6)
STOPPED = object()


# ---------------------------------------------------------------------------
# Domain markers and archived evidence
# ---------------------------------------------------------------------------


@dataclasses.dataclass
class Pending:
    """Vendor response: sample not ready yet, a new ticket is issued."""

    new_ticket: str


@dataclasses.dataclass
class Sample:
    """Vendor response: the archived sample delivered against a ticket."""

    ticket: str
    payload: str = SAMPLE_PAYLOAD


@dataclasses.dataclass
class VendorReceipt:
    """A vendor-side receipt; ``result`` is ``None`` when stripped from the archive."""

    ticket: str
    vendor_open: float
    vendor_deliver: float | None
    result: str | None


@dataclasses.dataclass
class Evidence:
    """Everything the archive still knows about one historical job (round)."""

    name: str
    first_worker_open: float = 0.0
    first_worker_deliver: float = 1.0
    first_new_ticket: str = P18_TICKET
    first_vendor_open: float | None = None
    planned_sleep: tuple[float, float] | None = None
    sleep_entry: float | None = None
    sleep_duration: float | None = None
    sleep_return: float | None = None
    vendor_receipts: list[VendorReceipt] = dataclasses.field(default_factory=list)


# ---------------------------------------------------------------------------
# Candidate run trace, produced locally from the candidate configuration
# ---------------------------------------------------------------------------


@dataclasses.dataclass
class ReadEvent:
    attempt: int
    ticket: str
    worker_open: float


@dataclasses.dataclass
class SleepRecord:
    entry: float
    duration: float
    wake: float


@dataclasses.dataclass
class StopEvent:
    label: str
    attempt: int
    seconds_since_start: float
    upcoming_sleep: float


@dataclasses.dataclass
class Trace:
    reads: list[ReadEvent] = dataclasses.field(default_factory=list)
    sleeps: list[SleepRecord] = dataclasses.field(default_factory=list)
    stop_events: list[StopEvent] = dataclasses.field(default_factory=list)
    outcome: object = None


class VirtualClock:
    """Deterministic worker clock; vendor time is derived by adding an offset."""

    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class MockSource:
    """Local reconstruction of the vendor source from the archived responses.

    It only knows the response *script* supported by receipts (pending with a
    new ticket, then a sample) and the one-second open-to-delivery latency. It
    records every read the candidate issues together with the ticket used; the
    reconciliation logic below decides whether those reads match the archive.
    """

    def __init__(
        self, clock: VirtualClock, trace: Trace, responses: list[object]
    ) -> None:
        self._clock = clock
        self._trace = trace
        self._responses = list(responses)
        self._ticket = INITIAL_TICKET
        self._attempt = 0

    def _do_read(self) -> object:
        self._attempt += 1
        ticket = self._ticket
        self._trace.reads.append(
            ReadEvent(
                attempt=self._attempt,
                ticket=ticket,
                worker_open=self._clock.now,
            )
        )
        # Reading is open for one second before the response is delivered.
        self._clock.advance(1.0)
        response = self._responses.pop(0)
        if isinstance(response, Pending):
            self._ticket = response.new_ticket
        return response

    def read(self) -> object:
        return self._do_read()

    async def aread(self) -> object:
        return self._do_read()


def _sleep_logic(
    clock: VirtualClock,
    trace: Trace,
    availability: float,
    duration: float,
) -> None:
    # Fixed one-second gap between callback end and sleep entry.
    clock.advance(1.0)
    entry = clock.now
    # The sleep returns only once both the waited duration has elapsed and the
    # worker is available again.
    wake = max(entry + duration, availability)
    clock.now = wake
    # Fixed one-second gap between sleep return and the next read.
    clock.advance(1.0)
    trace.sleeps.append(SleepRecord(entry=entry, duration=duration, wake=wake))


class RecordingStop(tenacity.stop.stop_base):
    """Wrap a stop strategy and log the first terminating evaluation."""

    def __init__(
        self, inner: tenacity.stop.stop_base, label: str, trace: Trace
    ) -> None:
        self._inner = inner
        self._label = label
        self._trace = trace

    @override
    def __call__(self, retry_state: tenacity.RetryCallState) -> bool:
        if not self._inner(retry_state):
            return False
        assert retry_state.seconds_since_start is not None
        self._trace.stop_events.append(
            StopEvent(
                label=self._label,
                attempt=retry_state.attempt_number,
                seconds_since_start=retry_state.seconds_since_start,
                upcoming_sleep=retry_state.upcoming_sleep,
            )
        )
        return True


# ---------------------------------------------------------------------------
# Engines: the same candidate configuration is run through both entry points
# ---------------------------------------------------------------------------


class Engine:
    def run(
        self,
        *,
        wait: tenacity.wait.wait_base,
        stop: tenacity.stop.stop_base,
        responses: list[object],
        availability: float,
        trace: Trace | None = None,
    ) -> Trace:
        raise NotImplementedError


class SyncEngine(Engine):
    @override
    def run(
        self,
        *,
        wait: tenacity.wait.wait_base,
        stop: tenacity.stop.stop_base,
        responses: list[object],
        availability: float,
        trace: Trace | None = None,
    ) -> Trace:
        clock = VirtualClock()
        trace = trace if trace is not None else Trace()
        source = MockSource(clock, trace, responses)

        def sleep(duration: float) -> None:
            _sleep_logic(clock, trace, availability, duration)

        retrying = Retrying(
            wait=wait,
            stop=stop,
            retry=retry_if_result(lambda value: isinstance(value, Pending)),
            sleep=sleep,
            retry_error_callback=lambda retry_state: STOPPED,
        )
        with mock.patch.object(time, "monotonic", clock.monotonic):
            trace.outcome = retrying(source.read)
        return trace


class AsyncEngine(Engine):
    @override
    def run(
        self,
        *,
        wait: tenacity.wait.wait_base,
        stop: tenacity.stop.stop_base,
        responses: list[object],
        availability: float,
        trace: Trace | None = None,
    ) -> Trace:
        return asyncio.run(
            self._arun(
                wait=wait,
                stop=stop,
                responses=responses,
                availability=availability,
                trace=trace,
            )
        )

    async def _arun(
        self,
        *,
        wait: tenacity.wait.wait_base,
        stop: tenacity.stop.stop_base,
        responses: list[object],
        availability: float,
        trace: Trace | None = None,
    ) -> Trace:
        clock = VirtualClock()
        trace = trace if trace is not None else Trace()
        source = MockSource(clock, trace, responses)

        async def sleep(duration: float) -> None:
            _sleep_logic(clock, trace, availability, duration)

        retrying = AsyncRetrying(
            wait=wait,
            stop=stop,
            retry=retry_if_result(lambda value: isinstance(value, Pending)),
            sleep=sleep,
            retry_error_callback=lambda retry_state: STOPPED,
        )
        with mock.patch.object(time, "monotonic", clock.monotonic):
            trace.outcome = await retrying(source.aread)
        return trace


# ---------------------------------------------------------------------------
# Verdicts
# ---------------------------------------------------------------------------

STATUS_MATCHED = "matched"
STATUS_MISSING_OBSERVATION = "missing_observation"
STATUS_UNPROVED_RESULT = "aligned_but_result_unproved"
STATUS_NO_READ = "no_second_read"

OVERALL_CONFIRMED = "confirmed"
OVERALL_UNDECIDED = "undecided"
OVERALL_TRUNCATED = "truncated"
OVERALL_TERMINATED = "terminated"


@dataclasses.dataclass
class TimelineVerdict:
    offset: int
    recovery: float
    status: str
    worker_open: float | None
    vendor_open: float | None
    note: str = ""


@dataclasses.dataclass
class RoundVerdict:
    name: str
    overall: str
    timeline_verdicts: list[TimelineVerdict]
    possible_worker_open: set[float]
    per_offset_worker_open: dict[int, set[float]]
    first_gap: str | None
    termination_reason: str | None

    def verdict_for(self, offset: int, recovery: float) -> TimelineVerdict:
        for timeline in self.timeline_verdicts:
            if timeline.offset == offset and timeline.recovery == recovery:
                return timeline
        raise KeyError(f"no timeline for offset={offset} recovery={recovery}")


def _infer_second_open(
    evidence: Evidence, recoveries: tuple[float, ...]
) -> tuple[set[float], str]:
    if evidence.sleep_entry is not None and evidence.sleep_duration is not None:
        entry = evidence.sleep_entry
        duration = evidence.sleep_duration
        gap = "sleep-return (recovery) record missing"
    elif evidence.planned_sleep is not None:
        entry, duration = evidence.planned_sleep
        gap = "sleep-entry record missing; only the scheduled plan was archived"
    else:
        return set(), "no sleep plan or entry survived in the archive"
    possible_open = {max(entry + duration, recovery) + 1 for recovery in recoveries}
    return possible_open, gap


def reconcile_round(
    evidence: Evidence,
    traces: dict[float, Trace],
    offsets: tuple[int, ...],
    recoveries: tuple[float, ...],
) -> RoundVerdict:
    """Reconcile one round purely from its receipts and the candidate traces."""

    terminating = next((trace for trace in traces.values() if trace.stop_events), None)
    if terminating is not None:
        event = terminating.stop_events[-1]
        return RoundVerdict(
            name=evidence.name,
            overall=OVERALL_TERMINATED,
            timeline_verdicts=[],
            possible_worker_open=set(),
            per_offset_worker_open={},
            first_gap=None,
            termination_reason=(
                f"{event.label} after attempt {event.attempt} "
                f"(seconds_since_start={event.seconds_since_start}, "
                f"upcoming_sleep={event.upcoming_sleep})"
            ),
        )

    if not evidence.vendor_receipts:
        possible_open, gap = _infer_second_open(evidence, recoveries)
        return RoundVerdict(
            name=evidence.name,
            overall=OVERALL_TRUNCATED,
            timeline_verdicts=[],
            possible_worker_open=possible_open,
            per_offset_worker_open={},
            first_gap=gap,
            termination_reason=None,
        )

    timeline_verdicts: list[TimelineVerdict] = []
    confirmed_open: set[float] = set()
    per_offset_open: dict[int, set[float]] = {offset: set() for offset in offsets}
    matched_offsets: set[int] = set()

    for offset in offsets:
        for recovery in recoveries:
            trace = traces[recovery]
            later_reads = [read for read in trace.reads if read.attempt >= 2]
            if not later_reads:
                timeline_verdicts.append(
                    TimelineVerdict(
                        offset=offset,
                        recovery=recovery,
                        status=STATUS_NO_READ,
                        worker_open=None,
                        vendor_open=None,
                        note="candidate never issued the follow-up read",
                    )
                )
                continue

            worst_status = STATUS_MATCHED
            worst_note = ""
            matched_worker_open: float | None = None
            for read in later_reads:
                receipt = next(
                    (
                        item
                        for item in evidence.vendor_receipts
                        if item.ticket == read.ticket
                    ),
                    None,
                )
                vendor_open = read.worker_open + offset
                if receipt is None:
                    worst_status = STATUS_MISSING_OBSERVATION
                    worst_note = f"no vendor receipt covers ticket {read.ticket}"
                    matched_worker_open = None
                    break
                if receipt.vendor_open != vendor_open:
                    worst_status = STATUS_MISSING_OBSERVATION
                    worst_note = (
                        f"candidate {read.ticket} read at worker "
                        f"{read.worker_open} (vendor {vendor_open}) has no "
                        "observation"
                    )
                    matched_worker_open = None
                    break
                if receipt.result is None:
                    worst_status = STATUS_UNPROVED_RESULT
                    worst_note = "vendor open aligns but delivery/result was stripped"
                    matched_worker_open = read.worker_open
                    continue
                matched_worker_open = read.worker_open

            timeline_verdicts.append(
                TimelineVerdict(
                    offset=offset,
                    recovery=recovery,
                    status=worst_status,
                    worker_open=matched_worker_open,
                    vendor_open=(
                        matched_worker_open + offset
                        if matched_worker_open is not None
                        else None
                    ),
                    note=worst_note,
                )
            )
            if worst_status == STATUS_MATCHED:
                matched_offsets.add(offset)
                assert matched_worker_open is not None
                confirmed_open.add(matched_worker_open)
                per_offset_open[offset].add(matched_worker_open)

    all_offsets_matched = matched_offsets == set(offsets)
    overall = OVERALL_CONFIRMED if all_offsets_matched else OVERALL_UNDECIDED
    first_gap = None
    if overall == OVERALL_UNDECIDED:
        first_gap = next(
            (
                timeline.note
                for timeline in timeline_verdicts
                if timeline.status != STATUS_MATCHED
            ),
            "vendor delivery/result record missing",
        )

    return RoundVerdict(
        name=evidence.name,
        overall=overall,
        timeline_verdicts=timeline_verdicts,
        possible_worker_open=confirmed_open,
        per_offset_worker_open=per_offset_open,
        first_gap=first_gap,
        termination_reason=None,
    )


def feasible_offsets(rounds: list[Evidence], initial: tuple[int, ...]) -> set[int]:
    """Offsets surviving all first-read vendor observations seen so far."""

    feasible = set(initial)
    for evidence in rounds:
        if evidence.first_vendor_open is not None:
            feasible = {
                offset
                for offset in feasible
                if evidence.first_worker_open + offset == evidence.first_vendor_open
            }
    return feasible


# ---------------------------------------------------------------------------
# Scenario construction
# ---------------------------------------------------------------------------


def base_responses() -> list[object]:
    return [Pending(P18_TICKET), Sample(P18_TICKET)]


def two_gap_responses() -> list[object]:
    return [
        Pending(P18_TICKET),
        Pending(P19_TICKET),
        Sample(P19_TICKET),
    ]


def base_evidence(
    name: str,
    second_vendor_open: float = VENDOR_OPEN,
    *,
    first_vendor_open: float | None = None,
) -> Evidence:
    receipts: list[VendorReceipt] = [
        VendorReceipt(
            ticket=P18_TICKET,
            vendor_open=second_vendor_open,
            vendor_deliver=VENDOR_DELIVER,
            result=SAMPLE_PAYLOAD,
        )
    ]
    return Evidence(
        name=name,
        first_vendor_open=first_vendor_open,
        planned_sleep=(2.0, 2.0),
        sleep_entry=2.0,
        sleep_duration=2.0,
        sleep_return=None,
        vendor_receipts=receipts,
    )


def open_only_evidence(name: str) -> Evidence:
    """Vendor open kept, delivery and result stripped."""

    evidence = base_evidence(name)
    evidence.vendor_receipts = [
        VendorReceipt(
            ticket=P18_TICKET,
            vendor_open=VENDOR_OPEN,
            vendor_deliver=None,
            result=None,
        )
    ]
    return evidence


def plan_only_evidence(name: str) -> Evidence:
    """Plan retained, every record after it (entry onwards) deleted."""

    evidence = base_evidence(name)
    evidence.sleep_entry = None
    evidence.sleep_duration = None
    evidence.sleep_return = None
    evidence.vendor_receipts = []
    return evidence


def entry_only_evidence(name: str) -> Evidence:
    """Sleep entry retained, every record after it deleted."""

    evidence = base_evidence(name)
    evidence.sleep_return = None
    evidence.vendor_receipts = []
    return evidence


# ---------------------------------------------------------------------------
# Shared test case, run verbatim against the sync and async entry points
# ---------------------------------------------------------------------------


class OfflineReconcileTests(unittest.TestCase):
    __unittest_skip__ = True
    __unittest_skip_why__ = "base case without an engine"

    def make_engine(self) -> Engine:
        raise NotImplementedError

    def run_candidate(
        self,
        *,
        wait: tenacity.wait.wait_base,
        stop: tenacity.stop.stop_base | None = None,
        stop_builder: typing.Callable[[Trace], tenacity.stop.stop_base] | None = None,
        responses: list[object] | None = None,
        recoveries: tuple[float, ...] = RECOVERY_TIMES,
    ) -> dict[float, Trace]:
        engine = self.make_engine()
        traces: dict[float, Trace] = {}
        for recovery in recoveries:
            trace = Trace()
            if stop_builder is not None:
                built_stop = stop_builder(trace)
            else:
                built_stop = RecordingStop(
                    stop if stop is not None else tenacity.stop_never,
                    "stop",
                    trace,
                )
            traces[recovery] = engine.run(
                wait=wait,
                stop=built_stop,
                responses=list(responses or base_responses()),
                availability=recovery,
                trace=trace,
            )
        return traces

    def test_wait3_confirmed_under_both_offsets_but_open_time_ambiguous(self) -> None:
        evidence = base_evidence("west-zone")
        traces = self.run_candidate(wait=wait_fixed(3))

        # Worker-side facts are independent of the vendor offset.
        for recovery in RECOVERY_TIMES:
            self.assertEqual(
                [read.ticket for read in traces[recovery].reads],
                [INITIAL_TICKET, P18_TICKET],
            )
            self.assertEqual(len(traces[recovery].sleeps), 1)
            self.assertEqual(traces[recovery].sleeps[0].entry, 2.0)
        self.assertEqual(traces[5.0].reads[1].worker_open, 6.0)
        self.assertEqual(traces[6.0].reads[1].worker_open, 7.0)

        verdict = reconcile_round(evidence, traces, CANDIDATE_OFFSETS, RECOVERY_TIMES)
        self.assertEqual(verdict.overall, OVERALL_CONFIRMED)
        # Both conclusions stay queryable: result reusable, exact open unknown.
        self.assertEqual(verdict.possible_worker_open, {6.0, 7.0})
        self.assertEqual(verdict.per_offset_worker_open[4], {7.0})
        self.assertEqual(verdict.per_offset_worker_open[5], {6.0})
        self.assertEqual(verdict.verdict_for(4, 6.0).status, STATUS_MATCHED)
        self.assertEqual(verdict.verdict_for(5, 5.0).status, STATUS_MATCHED)
        self.assertEqual(verdict.verdict_for(4, 5.0).status, STATUS_MISSING_OBSERVATION)
        self.assertEqual(verdict.verdict_for(5, 6.0).status, STATUS_MISSING_OBSERVATION)

    def test_wait4_only_confirmed_under_fast4_otherwise_missing_observation(
        self,
    ) -> None:
        evidence = base_evidence("west-zone")
        traces = self.run_candidate(wait=wait_fixed(4))

        # The four-second wait absorbs both recovery possibilities: the second
        # read always opens at worker second 7.
        for recovery in RECOVERY_TIMES:
            self.assertEqual(traces[recovery].reads[1].worker_open, 7.0)

        verdict = reconcile_round(evidence, traces, CANDIDATE_OFFSETS, RECOVERY_TIMES)
        self.assertEqual(verdict.overall, OVERALL_UNDECIDED)
        matched = verdict.verdict_for(4, 5.0)
        self.assertEqual(matched.status, STATUS_MATCHED)
        self.assertEqual(matched.vendor_open, VENDOR_OPEN)
        for recovery in RECOVERY_TIMES:
            missing = verdict.verdict_for(5, recovery)
            self.assertEqual(missing.status, STATUS_MISSING_OBSERVATION)
            self.assertEqual(missing.worker_open, None)
            self.assertIn("7.0", missing.note)
            self.assertIn(P18_TICKET, missing.note)
        self.assertIsNotNone(verdict.first_gap)

    def test_stop_before_delay_5_wait3_still_confirmed(self) -> None:
        evidence = base_evidence("west-zone")
        traces = self.run_candidate(
            wait=wait_fixed(3),
            stop=stop_before_delay(5),
        )
        for recovery in RECOVERY_TIMES:
            self.assertEqual(traces[recovery].stop_events, [])
            self.assertEqual(len(traces[recovery].reads), 2)
        verdict = reconcile_round(evidence, traces, CANDIDATE_OFFSETS, RECOVERY_TIMES)
        self.assertEqual(verdict.overall, OVERALL_CONFIRMED)
        self.assertEqual(verdict.possible_worker_open, {6.0, 7.0})

    def test_stop_before_delay_5_wait4_terminates_right_after_first_pending(
        self,
    ) -> None:
        evidence = base_evidence("west-zone")
        traces = self.run_candidate(
            wait=wait_fixed(4),
            stop=stop_before_delay(5),
        )
        for recovery in RECOVERY_TIMES:
            trace = traces[recovery]
            self.assertEqual(len(trace.reads), 1)
            self.assertEqual(trace.sleeps, [])
            self.assertEqual(len(trace.stop_events), 1)
            event = trace.stop_events[0]
            # Outcome at second 1 plus the upcoming four-second wait reaches
            # the cap exactly, so the second read never happens.
            self.assertEqual(event.seconds_since_start, 1.0)
            self.assertEqual(event.upcoming_sleep, 4.0)
            self.assertIs(trace.outcome, STOPPED)

        verdict = reconcile_round(evidence, traces, CANDIDATE_OFFSETS, RECOVERY_TIMES)
        self.assertEqual(verdict.overall, OVERALL_TERMINATED)
        reason = verdict.termination_reason
        assert reason is not None
        self.assertIn("upcoming_sleep=4.0", reason)

    def test_attempt_cap_terminates_first(self) -> None:
        traces = self.run_candidate(
            wait=wait_fixed(2),
            stop=stop_after_attempt(2),
            responses=two_gap_responses(),
        )
        for recovery in RECOVERY_TIMES:
            trace = traces[recovery]
            self.assertEqual(len(trace.reads), 2)
            self.assertEqual(len(trace.sleeps), 1)
            self.assertEqual(len(trace.stop_events), 1)
            self.assertEqual(trace.stop_events[0].attempt, 2)
            self.assertIs(trace.outcome, STOPPED)
        evidence = base_evidence("west-zone")
        verdict = reconcile_round(evidence, traces, CANDIDATE_OFFSETS, RECOVERY_TIMES)
        self.assertEqual(verdict.overall, OVERALL_TERMINATED)
        reason = verdict.termination_reason
        assert reason is not None
        self.assertIn("attempt 2", reason)

    def test_time_cap_terminates_before_attempt_cap_would(self) -> None:
        def build_stop(trace: Trace) -> tenacity.stop.stop_base:
            return tenacity.stop_any(
                RecordingStop(stop_after_attempt(10), "attempt-cap", trace),
                RecordingStop(stop_before_delay(5), "time-cap", trace),
            )

        traces = self.run_candidate(
            wait=wait_fixed(4),
            stop_builder=build_stop,
        )
        for recovery in RECOVERY_TIMES:
            trace = traces[recovery]
            self.assertEqual(len(trace.reads), 1)
            self.assertEqual(trace.sleeps, [])
            self.assertEqual(len(trace.stop_events), 1)
            # The attempt cap would allow ten attempts; only the time cap is
            # due after the first pending response.
            self.assertEqual(trace.stop_events[0].label, "time-cap")
        evidence = base_evidence("west-zone")
        verdict = reconcile_round(evidence, traces, CANDIDATE_OFFSETS, RECOVERY_TIMES)
        self.assertEqual(verdict.overall, OVERALL_TERMINATED)

    def test_attempt_cap_terminates_first_inside_combined_stop(self) -> None:
        def build_stop(trace: Trace) -> tenacity.stop.stop_base:
            return tenacity.stop_any(
                RecordingStop(stop_after_attempt(2), "attempt-cap", trace),
                RecordingStop(stop_before_delay(99), "time-cap", trace),
            )

        traces = self.run_candidate(
            wait=wait_fixed(2),
            stop_builder=build_stop,
            responses=two_gap_responses(),
        )
        for recovery in RECOVERY_TIMES:
            trace = traces[recovery]
            self.assertEqual(len(trace.reads), 2)
            self.assertEqual(len(trace.stop_events), 1)
            self.assertEqual(trace.stop_events[0].label, "attempt-cap")
            self.assertEqual(trace.stop_events[0].attempt, 2)
        verdict = reconcile_round(
            base_evidence("west-zone"),
            traces,
            CANDIDATE_OFFSETS,
            RECOVERY_TIMES,
        )
        self.assertEqual(verdict.overall, OVERALL_TERMINATED)

    def test_wait_chain_reproduces_fixed_wait_verdicts(self) -> None:
        evidence = base_evidence("west-zone")

        chain3 = wait_chain(wait_fixed(3), wait_fixed(9))
        traces3 = self.run_candidate(wait=chain3)
        verdict3 = reconcile_round(evidence, traces3, CANDIDATE_OFFSETS, RECOVERY_TIMES)
        self.assertEqual(verdict3.overall, OVERALL_CONFIRMED)
        self.assertEqual(verdict3.possible_worker_open, {6.0, 7.0})
        for recovery in RECOVERY_TIMES:
            self.assertEqual(traces3[recovery].sleeps[0].duration, 3.0)

        chain4 = wait_chain(wait_fixed(4), wait_fixed(9))
        traces4 = self.run_candidate(wait=chain4)
        verdict4 = reconcile_round(evidence, traces4, CANDIDATE_OFFSETS, RECOVERY_TIMES)
        self.assertEqual(verdict4.overall, OVERALL_UNDECIDED)
        self.assertEqual(
            verdict4.verdict_for(5, 5.0).status, STATUS_MISSING_OBSERVATION
        )

    def test_wait_chain_exhausts_into_last_strategy_across_two_gaps(self) -> None:
        traces = self.run_candidate(
            wait=wait_chain(wait_fixed(2), wait_fixed(8)),
            responses=two_gap_responses(),
        )
        for recovery in RECOVERY_TIMES:
            self.assertEqual(
                [record.duration for record in traces[recovery].sleeps],
                [2.0, 8.0],
            )

        # recovery 5: read #2 opens 6, read #3 opens 17.
        self.assertEqual(
            [read.worker_open for read in traces[5.0].reads], [0.0, 6.0, 17.0]
        )
        # recovery 6: read #2 opens 7, read #3 opens 18.
        self.assertEqual(
            [read.worker_open for read in traces[6.0].reads], [0.0, 7.0, 18.0]
        )

        evidence = Evidence(
            name="two-gap",
            planned_sleep=(2.0, 2.0),
            sleep_entry=2.0,
            sleep_duration=2.0,
            vendor_receipts=[
                VendorReceipt(P18_TICKET, VENDOR_OPEN, VENDOR_DELIVER, SAMPLE_PAYLOAD),
                # vendor 22 == worker 18 under offset 4 (recovery 6) and
                # worker 17 under offset 5 (recovery 5).
                VendorReceipt(P19_TICKET, 22.0, 23.0, SAMPLE_PAYLOAD),
            ],
        )
        verdict = reconcile_round(evidence, traces, CANDIDATE_OFFSETS, RECOVERY_TIMES)
        self.assertEqual(verdict.overall, OVERALL_CONFIRMED)
        # Both gapped waits are bound by the same single clock offset: the
        # matched (offset, recovery) pairs coincide for both reads.
        matched_pairs = {
            (timeline.offset, timeline.recovery)
            for timeline in verdict.timeline_verdicts
            if timeline.status == STATUS_MATCHED
        }
        self.assertEqual(matched_pairs, {(4, 6.0), (5, 5.0)})

    def test_truncation_sequence_locates_first_gap_each_time(self) -> None:
        wait = wait_fixed(3)

        full = base_evidence("full")
        full_traces = self.run_candidate(wait=wait)
        full_verdict = reconcile_round(
            full, full_traces, CANDIDATE_OFFSETS, RECOVERY_TIMES
        )
        self.assertEqual(full_verdict.overall, OVERALL_CONFIRMED)
        self.assertEqual(full_verdict.possible_worker_open, {6.0, 7.0})

        plan_only = plan_only_evidence("plan-only")
        plan_verdict = reconcile_round(
            plan_only, full_traces, CANDIDATE_OFFSETS, RECOVERY_TIMES
        )
        self.assertEqual(plan_verdict.overall, OVERALL_TRUNCATED)
        plan_gap = plan_verdict.first_gap
        assert plan_gap is not None
        self.assertIn("sleep-entry", plan_gap)
        # The open time can only be inferred, never confirmed.
        self.assertEqual(plan_verdict.possible_worker_open, {6.0, 7.0})
        self.assertEqual(plan_verdict.timeline_verdicts, [])

        entry_only = entry_only_evidence("entry-only")
        entry_verdict = reconcile_round(
            entry_only, full_traces, CANDIDATE_OFFSETS, RECOVERY_TIMES
        )
        self.assertEqual(entry_verdict.overall, OVERALL_TRUNCATED)
        entry_gap = entry_verdict.first_gap
        assert entry_gap is not None
        self.assertIn("sleep-return", entry_gap)
        self.assertEqual(entry_verdict.possible_worker_open, {6.0, 7.0})

        open_only = open_only_evidence("open-only")
        open_verdict = reconcile_round(
            open_only, full_traces, CANDIDATE_OFFSETS, RECOVERY_TIMES
        )
        self.assertEqual(open_verdict.overall, OVERALL_UNDECIDED)
        statuses = {timeline.status for timeline in open_verdict.timeline_verdicts}
        # Timelines whose vendor open aligns prove the open time but not the
        # stripped result; the rest have no matching observation at all.
        self.assertEqual(
            statuses,
            {STATUS_UNPROVED_RESULT, STATUS_MISSING_OBSERVATION},
        )
        unproved = [
            timeline
            for timeline in open_verdict.timeline_verdicts
            if timeline.status == STATUS_UNPROVED_RESULT
        ]
        self.assertEqual(len(unproved), 2)
        for timeline in unproved:
            self.assertIsNotNone(timeline.worker_open)
            self.assertEqual(timeline.vendor_open, VENDOR_OPEN)
            self.assertIn("stripped", timeline.note)
        self.assertIsNotNone(open_verdict.first_gap)

    def test_open_time_pattern_classes_across_timelines(self) -> None:
        # Pattern 1 -- always the same open time: wait_fixed(4) absorbs both
        # recovery possibilities, so the candidate always opens at worker 7.
        pinned_traces = self.run_candidate(wait=wait_fixed(4))
        pinned = reconcile_round(
            base_evidence("pinned-open", second_vendor_open=VENDOR_OPEN),
            pinned_traces,
            CANDIDATE_OFFSETS,
            RECOVERY_TIMES,
        )
        self.assertEqual(pinned.overall, OVERALL_UNDECIDED)
        self.assertEqual(pinned.per_offset_worker_open[4], {7.0})
        self.assertEqual(pinned.per_offset_worker_open[5], set())
        self.assertTrue(
            all(
                timeline.worker_open in (None, 7.0)
                for timeline in pinned.timeline_verdicts
            )
        )

        # Pattern 2 -- the same open only under one offset: wait_fixed(3) with
        # a vendor-10 receipt lines up solely at worker 6 under the fast-4
        # offset (recovery 5).
        partial_traces = self.run_candidate(wait=wait_fixed(3))
        partial = reconcile_round(
            base_evidence("partial-open", second_vendor_open=10.0),
            partial_traces,
            CANDIDATE_OFFSETS,
            RECOVERY_TIMES,
        )
        self.assertEqual(partial.overall, OVERALL_UNDECIDED)
        self.assertEqual(partial.per_offset_worker_open[4], {6.0})
        self.assertEqual(partial.per_offset_worker_open[5], set())

        # Pattern 3 -- always different: vendor 13 cannot be reached under
        # either offset with either recovery.
        never = reconcile_round(
            base_evidence("never-open", second_vendor_open=13.0),
            partial_traces,
            CANDIDATE_OFFSETS,
            RECOVERY_TIMES,
        )
        self.assertEqual(never.overall, OVERALL_UNDECIDED)
        self.assertEqual(never.possible_worker_open, set())
        self.assertTrue(
            all(
                timeline.status == STATUS_MISSING_OBSERVATION
                for timeline in never.timeline_verdicts
            )
        )

        # Pattern 4 -- confirmed but with different worker opens per offset:
        # the west-zone receipt at vendor 11 matches worker 7 (fast 4) and
        # worker 6 (fast 5) alike.
        west = reconcile_round(
            base_evidence("west-zone"),
            partial_traces,
            CANDIDATE_OFFSETS,
            RECOVERY_TIMES,
        )
        self.assertEqual(west.overall, OVERALL_CONFIRMED)
        self.assertEqual(west.per_offset_worker_open[4], {7.0})
        self.assertEqual(west.per_offset_worker_open[5], {6.0})
        self.assertEqual(west.possible_worker_open, {6.0, 7.0})

    def test_multiround_archive_cross_checks_offsets(self) -> None:
        rng = random.Random(20261129)
        wait = wait_fixed(3)

        # Round kinds required by the audit:
        # * "always": the open matches under every surviving offset;
        # * "partial": it matches only under the fast-4 offset;
        # * "never": the receipt matches under no offset (always different);
        # * "eliminator": its first-read vendor observation rules out the
        #   fast-5 offset for itself and every later round.
        catalogue = {
            "always": base_evidence("always", second_vendor_open=VENDOR_OPEN),
            "partial": base_evidence("partial", second_vendor_open=10.0),
            "never": base_evidence("never", second_vendor_open=13.0),
            "eliminator": base_evidence(
                "eliminator",
                second_vendor_open=VENDOR_OPEN,
                first_vendor_open=4.0,
            ),
        }
        order = list(catalogue)
        rng.shuffle(order)
        # Pin the reproducible permutation the seeded shuffle produces.
        self.assertEqual(order, ["eliminator", "never", "partial", "always"])

        traces = {name: self.run_candidate(wait=wait) for name in order}

        standalone_never = reconcile_round(
            catalogue["never"],
            traces["never"],
            CANDIDATE_OFFSETS,
            RECOVERY_TIMES,
        )
        self.assertEqual(standalone_never.overall, OVERALL_UNDECIDED)
        self.assertTrue(
            all(
                timeline.status == STATUS_MISSING_OBSERVATION
                for timeline in standalone_never.timeline_verdicts
            )
        )

        standalone_partial = reconcile_round(
            catalogue["partial"],
            traces["partial"],
            CANDIDATE_OFFSETS,
            RECOVERY_TIMES,
        )
        self.assertEqual(standalone_partial.overall, OVERALL_UNDECIDED)
        self.assertEqual(standalone_partial.per_offset_worker_open[4], {6.0})
        self.assertEqual(standalone_partial.per_offset_worker_open[5], set())

        # The eliminator's first-read observation removes the fast-5 offset;
        # nothing before it has constrained the offsets yet.
        eliminator_index = order.index("eliminator")
        self.assertEqual(
            feasible_offsets(
                [catalogue[name] for name in order[:eliminator_index]],
                CANDIDATE_OFFSETS,
            ),
            {4, 5},
        )
        self.assertEqual(
            feasible_offsets(
                [catalogue[name] for name in order[: eliminator_index + 1]],
                CANDIDATE_OFFSETS,
            ),
            {4},
        )

        # Walk the archive in order: an offset eliminated by one round stays
        # out of every later round, and a later success never repairs a gap
        # recorded on an earlier round.
        prefix: list[Evidence] = []
        verdicts: dict[str, RoundVerdict] = {}
        feasibility: list[tuple[str, set[int]]] = []
        for name in order:
            prefix.append(catalogue[name])
            surviving = feasible_offsets(prefix, CANDIDATE_OFFSETS)
            feasibility.append((name, set(surviving)))
            verdicts[name] = reconcile_round(
                catalogue[name],
                traces[name],
                tuple(sorted(surviving)),
                RECOVERY_TIMES,
            )

        self.assertEqual(
            feasibility,
            [
                ("eliminator", {4}),
                ("never", {4}),
                ("partial", {4}),
                ("always", {4}),
            ],
        )

        # Terminated offsets do not come back: the later rounds confirm under
        # the sole surviving offset, while the earlier "never" gap stays open.
        self.assertEqual(verdicts["eliminator"].overall, OVERALL_CONFIRMED)
        self.assertEqual(verdicts["never"].overall, OVERALL_UNDECIDED)
        self.assertTrue(
            all(
                timeline.status == STATUS_MISSING_OBSERVATION
                for timeline in verdicts["never"].timeline_verdicts
            )
        )
        self.assertEqual(verdicts["partial"].overall, OVERALL_CONFIRMED)
        self.assertEqual(verdicts["partial"].possible_worker_open, {6.0})
        self.assertEqual(verdicts["always"].overall, OVERALL_CONFIRMED)
        self.assertEqual(verdicts["always"].possible_worker_open, {7.0})

    def test_multiround_generation_is_reproducible(self) -> None:
        def build(seed: int) -> list[float]:
            rng = random.Random(seed)
            openings = [10.0, 11.0, 13.0]
            rng.shuffle(openings)
            return openings

        self.assertEqual(build(20261129), build(20261129))
        # Seeds 0 and 1 produce different permutations of the same inputs.
        self.assertNotEqual(build(0), build(1))
        self.assertEqual(build(20261129), [13.0, 11.0, 10.0])


class SyncOfflineReconcileTests(OfflineReconcileTests):
    __unittest_skip__ = False

    @override
    def make_engine(self) -> SyncEngine:
        return SyncEngine()


class AsyncOfflineReconcileTests(OfflineReconcileTests):
    __unittest_skip__ = False

    @override
    def make_engine(self) -> AsyncEngine:
        return AsyncEngine()

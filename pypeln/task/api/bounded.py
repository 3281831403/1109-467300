import heapq
import typing as tp
from dataclasses import dataclass

from pypeln import utils as pypeln_utils
from pypeln.utils import A, B

from ..stage import Stage
from ..worker import ProcessFn, Worker
from .to_stage import to_stage


class ReadBlock(tp.NamedTuple):
    """Explicit read-block point emitted when the inbox reserve is exhausted."""

    key: tp.Any
    occupied: int
    limit: int
    required_extra: int
    reason: str


class BranchClosed(tp.NamedTuple):
    """Closure signal. Emitted once per branch even when it produced no records."""

    channel: str
    records: int


class Routed(tp.NamedTuple):
    """A finalized item delivered to one branch with true source provenance."""

    channel: str
    admission: int
    page: tp.Optional[int]
    pos: tp.Optional[int]
    record: tp.Any
    kind: str


class RejectedEvidence(tp.NamedTuple):
    """Evidence that was refused because its round was already closed."""

    evidence_no: tp.Any
    origin_round: int
    closed_round: int
    reason: str


class Hold(tp.NamedTuple):
    key: tp.Any
    admission: int
    record: tp.Any
    page: tp.Optional[int]
    pos: tp.Optional[int]
    deps: tp.Set[tp.Any]
    strip_no: tp.Any
    channel: tp.Optional[str] = None


class BoundedPolicy(pypeln_utils.Protocol):
    async def __call__(self, message: tp.Any, inbox: "BoundedRouter") -> None:
        ...


@dataclass
class BoundedRouter(ProcessFn):
    """
    Bounded inbox with a fixed number of off-queue pending retains.

    Messages that only resolve existing holds (markers, strip decisions,
    evidence) never consume a retain and are never blocked behind a waiting
    head item. Only genuinely new open details occupy a retain; when the
    reserve is full a `ReadBlock` diagnostic is emitted and reading pauses
    until a finalized hold returns its retain.
    """

    router: BoundedPolicy
    pending_limit: int
    channels: tp.Tuple[str, ...]
    on_close: tp.Optional[tp.Callable[["BoundedRouter"], tp.Awaitable[None]]] = None

    def __post_init__(self):
        self._holds: tp.Dict[tp.Any, Hold] = {}
        self._strips: tp.Dict[tp.Any, dict] = {}
        self._evidence_rounds: tp.Dict[tp.Any, int] = {}
        self._ready: tp.Dict[str, tp.List[tuple]] = {
            channel: [] for channel in self.channels
        }
        self._emitted_count: tp.Dict[str, int] = {
            channel: 0 for channel in self.channels
        }
        self._admission = 0
        self._worker: tp.Optional[Worker] = None
        self._parked: tp.List[dict] = []
        self._resolved_deps: tp.Set[tp.Any] = set()
        self._strip_channel: tp.Dict[tp.Any, str] = {}
        self.read_blocks: tp.List[ReadBlock] = []
        self.rejected: tp.List[RejectedEvidence] = []
        self.finalized_order: tp.List[tp.Any] = []

    @property
    def open_count(self) -> int:
        """Number of retains currently occupied by unfinished details."""
        return len(self._holds)

    @property
    def limit(self) -> int:
        return self.pending_limit

    def probe(self, extra: int = 1) -> bool:
        """Whether `extra` new open details would fit without blocking."""
        return self.open_count + extra <= self.pending_limit

    async def __call__(self, worker: Worker, **kwargs):
        self._worker = worker

        async for elem in worker.stage_params.input_queue:
            await self.router(elem.value, self)
            await self._drain()

        if self.on_close is not None:
            await self.on_close(self)
            await self._drain()

        while self._parked:
            if not self._retry_parked():
                raise RuntimeError(
                    "bounded inbox source exhausted while a parked admission "
                    "still cannot fit in the pending reserve"
                )
            await self._drain()

        if self._holds:
            unresolved = sorted(self._holds)
            raise RuntimeError(
                f"bounded inbox closed with {len(unresolved)} unresolved holds: "
                f"{unresolved}"
            )

        for channel in self.channels:
            await self._emit(
                BranchClosed(channel=channel, records=self._emitted_count[channel]),
                admission=-1,
                page=None,
                pos=None,
            )

    async def hold(
        self,
        key: tp.Any,
        record: tp.Any,
        *,
        page: tp.Optional[int],
        pos: tp.Optional[int],
        deps: tp.Iterable[tp.Any] = (),
        strip_no: tp.Any = None,
    ) -> tp.Optional[Hold]:
        """
        Admit a new open detail, occupying one of the pending retains.

        Returns the created `Hold`, or `None` when the reserve is full. On
        rejection a `ReadBlock` diagnostic is emitted and the request is parked
        at the head of the inbox: later resolving messages are still processed
        and, as soon as a retain returns, the parked request is retried in its
        original read order. A parked hold therefore never blocks evidence that
        would release another wait.
        """
        if key in self._holds or any(p["key"] == key for p in self._parked):
            raise KeyError(f"duplicate hold key: {key!r}")

        self._admission += 1
        request = {
            "key": key,
            "admission": self._admission,
            "record": record,
            "page": page,
            "pos": pos,
            "deps": set(deps),
            "strip_no": strip_no,
        }

        if self.open_count >= self.pending_limit:
            block = ReadBlock(
                key=key,
                occupied=self.open_count,
                limit=self.pending_limit,
                required_extra=self.open_count + 1 - self.pending_limit,
                reason="pending reserve exhausted by open details",
            )
            self.read_blocks.append(block)
            await self._emit(block, admission=-1, page=page, pos=pos)
            self._parked.append(request)
            return None

        return self._admit(request)

    def _admit(self, request: dict) -> Hold:
        deps = {dep for dep in request["deps"] if dep not in self._resolved_deps}
        channel = self._strip_channel.get(request["strip_no"])
        hold = Hold(
            key=request["key"],
            admission=request["admission"],
            record=request["record"],
            page=request["page"],
            pos=request["pos"],
            deps=deps,
            strip_no=request["strip_no"],
            channel=channel,
        )
        self._holds[hold.key] = hold
        if not hold.deps and hold.channel is not None:
            self._finalize(hold)
        return hold

    def _retry_parked(self) -> bool:
        progressed = False
        while self._parked and self.open_count < self.pending_limit:
            self._admit(self._parked.pop(0))
            progressed = True
        return progressed

    async def _drain(self):
        self._retry_parked()
        await self._pump_ready()

    def declare_strip(self, strip_no: tp.Any, keys: tp.Iterable[tp.Any], round_no: int):
        """Register a supplement strip covering holds on possibly different pages."""
        self._strips[strip_no] = {
            "keys": tuple(keys),
            "round": round_no,
            "valid": None,
            "revoked": False,
        }

    def decide_strip(self, strip_no: tp.Any, valid: bool):
        """Whole-strip decision: the entire strip is either valid or void."""
        strip = self._strips[strip_no]
        strip["valid"] = valid
        channel = self._channel_for(strip)
        dep = ("strip", strip_no)
        self._resolved_deps.add(dep)
        self._strip_channel[strip_no] = channel

        for key in strip["keys"]:
            hold = self._holds.get(key)
            if hold is None:
                continue
            hold = hold._replace(channel=channel)
            self._holds[key] = hold
            self._satisfy(dep, hold)

    def revoke_strip(self, strip_no: tp.Any):
        """Void a whole strip. Already emitted holds are not reopened."""
        strip = self._strips[strip_no]
        if strip["revoked"]:
            return
        strip["revoked"] = True
        strip["valid"] = False
        self._evidence_rounds[strip_no] = strip["round"]
        channel = self._channel_for(strip)
        dep = ("strip", strip_no)
        self._resolved_deps.add(dep)
        self._strip_channel[strip_no] = channel

        for key in strip["keys"]:
            hold = self._holds.get(key)
            if hold is None:
                continue
            hold = hold._replace(channel=channel)
            self._holds[key] = hold
            self._satisfy(dep, hold)

    def provide_marker(self, marker_key: tp.Any):
        """Deliver an identifier that later pages promised to waiting holds."""
        self._resolved_deps.add(marker_key)
        for key in list(self._holds):
            self._satisfy(marker_key, self._holds[key])

    async def submit_evidence(
        self, evidence_no: tp.Any, origin_round: int, strip_no: tp.Any
    ) -> bool:
        """
        Submit evidence with a round tag. Replays of evidence from a round
        already closed by a revocation are refused and surfaced as
        `RejectedEvidence`; only originals of the currently open round pass.
        """
        closed_round = self._evidence_rounds.get(strip_no)
        if closed_round is not None and origin_round <= closed_round:
            rejection = RejectedEvidence(
                evidence_no=evidence_no,
                origin_round=origin_round,
                closed_round=closed_round,
                reason="evidence round closed by strip revocation",
            )
            self.rejected.append(rejection)
            await self._emit(rejection, admission=-1, page=None, pos=None)
            return False

        return True

    def _channel_for(self, strip: dict) -> str:
        return self.channels[0] if strip["valid"] else self.channels[1]

    def _satisfy(self, dep: tp.Any, hold: Hold):
        if dep not in hold.deps:
            return

        hold.deps.discard(dep)
        if hold.deps or hold.channel is None:
            return

        self._finalize(hold)

    def _finalize(self, hold: Hold):
        self._holds.pop(hold.key, None)
        kind = "booking" if hold.channel == self.channels[0] else "void_evidence"
        routed = Routed(
            channel=hold.channel,
            admission=hold.admission,
            page=hold.page,
            pos=hold.pos,
            record=hold.record,
            kind=kind,
        )
        heapq.heappush(self._ready[hold.channel], (hold.admission, routed))
        self.finalized_order.append(hold.key)

    def _channel_barrier(self, channel: str) -> float:
        """
        Smallest admission of an open request that may still land in `channel`.

        Undecided holds and parked requests count for every channel; decided
        holds only block their own. Finalized records below the barrier can be
        emitted while preserving each branch's own downstream order.
        """
        pending = [
            hold.admission
            for hold in self._holds.values()
            if hold.channel is None or hold.channel == channel
        ]
        pending.extend(request["admission"] for request in self._parked)
        return min(pending) if pending else float("inf")

    async def _pump_ready(self):
        for channel in self.channels:
            barrier = self._channel_barrier(channel)
            ready = self._ready[channel]
            while ready and ready[0][0] < barrier:
                _, routed = heapq.heappop(ready)
                await self._emit(
                    routed,
                    admission=routed.admission,
                    page=routed.page,
                    pos=routed.pos,
                )
                self._emitted_count[channel] += 1

    async def _emit(
        self,
        value: tp.Any,
        *,
        admission: int,
        page: tp.Optional[int],
        pos: tp.Optional[int],
    ):
        index = (page, pos) if page is not None and pos is not None else (admission,)
        elem = pypeln_utils.Element(index=index, value=value)
        await self._worker.stage_params.output_queues.put(elem)


@tp.overload
def bounded_route(
    router: BoundedPolicy,
    stage: tp.Union[Stage[A], tp.Iterable[A], tp.AsyncIterable[A]],
    *,
    pending_limit: int,
    channels: tp.Tuple[str, ...],
    maxsize: int = 0,
    on_close: tp.Optional[tp.Callable[[BoundedRouter], tp.Awaitable[None]]] = None,
) -> Stage[B]:
    ...


@tp.overload
def bounded_route(
    router: BoundedPolicy,
    *,
    pending_limit: int,
    channels: tp.Tuple[str, ...],
    maxsize: int = 0,
    on_close: tp.Optional[tp.Callable[[BoundedRouter], tp.Awaitable[None]]] = None,
) -> pypeln_utils.Partial[Stage[B]]:
    ...


def bounded_route(
    router: BoundedPolicy,
    stage: tp.Union[
        Stage[A], tp.Iterable[A], tp.AsyncIterable[A], pypeln_utils.Undefined
    ] = pypeln_utils.UNDEFINED,
    *,
    pending_limit: int = 2,
    channels: tp.Tuple[str, ...] = ("inventory", "evidence"),
    maxsize: int = 0,
    on_close: tp.Optional[tp.Callable[[BoundedRouter], tp.Awaitable[None]]] = None,
) -> tp.Union[Stage[B], pypeln_utils.Partial[Stage[B]]]:
    """
    Creates a stage that acts as a bounded inbox for review details.

    The stage holds at most `pending_limit` unfinished details outside the
    pipeline queues. Resolving messages never take a retain so a waiting head
    detail cannot block evidence that would release another wait. Each entry in
    `channels` keeps its own downstream order, keyed by true source admission
    order, and every channel receives a closure signal even when empty.

    Arguments:
        router: Async function with signature `router(message, inbox) -> None`
            that drives the inbox through the `BoundedRouter` API.
        stage: A Stage, Iterable or AsyncIterable feeding domain messages.
        pending_limit: Number of off-queue unfinished details allowed.
        channels: Branch names; valid strips route to the first, void strips
            and revoked evidence to the second.
        maxsize: Backpressure size of the stage's input queue.
        on_close: Optional async hook awaited after the source is exhausted.

    Returns:
        A `Stage` of `Routed`, `ReadBlock` and `BranchClosed` records.
    """
    if isinstance(stage, pypeln_utils.Undefined):
        return pypeln_utils.Partial(
            lambda stage: bounded_route(
                router,
                stage,
                pending_limit=pending_limit,
                channels=channels,
                maxsize=maxsize,
                on_close=on_close,
            )
        )

    stage = to_stage(stage, maxsize=maxsize)

    return Stage(
        process_fn=BoundedRouter(
            router=router,
            pending_limit=pending_limit,
            channels=tuple(channels),
            on_close=on_close,
        ),
        workers=1,
        maxsize=maxsize,
        timeout=0,
        total_sources=1,
        dependencies=[stage],
        on_start=None,
        on_done=None,
        f_args=[],
    )

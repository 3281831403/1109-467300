"""Stubs for more_itertools.ledger"""

from collections.abc import Iterable
from typing import Any, Literal, NamedTuple

__all__ = [
    'LedgerArchive',
    'LedgerDelivery',
    'LedgerEntry',
    'LedgerError',
    'LedgerFailure',
    'LedgerHandoff',
    'LedgerMark',
    'LedgerMerger',
    'LedgerReceipt',
    'LedgerRun',
    'LedgerShard',
    'combine_handoffs',
    'merge_ledgers',
    'read_ledger',
]

_LedgerMarkerEvent = tuple[Literal['open', 'accept', 'withdraw'], str]
_LedgerEntryEvent = tuple[Literal['entry'], Any]
_LedgerEvent = _LedgerMarkerEvent | _LedgerEntryEvent

class LedgerError(ValueError): ...

class LedgerMark(NamedTuple):
    seq: int | None
    kind: Literal['open', 'accept', 'withdraw']
    ticket: str

class LedgerEntry(NamedTuple):
    seq: int
    ticket: str
    ref: Any

class LedgerRun(NamedTuple):
    lo: int
    hi: int
    status: Literal['accept', 'withdraw']
    ticket: str
    wseq: int | None
    wticket: str | None

class LedgerReceipt(NamedTuple):
    seq: int
    ticket: str
    original_seqs: tuple[int, ...]

class LedgerDelivery(NamedTuple):
    ticket: str
    status: Literal['accept', 'withdraw']
    lo: int
    hi: int
    entries: tuple[LedgerEntry, ...]
    receipt: LedgerReceipt | None

class LedgerFailure(NamedTuple):
    seq: int
    expected: str | tuple[str, ...] | None
    actual: str | tuple[str, ...] | None
    kind: Literal['close', 'mismatch', 'tail']

class LedgerArchive:
    def __init__(self) -> None: ...
    def store(self, seq: int, ticket: str, body: Any) -> str: ...
    def resolve(self, ref: Any) -> Any: ...
    def locate(self, ref: Any) -> tuple[int, str, Any]: ...

class LedgerShard:
    start: int
    end: int
    def __init__(
        self, start: int, end: int, inherited: tuple[str, ...] = ...
    ) -> None: ...
    @property
    def closed(self) -> bool: ...
    def feed(self, events: Iterable[_LedgerEvent]) -> LedgerShard: ...
    def close(self) -> LedgerHandoff: ...
    def handoff(self) -> LedgerHandoff: ...

class LedgerHandoff:
    start: int
    end: int
    complete: bool
    start_stack: tuple[LedgerMark, ...]
    end_stack: tuple[LedgerMark, ...]
    closures: tuple[tuple[int | None, LedgerMark], ...]
    roots: tuple[LedgerMark, ...]
    ranges: tuple[tuple[int, int], ...]
    entries: tuple[LedgerEntry, ...]
    failures: tuple[LedgerFailure, ...]
    def __init__(
        self,
        start: int,
        end: int,
        complete: bool,
        start_stack: tuple[LedgerMark, ...],
        end_stack: tuple[LedgerMark, ...],
        closures: tuple[tuple[int | None, LedgerMark], ...],
        roots: tuple[LedgerMark, ...],
        ranges: tuple[tuple[int, int], ...],
        entries: tuple[LedgerEntry, ...],
        failures: tuple[LedgerFailure, ...],
    ) -> None: ...
    def to_bytes(self) -> bytes: ...
    @classmethod
    def from_bytes(cls, data: bytes) -> LedgerHandoff: ...

def read_ledger(
    events: Iterable[_LedgerEvent],
    start: int,
    end: int,
    inherited: tuple[str, ...] = ...,
) -> LedgerHandoff: ...
def combine_handoffs(
    left: LedgerHandoff, right: LedgerHandoff
) -> LedgerHandoff: ...

class LedgerMerger:
    start: int
    end: int
    def __init__(self, start: int, end: int) -> None: ...
    @property
    def prefix_end(self) -> int: ...
    @property
    def error(self) -> LedgerFailure | None: ...
    @property
    def tail(self) -> LedgerFailure | None: ...
    @property
    def finalized(self) -> bool: ...
    def add(self, handover: LedgerHandoff) -> LedgerMerger: ...
    def runs_due(self) -> list[LedgerRun]: ...
    def deliver(
        self, archive: LedgerArchive | None = ...
    ) -> list[LedgerDelivery]: ...
    @property
    def deliveries(self) -> list[LedgerDelivery]: ...
    @property
    def receipts(self) -> list[LedgerReceipt]: ...
    def finalize(self) -> LedgerMerger: ...

def merge_ledgers(
    start: int, end: int, handovers: Iterable[LedgerHandoff]
) -> LedgerMerger: ...

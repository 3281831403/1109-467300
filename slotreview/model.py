# -*- coding: utf-8 -*-
"""Domain model: occupancy certificates, partial releases, permission states.

Identity rules from the brief
-----------------------------
* An occupancy certificate may have copies (抄件). Copies are merged only when
  they are verified to be the *same* certificate, i.e. share ``cert_id``.
* Certificates with different ``cert_id`` are independent signatures; their
  occupancy is unioned, so overlapping independent holds both keep the range
  occupied.
* A release targets one segment of the original certificate. Subtracting that
  segment from the cert's own coverage can still leave the bytes occupied by
  another independent certificate.
* A permission state is one complete interpretation of every unresolved old
  certificate for a whole board. A batch of adjacent process requests is
  evaluated under one state consistently; a robust fixed plan must survive
  every state.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from . import intervals as ivmod

Interval = ivmod.Interval


@dataclass(frozen=True)
class Request:
    """A next-process placeholder request."""

    name: str
    size: int
    align: int
    allowed: Tuple[Interval, ...]
    note: str = ""

    def __post_init__(self) -> None:
        if self.size <= 0 or self.align <= 0:
            raise ValueError("request %r needs positive size/align" % self.name)
        object.__setattr__(self, "allowed", tuple(ivmod.normalize(self.allowed)))

    @property
    def need_length(self) -> int:
        return self.size


@dataclass(frozen=True)
class CertCopy:
    """One witnessed copy/occurrence of an occupancy certificate."""

    cert_id: str
    interval: Interval
    origin: str = "tree"          # "memreserve" | "tree" | "workorder"
    note: str = ""


@dataclass(frozen=True)
class Release:
    """A release of one segment of the original certificate ``cert_id``."""

    cert_id: str
    segment: Interval
    note: str = ""


@dataclass(frozen=True)
class PermissionState:
    """One possible final recognition of the old certificates on a board.

    Exactly one of ``occupies`` / ``free`` may drive the state:

    * ``occupies``: extra intervals the recognised old certificate holds;
      the state free set is the board domain minus base occupancy and these.
    * ``free``: intervals the re-verification directly establishes as free
      (e.g. "only the left half is empty"); base occupancy is ignored on the
      assumption the board's settled ledger is empty.
    """

    name: str
    occupies: Tuple[Interval, ...] = ()
    free: Tuple[Interval, ...] = ()
    note: str = ""

    def __post_init__(self) -> None:
        if self.occupies and self.free:
            raise ValueError("state %r cannot set both occupies and free" % self.name)
        object.__setattr__(self, "occupies", tuple(ivmod.normalize(self.occupies)))
        object.__setattr__(self, "free", tuple(ivmod.normalize(self.free)))


@dataclass
class Board:
    """One whole board with its verified physical window and certificate file."""

    board_id: str
    domain: Interval
    copies: List[CertCopy] = field(default_factory=list)
    releases: List[Release] = field(default_factory=list)
    states: List[PermissionState] = field(default_factory=list)
    note: str = ""

    def default_state(self) -> PermissionState:
        if self.states:
            return self.states[0]
        return PermissionState("verified", note="no unresolved old certificate")


@dataclass
class ReviewCase:
    """A batch of requests to place on one board under every permission state."""

    case_id: str
    title: str
    board_id: str
    requests: List[Request]
    note: str = ""


@dataclass
class Scenario:
    boards: Dict[str, Board] = field(default_factory=dict)
    cases: List[ReviewCase] = field(default_factory=list)

    def add_board(self, board: Board) -> Board:
        self.boards[board.board_id] = board
        return board

    def add_case(self, case: ReviewCase) -> ReviewCase:
        self.cases.append(case)
        return case


class CertificateLedger:
    """Per-certificate active segments after copies merged and releases applied."""

    def __init__(self, copies: Optional[List[CertCopy]] = None) -> None:
        self._segments: Dict[str, List[Interval]] = {}
        self._meta: Dict[str, Dict[str, str]] = {}
        for copy in copies or []:
            self.add_copy(copy)

    def add_copy(self, copy: CertCopy) -> None:
        """Register a copy; copies of the same verified ``cert_id`` merge."""
        current = self._segments.setdefault(copy.cert_id, [])
        current.append(copy.interval)
        self._segments[copy.cert_id] = ivmod.normalize(current)
        meta = self._meta.setdefault(copy.cert_id, {})
        meta.setdefault("origin", copy.origin)
        if copy.note:
            meta["note"] = copy.note

    def release(self, cert_id: str, segment: Interval) -> List[Interval]:
        """Release a segment of the original certificate.

        Only this certificate's own coverage is subtracted; overlapping
        independent certificates are untouched.
        """
        if cert_id not in self._segments:
            raise KeyError("unknown certificate %r" % cert_id)
        self._segments[cert_id] = ivmod.subtract(self._segments[cert_id], [segment])
        return self._segments[cert_id]

    def active_segments(self, cert_id: str) -> List[Interval]:
        return list(self._segments.get(cert_id, []))

    def cert_ids(self) -> List[str]:
        return sorted(self._segments)

    def occupied(self, cert_ids: Optional[List[str]] = None) -> List[Interval]:
        """Union of all active certificate coverage (identity-merged first)."""
        ids = cert_ids if cert_ids is not None else self._segments.keys()
        all_segments: List[Interval] = []
        for cert_id in ids:
            all_segments.extend(self._segments.get(cert_id, []))
        return ivmod.normalize(all_segments)

    @classmethod
    def after_releases(cls, board: Board, up_to: Optional[int] = None) -> "CertificateLedger":
        """Build a ledger from ``board.copies`` then replay releases in order.

        ``up_to`` replays only the first ``up_to`` releases (stage snapshots).
        """
        ledger = cls(board.copies)
        releases = board.releases if up_to is None else board.releases[:up_to]
        for release in releases:
            ledger.release(release.cert_id, release.segment)
        return ledger


@dataclass
class ReleaseStage:
    """Snapshot of the board after one release step."""

    index: int
    release: Optional[Release]
    occupied: List[Interval]
    free: List[Interval]
    newly_freed: List[Interval]
    note: str = ""


def replay_release_sequence(board: Board) -> List[ReleaseStage]:
    """Replay the board's releases and report what each step actually frees."""
    ledger = CertificateLedger(board.copies)
    previous_free = ivmod.complement(board.domain, ledger.occupied())
    stages: List[ReleaseStage] = [
        ReleaseStage(
            index=0,
            release=None,
            occupied=ledger.occupied(),
            free=previous_free,
            newly_freed=[],
            note="初始档面（未解除）",
        )
    ]
    for index, release in enumerate(board.releases, start=1):
        ledger.release(release.cert_id, release.segment)
        occupied = ledger.occupied()
        free = ivmod.complement(board.domain, occupied)
        newly_freed = ivmod.subtract(free, previous_free)
        stages.append(
            ReleaseStage(
                index=index,
                release=release,
                occupied=occupied,
                free=free,
                newly_freed=newly_freed,
                note=release.note,
            )
        )
        previous_free = free
    return stages


def state_free_windows(board: Board, state: PermissionState,
                       ledger: Optional[CertificateLedger] = None) -> List[Interval]:
    """Compute the free windows of ``board`` under one permission state."""
    if state.free:
        return ivmod.normalize(ivmod.intersect_sets([board.domain], state.free))
    active_ledger = ledger or CertificateLedger.after_releases(board)
    occupied = ivmod.normalize(active_ledger.occupied() + list(state.occupies))
    return ivmod.complement(board.domain, occupied)

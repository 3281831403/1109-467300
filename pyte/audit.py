"""
    pyte.audit
    ~~~~~~~~~~

    Reconciliation (核单) entry point for old terminal scrolls (旧终端卷).

    A scroll is an ordered byte recording that arrived as packets
    (分包).  The same byte volume can be split into packets in more than
    one way, and the boundary placement changes what the terminal actually
    displays: :class:`~pyte.streams.ByteStream` chooses its decoder at
    the moment a block enters the stream, and ``ESC % @``
    (``1b 25 40``) switches to single-byte decoding while resetting the
    UTF-8 incremental decoder -- discarding an unfinished lead byte that
    was buffered from the same block.

    This module replays a scroll through the real
    :class:`pyte.streams.ByteStream` / :class:`pyte.screens.Screen`
    engine.  For every candidate packetization it performs **one**
    pass and captures every screen tag (取屏签条) at its own receipt
    point, so all tags referencing the same scroll share one packetization
    interpretation; intermediate screens that happen to look identical
    are never used to stitch independent replays together.  Sealed
    stamps (盖章) on the tags then eliminate packetizations that disagree
    with the recorded observations.

    Every reported cell carries its provenance (来处): the block id and
    the absolute byte span of the original character(s) that established
    it.  Combining marks are merged into the base cell while keeping all
    source origins, and the tail cell of a double-width character reports
    the same original character as its leading cell.

    The canonical case from the task description::

        tape = 1b 25 40 e9 78 | 1b 37 1b 5b 32 4a 1b 5b 48 | 1b 38 59

    * cut after ``e9`` (``1b 25 40 e9 | 78``): the buffered ``e9`` is
      cleared by the ``ESC % @`` decoder reset, only ``x`` is drawn, the
      cursor saved by the following ``ESC 7`` is column 1 and the final
      ``Y`` lands on zero-based column ``1``;
    * cut after ``40`` (``1b 25 40 | e9 78``): ``e9`` is read as
      single-byte ``é``, ``éx`` is drawn, the saved column is 2 and the
      final ``Y`` lands on column ``2``.

    The clear-and-home tag is identical under both readings; the later
    restore-cursor + ``Y`` stamp selects the consistent packetization.

    :license: LGPL, see LICENSE for more details.
"""
from __future__ import annotations

import codecs
import unicodedata
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Sequence

from wcwidth import wcwidth

from .screens import Char, Screen, StaticDefaultDict, grapheme_clusters
from .streams import ByteStream

__all__ = [
    "Origin",
    "Token",
    "Block",
    "Packetization",
    "Handover",
    "Scroll",
    "Seal",
    "Tag",
    "SealOutcome",
    "CellView",
    "TagView",
    "PacketReport",
    "Reconciliation",
    "AuditScreen",
    "AuditByteStream",
    "SpanDecoder",
    "packetization_from_cuts",
    "packetization_from_blocks",
    "replay",
    "replay_blocks",
    "coerce_handover",
    "audit",
    "reconcile",
    "audit_scroll",
    "canonical_handover",
    "canonical_audit",
    "combining_handover",
    "wide_tail_handover",
    "main",
]


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------

def _coerce_bytes(value: Any) -> bytes:
    """Coerce bytes / byte lists / hex strings into raw bytes."""
    if value is None:
        return b""
    if isinstance(value, bytes):
        return value
    if isinstance(value, bytearray):
        return bytes(value)
    if isinstance(value, str):
        text = value.strip()
        compact = text.replace(" ", "").replace(":", "").replace("-", "")
        if compact and all(c in "0123456789abcdefABCDEF" for c in compact):
            if len(compact) % 2 == 0:
                try:
                    return bytes.fromhex(compact)
                except ValueError:
                    pass
        return text.encode("utf-8")
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        return bytes(int(b) & 0xFF for b in value)
    raise TypeError(f"cannot coerce {value!r} to bytes")


def _parse_cell_key(key: Any) -> tuple[int, int]:
    """Parse a cell key into ``(row, column)``.

    Accepts ``(y, x)`` tuples/lists and strings such as ``"0,1"``,
    ``"0:1"`` or ``"0 1"``.
    """
    if isinstance(key, tuple) and len(key) == 2:
        return int(key[0]), int(key[1])
    if isinstance(key, list) and len(key) == 2:
        return int(key[0]), int(key[1])
    if isinstance(key, int):
        return key, 0
    if isinstance(key, str):
        cleaned = key.replace(";", ",").replace(":", ",").replace("/", ",")
        parts = [p for p in cleaned.replace(" ", ",").split(",") if p != ""]
        if len(parts) == 1:
            return int(parts[0]), 0
        if len(parts) >= 2:
            return int(parts[0]), int(parts[1])
    raise ValueError(f"cannot parse cell key {key!r} as (row, column)")


@dataclass(frozen=True)
class Origin:
    """The established origin (来处) of one source character.

    :param block: id of the packet/block that emitted the character.
    :param start: absolute start offset in the scroll tape (0-based,
        inclusive).
    :param end: absolute end offset (exclusive).
    :param text: the decoded character contributed by this byte span.
    :param raw: the original bytes covered by the span.
    """
    block: str
    start: int
    end: int
    text: str = ""
    raw: bytes = b""

    @property
    def length(self) -> int:
        return self.end - self.start

    def to_dict(self) -> dict[str, Any]:
        return {
            "block": self.block,
            "start": self.start,
            "end": self.end,
            "text": self.text,
            "bytes": self.raw.hex(),
        }


@dataclass(frozen=True)
class Token:
    """A decoded character together with its byte span."""
    char: str
    start: int
    end: int
    raw: bytes

    def to_origin(self, block_id: str) -> Origin:
        return Origin(block=block_id, start=self.start, end=self.end,
                       text=self.char, raw=self.raw)


@dataclass(frozen=True)
class Block:
    """One received packet (分包) of the scroll."""
    id: str
    data: bytes

    def __post_init__(self) -> None:
        if not isinstance(self.data, bytes):
            object.__setattr__(self, "data", _coerce_bytes(self.data))


@dataclass(frozen=True)
class Packetization:
    """A concrete packetization interpretation of one scroll volume.

    Blocks are contiguous slices of the shared tape; their cumulative
    lengths are the packet boundaries (cuts).
    """
    id: str
    blocks: tuple[Block, ...]
    kind: str = "permitted"
    label: str = ""

    def __post_init__(self) -> None:
        blocks = []
        for index, block in enumerate(self.blocks):
            if isinstance(block, Block):
                blocks.append(block)
            elif isinstance(block, Mapping):
                bid = block.get("id") or f"{self.id}:b{index}"
                blocks.append(Block(id=str(bid), data=block.get("data", b"")))
            else:
                blocks.append(Block(id=f"{self.id}:b{index}", data=block))
        object.__setattr__(self, "blocks", tuple(blocks))

    @property
    def tape(self) -> bytes:
        return b"".join(block.data for block in self.blocks)

    def cuts(self) -> tuple[int, ...]:
        """Cumulative end offsets of every block."""
        cuts: list[int] = []
        total = 0
        for block in self.blocks:
            total += len(block.data)
            cuts.append(total)
        return tuple(cuts)

    def block_by_id(self, block_id: str) -> Block:
        for block in self.blocks:
            if block.id == block_id:
                return block
        raise KeyError(f"unknown block id {block_id!r} in packetization {self.id!r}")

    def anchor_count(self, tag: "Tag") -> int:
        """Number of blocks that must have been fed when *tag* is taken."""
        if tag.block is not None:
            for index, block in enumerate(self.blocks):
                if block.id == tag.block:
                    return index + 1
            raise ValueError(
                f"tag {tag.id!r} anchors at unknown block {tag.block!r}")
        if tag.after is not None:
            if not 0 <= tag.after <= len(self.blocks):
                raise ValueError(
                    f"tag {tag.id!r} after={tag.after} out of range "
                    f"(0..{len(self.blocks)})")
            return tag.after
        return len(self.blocks)


def packetization_from_cuts(
    tape: bytes,
    cuts: Sequence[int],
    packet_id: str,
    *,
    kind: str = "permitted",
    label: str = "",
    block_ids: Sequence[str] | None = None,
) -> Packetization:
    """Build a :class:`Packetization` from a tape and cumulative cuts.

    *cuts* are cumulative byte offsets where blocks end; the last cut
    must equal ``len(tape)``.  For example cuts ``[4, 5, 14, 17]`` split
    a 17-byte tape into four packets.
    """
    tape = _coerce_bytes(tape)
    cuts = tuple(int(c) for c in cuts)
    if not cuts or cuts[-1] != len(tape):
        raise ValueError(
            f"cuts {cuts!r} must end at tape length {len(tape)}")
    if any(previous >= current for previous, current in zip((0,) + cuts, cuts)):
        raise ValueError(f"cuts must be strictly increasing: {cuts!r}")

    bounds = (0,) + cuts
    blocks: list[Block] = []
    for index in range(len(cuts)):
        bid = block_ids[index] if block_ids is not None else f"{packet_id}:b{index}"
        blocks.append(Block(id=str(bid), data=tape[bounds[index]:bounds[index + 1]]))
    return Packetization(id=packet_id, blocks=tuple(blocks), kind=kind, label=label)


def packetization_from_blocks(
    blocks: Sequence[Any],
    packet_id: str = "confirmed",
    *,
    kind: str = "confirmed",
    label: str = "",
) -> Packetization:
    """Build a :class:`Packetization` from explicit packets."""
    coerced: list[Block] = []
    for index, block in enumerate(blocks):
        if isinstance(block, Block):
            coerced.append(block)
        elif isinstance(block, Mapping):
            bid = str(block.get("id") or f"{packet_id}:b{index}")
            coerced.append(Block(id=bid, data=block.get("data", b"")))
        else:
            coerced.append(Block(id=f"{packet_id}:b{index}", data=_coerce_bytes(block)))
    return Packetization(id=packet_id, blocks=tuple(coerced), kind=kind, label=label)


@dataclass(frozen=True)
class SealOutcome:
    """Result of checking one sealed stamp against a replayed tag."""
    ok: bool
    mismatches: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {"ok": self.ok, "mismatches": list(self.mismatches)}


@dataclass(frozen=True)
class Seal:
    """A stamped observation (盖章) recorded on a screen tag.

    Any subset of the following may be provided; every provided clause
    must hold for the seal to match.
    """
    cells: Mapping[tuple[int, int], str] = field(default_factory=dict)
    cursor: tuple[int, int] | None = None
    rows: Sequence[str] | None = None
    expect_blank: bool = False
    predicate: Callable[["TagView"], bool] | None = None

    def check(self, view: "TagView") -> SealOutcome:
        mismatches: list[str] = []

        for key, expected in self.cells.items():
            y, x = key if isinstance(key, tuple) else _parse_cell_key(key)
            actual = view.cell(y, x).data
            if actual != expected:
                mismatches.append(
                    f"cell ({y},{x}): expected {expected!r}, got {actual!r}")

        if self.cursor is not None and view.cursor != tuple(self.cursor):
            mismatches.append(
                f"cursor: expected {tuple(self.cursor)}, got {view.cursor}")

        if self.rows is not None:
            expected_rows = tuple(self.rows)
            actual_rows = view.rows[:len(expected_rows)]
            for index, (expected, actual) in enumerate(zip(expected_rows, actual_rows)):
                if actual != expected:
                    mismatches.append(
                        f"row {index}: expected {expected!r}, got {actual!r}")
            if len(view.rows) < len(expected_rows):
                mismatches.append(
                    f"rows: expected {len(expected_rows)} lines, "
                    f"screen has {len(view.rows)}")

        if self.expect_blank and any(
                cell.role not in ("blank", "wide-tail") and cell.data.strip()
                for cell in view.cells.values()):
            occupied = [
                (cell.y, cell.x, cell.data)
                for cell in view.cells.values()
                if cell.data.strip()
            ]
            mismatches.append(f"screen expected blank, occupied cells: {occupied[:8]}")

        if self.predicate is not None and not self.predicate(view):
            mismatches.append("custom seal predicate rejected the tag view")

        return SealOutcome(ok=not mismatches, mismatches=tuple(mismatches))


@dataclass(frozen=True)
class Tag:
    """A screen-taking slip (取屏签条) anchored at a receipt point."""
    id: str
    after: int | None = None
    block: str | None = None
    seal: Seal | None = None
    note: str = ""


@dataclass
class CellView:
    """One visible grid cell at a tag point, with its provenance."""
    y: int
    x: int
    data: str
    width: int
    role: str
    origins: tuple[Origin, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "y": self.y,
            "x": self.x,
            "data": self.data,
            "width": self.width,
            "role": self.role,
            "origins": [origin.to_dict() for origin in self.origins],
        }


@dataclass
class TagView:
    """The actual screen state observed at one tag, plus origins."""
    id: str
    anchor_blocks: int
    cursor: tuple[int, int]
    saved_cursor: tuple[int, int] | None
    rows: tuple[str, ...]
    cells: dict[tuple[int, int], CellView]
    seal_result: SealOutcome | None = None

    def cell(self, y: int, x: int) -> CellView:
        return self.cells[(y, x)]

    def visible_cells(self) -> list[CellView]:
        """Cells carrying visible content (wide stubs excluded from text)."""
        return [
            cell for cell in self.cells.values()
            if cell.role in ("char", "wide", "combining")
        ]

    def origin_of(self, y: int, x: int) -> tuple[Origin, ...]:
        return self.cell(y, x).origins

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "anchor_blocks": self.anchor_blocks,
            "cursor": list(self.cursor),
            "saved_cursor": list(self.saved_cursor) if self.saved_cursor else None,
            "rows": list(self.rows),
            "cells": [cell.to_dict() for cell in self.cells.values()
                      if cell.origins or cell.data.strip()],
            "seal": self.seal_result.to_dict() if self.seal_result else None,
        }


@dataclass
class PacketReport:
    """Replay result for one packetization across every tag."""
    packetization: Packetization
    views: dict[str, TagView] = field(default_factory=dict)
    seal_results: dict[str, SealOutcome] = field(default_factory=dict)
    compatible: bool = True
    error: str | None = None

    def view(self, tag_id: str) -> TagView:
        return self.views[tag_id]

    def cell(self, tag_id: str, y: int, x: int) -> CellView:
        return self.views[tag_id].cell(y, x)

    def to_dict(self) -> dict[str, Any]:
        return {
            "packetization": {
                "id": self.packetization.id,
                "kind": self.packetization.kind,
                "label": self.packetization.label,
                "cuts": list(self.packetization.cuts()),
                "blocks": [
                    {"id": block.id, "bytes": block.data.hex()}
                    for block in self.packetization.blocks
                ],
            },
            "compatible": self.compatible,
            "error": self.error,
            "tags": [view.to_dict() for view in self.views.values()],
        }


@dataclass
class Handover:
    """The handover sheet (交接单) for one old terminal scroll.

    ``candidates`` are the packetization interpretations allowed by the
    handover's permissions; boundaries that are confirmed are encoded as
    shared blocks/cuts inside every candidate (or supplied as a single
    ``confirmed`` packetization).  All ``tags`` refer to this one volume
    and are replayed under every candidate with that candidate's own
    shared interpretation.
    """
    id: str = "old-terminal-scroll"
    tape: bytes | None = None
    candidates: tuple[Packetization, ...] = ()
    tags: tuple[Tag, ...] = ()
    columns: int = 80
    lines: int = 24
    note: str = ""

    def __post_init__(self) -> None:
        if self.tape is not None and not isinstance(self.tape, bytes):
            object.__setattr__(self, "tape", _coerce_bytes(self.tape))
        candidates = []
        for candidate in self.candidates:
            if isinstance(candidate, Packetization):
                candidates.append(candidate)
            elif isinstance(candidate, Mapping):
                candidates.append(_packetization_from_mapping(candidate))
            else:
                candidates.append(packetization_from_blocks(candidate))
        object.__setattr__(self, "candidates", tuple(candidates))
        tags = []
        for tag in self.tags:
            if isinstance(tag, Tag):
                tags.append(tag)
            elif isinstance(tag, Mapping):
                tags.append(_tag_from_mapping(tag))
            else:
                raise TypeError(f"invalid tag: {tag!r}")
        object.__setattr__(self, "tags", tuple(tags))

    def candidate(self, packet_id: str) -> Packetization:
        for candidate in self.candidates:
            if candidate.id == packet_id:
                return candidate
        raise KeyError(f"unknown packetization {packet_id!r}")


#: Alias: the audited volume itself.
Scroll = Handover


@dataclass
class Reconciliation:
    """The 核单 result: all candidate replays and the locked reading."""
    handover: Handover
    reports: list[PacketReport]
    locked: PacketReport | None
    survivors: list[PacketReport]

    @property
    def locked_packetization(self) -> Packetization | None:
        return self.locked.packetization if self.locked else None

    def report(self, packet_id: str | None = None) -> PacketReport:
        if packet_id is None:
            if self.locked is not None:
                return self.locked
            if len(self.reports) == 1:
                return self.reports[0]
            raise KeyError("no unique locked packetization; pass packet_id")
        for report in self.reports:
            if report.packetization.id == packet_id:
                return report
        raise KeyError(f"unknown packetization {packet_id!r}")

    def view(self, tag_id: str, packet_id: str | None = None) -> TagView:
        return self.report(packet_id).view(tag_id)

    def locked_cell(self, tag_id: str, y: int, x: int) -> CellView | None:
        """The cell at ``(y, x)`` under the unique locked reading, or None."""
        if self.locked is None:
            return None
        return self.locked.view(tag_id).cell(y, x)

    def locate(self, tag_id: str, y: int, x: int
               ) -> list[tuple[str, CellView]]:
        """Return ``(packetization id, cell)`` for the same queried cell
        under every candidate interpretation.

        This is the "hand back that packetization and the character's
        original position" answer when the stamps only lock one tier (or
        none): each :class:`CellView` carries its :attr:`CellView.origins`
        with block ids and absolute byte spans.
        """
        return [
            (report.packetization.id, report.view(tag_id).cell(y, x))
            for report in self.reports
        ]

    def to_dict(self) -> dict[str, Any]:
        return {
            "handover_id": self.handover.id,
            "locked": self.locked.packetization.id if self.locked else None,
            "survivors": [report.packetization.id for report in self.survivors],
            "reports": [report.to_dict() for report in self.reports],
        }

    def summary(self) -> str:
        lines = [f"核单卷 {self.handover.id}: {len(self.reports)} 种分包解释"]
        for report in self.reports:
            mark = "LOCK" if report is self.locked else (
                "SURVIVE" if report in self.survivors else "rejected")
            lines.append(
                f"  [{mark}] {report.packetization.id} "
                f"kind={report.packetization.kind} cuts={list(report.packetization.cuts())} "
                f"compatible={report.compatible}")
            for tag_id, outcome in report.seal_results.items():
                status = "seal-ok" if outcome.ok else "seal-FAIL"
                lines.append(f"      - tag {tag_id}: {status}")
                for mismatch in outcome.mismatches:
                    lines.append(f"          {mismatch}")
        if self.locked is not None:
            lines.append(f"锁定分包: {self.locked.packetization.id}")
        else:
            lines.append("没有唯一锁定的分包；存活解释: "
                         + ", ".join(r.packetization.id for r in self.survivors))
        return "\n".join(lines)

    def __str__(self) -> str:
        return self.summary()


# ---------------------------------------------------------------------------
# Provenance-aware replay engine
# ---------------------------------------------------------------------------

class SpanDecoder:
    """UTF-8 incremental decoder that records character byte spans.

    The returned text is produced by the standard library incremental
    decoder (so replay stays byte-for-byte faithful to
    :class:`pyte.streams.ByteStream`); a parallel byte-wise scan tracks
    the absolute byte span of every emitted character, including
    sequences that complete across packet boundaries.  ``reset()`` mirrors
    the decoder reset performed by ``ESC % @``.
    """

    def __init__(self) -> None:
        self._inner = codecs.getincrementaldecoder("utf-8")("replace")
        self._span_decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self.block_id = ""
        self.block_base = 0
        self.tokens: list[Token] = []
        self.last_text = ""
        self._seq_start: int | None = None
        self._seq_positions: list[int] = []
        self._seq_bytes: list[int] = []

    def begin_block(self, block_id: str, base: int) -> None:
        self.block_id = block_id
        self.block_base = base
        self.tokens = []

    def reset(self) -> None:
        self._inner.reset()
        self._span_decoder.reset()
        self.tokens = []
        self.last_text = ""
        self._seq_start = None
        self._seq_positions = []
        self._seq_bytes = []

    def decode(self, data: bytes, final: bool = False) -> str:  # noqa: A003
        # The returned text is exactly what ByteStream would hand to the
        # parser; the byte-wise scan only attaches spans to characters.
        text = self._inner.decode(data, final)
        self.last_text = text
        for index, byte in enumerate(data):
            position = self.block_base + index
            emitted = self._span_decoder.decode(bytes((byte,)), final)
            self._scan_byte(byte, position, emitted)
        return text

    def _emit_token(self, char: str, start: int, end: int,
                    raw: bytes) -> None:
        self.tokens.append(Token(char=char, start=start, end=end, raw=raw))

    def _flush_pending(self, until: int, emitted: str) -> None:
        """Account for a pending (now invalid) sequence flushed by *emitted*."""
        if self._seq_start is None:
            for char in emitted:
                self._emit_token(char, until, until + 1, b"")
            return
        raw = bytes(self._seq_bytes)
        start = self._seq_start
        chars = list(emitted)
        if chars:
            # The first replacement stands for the whole malformed prefix.
            self._emit_token(chars[0], start, until, raw)
            for char in chars[1:]:
                self._emit_token(char, until, until + 1, b"")
        else:
            self._emit_token("�", start, until, raw)
        self._seq_start = None
        self._seq_positions = []
        self._seq_bytes = []

    def _scan_byte(self, byte: int, position: int, emitted: str) -> None:
        if byte < 0x80:
            # ASCII: terminates any pending multibyte sequence, then emits.
            if self._seq_start is not None:
                self._flush_pending(position, emitted)
                return
            for char in emitted or chr(byte):
                self._emit_token(char, position, position + 1, bytes((byte,)))
            return

        if 0xC0 <= byte <= 0xFD:
            # Lead byte: a previous pending sequence is flushed first.
            if self._seq_start is not None:
                self._flush_pending(position, emitted)
                self._seq_start = position
                self._seq_positions = [position]
                self._seq_bytes = [byte]
                return
            self._seq_start = position
            self._seq_positions = [position]
            self._seq_bytes = [byte]
            if emitted:
                for char in emitted:
                    self._emit_token(char, position, position + 1, bytes((byte,)))
            return

        # Continuation byte (0x80..0xBF): accumulate or complete a sequence.
        if self._seq_start is not None:
            self._seq_positions.append(position)
            self._seq_bytes.append(byte)
        if emitted:
            chars = list(emitted)
            if self._seq_start is not None:
                raw = bytes(self._seq_bytes)
                self._emit_token(chars[0], self._seq_start, position + 1, raw)
                for char in chars[1:]:
                    self._emit_token(char, position, position + 1, bytes((byte,)))
                self._seq_start = None
                self._seq_positions = []
                self._seq_bytes = []
            else:
                for char in chars:
                    self._emit_token(char, position, position + 1, bytes((byte,)))


class BlockTrace:
    """Character/span table for the block currently entering the stream."""

    def __init__(self, block_id: str, base: int, text: str,
                 tokens: list[Token]) -> None:
        self.block_id = block_id
        self.base = base
        self.text = text
        self.tokens = tokens
        self._scan = 0

    def resolve_run(self, run: str) -> list[Origin]:
        """Map a draw run (a contiguous slice of the block text) to origins."""
        if not run:
            return []
        index = self.text.find(run, self._scan)
        if index < 0:
            index = self.text.find(run)
        if index < 0 or len(self.tokens) != len(self.text):
            # Defensive fallback: attribute the run to the block itself.
            return [
                Origin(block=self.block_id,
                       start=self.base + i, end=self.base + i + 1,
                       text=char, raw=char.encode("utf-8", "replace"))
                for i, char in enumerate(run)
            ]
        self._scan = index + len(run)
        return [self.tokens[i].to_origin(self.block_id)
                for i in range(index, index + len(run))]


class AuditRow(StaticDefaultDict[int, Char]):
    """A screen row that remembers the origin map of its cells."""

    def __init__(self, default: Char, y: int, screen: "AuditScreen") -> None:
        super().__init__(default)
        self.y = y
        self._audit_screen = screen
        self.origin_map: dict[int, tuple[Origin, ...]] = {}

    def __setitem__(self, key: int, value: Char) -> None:
        super().__setitem__(key, value)
        self._audit_screen._on_row_set(self, key, value)

    def pop(self, key: int, *default: Any) -> Any:
        result = super().pop(key, *default)
        self.origin_map.pop(key, None)
        return result

    def clear(self) -> None:
        super().clear()
        self.origin_map.clear()


class AuditBuffer(dict[int, AuditRow]):
    """The screen buffer mapping row numbers to :class:`AuditRow`."""

    def __init__(self, screen: "AuditScreen") -> None:
        super().__init__()
        self._audit_screen = screen

    def __missing__(self, key: int) -> AuditRow:
        row = AuditRow(self._audit_screen.default_char, key, self._audit_screen)
        self[key] = row
        return row

    def __setitem__(self, key: int, value: AuditRow) -> None:
        if isinstance(value, AuditRow):
            value.y = key
        super().__setitem__(key, value)


class AuditScreen(Screen):
    """A :class:`~pyte.screens.Screen` recording cell provenance."""

    def __init__(self, columns: int = 80, lines: int = 24) -> None:
        super().__init__(columns, lines)
        self.buffer = AuditBuffer(self)  # type: ignore[assignment]
        self._trace: BlockTrace | None = None
        self._plan: deque[tuple[str, tuple[Origin, ...]]] | None = None
        self._erasing = False
        self._shifting = 0

    # -- trace lifecycle -------------------------------------------------

    def begin_trace(self, trace: BlockTrace) -> None:
        self._trace = trace

    def end_trace(self) -> None:
        self._trace = None
        self._plan = None

    # -- cell write instrumentation --------------------------------------

    def draw(self, data: str) -> None:  # type: ignore[override]
        trace = self._trace
        if trace is None:
            super().draw(data)
            return

        translated = data.translate(
            self.g1_charset if self.charset else self.g0_charset)
        run_origins = trace.resolve_run(data)

        plan: deque[tuple[str, tuple[Origin, ...]]] = deque()
        data_clusters = list(grapheme_clusters(data))
        translated_clusters = list(grapheme_clusters(translated))
        origin_pos = 0
        for cluster_index, cluster in enumerate(data_clusters):
            cluster_origins = tuple(run_origins[origin_pos:origin_pos + len(cluster)])
            origin_pos += len(cluster)
            translated_cluster = (
                translated_clusters[cluster_index]
                if cluster_index < len(translated_clusters) else cluster)
            width = wcwidth(translated_cluster)
            if width == 1:
                plan.append(("write", cluster_origins))
            elif width == 2:
                plan.append(("wide-base", cluster_origins))
                plan.append(("wide-tail", cluster_origins))
            elif width == 0 and all(
                    unicodedata.combining(char) for char in translated_cluster):
                plan.append(("combine", cluster_origins))
            else:
                break  # unprintable / zero-width non-combining stops drawing

        self._plan = plan
        try:
            super().draw(data)
        finally:
            self._plan = None

    def _on_row_set(self, row: AuditRow, key: int, value: Char) -> None:
        if self._plan is not None and self._shifting == 0:
            role, origins = self._plan.popleft()
            if role == "combine":
                previous = row.origin_map.get(key, ())
                row.origin_map[key] = tuple(previous) + tuple(origins)
            else:
                row.origin_map[key] = tuple(origins)
        elif self._erasing:
            row.origin_map.pop(key, None)

    # -- mutation provenance migration ----------------------------------

    def reset(self) -> None:
        super().reset()
        self.buffer = AuditBuffer(self)  # type: ignore[assignment]

    def erase_in_display(self, how: int = 0, *args: Any, **kwargs: Any) -> None:
        self._erasing = True
        try:
            super().erase_in_display(how, *args, **kwargs)
        finally:
            self._erasing = False

    def erase_in_line(self, how: int = 0, private: bool = False) -> None:
        self._erasing = True
        try:
            super().erase_in_line(how, private)
        finally:
            self._erasing = False

    def erase_characters(self, count: int | None = None) -> None:
        self._erasing = True
        try:
            super().erase_characters(count)
        finally:
            self._erasing = False

    def insert_characters(self, count: int | None = None) -> None:
        line = self.buffer[self.cursor.y]
        snapshot = dict(line.origin_map)
        self._shifting += 1
        try:
            super().insert_characters(count)
        finally:
            self._shifting -= 1
        migrated: dict[int, tuple[Origin, ...]] = {}
        shift = count or 1
        for key, origins in snapshot.items():
            if key >= self.cursor.x:
                migrated[key + shift] = origins
            else:
                migrated[key] = origins
        line.origin_map = migrated

    def delete_characters(self, count: int | None = None) -> None:
        line = self.buffer[self.cursor.y]
        snapshot = dict(line.origin_map)
        self._shifting += 1
        try:
            super().delete_characters(count)
        finally:
            self._shifting -= 1
        count = count or 1
        migrated: dict[int, tuple[Origin, ...]] = {}
        for key, origins in snapshot.items():
            if self.cursor.x <= key < self.cursor.x + count:
                continue
            if key >= self.cursor.x + count:
                migrated[key - count] = origins
            else:
                migrated[key] = origins
        line.origin_map = migrated

    # -- snapshots --------------------------------------------------------

    def snapshot(self, tag_id: str, anchor_blocks: int) -> TagView:
        cells: dict[tuple[int, int], CellView] = {}
        for y in range(self.lines):
            row = self.buffer[y]
            for x in range(self.columns):
                char = row[x]
                data = char.data
                origins = tuple(row.origin_map.get(x, ()))
                if data == "":
                    width = 0
                    role = "wide-tail" if origins else "blank"
                elif data == " ":
                    width = 1
                    role = "blank"
                elif len(origins) > 1 or (
                        origins and any(unicodedata.combining(c) for c in data)):
                    width = wcwidth(data)
                    role = "combining"
                elif wcwidth(data) == 2:
                    width = 2
                    role = "wide"
                else:
                    width = wcwidth(data)
                    role = "char"
                cells[(y, x)] = CellView(
                    y=y, x=x, data=data, width=width, role=role, origins=origins)

        saved_cursor: tuple[int, int] | None = None
        if self.savepoints:
            saved = self.savepoints[-1].cursor
            saved_cursor = (saved.x, saved.y)

        return TagView(
            id=tag_id,
            anchor_blocks=anchor_blocks,
            cursor=(self.cursor.x, self.cursor.y),
            saved_cursor=saved_cursor,
            rows=tuple(self.display),
            cells=cells,
        )


class AuditByteStream(ByteStream):
    """ByteStream that exposes a character/span trace per entered block."""

    def __init__(self, screen: AuditScreen) -> None:
        super().__init__(screen)
        self.span_decoder = SpanDecoder()
        self.utf8_decoder = self.span_decoder  # type: ignore[assignment]

    def feed_block(self, data: bytes, block_id: str, base: int) -> None:
        data = _coerce_bytes(data)
        screen = self.listener
        assert isinstance(screen, AuditScreen)

        # Decode with the codec active when the block enters ByteStream,
        # mirroring ByteStream.feed's entry-time branch exactly.
        if self.use_utf8:
            self.span_decoder.begin_block(block_id, base)
            text = self.span_decoder.decode(data)
            tokens = list(self.span_decoder.tokens)
        else:
            text = "".join(map(chr, data))
            tokens = [
                Token(char=chr(byte), start=base + index, end=base + index + 1,
                      raw=bytes((byte,)))
                for index, byte in enumerate(data)
            ]

        trace = BlockTrace(block_id=block_id, base=base, text=text, tokens=tokens)
        screen.begin_trace(trace)
        try:
            # Parse the decoded text through the persistent Stream FSM so
            # sequences spanning blocks and the ESC % @ mode switch behave
            # exactly as in pyte's ByteStream.
            super(ByteStream, self).feed(text)
        finally:
            screen.end_trace()


# ---------------------------------------------------------------------------
# Replay and reconciliation entry points
# ---------------------------------------------------------------------------

def replay(
    packetization: Packetization,
    tags: Sequence[Tag] = (),
    *,
    columns: int = 80,
    lines: int = 24,
) -> PacketReport:
    """Replay one packetization through pyte, capturing all *tags* once.

    The whole packet sequence is fed through a single
    :class:`AuditByteStream` / :class:`AuditScreen` pair; tags are
    snapshots taken at their anchored receipt points.  This is the
    "determined original packetization used as-is" entry.
    """
    screen = AuditScreen(columns, lines)
    stream = AuditByteStream(screen)

    ordered_tags = sorted(tags, key=lambda tag: packetization.anchor_count(tag))
    views: dict[str, TagView] = {}
    outcomes: dict[str, SealOutcome] = {}

    def capture(tag: Tag, anchor: int) -> None:
        view = screen.snapshot(tag.id, anchor)
        if tag.seal is not None:
            outcome = tag.seal.check(view)
            view.seal_result = outcome
            outcomes[tag.id] = outcome
        views[tag.id] = view

    for tag in ordered_tags:
        if packetization.anchor_count(tag) == 0:
            capture(tag, 0)

    offset = 0
    fed = 0
    tags_by_anchor: dict[int, list[Tag]] = {}
    for tag in tags:
        tags_by_anchor.setdefault(packetization.anchor_count(tag), []).append(tag)

    try:
        for block in packetization.blocks:
            stream.feed_block(block.data, block.id, offset)
            offset += len(block.data)
            fed += 1
            for tag in tags_by_anchor.get(fed, ()):
                capture(tag, fed)
    except Exception as exc:  # pragma: no cover - defensive report path
        return PacketReport(
            packetization=packetization, views=views, seal_results=outcomes,
            compatible=False, error=f"{type(exc).__name__}: {exc}")

    compatible = all(outcome.ok for outcome in outcomes.values())
    return PacketReport(
        packetization=packetization, views=views,
        seal_results=outcomes, compatible=compatible)


def replay_blocks(
    blocks: Sequence[Any],
    tags: Sequence[Tag] = (),
    *,
    packet_id: str = "confirmed",
    columns: int = 80,
    lines: int = 24,
) -> PacketReport:
    """Replay an explicitly known packet sequence (确定的原分包照用)."""
    packetization = packetization_from_blocks(
        blocks, packet_id=packet_id, kind="confirmed")
    return replay(packetization, tags, columns=columns, lines=lines)


def _packetization_from_mapping(spec: Mapping[str, Any]) -> Packetization:
    if "cuts" in spec or "tape" in spec:
        tape = _coerce_bytes(spec.get("tape", b""))
        cuts = spec["cuts"]
        if isinstance(cuts, str):
            cuts = [int(part) for part in cuts.replace(",", " ").split()]
        return packetization_from_cuts(
            tape, [int(c) for c in cuts],
            packet_id=str(spec.get("id", "candidate")),
            kind=str(spec.get("kind", "permitted")),
            label=str(spec.get("label", "")),
            block_ids=spec.get("block_ids"))
    return packetization_from_blocks(
        spec.get("blocks", []),
        packet_id=str(spec.get("id", "candidate")),
        kind=str(spec.get("kind", "permitted")),
        label=str(spec.get("label", "")))


def _seal_from_mapping(spec: Mapping[str, Any]) -> Seal:
    cells = {}
    for key, expected in (spec.get("cells") or {}).items():
        cells[_parse_cell_key(key)] = str(expected)
    cursor = spec.get("cursor")
    if isinstance(cursor, str):
        cursor = tuple(int(p) for p in cursor.replace(",", " ").split())
    elif cursor is not None:
        cursor = tuple(int(v) for v in cursor)
    rows = spec.get("rows")
    if isinstance(rows, str):
        rows = [rows]
    return Seal(
        cells=cells,
        cursor=tuple(cursor) if cursor is not None else None,  # type: ignore[arg-type]
        rows=tuple(str(row) for row in rows) if rows is not None else None,
        expect_blank=bool(spec.get("expect_blank", False)),
    )


def _tag_from_mapping(spec: Mapping[str, Any]) -> Tag:
    seal_spec = spec.get("seal")
    seal = _seal_from_mapping(seal_spec) if isinstance(seal_spec, Mapping) else None
    after = spec.get("after")
    return Tag(
        id=str(spec["id"]),
        after=int(after) if after is not None else None,
        block=str(spec["block"]) if spec.get("block") is not None else None,
        seal=seal,
        note=str(spec.get("note", "")),
    )


def coerce_handover(handover: Any) -> Handover:
    """Coerce a :class:`Handover`, mapping spec or scroll-like object."""
    if isinstance(handover, Handover):
        return handover
    if isinstance(handover, Mapping):
        return Handover(
            id=str(handover.get("id", "old-terminal-scroll")),
            tape=handover.get("tape"),
            candidates=list(handover.get("candidates")
                           or handover.get("packetizations") or ()),
            tags=list(handover.get("tags") or ()),
            columns=int(handover.get("columns", 80)),
            lines=int(handover.get("lines", 24)),
            note=str(handover.get("note", "")),
        )
    raise TypeError(f"cannot coerce {handover!r} into a Handover")


def audit(handover: Handover | Mapping[str, Any]) -> Reconciliation:
    """Reconcile one old terminal scroll against its screen tags.

    This is the 核单入口: every permitted packetization is replayed in a
    single pass with the same tag set; stamps determine which
    interpretation is established.  Returns a :class:`Reconciliation`
    with per-tag visible cells and origins and the unique locked
    packetization (if the stamps lock exactly one).
    """
    sheet = coerce_handover(handover)
    if not sheet.candidates:
        raise ValueError(
            "handover has no packetization candidates; supply confirmed "
            "blocks or permitted cuts")

    reports = [
        replay(candidate, sheet.tags, columns=sheet.columns, lines=sheet.lines)
        for candidate in sheet.candidates
    ]
    survivors = [report for report in reports if report.compatible]
    locked = survivors[0] if len(survivors) == 1 else None
    return Reconciliation(
        handover=sheet, reports=reports, locked=locked, survivors=survivors)


#: Explicit aliases for the entry point.
reconcile = audit
audit_scroll = audit


# ---------------------------------------------------------------------------
# Canonical scenarios from the task statement
# ---------------------------------------------------------------------------

#: The five opening bytes: start UTF-8, ``ESC % @`` switches to
#: single-byte (and resets the UTF-8 decoder), then ``e9 78``.
CANONICAL_HEAD = bytes.fromhex("1b2540e978")
#: Next block: DECSC (save cursor) + ED 2 (clear display) + CUP home.
CANONICAL_NEXT = bytes.fromhex("1b37") + bytes.fromhex("1b5b324a") + bytes.fromhex("1b5b48")
#: Original command DECRC (restore cursor) followed by ``Y``.
CANONICAL_TAIL = bytes.fromhex("1b38") + b"Y"
CANONICAL_TAPE = CANONICAL_HEAD + CANONICAL_NEXT + CANONICAL_TAIL

#: Cumulative cuts shared by both readings after the disputed head split:
#: head region ends at 5, NEXT ends at 14, TAIL ends at 17.
CANONICAL_CUTS_AFTER_E9 = (4, 5, 14, 17)
CANONICAL_CUTS_AFTER_40 = (3, 5, 14, 17)


def canonical_packetizations() -> tuple[Packetization, Packetization]:
    """The two permitted readings of the canonical scroll."""
    after_e9 = packetization_from_cuts(
        CANONICAL_TAPE, CANONICAL_CUTS_AFTER_E9,
        packet_id="after-e9", kind="permitted",
        label="在 e9 后分包: 1b2540e9 | 78 | save+clear+home | restore+Y",
        block_ids=("head-e9", "tail-x", "save-clear-home", "restore-y"))
    after_40 = packetization_from_cuts(
        CANONICAL_TAPE, CANONICAL_CUTS_AFTER_40,
        packet_id="after-40", kind="permitted",
        label="在 40 后分包: 1b2540 | e978 | save+clear+home | restore+Y",
        block_ids=("esc-pct-at", "e9-78", "save-clear-home", "restore-y"))
    return after_e9, after_40


def canonical_tags(y_column: int = 1) -> tuple[Tag, Tag]:
    """The two screen slips of the canonical scroll.

    The clear-and-home slip is anchored after the shared NEXT block
    (three packets fed) and cannot distinguish the readings.  The later
    restore-``Y`` slip records the zero-based column of ``Y``.
    """
    clear_tag = Tag(
        id="stamp-clear-home",
        after=3,
        seal=Seal(cursor=(0, 0), expect_blank=True),
        note="清屏并把当前光标移回左上后的签条：两种分包画面与当前光标相同")
    y_tag = Tag(
        id="stamp-restore-y",
        after=4,
        seal=Seal(cells={(0, y_column): "Y"}),
        note=f"原令恢复光标后送 Y 的后一张盖章：Y 在零基列 {y_column}")
    return clear_tag, y_tag


def canonical_handover(y_column: int = 1) -> Handover:
    """Build the canonical handover; the later stamp places Y at *y_column*."""
    after_e9, after_40 = canonical_packetizations()
    return Handover(
        id="GSB1109-PERSONAL-62769/canonical-column-puzzle",
        tape=CANONICAL_TAPE,
        candidates=(after_e9, after_40),
        tags=canonical_tags(y_column),
        note="两种收包记法清空后同屏；后一张盖章排掉不符的原分包")


def canonical_audit(y_column: int = 1) -> Reconciliation:
    """Run 核单 on the canonical column puzzle."""
    return audit(canonical_handover(y_column))


def combining_handover(finer_split: bool = False) -> Handover:
    """Combining-accent vignette: ``a`` + combining acute (``61 cc 81``).

    With ``finer_split=False`` the accent bytes stay together in the
    second packet (``61 | cc81``); with ``True`` the split cuts between
    every byte (``61 | cc | 81``) so the mark completes across packets.
    """
    if finer_split:
        blocks = [
            Block("base-a", b"\x61"),
            Block("acute-lead-cc", b"\xcc"),
            Block("acute-cont-81", b"\x81"),
        ]
        before_anchor = 1
    else:
        blocks = [
            Block("base-a", b"\x61"),
            Block("acute-cc81", b"\xcc\x81"),
        ]
        before_anchor = 1
    packetization = Packetization(
        id="combining-accent", blocks=tuple(blocks), kind="confirmed",
        label="组合重音切在两包间：签收前只见 a，读齐才是 á")
    tags = (
        Tag(id="stamp-before-sign", after=before_anchor,
            seal=Seal(cells={(0, 0): "a"}),
            note="签收前（重音字节尚未读齐）只看到 a"),
        Tag(id="stamp-complete", after=len(blocks),
            seal=Seal(cells={(0, 0): "á"}),
            note="读齐 cc 81 后 NFC 成 á；两处原字节均留"),
    )
    return Handover(
        id="GSB1109-PERSONAL-62769/combining-accent",
        tape=b"\x61\xcc\x81",
        candidates=(packetization,),
        tags=tags)


def wide_tail_handover() -> Handover:
    """Wide-character vignette: ``中`` (``e4 b8 ad``) occupies two cells."""
    packetization = packetization_from_blocks(
        [Block("wide-zhong", bytes.fromhex("e4b8ad"))],
        packet_id="wide-zhong", kind="confirmed",
        label="宽字 中 的尾格沿同一个原字")
    tags = (
        Tag(id="stamp-wide", after=1,
            seal=Seal(cells={(0, 0): "中"}),
            note="查宽字的尾格也沿同一个原字"),
    )
    return Handover(
        id="GSB1109-PERSONAL-62769/wide-tail",
        tape=bytes.fromhex("e4b8ad"),
        candidates=(packetization,),
        tags=tags)


# ---------------------------------------------------------------------------
# Command line entry: python -m pyte.audit [--json]
# ---------------------------------------------------------------------------

def _run_demonstrations() -> list[tuple[str, Reconciliation]]:
    return [
        ("canonical-Y@col1 (after-e9 stamp)", canonical_audit(1)),
        ("canonical-Y@col2 (after-40 stamp)", canonical_audit(2)),
        ("combining-accent", audit(combining_handover())),
        ("combining-accent-finer-split", audit(combining_handover(True))),
        ("wide-tail-zhong", audit(wide_tail_handover())),
    ]


def main(argv: Sequence[str] | None = None) -> int:
    import json
    import sys

    args = list(sys.argv[1:] if argv is None else argv)
    as_json = "--json" in args

    results = _run_demonstrations()
    if as_json:
        print(json.dumps([
            {"case": name, "reconciliation": recon.to_dict()}
            for name, recon in results
        ], ensure_ascii=False, indent=2))
        return 0

    for name, recon in results:
        print("=" * 72)
        print(f"核单案例: {name}")
        print(recon.summary())
        for report in recon.reports:
            for tag_id, view in report.views.items():
                print(f"  -- 签条 {tag_id} @{view.anchor_blocks} blocks "
                      f"cursor={view.cursor} saved={view.saved_cursor}")
                for cell in view.visible_cells():
                    origins = ", ".join(
                        f"{origin.block}[{origin.start}:{origin.end}]"
                        f"({origin.raw.hex()})"
                        for origin in cell.origins) or "-"
                    print(f"       cell({cell.y},{cell.x}) "
                          f"data={cell.data!r} role={cell.role} "
                          f"origins={origins}")
                tail = view.cell(0, 1)
                if tail.role == "wide-tail":
                    origins = ", ".join(
                        f"{origin.block}[{origin.start}:{origin.end}]"
                        for origin in tail.origins)
                    print(f"       cell(0,1) wide-tail data={tail.data!r} "
                          f"origins={origins}")
    print("=" * 72)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

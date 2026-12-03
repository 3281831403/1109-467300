"""Query VCD acquisition windows by logical bit.

The streaming :func:`vcd.reader.tokenize` interface is the default way to
consume a VCD file. This module adds a higher-level *random-access friendly*
entry point for questions of the form:

    "What were the values of ``word[-1]`` and ``alias[2]`` between times
    9 (inclusive) and 10 (exclusive), and where did each change come from?"

A logical bit is addressed by the reference name and index exactly as written
in a ``$var`` declaration, e.g. ``word[-1]``. Several declarations may share
one identifier code (VCD aliasing): ``word[2:-1]`` and ``alias[-1:2]`` both
use id code ``!`` but enumerate their four vector characters in opposite
index order. Querying either name projects the same underlying file token
through that declaration's index mapping, so ``word[-1]`` and ``alias[2]``
select the same (right-most) vector character and report the same original
change number.

The *change number* of a reported state is the absolute byte offset of the
first byte of the original value-change token in the VCD file (the ``b`` of a
vector descriptor or the state character of a scalar descriptor).

An :class:`VcdArchive` indexes the file into fixed-size byte blocks. Block
cuts are arbitrary and may fall in the middle of a change token or a dump
control block; the token scanner is boundary safe (a token spans blocks
exactly as it spans read buffers). A :class:`Checkpoint` records the byte
start of the next original token together with the interpreted state built so
far (declarations, current time, dump block, and the latest raw vector per id
code). Reading the window once from the archive head and once resuming from a
checkpoint over the later blocks yields identical bit states and change
numbers.

Short vector descriptors are decoded independently of any previous frame:
the received characters are right-aligned to the declared width and the
missing high (left-most) positions are padded with ``'0'``, matching the
minimal binary encoding emitted by ``VCDWriter`` for integer values
(``b1`` for a four-bit variable means ``0001``). Previous-frame state is never
used to fill a token.

Example::

    >>> import io
    >>> from vcd.window import query_window
    >>> vcd = (
    ...     b"$var wire 4 ! word[2:-1] $end\\n"
    ...     b"$var wire 4 ! alias[-1:2] $end\\n"
    ...     b"$enddefinitions $end\\n"
    ...     b"#8\\nb0001 !\\n"
    ...     b"#9\\nbX1 !\\nb00 !\\n"
    ...     b"#10\\nb01 !\\n"
    ... )
    >>> window = query_window(io.BytesIO(vcd), "word[-1]", 9, 10)
    >>> window.start.value
    '1'
    >>> [(event.time, event.value) for event in window.events]
    [(9, '1'), (9, '0')]
    >>> window.end.value
    '0'
    >>> query_window(io.BytesIO(vcd), "alias[2]", 9, 10).events == window.events
    True

"""

from __future__ import annotations

import io
import json
import os
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, NamedTuple

from vcd.reader import (
    _STATE_CHARS,
    Token,
    TokenKind,
    VarDecl,
    _parse_token,
    _split_bit_index,
    _TokenizerState,
)

__all__ = [
    "BitEvent",
    "BitRef",
    "BitSample",
    "BitWindow",
    "BitNotFound",
    "Block",
    "BlockIndex",
    "Checkpoint",
    "Interpretation",
    "LatestVector",
    "ResolvedBit",
    "ScannedToken",
    "VcdArchive",
    "Archive",
    "VCDArchive",
    "VcdFile",
    "VCDFile",
    "open_archive",
    "query_window",
    "query_windows",
    "query_bit",
    "read_window",
    "read_bit_window",
    "get_window",
    "logical_window",
    "query_logical_window",
    "window_query",
    "query_bit_window",
    "parse_bit_ref",
    "resolve_bit",
    "extract_bit",
    "normalize_time_range",
    "WindowResult",
    "QueryResult",
    "Window",
    "WindowQuery",
    "VCDReader",
    "VcdReader",
    "Reader",
    "ParseState",
    "ArchiveState",
    "BitChange",
    "BitState",
]


class BitNotFound(LookupError):
    """A requested logical bit cannot be resolved against the declarations."""


class BitRef(NamedTuple):
    """A logical bit addressed by its ``$var`` reference name and index.

    ``index`` is ``None`` for a bare reference name (only meaningful for a
    single-bit / unindexed declaration).
    """

    name: str
    # NamedTuple inherits tuple.index; the field name intentionally shadows it
    # because ``BitRef.index`` is the logical bit index.
    index: int | None = None  # type: ignore[assignment]

    def __str__(self) -> str:
        if self.index is None:
            return self.name
        return f"{self.name}[{self.index}]"


class BitEvent(NamedTuple):
    """One actual value-change token projected onto a logical bit.

    Every original change token inside the queried half-open time range is
    reported, even when the projected bit value equals the preceding state;
    the record therefore preserves the token's identity via :attr:`offset`.
    """

    time: int
    """Simulation time at which the change token was received."""

    value: str
    """State character of the selected logical bit (case preserved)."""

    offset: int
    """Absolute byte offset of the first byte of the original change token."""

    @property
    def t(self) -> int:
        """Alias for :attr:`time`."""
        return self.time

    @property
    def state(self) -> str:
        """Alias for :attr:`value`."""
        return self.value

    @property
    def change_offset(self) -> int:
        """Alias for :attr:`offset` (the original change number)."""
        return self.offset

    @property
    def byte_offset(self) -> int:
        """Alias for :attr:`offset`."""
        return self.offset

    @property
    def change_number(self) -> int:
        """Alias for :attr:`offset`; the original change number."""
        return self.offset

    @property
    def change_no(self) -> int:
        """Alias for :attr:`offset`."""
        return self.offset

    @property
    def position(self) -> int:
        """Alias for :attr:`offset` (token start byte position)."""
        return self.offset

    @property
    def change_id(self) -> int:
        """Alias for :attr:`offset`; the original change number."""
        return self.offset


@dataclass(frozen=True)
class BitSample:
    """Resolved state of a logical bit at a window boundary.

    The state is produced by the original change token at :attr:`offset`;
    :attr:`time` and :attr:`id_code` record its provenance.
    """

    value: str
    """State character of the selected logical bit (case preserved)."""

    offset: int
    """Absolute byte offset of the token that produced this state."""

    time: int | None = None
    """Simulation time of the producing change, if known."""

    id_code: str | None = None
    """Identifier code of the producing change descriptor."""

    @property
    def state(self) -> str:
        """Alias for :attr:`value`."""
        return self.value

    @property
    def change_offset(self) -> int:
        """Alias for :attr:`offset`."""
        return self.offset

    @property
    def byte_offset(self) -> int:
        """Alias for :attr:`offset`."""
        return self.offset

    @property
    def change_number(self) -> int:
        """Alias for :attr:`offset`; the original change number."""
        return self.offset

    @property
    def position(self) -> int:
        """Alias for :attr:`offset` (token start byte position)."""
        return self.offset


# Compatibility aliases for callers that prefer domain vocabulary.
BitState = BitSample
BitChange = BitEvent


@dataclass(frozen=True)
class BitWindow:
    """Result of querying one logical bit over ``[t_start, t_end)``.

    :attr:`start` is the state effective immediately before ``t_start`` (the
    last change at an earlier time, or a checkpoint's saved state).
    :attr:`events` holds every actual change token received at times in the
    half-open range, in file order. :attr:`end` is the state after applying
    the last in-range change (equal to :attr:`start` when there were none).
    """

    ref: BitRef
    t_start: int
    t_end: int
    start: BitSample | None
    events: tuple[BitEvent, ...]
    end: BitSample | None

    @property
    def bit(self) -> BitRef:
        """The queried logical bit."""
        return self.ref

    @property
    def changes(self) -> tuple[BitEvent, ...]:
        """Alias for :attr:`events`."""
        return self.events

    @property
    def samples(self) -> tuple[BitEvent, ...]:
        """Alias for :attr:`events`."""
        return self.events

    @property
    def initial(self) -> BitSample | None:
        """Alias for :attr:`start`."""
        return self.start

    @property
    def start_state(self) -> BitSample | None:
        """Alias for :attr:`start`."""
        return self.start

    @property
    def end_state(self) -> BitSample | None:
        """Alias for :attr:`end`."""
        return self.end

    @property
    def final(self) -> BitSample | None:
        """Alias for :attr:`end`."""
        return self.end

    @property
    def start_value(self) -> str | None:
        """The starting bit value, or ``None`` when no state is known."""
        return self.start.value if self.start is not None else None

    @property
    def end_value(self) -> str | None:
        """The final bit value, or ``None`` when no state is known."""
        return self.end.value if self.end is not None else None

    def values(self) -> tuple[str, ...]:
        """Projected bit values of every in-range change, in order."""
        return tuple(event.value for event in self.events)

    def offsets(self) -> tuple[int, ...]:
        """Original change numbers (token start bytes) of every event."""
        return tuple(event.offset for event in self.events)

    def __iter__(self) -> Iterator[BitEvent]:
        return iter(self.events)

    def __len__(self) -> int:
        return len(self.events)

    def __getitem__(self, key: str) -> Any:
        if key in ("ref", "bit"):
            return self.ref
        if key in ("t_start", "start_time"):
            return self.t_start
        if key in ("t_end", "end_time"):
            return self.t_end
        if key in ("start", "initial", "start_state", "start_sample"):
            return self.start
        if key in ("events", "changes", "samples", "transitions"):
            return self.events
        if key in ("end", "final", "end_state", "end_sample"):
            return self.end
        raise KeyError(key)


WindowResult = BitWindow


@dataclass(frozen=True)
class ResolvedBit:
    """A :class:`BitRef` resolved to one declaration and vector position."""

    ref: BitRef
    decl: VarDecl
    char_pos: int
    """Zero-based position from the left (MSB side) of a full-width vector."""

    width: int
    """Declared vector width (``VarDecl.size``)."""


class Block(NamedTuple):
    """One indexed byte block of the VCD file."""

    # Shadows tuple.index for the block's ordinal; the positional field order
    # is (index, offset, length).
    index: int  # type: ignore[assignment]
    offset: int
    """Absolute file offset of the block's first byte."""

    length: int
    """Number of bytes in the block."""


class BlockIndex:
    """Ordered index of byte blocks covering a VCD file.

    The index records only block positions; block cuts are allowed to split
    tokens and control blocks.
    """

    def __init__(self, blocks: Sequence[Block | tuple[int, int]]) -> None:
        normalized: list[Block] = []
        for position, block in enumerate(blocks):
            if isinstance(block, Block):
                normalized.append(block)
            else:
                offset, length = block
                normalized.append(Block(position, int(offset), int(length)))
        self.blocks: tuple[Block, ...] = tuple(normalized)

    def containing(self, offset: int) -> Block:
        """Return the block containing *offset* (the block starting at or
        before it with the greatest offset)."""
        result = self.blocks[0]
        for block in self.blocks:
            if block.offset <= offset:
                result = block
            else:
                break
        return result

    def to_list(self) -> list[list[int]]:
        return [[block.index, block.offset, block.length] for block in self.blocks]

    @classmethod
    def from_list(cls, items: Sequence[Sequence[int]]) -> BlockIndex:
        return cls(
            [
                Block(int(index), int(offset), int(length))
                for index, offset, length in items
            ]
        )

    def to_dict(self) -> dict[str, Any]:
        return {"blocks": self.to_list()}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> BlockIndex:
        return cls.from_list(data["blocks"])

    def __len__(self) -> int:
        return len(self.blocks)

    def __iter__(self) -> Iterator[Block]:
        return iter(self.blocks)


@dataclass(frozen=True)
class LatestVector:
    """The most recent raw vector/state text received for one id code."""

    chars: str
    """Raw state characters exactly as written in the change token."""

    offset: int
    """Start byte of the originating change token."""

    time: int | None
    """Simulation time at which the token was received."""

    id_code: str


@dataclass
class Interpretation:
    """The interpreted VCD state carried by a checkpoint.

    It contains everything needed to continue a window query from the next
    token without re-reading the file header: the parsed declarations, the
    current simulation time, the active dump control block, and the latest
    raw value per identifier code.
    """

    declarations: list[VarDecl] = field(default_factory=list)
    time: int | None = None
    dump_block: str | None = None
    latest: dict[str, LatestVector] = field(default_factory=dict)

    def snapshot(self) -> Interpretation:
        return Interpretation(
            declarations=list(self.declarations),
            time=self.time,
            dump_block=self.dump_block,
            latest=dict(self.latest),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "time": self.time,
            "dump_block": self.dump_block,
            "declarations": [
                {
                    "type": decl.type_.value,
                    "size": decl.size,
                    "id_code": decl.id_code,
                    "reference": decl.reference,
                    "bit_index": decl.bit_index,
                }
                for decl in self.declarations
            ],
            "latest": {
                code: {
                    "chars": vector.chars,
                    "offset": vector.offset,
                    "time": vector.time,
                }
                for code, vector in self.latest.items()
            },
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Interpretation:
        declarations = [
            VarDecl(
                type_=_var_type_from_value(item["type"]),
                size=int(item["size"]),
                id_code=str(item["id_code"]),
                reference=str(item["reference"]),
                bit_index=_bit_index_from_json(item["bit_index"]),
            )
            for item in data.get("declarations", [])
        ]
        latest = {
            code: LatestVector(
                chars=str(item["chars"]),
                offset=int(item["offset"]),
                time=item.get("time"),
                id_code=code,
            )
            for code, item in data.get("latest", {}).items()
        }
        return cls(
            declarations=declarations,
            time=data.get("time"),
            dump_block=data.get("dump_block"),
            latest=latest,
        )


def _var_type_from_value(value: str) -> Any:
    from vcd.common import VarType

    return VarType(value)


def _bit_index_from_json(value: Any) -> None | int | tuple[int, int]:
    if value is None:
        return None
    if isinstance(value, list | tuple):
        if len(value) == 2:
            return int(value[0]), int(value[1])
        if len(value) == 1:
            return int(value[0])
    return int(value)


@dataclass(frozen=True)
class Checkpoint:
    """A resumable point in an archive scan.

    :attr:`next_offset` is the absolute byte start of the next original token
    to parse (a token boundary, even when that byte lies inside an indexed
    block). :attr:`state` is the interpretation built from all preceding
    tokens.
    """

    next_offset: int
    state: Interpretation
    block_size: int | None = None
    label: str | None = None

    @property
    def offset(self) -> int:
        """Alias for :attr:`next_offset`."""
        return self.next_offset

    @property
    def position(self) -> int:
        """Alias for :attr:`next_offset` (next token start byte)."""
        return self.next_offset

    @property
    def start_offset(self) -> int:
        """Alias for :attr:`next_offset`."""
        return self.next_offset

    def to_dict(self) -> dict[str, Any]:
        return {
            "next_offset": self.next_offset,
            "block_size": self.block_size,
            "label": self.label,
            "state": self.state.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Checkpoint:
        return cls(
            next_offset=int(data["next_offset"]),
            state=Interpretation.from_dict(data["state"]),
            block_size=data.get("block_size"),
            label=data.get("label"),
        )

    def save_json(self, path: str | os.PathLike[str]) -> None:
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(self.to_dict(), handle, indent=2, sort_keys=True)

    @classmethod
    def load_json(cls, path: str | os.PathLike[str]) -> Checkpoint:
        with open(path, encoding="utf-8") as handle:
            return cls.from_dict(json.load(handle))


class ScannedToken(NamedTuple):
    """A parsed token paired with its absolute file start offset and, for
    value changes, the raw state text of the descriptor."""

    offset: int
    token: Token
    raw: str | None


def parse_bit_ref(spec: BitRef | str | tuple[str, int | None] | VarDecl) -> BitRef:
    """Parse a logical-bit selector.

    Accepted forms:

    * a :class:`BitRef`;
    * a string such as ``"word[-1]"`` or ``"alias[2]"`` (the final bracketed
      section is interpreted exactly as in ``$var`` references, including
      negative indices);
    * a ``(name, index)`` tuple.
    """
    if isinstance(spec, BitRef):
        return spec
    if isinstance(spec, str):
        reference, bit_index = _split_bit_index(spec, 0)
        if isinstance(bit_index, tuple):
            raise ValueError(
                f"Bit selector {spec!r} names a range {bit_index}; "
                "select a single index, e.g. "
                f"{reference}[{bit_index[0]}] or {reference}[{bit_index[1]}]."
            )
        if isinstance(bit_index, int):
            return BitRef(reference, bit_index)
        return BitRef(spec, None)
    if isinstance(spec, tuple) and len(spec) == 2:
        name, index = spec
        if index is not None and not isinstance(index, int):
            index = int(index)
        return BitRef(str(name), index)
    if isinstance(spec, VarDecl):
        return BitRef(
            spec.reference,
            spec.bit_index if isinstance(spec.bit_index, int) else None,
        )
    raise TypeError(f"Unsupported logical-bit selector: {spec!r}")


def _position_for_index(decl: VarDecl, index: int | None) -> int | None:
    bit_index = decl.bit_index
    if bit_index is None:
        if index is None:
            return max(decl.size - 1, 0)
        return None
    if isinstance(bit_index, int):
        if index is None or index == bit_index:
            return 0 if decl.size <= 1 else decl.size - 1
        return None
    high, low = bit_index
    step = 1 if low >= high else -1
    for position in range(decl.size):
        if high + step * position == index:
            return position
    return None


def resolve_bit(declarations: Sequence[VarDecl], ref: BitRef) -> ResolvedBit:
    """Resolve *ref* against the ``$var`` declarations.

    Returns the declaration and the left-to-right character position of the
    selected logical bit within a full-width vector. Raises
    :class:`BitNotFound` when no declaration maps the name and index.
    """
    matches: list[ResolvedBit] = []
    for decl in declarations:
        if decl.reference != ref.name:
            continue
        position = _position_for_index(decl, ref.index)
        if position is not None:
            matches.append(
                ResolvedBit(ref=ref, decl=decl, char_pos=position, width=decl.size)
            )
    if not matches:
        available = sorted({decl.ref_str for decl in declarations})
        raise BitNotFound(
            f"No VCD variable resolves to logical bit {ref}. "
            f"Known references: {available!r}"
        )
    return matches[0]


def extract_bit(raw_chars: str, resolved: ResolvedBit, pad: str = "0") -> str:
    """Project one raw vector state string onto a resolved logical bit.

    The descriptor characters are ordered MSB-first (left to right) and are
    right-aligned to the declared width. When the descriptor is shorter than
    the width, the missing high positions are filled with *pad* (``'0'`` by
    default). Decoding is stateless: no previous-frame value is used.
    """
    width = resolved.width
    position = resolved.char_pos
    length = len(raw_chars)
    if length >= width:
        if position < length:
            return raw_chars[position]
        return pad
    missing_high = width - length
    token_position = position - missing_high
    if token_position >= 0:
        return raw_chars[token_position]
    return pad


def normalize_time_range(
    start: int | tuple[int, int] | range | slice | None,
    end: int | None = None,
    time_range: tuple[int, int] | range | slice | None = None,
) -> tuple[int, int]:
    """Normalize a half-open ``[start, end)`` time range to ``(t_start, t_end)``."""
    spec: Any = time_range if time_range is not None else start
    if end is not None and time_range is None and isinstance(start, int):
        return start, int(end)
    if isinstance(spec, range):
        return int(spec.start), int(spec.stop)
    if isinstance(spec, slice):
        if spec.start is None or spec.stop is None:
            raise ValueError("A time slice must have both start and stop")
        return int(spec.start), int(spec.stop)
    if isinstance(spec, tuple | list) and len(spec) == 2:
        return int(spec[0]), int(spec[1])
    raise ValueError(
        "A half-open time range [t_start, t_end) is required, e.g. "
        "query_window(source, bit, 9, 10) or query_window(source, bit, (9, 10))."
    )


def _read_source_bytes(source: Any) -> bytes:
    if isinstance(source, str | os.PathLike):
        with open(source, "rb") as handle:
            return handle.read()
    if isinstance(source, bytes | bytearray | memoryview):
        return bytes(source)
    read = getattr(source, "read", None)
    if callable(read):
        data = read()
        if isinstance(data, str):
            data = data.encode("utf-8")
        data = bytes(data)
        # Leave seekable sources as we found them so the caller can reuse
        # the stream; the archive keeps its own byte copy.
        seekable = getattr(source, "seekable", None)
        if callable(seekable) and seekable():
            seek = getattr(source, "seek", None)
            if callable(seek):
                seek(0)
        return data
    raise TypeError(
        "source must be a path, bytes, or a binary file-like object; "
        f"got {type(source).__name__}"
    )


def _build_blocks(
    size: int,
    block_size: int,
    block_cuts: Sequence[int] | None,
    blocks: Sequence[Block | tuple[int, int]] | None,
) -> BlockIndex:
    if blocks is not None:
        return BlockIndex(blocks)
    if block_cuts is not None:
        starts = sorted({0, *(int(cut) for cut in block_cuts if 0 <= int(cut) <= size)})
        built: list[Block] = []
        for index, offset in enumerate(starts):
            end = starts[index + 1] if index + 1 < len(starts) else size
            length = min(end, size) - offset
            if length > 0:
                built.append(Block(len(built), offset, length))
        return BlockIndex(built)
    if block_size <= 0:
        raise ValueError("block_size must be a positive integer")
    built = [
        Block(index, offset, min(block_size, size - offset))
        for index, offset in enumerate(range(0, size, block_size))
    ]
    return BlockIndex(built)


class _BlockStream(io.RawIOBase):
    """Binary ``readinto`` stream that serves the archive's blocks in order.

    Reading starts at absolute file offset *base* (a token boundary, often
    inside a block). The remainder of the containing block is served first,
    followed by whole subsequent blocks; each ``readinto`` returns at most one
    block's remaining bytes, so tokenizer refills coincide with block
    boundaries while tokens freely span them.
    """

    def __init__(self, data: bytes, blocks: BlockIndex, base: int) -> None:
        super().__init__()
        self._data = data
        self._blocks = blocks.blocks
        self._block_index = 0
        self._position_in_block = 0
        if base > 0 and self._blocks:
            containing = blocks.containing(base)
            self._block_index = containing.index
            self._position_in_block = base - containing.offset

    def readable(self) -> bool:
        return True

    def readinto(self, buf: Any) -> int:
        while self._block_index < len(self._blocks):
            block = self._blocks[self._block_index]
            remaining = block.length - self._position_in_block
            if remaining <= 0:
                self._block_index += 1
                self._position_in_block = 0
                continue
            start = block.offset + self._position_in_block
            count = min(len(buf), remaining)
            buf[:count] = self._data[start : start + count]
            self._position_in_block += count
            if self._position_in_block >= block.length:
                self._block_index += 1
                self._position_in_block = 0
            return count
        return 0


class _ByteScanner:
    """Drive :func:`vcd.reader._parse_token` while recording absolute offsets."""

    def __init__(self, state: _TokenizerState, data: bytes, base: int) -> None:
        self._state = state
        self._data = data
        self._base = base

    def next_token(self) -> ScannedToken | None:
        state = self._state
        try:
            state.advance()
        except StopIteration:
            return None
        state.skip_ws()
        offset = self._base + state.byte_offset
        token = _parse_token(state)
        raw = _raw_change_text(self._data, offset, token)
        return ScannedToken(offset=offset, token=token, raw=raw)


def _raw_change_text(data: bytes, offset: int, token: Token) -> str | None:
    """Extract the raw state-character text of a change token from *data*.

    Structured :class:`VectorChange` values collapse all-binary vectors to
    ``int`` and thereby lose leading zeros and length, so the raw descriptor
    is read directly at the recorded token start.
    """
    kind = token.kind
    if kind is TokenKind.CHANGE_VECTOR:
        end = offset + 1
        while end < len(data) and data[end] in _STATE_CHARS:
            end += 1
        return data[offset + 1 : end].decode("ascii")
    if kind is TokenKind.CHANGE_SCALAR and offset < len(data):
        return chr(data[offset])
    return None


def apply_token(state: Interpretation, scanned: ScannedToken) -> None:
    """Fold one scanned token into an :class:`Interpretation`."""
    token = scanned.token
    kind = token.kind
    if kind is TokenKind.VAR:
        if token.var not in state.declarations:
            state.declarations.append(token.var)
    elif kind is TokenKind.CHANGE_TIME:
        state.time = token.time_change
    elif kind is TokenKind.DUMPVARS:
        state.dump_block = "dumpvars"
    elif kind is TokenKind.DUMPALL:
        state.dump_block = "dumpall"
    elif kind is TokenKind.DUMPOFF:
        state.dump_block = "dumpoff"
    elif kind is TokenKind.DUMPON:
        state.dump_block = "dumpon"
    elif kind is TokenKind.END:
        state.dump_block = None
    elif kind is TokenKind.CHANGE_VECTOR:
        vector_change = token.vector_change
        vector_chars = scanned.raw
        if vector_chars is None:
            vector_value = vector_change.value
            vector_chars = (
                vector_value
                if isinstance(vector_value, str)
                else format(vector_value, "b")
            )
        state.latest[vector_change.id_code] = LatestVector(
            chars=vector_chars,
            offset=scanned.offset,
            time=state.time,
            id_code=vector_change.id_code,
        )
    elif kind is TokenKind.CHANGE_SCALAR:
        scalar_change = token.scalar_change
        scalar_chars = scanned.raw if scanned.raw is not None else scalar_change.value
        state.latest[scalar_change.id_code] = LatestVector(
            chars=scalar_chars,
            offset=scanned.offset,
            time=state.time,
            id_code=scalar_change.id_code,
        )


def build_bit_window(
    *,
    ref: BitRef,
    t_start: int,
    t_end: int,
    scanned: Iterator[ScannedToken],
    declarations: Sequence[VarDecl] = (),
    seed: Interpretation | None = None,
    pad: str = "0",
) -> BitWindow:
    """Project a scanned token stream onto one logical bit over a range.

    *seed* is an optional saved interpretation (checkpoint state) covering the
    tokens before the stream; its latest per-id vector seeds the window start
    state. The scan itself is still driven token by token so that every actual
    change and its byte offset are preserved.
    """
    decls: list[VarDecl] = list(declarations)
    if seed is not None:
        for decl in seed.declarations:
            if decl not in decls:
                decls.append(decl)

    current_time = seed.time if seed is not None and seed.time is not None else 0
    resolved: ResolvedBit | None = None
    start_sample: BitSample | None = None
    end_sample: BitSample | None = None

    if seed is not None and resolved is None:
        try:
            resolved = resolve_bit(decls, ref)
        except BitNotFound:
            resolved = None
        if resolved is not None:
            latest = seed.latest.get(resolved.decl.id_code)
            if latest is not None:
                value = extract_bit(latest.chars, resolved, pad)
                start_sample = BitSample(
                    value=value,
                    offset=latest.offset,
                    time=latest.time,
                    id_code=latest.id_code,
                )
                end_sample = start_sample

    events: list[BitEvent] = []

    for item in scanned:
        token = item.token
        kind = token.kind
        if kind is TokenKind.VAR:
            if token.var not in decls:
                decls.append(token.var)
            continue
        if kind is TokenKind.CHANGE_TIME:
            current_time = token.time_change
            if current_time >= t_end:
                break
            continue
        if kind is TokenKind.CHANGE_VECTOR:
            change_id = token.vector_change.id_code
            structured_value: int | str = token.vector_change.value
        elif kind is TokenKind.CHANGE_SCALAR:
            change_id = token.scalar_change.id_code
            structured_value = token.scalar_change.value
        else:
            continue

        if resolved is None:
            try:
                resolved = resolve_bit(decls, ref)
            except BitNotFound:
                continue
        if change_id != resolved.decl.id_code:
            continue

        raw_chars = item.raw
        if raw_chars is None:
            raw_chars = (
                structured_value
                if isinstance(structured_value, str)
                else format(structured_value, "b")
            )

        value = extract_bit(raw_chars, resolved, pad)
        sample = BitSample(
            value=value,
            offset=item.offset,
            time=current_time,
            id_code=change_id,
        )
        if current_time < t_start:
            start_sample = sample
            end_sample = sample
        elif current_time < t_end:
            events.append(BitEvent(time=current_time, value=value, offset=item.offset))
            end_sample = sample
        else:
            break

    if resolved is None:
        raise BitNotFound(
            f"No VCD variable resolves to logical bit {ref}; "
            f"parsed {len(decls)} declarations."
        )

    return BitWindow(
        ref=ref,
        t_start=t_start,
        t_end=t_end,
        start=start_sample,
        events=tuple(events),
        end=end_sample,
    )


class VcdArchive:
    """A byte-block-indexed VCD file with logical-bit window queries.

    Construct from a path, raw bytes, or a binary file-like object::

        archive = VcdArchive("dump.vcd", block_size=64)
        window = archive.query_window("word[-1]", 9, 10)

    The same archive supports a head-first read and a checkpoint-resumed read
    over later blocks; both produce identical :class:`BitWindow` results.
    """

    def __init__(
        self,
        source: str | os.PathLike[str] | bytes | bytearray | memoryview | Any,
        block_size: int = 4096,
        block_cuts: Sequence[int] | None = None,
        blocks: Sequence[Block | tuple[int, int]] | BlockIndex | None = None,
        pad: str = "0",
    ) -> None:
        self.data: bytes = _read_source_bytes(source)
        self.block_size = block_size
        self.pad = pad
        if isinstance(blocks, BlockIndex):
            self.block_index = blocks
        else:
            self.block_index = _build_blocks(
                len(self.data), block_size, block_cuts, blocks
            )
        self._declarations_cache: tuple[VarDecl, ...] | None = None

    @property
    def blocks(self) -> tuple[Block, ...]:
        """The indexed byte blocks."""
        return self.block_index.blocks

    def iter_scanned(self, start_offset: int = 0) -> Iterator[ScannedToken]:
        """Yield ``(offset, token, raw)`` records from *start_offset*.

        Offsets are absolute file byte positions. The tokenizer buffers one
        indexed block at a time (or the largest block), so tokens spanning
        block cuts are reassembled by the tokenizer's normal refill logic.
        """
        if start_offset < 0 or start_offset > len(self.data):
            raise ValueError(
                f"start_offset {start_offset} outside file of {len(self.data)} bytes"
            )
        buf_size = max((block.length for block in self.block_index), default=1) or 1
        stream = _BlockStream(self.data, self.block_index, start_offset)
        state = _TokenizerState(stream, bytearray(buf_size))
        scanner = _ByteScanner(state, self.data, base=start_offset)
        while True:
            item = scanner.next_token()
            if item is None:
                return
            yield item

    def declarations(self) -> tuple[VarDecl, ...]:
        """All ``$var`` declarations in the file, in file order."""
        if self._declarations_cache is None:
            declarations: list[VarDecl] = []
            for item in self.iter_scanned():
                if item.token.kind is TokenKind.VAR:
                    if item.token.var not in declarations:
                        declarations.append(item.token.var)
            self._declarations_cache = tuple(declarations)
        return self._declarations_cache

    def interpretation_at(self, time: int) -> Interpretation:
        """Build the interpreted state after all tokens at times ``<= time``.

        The returned state's cursor is not attached; use
        :meth:`checkpoint_at_time` for a resumable :class:`Checkpoint`.
        """
        state = Interpretation()
        for item in self.iter_scanned():
            token = item.token
            if token.kind is TokenKind.CHANGE_TIME and token.time_change > time:
                break
            apply_token(state, item)
        return state

    def checkpoint_at_time(self, time: int, label: str | None = None) -> Checkpoint:
        """Create a checkpoint positioned at the next token after time *time*.

        All tokens whose simulation time is at most *time* are folded into the
        saved interpretation. The checkpoint's :attr:`Checkpoint.next_offset`
        is the absolute start byte of the first token at a later time (the
        next original token), which may lie in the middle of an indexed block.
        """
        state = Interpretation()
        next_offset = len(self.data)
        for item in self.iter_scanned():
            token = item.token
            if token.kind is TokenKind.CHANGE_TIME and token.time_change > time:
                next_offset = item.offset
                break
            apply_token(state, item)
        return Checkpoint(
            next_offset=next_offset,
            state=state.snapshot(),
            block_size=self.block_size,
            label=label,
        )

    def query_window(
        self,
        bit: BitRef | str | tuple[str, int | None] | VarDecl,
        start: int | tuple[int, int] | range | slice | None = None,
        end: int | None = None,
        *,
        checkpoint: Checkpoint | None = None,
        pad: str | None = None,
    ) -> BitWindow:
        """Query one logical bit over the half-open range ``[start, end)``.

        The range may be passed as ``query_window(bit, 9, 10)`` or
        ``query_window(bit, (9, 10))``. When *checkpoint* is supplied, the
        scan resumes at ``checkpoint.next_offset`` using the checkpoint's
        saved interpretation instead of reading from the file head.
        """
        t_start, t_end = normalize_time_range(start, end)
        ref = parse_bit_ref(bit)
        padding = self.pad if pad is None else pad
        if checkpoint is not None:
            scanned = self.iter_scanned(start_offset=checkpoint.next_offset)
            return build_bit_window(
                ref=ref,
                t_start=t_start,
                t_end=t_end,
                scanned=scanned,
                declarations=list(checkpoint.state.declarations),
                seed=checkpoint.state,
                pad=padding,
            )
        return build_bit_window(
            ref=ref,
            t_start=t_start,
            t_end=t_end,
            scanned=self.iter_scanned(),
            pad=padding,
        )

    # Descriptive aliases for the primary entry point.
    query = query_window
    window = query_window
    bit_window = query_window

    def query_pair(
        self,
        bit: BitRef | str | tuple[str, int | None] | VarDecl,
        start: int | tuple[int, int] | range | slice | None = None,
        end: int | None = None,
        *,
        checkpoint: Checkpoint | None = None,
        checkpoint_time: int | None = None,
        pad: str | None = None,
    ) -> tuple[BitWindow, BitWindow, Checkpoint]:
        """Run the head-first and checkpoint-resumed reads and return both.

        Returns ``(head_window, resumed_window, checkpoint)``. If no
        checkpoint is given, one is built at ``checkpoint_time`` (defaulting
        to ``t_start - 1``), i.e. immediately before the queried window.
        The two windows are semantically identical for a correct archive.
        """
        t_start, t_end = normalize_time_range(start, end)
        head = self.query_window(bit, t_start, t_end, pad=pad)
        if checkpoint is None:
            cp_time = t_start - 1 if checkpoint_time is None else checkpoint_time
            checkpoint = self.checkpoint_at_time(cp_time)
        resumed = self.query_window(bit, t_start, t_end, checkpoint=checkpoint, pad=pad)
        return head, resumed, checkpoint

    def query_bits(
        self,
        bits: Sequence[BitRef | str | tuple[str, int | None] | VarDecl],
        start: int | tuple[int, int] | range | slice | None = None,
        end: int | None = None,
        *,
        checkpoint: Checkpoint | None = None,
        pad: str | None = None,
    ) -> dict[BitRef, BitWindow]:
        """Query several logical bits over one range, keyed by :class:`BitRef`.

        Each selector is projected independently; aliased names sharing an
        id code observe the same tokens and therefore the same change offsets.
        """
        t_start, t_end = normalize_time_range(start, end)
        results: dict[BitRef, BitWindow] = {}
        for bit in bits:
            ref = parse_bit_ref(bit)
            results[ref] = self.query_window(
                ref, t_start, t_end, checkpoint=checkpoint, pad=pad
            )
        return results

    # Additional descriptive aliases for the primary entry point.
    get_window = query_window
    read_window = query_window
    fetch_window = query_window
    query_bit = query_window


Archive = VcdArchive
VCDArchive = VcdArchive
VcdFile = VcdArchive
VCDFile = VcdArchive
VCDReader = VcdArchive
VcdReader = VcdArchive
Reader = VcdArchive
QueryResult = BitWindow
Window = BitWindow
WindowQuery = BitWindow
ParseState = Interpretation
ArchiveState = Interpretation


def open_archive(
    source: str | os.PathLike[str] | bytes | bytearray | memoryview | Any,
    block_size: int = 4096,
    block_cuts: Sequence[int] | None = None,
    blocks: Sequence[Block | tuple[int, int]] | BlockIndex | None = None,
    pad: str = "0",
) -> VcdArchive:
    """Open a :class:`VcdArchive` over a path, bytes, or binary stream."""
    return VcdArchive(
        source,
        block_size,
        block_cuts,
        blocks,
        pad,
    )


def query_window(
    source: str | os.PathLike[str] | bytes | bytearray | memoryview | Any,
    bit: BitRef | str | tuple[str, int | None] | VarDecl,
    start: int | tuple[int, int] | range | slice | None = None,
    end: int | None = None,
    block_size: int = 4096,
    *,
    time_range: tuple[int, int] | range | slice | None = None,
    block_cuts: Sequence[int] | None = None,
    blocks: Sequence[Block | tuple[int, int]] | BlockIndex | None = None,
    checkpoint: Checkpoint | None = None,
    pad: str = "0",
) -> BitWindow:
    """Convenience entry point: open *source* as an archive and query a bit.

    See :meth:`VcdArchive.query_window` for the full semantics. Pass a
    :class:`Checkpoint` to run the resumed (later-block) path.
    """
    t_start, t_end = normalize_time_range(start, end, time_range)
    archive = VcdArchive(
        source,
        block_size,
        block_cuts,
        blocks,
        pad,
    )
    return archive.query_window(bit, t_start, t_end, checkpoint=checkpoint, pad=pad)


read_window = query_window
query_bit_window = query_window
query_bit = query_window
get_window = query_window
read_bit_window = query_window
logical_window = query_window
query_logical_window = query_window
window_query = query_window


def query_windows(
    source: str | os.PathLike[str] | bytes | bytearray | memoryview | Any,
    bits: Sequence[BitRef | str | tuple[str, int | None] | VarDecl],
    start: int | tuple[int, int] | range | slice | None = None,
    end: int | None = None,
    block_size: int = 4096,
    *,
    time_range: tuple[int, int] | range | slice | None = None,
    block_cuts: Sequence[int] | None = None,
    blocks: Sequence[Block | tuple[int, int]] | BlockIndex | None = None,
    checkpoint: Checkpoint | None = None,
    pad: str = "0",
) -> dict[BitRef, BitWindow]:
    """Convenience wrapper around :meth:`VcdArchive.query_bits`."""
    t_start, t_end = normalize_time_range(start, end, time_range)
    archive = VcdArchive(
        source,
        block_size,
        block_cuts,
        blocks,
        pad,
    )
    return archive.query_bits(bits, t_start, t_end, checkpoint=checkpoint, pad=pad)

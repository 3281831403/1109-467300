"""
Incremental, short-range patching of an already-zfec-encoded object.

The original data cannot be read back in full: the cold store only serves
short, licensed byte ranges of the existing shares.  Given an audited change
order (offset, old bytes, new bytes; old and new always equal length), this
module computes, for every share, the zero-based replacement ranges and the
new bytes that make the shares identical to a full re-encode of the modified
data.

Mathematical basis (identical to zfec/fec.c):
  * field is GF(2**8), primitive polynomial 0x11d (Pp = "101110001");
  * share s of a segment is sum_j enc_matrix[s][j] * block_j;
  * shares 0..k-1 are systematic (identity rows), shares k..m-1 are parity
    rows derived from the Vandermonde matrix;
  * because coding is GF(2)-linear, a byte delta d = old ^ new in block j at
    in-block position p changes parity share s at position p by
    enc_matrix[s][j] * d.  Several deltas landing on the same (share,
    position) are combined with XOR, so only one rewritten byte results.

Only the affected in-block positions of parity shares are read from the cold
store; data-share reads happen solely to verify the audited "old" bytes and
are equally short-range.  Padding bytes (the zero tail recorded for the
object) are never part of any replacement.
"""

from __future__ import annotations

from dataclasses import dataclass
from itertools import combinations
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Tuple

# ---------------------------------------------------------------------------
# GF(2**8), ported verbatim in logic from zfec/fec.c (Pp = "101110001").
# ---------------------------------------------------------------------------

_PP = "101110001"


def _modnn(x: int) -> int:
    while x >= 255:
        x -= 255
        x = (x >> 8) + (x & 255)
    return x


def _build_gf_tables() -> Tuple[List[int], List[int], List[int]]:
    gf_exp = [0] * 510
    gf_log = [0] * 256

    mask = 1
    gf_exp[8] = 0
    for i in range(8):
        gf_exp[i] = mask
        gf_log[gf_exp[i]] = i
        if _PP[i] == "1":
            gf_exp[8] ^= mask
        mask <<= 1
    gf_log[gf_exp[8]] = 8

    mask = 1 << 7
    for i in range(9, 255):
        if gf_exp[i - 1] >= mask:
            gf_exp[i] = gf_exp[8] ^ ((gf_exp[i - 1] ^ mask) << 1)
        else:
            gf_exp[i] = gf_exp[i - 1] << 1
        gf_log[gf_exp[i]] = i
    gf_log[0] = 255

    for i in range(255):
        gf_exp[i + 255] = gf_exp[i]

    inverse = [0] * 256
    inverse[1] = 1
    for i in range(2, 256):
        inverse[i] = gf_exp[255 - gf_log[i]]
    return gf_exp, gf_log, inverse


GF_EXP, GF_LOG, GF_INVERSE = _build_gf_tables()


def gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return GF_EXP[GF_LOG[a] + GF_LOG[b]]


def _matmul(a: Sequence[Sequence[int]], b: Sequence[Sequence[int]],
            n: int, k: int, m: int) -> List[List[int]]:
    c = [[0] * m for _ in range(n)]
    for row in range(n):
        for col in range(m):
            acc = 0
            for i in range(k):
                acc ^= gf_mul(a[row][i], b[i][col])
            c[row][col] = acc
    return c


def _invert_vdm(src: List[List[int]], k: int) -> None:
    """Port of zfec _invert_vdm(); inverts a k*k Vandermonde matrix in place."""
    if k == 1:
        return
    c = [0] * k
    b = [0] * k
    p = [src[i][1] for i in range(k)]

    c[k - 1] = p[0]
    for i in range(1, k):
        p_i = p[i]
        for j in range(k - 1 - (i - 1), k - 1):
            c[j] ^= gf_mul(p_i, c[j + 1])
        c[k - 1] ^= p_i

    for row in range(k):
        xx = p[row]
        t = 1
        b[k - 1] = 1
        for i in range(k - 1, 0, -1):
            b[i - 1] = c[i] ^ gf_mul(xx, b[i])
            t = gf_mul(xx, t) ^ b[i - 1]
        inv_t = GF_INVERSE[t]
        for col in range(k):
            src[col][row] = gf_mul(inv_t, b[col])


def encoding_matrix(k: int, m: int) -> List[List[int]]:
    """
    Reproduce fec_new()'s systematic encoding matrix: m rows of k coefficients,
    rows 0..k-1 form the identity and rows k..m-1 are the parity coefficients.
    """
    tmp = [[0] * k for _ in range(m)]
    tmp[0][0] = 1
    for row in range(m - 1):
        for col in range(k):
            tmp[row + 1][col] = GF_EXP[_modnn(row * col)]

    top = [tmp[i][:] for i in range(k)]
    _invert_vdm(top, k)
    bottom = _matmul([tmp[i] for i in range(k, m)], top, m - k, k, k)

    matrix = [[1 if i == j else 0 for j in range(k)] for i in range(k)]
    matrix.extend(bottom)
    return matrix


def matrix_matches_zfec(k: int, m: int) -> bool:
    """Cross-check the pure-python matrix against the compiled zfec extension."""
    try:
        import zfec
    except ImportError:
        return True
    enc = zfec.Encoder(k, m)
    mine = encoding_matrix(k, m)
    for share in range(m):
        for j in range(k):
            blocks = [bytes([1 if i == j else 0]) for i in range(k)]
            if enc.encode(tuple(blocks))[share][0] != mine[share][j]:
                return False
    return True


# ---------------------------------------------------------------------------
# Layout of the object as recorded at original encode time.
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class SegmentLayout:
    """
    @param k: data blocks per segment (reconstruction threshold)
    @param m: total shares
    @param data_len: real (unpadded) object length in bytes; unchanged by edits
    @param block_size: bytes per block within one segment (4 for the worked
        example; 4096 for zfec.filefec; ceil(data_len/k) for a one-segment
        easyfec object)
    @param header_size: bytes of share-file header preceding the encoded
        payload (2-4 for filefec share files, 0 for raw blocks).  All ranges
        in a PatchPlan are zero-based relative to the encoded payload.
    """

    k: int
    m: int
    data_len: int
    block_size: int
    header_size: int = 0

    def __post_init__(self) -> None:
        if not (1 <= self.k <= self.m <= 256):
            raise ValueError("require 1 <= k <= m <= 256")
        if self.block_size <= 0:
            raise ValueError("block_size must be positive")
        if self.data_len < 0:
            raise ValueError("data_len must be non-negative")
        if self.header_size < 0:
            raise ValueError("header_size must be non-negative")

    @property
    def num_segments(self) -> int:
        if self.data_len == 0:
            return 1
        return (self.data_len + self.k * self.block_size - 1) // (
            self.k * self.block_size)

    @property
    def share_payload_len(self) -> int:
        return self.num_segments * self.block_size

    @property
    def pad_len(self) -> int:
        return self.share_payload_len * self.k - self.data_len

    def locate(self, offset: int) -> Tuple[int, int, int]:
        """Return (segment, block index, in-block position) for a data offset."""
        if offset < 0 or offset >= self.data_len:
            raise IndexError(
                "offset %d is outside the real data range [0,%d)"
                % (offset, self.data_len))
        stride = self.k * self.block_size
        segment, within = divmod(offset, stride)
        block, pos = divmod(within, self.block_size)
        return segment, block, pos

    def payload_offset(self, segment: int, pos_in_block: int) -> int:
        return segment * self.block_size + pos_in_block


# ---------------------------------------------------------------------------
# Change order and cold store.
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Edit:
    """An audited, same-length replacement at a zero-based data offset."""

    offset: int
    old: bytes
    new: bytes

    def __post_init__(self) -> None:
        if len(self.old) != len(self.new):
            raise ValueError(
                "edit at %d changes length (%d -> %d); object length is fixed"
                % (self.offset, len(self.old), len(self.new)))
        if len(self.old) == 0:
            raise ValueError("edit at %d is empty" % self.offset)


class ColdStore:
    """Interface to the cold library: only short range reads are permitted."""

    def read(self, share: int, start: int, end: int) -> bytes:
        raise NotImplementedError


class InMemoryColdStore(ColdStore):
    """
    Test/stand-in store backed by full share bytes.  Every range read is
    recorded so tests can prove no whole-share or whole-object read occurs.
    """

    def __init__(self, shares: Dict[int, bytes]):
        self._shares = {s: bytes(v) for s, v in shares.items()}
        self.reads: List[Tuple[int, int, int]] = []

    def read(self, share: int, start: int, end: int) -> bytes:
        if not (0 <= start < end <= len(self._shares[share])):
            raise IndexError(
                "illegal read of share %d range [%d,%d), len=%d"
                % (share, start, end, len(self._shares[share])))
        self.reads.append((share, start, end))
        return self._shares[share][start:end]

    def reset_log(self) -> None:
        self.reads = []


@dataclass(frozen=True)
class Replacement:
    share: int
    start: int
    end: int
    data: bytes

    def as_receipt(self, header_size: int = 0) -> Dict[str, object]:
        """JSON-serializable entry; add header_size for share-file offsets."""
        return {
            "share": self.share,
            "start": self.start + header_size,
            "end": self.end + header_size,
            "length": self.end - self.start,
            "hex": self.data.hex(),
        }


@dataclass(frozen=True)
class PatchPlan:
    layout: SegmentLayout
    replacements: Dict[int, Tuple[Replacement, ...]]
    cold_reads: Tuple[Tuple[int, int, int], ...]
    noop_edit_bytes: int

    def shares_with_writes(self) -> Tuple[int, ...]:
        return tuple(s for s, reps in self.replacements.items() if reps)

    def apply(self, shares: Dict[int, bytes]) -> Dict[int, bytearray]:
        return apply_patch(self, shares)

    def to_receipt(self) -> Dict[str, object]:
        """
        The hand-off document: per-share zero-based [start, end) ranges with
        new bytes (hex), plus the cold-store read plan and layout record.
        Payload coordinates by default; when the layout records a header_size
        the ranges are absolute offsets inside the share files.
        """
        header = self.layout.header_size
        return {
            "layout": {
                "k": self.layout.k,
                "m": self.layout.m,
                "data_len": self.layout.data_len,
                "block_size": self.layout.block_size,
                "num_segments": self.layout.num_segments,
                "pad_len": self.layout.pad_len,
                "header_size": header,
            },
            "cold_reads": [
                {"share": s,
                 "start": start + header,
                 "end": end + header}
                for s, start, end in self.cold_reads
            ],
            "noop_edit_bytes": self.noop_edit_bytes,
            "replacements": [
                rep.as_receipt(header)
                for share in range(self.layout.m)
                for rep in self.replacements[share]
            ],
            "untouched_shares": [
                share for share in range(self.layout.m)
                if not self.replacements[share]
            ],
        }


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _coalesce(parts: Iterable[Tuple[int, int, bytes]]) -> List[Replacement]:
    """parts: (start, end, data); merge adjacent/overlapping ranges."""
    ordered = sorted(parts, key=lambda t: t[0])
    merged: List[Replacement] = []
    for start, end, data in ordered:
        if merged and start <= merged[-1].end:
            prev = merged[-1]
            overlap = prev.end - start
            merged[-1] = Replacement(
                prev.share, prev.start, end,
                prev.data + data[overlap:])
        else:
            merged.append(Replacement(-1, start, end, data))
    return merged


def _net_deltas(layout: SegmentLayout,
                edits: Sequence[Edit]) -> Dict[Tuple[int, int, int],
                                              Tuple[int, int]]:
    """
    Fold the change order in order into (segment, block, pos) -> (old, new).
    Later edits override earlier ones at the same byte; bytes whose final
    value equals the audited original carry no delta.
    """
    current: Dict[Tuple[int, int, int], int] = {}
    original: Dict[Tuple[int, int, int], int] = {}
    noop_bytes = 0
    for edit in edits:
        for i in range(len(edit.old)):
            offset = edit.offset + i
            segment, block, pos = layout.locate(offset)
            key = (segment, block, pos)
            old_byte = edit.old[i]
            new_byte = edit.new[i]
            if key in current:
                if current[key] != old_byte:
                    raise ValueError(
                        "edit chain mismatch at offset %d: expected %02x, "
                        "change order says old %02x"
                        % (offset, current[key], old_byte))
            else:
                original[key] = old_byte
            current[key] = new_byte

    deltas: Dict[Tuple[int, int, int], Tuple[int, int]] = {}
    for key, orig in original.items():
        final = current[key]
        if final != orig:
            deltas[key] = (orig, final)
        else:
            noop_bytes += 1
    return deltas, noop_bytes


def prefetch_ranges(layout: SegmentLayout, edits: Sequence[Edit],
                    parity_shares: Optional[Sequence[int]] = None
                    ) -> Dict[int, Tuple[Tuple[int, int], ...]]:
    """
    Localize every short range the builder will pull from the cold store,
    before pulling anything: data-share ranges cover edited bytes (for old
    value verification); parity ranges cover the in-block positions hit by at
    least one real delta, per affected segment.
    """
    deltas, _ = _net_deltas(layout, edits)
    if parity_shares is None:
        parity_shares = range(layout.k, layout.m)

    wanted: Dict[int, List[Tuple[int, int]]] = {s: [] for s in range(layout.m)}

    data_positions: Dict[int, Dict[int, List[int]]] = {}
    parity_positions: Dict[int, Dict[int, set]] = {}
    for (segment, block, pos) in deltas:
        data_positions.setdefault(block, {}).setdefault(segment, []).append(pos)
        for share in parity_shares:
            parity_positions.setdefault(share, {}).setdefault(
                segment, set()).add(pos)

    for block, by_seg in data_positions.items():
        for segment, positions in by_seg.items():
            base = segment * layout.block_size
            for start, end in _positions_to_ranges(sorted(positions)):
                wanted[block].append((base + start, base + end))

    for share, by_seg in parity_positions.items():
        for segment, positions in by_seg.items():
            base = segment * layout.block_size
            for start, end in _positions_to_ranges(sorted(positions)):
                wanted[share].append((base + start, base + end))

    return {s: tuple(sorted(v)) for s, v in wanted.items()}


def _positions_to_ranges(positions: Sequence[int]) -> List[Tuple[int, int]]:
    if not positions:
        return []
    ranges = []
    start = prev = positions[0]
    for pos in positions[1:]:
        if pos == prev + 1:
            prev = pos
        else:
            ranges.append((start, prev + 1))
            start = prev = pos
    ranges.append((start, prev + 1))
    return ranges


# ---------------------------------------------------------------------------
# Patch construction and application
# ---------------------------------------------------------------------------

def build_patch(layout: SegmentLayout, edits: Sequence[Edit],
                store: ColdStore, *, verify_original: bool = True,
                parity_shares: Optional[Sequence[int]] = None) -> PatchPlan:
    """
    Build the per-share replacement receipt.

    @param verify_original: pull the short data-share ranges covering edited
        bytes and assert they match the audited old bytes
    @param parity_shares: restrict parity updates to this subset (default all
        m-k parity shares)
    """
    matrix = encoding_matrix(layout.k, layout.m)
    if parity_shares is None:
        parity_shares = range(layout.k, layout.m)
    parity_shares = tuple(parity_shares)
    bad = [s for s in parity_shares if not (layout.k <= s < layout.m)]
    if bad:
        raise ValueError("not parity share numbers: %r" % bad)

    deltas, noop_bytes = _net_deltas(layout, edits)

    # Reject any attempt to touch the recorded zero padding.  locate() already
    # bounds offsets to data_len; this makes the guarantee explicit.
    payload_len = layout.share_payload_len * layout.k
    for edit in edits:
        if edit.offset + len(edit.old) > layout.data_len:
            raise ValueError(
                "edit at %d reaches padding; tail zeroes must stay zero"
                % edit.offset)
    assert layout.data_len <= payload_len

    raw: Dict[int, List[Tuple[int, int, bytes]]] = {
        s: [] for s in range(layout.m)}

    # --- data (systematic) shares: replacements come straight from the order
    data_parts: Dict[int, Dict[Tuple[int, int], int]] = {}
    for (segment, block, pos), (old_byte, new_byte) in deltas.items():
        data_parts.setdefault(block, {})[(segment, pos)] = new_byte
    for block, cells in data_parts.items():
        for (segment, pos), new_byte in cells.items():
            off = layout.payload_offset(segment, pos)
            raw[block].append((off, off + 1, bytes([new_byte])))

    reads_before = len(store.reads) if isinstance(store, InMemoryColdStore) else 0

    if verify_original:
        for block, cells in data_parts.items():
            segments = sorted({seg for (seg, _) in cells})
            for segment in segments:
                base = segment * layout.block_size
                seg_positions = sorted(
                    pos for (seg, pos) in cells if seg == segment)
                for start, end in _positions_to_ranges(seg_positions):
                    got = store.read(block, base + start, base + end)
                    expected = bytes(
                        deltas[(segment, block, pos)][0]
                        for pos in range(start, end))
                    if got != expected:
                        raise ValueError(
                            "audited old bytes do not match share %d "
                            "range [%d,%d): got %s expected %s"
                            % (block, base + start, base + end,
                               got.hex(), expected.hex()))

    # --- parity shares: new = old XOR sum_j matrix[s][j] * delta_j, combined
    # per (segment, in-block position) so multiple edits share one rewrite.
    parity_cells: Dict[int, Dict[Tuple[int, int], int]] = {}
    for (segment, block, pos), (old_byte, new_byte) in deltas.items():
        delta = old_byte ^ new_byte
        for share in parity_shares:
            acc = parity_cells.setdefault(share, {})
            key = (segment, pos)
            acc[key] = acc.get(key, 0) ^ gf_mul(matrix[share][block], delta)

    for share, cells in parity_cells.items():
        by_segment: Dict[int, List[int]] = {}
        for (segment, pos) in cells:
            by_segment.setdefault(segment, []).append(pos)
        for segment, positions in by_segment.items():
            base = segment * layout.block_size
            for start, end in _positions_to_ranges(sorted(positions)):
                old_bytes = store.read(share, base + start, base + end)
                new_bytes = bytearray(old_bytes)
                for pos in range(start, end):
                    flip = cells.get((segment, pos), 0)
                    new_bytes[pos - start] ^= flip
                raw[share].append(
                    (base + start, base + end, bytes(new_bytes)))

    replacements: Dict[int, Tuple[Replacement, ...]] = {}
    for share in range(layout.m):
        merged = _coalesce(raw[share])
        replacements[share] = tuple(
            Replacement(share, r.start, r.end, r.data) for r in merged)

    cold_reads = tuple(store.reads[reads_before:]) \
        if isinstance(store, InMemoryColdStore) else tuple()
    return PatchPlan(layout, replacements, cold_reads, noop_bytes)


def apply_patch(plan: PatchPlan,
                shares: Dict[int, bytes]) -> Dict[int, bytearray]:
    """Return patched copies of the shares; untouched bytes are preserved."""
    out = {s: bytearray(v) for s, v in shares.items()}
    for share, reps in plan.replacements.items():
        for rep in reps:
            if rep.end - rep.start != len(rep.data):
                raise ValueError("replacement length mismatch on share %d"
                                 % share)
            if rep.end > len(out[share]):
                raise IndexError("replacement exceeds share %d length" % share)
            out[share][rep.start:rep.end] = rep.data
    return out


# ---------------------------------------------------------------------------
# Verification against a real zfec build, when the extension is available.
# ---------------------------------------------------------------------------

def reencode(layout: SegmentLayout, data: bytes) -> List[bytes]:
    """Full reference encoding of the whole object, segment by segment."""
    import zfec

    if len(data) != layout.data_len:
        raise ValueError("data length does not match layout")
    enc = zfec.Encoder(layout.k, layout.m)
    b = layout.block_size
    shares = [bytearray() for _ in range(layout.m)]
    for segment in range(layout.num_segments):
        chunk = data[segment * layout.k * b:
                     (segment + 1) * layout.k * b]
        blocks = [
            chunk[i * b:(i + 1) * b].ljust(b, b"\x00")
            for i in range(layout.k)]
        encoded = enc.encode(tuple(blocks))
        for share in range(layout.m):
            shares[share].extend(encoded[share])
    return [bytes(s) for s in shares]


def verify_all_k_subsets(layout: SegmentLayout,
                         shares: Dict[int, bytes],
                         expected_data: bytes) -> None:
    """
    Decode with every allowed set of k share numbers, exactly as a cold-store
    recovery would, and assert each one reproduces the full modified object.
    """
    import zfec

    dec = zfec.Decoder(layout.k, layout.m)
    b = layout.block_size
    for subset in combinations(sorted(shares), layout.k):
        rebuilt = bytearray()
        for segment in range(layout.num_segments):
            blocks = [
                shares[s][segment * b:(segment + 1) * b] for s in subset]
            decoded = dec.decode(tuple(blocks), tuple(subset))
            rebuilt.extend(b"".join(decoded))
        got = bytes(rebuilt[:layout.data_len])
        if got != expected_data:
            raise AssertionError(
                "subset %s decodes wrong data" % (subset,))

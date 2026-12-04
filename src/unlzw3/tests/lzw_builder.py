"""Deterministic builders for the header-audit scenario volumes.

These emit legal Unix-compress-style LZW streams whose bit geometry matches
what :mod:`unlzw3.unlzw` reads: dense LSB-first codes inside each width
segment, with the decoder's byte-grid alignment skip at width growth and
block clear boundaries.  The scenarios are specified by the task:

* :func:`trap11_stream` -- non-block stream whose front is all literal codes
  that genuinely drive the width to 11; the final 11-bit group is ``65, 66``
  (``AB`` under the original 11-bit header).  Re-heading to 10 makes the
  second byte of that group decode as 132.
* :func:`clear_grow_stream` -- block-mode volume that uses a clear code early
  and only grows code width in the late segment (up to 12); an early prefix
  passing does not make the whole volume shippable under smaller headers.
"""

from __future__ import annotations


def effective_max(declared_width: int) -> int:
    return 10 if declared_width == 9 else declared_width


class ZBuilder:
    def __init__(self, declared_width: int, block: bool = False):
        if not 9 <= declared_width <= 16:
            raise ValueError(declared_width)
        self.declared_width = declared_width
        self.max_bits = effective_max(declared_width)
        self.block = block
        self.buf = bytearray(b"\x1f\x9d")
        self.buf.append((0x80 if block else 0) | (declared_width & 0x1F))
        self.pos = 3
        self.mark = 3
        self.bits = 9
        self.segment_codes: list[int] = []

    @staticmethod
    def _pack_segment(codes: list[int], bits: int) -> bytes:
        packed = bytearray()
        accumulator = 0
        buffered_bits = 0
        code_mask = (1 << bits) - 1
        for code in codes:
            if not 0 <= code <= code_mask:
                raise ValueError(f"code {code} does not fit in {bits} bits")
            accumulator |= (code & code_mask) << buffered_bits
            buffered_bits += bits
            while buffered_bits >= 8:
                packed.append(accumulator & 0xFF)
                accumulator >>= 8
                buffered_bits -= 8
        if buffered_bits:
            packed.append(accumulator & 0xFF)
        return bytes(packed)

    def _end_segment(self, codes: list[int], bits: int) -> None:
        packed = self._pack_segment(codes, bits)
        self.buf.extend(packed)
        self.pos += len(packed)
        remainder = (self.pos - self.mark) % bits
        if remainder:
            skip = bits - remainder
            self.buf.extend(b"\x00" * skip)
            self.pos += skip
        self.mark = self.pos

    def add_segment(self, codes: list[int], bits: int) -> "ZBuilder":
        self._end_segment(self.segment_codes, self.bits)
        self.bits = bits
        self.segment_codes = list(codes)
        return self

    def add_clear(self, clear_code: int = 256) -> "ZBuilder":
        if not self.block:
            raise ValueError("clear codes require block mode")
        self.segment_codes.append(clear_code)
        self._end_segment(self.segment_codes, self.bits)
        self.bits = 9
        self.segment_codes = []
        return self

    def finish(self) -> bytes:
        if self.segment_codes:
            packed = self._pack_segment(self.segment_codes, self.bits)
            self.buf.extend(packed)
            self.pos += len(packed)
        return bytes(self.buf)


TRAP_FRONT_LITERALS = 769
TRAP_EXPECTED = b"X" * TRAP_FRONT_LITERALS + b"AB"
TRAP_FIRST_DIVERGENCE_OFFSET = 770
TRAP_CANDIDATE_BYTE_AT_10 = 132
TRAP_REF_POSITION = (771, 66, 11, 7507, 7518, 943, 940, 2)
TRAP_CAND_POSITION_10 = (771, 132, 10, 7506, 7516, 943, 300, 4)

CLEAR_SEGMENT1_COUNT = 120
CLEAR_FILLER_COUNT = 256 + 512 + 1024
CLEAR_EXPECTED = b"A" * CLEAR_SEGMENT1_COUNT + b"Z" * CLEAR_FILLER_COUNT + b"CD"
CLEAR_LATE_DIVERGENCE_OFFSET = len(CLEAR_EXPECTED) - 1
CLEAR_W11_REF_POSITION = (1915, 68, 12, 19852, 19864, 2486, 2483, 0)
CLEAR_W11_CAND_POSITION = (1915, 136, 11, 19851, 19862, 2486, 1075, 2)
# First mismatch for the width-9/10 candidates sits at post-clear code D770,
# i.e. output offset 120 segment-1 bytes + 769 matching post-clear bytes.
CLEAR_EARLY_DIVERGENCE_OFFSET = 120 + 769


def trap11_stream() -> bytes:
    builder = ZBuilder(11, block=False)
    builder.add_segment([0x58] * 257, 9)
    builder.add_segment([0x58] * 512, 10)
    builder.add_segment([65, 66], 11)
    return builder.finish()


def clear_grow_stream() -> bytes:
    builder = ZBuilder(16, block=True)
    builder.add_segment([0x41] * CLEAR_SEGMENT1_COUNT, 9)
    builder.add_clear()
    builder.add_segment([0x5A] * 256, 9)
    builder.add_segment([0x5A] * 512, 10)
    builder.add_segment([0x5A] * 1024, 11)
    builder.add_segment([67, 68], 12)
    return builder.finish()

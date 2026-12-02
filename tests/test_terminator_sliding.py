import unittest
from io import BytesIO

from kaitaistruct import (
    EndOfStreamError,
    KaitaiStream,
    NoTerminatorFoundError,
)

A = 0x41
B = 0x42
C = 0x43
TERM = bytes([A, B, A, B, C])
# The prefix at offset 0 looks like the terminator, but the first complete
# match of TERM starts at offset 2:
#   idx:  0  1  2  3  4  5  6
#        41 42 41 42 41 42 43
SEQ7 = bytes([A, B, A, B, A, B, C])


class ChunkedIO(BytesIO):
    """BytesIO whose read() hands back irregular short blocks.

    Simulates a subpage split into uneven short blocks, so a terminator match
    has to be reassembled across block edges.
    """

    CHUNK_SIZES = (3, 1, 4, 1, 5, 2)

    def __init__(self, data):
        super().__init__(data)
        self._call = 0

    def read(self, size=-1, /):
        if size is None or size < 0:
            return super().read(size)
        chunk = self.CHUNK_SIZES[self._call % len(self.CHUNK_SIZES)]
        self._call += 1
        return super().read(min(size, chunk))


class SlidingTerminatorTest(unittest.TestCase):
    def test_earliest_unaligned_match_include_keep(self):
        io = KaitaiStream(BytesIO(SEQ7))
        result = io.read_bytes_term_multi(
            TERM,
            include_term=True,
            consume_term=False,
            eos_error=False,
            sliding=True,
        )

        self.assertEqual(result, SEQ7)
        # consume_term=False leaves the cursor on the terminator's first byte.
        self.assertEqual(io.pos(), 2)

        info = io.last_terminator_result
        self.assertTrue(info.found)
        self.assertEqual(info.term, TERM)
        self.assertEqual(info.match_pos, 2)
        self.assertEqual(info.match_end_pos, 7)
        self.assertEqual(info.start_pos, 0)
        self.assertEqual(info.scanned_end_pos, 7)

        # The next ordinary read resumes at the first byte of the terminator.
        self.assertEqual(io.read_bytes_full(), SEQ7[2:])

    def test_consume_term_skips_past_terminator(self):
        io = KaitaiStream(BytesIO(SEQ7))
        result = io.read_bytes_term_multi(
            TERM,
            include_term=True,
            consume_term=True,
            eos_error=False,
            sliding=True,
        )

        self.assertEqual(result, SEQ7)
        self.assertEqual(io.pos(), 7)
        self.assertEqual(io.read_bytes_full(), b"")

    def test_exclude_term_strips_match(self):
        io = KaitaiStream(BytesIO(b"\x01\x02" + SEQ7))
        result = io.read_bytes_term_multi(
            TERM,
            include_term=False,
            consume_term=True,
            eos_error=False,
            sliding=True,
        )

        self.assertEqual(result, b"\x01\x02" + SEQ7[:2])
        self.assertEqual(io.pos(), 9)

    def test_match_spans_irregular_block_edges_in_subpage(self):
        parent = KaitaiStream(ChunkedIO(SEQ7 + b"\x77" * 4))
        sub = parent.substream(7)

        result = sub.read_bytes_term_multi(
            TERM,
            include_term=True,
            consume_term=False,
            eos_error=False,
            sliding=True,
        )

        self.assertEqual(result, SEQ7)
        # Positions are reported relative to the subpage, which starts at 0.
        self.assertEqual(sub.pos(), 2)
        info = sub.last_terminator_result
        self.assertTrue(info.found)
        self.assertEqual(info.match_pos, 2)
        self.assertEqual(info.match_end_pos, 7)
        self.assertEqual(info.start_pos, 0)

    def test_terminator_ending_outside_subpage_is_unterminated(self):
        # The parent volume still contains the final 0x43 byte, but the
        # bounded subpage ends right before it.
        parent = KaitaiStream(BytesIO(SEQ7 + b"\xee"))
        sub = parent.substream(6)

        result = sub.read_bytes_term_multi(
            TERM,
            include_term=True,
            consume_term=True,
            eos_error=False,
            sliding=True,
        )

        self.assertEqual(result, SEQ7[:6])
        self.assertEqual(sub.pos(), 6)
        info = sub.last_terminator_result
        self.assertFalse(info.found)
        self.assertIsNone(info.match_pos)
        self.assertIsNone(info.match_end_pos)
        self.assertEqual(info.scanned_end_pos, 6)

        # The read must not cross the subpage boundary.
        with self.assertRaises(EndOfStreamError):
            sub.read_bytes(1)

        # The same bytes read from the parent (no bounded subpage) do match,
        # proving the missing byte exists just beyond the subpage.
        full = KaitaiStream(BytesIO(SEQ7 + b"\xee"))
        full.read_bytes_term_multi(
            TERM,
            include_term=True,
            consume_term=True,
            eos_error=False,
            sliding=True,
        )
        self.assertTrue(full.last_terminator_result.found)
        self.assertEqual(full.last_terminator_result.match_pos, 2)

    def test_eos_error_retained_in_sliding_mode(self):
        sub = KaitaiStream(BytesIO(SEQ7[:6])).substream(6)
        with self.assertRaises(NoTerminatorFoundError) as ctx:
            sub.read_bytes_term_multi(
                TERM,
                include_term=False,
                consume_term=True,
                eos_error=True,
                sliding=True,
            )

        self.assertEqual(ctx.exception.term, TERM)
        info = sub.last_terminator_result
        self.assertFalse(info.found)
        self.assertEqual(info.scanned_end_pos, 6)

    def test_two_fields_with_common_prefix_stay_inside_page(self):
        page = b"DD" + TERM + b"EE"
        sub = KaitaiStream(BytesIO(page)).substream(len(page))

        field1 = sub.read_bytes_term_multi(
            TERM,
            include_term=False,
            consume_term=False,
            eos_error=False,
            sliding=True,
        )
        self.assertEqual(field1, b"DD")
        self.assertEqual(sub.pos(), 2)

        field2 = sub.read_bytes_term_multi(
            TERM,
            include_term=True,
            consume_term=True,
            eos_error=False,
            sliding=True,
        )
        self.assertEqual(field2, TERM)
        self.assertEqual(sub.pos(), 7)

        self.assertEqual(sub.read_bytes(2), b"EE")
        with self.assertRaises(EndOfStreamError):
            sub.read_bytes(1)


class FixedStrideTerminatorTest(unittest.TestCase):
    def test_default_path_keeps_fixed_stride_semantics(self):
        io = KaitaiStream(BytesIO(b"\x00" + TERM))
        # The terminator starts at offset 1, which is not a multiple of 5, so
        # the fixed-stride read does not recognize it.
        result = io.read_bytes_term_multi(
            TERM, include_term=True, consume_term=True, eos_error=False
        )

        self.assertEqual(result, b"\x00" + TERM)
        # Fixed-stride reads never populate the sliding result.
        self.assertIsNone(io.last_terminator_result)

    def test_aligned_match_still_found_by_default_path(self):
        io = KaitaiStream(BytesIO(TERM + TERM))
        result = io.read_bytes_term_multi(
            TERM, include_term=True, consume_term=True, eos_error=False
        )

        self.assertEqual(result, TERM)
        self.assertEqual(io.pos(), 5)

    def test_default_path_eos_error_retained(self):
        io = KaitaiStream(BytesIO(b"\x00" + TERM))
        with self.assertRaises(NoTerminatorFoundError):
            io.read_bytes_term_multi(
                TERM, include_term=True, consume_term=True, eos_error=True
            )

    def test_sliding_finds_same_unaligned_terminator(self):
        io = KaitaiStream(BytesIO(b"\x00" + TERM))
        result = io.read_bytes_term_multi(
            TERM,
            include_term=False,
            consume_term=True,
            eos_error=False,
            sliding=True,
        )

        self.assertEqual(result, b"\x00")
        self.assertEqual(io.pos(), 6)
        self.assertEqual(io.last_terminator_result.match_pos, 1)


if __name__ == "__main__":
    unittest.main()

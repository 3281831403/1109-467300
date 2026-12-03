import unittest

from bitprovenance import (
    FieldProvenance,
    ProvenanceRecorder,
    RootView,
    RotateLeftView,
    TracingKaitaiStream,
    UnknownTransformError,
    UnknownView,
    WindowView,
    XorView,
    flip_bit,
)

# Published 3-byte format key table, cycled from the start of each page.
KEY3 = bytes([0xA5, 0x3C, 0x7E])
KEY_OUTER = bytes([0x11, 0x22, 0x33])
KEY_INNER = bytes([0x77])


def make_root():
    data = bytearray((i * 7 + 3) & 0xFF for i in range(32))
    data[11] = 0x05
    data[22] = 0xE4
    return bytes(data)


ROOT = make_root()


def parse_gen_tables(data):
    """Read the same calibration value via both generations' tables."""
    root = RootView(data)
    recorder = ProvenanceRecorder()

    # Path A: gen-1 table, an independent small page opened at original
    # byte 11, XOR table cycled from the small page's own start.
    gen1 = XorView(root, 11, 4, KEY3, 0, name="gen1-page")
    # Path B: gen-2 nested table: outer window at original byte 20 decoded
    # with KEY_OUTER, inner window cut from the decoded outer window at
    # offset 2, then its own XOR with KEY_INNER (cycle reset).
    outer = XorView(root, 20, 8, KEY_OUTER, 0, name="gen2-outer")
    inner = XorView(outer, 2, 4, KEY_INNER, 0, name="gen2-inner")
    plain = WindowView(root, 5, 1, name="plain")

    stream_a = TracingKaitaiStream(gen1, recorder)
    stream_b = TracingKaitaiStream(inner, recorder)
    stream_p = TracingKaitaiStream(plain, recorder)

    with recorder.field("calib_gen1") as prov:
        prov.value = stream_a.read_u1()
    with recorder.field("calib_gen2") as prov:
        prov.value = stream_b.read_u1()
    with recorder.field("serial") as prov:
        prov.value = stream_p.read_u1()
    return recorder


class TestXorPhase(unittest.TestCase):
    def test_independent_page_vs_subwindow_use_different_key_positions(self):
        root = RootView(ROOT)
        recorder = ProvenanceRecorder()

        # Page starts at original byte 10, table cycles from page start.
        page = XorView(root, 10, 16, KEY3, 0, name="page")
        # Subwindow cut from the already-decoded page at page offset 1.
        sub = WindowView(page, 1, 4, name="subwindow", cut="post-transform")
        # Independent small page opened at the same original byte 11,
        # decoded on its own with the same rules (cycle reset).
        indep = XorView(root, 11, 4, KEY3, 0, name="independent")

        stream_sub = TracingKaitaiStream(sub, recorder)
        stream_indep = TracingKaitaiStream(indep, recorder)

        with recorder.field("via_page") as prov_sub:
            prov_sub.value = stream_sub.read_u1()
        with recorder.field("independent") as prov_indep:
            prov_indep.value = stream_indep.read_u1()

        # Same original byte (11), but different table positions apply.
        self.assertEqual(prov_sub.value, 0x05 ^ KEY3[1])
        self.assertEqual(prov_indep.value, 0x05 ^ KEY3[0])
        self.assertNotEqual(prov_sub.value, prov_indep.value)

        # Both trace to the same physical bits, but with different key bytes.
        self.assertEqual(prov_sub.root_positions(), prov_indep.root_positions())
        self.assertEqual(prov_sub.root_positions(), {(11, b) for b in range(8)})

        def xor_step(prov):
            (step,) = [s for s in prov.bits[0].steps if hasattr(s, "key_index")]
            return step

        self.assertEqual(xor_step(prov_sub).key_index, 1)
        self.assertEqual(xor_step(prov_indep).key_index, 0)
        self.assertTrue(prov_sub.verify())
        self.assertTrue(prov_indep.verify())


class TestRotateFoldback(unittest.TestCase):
    def test_unaligned_field_folds_back_within_original_bytes(self):
        root = RootView(ROOT)
        recorder = ProvenanceRecorder()
        # Page window cut before the transform, then per-byte rotate-left 3.
        window = WindowView(root, 10, 16, name="page-window", cut="pre-transform")
        rotated = RotateLeftView(window, 0, 16, 3, name="rol3")
        stream = TracingKaitaiStream(rotated, recorder)

        with recorder.field("head") as prov_head:
            prov_head.value = stream.read_bits_int_be(5)
        with recorder.field("tail") as prov_tail:
            prov_tail.value = stream.read_bits_int_be(5)

        self.assertEqual(prov_head.value, 0b01001)
        self.assertEqual(prov_tail.value, 0b01000)

        # The second 5-bit field spans two rotated bytes; on the original
        # data its segments fold back to the opposite end of byte 10
        # (rotated bits 5..7 come from original bits 0..2).
        self.assertEqual(
            [origin.position for origin in prov_tail.bits],
            [(10, 0), (10, 1), (10, 2), (11, 3), (11, 4)],
        )
        self.assertEqual(prov_tail.segments[0].bits_left_before, 3)
        self.assertEqual(prov_tail.segments[0].bit_width, 5)
        self.assertEqual(prov_tail.segments[0].order, "be")
        self.assertTrue(prov_head.verify())
        self.assertTrue(prov_tail.verify())

    def test_little_endian_bit_order_is_recorded(self):
        root = RootView(ROOT)
        recorder = ProvenanceRecorder()
        stream = TracingKaitaiStream(WindowView(root, 0, 4), recorder)

        with recorder.field("lo") as prov_lo:
            prov_lo.value = stream.read_bits_int_le(3)
        with recorder.field("hi") as prov_hi:
            prov_hi.value = stream.read_bits_int_le(5)

        # LE consumes value bit 0 first, i.e. MSB-index 7, 6, 5, ...
        self.assertEqual(
            [origin.position for origin in prov_lo.bits],
            [(0, 7), (0, 6), (0, 5)],
        )
        self.assertEqual(
            [origin.position for origin in prov_hi.bits],
            [(0, 4), (0, 3), (0, 2), (0, 1), (0, 0)],
        )
        self.assertEqual(prov_lo.value, ROOT[0] & 0b111)
        self.assertEqual(prov_hi.value, ROOT[0] >> 3)
        self.assertEqual(prov_hi.segments[0].bits_left_before, 5)
        self.assertTrue(prov_lo.verify())
        self.assertTrue(prov_hi.verify())


class TestAlignAndSeek(unittest.TestCase):
    def test_align_discards_tail_bits_and_seek_repositions(self):
        root = RootView(ROOT)
        recorder = ProvenanceRecorder()
        stream = TracingKaitaiStream(WindowView(root, 0, 8), recorder)

        with recorder.field("first3") as prov_a:
            prov_a.value = stream.read_bits_int_be(3)
        # Kaitai explicitly byte-aligns, dropping the 5 cached tail bits...
        stream.align_to_byte()
        with recorder.field("next5") as prov_b:
            prov_b.value = stream.read_bits_int_be(5)
        # ...and may seek back to another place in the same page.
        stream.seek(0)
        with recorder.field("reread") as prov_c:
            prov_c.value = stream.read_u1()

        # The second bit field starts fresh at byte 1, not at the tail bits.
        self.assertEqual(
            [origin.position for origin in prov_b.bits],
            [(1, 0), (1, 1), (1, 2), (1, 3), (1, 4)],
        )
        self.assertEqual(prov_b.value, ROOT[1] >> 3)
        self.assertEqual(
            [origin.position for origin in prov_c.bits],
            [(0, b) for b in range(8)],
        )
        self.assertEqual(prov_c.value, ROOT[0])
        self.assertTrue(prov_a.verify())
        self.assertTrue(prov_b.verify())
        self.assertTrue(prov_c.verify())


class TestNestedInherit(unittest.TestCase):
    def test_inner_window_can_inherit_parent_page_alignment(self):
        root = RootView(ROOT)
        recorder = ProvenanceRecorder()
        outer = XorView(root, 20, 8, KEY_OUTER, 0, name="outer")
        mid = WindowView(outer, 2, 4, name="mid", cut="post-transform")
        inner = XorView(mid, 0, 4, KEY_OUTER, "inherit", name="inner")

        # Inherited phase: outer byte 2 continues the cycle at key index 2.
        self.assertEqual(inner.phase, 2)
        # Same key applied twice at the same phase cancels out.
        self.assertEqual(inner.decode()[0], ROOT[22])

        stream = TracingKaitaiStream(inner, recorder)
        with recorder.field("nested") as prov:
            prov.value = stream.read_u1()
        self.assertEqual(prov.value, ROOT[22])
        xor_steps = [s for s in prov.bits[0].steps if hasattr(s, "key_index")]
        self.assertEqual([s.key_index for s in xor_steps], [2, 2])
        self.assertTrue(prov.verify())

    def test_inherit_without_matching_ancestor_is_refused(self):
        root = RootView(ROOT)
        window = WindowView(root, 0, 4)
        with self.assertRaises(UnknownTransformError):
            XorView(window, 0, 4, KEY_OUTER, "inherit", name="orphan")


class TestUnknownTransform(unittest.TestCase):
    def test_unknown_transform_is_not_guessed(self):
        recorder = ProvenanceRecorder()
        stream = TracingKaitaiStream(UnknownView(b"\x12\x34", name="mystery"), recorder)

        # Reading works; only tracing through the transform is refused.
        self.assertEqual(stream.read_u1(), 0x12)
        stream.seek(0)
        with self.assertRaises(UnknownTransformError):
            with recorder.field("blocked"):
                stream.read_u1()


class TestMultiWindowField(unittest.TestCase):
    def test_field_assembled_from_two_independent_windows(self):
        root = RootView(ROOT)
        recorder = ProvenanceRecorder()
        stream_hi = TracingKaitaiStream(WindowView(root, 2, 2, name="w1"), recorder)
        stream_lo = TracingKaitaiStream(WindowView(root, 8, 2, name="w2"), recorder)

        with recorder.field("split") as prov:
            hi = stream_hi.read_bits_int_be(3)
            lo = stream_lo.read_bits_int_be(5)
            prov.value = (hi << 5) | lo

        self.assertEqual(len(prov.segments), 2)
        self.assertEqual(prov.segments[0].view.name, "w1")
        self.assertEqual(prov.segments[1].view.name, "w2")
        self.assertEqual(len(prov.bits), 8)
        self.assertEqual(prov.root_byte_span(), (2, 8))
        self.assertEqual(prov.recompute(), prov.value)
        self.assertTrue(prov.verify())


class TestAcceptanceFlipIsolation(unittest.TestCase):
    def test_flipping_one_path_unique_bit_leaves_the_other_path_untouched(self):
        recorder = parse_gen_tables(ROOT)
        prov_a, prov_b, prov_serial = recorder.fields

        # The two paths read coincidentally equal field values...
        self.assertEqual(prov_a.value, prov_b.value)
        self.assertEqual(prov_a.value, 0xA0)
        # ...but involve different original positions and XOR constants.
        self.assertEqual(prov_a.root_positions(), {(11, b) for b in range(8)})
        self.assertEqual(prov_b.root_positions(), {(22, b) for b in range(8)})
        self.assertTrue(prov_a.root_positions().isdisjoint(prov_b.root_positions()))
        self.assertTrue(prov_a.verify())
        self.assertTrue(prov_b.verify())

        # Flip a bit uniquely located to path A and re-read everything.
        victim = (11, 2)
        self.assertNotIn(victim, prov_b.root_positions())
        self.assertNotIn(victim, prov_serial.root_positions())
        modified = bytearray(ROOT)
        flip_bit(modified, *victim)
        recorder2 = parse_gen_tables(bytes(modified))
        prov_a2, prov_b2, prov_serial2 = recorder2.fields

        # Path A changes, path B and the untouched data provably do not.
        self.assertNotEqual(prov_a2.value, prov_a.value)
        self.assertEqual(prov_b2.value, prov_b.value)
        self.assertEqual(prov_serial2.value, prov_serial.value)
        # The trace itself stays consistent with the modified original.
        self.assertTrue(prov_a2.verify())
        self.assertTrue(prov_b2.verify())
        self.assertTrue(prov_serial2.verify())

    def test_report_is_renderable(self):
        recorder = parse_gen_tables(ROOT)
        report = recorder.fields[0].render()
        self.assertIn("root byte 11", report)
        self.assertIn("key[0]", report)
        self.assertIsInstance(recorder.fields[0], FieldProvenance)


if __name__ == "__main__":
    unittest.main()

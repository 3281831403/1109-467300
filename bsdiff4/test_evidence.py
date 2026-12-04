import json
import os
import shutil
import tempfile
import unittest

from bsdiff4 import diff
from bsdiff4.evidence import (History, Patch, Window, build_window_files,
                              load_history, resolve_window, KNOWN, MISSING,
                              PATCH_CONFLICT, PLAINTEXT_CONFLICT)
from bsdiff4.format import pack_control_block


def make_fixture(tmp, versions, edges, signed=()):
    """Create an on-disk history with real BSDIFF40 patches.

    `edges` is (src_name, dst_name, src_bytes, dst_bytes).  Volumes may
    include unresolved old bytes as b'\\0' in the fixture; signed evidence
    supplies the real values for the target condition.
    """
    history = History({name: len(data) for name, data in versions.items()})
    for src, dst, src_bytes, dst_bytes in edges:
        path = os.path.join(tmp, '%s-%s.bsdiff40' % (src, dst))
        with open(path, 'wb') as fo:
            fo.write(diff(src_bytes, dst_bytes))
        history.add_file(src, dst, path)
    for item in signed:
        version, offset, value = item[:3]
        label = item[3] if len(item) > 3 else ''
        history.sign(version, offset, value, label)
    return history


class TestForwardWindow(unittest.TestCase):

    def test_prefix_window(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = bytes(range(64))
            b = bytearray(a)
            b[7] = 0x81
            history = make_fixture(
                tmp, {'A': a, 'B': bytes(b)},
                [('A', 'B', a, bytes(b))], [('A', 0, a[0])])
            window = resolve_window(history, 'B', 0, 32)
            # Only A[0] is signed, so only the matching target byte has a
            # complete chain; the remaining source bytes are genuinely
            # missing and must not be replaced with zero.
            self.assertEqual(window.byte(0), b[0])
            self.assertEqual(window.bytes()[1:], [None] * 31)
            self.assertTrue(any(g.kind == MISSING for g in window.gaps))
            self.assertFalse(window.conflicts)

    def test_zero_is_never_assumed_for_in_range(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = bytes(range(40))
            b = bytes(a)
            history = make_fixture(
                tmp, {'A': a, 'B': b}, [('A', 'B', a, b)])
            window = resolve_window(history, 'B', 0, 8)
            self.assertEqual(window.bytes(), [None] * 8)
            self.assertEqual(len(window.gaps), 1)
            self.assertEqual(window.gaps[0].kind, MISSING)

    def test_out_of_range_source_is_diff_alone(self):
        # A save where the first diff tuple starts at a negative source
        # offset: the negative part contributes nothing to the target, so
        # those target bytes are known from the difference alone.
        with tempfile.TemporaryDirectory() as tmp:
            a = b''
            b = bytes(range(20))
            control = pack_control_block((0, 0, -5), (20, 0, 0))
            history = History({'A': 0, 'B': len(b)})
            history.add_parts('A', 'B', control, bytes(b), b'')
            window = resolve_window(history, 'B', 0, 20)
            self.assertEqual(window.bytes(), list(b))
            self.assertFalse(window.gaps)


class TestBackwardWitness(unittest.TestCase):

    def test_signed_later_version_reaches_old_byte(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = bytes(range(100))
            b = bytes(a)
            c = bytearray(b)
            c[55] = 0xE0
            c = bytes(c)
            history = make_fixture(
                tmp, {'A': a, 'B': b, 'C': c},
                [('A', 'B', a, b), ('B', 'C', b, c)])
            # Only C[55] is signed.  Ask for A[55].
            history.sign('C', 55, c[55])
            window = resolve_window(history, 'A', 55, 1)
            self.assertEqual(window.byte(55), a[55])

    def test_two_alternative_bases_agree(self):
        with tempfile.TemporaryDirectory() as tmp:
            old = bytes(range(80))
            target = bytearray(old)
            target[20] = 0x99
            target = bytes(target)
            one = bytes(bytearray(old) + b'')
            # Two different bases, both produce the same target.  One base
            # is fully missing except a signed byte which lets the target
            # byte be derived backward as well.
            b1 = bytes(bytearray(old[:-1]) + b'\x00')
            b2 = bytes(bytearray(old) + b'\x00')
            history = History({'A': len(old), 'B1': len(b1),
                               'B2': len(b2), 'T': len(target)})
            for base_name, base in [('B1', b1), ('B2', b2)]:
                path = os.path.join(tmp, '%s-T' % base_name)
                with open(path, 'wb') as fo:
                    fo.write(diff(base, target))
                history.add_file(base_name, 'T', path)
            # The archive says both routes reach the same complete result.
            history.sign('T', 20, target[20])
            window = resolve_window(history, 'T', 20, 1)
            self.assertEqual(window.byte(20), target[20])
            self.assertFalse(window.conflicts)

    def test_signed_value_disagrees_with_patch(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = bytes(range(30))
            b = bytearray(a)
            b[10] = (b[10] + 4) & 0xff
            b = bytes(b)
            history = make_fixture(
                tmp, {'A': a, 'B': b}, [('A', 'B', a, b)],
                [('A', 10, a[10])])
            # B[10] is signed to a value which the patch equation from A
            # cannot produce.
            history.sign('B', 10, (a[10] + 9) & 0xff)
            window = resolve_window(history, 'B', 10, 1)
            self.assertEqual(window.state_at(10)[0], PLAINTEXT_CONFLICT)
            self.assertEqual(window.conflicts[0].kind, PLAINTEXT_CONFLICT)
            self.assertIn(('B', 10, (a[10] + 9) & 0xff),
                          window.conflicts[0].signed)

    def test_unsigned_target_disagreement_is_patch_conflict(self):
        with tempfile.TemporaryDirectory() as tmp:
            # Two literal patches which disagree at B[5], while B[5] itself
            # is not signed.
            history = History({'A': 0, 'B': 20})
            for index, value in enumerate((0x41, 0x42)):
                payload = bytearray(b'L' * 20)
                payload[5] = value
                history.add_parts(
                    'A', 'B', pack_control_block((0, 20, 0)), b'',
                    bytes(payload), 'p%d' % index)
            window = resolve_window(history, 'B', 5, 1)
            self.assertEqual(window.state_at(5)[0], PATCH_CONFLICT)
            self.assertEqual(window.conflicts[0].kind, PATCH_CONFLICT)

    def test_signed_ancestor_alone_is_not_a_plaintext_conflict(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = bytes(range(20))
            b = bytes(bytearray(a))
            history = make_fixture(
                tmp, {'A': a, 'B': b}, [('A', 'B', a, b)],
                [('A', 4, a[4])])
            # The signed byte is in A; B[4] has no direct signature.  A
            # signed ancestor is evidence, not a competing credential for
            # B itself.
            window = resolve_window(history, 'B', 4, 1)
            self.assertEqual(window.state_at(4)[0], KNOWN)


class TestConflictContainment(unittest.TestCase):

    def test_bad_patch_does_not_destroy_independent_extra(self):
        with tempfile.TemporaryDirectory() as tmp:
            first = Patch.from_parts(
                'A', 'B', pack_control_block((0, 11, 0)), b'',
                bytes([0, 1, 2]) + b'evil' + b'WXYZ', 'first.bsdiff40')
            second = Patch.from_parts(
                'A', 'B', pack_control_block((0, 11, 0)), b'',
                bytes([0, 1, 2]) + b'good' + b'WXYZ', 'second.bsdiff40')
            history = History({'A': 12, 'B': 11})
            history.add_patch(first)
            history.add_patch(second)

            conflict = resolve_window(history, 'B', 0, 11)
            conflict_ranges = [(c.start, c.length)
                               for c in conflict.conflicts
                               if c.kind == PATCH_CONFLICT]
            self.assertEqual(conflict_ranges, [(3, 4)])
            self.assertEqual(conflict.byte(3), None)

            # The identical literal run after the disagreement is an
            # independent witness and remains known.
            window = resolve_window(history, 'B', 7, 4)
            self.assertEqual(window.bytes(), [ord(c) for c in 'WXYZ'])
            self.assertFalse(window.conflicts)


class TestNegativeCursor(unittest.TestCase):

    def test_negative_start_then_reentry(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = bytes(range(12))
            b = b'XX' + a[:10]
            control = pack_control_block((0, 0, -2), (0, 2, 0), (10, 0, 0))
            history = History({'A': len(a), 'B': len(b)})
            history.add_parts('A', 'B', control, bytes(10), b'XX')
            history.sign('A', 0, a[0])
            window = resolve_window(history, 'B', 0, 12)
            # First two bytes are outside the source: literals.  The next
            # bytes re-enter the original volume at offset 0.
            self.assertEqual(window.byte(0), ord('X'))
            self.assertEqual(window.byte(1), ord('X'))
            self.assertEqual(window.byte(2), a[0])

    def test_diff_run_crosses_from_negative_into_source(self):
        # One diff run starts at source -3, so its first three target bytes
        # are diff-only while the rest read A[0:].  The boundary must be
        # exact, not a whole-run assumption.
        with tempfile.TemporaryDirectory() as tmp:
            a = bytes(range(8))
            b = bytes([10, 11, 12]) + a[:5]
            control = pack_control_block((0, 0, -3), (8, 0, 0))
            history = History({'A': 8, 'B': 8})
            history.add_parts('A', 'B', control, bytes([10, 11, 12]) + bytes(5), b'')
            history.sign('A', 0, a[0])
            history.sign('A', 1, a[1])
            window = resolve_window(history, 'B', 0, 8)
            # Source offsets -3, -2, -1 contribute nothing, so those
            # target bytes are literal.  Offsets 0 and 1 read A and are
            # witnessed by the signed bytes.
            self.assertEqual(window.bytes()[:5], [10, 11, 12, a[0], a[1]])
            self.assertEqual(window.bytes()[5:], [None] * 3)



class TestWindowScoping(unittest.TestCase):

    def test_short_windows_in_large_volumes(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = b'A' * 200_000
            b = bytearray(a)
            b[99_999] = ord('B')
            b = bytes(b)
            history = make_fixture(
                tmp, {'A': a, 'B': b}, [('A', 'B', a, b)],
                [('B', 99_999, ord('B'))])
            for start, length in [(0, 4), (99_995, 10), (199_996, 4)]:
                window = resolve_window(history, 'B', start, length)
                self.assertEqual(len(window.bytes()), length)
            # With only target-local signatures, a tiny window must not
            # grow into a graph for the whole volume.
            self.assertLess(window.stats['nodes'], 200)

    def test_unread_tail(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = bytes(range(20))
            history = make_fixture(tmp, {'A': a, 'B': a},
                                   [('A', 'B', a, a)])
            window = resolve_window(history, 'B', 18, 7)
            self.assertEqual(window.stats['unread'], 5)
            self.assertEqual(len(window.bytes()), 7)

    def test_shared_signed_ancestor_stays_a_patch_conflict(self):
        with tempfile.TemporaryDirectory() as tmp:
            # Two patches carry the same signed A[0] to disagreeing target
            # values.  The signature is not in dispute; the patches are.
            a = bytes(range(20))
            first = bytearray(a)
            second = bytearray(a)
            second[5] = (second[5] + 3) & 0xff
            history = History({'A': 20, 'B': 20})
            for index, dst in enumerate((bytes(first), bytes(second))):
                path = os.path.join(tmp, 'p%d.bsdiff40' % index)
                with open(path, 'wb') as fo:
                    fo.write(diff(a, dst))
                history.add_file('A', 'B', path, 'p%d' % index)
            history.sign('A', 5, a[5])
            window = resolve_window(history, 'B', 5, 1)
            self.assertEqual(window.state_at(5)[0], PATCH_CONFLICT)

    def test_two_signed_values_on_distinct_versions_conflict(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = bytes(range(20))
            b = bytearray(a)
            b[4] = (b[4] + 2) & 0xff
            b = bytes(b)
            history = make_fixture(
                tmp, {'A': a, 'B': b}, [('A', 'B', a, b)])
            history.sign('A', 4, a[4])
            history.sign('B', 4, (a[4] + 9) & 0xff)
            window = resolve_window(history, 'B', 4, 1)
            self.assertEqual(window.state_at(4)[0], PLAINTEXT_CONFLICT)
            self.assertEqual(len(window.conflicts[0].signed), 2)



class TestWindowEdges(unittest.TestCase):

    def test_empty_window(self):
        history = History({'A': 10})
        window = resolve_window(history, 'A', 0, 0)
        self.assertEqual(window.bytes(), [])
        self.assertEqual(window.stats['unread'], 0)

    def test_window_past_declared_end(self):
        history = History({'A': 10})
        window = resolve_window(history, 'A', 10, 3)
        self.assertEqual(len(window.bytes()), 3)
        self.assertEqual(window.stats['unread'], 3)
        self.assertEqual(window.stats['missing'], 0)



class TestProvenance(unittest.TestCase):

    def test_readback_offsets_are_target_offsets(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = bytes(range(40))
            b = bytes(a)
            history = make_fixture(
                tmp, {'A': a, 'B': b}, [('A', 'B', a, b)],
                [('A', 0, a[0])])
            window = resolve_window(history, 'B', 0, 40)
            for entry in window.readbacks:
                self.assertGreaterEqual(entry.target_start, 0)
                self.assertGreater(entry.length, 0)
                self.assertEqual(window.readback_for(entry.target_start),
                                 entry)

    def test_manifest_distinguishes_gaps(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = bytes(range(30))
            b = bytes(a)
            history = make_fixture(tmp, {'A': a, 'B': b}, [('A', 'B', a, b)])
            history.sign('A', 5, a[5])
            window = resolve_window(history, 'B', 0, 10)
            manifest = window.as_dict()
            self.assertIn('gaps', manifest)
            self.assertTrue(any(g['kind'] == MISSING for g in manifest['gaps']))
            self.assertIn('readbacks', manifest)

    def test_window_file_and_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = bytes(range(20))
            history = make_fixture(tmp, {'A': a, 'B': a}, [('A', 'B', a, a)])
            history.sign('B', 3, a[3])
            window = resolve_window(history, 'B', 0, 20)
            out = os.path.join(tmp, 'window.bin')
            manifest = os.path.join(tmp, 'window.json')
            build_window_files(history, window, out, manifest)
            with open(out, 'rb') as fi:
                data = fi.read()
            # Only evidenced bytes are emitted.  The single signed byte
            # appears at output offset 0; unresolved bytes are absent.
            self.assertEqual(len(data), len(window.known_runs() and
                             b''.join(chunk for _, chunk in window.known_runs())))
            self.assertEqual(data[0], a[3])
            with open(manifest) as fi:
                loaded = json.load(fi)
            self.assertEqual(loaded['target'], 'B')

    def test_manifest_readback_replays_original_patch_payload(self):
        with tempfile.TemporaryDirectory() as tmp:
            # A patch made entirely of literals gives every target byte a
            # direct payload credential in the original patch.
            data = bytes((i * 7) & 0xFF for i in range(20))
            path = os.path.join(tmp, 'ab.bsdiff40')
            with open(path, 'wb') as fo:
                fo.write(diff(b'', data))
            history = History({'A': 0, 'B': len(data)})
            history.add_file('A', 'B', path, 'ab')
            window = resolve_window(history, 'B', 4, 6)
            out = os.path.join(tmp, 'window.bin')
            manifest_path = os.path.join(tmp, 'window.json')
            build_window_files(history, window, out, manifest_path)
            with open(manifest_path) as fi:
                manifest = json.load(fi)
            with open(out, 'rb') as fi:
                output = fi.read()
            packed = [rb for rb in manifest['readbacks']
                      if rb['kind'] == 'patch']
            self.assertTrue(packed)
            for rb in packed:
                source_patch = history.patches[('A', 'B')][0]
                block = source_patch.raw[rb['block_file_offset']:]
                payload = __import__('bz2').decompress(block)
                self.assertEqual(
                    output[rb['output_offset']:rb['output_offset'] + rb['length']],
                    payload[rb['payload_offset']:][:rb['length']])

class TestLoadHistory(unittest.TestCase):

    def test_round_trip_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = bytes(range(16))
            b = bytes(bytearray(a))
            path = os.path.join(tmp, 'ab.patch')
            with open(path, 'wb') as fo:
                fo.write(diff(a, b))
            history = load_history({
                'versions': {'A': 16, 'B': 16},
                'patches': [{'src': 'A', 'dst': 'B', 'path': path}],
                'signed': {'B': [[2, b[2], 'sig']]}})
            window = resolve_window(history, 'B', 2, 1)
            self.assertEqual(window.byte(2), b[2])


if __name__ == '__main__':
    unittest.main()

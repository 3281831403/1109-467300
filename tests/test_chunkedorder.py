"""Tests for order validation of chunked sequences."""
import difflib

from . import _unittest as unittest
from datatest.chunkedorder import (
    ChunkedSequence,
    ChunkedOrderResult,
    ChunkLocation,
    Manifest,
    Volume,
    order_chunks,
)
from datatest.differences import Extra
from datatest.differences import Missing
from datatest.requirements import RequiredOrder


class Handle(object):
    """A volume handle that records every read."""
    def __init__(self, key, values):
        self.key = key
        self.values = values
        self.reads = []

    def __len__(self):
        return len(self.values)

    def read(self, position):
        self.reads.append(position)
        return self.values[position]


class TestManifest(unittest.TestCase):
    def test_keys_and_offsets(self):
        manifest = Manifest([('one', 2), ('two', 3)])
        self.assertEqual(manifest.keys, ['one', 'two'])
        self.assertEqual(manifest.offset('one'), 0)
        self.assertEqual(manifest.offset('two'), 2)
        self.assertEqual(manifest.length('two'), 3)
        self.assertEqual(manifest.total_length, 5)

    def test_accepts_text_and_integer_keys(self):
        manifest = Manifest([('text', 1), (10, 1)])
        self.assertEqual(manifest.keys, ['text', 10])

    def test_rejects_duplicate_keys(self):
        with self.assertRaises(ValueError):
            Manifest([('one', 1), ('one', 1)])

    def test_rejects_other_key_types(self):
        with self.assertRaises(TypeError):
            Manifest([(1.5, 1)])

    def test_mapping_input(self):
        manifest = Manifest({'b': 2, 'a': 1})
        self.assertEqual(manifest.keys, ['b', 'a'])  # Insertion order.

    def test_values_input(self):
        manifest = Manifest([('one', ['A', 'C']), ('two', ['E'])])
        self.assertEqual(manifest.total_length, 3)
        sequence = ChunkedSequence(manifest)
        self.assertEqual(list(sequence), ['A', 'C', 'E'])


class TestChunkedSequence(unittest.TestCase):
    def test_reads_original_volume_and_position(self):
        first = Handle('one', ['A', 'C'])
        second = Handle('two', ['D', 'E'])
        sequence = ChunkedSequence([first, second])
        self.assertEqual(len(sequence), 4)
        self.assertEqual(sequence[0], 'A')
        self.assertEqual(sequence[2], 'D')
        self.assertEqual(first.reads, [0])
        self.assertEqual(second.reads, [0])

    def test_reopens_volume_for_every_access(self):
        """Values must not be copied; the volume is opened again."""
        volume = Handle('one', ['A', 'B'])
        sequence = ChunkedSequence([volume])
        sequence[0]
        sequence[0]
        sequence[1]
        self.assertEqual(volume.reads, [0, 0, 1])

    def test_supports_random_access(self):
        sequence = ChunkedSequence([('one', 2), ('two', 3)],
                                   lambda key, position: (key, position))
        self.assertEqual(sequence[0], ('one', 0))
        self.assertEqual(sequence[4], ('two', 2))
        self.assertEqual(sequence[-1], ('two', 2))
        self.assertEqual(sequence[4], ('two', 2))  # Re-readable.

    def test_loader_arity_one(self):
        sequence = ChunkedSequence([('one', 2)], lambda position: position)
        self.assertEqual(list(sequence), [0, 1])

    def test_loader_arity_three(self):
        calls = []

        def loader(key, position, volume):
            calls.append((key, position, volume.key))
            return position

        sequence = ChunkedSequence([('one', 2)], loader)
        self.assertEqual(list(sequence), [0, 1])
        self.assertEqual(calls, [('one', 0, 'one'), ('one', 1, 'one')])

    def test_loader_object(self):
        class Reader(object):
            def read(self, key, position):
                return '%s:%s' % (key, position)

        sequence = ChunkedSequence([('one', 1)], Reader())
        self.assertEqual(sequence[0], 'one:0')

    def test_optional_cache(self):
        volume = Handle('one', ['A', 'B'])
        sequence = ChunkedSequence([volume], cache_size=1)
        sequence[0]
        sequence[0]
        self.assertEqual(volume.reads, [0])

    def test_signature_metadata_is_preserved(self):
        volume = Volume('one', 2, accessor=lambda p: p, signature='sha256:abc')
        manifest = Manifest([volume])
        self.assertEqual(manifest[0].signature, 'sha256:abc')
        self.assertEqual(ChunkedSequence(manifest).manifest[0].signature,
                         'sha256:abc')

    def test_chunk_keys_are_element_ids(self):
        volume = Volume('one', 2, accessor=lambda p: p,
                        keys=(101, 102))
        sequence = ChunkedSequence([volume])
        self.assertEqual(sequence.manifest[0].keys, (101, 102))


class TestOrderChunks(unittest.TestCase):
    def compare_with_plain_order(self, data, requirement, cuts):
        manifest = Manifest([
            (str(i), cuts[i + 1] - cuts[i]) for i in range(len(cuts) - 1)
        ])

        def reader(key, position):
            index = int(key)
            return data[cuts[index]:cuts[index + 1]][position]

        result = order_chunks(reader, requirement, manifest=manifest)
        plain = RequiredOrder(requirement)(data)
        expected = [] if plain is None else list(plain[0])
        self.assertEqual(result, expected)
        return result

    def test_matches_plain_order(self):
        self.compare_with_plain_order(
            ['A', 'B', 'C', 'D'], ['A', 'B', 'C', 'D'], [0, 2, 4])
        self.compare_with_plain_order(
            ['A', 'C', 'E', 'F'], ['A', 'B', 'C', 'D', 'E'], [0, 2, 4])
        self.compare_with_plain_order(
            ['A', 'B', 'D', 'E'], ['A', 'B', 'C', 'D', 'E'], [0, 2, 4])
        self.compare_with_plain_order(
            [], ['A', 'B'], [0])
        self.compare_with_plain_order(
            ['A', 'B'], [], [0, 2])

    def test_global_positions_across_volumes(self):
        result = order_chunks(
            [('one', ['A', 'C']), ('two', ['E', 'F'])],
            ['A', 'B', 'C', 'D', 'E'],
        )
        self.assertEqual(result, [Missing((1, 'B')),
                                  Missing((2, 'D')),
                                  Extra((3, 'F'))])

    def test_duplicate_values_split_across_volumes(self):
        result = order_chunks(
            [('one', ['X', 'X']), ('two', ['X', 'Y', 'Z'])],
            ['X', 'X', 'X', 'Y', 'Z'],
        )
        self.assertEqual(result, [])
        self.assertEqual(result.for_chunk('one'), [])
        self.assertEqual(result.for_chunk('two'), [])

    def test_inserted_duplicate_location(self):
        result = order_chunks(
            [('one', ['S', 'X', 'X']), ('two', ['E'])],
            ['S', 'X', 'X', 'X', 'E'],
        )
        self.assertEqual(result, [Missing((3, 'X'))])
        location = result.location(result[0])
        self.assertEqual(location.kind, 'seam')
        self.assertEqual(location.volume, 'two')
        self.assertEqual(location.before, 'one')
        self.assertEqual(location.after, 'two')
        self.assertTrue(result.is_seam(result[0]))

    def test_missing_inside_volume(self):
        result = order_chunks(
            [('one', ['A', 'C']), ('two', ['D', 'E'])],
            ['A', 'B', 'C', 'D', 'E'],
        )
        self.assertEqual(result, [Missing((1, 'B'))])
        location = result.location(result[0])
        self.assertEqual(location.kind, 'interior')
        self.assertEqual(location.volume, 'one')
        self.assertEqual(location.position, 1)
        self.assertFalse(result.is_seam(result[0]))

    def test_missing_at_end(self):
        result = order_chunks([('one', ['A', 'B'])], ['A', 'B', 'C'])
        self.assertEqual(result, [Missing((2, 'C'))])
        location = result.location(result[0])
        self.assertEqual(location.kind, 'seam')
        self.assertEqual(location.volume, 'one')
        self.assertEqual(location.after, None)

    def test_missing_at_start(self):
        result = order_chunks([('one', ['B', 'C'])], ['A', 'B', 'C'])
        self.assertEqual(result, [Missing((0, 'A'))])
        location = result.location(result[0])
        self.assertEqual(location.kind, 'seam')
        self.assertEqual(location.volume, 'one')
        self.assertEqual(location.before, None)

    def test_extra_location(self):
        result = order_chunks(
            [('one', ['A', 'X']), ('two', ['B'])],
            ['A', 'B'],
        )
        self.assertEqual(result, [Extra((1, 'X'))])
        location = result.location(result[0])
        self.assertEqual(location.kind, 'interior')
        self.assertEqual(location.volume, 'one')
        self.assertEqual(location.position, 1)

    def test_for_chunk_excludes_other_volumes(self):
        result = order_chunks(
            [('one', ['A', 'C']), ('two', ['E'])],
            ['A', 'B', 'C', 'D', 'E'],
        )
        self.assertEqual(result.for_chunk('one'), [Missing((1, 'B'))])
        self.assertEqual(result.for_chunk('two'), [Missing((2, 'D'))])

    def test_by_volume_partitions_result(self):
        result = order_chunks(
            [('one', ['A', 'C']), ('two', ['E'])],
            ['A', 'B', 'C', 'D', 'E'],
        )
        grouped = result.by_volume()
        self.assertEqual(grouped, {
            'one': [Missing((1, 'B'))],
            'two': [Missing((2, 'D'))],
        })
        total = sum(len(v) for v in grouped.values())
        self.assertEqual(total, len(result))

    def test_volumes_for_range(self):
        result = order_chunks(
            [('one', ['A', 'C']), ('two', ['E']), ('three', ['F'])],
            ['A', 'B', 'C', 'D', 'E', 'F'],
        )
        self.assertEqual(result.volumes_for(1, 3), ['one', 'two'])
        self.assertEqual(result.volumes_for(2, 4), ['two', 'three'])

    def test_manifest_controls_handle_order(self):
        first = Handle('one', ['A', 'C'])
        second = Handle('two', ['E'])
        manifest = Manifest([('one', 2), ('two', 1)])
        result = order_chunks([second, first], ['A', 'B', 'C', 'D', 'E'],
                              manifest=manifest)
        self.assertEqual(result, [Missing((1, 'B')), Missing((2, 'D'))])
        self.assertEqual(result.manifest.keys, ['one', 'two'])

    def test_mapping_source(self):
        manifest = Manifest([('one', 2), ('two', 1)])
        result = order_chunks({'two': ['E'], 'one': ['A', 'C']},
                              ['A', 'B', 'C', 'D', 'E'],
                              manifest=manifest)
        self.assertEqual(result, [Missing((1, 'B')), Missing((2, 'D'))])

    def test_manifest_source_mismatch_is_error(self):
        manifest = Manifest([('one', 2), ('two', 1)])
        with self.assertRaises(KeyError):
            order_chunks({'one': ['A', 'C']}, ['A', 'B'], manifest=manifest)

    def test_global_autojunk_semantics(self):
        """Popular-item rules must be based on the whole sequence."""
        requirement = ['X'] * 300 + ['A', 'B', 'C']
        data = list(requirement)

        matcher = difflib.SequenceMatcher(a=data, b=requirement)
        self.assertIn('X', matcher.bpopular)  # Whole-sequence popularity.

        result = order_chunks(
            [('one', data[:150]), ('two', data[150:])],
            requirement,
        )
        self.assertEqual(result, [])

    def test_autojunk_anchors_are_global(self):
        prefix = ['L'] * 120
        suffix = ['R'] * 120
        requirement = prefix + ['A', 'B', 'C', 'D'] + suffix
        data = list(requirement)
        result = order_chunks(
            [('one', data[:122]), ('two', data[122:])],
            requirement,
        )
        self.assertEqual(result, [])

    def test_accepts_volume_descriptors_with_values(self):
        result = order_chunks(
            [{'key': 'one', 'values': ['A', 'C']},
             {'key': 'two', 'values': ['D']}],
            ['A', 'B', 'C', 'D'],
        )
        self.assertEqual(result, [Missing((1, 'B'))])

    def test_accepts_sequence_objects(self):
        result = order_chunks(
            [Handle('one', ['A', 'C']), Handle('two', ['D'])],
            ['A', 'B', 'C', 'D'],
        )
        self.assertEqual(result, [Missing((1, 'B'))])

    def test_result_behaves_like_difference_list(self):
        result = order_chunks([('one', ['A', 'C'])], ['A', 'B', 'C'])
        self.assertIsInstance(result, list)
        self.assertIsInstance(result, ChunkedOrderResult)
        self.assertEqual(result.differences, result)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0], Missing((1, 'B')))

    def test_no_differences_has_metadata(self):
        result = order_chunks([('one', ['A', 'B'])], ['A', 'B'])
        self.assertEqual(result, [])
        self.assertEqual(result.volumes, ['one'])

    def test_raise_for_errors(self):
        from datatest.validation import ValidationError

        order_chunks([('one', ['A', 'B'])], ['A', 'B']).raise_for_errors()

        result = order_chunks([('one', ['A'])], ['A', 'B'])
        with self.assertRaises(ValidationError) as cm:
            result.raise_for_errors()
        self.assertEqual(cm.exception.differences, [Missing((1, 'B'))])


class TestChunkLocation(unittest.TestCase):
    def test_tuple_comparison(self):
        location = ChunkLocation('interior', 'one', 1)
        self.assertEqual(location, ('interior', 'one', 1))

    def test_key_access(self):
        location = ChunkLocation('seam', 'two', 0, before='one', after='two')
        self.assertEqual(location['kind'], 'seam')
        self.assertEqual(location['volume'], 'two')
        self.assertEqual(location._asdict()['before'], 'one')


class TestValidateOrderIntegration(unittest.TestCase):
    def test_validate_order_accepts_chunked_sequence(self):
        from datatest import ValidationError
        from datatest import validate

        sequence = ChunkedSequence([('one', ['A', 'C']), ('two', ['E'])])
        with self.assertRaises(ValidationError) as cm:
            validate.order(sequence, ['A', 'B', 'C', 'D', 'E'])
        differences = cm.exception.differences
        self.assertIsInstance(differences, ChunkedOrderResult)
        self.assertEqual(differences, [Missing((1, 'B')), Missing((2, 'D'))])

    def test_validate_order_passes_and_returns_none(self):
        from datatest import validate

        sequence = ChunkedSequence([('one', ['A']), ('two', ['B'])])
        self.assertIsNone(validate.order(sequence, ['A', 'B']))

    def test_validate_order_accepts_manifest_and_loader(self):
        from datatest import ValidationError
        from datatest import validate

        manifest = Manifest([('one', 2), ('two', 1)])

        def reader(key, position):
            return {'one': ['A', 'C'], 'two': ['E']}[key][position]

        with self.assertRaises(ValidationError) as cm:
            validate.order(manifest, ['A', 'B', 'C', 'D', 'E'],
                           loader=reader)
        self.assertEqual(cm.exception.differences,
                         [Missing((1, 'B')), Missing((2, 'D'))])

    def test_validate_order_accepts_manifest_argument(self):
        from datatest import ValidationError
        from datatest import validate

        manifest = [('one', 2), ('two', 1)]
        source = {'one': ['A', 'C'], 'two': ['E']}
        with self.assertRaises(ValidationError) as cm:
            validate.order(source, ['A', 'B', 'C', 'D', 'E'],
                           manifest=manifest)
        self.assertEqual(cm.exception.differences,
                         [Missing((1, 'B')), Missing((2, 'D'))])

    def test_plain_sequence_keeps_old_behavior(self):
        from datatest import ValidationError
        from datatest import validate

        with self.assertRaises(ValidationError) as cm:
            validate.order(['A', 'C', 'D', 'F'], ['A', 'B', 'C', 'D'])
        self.assertEqual(cm.exception.differences,
                         [Missing((1, 'B')), Extra((3, 'F'))])
        self.assertIsInstance(cm.exception.differences, list)
        self.assertNotIsInstance(cm.exception.differences, ChunkedOrderResult)

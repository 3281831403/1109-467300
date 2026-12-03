# -*- coding: utf-8 -*-
import unittest
from collections import OrderedDict

import phpserialize


class PhpSerializeTestCase(unittest.TestCase):

    def test_dumps_int(self):
        self.assertEqual(phpserialize.dumps(5), b'i:5;')

    def test_dumps_float(self):
        self.assertEqual(phpserialize.dumps(5.6), b'd:5.6;')

    def test_dumps_str(self):
        self.assertEqual(phpserialize.dumps('Hello world'),
                         b's:11:"Hello world";')

    def test_dumps_unicode(self):
        self.assertEqual(phpserialize.dumps('Björk Guðmundsdóttir'),
                         b's:23:"Bj\xc3\xb6rk Gu\xc3\xb0mundsd\xc3\xb3ttir";')

    def test_dumps_binary(self):
        self.assertEqual(phpserialize.dumps(b'\001\002\003'),
                         b's:3:"\x01\x02\x03";')

    def test_dumps_list(self):
        self.assertEqual(phpserialize.dumps([7, 8, 9]),
                         b'a:3:{i:0;i:7;i:1;i:8;i:2;i:9;}')

    def test_dumps_tuple(self):
        self.assertEqual(phpserialize.dumps((7, 8, 9)),
                         b'a:3:{i:0;i:7;i:1;i:8;i:2;i:9;}')

    def test_dumps_dict(self):
        self.assertEqual(phpserialize.dumps({'a': 1, 'b': 2, 'c': 3}),
                         b'a:3:{s:1:"a";i:1;s:1:"c";i:3;s:1:"b";i:2;}')

    def test_loads_dict(self):
        self.assertEqual(phpserialize.loads(b'a:3:{s:1:"a";i:1;s:1:"c";i:3;s:1:"b";i:2;}',
                         decode_strings=True), {'a': 1, 'b': 2, 'c': 3})

    def test_loads_unicode(self):
        self.assertEqual(phpserialize.loads(b's:23:"Bj\xc3\xb6rk Gu\xc3\xb0mundsd\xc3\xb3ttir";',
                         decode_strings=True), b'Bj\xc3\xb6rk Gu\xc3\xb0mundsd\xc3\xb3ttir'.decode('utf-8'))

    def test_loads_binary(self):
        self.assertEqual(phpserialize.loads(b's:3:"\001\002\003";', decode_strings=False),
                         b'\001\002\003')

    def test_dumps_and_loads_dict(self):
        self.assertEqual(phpserialize.loads(phpserialize.dumps({'a': 1, 'b': 2, 'c': 3}),
                         decode_strings=True), {'a': 1, 'b': 2, 'c': 3})

    def test_list_roundtrips(self):
        x = phpserialize.loads(phpserialize.dumps(list(range(2))))
        self.assertEqual(x, {0: 0, 1: 1})
        y = phpserialize.dict_to_list(x)
        self.assertEqual(y, [0, 1])

    def test_tuple_roundtrips(self):
        x = phpserialize.loads(phpserialize.dumps(list(range(2))))
        self.assertEqual(x, {0: 0, 1: 1})
        y = phpserialize.dict_to_tuple(x)
        self.assertEqual(y, (0, 1))

    def test_fileio_support_with_chaining_and_all(self):
        f = phpserialize.BytesIO()
        phpserialize.dump([1, 2], f)
        phpserialize.dump(42, f)
        f = phpserialize.BytesIO(f.getvalue())
        self.assertEqual(phpserialize.load(f), {0: 1, 1: 2})
        self.assertEqual(phpserialize.load(f), 42)

    def test_object_hook(self):
        class User(object):
            def __init__(self, username):
                self.username = username

        def load_object_hook(name, d):
            return {'WP_User': User}[name](**d)

        def dump_object_hook(obj):
            if isinstance(obj, User):
                return phpserialize.phpobject('WP_User', {'username': obj.username})
            raise LookupError('unknown object')

        user = User('test')
        x = phpserialize.dumps(user, object_hook=dump_object_hook)
        y = phpserialize.loads(x, object_hook=load_object_hook,
                               decode_strings=True)
        self.assert_(b'WP_User' in x)
        self.assertEqual(type(y), type(user))
        self.assertEqual(y.username, user.username)

    def test_basic_object_hook(self):
        data = b'O:7:"WP_User":1:{s:8:"username";s:5:"admin";}'
        user = phpserialize.loads(data, object_hook=phpserialize.phpobject,
                                  decode_strings=True)
        self.assertEqual(user.username, 'admin')
        self.assertEqual(user.__name__, 'WP_User')


class BusinessArrayTestCase(unittest.TestCase):
    """Evidence-preserving, per-path handling of PHP arrays."""

    def test_records_unique_keys_land_in_key_order(self):
        # original key 1 appears before key 0; both are unique and exact
        result = phpserialize.loads_business(
            b'a:2:{i:1;s:5:"first";i:0;s:6:"second";}',
            {(): 'records'}, decode_strings=True)
        self.assertEqual(result.data, ['second', 'first'])
        self.assertEqual(result.review, [])
        evidence = result.evidence(())[0]
        self.assertEqual(evidence.pairs, ((1, 'first'), (0, 'second')))
        self.assertEqual(evidence.occurrences_of(0), (2,))
        self.assertEqual(evidence.occurrences_of(1), (1,))
        self.assertEqual(list(evidence.entries()),
                         [(1, 1, 'first'), (2, 0, 'second')])

    def test_slots_keep_integer_keys_and_recorded_order(self):
        result = phpserialize.loads_business(
            b'a:2:{i:1;s:1:"A";i:0;s:1:"B";}',
            {(): 'slots'}, decode_strings=True)
        table = result.data
        self.assertIsInstance(table, phpserialize.SlotTable)
        self.assertEqual(table.entries, ((1, 'A'), (0, 'B')))
        self.assertEqual(table.slots(), [1, 0])
        self.assertEqual(table[1], 'A')
        self.assertEqual(table[0], 'B')

    def test_sparse_slot_numbers_are_preserved(self):
        result = phpserialize.loads_business(
            b'a:2:{i:3;s:1:"x";i:7;s:1:"y";}',
            {(): 'slots'}, decode_strings=True)
        self.assertEqual(result.data.entries, ((3, 'x'), (7, 'y')))
        self.assertEqual(result.review, [])

    def test_duplicate_key_is_quarantined_with_both_payloads(self):
        # an ordinary dict would collapse this into a dense {0, 1}
        result = phpserialize.loads_business(
            b'a:3:{i:0;s:1:"a";i:0;s:1:"b";i:1;s:1:"c";}',
            {(): 'records'}, decode_strings=True)
        self.assertIsInstance(result.data, phpserialize.QuarantinedArray)
        self.assertEqual(len(result.review), 1)
        item = result.review[0]
        self.assertEqual(item.path, ())
        self.assertIn(phpserialize.REASON_DUPLICATE_KEY, item.reasons)
        self.assertEqual(item.find(key=0), [(1, 0, 'a'), (2, 0, 'b')])
        self.assertEqual(item.find(key=0, entry=2), [(2, 0, 'b')])
        self.assertEqual(item.evidence.pairs,
                         ((0, 'a'), (0, 'b'), (1, 'c')))
        self.assertEqual(dict(item.evidence.pairs), {0: 'b', 1: 'c'})

    def test_string_key_is_text_not_missing_integer_slot(self):
        result = phpserialize.loads_business(
            b'a:2:{i:0;s:1:"a";s:1:"1";s:1:"b";}',
            {(): 'records'}, decode_strings=True)
        self.assertIsInstance(result.data, phpserialize.QuarantinedArray)
        self.assertIn(phpserialize.REASON_NON_INTEGER_KEY,
                      result.review[0].reasons)
        slot_result = phpserialize.loads_business(
            b'a:2:{i:3;s:1:"x";s:1:"1";s:1:"y";}',
            {(): 'slots'}, decode_strings=True)
        self.assertIsInstance(slot_result.data, phpserialize.QuarantinedArray)

    def test_sparse_records_keys_are_non_sequence(self):
        result = phpserialize.loads_business(
            b'a:2:{i:0;s:1:"a";i:2;s:1:"c";}',
            {(): 'records'}, decode_strings=True)
        self.assertIsInstance(result.data, phpserialize.QuarantinedArray)
        self.assertIn(phpserialize.REASON_NON_SEQUENCE,
                      result.review[0].reasons)

    def test_failing_array_is_isolated_from_other_fields(self):
        document = (
            b'a:3:{s:4:"good";a:2:{i:0;s:1:"g";i:1;s:1:"h";}'
            b's:3:"bad";a:3:{i:0;s:1:"a";i:0;s:1:"b";i:1;s:1:"c";}'
            b's:5:"plain";s:2:"ok";}')
        result = phpserialize.loads_business(
            document, {('good',): 'records', ('bad',): 'records'},
            decode_strings=True)
        self.assertEqual(result.data['good'], ['g', 'h'])
        self.assertIsInstance(result.data['bad'],
                              phpserialize.QuarantinedArray)
        self.assertEqual(result.data['plain'], 'ok')
        self.assertEqual([item.path for item in result.review], [('bad',)])

    def test_duplicate_slot_references(self):
        result = phpserialize.loads_business(
            b'a:3:{i:5;s:1:"p";i:7;s:1:"q";i:5;s:1:"r";}',
            {(): 'slots'}, decode_strings=True)
        self.assertIsInstance(result.data, phpserialize.QuarantinedArray)
        pending = result.resolve(phpserialize.Reference((), 5))
        self.assertEqual(pending.status, phpserialize.REF_PENDING)
        first = result.resolve(
            phpserialize.Reference((), 5, occurrence=1))
        self.assertEqual(first.status, phpserialize.REF_RESOLVED)
        self.assertEqual(first.payload, 'p')
        third = result.resolve(
            phpserialize.Reference((), 5, occurrence=3))
        self.assertEqual(third.status, phpserialize.REF_RESOLVED)
        self.assertEqual(third.payload, 'r')
        missing = result.resolve(phpserialize.Reference((), 9))
        self.assertEqual(missing.status, phpserialize.REF_UNRESOLVED)

    def test_same_numeric_key_in_other_array_is_independent(self):
        broken = phpserialize.loads_business(
            b'a:3:{i:5;s:1:"p";i:5;s:1:"q";i:6;s:1:"r";}',
            {(): 'slots'}, decode_strings=True)
        healthy = phpserialize.loads_business(
            b'a:2:{i:5;s:1:"z";i:6;s:1:"w";}',
            {(): 'slots'}, decode_strings=True)
        self.assertIsInstance(healthy.data, phpserialize.SlotTable)
        resolution = healthy.resolve(phpserialize.Reference((), 5))
        self.assertEqual(resolution.status, phpserialize.REF_RESOLVED)
        self.assertEqual(resolution.payload, 'z')
        self.assertEqual(
            broken.resolve(phpserialize.Reference((), 5)).status,
            phpserialize.REF_PENDING)

    def test_nested_duplicate_freezes_outer_references(self):
        document = (b'a:1:{i:0;a:3:{i:0;s:2:"i0";i:1;s:2:"i1";'
                    b'i:1;s:2:"iX";}}')
        rules = {(): 'records', (0,): 'records'}
        result = phpserialize.loads_business(document, rules,
                                             decode_strings=True)
        self.assertIsInstance(result.data[0],
                              phpserialize.QuarantinedArray)
        frozen = phpserialize.Reference((0,), 1, occurrence=2, frozen=True)
        self.assertEqual(result.resolve(frozen).status,
                         phpserialize.REF_FROZEN)
        # pinning to an occurrence keeps the exact payload, no re-pointing
        pinned = result.resolve(
            phpserialize.Reference((0,), 1, occurrence=3))
        self.assertEqual(pinned.payload, 'iX')
        self.assertEqual(
            result.resolve(
                phpserialize.Reference((0,), 1, occurrence=2)).payload,
            'i1')

    def test_amendment_relands_and_recovers_references(self):
        document = (b'a:1:{i:0;a:3:{i:0;s:2:"i0";i:1;s:2:"i1";'
                    b'i:1;s:2:"iX";}}')
        rules = {(): 'records', (0,): 'records'}
        result = phpserialize.loads_business(document, rules,
                                             decode_strings=True)
        frozen = phpserialize.Reference((0,), 1, occurrence=2, frozen=True)
        plain = phpserialize.Reference((0,), 1)
        amended = phpserialize.amend_import(
            result, (0,), 3, 'i2', new_key=2,
            references=[frozen, plain])
        self.assertEqual(amended.data[0], ['i0', 'i1', 'i2'])
        self.assertEqual(amended.review, [])
        self.assertEqual(len(amended.review_history), 1)
        versions = amended.evidence((0,))
        self.assertEqual(len(versions), 2)
        self.assertEqual(versions[0].duplicate_keys, frozenset({1}))
        self.assertEqual(versions[1].to_list(), ['i0', 'i1', 'i2'])
        recovered = amended.resolve(frozen)
        self.assertEqual(recovered.status, phpserialize.REF_RESOLVED)
        self.assertTrue(recovered.recovered)
        self.assertEqual(recovered.payload, 'i1')
        recovered_plain = amended.resolve(plain)
        self.assertEqual(recovered_plain.status, phpserialize.REF_RESOLVED)
        self.assertTrue(recovered_plain.recovered)

    def test_stream_pauses_at_nested_boundary_and_resumes(self):
        document = (b'a:1:{i:0;a:3:{i:0;s:2:"i0";i:1;s:2:"i1";'
                    b'i:1;s:2:"iX";}}')
        rules = {(): 'records', (0,): 'records'}
        stream = phpserialize.BusinessStream(
            phpserialize.BytesIO(document), rules, decode_strings=True)
        inner = stream.read_event()
        self.assertEqual(inner.path, (0,))
        self.assertEqual(inner.occurrence, 2)
        self.assertTrue(inner.quarantined)
        outer = stream.read_event()
        self.assertEqual(outer.path, ())
        self.assertEqual(outer.occurrence, 1)
        self.assertIsNone(stream.read_event())
        self.assertIsInstance(stream.data, list)
        self.assertEqual(set(stream.registry.keys()), {(0,), ()})

    def test_legacy_array_hook_path_is_unchanged(self):
        plain = phpserialize.loads(
            b'a:2:{i:0;s:1:"x";i:1;s:1:"y";}', decode_strings=True)
        self.assertEqual(plain, {0: 'x', 1: 'y'})
        ordered = phpserialize.loads(
            b'a:2:{i:1;s:1:"x";i:0;s:1:"y";}',
            array_hook=OrderedDict, decode_strings=True)
        self.assertEqual(list(ordered.items()), [(1, 'x'), (0, 'y')])
        self.assertEqual(
            phpserialize.dict_to_list(
                phpserialize.loads(phpserialize.dumps(list(range(3))))),
            [0, 1, 2])

    def test_non_business_arrays_use_plain_hook(self):
        result = phpserialize.loads_business(
            b'a:1:{s:1:"x";a:2:{i:1;s:1:"a";i:0;s:1:"b";}}',
            {('unused',): 'records'}, array_hook=OrderedDict,
            decode_strings=True)
        self.assertIsInstance(result.data['x'], OrderedDict)
        self.assertEqual(list(result.data['x'].items()),
                         [(1, 'a'), (0, 'b')])

    def test_business_loader_supports_objects_and_chaining(self):
        document = (
            b'a:2:{s:4:"recs";a:2:{i:0;i:10;i:1;i:20;}'
            b's:3:"obj";O:4:"User":2:{s:2:"id";i:7;'
            b's:4:"name";s:3:"bob";}}')
        result = phpserialize.loads_business(
            document, {('recs',): 'records'}, decode_strings=True,
            object_hook=phpserialize.phpobject)
        self.assertEqual(result.data['recs'], [10, 20])
        self.assertEqual(result.data['obj'].id, 7)
        self.assertEqual(result.data['obj'].name, 'bob')
        fp = phpserialize.BytesIO(b'a:1:{i:0;s:1:"z";}' + b'i:42;')
        chained = phpserialize.load_business(
            fp, {(): 'records'}, decode_strings=True)
        self.assertEqual(chained.data, ['z'])
        self.assertEqual(phpserialize.load(fp), 42)


if __name__ == '__main__':
    unittest.main()

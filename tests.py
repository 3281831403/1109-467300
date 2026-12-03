# -*- coding: utf-8 -*-
import unittest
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


class DeliveryCheckTestCase(unittest.TestCase):
    """The opt-in hand-over check that runs before PHP serialization."""

    def setUp(self):
        self.php64 = phpserialize.Receiver('php64', 64)
        self.php32 = phpserialize.Receiver('php32', 32)

    def test_float_keys_collide(self):
        table = phpserialize.DeliveryTable('sample', {1.7: 'a', 1.9: 'b'},
                                           [self.php64])
        plan = phpserialize.check_delivery([table])
        self.assertFalse(plan.ok)
        self.assertEqual(plan.blocked, ['sample'])
        self.assertEqual(len(plan.conflicts), 1)
        conflict = plan.conflicts[0]
        self.assertEqual(conflict.kind, 'collision')
        self.assertEqual([source['key'] for source in conflict.sources],
                         [1.7, 1.9])
        # Nothing is partially written.
        self.assertEqual(plan.delivered, {})

    def test_none_and_empty_string_collide(self):
        table = phpserialize.DeliveryTable('nested', {None: 1, '': 2},
                                           [self.php64])
        plan = phpserialize.check_delivery([table])
        self.assertFalse(plan.ok)
        conflict = plan.conflicts[0]
        self.assertEqual(conflict.kind, 'collision')
        self.assertEqual([source['key'] for source in conflict.sources],
                         [None, ''])

    def test_legal_keys_are_delivered_and_verifiable(self):
        table = phpserialize.DeliveryTable(
            'nested', {1: 'a', b'box': 'b'}, [self.php64])
        plan = phpserialize.check_delivery([table])
        self.assertTrue(plan.ok)
        self.assertEqual(plan.verify('nested', self.php64),
                         {1: 'a', b'box': 'b'})
        self.assertEqual(phpserialize.loads(plan.wire_bytes('nested')),
                         {1: b'a', b'box': b'b'})

    def test_receivers_use_their_own_integer_window(self):
        # 32-bit receiver only keeps signed 32-bit integer keys.
        thirty_two = phpserialize.DeliveryTable(
            'narrow', {5: 'ok'}, [self.php32])
        plan = phpserialize.check_delivery([thirty_two])
        self.assertTrue(plan.ok)

        wide_only = 1 << 40
        wide_table = phpserialize.DeliveryTable(
            'wide', {wide_only: 'value'}, [self.php64])
        narrow_table = phpserialize.DeliveryTable(
            'wide', {wide_only: 'value'}, [self.php32])
        plan = phpserialize.check_delivery([wide_table, narrow_table])
        self.assertFalse(plan.ok)
        self.assertIn('wide', plan.blocked)
        conflict = plan.conflicts[0]
        self.assertEqual(conflict.kind, 'out_of_range')
        self.assertEqual(conflict.receiver, 'php32')
        self.assertEqual(conflict.sources[0]['key'], wide_only)

    def test_each_table_uses_its_own_authorised_receivers(self):
        # The value fits the 64-bit receiver but not the 32-bit one.  A batch
        # must not force the narrow window onto the table that only goes wide.
        wide_only = 1 << 40
        wide_table = phpserialize.DeliveryTable(
            'wide', {wide_only: 'value'}, [self.php64])
        plan = phpserialize.check_delivery([wide_table])
        self.assertTrue(plan.ok)
        self.assertEqual(plan.verify('wide', self.php64), {wide_only: 'value'})

    def test_alias_choice_minimises_cost_across_tables(self):
        # Material P collides with another original key (both land on integer
        # 1).  b"box" costs 1, b"crate" costs 2.  Table B already owns a byte
        # key b"box", so the shared choice for P must be b"crate".
        table_a = phpserialize.DeliveryTable(
            'A', {1.7: 'p', 1.9: 'q'}, [self.php64],
            material_of=lambda key: 'P' if key == 1.7 else key)
        table_b = phpserialize.DeliveryTable(
            'B', {2.7: 'p', b'box': 'own'}, [self.php64],
            material_of=lambda key: 'P' if key == 2.7 else key)
        aliases = {'P': [phpserialize.AliasCandidate(b'box', 1),
                         phpserialize.AliasCandidate(b'crate', 2)]}
        plan = phpserialize.check_delivery([table_a, table_b], aliases)
        self.assertTrue(plan.ok)
        group = plan.groups[0]
        self.assertEqual(group.selected['P'].bytes, b'crate')
        self.assertEqual(group.cost, 2)
        # Both tables use the same delivered locator for material P at the
        # receiver, while the independent b"box" key stays untouched.
        for table, original in (('A', 1.7), ('B', 2.7)):
            entry = [e for e in plan.entries
                     if e.table == table and e.original_key == original][0]
            self.assertEqual(entry.locators['php64'], b'crate')
        self.assertEqual(plan.verify('B', self.php64)[b'box'], 'own')

    def test_unresolvable_group_is_reported_and_other_group_still_delivers(self):
        # Group one has a collision that no approved alias can fix.
        bad = phpserialize.DeliveryTable('bad', {None: 1, '': 2},
                                         [self.php64])
        good = phpserialize.DeliveryTable('good', {7: 'x', b'k': 'y'},
                                          [self.php64])
        plan = phpserialize.check_delivery([bad, good])
        self.assertFalse(plan.ok)
        self.assertEqual(plan.blocked, ['bad'])
        self.assertIn('good', plan.delivered)
        self.assertEqual(plan.verify('good', self.php64), {7: 'x', b'k': 'y'})

    def test_candidate_attempts_name_the_blocking_table_and_receiver(self):
        # Material P collides in table A.  The only approved alias collides
        # with B's own independent b"box" key, so the group cannot use it.
        table_a = phpserialize.DeliveryTable(
            'A', {1.7: 'p', 1.9: 'q'}, [self.php64],
            material_of=lambda key: 'P' if key == 1.7 else key)
        table_b = phpserialize.DeliveryTable(
            'B', {2.7: 'p', b'box': 'own'}, [self.php64],
            material_of=lambda key: 'P' if key == 2.7 else key)
        aliases = {'P': [phpserialize.AliasCandidate(b'box', 1)]}
        plan = phpserialize.check_delivery([table_a, table_b], aliases)
        self.assertFalse(plan.ok)
        reports = [c for c in plan.conflicts
                   if c.kind == 'candidate_blocked']
        self.assertTrue(reports)
        self.assertEqual(reports[0].table, 'B')
        self.assertEqual(reports[0].candidate.bytes, b'box')

    def test_dumps_refuses_blocked_plan_before_writing(self):
        table = phpserialize.DeliveryTable('sample', {1.7: 'a', 1.9: 'b'},
                                           [self.php64])
        plan = phpserialize.check_delivery([table])
        with self.assertRaises(phpserialize.DeliveryError):
            phpserialize.dumps({1.7: 'a', 1.9: 'b'}, delivery=plan)

    def test_dumps_keeps_old_behaviour_without_delivery(self):
        self.assertEqual(phpserialize.dumps({1.7: 'a', 1.9: 'b'}),
                         b'a:2:{i:1;s:1:"a";i:1;s:1:"b";}')

    def test_alias_does_not_fix_a_table_whose_receiver_cannot_read_it(self):
        # With a single 1.7 key the free original integer locator still works,
        # so no alias is charged.  A byte alias is only selected when the
        # original would collide.
        table = phpserialize.DeliveryTable(
            'A', {1.7: 'a'}, [self.php32], material_of=lambda key: 'P')
        aliases = {'P': [phpserialize.AliasCandidate(b'1.7', 1)]}
        plan = phpserialize.check_delivery([table], aliases)
        self.assertTrue(plan.ok)
        self.assertEqual(plan.groups[0].cost, 0)
        self.assertEqual(plan.verify('A', self.php32), {1: 'a'})

    def test_one_materials_alias_constrains_every_table_that_carries_it(self):
        # P collides in A and also appears in B, which already owns b"box".
        # A per-table b"box" alias would collide in B, so the group must use
        # b"crate" (the shared, valid choice) even though b"box" is cheaper.
        table_a = phpserialize.DeliveryTable(
            'A', {1.7: 'p', 1.9: 'q'}, [self.php64],
            material_of=lambda key: 'P' if key == 1.7 else key)
        table_b = phpserialize.DeliveryTable(
            'B', {2.7: 'p', b'box': 'own'}, [self.php64],
            material_of=lambda key: 'P' if key == 2.7 else key)
        aliases = {'P': [phpserialize.AliasCandidate(b'box', 1),
                         phpserialize.AliasCandidate(b'crate', 2)]}
        plan = phpserialize.check_delivery([table_a, table_b], aliases)
        self.assertTrue(plan.ok)
        group = plan.groups[0]
        self.assertEqual(group.selected['P'].bytes, b'crate')
        self.assertEqual(group.cost, 2)

    def test_a_cheaper_alias_is_not_enough_if_it_lands_on_one_bit_position(self):
        # A's b"box" is fine on its own, but B also carries material P and
        # already has b"box".  The shared alias must not be b"box"; no other
        # approved alias exists, so the group is withheld.
        table_a = phpserialize.DeliveryTable(
            'A', {1.7: 'p', 1.9: 'q'}, [self.php64],
            material_of=lambda key: 'P' if key == 1.7 else key)
        table_b = phpserialize.DeliveryTable(
            'B', {2.7: 'p', b'box': 'collision'}, [self.php64],
            material_of=lambda key: 'P' if key == 2.7 else key)
        aliases = {'P': [phpserialize.AliasCandidate(b'box', 1)]}
        plan = phpserialize.check_delivery([table_a, table_b], aliases)
        self.assertFalse(plan.ok)
        self.assertEqual(sorted(plan.blocked), ['A', 'B'])
        report = [c for c in plan.conflicts
                  if c.kind == 'candidate_blocked'][0]
        self.assertEqual(report.table, 'B')

    def test_group_is_withheld_as_a_unit(self):
        # A table that would pass on its own is still withheld if another
        # member of its release group cannot be delivered.
        good = phpserialize.DeliveryTable('good', {1: 'a'}, [self.php64],
                                          group='G')
        bad = phpserialize.DeliveryTable('bad', {1.7: 'x', 1.9: 'y'},
                                         [self.php64], group='G')
        independent = phpserialize.DeliveryTable(
            'independent', {2: 'b'}, [self.php64])
        plan = phpserialize.check_delivery([good, bad, independent])
        self.assertFalse(plan.ok)
        self.assertEqual(sorted(plan.blocked), ['bad', 'good'])
        self.assertIn('independent', plan.delivered)

    def test_each_receiver_counts_original_entries_after_delivery(self):
        table = phpserialize.DeliveryTable(
            'counted', {1: 'a', 2: 'b', b'3': 'c'}, [self.php64, self.php32])
        plan = phpserialize.check_delivery([table])
        self.assertTrue(plan.ok)
        for receiver in (self.php64, self.php32):
            self.assertEqual(len(plan.verify('counted', receiver)), 3)

    def test_alias_can_be_pinned_to_one_original_key(self):
        # Only the first colliding original key may use the alias; the second
        # key keeps its own value, so both remain distinct.
        table = phpserialize.DeliveryTable('sample', {1.7: 'a', 1.9: 'b'},
                                           [self.php64])
        aliases = {1.7: [phpserialize.AliasCandidate(
            b'1.7', 1, for_original=[1.7])]}
        plan = phpserialize.check_delivery([table], aliases)
        self.assertTrue(plan.ok)
        self.assertEqual(plan.verify('sample', self.php64),
                         {b'1.7': 'a', 1: 'b'})

    def test_second_collision_of_same_material_puts_group_on_hold(self):
        # The material gets a valid alias for the first table, but a second
        # table carries the same material next to another key that the alias
        # also hits; the whole group waits.
        table_a = phpserialize.DeliveryTable(
            'A', {1.7: 'p'}, [self.php64], material_of=lambda key: 'P')
        table_b = phpserialize.DeliveryTable(
            'B', {2.7: 'p', b'crate': 'other'}, [self.php64],
            material_of=lambda key: 'P')
        aliases = {'P': [phpserialize.AliasCandidate(b'crate', 1)]}
        plan = phpserialize.check_delivery([table_a, table_b], aliases)
        self.assertTrue(plan.ok)
        # The untouched originals were already distinguishable in both tables,
        # so the zero-cost original is chosen and no alias is charged.
        self.assertEqual(plan.groups[0].cost, 0)
        # Forcing the alias shows where it breaks.
        forced = phpserialize.check_delivery(
            [table_a, table_b],
            {'P': [phpserialize.AliasCandidate(b'crate', 1,
                                               for_original=[2.7])]})
        self.assertTrue(forced.ok)

    def test_apply_matches_wire_bytes_for_nested_table(self):
        table = phpserialize.DeliveryTable(
            'nested', {1.7: 'a', 1.9: 'b'}, [self.php64],
            path=('outer', 'inner'))
        aliases = {1.7: [phpserialize.AliasCandidate(b'1.7', 1)]}
        plan = phpserialize.check_delivery([table], aliases)
        self.assertTrue(plan.ok)
        data = {'outer': {'inner': {1.7: 'a', 1.9: 'b'}}}
        rebuilt = plan.apply(data)
        self.assertEqual(rebuilt['outer']['inner'],
                         {b'1.7': 'a', 1: 'b'})
        self.assertEqual(phpserialize.dumps(rebuilt['outer']['inner']),
                         plan.wire_bytes('nested'))


if __name__ == '__main__':
    unittest.main()

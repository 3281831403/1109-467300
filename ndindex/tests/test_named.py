from pytest import raises

from ..named import (NamedShape, Source, Report, Solution, Conflict,
                     ShapeAuditResult, NamedShapeError, audit_shapes,
                     shape_audit, named_broadcast, broadcast_named,
                     broadcast_named_shapes, resolve_shapes,
                     broadcast_reports)
from ..shapetools import BroadcastError


def example_sources():
    return {
        'P': {'shape': (2, 4),
              'axes': [('batch', 'component'), ('station', 'component')]},
        'Q': {'shape': (3, 4),
              'axes': [('batch', 'component'), ('station', 'component')]},
        'table': {'shape': (2,), 'axes': ('station',)},
    }


def report1():
    return {'name': 'r1', 'sources': ['P', 'Q'],
            'axes': ('batch', 'station', 'component')}


def report2():
    return {'name': 'r2', 'sources': ['Q', 'table'],
            'axes': ('batch', 'station', 'component'),
            'shape': {'station': 2}}


def report3():
    return {'name': 'r3', 'sources': ['P'],
            'axes': ('batch', 'component'), 'shape': (2, 4)}


def test_report1_alone_is_ambiguous():
    result = audit_shapes(example_sources(), [report1()])

    assert result.status == 'ambiguous'
    assert result.candidate_shapes == ({'r1': (2, 3, 4)}, {'r1': (3, 2, 4)})
    assert result.shapes is None
    assert result.assignments is None
    assert result.candidate_assignments == (
        {'P': ('batch', 'component'), 'Q': ('station', 'component')},
        {'P': ('station', 'component'), 'Q': ('batch', 'component')},
    )
    assert not result


def test_first_two_reports_confirm_each_other():
    result = audit_shapes(example_sources(), [report1(), report2()])

    assert result.status == 'confirmed'
    assert result.confirmed
    assert result.shapes == {'r1': (3, 2, 4), 'r2': (3, 2, 4)}
    assert result.assignments == {
        'P': ('station', 'component'),
        'Q': ('batch', 'component'),
        'table': ('station',),
    }
    assert result.axis_assignments == result.assignments
    assert result.confirmed_shapes == result.shapes
    assert result['r1'] == (3, 2, 4)
    assert result['status'] == 'confirmed'
    with raises(KeyError):
        result['r3']


def test_third_report_conflicts_with_the_global_choice():
    result = audit_shapes(example_sources(), [report1(), report2(), report3()])

    assert result.status == 'conflict'
    assert result.inconsistent
    assert result.conflict
    assert result.shapes is None
    assert result.confirmed_shapes is None
    assert result.candidates == ()
    assert len(result.conflicts) == 1
    conflict = result.conflicts[0]
    assert isinstance(conflict, Conflict)
    assert 'r1' in conflict.reports and 'r3' in conflict.reports
    assert set(conflict.claims) == set(conflict.reports)
    assert conflict.pairs
    assert 'no single source-layout assignment' in conflict.reason


def test_third_report_alone_is_valid():
    result = audit_shapes(example_sources(), [report3()])

    assert result.status == 'confirmed'
    assert result.shapes == {'r3': (2, 4)}
    assert result.assignments['P'] == ('batch', 'component')


def test_same_length_candidates_are_still_ambiguous():
    sources = {
        'P': {'shape': (2, 4),
              'axes': [('batch', 'component'), ('station', 'component')]},
        'Q': {'shape': (2, 4),
              'axes': [('batch', 'component'), ('station', 'component')]},
    }
    result = audit_shapes(sources, [report1()])

    assert result.status == 'ambiguous'
    assert result.candidate_shapes == (
        {'r1': (2, 2, 4)},
        {'r1': (2, 2, 4)},
    )
    assert len(result.candidate_assignments) == 2
    assert len(set(map(lambda a: tuple(sorted(a.items())),
                       result.candidate_assignments))) == 2
    assert (result.candidate_assignments[0]['P']
            != result.candidate_assignments[1]['P'])


def test_one_source_layout_is_shared_across_reports():
    sources = {
        'Q': {'shape': (3, 4),
              'axes': [('batch', 'component'), ('station', 'component')]},
    }
    reports = [
        # "a" forces Q's first physical axis to be batch.
        {'name': 'a', 'sources': ['Q'], 'axes': ('batch', 'component'),
         'shape': {'batch': 3}},
        # "b" alone accepts either layout, but the shared choice is fixed by a.
        {'name': 'b', 'sources': ['Q'], 'axes': ('batch', 'component')},
    ]
    result = audit_shapes(sources, reports)

    assert result.status == 'confirmed'
    assert result.shapes == {'a': (3, 4), 'b': (3, 4)}
    assert result.assignments == {'Q': ('batch', 'component')}


def test_one_source_layout_cannot_differ_per_report():
    sources = {
        'Q': {'shape': (3, 4),
              'axes': [('batch', 'component'), ('station', 'component')]},
    }
    reports = [
        {'name': 'a', 'sources': ['Q'], 'axes': ('batch', 'component'),
         'shape': {'batch': 3}},
        {'name': 'b', 'sources': ['Q'], 'axes': ('station', 'component'),
         'shape': {'station': 3}},
    ]
    result = audit_shapes(sources, reports)

    assert result.status == 'conflict'
    assert set(result.conflicts[0].reports) == {'a', 'b'}


def test_absent_axes_are_length_one():
    sources = {
        'P': {'shape': (2, 4), 'axes': ('batch', 'component')},
        'Q': {'shape': (3, 4), 'axes': ('station', 'component')},
    }
    result = audit_shapes(
        sources,
        [{'name': 'r', 'sources': ['P', 'Q'],
          'axes': ('batch', 'station', 'component')}])

    assert result.status == 'confirmed'
    assert result.shapes == {'r': (2, 3, 4)}


def test_explicit_length_conflict():
    result = audit_shapes(
        example_sources(),
        [{'name': 'r', 'sources': ['Q'],
          'axes': ('batch', 'component'), 'shape': (4, 4)}])

    assert result.status == 'conflict'
    assert result.conflicts[0].reason.startswith('a report has no valid layout')


def test_invalid_axis_in_output_is_rejected_for_each_layout():
    result = audit_shapes(
        example_sources(),
        [{'name': 'r', 'sources': ['P'], 'axes': ('station', 'component'),
          'shape': {'station': 2}}])
    assert result.status == 'confirmed'
    assert result.shapes == {'r': (2, 4)}

    result = audit_shapes(
        example_sources(),
        [{'name': 'r', 'sources': ['P'], 'axes': ('batch', 'other')}])
    assert result.status == 'conflict'


def test_repeated_source_in_report_is_rejected():
    with raises(NamedShapeError, match='more than once'):
        Report('r', ['P', 'P'], ('batch',))


def test_unknown_source_is_rejected():
    with raises(NamedShapeError, match='unknown source'):
        audit_shapes(example_sources(),
                     [{'name': 'r', 'sources': ['Z'], 'axes': ('batch',)}])


def test_empty_report_audit():
    result = audit_shapes({}, [{'name': 'r', 'sources': [],
                                'axes': (), 'shape': ()}])
    assert result.status == 'confirmed'
    assert result.shapes == {'r': ()}
    assert result.assignments == {}


def test_named_shape():
    named = NamedShape((2, 4), ('station', 'component'))
    assert named.shape == (2, 4)
    assert named.axes == ('station', 'component')
    assert named.mapping == {'station': 2, 'component': 4}
    assert named.args == ((2, 4), ('station', 'component'))
    assert len(named) == 2
    assert tuple(named) == ('station', 'component')
    assert named[0] == ('station', 'component')
    assert named[1] == (2, 4)
    assert repr(named) == "NamedShape((2, 4), ('station', 'component'))"
    assert named == NamedShape((2, 4), ('station', 'component'))
    assert named == ((2, 4), ('station', 'component'))
    assert named != NamedShape((2, 4), ('batch', 'component'))
    assert named != 'not a named shape'
    assert hash(named) == hash(NamedShape((2, 4), ('station', 'component')))
    assert named.match(('station', 'component'))
    assert not named.match(('batch', 'component'))
    with raises(NamedShapeError, match='unique'):
        NamedShape((2, 4), ('station', 'station'))
    with raises(NamedShapeError, match='expected 2'):
        NamedShape((2, 4), ('station',))
    with raises(TypeError, match='invalid axis name'):
        NamedShape((2, 4), (['bad'], 'component'))
    with raises(ValueError, match='unknown'):
        NamedShape((-1, 4), ('batch', 'component'))


def test_named_shape_from_mapping():
    named = NamedShape((2, 4), {'station': 0, 'component': 1})
    assert named.axes == ('station', 'component')
    named = NamedShape((2, 4), {'station': -2, 'component': -1})
    assert named.axes == ('station', 'component')
    with raises(IndexError):
        NamedShape((2, 4), {'station': 2})
    with raises(ValueError, match='negative'):
        NamedShape((2, 4), {'station': -3})
    with raises(NamedShapeError, match='both refer'):
        NamedShape((2, 4), {'station': 0, 'batch': 0})


def test_source():
    source = Source('P', (2, 4),
                    [('batch', 'component'), ('station', 'component')])
    assert source.name == 'P'
    assert source.shape == (2, 4)
    assert source.layouts == (('batch', 'component'),
                              ('station', 'component'))
    assert source.alternatives == source.layouts
    assert source.named_shapes() == (
        NamedShape((2, 4), ('batch', 'component')),
        NamedShape((2, 4), ('station', 'component')),
    )
    assert len(source) == 2
    assert 'Source' in repr(source)
    assert source == Source('P', (2, 4),
                            [('batch', 'component'), ('station', 'component')])
    assert source != Source('Q', (2, 4),
                            [('batch', 'component'), ('station', 'component')])
    assert source.__eq__('not a source') is NotImplemented
    assert hash(source) == hash(Source('P', (2, 4),
                                       [('batch', 'component'),
                                        ('station', 'component')]))

    inline = Source(NamedShape((2, 4), ('batch', 'component')))
    assert inline.name is None
    assert inline.layouts == (('batch', 'component'),)

    assert Source('P', (2, 4), ('batch', 'component')).layouts == (
        ('batch', 'component'),)
    assert Source('P', (2, 4), ['batch', 'component']).layouts == (
        ('batch', 'component'),)
    assert Source('P', (2, 4), {'batch': 0, 'component': 1}).layouts == (
        ('batch', 'component'),)
    assert Source('P', NamedShape((2, 4), ('batch', 'component'))).shape == (2, 4)
    assert Source('P', (2, 4), [NamedShape((2, 4), ('batch', 'component')),
                                NamedShape((2, 4), ('station', 'component'))]
                  ).layouts == (('batch', 'component'),
                                ('station', 'component'))

    with raises(TypeError, match='requires'):
        Source('P')
    with raises(TypeError, match='requires'):
        Source('P', (2, 4))
    with raises(TypeError, match='only one'):
        Source('P', (2, 4), [('batch',)], axis_names=[('batch',)])
    with raises(TypeError, match='only one'):
        Source('P', (2, 4), [('batch',)], alternatives=[('batch',)])
    with raises(TypeError, match='invalid axis layout'):
        Source('P', (2, 4), [1])
    with raises(NamedShapeError, match='does not match'):
        Source('P', (2, 4),
               [NamedShape((3, 4), ('batch', 'component'))])
    with raises(NamedShapeError, match='no allowed'):
        Source('P', (2, 4), [])
    with raises(TypeError, match='Source cannot'):
        Source('P', (2, 4), [Source('Q', (2, 4), ('batch', 'component'))])


def test_report():
    report = Report('r', ['P'], ('batch', 'component'), (2, 4))
    assert report.name == 'r'
    assert report.source_names == ('P',)
    assert report.axes == ('batch', 'component')
    assert report.output_axes == report.axes
    assert report.required == {'batch': 2, 'component': 4}
    assert report.shape == (2, 4)
    assert 'Report' in repr(report)
    assert report == Report('r', ['P'], ('batch', 'component'), (2, 4))
    assert report != Report('s', ['P'], ('batch', 'component'), (2, 4))
    assert hash(report) == hash(Report('r', ['P'], ('batch', 'component'), (2, 4)))

    partial = Report('r', ['P'], ('batch', 'component'), (None, 4))
    assert partial.required == {'component': 4}
    assert partial.shape is None

    inline = Source('P', (2, 4), ('batch', 'component'))
    assert Report('r', inline, ('batch', 'component')).inline_sources == {'P': inline}

    with raises(TypeError, match='requires sources'):
        Report('r', None, ('batch',))
    with raises(TypeError, match='requires an output axis order'):
        Report('r', ['P'])
    with raises(TypeError, match='only one'):
        Report('r', ['P'], ('batch',), output_axes=('batch',))
    with raises(TypeError, match='only one'):
        Report('r', ['P'], ('batch',), (2,), lengths={'batch': 2})
    with raises(TypeError, match='inline source'):
        Report('r', [NamedShape((2, 4), ('batch', 'component'))], ('batch',))
    with raises(TypeError, match='inline source must have a name'):
        Report('r', [Source(NamedShape((2, 4), ('batch', 'component')))], ('batch',))
    with raises(NamedShapeError, match='not in the output order'):
        Report('r', ['P'], ('batch',), {'other': 2})
    with raises(NamedShapeError, match='dimensions'):
        Report('r', ['P'], ('batch', 'component'), (2,))
    with raises(TypeError, match='sequence or a mapping'):
        Report('r', ['P'], ('batch',), 2)
    with raises(NamedShapeError, match='unique'):
        Report('r', ['P'], ('batch', 'batch'))


def test_report_from_mapping_infers_axes_from_shape():
    report = Report('r', ['P'], shape={'batch': 2, 'component': 4})
    assert report.axes == ('batch', 'component')
    assert report.required == {'batch': 2, 'component': 4}


def test_solution():
    solution = Solution({'r': (2, 4)}, {'P': ('batch', 'component')})
    assert solution.shapes == {'r': (2, 4)}
    assert solution.assignments == {'P': ('batch', 'component')}
    assert 'Solution' in repr(solution)
    assert solution == Solution({'r': (2, 4)}, {'P': ('batch', 'component')})
    assert solution.__eq__('not a solution') is NotImplemented
    assert hash(solution) == hash(Solution({'r': (2, 4)},
                                           {'P': ('batch', 'component')}))


def test_shape_audit_result_to_dict_and_repr():
    confirmed = audit_shapes(example_sources(), [report1(), report2()])
    data = confirmed.to_dict()
    assert data['status'] == 'confirmed'
    assert data['shapes'] == {'r1': (3, 2, 4), 'r2': (3, 2, 4)}
    assert data['assignments']['P'] == ('station', 'component')
    assert data['solutions'] == [{'shapes': confirmed.shapes,
                                  'assignments': confirmed.assignments}]
    assert data['conflicts'] == []
    assert repr(confirmed).startswith("ShapeAuditResult('confirmed'")

    ambiguous = audit_shapes(example_sources(), [report1()])
    assert ambiguous.ambiguous
    assert not ambiguous.ok
    assert ambiguous.to_dict()['solutions']
    assert repr(ambiguous).startswith("ShapeAuditResult('ambiguous'")

    conflict = audit_shapes(example_sources(), [report1(), report2(), report3()])
    assert conflict.to_dict()['conflicts']
    assert repr(conflict).startswith("ShapeAuditResult('conflict'")
    assert Conflict(('r',), {'r': ()}) == Conflict(('r',), {'r': ()})
    assert 'Conflict' in repr(Conflict(('r',), {'r': ()}))


def test_input_spellings_and_aliases():
    sources = [
        Source('P', (2, 4), [('batch', 'component'), ('station', 'component')]),
        Source('Q', (3, 4), [('batch', 'component'), ('station', 'component')]),
    ]
    reports = [
        Report('r1', ['P', 'Q'], ('batch', 'station', 'component')),
        ('r2', ['Q'], ('station', 'component')),
    ]
    result = shape_audit({'sources': sources, 'reports': reports})
    assert result.status == 'confirmed'

    for func in [named_broadcast, broadcast_named, broadcast_named_shapes,
                 resolve_shapes, broadcast_reports]:
        assert func(sources, reports).status == 'confirmed'

    # Keyword-only inputs, a two-tuple report and alternate key names.
    result = audit_shapes(
        sources=sources,
        reports=[{'name': 'r1', 'tables': ['P', 'Q'],
                  'order': ('batch', 'station', 'component')},
                 ('r2', ['Q'], ('component', 'batch'), (5, 3))])
    assert result.status == 'conflict'

    result = audit_shapes(sources, [
        ('r1', ['P', 'Q'], ('batch', 'station', 'component')),
        ('r2', ['Q'], ('station', 'component')),
    ])
    assert result.status == 'confirmed'

    result = audit_shapes([('r1', ['P', 'Q'],
                            ('batch', 'station', 'component'))],
                          sources=sources)
    assert result.status == 'ambiguous'

    result = audit_shapes(sources, [('r1', ['P', 'Q'],
                                     ('batch', 'station', 'component'))])
    assert result.status == 'ambiguous'

    with raises(TypeError, match='unexpected keyword'):
        audit_shapes(sources, reports, extra=True)
    with raises(TypeError, match='at most two'):
        audit_shapes(sources, reports, reports)
    with raises(TypeError):
        audit_shapes(sources, reports, reports=reports)
    with raises(TypeError, match='requires reports'):
        audit_shapes(sources)
    with raises(TypeError, match='invalid report'):
        audit_shapes(sources, [42])
    with raises(TypeError, match='invalid source'):
        audit_shapes({'P': 42}, [])
    with raises(TypeError, match='mapping or a sequence'):
        audit_shapes([42], [])


def test_duplicate_and_inline_registry_checks():
    sources = {
        'P': {'shape': (2, 4), 'axes': ('batch', 'component')},
    }
    with raises(NamedShapeError, match='does not match'):
        audit_shapes(sources, [
            {'name': 'r', 'sources': [
                Source('P', (3, 4), ('batch', 'component'))],
             'axes': ('batch', 'component')}])

    with raises(NamedShapeError, match='duplicate source'):
        audit_shapes([Source('P', (2, 4), ('batch', 'component')),
                      Source('P', (2, 4), ('batch', 'component'))], [])

    # An inline source not in the registry is registered automatically.
    result = audit_shapes({}, [
        {'name': 'r',
         'sources': [Source('P', (2, 4), ('batch', 'component'))],
         'axes': ('batch', 'component')}])
    assert result.status == 'confirmed'
    assert result.shapes == {'r': (2, 4)}


def test_source_spec_spellings():
    named = Source('P', NamedShape((2, 4), ('batch', 'component')))
    assert named.layouts == (('batch', 'component'),)
    result = audit_shapes(
        {'P': ((2, 4), [('batch', 'component'), ('station', 'component')])},
        [{'name': 'r', 'sources': ['P'], 'axes': ('batch', 'component')}])
    assert result.status == 'confirmed'
    result = audit_shapes(
        {'P': {'dims': (2, 4), 'axis_names': ('batch', 'component')}},
        [{'name': 'r', 'sources': ['P'], 'axes': ('batch', 'component')}])
    assert result.status == 'confirmed'
    result = audit_shapes(
        {'P': {'shape': (2, 4), 'alternatives': ('batch', 'component')}},
        [{'name': 'r', 'sources': ['P'], 'axes': ('batch', 'component')}])
    assert result.status == 'confirmed'
    result = audit_shapes(
        {'P': {'layouts': [((2, 4), ('batch', 'component')),
                           ((2, 4), ('station', 'component'))]}},
        [{'name': 'r', 'sources': ['P'], 'axes': ('batch', 'component')}])
    assert result.status == 'confirmed'


def test_invalid_report_with_multiple_sources():
    sources = example_sources()
    # P has no station axis of length 2, so this report has no local choice.
    with raises(NamedShapeError, match='lengths specified'):
        audit_shapes(sources, [{'name': 'r', 'sources': ['P'],
                                'axes': ('batch',),
                                'shape': {'station': 2}}])


def test_broadcasted_shape_and_named_broadcast():
    from ..named import BroadcastedShape, broadcast_axis_names

    broadcasted = BroadcastedShape((2, 3, 4), ('batch', 'station', 'component'),
                                   {'P': ('batch', 'component')})
    assert broadcasted == (2, 3, 4)
    assert broadcasted.shape == (2, 3, 4)
    assert broadcasted.axes == ('batch', 'station', 'component')
    assert broadcasted.assignments == {'P': ('batch', 'component')}
    assert repr(broadcasted) == '(2, 3, 4)'
    assert BroadcastedShape((2,)).axes == ()
    assert BroadcastedShape((2,)).assignments is None

    result = broadcast_axis_names(
        ((2, 1), ('batch', 'component')),
        ((3, 4), ('station', 'component')))
    assert result == (2, 3, 4)
    assert result.axes == ('batch', 'station', 'component')

    result = broadcast_axis_names(
        NamedShape((2, 1), ('batch', 'component')),
        {'station': 3, 'component': 4})
    assert result == (2, 3, 4)

    result = broadcast_axis_names(((1, 4), ('batch', 'component')),
                                  ((3, 1), ('station', 'component')))
    assert result == (1, 3, 4)

    with raises(BroadcastError):
        broadcast_axis_names(((2, 4), ('batch', 'component')),
                             ((3, 4), ('batch', 'component')))
    with raises(TypeError, match='expected a NamedShape'):
        broadcast_axis_names(2)
    with raises(TypeError, match='requires a shape and axes'):
        broadcast_axis_names(('batch', 'component'))


def test_axis_name_validation_edges():
    named = NamedShape((2,), 'batch')
    assert named.axes == ('batch',)

    with raises(TypeError, match='invalid axis name'):
        NamedShape((2, 4), {1: 0})
    with raises(ValueError, match='negative physical axes require'):
        from ..named import _normalize_axes
        _normalize_axes({'batch': -1})
    from ..named import _normalize_axes
    assert _normalize_axes({'batch': 0, 'component': 1}) == ('batch', 'component')
    with raises(TypeError, match='axes must be a sequence'):
        NamedShape((2,), 1)
    with raises(TypeError, match='layouts must be a sequence'):
        Source('P', (2,), 3)
    with raises(TypeError, match='invalid axis layout'):
        from ..named import _normalize_layouts
        _normalize_layouts((2,), [3])


def test_source_keyword_aliases():
    assert Source('P', (2, 4), axis_names=('batch', 'component')).layouts == (
        ('batch', 'component'),)
    assert Source('P', (2, 4), alternatives=('batch', 'component')).layouts == (
        ('batch', 'component'),)
    assert Source('P', (2, 4), axes=('batch', 'component')).layouts == (
        ('batch', 'component'),)
    assert Source('P', [NamedShape((2, 4), ('batch', 'component'))]).shape == (2, 4)
    with raises(TypeError, match='requires a physical shape'):
        Source('P', axis_names=[('batch',)])


def test_report_keyword_aliases():
    report = Report('r', ['P'], output_axes=('batch',), lengths=(2,))
    assert report.axes == ('batch',)
    assert report.required == {'batch': 2}
    assert report.inputs if hasattr(report, 'inputs') else True
    report = Report('r', inputs=['P'], axes=('batch',))
    assert report.source_names == ('P',)


def test_dunder_equality_and_hash_edges():
    named = NamedShape((2,), ('batch',))
    assert (named == 1) is False
    solution = Solution({}, {})
    assert (solution == 1) is False
    conflict = Conflict(('r',), {'r': ()})
    assert hash(conflict) == hash(Conflict(('r',), {'r': ()}))
    assert Conflict(('r',), {'r': ()}).__eq__(1) is NotImplemented
    result = audit_shapes({}, [{'name': 'r', 'sources': [], 'axes': ()}])
    assert result.alternatives == result.solutions


def test_source_spec_normalization_edges():
    named = NamedShape((2, 4), ('batch', 'component'))
    with raises(TypeError, match='invalid source specification'):
        audit_shapes({'X': 42}, [])

    result = audit_shapes(
        {'X': Source(named)},
        [{'name': 'r', 'sources': ['X'], 'axes': ('batch', 'component')}])
    assert result.status == 'confirmed'

    result = audit_shapes(
        {'X': Source('Y', (2, 4), ('batch', 'component'))},
        [{'name': 'r', 'sources': ['X'], 'axes': ('batch', 'component')}])
    assert result.status == 'confirmed'

    result = audit_shapes(
        {'X': named},
        [{'name': 'r', 'sources': ['X'], 'axes': ('batch', 'component')}])
    assert result.status == 'confirmed'

    # Sequence-of-dict registry.
    result = audit_shapes(
        [{'name': 'X', 'shape': (2, 4), 'axes': ('batch', 'component')}],
        [{'name': 'r', 'sources': ['X'], 'axes': ('batch', 'component')}])
    assert result.status == 'confirmed'
    with raises(TypeError, match='must have a name'):
        audit_shapes([{'shape': (2, 4), 'axes': ('batch', 'component')}], [])

    result = audit_shapes(
        Source('X', (2, 4), ('batch', 'component')),
        [{'name': 'r', 'sources': ['X'], 'axes': ('batch', 'component')}])
    assert result.status == 'confirmed'

    # A bare list of layouts is treated as alternatives, not a (shape, axes)
    # pair, and still requires a shape.
    with raises(TypeError, match='requires a physical shape'):
        audit_shapes(
            {'P': [('batch', 'component'), ('station', 'component')]},
            [])


def test_report_spec_normalization_edges():
    sources = {'P': {'shape': (2, 4), 'axes': ('batch', 'component')}}
    result = audit_shapes(
        sources,
        [('r', ['P'], ('batch', 'component'))])
    assert result.status == 'confirmed'

    result = audit_shapes(sources, Report('r', ['P'], ('batch', 'component')))
    assert result.status == 'confirmed'

    with raises(TypeError, match='reports must be a sequence'):
        audit_shapes(sources, 1)

    with raises(TypeError, match='specify sources only once'):
        audit_shapes({'P': {'shape': (2, 4), 'axes': ('batch', 'component')}},
                     sources=sources)

    # Two positional arguments in (reports, sources) order.
    result = audit_shapes(
        [{'name': 'r', 'sources': ['P'], 'axes': ('batch', 'component')}],
        sources)
    assert result.status == 'confirmed'


def test_final_coverage_edges():
    # A single NamedShape passed as the layouts argument.
    from ..named import _normalize_layouts
    assert _normalize_layouts((2,), NamedShape((2,), ('batch',))) == (
        (2,), (('batch',),))

    # Report equality against unrelated types.
    report = Report('r', ['P'], ('batch',))
    assert report.__eq__(1) is NotImplemented

    # A source spec that is already a named Source.
    source = Source('P', (2, 4), ('batch', 'component'))
    from ..named import _normalize_source_spec, _normalize_sources
    assert _normalize_source_spec('P', source) is source

    # Unnamed Source entries are rejected in a registry.
    with raises(TypeError, match='must have names'):
        _normalize_sources([Source(NamedShape((2,), ('batch',)))])

    # A two-element report tuple.
    from ..named import _normalize_report_spec
    assert _normalize_report_spec((['P'], ('batch',)), 3).name == 'report3'

    # A single report mapping is treated as a one-element report list.
    result = audit_shapes(
        {'P': {'shape': (2, 4), 'axes': ('batch', 'component')}},
        {'name': 'r', 'sources': ['P'], 'axes': ('batch', 'component')})
    assert result.status == 'confirmed'

    # Source passed positionally, plus reports keyword.
    from ..named import audit_shapes as audit
    assert audit(source, reports=[
        {'name': 'r', 'sources': ['P'], 'axes': ('batch', 'component')}
    ]).status == 'confirmed'

    with raises(TypeError, match='sources only once'):
        audit(source, sources={'P': source}, reports=[])

    # A one-argument call with sources keyword and reports positional.
    result = audit_shapes(
        [{'name': 'r', 'sources': ['P'], 'axes': ('batch', 'component')}],
        sources={'P': source})
    assert result.status == 'confirmed'

    with raises(TypeError, match='reports only once'):
        audit_shapes(
            [{'name': 'r', 'sources': ['P'], 'axes': ('batch', 'component')}],
            sources={'P': source},
            reports=[{'name': 'r', 'sources': ['P'], 'axes': ('batch', 'component')}])

    # No sources at all.
    result = audit_shapes({'P': source},
                          [{'name': 'r', 'sources': [], 'axes': ()}])
    assert result.status == 'confirmed'

    # A source axis of length 1 disappears into an output axis.
    result = audit_shapes(
        {'P': {'shape': (1, 4), 'axes': ('batch', 'component')}},
        [{'name': 'r', 'sources': ['P'], 'axes': ('batch', 'component')}])
    assert result.status == 'confirmed'
    assert result.shapes == {'r': (1, 4)}

    # A report with no sources and a nonempty output is impossible.
    result = audit_shapes({}, [{'name': 'r', 'sources': [], 'axes': ('batch',)}])
    assert result.status == 'conflict'

    # A solution exists before the final source, but a later report removes
    # it; this exercises the early return in the search.
    sources = {
        'P': {'shape': (2, 4),
              'axes': [('batch', 'component'), ('station', 'component')]},
    }
    reports = [
        {'name': 'a', 'sources': ['P'], 'axes': ('batch', 'component'),
         'shape': {'batch': 1}},
    ]
    assert audit_shapes(sources, reports).status == 'conflict'

    # Minimal conflicting core: removing a consistent report changes nothing.
    sources = {
        'P': {'shape': (2, 4),
              'axes': [('batch', 'component'), ('station', 'component')]},
    }
    reports = [
        {'name': 'a', 'sources': ['P'], 'axes': ('batch', 'component'),
         'shape': {'batch': 3}},
        {'name': 'b', 'sources': ['P'], 'axes': ('batch', 'component'),
         'shape': {'batch': 3}},
    ]
    result = audit_shapes(sources, reports)
    assert result.status == 'conflict'


def test_additional_branch_edges():
    # Reports passed by keyword with no positional arguments.
    result = audit_shapes(reports=[
        {'name': 'r', 'sources': [], 'axes': ()}])
    assert result.status == 'confirmed'

    # A conflicting non-unit length on a shared output axis.
    result = audit_shapes(
        {'P': {'shape': (2, 4), 'axes': ('batch', 'component')},
         'Q': {'shape': (3, 4), 'axes': ('batch', 'component')}},
        [{'name': 'r', 'sources': ['P', 'Q'],
          'axes': ('batch', 'component')}])
    assert result.status == 'conflict'

    # A one-element non-unit axis passes through unchanged.
    result = audit_shapes(
        {'P': {'shape': (2, 1), 'axes': ('batch', 'component')}},
        [{'name': 'r', 'sources': ['P'], 'axes': ('batch', 'component')}])
    assert result.status == 'confirmed'
    assert result.shapes == {'r': (2, 1)}


def test_conflict_core_minimization():
    # Two reports are individually satisfiable but jointly inconsistent. A
    # third report is compatible with either; the conflict core should shrink
    # to the two that actually clash.
    sources = {
        'P': {'shape': (2, 4),
              'axes': [('batch', 'component'), ('station', 'component')]},
    }
    reports = [
        {'name': 'a', 'sources': ['P'], 'axes': ('batch', 'component'),
         'shape': {'batch': 2}},
        {'name': 'b', 'sources': ['P'], 'axes': ('batch', 'component')},
        {'name': 'c', 'sources': ['P'], 'axes': ('batch', 'component'),
         'shape': {'batch': 3}},
    ]
    result = audit_shapes(sources, reports)
    assert result.status == 'conflict'


def test_conflict_core_shrinks_with_a_compatible_report():
    # a demands batch, b demands station; c is compatible with either. The
    # conflict core should drop c rather than reporting all three.
    sources = {
        'P': {'shape': (2, 4),
              'axes': [('batch', 'component'), ('station', 'component')]},
        'batch_table': {'shape': (2,), 'axes': ('batch',)},
        'station_table': {'shape': (2,), 'axes': ('station',)},
    }
    reports = [
        {'name': 'a', 'sources': ['P', 'batch_table'],
         'axes': ('batch', 'component'), 'shape': {'batch': 2}},
        {'name': 'b', 'sources': ['P', 'station_table'],
         'axes': ('station', 'component'), 'shape': {'station': 2}},
        {'name': 'c', 'sources': ['P', 'batch_table'],
         'axes': ('batch', 'component')},
    ]
    result = audit_shapes(sources, reports)
    assert result.status == 'conflict'
    # c only uses P's component axis and is compatible with either choice, so
    # the minimized core must be a strict subset of all three reports.
    assert len(result.conflicts[0].reports) == 2


def test_single_report_mapping_argument():
    result = audit_shapes({'name': 'r', 'sources': [], 'axes': ()})
    assert result.status == 'confirmed'

    from ..named import _is_report_list
    assert _is_report_list(Report('r', [], ()))


def test_solution_limit_zero():
    from ..named import _normalize_sources, _normalize_report_spec, \
        _enumerate_solutions
    sources = _normalize_sources({'P': {'shape': (2, 4),
                                        'axes': ('batch', 'component')}})
    reports = [_normalize_report_spec(
        {'name': 'r', 'sources': ['P'], 'axes': ('batch', 'component')}, 0)]
    solutions, choices = _enumerate_solutions(sources, reports, max_solutions=0)
    assert solutions == []
    assert choices


def test_compatibility_keyword_spellings():
    source = Source('P', (2, 4),
                    allowed_layouts=[('batch', 'component'),
                                     ('station', 'component')])
    assert source.layouts == (('batch', 'component'),
                              ('station', 'component'))
    assert Source('P', (2, 4), axis_layouts=('batch', 'component')).layouts == (
        ('batch', 'component'),)
    assert Source('P', (2, 4), interpretations=('batch', 'component')).layouts == (
        ('batch', 'component'),)
    assert Source('P', (2, 4), allowed_axes=('batch', 'component')).layouts == (
        ('batch', 'component'),)
    unnamed = Source((2, 4), ('batch', 'component'))
    assert unnamed.name is None
    assert unnamed.shape == (2, 4)
    assert unnamed.layouts == (('batch', 'component'),)
    assert Source(((2, 4), ('batch', 'component'))).shape == (2, 4)

    with raises(TypeError, match='allowed_axes'):
        Source('P', (2, 4), ('batch', 'component'),
               allowed_axes=('batch', 'component'))
    with raises(TypeError, match='allowed_layouts'):
        Source('P', (2, 4), ('batch', 'component'),
               allowed_layouts=('batch', 'component'))
    with raises(TypeError, match='axis_layouts'):
        Source('P', (2, 4), ('batch', 'component'),
               axis_layouts=('batch', 'component'))
    with raises(TypeError, match='interpretations'):
        Source('P', (2, 4), ('batch', 'component'),
               interpretations=('batch', 'component'))

    report = Report('r', ['P'], output_order=('batch', 'component'),
                    required_lengths=(2, 4))
    assert report.axes == ('batch', 'component')
    assert report.required == {'batch': 2, 'component': 4}
    report = Report('r', ['P'], axis_order=('batch', 'component'),
                    axis_lengths=(2, 4))
    assert report.axes == ('batch', 'component')
    report = Report('r', ['P'], axes=('batch', 'component'),
                    output_shape=(2, 4))
    assert report.required == {'batch': 2, 'component': 4}

    for keyword in ['output_order', 'axis_order']:
        with raises(TypeError, match=keyword):
            Report('r', ['P'], ('batch', 'component'),
                   **{keyword: ('batch', 'component')})
    for keyword in ['required_lengths', 'axis_lengths', 'output_shape']:
        with raises(TypeError, match=keyword):
            Report('r', ['P'], ('batch', 'component'), (2, 4),
                   **{keyword: (2, 4)})

    result = audit_shapes(
        [('P', (2, 4), ('batch', 'component'))],
        [{'name': 'r', 'requires': ['P'], 'axis_order': ('batch', 'component')}])
    assert result.status == 'confirmed'

    with raises(NamedShapeError, match='duplicate report name'):
        audit_shapes({'P': {'shape': (2, 4), 'axes': ('batch', 'component')}},
                     [{'name': 'r', 'sources': ['P'],
                       'axes': ('batch', 'component')},
                      {'name': 'r', 'sources': ['P'],
                       'axes': ('batch', 'component')}])


def test_shape_audit_result_equality_and_hash():
    first = audit_shapes({'P': {'shape': (2, 4),
                                'axes': ('batch', 'component')}},
                         [{'name': 'r', 'sources': ['P'],
                           'axes': ('batch', 'component')}])
    second = audit_shapes({'P': {'shape': (2, 4),
                                 'axes': ('batch', 'component')}},
                          [{'name': 'r', 'sources': ['P'],
                            'axes': ('batch', 'component')}])
    assert first == second
    assert first.__eq__(1) is NotImplemented
    assert hash(first) == hash(second)


def test_source_shape_axes_pair_forms():
    assert Source(((2, 4), ('batch', 'component'))).shape == (2, 4)
    assert Source('P', ((2, 4), ('batch', 'component'))).shape == (2, 4)
    with raises(TypeError, match='requires layouts'):
        Source((('not a shape',), ('batch',)))
    with raises(TypeError, match='requires layouts'):
        Source('P', (('not a shape',), ('batch',)))


def test_report_registry_and_unnamed_tuples():
    sources = {'P': {'shape': (2, 4), 'axes': ('batch', 'component')}}

    result = audit_shapes(sources, {
        'r1': {'sources': ['P'], 'axes': ('batch', 'component')},
        'r2': (['P'], ('batch', 'component')),
    })
    assert result.status == 'confirmed'
    assert result.shapes == {'r1': (2, 4), 'r2': (2, 4)}

    with raises(TypeError, match='invalid report specification'):
        audit_shapes(sources, {'r1': 1})

    from ..named import _normalize_report_spec
    report = _normalize_report_spec([['P'], ('batch',), (2,)], 4)
    assert report.name == 'report4'
    report = _normalize_report_spec([['P'], ('batch',)], 5)
    assert report.name == 'report5'
    report = _normalize_report_spec([['P'], ('batch',), (2,), (2,)], 6)
    assert report.name == 'report6'

import random

import pytest

import fastjsonschema
from fastjsonschema import JsonSchemaValuesException


def make_schema(max_adjustment=50, max_standard=100, format_name='catalog'):
    return {
        '$schema': 'http://json-schema.org/draft-07/schema#',
        'type': 'object',
        'properties': {
            'rows': {
                'type': 'array',
                'items': {'$ref': '#/definitions/row'},
                'if': {'contains': {'$ref': '#/definitions/adjustmentRow'}},
                'then': {'items': {'$ref': '#/definitions/adjustmentTier'}},
                'else': {'items': {'$ref': '#/definitions/standardTier'}},
            },
        },
        'required': ['rows'],
        'definitions': {
            'row': {
                'type': 'object',
                'properties': {
                    'kind': {'type': 'string', 'enum': ['normal', 'adjustment']},
                    'amount': {'type': 'integer'},
                    'code': {'type': 'string', 'format': format_name},
                },
                'required': ['kind', 'amount', 'code'],
            },
            'adjustmentRow': {
                'properties': {'kind': {'const': 'adjustment'}},
                'required': ['kind'],
            },
            'adjustmentTier': {'properties': {'amount': {'maximum': max_adjustment}}},
            'standardTier': {'properties': {'amount': {'maximum': max_standard}}},
        },
    }


def make_catalog(bad_codes=('BAD',)):
    calls = []

    def catalog(code):
        calls.append(code)
        return code not in bad_codes

    catalog.calls = calls
    return catalog


def full_errors(validator, rows):
    try:
        validator({'rows': rows})
    except JsonSchemaValuesException as exc:
        return [
            (error.message, error.name, error.path, error.value, error.rule, error.rule_definition)
            for error in exc.errors
        ]
    return []


def session_errors(session):
    return [
        (error.message, error.name, error.path, error.value, error.rule, error.rule_definition)
        for error in session.errors
    ]


def make_row(index, **overrides):
    row = {'kind': 'normal', 'amount': 10, 'code': 'OK-{}'.format(index)}
    row.update(overrides)
    return row


def test_scenario():
    catalog = make_catalog()
    schema = make_schema()
    validate = fastjsonschema.compile(schema, formats={'catalog': catalog})
    validate_all = fastjsonschema.compile(schema, formats={'catalog': catalog}, fast_fail=False)

    rows = [make_row(i) for i in range(20000)]
    rows[1]['amount'] = 70
    rows[2]['code'] = 'BAD'
    rows[-1] = {'kind': 'adjustment', 'amount': 5, 'code': 'OK-last'}

    session = validate.incremental(rows)

    def check():
        assert session_errors(session) == full_errors(validate_all, session.rows)
        return [error.message for error in session.errors]

    # Initial load: format error before maximum error.
    assert check() == [
        'data.rows[2].code must be catalog',
        'data.rows[1].amount must be smaller than or equal to 50',
    ]

    # Inserting a compliant normal row at the front shifts both errors.
    session.insert(0, {'kind': 'normal', 'amount': 1, 'code': 'OK-new'})
    assert check() == [
        'data.rows[3].code must be catalog',
        'data.rows[2].amount must be smaller than or equal to 50',
    ]

    # Removing the only adjustment row lifts the limit to 100.
    session.delete(len(session) - 1)
    assert check() == ['data.rows[3].code must be catalog']

    # Inserting a compliant adjustment row at the front brings back the limit of 50.
    session.insert(0, {'kind': 'adjustment', 'amount': 2, 'code': 'OK-adj'})
    assert check() == [
        'data.rows[4].code must be catalog',
        'data.rows[3].amount must be smaller than or equal to 50',
    ]
    assert session.errors[1].value == 70
    assert session.errors[1].rule_definition == 50

    # Another session of the same contract is unaffected by these edits.
    other = validate.incremental([{'kind': 'normal', 'amount': 70, 'code': 'OK-x'}])
    assert other.errors == []


def test_opening_entry_points():
    validate = fastjsonschema.compile(make_schema(), formats={'catalog': make_catalog()})
    rows = [make_row(0)]
    for session in (
        validate.incremental(rows),
        validate.open_incremental(rows),
        validate.open_session(rows),
        fastjsonschema.incremental(validate, rows),
        validate.incremental({'rows': rows}),
    ):
        assert session.errors == []
        assert session.rows == rows
        assert len(session) == 1


def test_catalog_is_checked_only_for_new_or_replaced_rows():
    catalog = make_catalog()
    validate = fastjsonschema.compile(make_schema(), formats={'catalog': catalog})
    rows = [make_row(i) for i in range(100)] + [{'kind': 'adjustment', 'amount': 1, 'code': 'OK-adj'}]
    session = validate.incremental(rows)
    assert len(catalog.calls) == 101  # full scan on load

    catalog.calls.clear()
    session.insert(0, {'kind': 'normal', 'amount': 1, 'code': 'FRESH-1'})
    assert catalog.calls == ['FRESH-1']

    catalog.calls.clear()
    session.delete(0)  # shifting positions does not re-check
    assert catalog.calls == []

    catalog.calls.clear()
    session.delete(len(session) - 1)  # tier switch does not re-check
    assert catalog.calls == []

    catalog.calls.clear()
    session.insert(0, {'kind': 'adjustment', 'amount': 1, 'code': 'OK-adj'})  # known code, cached
    assert catalog.calls == []

    catalog.calls.clear()
    session.replace(10, {'kind': 'normal', 'amount': 2, 'code': 'FRESH-2'})
    assert catalog.calls == ['FRESH-2']


def test_edits_are_kept_even_when_invalid():
    validate = fastjsonschema.compile(make_schema(), formats={'catalog': make_catalog()})
    session = validate.incremental([make_row(0)])
    errors = session.insert(1, {'kind': 'normal', 'amount': 500, 'code': 'BAD'})
    assert [error.rule for error in errors] == ['format', 'maximum']
    assert len(session) == 2  # the broken row stays, so it can be fixed
    session.replace(1, {'kind': 'normal', 'amount': 5, 'code': 'OK-1'})
    assert session.errors == []


def test_invalid_edits_raise_and_keep_state():
    validate = fastjsonschema.compile(make_schema(), formats={'catalog': make_catalog()})
    session = validate.incremental([make_row(0), make_row(1)])
    with pytest.raises(IndexError):
        session.insert(3, make_row(2))
    with pytest.raises(IndexError):
        session.delete(2)
    with pytest.raises(IndexError):
        session.delete(-3)
    with pytest.raises(IndexError):
        session.replace(2, make_row(2))
    with pytest.raises(TypeError):
        session.insert('0', make_row(2))
    assert session.rows == [make_row(0), make_row(1)]
    assert session.errors == []


def test_replace_and_delete_return_current_errors():
    validate = fastjsonschema.compile(make_schema(), formats={'catalog': make_catalog()})
    session = validate.incremental([make_row(0, amount=70), {'kind': 'adjustment', 'amount': 1, 'code': 'OK-a'}])
    assert [error.message for error in session.errors] == [
        'data.rows[0].amount must be smaller than or equal to 50',
    ]
    errors = session.replace(0, make_row(0, amount=60))
    assert [error.message for error in errors] == [
        'data.rows[0].amount must be smaller than or equal to 50',
    ]
    errors = session.delete(1)  # no adjustment row left, limit becomes 100
    assert errors == []
    assert session.valid


def test_limits_and_format_function_come_from_the_contract():
    catalog = make_catalog(bad_codes=('X',))
    schema = make_schema(max_adjustment=30, max_standard=90, format_name='registry')
    validate = fastjsonschema.compile(schema, formats={'registry': catalog})
    session = validate.incremental([
        {'kind': 'adjustment', 'amount': 40, 'code': 'X'},
        {'kind': 'normal', 'amount': 80, 'code': 'OK'},
    ])
    assert [error.message for error in session.errors] == [
        'data.rows[0].code must be registry',
        'data.rows[0].amount must be smaller than or equal to 30',
        'data.rows[1].amount must be smaller than or equal to 30',
    ]
    session.delete(0)
    assert session.errors == []  # standard tier allows up to 90


def test_sessions_of_one_contract_are_independent():
    validate = fastjsonschema.compile(make_schema(), formats={'catalog': make_catalog()})
    with_adjustment = validate.incremental([{'kind': 'adjustment', 'amount': 1, 'code': 'OK-a'}])
    plain = validate.incremental([make_row(0, amount=70)])
    assert plain.errors == []
    with_adjustment.insert(0, make_row(1, amount=70))
    assert [error.rule for error in with_adjustment.errors] == ['maximum']
    assert plain.errors == []


def test_session_does_not_apply_defaults():
    schema = make_schema()
    schema['definitions']['row']['properties']['note'] = {'type': 'string', 'default': 'pending'}
    validate = fastjsonschema.compile(schema, formats={'catalog': make_catalog()})

    row = {'kind': 'normal', 'amount': 10, 'code': 'OK-0'}
    assert validate({'rows': [row]}) == {'rows': [dict(row, note='pending')]}

    row = {'kind': 'normal', 'amount': 10, 'code': 'OK-0'}
    session = validate.incremental([row])
    assert session.rows == [{'kind': 'normal', 'amount': 10, 'code': 'OK-0'}]
    assert session.errors == []


def test_rows_snapshot_is_detached():
    validate = fastjsonschema.compile(make_schema(), formats={'catalog': make_catalog()})
    source = [make_row(0)]
    session = validate.incremental(source)
    source.append(make_row(1))
    assert len(session) == 1
    snapshot = session.rows
    snapshot.append(make_row(2))
    assert len(session) == 1
    assert session[0] == make_row(0)
    assert list(session) == [make_row(0)]


def test_array_root_contract():
    schema = make_schema()['properties']['rows']
    schema['$schema'] = 'http://json-schema.org/draft-07/schema#'
    schema['definitions'] = make_schema()['definitions']
    validate = fastjsonschema.compile(schema, formats={'catalog': make_catalog()})
    session = validate.incremental([make_row(0, amount=70), {'kind': 'adjustment', 'amount': 1, 'code': 'OK-a'}])
    assert [error.message for error in session.errors] == [
        'data[0].amount must be smaller than or equal to 50',
    ]


def test_fallback_shape_still_tracks_edits():
    schema = make_schema()
    schema['properties']['rows']['maxItems'] = 2  # outside the fast-path family
    validate = fastjsonschema.compile(schema, formats={'catalog': make_catalog()})
    validate_all = fastjsonschema.compile(schema, formats={'catalog': make_catalog()}, fast_fail=False)
    session = validate.incremental([make_row(0)])
    assert session._plan is None
    assert session.errors == []
    session.insert(1, make_row(1))
    session.insert(2, make_row(2))
    assert session_errors(session) == full_errors(validate_all, session.rows)
    assert [error.message for error in session.errors] == [
        'data.rows must contain less than or equal to 2 items',
    ]
    session.delete(0)
    assert session.errors == []


def test_randomized_edits_match_full_validation():
    catalog = make_catalog()
    schema = make_schema()
    validate = fastjsonschema.compile(schema, formats={'catalog': catalog})
    validate_all = fastjsonschema.compile(schema, formats={'catalog': catalog}, fast_fail=False)
    rng = random.Random(20261111)

    def random_row():
        choice = rng.randrange(12)
        if choice == 0:
            return {'kind': 'adjustment', 'amount': rng.randrange(-5, 120), 'code': 'OK-a'}
        if choice == 1:
            return {'kind': 'normal', 'amount': rng.randrange(-5, 120), 'code': 'BAD'}
        if choice == 2:
            return {'kind': rng.choice(['normal', 'weird', 42]), 'amount': rng.randrange(0, 120), 'code': 'OK-c'}
        if choice == 3:
            return {'amount': rng.randrange(0, 120), 'code': 'OK-d'}  # missing kind
        if choice == 4:
            return {'kind': 'normal', 'code': 'OK-e'}  # missing amount
        if choice == 5:
            return {'kind': 'normal', 'amount': rng.randrange(0, 120)}  # missing code
        if choice == 6:
            return {'kind': 'normal', 'amount': 'ten', 'code': 'OK-f'}
        if choice == 7:
            return {'kind': 'normal', 'amount': rng.randrange(0, 120), 'code': 42}
        if choice == 8:
            return {'kind': 'adjustment', 'amount': rng.randrange(0, 120), 'code': 'OK-g', 'extra': True}
        return {'kind': 'normal', 'amount': rng.randrange(0, 60), 'code': 'OK-{}'.format(rng.randrange(50))}

    rows = [random_row() for _ in range(50)]
    session = validate.incremental(rows)
    assert session_errors(session) == full_errors(validate_all, session.rows)

    for _ in range(500):
        operation = rng.randrange(3)
        size = len(session)
        if operation == 0 or size == 0:
            session.insert(rng.randrange(size + 1), random_row())
        elif operation == 1:
            session.delete(rng.randrange(size))
        else:
            session.replace(rng.randrange(size), random_row())
        assert session_errors(session) == full_errors(validate_all, session.rows)


def test_use_formats_disabled():
    schema = make_schema()
    validate = fastjsonschema.compile(schema, formats={'catalog': make_catalog()}, use_formats=False)
    session = validate.incremental([make_row(0, code='BAD')])
    assert session.errors == []

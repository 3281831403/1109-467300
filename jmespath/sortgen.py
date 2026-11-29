"""Deterministic generators for sort-key differential cases.

Given a seed and a size, :func:`generate_cases` yields reproducible
:class:`jmespath.sortregress.Case` objects.  Each case owns an independent
manifest of nested records with missing fields, explicit nulls, distractors,
and several key types.

The first few cases are curated to mirror the delivery examples:

* two records whose keys both resolve to the string ``"N3"``, the second via
  a fallback object, preserving submission order;
* the same batch plus a numeric key, then the numeric key replaced by
  ``false``;
* a batch whose first key is numeric followed by a string key;
* an empty batch.
"""

import copy
import random

from jmespath import sortkey
from jmespath.sortregress import Case


SCAN = 'scan'
DOCK_CODE_FIELD = 'dock.code'
DOCK_ALIAS_FIELD = 'dock alias'

DOCK_CODE_KEY = {
    'kind': 'not_null',
    'args': [
        {'kind': 'path', 'steps': [
            {'kind': 'field', 'name': SCAN},
            {'kind': 'field', 'name': DOCK_CODE_FIELD, 'quoted': True},
        ]},
        {'kind': 'path', 'steps': [
            {'kind': 'field', 'name': 'backup'},
            {'kind': 'field', 'name': 'codes'},
            {'kind': 'index', 'index': 0},
        ]},
    ],
}

MANIFEST_KEY = {'kind': 'pipe', 'left': {'kind': 'path', 'steps': [
    {'kind': 'field', 'name': 'manifest'}]},
    'right': {'kind': 'path', 'steps': [
        {'kind': 'field', 'name': 'entries'},
        {'kind': 'index', 'index': 0},
        {'kind': 'field', 'name': 'key'}]}}

DOCKS_KEY = {'kind': 'not_null', 'args': [
    {'kind': 'path', 'steps': [
        {'kind': 'field', 'name': 'docks'},
        {'kind': 'index', 'index': 1},
        {'kind': 'field', 'name': 'code'}]},
    {'kind': 'path', 'steps': [
        {'kind': 'field', 'name': 'meta'},
        {'kind': 'field', 'name': DOCK_CODE_FIELD, 'quoted': True}]},
]}


def _dock_record(value):
    return {'scan': {DOCK_CODE_FIELD: value}}


def _fallback_record(value):
    return {'backup': {'codes': [value]}}


CURATED_CASES = [
    # Two string keys, the second resolved through the fallback object.
    (DOCK_CODE_KEY,
     [_dock_record('N3'), _fallback_record('N3')]),
    # Numeric third key must be rejected against the string first key.
    (DOCK_CODE_KEY,
     [_dock_record('N3'), _fallback_record('N3'), _dock_record(7)]),
    # Boolean third key likewise.
    (DOCK_CODE_KEY,
     [_dock_record('N3'), _fallback_record('N3'), _dock_record(False)]),
    # Mixed string/number batch identifies the first offending record.
    (DOCK_CODE_KEY,
     [_dock_record('N3'), _fallback_record('N3'), _dock_record(7),
      _dock_record('N4')]),
    # Number-first batches judge later strings against the new type.
    (DOCK_CODE_KEY,
     [_dock_record(7), _dock_record('N3')]),
    # Numeric keys sort numerically.
    (DOCK_CODE_KEY,
     [_dock_record(7), _dock_record(2)]),
    # Same string keys preserve submission order.
    (DOCK_CODE_KEY,
     [_dock_record('N3'), _dock_record('N1')]),
    # Clearing all records sorts to an empty result.
    (DOCK_CODE_KEY, []),
    # Pipes and array indices.
    (MANIFEST_KEY,
     [{'manifest': {'entries': [{'key': 'M2'}]}},
      {'manifest': {'entries': [{'key': 'M1'}]}}]),
    # First non-null across indexed paths and a quoted field.
    (DOCKS_KEY,
     [{'docks': [{}, {'code': 'A2'}]},
      {'meta': {DOCK_CODE_FIELD: 'A1'}}]),
    # Explicit nulls fall through to the next not_null argument.
    (DOCK_CODE_KEY,
     [{'scan': {DOCK_CODE_FIELD: None}, 'backup': {'codes': ['N9']}},
      _dock_record('N3')]),
]


TOP_FIELDS = (
    'scan', 'backup', 'manifest', 'dock', 'meta', 'route', 'payload',
    'docks', 'docs', 'shipment',
)

SCALAR_FIELDS = (
    'code', DOCK_CODE_FIELD, DOCK_ALIAS_FIELD, 'key', 'value', 'label',
)

LIST_CONTAINERS = ('codes', 'entries', 'docks', 'docs', 'items', 'legs')

DISTRACTOR_FIELDS = (
    'carrier', 'service', 'priority', 'note', 'tags', 'legacy', 'active',
    'threshold', 'extra', 'manifest_id', 'sequence',
)

STRING_POOL = ('N3', 'N1', 'A1', 'B2', 'z', 'dock-01', '', '0')
NUMBER_POOL = (7, 0, 1, -2, 3, 3.5, 10)


def _path(*steps):
    normalized = []
    for step in steps:
        if isinstance(step, int):
            normalized.append({'kind': 'index', 'index': step})
        else:
            normalized.append({'kind': 'field', 'name': step})
    return {'kind': 'path', 'steps': normalized}


def _make_config(rng):
    shape = rng.choices(
        ['path', 'pipe', 'not_null', 'not_null_pipe', 'chain'],
        weights=[3, 2, 5, 3, 2], k=1)[0]
    if shape == 'path':
        return _random_path(rng)
    if shape == 'pipe':
        return {'kind': 'pipe', 'left': _random_pipe_left(rng),
                'right': _random_path(rng)}
    if shape == 'not_null':
        count = rng.choice([2, 2, 2, 3])
        return {'kind': 'not_null',
                'args': [_random_path(rng) for _ in range(count)]}
    if shape == 'chain':
        return {'kind': 'chain',
                'base': {'kind': 'multi_select_list',
                         'items': [_random_path(rng),
                                   _random_path(rng)]},
                'steps': [{'kind': 'index',
                           'index': rng.choice([0, 1])}]}
    args = []
    for _ in range(rng.choice([2, 2, 3])):
        kind = rng.choice(['path', 'pipe'])
        if kind == 'path':
            args.append(_random_path(rng))
        else:
            args.append({'kind': 'pipe',
                         'left': _random_pipe_left(rng),
                         'right': _random_path(rng)})
    return {'kind': 'not_null', 'args': args}


def _random_pipe_left(rng):
    return _path(rng.choice(('manifest', 'backup', 'scan', 'documents',
                             'shipment', 'payload')))


def _random_path(rng):
    top = rng.choice(TOP_FIELDS)
    shape = rng.choices(
        ['scalar', 'scalar', 'list', 'nested_scalar', 'quoted'],
        weights=[4, 4, 3, 2, 2], k=1)[0]
    if shape == 'scalar':
        return _path(top, rng.choice(SCALAR_FIELDS))
    if shape == 'quoted':
        return _path(top, rng.choice((DOCK_CODE_FIELD, DOCK_ALIAS_FIELD,
                                      'leg code')))
    if shape == 'nested_scalar':
        return _path(top, rng.choice(('manifest', 'inner', 'detail')),
                     rng.choice(SCALAR_FIELDS))
    container = rng.choice(LIST_CONTAINERS)
    index = rng.choice((0, 0, 1))
    if rng.random() < 0.5:
        return _path(top, container, index)
    return _path(top, container, index, rng.choice(SCALAR_FIELDS))


def _config_placements(config):
    """Return candidate leaf paths that produce the key's value."""
    key = sortkey.config_key_node(config)
    paths = []

    def visit(node):
        kind = node['kind']
        if kind == 'path':
            paths.append(node['steps'])
        elif kind == 'pipe':
            left = _steps_of(node['left'])
            right = _steps_of(node['right'])
            if left is not None and right is not None:
                paths.append(left + right)
        elif kind == 'not_null':
            for arg in node['args']:
                visit(arg)
        elif kind == 'chain':
            base = node['base']
            if base['kind'] == 'multi_select_list':
                for item in base['items']:
                    visit(item)
        elif kind == 'field':
            paths.append([node])
        elif kind == 'index':
            paths.append([node])
        else:
            pass

    def _steps_of(node):
        if node['kind'] == 'path':
            return list(node['steps'])
        if node['kind'] in ('field', 'index'):
            return [node]
        return None

    visit(key)
    return paths


def _set_steps(container, steps, leaf):
    if not steps:
        return leaf
    step = steps[0]
    rest = steps[1:]
    if step['kind'] == 'field':
        if not isinstance(container, dict):
            container = {}
        name = step['name']
        if not rest:
            container[name] = leaf
        else:
            container[name] = _set_steps(container.get(name), rest, leaf)
        return container
    if not isinstance(container, list):
        container = []
    index = step['index']
    if index < 0:
        index = 0
    while len(container) <= index:
        container.append(None)
    if not rest:
        container[index] = leaf
    else:
        container[index] = _set_steps(container[index], rest, leaf)
    return container


def _get_steps(container, steps):
    value = container
    for step in steps:
        if step['kind'] == 'field':
            if not isinstance(value, dict):
                return None
            value = value.get(step['name'])
        else:
            if not isinstance(value, list):
                return None
            index = step['index']
            try:
                value = value[index]
            except IndexError:
                return None
    return value


def _key_value(rng, policy):
    if policy == 'string':
        return rng.choice(STRING_POOL)
    if policy == 'number':
        return rng.choice(NUMBER_POOL)
    if policy == 'bool':
        return rng.choice((False, True))
    if policy == 'null':
        return None
    if policy == 'object':
        return {'code': rng.choice(STRING_POOL)}
    if policy == 'array':
        return [rng.choice(STRING_POOL)]
    return rng.choice(STRING_POOL + NUMBER_POOL)


def _add_distractors(record, rng):
    for _ in range(rng.randint(0, 3)):
        name = rng.choice(DISTRACTOR_FIELDS)
        record[name] = rng.choice(
            ('value', 3, True, None, ['x'], {'code': 'nested'}))
    if rng.random() < 0.7:
        record['carrier'] = rng.choice(('ACME', 'N3', 7))
    if rng.random() < 0.5:
        record['scan'] = _merge_scan(
            record.get('scan'), {'kind': rng.choice(('scan', 'load'))})
    return record


def _merge_scan(existing, extra):
    if not isinstance(existing, dict):
        existing = {}
    merged = dict(extra)
    merged.update(existing)
    return merged


def _generate_records(config, rng, preferred_policy):
    placements = _config_placements(config)
    if not placements:
        return []
    count = rng.choices([0, 1, 2, 3, 4, 5, 6], weights=[1, 2, 4, 5, 4, 2, 1],
                        k=1)[0]
    records = []
    first_policy = preferred_policy
    for position in range(count):
        if position == 0:
            policy = first_policy
        else:
            roll = rng.random()
            if roll < 0.12 and first_policy in ('string', 'number'):
                policy = rng.choice(
                    [p for p in ('string', 'number', 'bool', 'null', 'array',
                                 'object') if p != first_policy])
            else:
                policy = first_policy
        record = {}
        primary = rng.randrange(len(placements))
        style = rng.choices(
            ['primary', 'primary', 'fallback', 'explicit_null', 'absent'],
            weights=[4, 4, 2, 2, 1], k=1)[0]
        if style == 'primary' or len(placements) == 1:
            _set_steps(record, placements[primary],
                       _key_value(rng, policy))
        elif style == 'fallback':
            secondary = (primary + 1) % len(placements)
            _set_steps(record, placements[secondary],
                       _key_value(rng, policy))
        elif style == 'explicit_null':
            _set_steps(record, placements[primary], None)
            if len(placements) > 1:
                secondary = (primary + 1) % len(placements)
                _set_steps(record, placements[secondary],
                           _key_value(rng, policy))
        else:
            if rng.random() < 0.5 and len(placements) > 1:
                secondary = (primary + 1) % len(placements)
                _set_steps(record, placements[secondary],
                           _key_value(rng, policy))
        _add_distractors(record, rng)
        records.append(record)
    return records


def _build_record(config, rng, policy):
    placements = _config_placements(config)
    record = {}
    if placements:
        _set_steps(record, placements[0], _key_value(rng, policy))
    _add_distractors(record, rng)
    return record


def _case(index, config, records, seed, size, note=None):
    return Case(index=index, config=config, records=records, seed=seed,
                size=size, note=note)


def curated_cases(seed=0, size=None):
    cases = []
    for index, (config, records) in enumerate(CURATED_CASES):
        cases.append(_case(index, copy.deepcopy(config),
                           copy.deepcopy(records), seed, size,
                           note='curated delivery example'))
    return cases


def generate_cases(seed, size):
    """Yield exactly ``size`` deterministic cases for ``seed``."""
    if size < 0:
        raise ValueError('size must be non-negative')
    curated = curated_cases(seed, size)
    seen = 0
    for case in curated:
        if seen >= size:
            return
        yield case
        seen += 1
    index = len(curated)
    while seen < size:
        rng = random.Random('config:%s:%s' % (seed, index))
        config = _make_config(rng)
        record_rng = random.Random('records:%s:%s' % (seed, index))
        policy = record_rng.choices(
            ['string', 'number', 'bool', 'null'],
            weights=[5, 4, 1, 1], k=1)[0]
        records = _generate_records(config, record_rng, policy)
        if not records and record_rng.random() < 0.5:
            records = [_build_record(config, record_rng, policy)]
        yield _case(index, config, records, seed, size,
                    note='generated')
        seen += 1
        index += 1


def generate(seed=0, size=25):
    return list(generate_cases(seed, size))

import time

import pytest

import yaml
from yaml import ApprovalError
from yaml.nodes import MappingNode, ScalarNode


SOURCE = """
A:
  r: &r
    q: &q
      self: *q
B:
  r: *r
  t: &t
    v: &v
      self: *v
C:
  t: *t
D:
  q: *q
E:
  v: *v
"""


def get(node, path):
    for part in path.split('.'):
        assert isinstance(node, MappingNode)
        for key_node, value_node in node.value:
            if key_node.value == part:
                node = value_node
                break
        else:
            raise KeyError(path)
    return node


@pytest.fixture
def document():
    root = yaml.compose(SOURCE)
    q = get(root, 'A.r.q')
    v = get(root, 'B.t.v')
    assert get(root, 'B.r') is get(root, 'A.r')
    assert get(root, 'D.q') is q
    assert get(root, 'C.t') is get(root, 'B.t')
    assert get(root, 'E.v') is v
    assert get(q, 'self') is q
    assert get(v, 'self') is v
    return root, q, v


def body_sites(q, v):
    return {q: ['B.r.q', 'D.q'], v: ['C.t.v', 'E.v']}


def inversion_count(order, original):
    positions = dict((name, index) for index, name in enumerate(original))
    total = 0
    for i, left in enumerate(order):
        for right in order[i + 1:]:
            if positions[left] > positions[right]:
                total += 1
    return total


def test_first_preview(document):
    root, q, v = document
    plan = yaml.serialize_approved(root, body_sites(q, v))

    assert plan.order == ['C', 'B', 'A', 'D', 'E']
    assert plan.inversion_count == 3
    assert plan.inversion_count == inversion_count(plan.order,
            ['A', 'B', 'C', 'D', 'E'])
    assert plan.body_paths[q] == ('B', 'r', 'q')
    assert plan.body_paths[v] == ('C', 't', 'v')

    reloaded = yaml.compose(plan.text)
    assert get(reloaded, 'A.r') is get(reloaded, 'B.r')
    assert get(reloaded, 'B.t') is get(reloaded, 'C.t')
    rule_q = get(reloaded, 'B.r.q')
    rule_v = get(reloaded, 'C.t.v')
    assert rule_q is get(reloaded, 'A.r.q') is get(reloaded, 'D.q')
    assert rule_v is get(reloaded, 'B.t.v') is get(reloaded, 'E.v')
    assert get(rule_q, 'self') is rule_q
    assert get(rule_v, 'self') is rule_v

    assert plan.text.count('&id001') == 1
    assert plan.text.count('&id002') == 1
    assert [key.value for key, _ in reloaded.value] == plan.order


def test_locked_order_moves_q_body(document):
    root, q, v = document
    plan = yaml.serialize_approved(root, body_sites(q, v),
            required_order=[('A', 'B')])

    assert plan.order == ['C', 'D', 'A', 'B', 'E']
    assert plan.inversion_count == 4
    assert plan.body_paths[q] == ('D', 'q')
    assert plan.body_paths[v] == ('C', 't', 'v')

    reloaded = yaml.compose(plan.text)
    rule_q = get(reloaded, 'D.q')
    assert get(rule_q, 'self') is rule_q
    assert get(reloaded, 'A.r.q') is get(reloaded, 'B.r.q') is rule_q


def test_removing_site_rejects_with_conflict(document):
    root, q, v = document
    with pytest.raises(ApprovalError) as excinfo:
        yaml.serialize_approved(
                root,
                {q: ['B.r.q'], v: ['C.t.v', 'E.v']},
                required_order=[('A', 'B')])
    message = str(excinfo.value)
    assert 'A before B' in message
    assert 'B.r.q' in message


def test_path_based_rule_references_match_node_based(document):
    root, q, v = document
    plan_nodes = yaml.plan_approved_serialization(root, body_sites(q, v))
    plan_paths = yaml.plan_approved_serialization(
            root, {'A.r.q': ['B.r.q', 'D.q'],
                   'B.t.v': ['C.t.v', 'E.v']})
    assert plan_paths.order == plan_nodes.order
    assert plan_paths.inversion_count == plan_nodes.inversion_count
    assert plan_paths.body_paths[get(root, 'A.r.q')] == (
            plan_nodes.body_paths[q])
    assert plan_paths.body_paths[get(root, 'B.t.v')] == (
            plan_nodes.body_paths[v])


def test_tie_break_picks_earliest_original_column():
    source = """
A:
  x: &s
    payload: 1
B:
  x: *s
C:
  x: *s
"""
    root = yaml.compose(source)
    rule = get(root, 'A.x')
    plan = yaml.plan_approved_serialization(
            root, {rule: ['A.x', 'B.x', 'C.x']},
            required_order=[('C', 'A')])
    # Both B,C,A and C,A,B cost two inversions; the first differing column
    # must be the one earlier in the original document.
    assert plan.order == ['B', 'C', 'A']
    assert plan.inversion_count == 2
    assert plan.body_paths[rule] == ('B', 'x')


def test_alias_only_position_is_not_a_written_body():
    source = """
A:
  x: &s
    k: 1
B:
  y: *s
  z: *s
"""
    root = yaml.compose(source)
    rule = get(root, 'A.x')
    with pytest.raises(ApprovalError):
        yaml.plan_approved_serialization(root, {rule: ['B.z']})

    nested = get(root, 'A.x.k')
    with pytest.raises(ApprovalError):
        yaml.plan_approved_serialization(root, {nested: ['B.z.k']})


def test_circular_required_order(document):
    root, q, v = document
    with pytest.raises(ApprovalError):
        yaml.plan_approved_serialization(
                root, body_sites(q, v),
                required_order=[('A', 'B'), ('B', 'A')])


def test_eighty_columns_with_ordinary_columns_interspersed():
    lines = []
    for index in range(80):
        name = 'c%02d' % index
        if index == 10:
            lines.append('%s:\n  x: &shared\n    payload: %d' % (name, index))
        elif index == 70:
            lines.append('%s:\n  x: *shared' % name)
        else:
            lines.append('%s:\n  n: %d' % (name, index))
    root = yaml.compose('\n'.join(lines))
    rule = get(root, 'c10.x')
    original = ['c%02d' % index for index in range(80)]

    started = time.monotonic()
    plan = yaml.plan_approved_serialization(
            root, {rule: ['c10.x', 'c70.x']},
            required_order=[('c70', 'c10')])
    elapsed = time.monotonic() - started
    assert elapsed < 5

    assert plan.order.index('c70') < plan.order.index('c10')
    assert plan.body_paths[rule] == ('c70', 'x')
    assert plan.inversion_count == inversion_count(plan.order, original)
    assert sorted(plan.order) == original

    plan.text = None
    emitted = yaml.serialize_approved(
            root, {rule: ['c10.x', 'c70.x']},
            required_order=[('c70', 'c10')])
    reloaded = yaml.compose(emitted.text)
    assert get(reloaded, 'c10.x') is get(reloaded, 'c70.x')
    assert [key.value for key, _ in reloaded.value] == emitted.order
    assert emitted.inversion_count == inversion_count(emitted.order, original)


def test_ordinary_columns_keep_original_relative_order():
    source = """
A:
  x: &s
    payload: 1
P:
  n: 1
B:
  x: *s
Q:
  n: 2
"""
    root = yaml.compose(source)
    rule = get(root, 'A.x')
    plan = yaml.plan_approved_serialization(
            root, {rule: ['A.x', 'B.x']},
            required_order=[('B', 'A')])
    # P,B,A,Q and B,A,P,Q both cost two inversions; the tie-break takes the
    # column earlier in the original document at the first differing slot.
    assert plan.order == ['P', 'B', 'A', 'Q']
    assert plan.inversion_count == 2
    assert plan.inversion_count == inversion_count(
            plan.order, ['A', 'P', 'B', 'Q'])


def test_stream_output_attaches_no_text(document):
    import io
    root, q, v = document
    stream = io.StringIO()
    plan = yaml.serialize_approved(root, body_sites(q, v), stream=stream)
    assert plan.text is None
    assert 'C:' in stream.getvalue()
    assert yaml.compose(stream.getvalue()) is not None


def test_safe_approval_dumper(document):
    root, q, v = document
    plan = yaml.serialize_approved(
            root, body_sites(q, v), Dumper=yaml.SafeApprovalDumper)
    assert plan.order == ['C', 'B', 'A', 'D', 'E']
    assert isinstance(yaml.safe_load(plan.text), dict)

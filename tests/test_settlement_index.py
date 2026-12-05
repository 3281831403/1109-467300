import os
import sys

import pytest

sys.path.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))

from pyfixmsg.codecs.stringfix import Codec
from pyfixmsg.fixmessage import FixFragment

from settlement_index import CanonicalTape, Planner
from settlement_index import scenario, tags
from settlement_index.model import (Approval, Grant, WorkOrder, PriceList,
                                    SCOPE_SELF, SCOPE_PARENT, SCOPE_RELATED,
                                    APPROVAL_OFFICIAL, APPROVAL_CANDIDATE)
from settlement_index.query import (Predicate, Query, evaluate,
                                    ForbiddenConditionError)
from settlement_index.planner import (EVIDENCE_CONTENTION, AUTHORIZATION_GAP,
                                      AMBIGUOUS_TARGET)
from settlement_index.spec_builder import build_specs


@pytest.fixture
def tape():
    return CanonicalTape(scenario.build_wire_lines(), scenario.UNSEAL_TABLE)


@pytest.fixture
def approvals():
    return {a.deal_id: a for a in scenario.build_approvals()}


@pytest.fixture
def work_order():
    return scenario.build_work_order()


@pytest.fixture
def planner(tape, approvals, work_order):
    return Planner(tape, list(approvals.values()), work_order,
                   scenario.build_price_list(), scenario.UNSEAL_TABLE)


def make_tape(versioned_messages, unseal_table=None):
    """Serialize in-memory messages to FIX wire and re-parse them."""
    unseal_table = unseal_table or scenario.UNSEAL_TABLE
    versions = sorted(versioned_messages)
    specs = build_specs(versions)
    lines = []
    line_no = 0
    for version in versions:
        codec = Codec(spec=specs[version], fragment_class=FixFragment)
        for message in versioned_messages[version]:
            line_no += 1
            lines.append((line_no, version,
                          codec.serialise(message, separator=';')))
    return CanonicalTape(lines, unseal_table)


def cert_hits(result, version):
    """Project opaque lot tokens away, leaving content-level hit tuples."""
    return {hit[:3] for hit in result['versions'][version]['hits']}


# --- real repeating-group relationships ----------------------------------
def test_parser_uses_real_nesting_not_subscript(tape):
    d1 = tape.deals['D1']
    # The supplier swaps cabinet order between versions, but the content path
    # cabinet A -> lot C-A1 resolves identically in both versions.
    v1_order = [c.cabinet_id for c in d1.versions[1]['cabinets']]
    v2_order = [c.cabinet_id for c in d1.versions[2]['cabinets']]
    assert v1_order == ['A', 'B']
    assert v2_order == ['B', 'A']

    path_v1 = d1.find_lot_path(1, 'C-A1')
    path_v2 = d1.find_lot_path(2, 'C-A1')
    assert (path_v1[0], path_v1[1].cert) == ('A', 'C-A1')
    assert (path_v2[0], path_v2[1].cert) == ('A', 'C-A1')
    # subscript is retained only as a parse-time attribute, never identity
    assert path_v1[1].seq == '1'
    assert path_v2[1].seq == '1'


def test_supplemental_parent_cert_only_on_one_lot(tape):
    d1 = tape.deals['D1']
    a1 = d1.cabinet(2, 'A').lot_by_cert('C-A1')
    a2 = d1.cabinet(2, 'A').lot_by_cert('C-A2')
    assert a1.parent_cert == 'P-COM'
    assert a2.parent_cert is None
    # parent evidence does not exist on the old version
    assert d1.cabinet(1, 'A').lot_by_cert('C-A1').parent_cert is None


# --- forbidden conditions -------------------------------------------------
def test_version_group_and_subscript_cannot_be_conditions(
        tape, approvals, work_order):
    for forbidden_tag, value in [
        (tags.SCHEMA_VERSION, '1'),
        (tags.CABINET_ID, 'A'),
        (tags.LOT_SEQ, '1'),
    ]:
        with pytest.raises(ForbiddenConditionError):
            evaluate(
                Query('D1', ('A', 'C-A1'),
                      [Predicate(forbidden_tag, SCOPE_SELF, value)]),
                tape, approvals['D1'], work_order)


def test_values_must_come_from_work_order(tape, approvals, work_order):
    with pytest.raises(ForbiddenConditionError):
        evaluate(
            Query('D1', ('A', 'C-A1'),
                  [Predicate(tags.BATCH_CODE, SCOPE_SELF, 'X9')]),
            tape, approvals['D1'], work_order)


def test_new_tag_cannot_anchor_version_shared_query(tape, approvals, work_order):
    # ParentCert exists only from v2; the shared condition set must work on v1
    grant = Grant(tags.PARENT_CERT, SCOPE_SELF)
    approvals['D1'].grants[(tags.PARENT_CERT, SCOPE_SELF)] = grant
    with pytest.raises(ForbiddenConditionError):
        evaluate(
            Query('D1', ('A', 'C-A1'),
                  [Predicate(tags.PARENT_CERT, SCOPE_SELF, 'P-COM')]),
            tape, approvals['D1'], work_order)


def test_sealed_tag_needs_unseal_permission(tape, work_order):
    approval = Approval('D1', APPROVAL_OFFICIAL,
                        [Grant(tags.LOT_SEAL, SCOPE_SELF,
                               allow_unseal=False)])
    with pytest.raises(ForbiddenConditionError):
        evaluate(
            Query('D1', ('A', 'C-A1'),
                  [Predicate(tags.LOT_SEAL, SCOPE_SELF, 'zcommon',
                             'Z-common')]),
            tape, approval, work_order)


# --- conjunctive, same-member related group -------------------------------
def test_related_predicates_must_hold_on_one_member():
    # Two related members: R-A bound to A, R-B bound to B.  Splitting the two
    # predicates across members would match nothing; they must be satisfied by
    # a single actual member bound to the target cabinet.
    messages = {
        1: [
            FixFragment({
                8: 'FIX.4.4', 35: '8', 34: '1',
                tags.DEAL_ID: 'D9', tags.SCHEMA_VERSION: '1',
                tags.CABINET_GROUP: [
                    scenario._cabinet('A', 'S-A', [
                        scenario._lot(1, 'C-A1', 'X1', 'Z-common')]),
                ],
                tags.RELATED_GROUP: scenario._related(
                    [('R-A', 'A'), ('R-B', 'B')]),
            }),
        ],
    }
    local_tape = make_tape(messages)
    approval = Approval('D9', APPROVAL_CANDIDATE, [
        Grant(tags.BATCH_CODE, SCOPE_SELF),
        Grant(tags.RELATED_ID, SCOPE_RELATED),
    ])
    work_order = WorkOrder({
        tags.BATCH_CODE: ('X1',),
        tags.RELATED_ID: ('R-A', 'R-B'),
    })
    good = Query('D9', ('A', 'C-A1'), [
        Predicate(tags.BATCH_CODE, SCOPE_SELF, 'X1'),
        Predicate(tags.RELATED_ID, SCOPE_RELATED, 'R-A'),
    ])
    assert evaluate(good, local_tape, approval, work_order)[
        'unique_everywhere'] is True

    bad = Query('D9', ('A', 'C-A1'), [
        Predicate(tags.BATCH_CODE, SCOPE_SELF, 'X1'),
        Predicate(tags.RELATED_ID, SCOPE_RELATED, 'R-B'),
    ])
    result = evaluate(bad, local_tape, approval, work_order)
    assert result['unique_everywhere'] is False
    assert result['versions'][1]['hits'] == set()


# --- per-version uniqueness and cross-deal collisions ---------------------
def test_cheap_batch_query_breaks_in_new_version(tape, approvals, work_order):
    result = evaluate(
        Query('D2', ('B', 'C-B1'),
              [Predicate(tags.BATCH_CODE, SCOPE_SELF, 'X2')]),
        tape, approvals['D2'], work_order)
    assert result['versions'][1]['unique'] is True
    assert result['versions'][2]['unique'] is False
    assert cert_hits(result, 2) == {
        ('D2', 'B', 'C-B1'), ('D2', 'B', 'C-B2')}


def test_seal_only_query_collides_across_deals(tape, approvals, work_order):
    result = evaluate(
        Query('D2', ('B', 'C-B1'),
              [Predicate(tags.LOT_SEAL, SCOPE_SELF, 'zcommon', 'Z-common')]),
        tape, approvals['D2'], work_order)
    for version in (1, 2):
        assert cert_hits(result, version) == {
            ('D1', 'A', 'C-A1'), ('D2', 'B', 'C-B1')}
    assert result['unique_everywhere'] is False


# --- joint optimisation ----------------------------------------------------
def test_planner_picks_lowest_joint_price_with_shared_unseal(planner):
    result = planner.plan(scenario.build_requests())
    assert result['solved'] is True
    selected = result['selected']
    bill = selected['bill']

    predicates = {q['deal_id']: q['predicates'] for q in selected['queries']}
    assert {(p['tag'], p['scope']) for p in predicates['D1']} == {
        ('BatchCode', SCOPE_SELF), ('LotSeal', SCOPE_SELF)}
    assert {(p['tag'], p['scope']) for p in predicates['D2']} == {
        ('BatchCode', SCOPE_SELF), ('LotSeal', SCOPE_SELF)}

    # one shared raw label, opened and billed once
    assert bill['opened_labels'] == ['Z-common']
    assert selected['unsealed_once'] == ['Z-common']
    assert bill['unseal_fee'] == 8
    assert bill['condition_fee'] == 8
    assert bill['total'] == 16
    assert bill['qualifier_count'] == 4


def test_cabinet_seal_route_costs_two_extra_unseals(tape, approvals,
                                                    work_order):
    queries = [
        Query('D1', ('A', 'C-A1'), [
            Predicate(tags.LOT_SEAL, SCOPE_SELF, 'zcommon', 'Z-common'),
            Predicate(tags.SEAL_ID, SCOPE_PARENT, 'sealA', 'S-A'),
        ]),
        Query('D2', ('B', 'C-B1'), [
            Predicate(tags.LOT_SEAL, SCOPE_SELF, 'zcommon', 'Z-common'),
            Predicate(tags.SEAL_ID, SCOPE_PARENT, 'sealB', 'S-B'),
        ]),
    ]
    bill = scenario.build_price_list().recompute(queries)
    # Z-common shared (once) plus S-A and S-B: three distinct unseals
    assert sorted(bill['opened_labels']) == ['S-A', 'S-B', 'Z-common']
    assert bill['unseal_fee'] == 8 + 9 + 9
    assert bill['total'] > 16


def test_tie_break_uses_qualifier_count(tape, approvals, work_order):
    # Equalise totals: make the extra cabinet-seal predicates free enough that
    # a three-predicate query ties on price; the planner must then prefer the
    # two-predicate conjunction.
    price_list = PriceList(
        condition_fee={
            tags.BATCH_CODE: 2, tags.LOT_CERT: 3, tags.LOT_SEAL: 2,
            tags.SEAL_ID: 0, tags.RELATED_ID: 0,
        },
        unseal_fee_by_raw={'Z-common': 8, 'Z-other': 8,
                           'S-A': 0, 'S-B': 0},
    )
    planner = Planner(tape, list(approvals.values()), work_order,
                      price_list, scenario.UNSEAL_TABLE)
    result = planner.plan(scenario.build_requests())
    assert result['solved'] is True
    counts = [len(q['predicates']) for q in result['selected']['queries']]
    assert counts == [2, 2]


# --- original path reporting ----------------------------------------------
def test_report_gives_original_path_per_version(planner):
    result = planner.plan(scenario.build_requests())
    for query in result['selected']['queries']:
        paths = {(p['version'], p['cabinet_id'], p['lot_cert'])
                 for p in query['original_paths']}
        if query['deal_id'] == 'D1':
            assert paths == {(1, 'A', 'C-A1'), (2, 'A', 'C-A1')}
            assert query['approval_status'] == APPROVAL_OFFICIAL
        else:
            assert paths == {(1, 'B', 'C-B1'), (2, 'B', 'C-B1')}
            assert query['approval_status'] == APPROVAL_CANDIDATE


# --- failure diagnosis -----------------------------------------------------
def test_authorization_gap_reports_colliding_path(tape, work_order):
    # D2 keeps only BatchCode: the v2 sibling lot is separable in the raw tape
    # by LotSeal, but that label is not approved.
    approvals = [
        Approval('D1', APPROVAL_OFFICIAL, [
            Grant(tags.BATCH_CODE, SCOPE_SELF),
            Grant(tags.LOT_SEAL, SCOPE_SELF, allow_unseal=True)]),
        Approval('D2', APPROVAL_CANDIDATE,
                 [Grant(tags.BATCH_CODE, SCOPE_SELF)]),
    ]
    planner = Planner(tape, approvals, work_order,
                      scenario.build_price_list(), scenario.UNSEAL_TABLE)
    result = planner.plan([
        ('D1', ('A', 'C-A1')), ('D2', ('B', 'C-B1')),
    ])
    assert result['solved'] is False
    failure = result['failures']['D2']
    assert failure['category'] == AUTHORIZATION_GAP
    v2 = failure['per_version'][2]
    assert ('D2', 'B', 'C-B2') in v2['colliding_paths']
    distinguisher = next(d for d in v2['raw_distinguishers']
                         if d['tag_no'] == tags.LOT_SEAL)
    assert distinguisher['approved'] is False


def test_evidence_contention_when_semantic_labels_are_identical(work_order):
    # Two physical lots share every queryable semantic value (cert, batch,
    # seal) and differ only by the forbidden subscript, so the evidence itself
    # contends: no approved label, nor any queryable raw label, can split them.
    def contended_envelope(seq):
        return FixFragment({
            8: 'FIX.4.4', 35: '8', 34: str(seq),
            tags.DEAL_ID: 'D8', tags.SCHEMA_VERSION: '1',
            tags.CABINET_GROUP: [
                scenario._cabinet('B', 'S-B', [
                    scenario._lot(1, 'C-B1', 'X2', 'Z-common'),
                    scenario._lot(2, 'C-B1', 'X2', 'Z-common')]),
            ],
            tags.RELATED_GROUP: scenario._related([('R-B', 'B')]),
        })

    messages = {1: [contended_envelope(1)], 2: [contended_envelope(2)]}
    local_tape = make_tape(messages)
    approval = Approval('D8', APPROVAL_CANDIDATE, [
        Grant(tags.BATCH_CODE, SCOPE_SELF),
        Grant(tags.LOT_SEAL, SCOPE_SELF, allow_unseal=True),
        Grant(tags.SEAL_ID, SCOPE_PARENT, allow_unseal=True),
        Grant(tags.RELATED_ID, SCOPE_RELATED),
    ])
    planner = Planner(local_tape, [approval], work_order,
                      scenario.build_price_list(), scenario.UNSEAL_TABLE)
    result = planner.plan([('D8', ('B', 'C-B1'))])
    assert result['solved'] is False
    failure = result['failures']['D8']
    assert failure['category'] == EVIDENCE_CONTENTION
    for per_version in failure['per_version'].values():
        assert ('D8', 'B', 'C-B1') in per_version['colliding_paths']
        assert per_version['raw_distinguishers'] == []

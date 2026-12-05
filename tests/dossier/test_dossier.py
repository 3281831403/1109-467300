import json
from pathlib import Path

import pytest

import pyld.jsonld as jsonld
from pyld.dossier import (
    ANCHOR_GRAPH,
    ANCHOR_PATH,
    ANCHOR_PERMIT,
    ANCHOR_ROOT,
    DOSSIER_ANCHORS,
    DOSSIER_ROOTS,
    DossierError,
    VOCAB,
    compile_dossier,
)

FIXTURES = Path(__file__).parent / 'fixtures'

ROOT_P = VOCAB + 'root/P'
ROOT_Q = VOCAB + 'root/Q'
ENTITY_R = VOCAB + 'entity/R'
GRAPH_P = 'https://example.test/graph/card-p'
GRAPH_Q = 'https://example.test/graph/card-q'
PERMIT_P = VOCAB + 'permit/p-r-depicts'
PERMIT_Q = VOCAB + 'permit/q-r-catalogues'
DEPICTS = VOCAB + 'depicts'
REFERS_TO = VOCAB + 'refersTo'
CATALOGUES = VOCAB + 'catalogues'
ITEM = VOCAB + 'item'
NOTE = VOCAB + 'collectionNote'
PROVENANCE_NOTE = VOCAB + 'provenanceNote'


def load_fixture(name):
    return json.loads((FIXTURES / name).read_text())


def nodes_by_id(dossier):
    return {node['@id']: node for node in dossier['@graph']}


def test_baseline_full_description_anchored_only_under_p():
    result = compile_dossier(
        load_fixture('archive_p_anchor.jsonld'), [ROOT_P, ROOT_Q]
    )
    dossier = result['dossier']

    graph_nodes = dossier['@graph']
    assert [node['@id'] for node in graph_nodes] == [ROOT_P, ROOT_Q, ENTITY_R]
    assert sum(node['@id'] == ENTITY_R for node in graph_nodes) == 1

    by_id = nodes_by_id(dossier)
    # Only the anchored R carries the licensed full description.
    assert by_id[ENTITY_R][NOTE] == [
        {'@value': 'Full collection note, only licensed under card P.'}
    ]
    # Q's entry keeps a bare reference, never a second full copy.
    assert by_id[ROOT_Q][DEPICTS] == [{'@id': ENTITY_R}]
    assert NOTE not in by_id[ROOT_Q][DEPICTS][0]
    # P's entry is likewise a reference; the full node lives separately.
    assert by_id[ROOT_P][DEPICTS] == [{'@id': ENTITY_R}]
    # R points back at P; the signed relation survives as a reference.
    assert by_id[ENTITY_R][REFERS_TO] == [{'@id': ROOT_P}]

    anchor = result['anchors'][ENTITY_R]
    assert anchor == {
        'root': ROOT_P,
        'graph': GRAPH_P,
        'path': [DEPICTS],
        'permit': PERMIT_P,
    }
    metadata = dossier[DOSSIER_ANCHORS][0]
    assert metadata[ANCHOR_GRAPH] == [{'@id': GRAPH_P}]
    assert metadata[ANCHOR_ROOT] == [{'@id': ROOT_P}]
    assert metadata[ANCHOR_PATH] == [{'@list': [{'@id': DEPICTS}]}]
    assert metadata[ANCHOR_PERMIT] == [{'@id': PERMIT_P}]
    assert dossier[DOSSIER_ROOTS] == [{'@id': ROOT_P}, {'@id': ROOT_Q}]


def test_signed_relations_keep_their_named_graph_provenance():
    result = compile_dossier(
        load_fixture('archive_p_anchor.jsonld'), [ROOT_P, ROOT_Q]
    )
    edges = {
        (r['source'], r['property'], r['target']): r
        for r in result['relations']
    }
    # P depicts R is attested in card-p, Q depicts R and R refersTo P in card-q.
    assert edges[(ROOT_P, DEPICTS, ENTITY_R)]['graph'] == GRAPH_P
    assert edges[(ROOT_Q, DEPICTS, ENTITY_R)]['graph'] == GRAPH_Q
    back_ref = edges[(ENTITY_R, REFERS_TO, ROOT_P)]
    assert back_ref['graph'] == GRAPH_Q
    # The physical edge in card-p is reachable from both entry roots, but it
    # is still reported exactly once.
    assert edges[(ROOT_P, DEPICTS, ENTITY_R)]['roots'] == [ROOT_P, ROOT_Q]
    assert len(result['relations']) == 3


def test_result_and_error_details_are_json_serializable():
    result = compile_dossier(
        load_fixture('archive_p_anchor.jsonld'), [ROOT_P, ROOT_Q]
    )
    json.dumps(result)

    with pytest.raises(DossierError) as exc_info:
        compile_dossier(
            load_fixture('archive_stuck.jsonld'), [ROOT_P, ROOT_Q]
        )
    json.dumps(exc_info.value.details)


def test_same_id_lives_in_two_distinct_named_graphs():
    document = load_fixture('archive_p_anchor.jsonld')
    expanded = jsonld.expand(document)
    graph_ids = [
        entry['@id'] for entry in expanded if '@graph' in entry
    ]
    assert GRAPH_P in graph_ids and GRAPH_Q in graph_ids

    def graph_has_entity(graph_id):
        entry = next(e for e in expanded if e.get('@id') == graph_id)

        def visit(node):
            if isinstance(node, dict):
                if node.get('@id') == ENTITY_R:
                    return True
                return any(visit(v) for v in node.values())
            if isinstance(node, list):
                return any(visit(v) for v in node)
            return False

        return any(visit(node) for node in entry['@graph'])

    # The same @id is attested in two explicitly independent named graphs.
    assert graph_has_entity(GRAPH_P)
    assert graph_has_entity(GRAPH_Q)


def test_swapping_roots_does_not_move_the_anchor():
    document = load_fixture('archive_p_anchor.jsonld')
    p_first = compile_dossier(document, [ROOT_P, ROOT_Q])
    q_first = compile_dossier(document, [ROOT_Q, ROOT_P])

    assert p_first['anchors'] == q_first['anchors']
    assert p_first['anchors'][ENTITY_R]['graph'] == GRAPH_P

    def full_node(result):
        node = next(
            n for n in result['dossier']['@graph'] if n['@id'] == ENTITY_R
        )
        return node.get(NOTE), node.get(REFERS_TO)

    assert full_node(p_first) == full_node(q_first)
    for result in (p_first, q_first):
        nodes = result['dossier']['@graph']
        assert sum(n['@id'] == ENTITY_R for n in nodes) == 1
        assert NOTE not in json.dumps(
            [n for n in nodes if n['@id'] == ROOT_Q]
        )


def test_revoked_p_permit_q_anchor_still_resolves_from_original_entry():
    result = compile_dossier(
        load_fixture('archive_q_anchor.jsonld'), [ROOT_P, ROOT_Q]
    )
    dossier = result['dossier']
    by_id = nodes_by_id(dossier)

    anchor = result['anchors'][ENTITY_R]
    assert anchor == {
        'root': ROOT_Q,
        'graph': GRAPH_Q,
        'path': [CATALOGUES, ITEM],
        'permit': PERMIT_Q,
    }
    # Q's original depicts entry still resolves to the same single entity.
    assert by_id[ROOT_Q][DEPICTS] == [{'@id': ENTITY_R}]
    assert sum(n['@id'] == ENTITY_R for n in dossier['@graph']) == 1
    # The note only exists under the revoked P graph; it must not enter the
    # booklet just because another graph mentions the same @id.
    assert NOTE not in json.dumps(dossier)


def test_no_usable_expansion_path_emits_no_anchor_less_booklet():
    with pytest.raises(DossierError) as exc_info:
        compile_dossier(
            load_fixture('archive_stuck.jsonld'), [ROOT_P, ROOT_Q]
        )

    details = exc_info.value.details
    blocked = details['blocked']
    assert len(blocked) == 1
    entry = blocked[0]
    assert entry['entity'] == ENTITY_R

    relations = entry['relations']
    reachable_roots = set().union(*(r['roots'] for r in relations))
    assert reachable_roots == {ROOT_P, ROOT_Q}
    depicts = next(r for r in relations if r['property'] == DEPICTS)
    assert depicts['source'] == ROOT_P
    assert depicts['graph'] == GRAPH_P

    assert len(entry['permits']) == 1
    stuck_permit = entry['permits'][0]
    assert stuck_permit['id'] == PERMIT_Q
    assert stuck_permit['path'] == [CATALOGUES, ITEM]
    assert stuck_permit['reason']


def test_unlicensed_entity_stays_reference_only():
    result = compile_dossier(
        load_fixture('archive_q_anchor.jsonld'), [ROOT_P, ROOT_Q]
    )
    catalogue_c = VOCAB + 'catalogue/C'
    by_id = nodes_by_id(result['dossier'])
    # No permit covers the catalogue, so it enters only as a relation-bearing
    # reference without any description fields of its own.
    assert catalogue_c in by_id
    assert by_id[catalogue_c] == {
        '@id': catalogue_c,
        ITEM: [{'@id': ENTITY_R}],
    }
    assert catalogue_c not in result['anchors']


def test_dossier_is_valid_json_ld_and_expands_with_pyld():
    result = compile_dossier(
        load_fixture('archive_p_anchor.jsonld'), [ROOT_P, ROOT_Q]
    )
    expanded = jsonld.expand(result['dossier'])
    # The booklet is itself a single Dossier subject.
    assert len(expanded) == 1
    subject = expanded[0]
    assert VOCAB + 'Dossier' in subject['@type']
    referenced = {
        node['@id']
        for node in subject[VOCAB + 'dossierRoot']
    }
    assert referenced == {ROOT_P, ROOT_Q}


def test_two_usable_permits_pick_approval_order_not_root_order():
    document = load_fixture('archive_two_permits.jsonld')
    # In the approval graph the Q permit is listed before the P permit.
    p_first = compile_dossier(document, [ROOT_P, ROOT_Q])
    q_first = compile_dossier(document, [ROOT_Q, ROOT_P])

    for result in (p_first, q_first):
        anchor = result['anchors'][ENTITY_R]
        assert anchor['graph'] == GRAPH_Q
        assert anchor['permit'] == PERMIT_Q
        anchor_node = next(
            n for n in result['dossier']['@graph'] if n['@id'] == ENTITY_R
        )
        assert anchor_node[PROVENANCE_NOTE] == [
            {'@value': 'Q-side provenance, licensed under card Q.'}
        ]
        # The P-graph-only note is not pulled into the Q-anchored full node.
        assert NOTE not in anchor_node
        assert sum(
            n['@id'] == ENTITY_R for n in result['dossier']['@graph']
        ) == 1


def test_pre_expanded_document_uses_pyld_expansion_equivalently():
    document = load_fixture('archive_p_anchor.jsonld')
    from_dict = compile_dossier(document, [ROOT_P, ROOT_Q])
    from_expanded = compile_dossier(
        jsonld.expand(document), [ROOT_P, ROOT_Q]
    )
    assert from_expanded['anchors'] == from_dict['anchors']
    assert from_expanded['dossier'] == from_dict['dossier']

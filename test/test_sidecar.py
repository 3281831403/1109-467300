import json

import pytest

import geobuf
from geobuf import (GeobufSidecarError, HeightLocalizationError,
                    HeightSidecar, RingClosureConflictError,
                    SidecarMismatchError, apply_sidecar, pairing_report,
                    verify_sidecar)


def make_collection():
    return {
        'type': 'GeometryCollection',
        'geometries': [
            {'type': 'LineString', 'coordinates': [[10, 20], [11, 21]]},
            {'type': 'Polygon',
             'coordinates': [[[0, 0], [1, 0], [1, 1], [0, 0]]]},
            {'type': 'LineString', 'coordinates': [[0, 0, 0], [1, 1, 3]]},
        ],
    }


def test_legacy_payload_and_sidecar_roundtrip():
    source = make_collection()
    pbf, sidecar = geobuf.encode(source, sidecar=True)

    legacy = geobuf.decode(pbf)
    assert legacy['geometries'][0]['coordinates'] == [[10.0, 20.0], [11.0, 21.0]]
    assert legacy['geometries'][2]['coordinates'] == [[0.0, 0.0], [1.0, 1.0]]

    restored = geobuf.decode(pbf, sidecar=sidecar)
    assert restored['geometries'][0]['coordinates'] == [[10.0, 20.0], [11.0, 21.0]]
    assert restored['geometries'][2]['coordinates'] == [[0.0, 0.0, 0],
                                                        [1.0, 1.0, 3]]


def test_measured_zero_is_kept_and_missing_height_is_not_zero():
    pbf, sidecar = geobuf.encode(make_collection(), sidecar=True)
    restored = geobuf.decode(pbf, sidecar=sidecar)
    assert len(restored['geometries'][0]['coordinates'][0]) == 2
    assert len(restored['geometries'][0]['coordinates'][1]) == 2
    assert restored['geometries'][2]['coordinates'][0] == [0.0, 0.0, 0]
    assert restored['geometries'][2]['coordinates'][1] == [1.0, 1.0, 3]


def test_ring_closure_height_conflict_is_reported():
    source = {'type': 'Polygon',
              'coordinates': [[[0, 0, 5], [1, 0, 6], [1, 1, 7], [0, 0, 8]]]}
    with pytest.raises(RingClosureConflictError) as error:
        geobuf.encode(source, sidecar=True)
    assert error.value.ring == 0
    assert error.value.first == [0, 0, 5]
    assert error.value.closing == [0, 0, 8]


def test_ring_closure_xy_conflict_is_reported():
    source = {'type': 'Polygon',
              'coordinates': [[[0, 0], [1, 0], [1, 1], [0.25, 0]]]}
    with pytest.raises(RingClosureConflictError) as error:
        geobuf.encode(source, sidecar=True)
    assert error.value.first[:2] == [0, 0]
    assert error.value.closing[:2] == [0.25, 0]


def test_duplicate_feature_id_uses_structural_occurrence():
    source = {
        'type': 'FeatureCollection',
        'features': [
            {'type': 'Feature', 'id': 'dup', 'properties': {'n': 1},
             'geometry': {'type': 'Polygon',
                          'coordinates': [[[0, 0, 1], [4, 0, 2], [4, 4, 3],
                                           [0, 0, 1]]]}},
            {'type': 'Feature', 'id': 'dup', 'properties': {'n': 2},
             'geometry': {'type': 'Polygon',
                          'coordinates': [[[10, 0, 7], [14, 0, 8], [14, 4, 9],
                                           [10, 0, 7]]]}},
        ],
    }
    pbf, sidecar = geobuf.encode(source, sidecar=True)
    payload = geobuf.decode(pbf)
    payload['features'] = payload['features'][1:]

    selected = HeightSidecar.loads(sidecar).select(features=[1])
    restored = apply_sidecar(payload, selected)
    ring = restored['features'][0]['geometry']['coordinates'][0]
    assert ring == [[10.0, 0.0, 7], [14.0, 0.0, 8], [14.0, 4.0, 9],
                    [10.0, 0.0, 7]]


def test_partial_selection_restores_only_bound_blocks():
    source = {
        'type': 'FeatureCollection',
        'features': [
            {'type': 'Feature', 'id': 'a',
             'geometry': {'type': 'LineString',
                          'coordinates': [[0, 0, 1], [1, 1, 2]]}},
            {'type': 'Feature', 'id': 'b',
             'geometry': {'type': 'LineString',
                          'coordinates': [[10, 10, 3], [11, 11, 4]]}},
        ],
    }
    pbf, sidecar = geobuf.encode(source, sidecar=True)
    payload = geobuf.decode(pbf)

    selected = HeightSidecar.loads(sidecar).select(features=[1])
    assert len(selected) == 1
    restored = apply_sidecar(payload, selected)
    assert restored['features'][0]['geometry']['coordinates'] == [[0.0, 0.0],
                                                                   [1.0, 1.0]]
    assert restored['features'][1]['geometry']['coordinates'] == [[10.0, 10.0, 3],
                                                                   [11.0, 11.0, 4]]


def test_old_payload_can_check_pairing_without_new_heights():
    pbf, sidecar = geobuf.encode(make_collection(), sidecar=True)
    payload = geobuf.decode(pbf)
    assert verify_sidecar(payload, sidecar)
    assert pairing_report(payload, sidecar).fully_paired

    other = geobuf.decode(geobuf.encode(
        {'type': 'Point', 'coordinates': [9, 9]}))
    assert not verify_sidecar(other, sidecar)


def test_unrelated_payload_is_rejected():
    _, sidecar = geobuf.encode(make_collection(), sidecar=True)
    other = geobuf.decode(geobuf.encode(
        {'type': 'Point', 'coordinates': [9, 9]}))
    with pytest.raises(GeobufSidecarError):
        apply_sidecar(other, sidecar)


def test_wrong_root_kind_is_reported_as_mismatch():
    _, sidecar = geobuf.encode(make_collection(), sidecar=True)
    other = geobuf.decode(geobuf.encode(
        {'type': 'FeatureCollection', 'features': []}))
    with pytest.raises(SidecarMismatchError):
        apply_sidecar(other, sidecar)


def test_localization_failure_names_actual_ring():
    source = {'type': 'FeatureCollection', 'features': [
        {'type': 'Feature', 'id': 'a',
         'geometry': {'type': 'Polygon',
                      'coordinates': [[[0, 0, 1], [1, 0, 2], [1, 1, 3],
                                       [0, 0, 1]]]}},
    ]}
    pbf, sidecar = geobuf.encode(source, sidecar=True)
    payload = geobuf.decode(pbf)
    payload['features'][0]['geometry']['coordinates'][0][0][0] = 99

    with pytest.raises(HeightLocalizationError) as error:
        apply_sidecar(payload, sidecar)
    assert error.value.feature == 0
    assert error.value.ring == 0
    assert 'ring 0' in str(error.value)


def test_symbolic_description_dimensions_are_reported():
    source = {
        'type': 'FeatureCollection',
        'features': [
            {'type': 'Feature', 'geometry': {
                'type': 'Point', 'coordinates': [1, 2, 3]}},
        ],
    }
    pbf, sidecar = geobuf.encode(source, sidecar=True)
    document = HeightSidecar.loads(sidecar)
    assert document.max_dimensions == 3
    restored = geobuf.decode(pbf, sidecar=sidecar)
    assert restored['features'][0]['geometry']['coordinates'] == [1.0, 2.0, 3]


def test_sidecar_json_roundtrip():
    _, sidecar = geobuf.encode(make_collection(), sidecar=True)
    loaded = HeightSidecar.loads(sidecar)
    assert HeightSidecar.loads(loaded.dumps()).to_dict() == loaded.to_dict()
    json.loads(loaded.dumps())


def test_closed_ring_restores_consistent_height():
    source = {'type': 'Polygon',
              'coordinates': [[[0, 0, 5], [2, 0, 6], [2, 2, 7], [0, 0, 5]]]}
    pbf, sidecar = geobuf.encode(source, sidecar=True)
    restored = geobuf.decode(pbf, sidecar=sidecar)
    assert restored['coordinates'][0][0] == [0.0, 0.0, 5]
    assert restored['coordinates'][0][-1] == [0.0, 0.0, 5]


def test_ring_without_heights_does_not_imply_zero():
    source = {'type': 'Polygon',
              'coordinates': [[[0, 0], [2, 0], [2, 2], [0, 0]]]}
    pbf, sidecar = geobuf.encode(source, sidecar=True)
    document = HeightSidecar.loads(sidecar)
    assert document.features == []
    restored = geobuf.decode(pbf, sidecar=sidecar)
    assert all(len(vertex) == 2 for vertex in restored['coordinates'][0])


def test_reordered_features_use_signatures_not_ids():
    source = {'type': 'FeatureCollection', 'features': [
        {'type': 'Feature', 'id': 'same',
         'geometry': {'type': 'Point', 'coordinates': [1, 2, 0]}},
        {'type': 'Feature', 'id': 'same',
         'geometry': {'type': 'LineString',
                      'coordinates': [[0, 0, 5], [1, 1, 6]]}},
    ]}
    pbf, sidecar = geobuf.encode(source, sidecar=True)
    payload = geobuf.decode(pbf)
    payload['features'].reverse()

    restored = apply_sidecar(payload, sidecar)
    assert restored['features'][0]['geometry']['coordinates'] == [
        [0.0, 0.0, 5], [1.0, 1.0, 6]]
    assert restored['features'][1]['geometry']['coordinates'] == [1.0, 2.0, 0]


def test_reordered_rings_keep_their_own_heights():
    source = {'type': 'MultiPolygon', 'coordinates': [
        [[[0, 0, 1], [2, 0, 2], [2, 2, 3], [0, 0, 1]]],
        [[[10, 0, 7], [12, 0, 8], [12, 2, 9], [10, 0, 7]]],
    ]}
    pbf, sidecar = geobuf.encode(source, sidecar=True)
    payload = geobuf.decode(pbf)
    payload['coordinates'].reverse()

    restored = apply_sidecar(payload, sidecar)
    assert restored['coordinates'][0][0][0] == [10.0, 0.0, 7]
    assert restored['coordinates'][1][0][0] == [0.0, 0.0, 1]


def test_reordered_geometry_children_keep_their_own_heights():
    source = make_collection()
    pbf, sidecar = geobuf.encode(source, sidecar=True)
    payload = geobuf.decode(pbf)
    payload['geometries'].reverse()

    restored = apply_sidecar(payload, sidecar)
    assert restored['geometries'][0]['coordinates'][0] == [0.0, 0.0, 0]
    assert restored['geometries'][2]['coordinates'][0] == [10.0, 20.0]


def test_duplicate_id_after_deleting_first_and_reselecting_ring():
    source = {'type': 'FeatureCollection', 'features': [
        {'type': 'Feature', 'id': 'dup', 'geometry': {
            'type': 'MultiPolygon', 'coordinates': [
                [[[0, 0, 90], [4, 0, 91], [4, 4, 92], [0, 0, 90]]],
                [[[20, 0, 70], [24, 0, 71], [24, 4, 72], [20, 0, 70]]],
            ]}},
        {'type': 'Feature', 'id': 'dup', 'geometry': {
            'type': 'Polygon',
            'coordinates': [[[30, 0, 1], [34, 0, 2], [34, 4, 3],
                             [30, 0, 1]]]}},
    ]}
    pbf, sidecar = geobuf.encode(source, sidecar=True)
    payload = geobuf.decode(pbf)
    payload['features'] = payload['features'][1:]

    selected = HeightSidecar.loads(sidecar).select(features=[1])
    restored = apply_sidecar(payload, selected)
    assert restored['features'][0]['geometry']['coordinates'][0] == [
        [30.0, 0.0, 1], [34.0, 0.0, 2], [34.0, 4.0, 3], [30.0, 0.0, 1]]

    # Only the surviving duplicate's block was selected; nothing from the
    # deleted feature can leak into it.
    assert len(selected) == 1
    assert selected.features[0]['occurrence'] == 1


def test_missing_height_is_null_not_zero():
    source = {'type': 'MultiLineString', 'coordinates': [
        [[0, 0], [1, 1]],
        [[0, 0, 0], [1, 1, 3]],
    ]}
    pbf, sidecar = geobuf.encode(source, sidecar=True)
    document = HeightSidecar.loads(sidecar)
    parts = document.features[0]['geometries'][0]['parts']
    assert len(parts) == 1
    assert parts[0]['line'] == 1
    assert parts[0]['heights'] == [[0], [3]]
    assert parts[0]['dimensions'] == [3, 3]
    restored = geobuf.decode(pbf, sidecar=sidecar)
    assert restored['coordinates'][0] == [[0.0, 0.0], [1.0, 1.0]]
    assert restored['coordinates'][1] == [[0.0, 0.0, 0], [1.0, 1.0, 3]]


def test_sidecar_can_be_saved_and_loaded_from_a_path(tmpdir):
    pbf, sidecar = geobuf.encode(make_collection(), sidecar=True)
    path = tmpdir.join('heights.json')
    HeightSidecar.loads(sidecar).save(str(path))

    loaded = HeightSidecar.load(str(path))
    restored = geobuf.decode(pbf, sidecar=str(path))
    assert restored['geometries'][2]['coordinates'][1] == [1.0, 1.0, 3]
    assert len(loaded) == 1


def test_sidecar_with_partial_payload_reports_unmatched_block():
    source = {'type': 'FeatureCollection', 'features': [
        {'type': 'Feature', 'geometry': {
            'type': 'Point', 'coordinates': [1, 2, 3]}},
        {'type': 'Feature', 'geometry': {
            'type': 'Point', 'coordinates': [4, 5, 6]}},
    ]}
    pbf, sidecar = geobuf.encode(source, sidecar=True)
    payload = geobuf.decode(pbf)
    payload['features'] = payload['features'][:1]

    report = pairing_report(payload, sidecar)
    assert (report.matched, report.unmatched, report.total) == (1, 1, 2)
    assert not verify_sidecar(payload, sidecar)
    with pytest.raises(SidecarMismatchError) as error:
        apply_sidecar(payload, sidecar)
    assert '1 of 2' in str(error.value)

    selected = HeightSidecar.loads(sidecar).select(features=[0])
    assert verify_sidecar(payload, selected)
    assert apply_sidecar(payload, selected)['features'][0]['geometry'][
        'coordinates'] == [1.0, 2.0, 3]


def test_allow_unmatched_leaves_orphan_blocks_unapplied():
    source = {'type': 'FeatureCollection', 'features': [
        {'type': 'Feature', 'geometry': {
            'type': 'Point', 'coordinates': [1, 2, 3]}},
        {'type': 'Feature', 'geometry': {
            'type': 'Point', 'coordinates': [4, 5, 6]}},
    ]}
    pbf, sidecar = geobuf.encode(source, sidecar=True)
    payload = geobuf.decode(pbf)
    payload['features'] = payload['features'][:1]

    restored = apply_sidecar(payload, sidecar, allow_unmatched=True)
    assert len(restored['features']) == 1
    assert restored['features'][0]['geometry']['coordinates'] == [1.0, 2.0, 3]

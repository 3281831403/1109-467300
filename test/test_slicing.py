import json

import pytest

from geobuf import Decoder, Encoder
from geobuf.slicing import ArchiveIndex, SliceError, slice_ring, slice_ring_info


def square_archive():
    return {
        'type': 'Polygon',
        'coordinates': [[[0, 0], [8, 0], [8, 8], [0, 8], [0, 0]]],
    }


def read_line(pbf):
    obj = Decoder().decode(pbf)
    assert obj['type'] == 'LineString'
    return obj['coordinates']


def test_forward_two_edges_from_third_vertex():
    archive = Encoder().encode(square_archive())
    result = slice_ring_info(archive, start=3, direction='forward', edges=2)

    assert result.vertex_indices == (3, 0, 1)
    assert result.coordinates == ((0, 8000000), (0, 0), (8000000, 0))
    assert result.first_vertex == (0, 8000000)
    assert read_line(result.data) == [[0.0, 8.0], [0.0, 0.0], [8.0, 0.0]]


def test_reverse_two_edges_is_exact_reverse_image():
    archive = Encoder().encode(square_archive())
    forward = slice_ring_info(archive, start=3, direction=1, edges=2)
    reverse = slice_ring_info(archive, start=1, direction=-1, edges=2)

    assert reverse.vertex_indices == tuple(reversed(forward.vertex_indices))
    assert reverse.coordinates == tuple(reversed(forward.coordinates))
    assert read_line(reverse.data) == list(reversed(read_line(forward.data)))


def test_destination_decoder_opens_each_piece_by_itself():
    archive = Encoder().encode(square_archive())
    for start, direction, edges in ((3, 1, 2), (1, -1, 2), (0, 1, 4), (3, 0, 1)):
        pbf = slice_ring(archive, start=start, direction=direction, edges=edges)
        obj = Decoder().decode(pbf)
        assert obj['type'] == 'LineString'
        assert len(obj['coordinates']) == edges + 1
        assert obj['coordinates'][0] == [
            value / 1000000.0 for value in
            slice_ring_info(archive, start=start, direction=direction,
                            edges=edges).first_vertex
        ]


def test_original_archive_is_not_rewritten():
    archive = Encoder().encode(square_archive())
    before = bytes(archive)
    piece = slice_ring(archive, start=3, direction=1, edges=2)
    assert archive == before
    assert piece != b''


def complex_archive():
    feature_a = {
        'type': 'Feature',
        'id': 7,
        'properties': {'plot': 'first'},
        'geometry': {
            'type': 'MultiPolygon',
            'coordinates': [
                [[[0, 0], [16, 0], [16, 16], [0, 16], [0, 0]],
                 [[4, 4], [4, 12], [12, 12], [12, 4], [4, 4]]],
                [[[100, 100], [140, 100], [140, 140], [100, 140], [100, 100]]],
            ],
        },
    }
    feature_b = {
        'type': 'Feature',
        'id': 7,
        'properties': {'plot': 'second'},
        'geometry': {
            'type': 'MultiPolygon',
            'coordinates': [
                [[[200, 200], [240, 200], [240, 240], [200, 240], [200, 200]],
                 [[208, 208], [208, 232], [232, 232], [232, 208], [208, 208]]],
                [[[300, 300], [320, 300], [320, 320], [300, 320], [300, 300]]],
            ],
        },
    }
    return {
        'type': 'FeatureCollection',
        'features': [feature_a, feature_b],
    }


def test_same_id_features_select_later_occurrence_ring():
    archive = Encoder().encode(complex_archive())
    index = ArchiveIndex(archive)
    assert [feature.id for feature in index.features] == [7, 7]

    first = index.slice(feature_id=7, occurrence=0, polygon=0, ring=0,
                        start=2, direction=1, edges=2, return_result=True)
    second = index.slice(feature_id=7, occurrence=1, polygon=0, ring=0,
                         start=2, direction=1, edges=2, return_result=True)

    assert first.coordinates == ((16000000, 16000000), (0, 16000000), (0, 0))
    assert second.coordinates == ((240000000, 240000000),
                                  (200000000, 240000000),
                                  (200000000, 200000000))
    assert read_line(second.data) == [[240.0, 240.0], [200.0, 240.0],
                                      [200.0, 200.0]]


def test_inner_ring_is_selected_structurally():
    archive = Encoder().encode(complex_archive())
    result = slice_ring_info(archive, feature_id=7, occurrence=1,
                             polygon=0, ring=1, start=0, direction=1, edges=4)

    assert result.coordinates == ((208000000, 208000000),
                                  (208000000, 232000000),
                                  (232000000, 232000000),
                                  (232000000, 208000000),
                                  (208000000, 208000000))
    assert read_line(result.data) == [[208.0, 208.0], [208.0, 232.0],
                                      [232.0, 232.0], [232.0, 208.0],
                                      [208.0, 208.0]]


def test_same_id_occurrence_picks_second_feature_in_prompt_bag():
    archive = Encoder().encode(complex_archive())
    result = slice_ring_info(archive, feature_id=7, occurrence=1,
                             polygon=0, ring=0, start=3, direction=1, edges=2)
    assert result.ring.feature_index == 1
    assert result.vertex_indices == (3, 0, 1)
    assert result.coordinates[0] == (200000000, 240000000)
    assert read_line(result.data)[0] == [200.0, 240.0]


def test_second_polygon_ring_is_selected_structurally():
    archive = Encoder().encode(complex_archive())
    result = slice_ring_info(archive, feature_id=7, occurrence=1,
                             polygon=1, ring=0, start=0, direction=1, edges=1)
    assert result.coordinates == ((300000000, 300000000),
                                  (320000000, 300000000))


def test_duplicate_real_tail_vertex_survives_as_two_vertices():
    archive = Encoder().encode({
        'type': 'Polygon',
        'coordinates': [[[0, 0], [8, 0], [8, 8], [0, 8], [0, 8], [0, 0]]],
    })
    index = ArchiveIndex(archive)
    ring = index.rings[0]
    assert ring.vertex_count == 5
    assert ring.first_coord == (0, 0)

    result = index.slice(start=3, direction=1, edges=1, return_result=True)
    assert result.vertex_indices == (3, 4)
    assert result.coordinates == ((0, 8000000), (0, 8000000))
    assert read_line(result.data) == [[0.0, 8.0], [0.0, 8.0]]


def test_slice_crossing_implicit_close_returns_real_first_vertex():
    archive = Encoder().encode(square_archive())
    result = slice_ring_info(archive, start=3, direction=1, edges=2)
    assert result.vertex_indices == (3, 0, 1)
    assert result.coordinates[1] == (0, 0)
    assert read_line(result.data)[1] == [0.0, 0.0]

    reverse = slice_ring_info(archive, start=0, direction=-1, edges=1)
    assert reverse.vertex_indices == (0, 3)
    assert reverse.coordinates == ((0, 0), (0, 8000000))


def big_archive(points=2048):
    # A plain square-like ring whose tail sits far after vertex zero.
    outer = [[i, 0] for i in range(points)]
    outer.append([points - 1, 0])
    outer.append(outer[0])
    return Encoder().encode({
        'type': 'Polygon',
        'coordinates': [outer],
    }, precision=0), points


def test_near_tail_slice_resumes_from_sparse_checkpoint():
    archive, points = big_archive()
    index = ArchiveIndex(archive, checkpoint_interval=64)
    ring = index.rings[0]
    assert ring.vertex_count == points + 1
    assert len(ring.checkpoints) <= (points / 64) + 2
    assert index.coordinate_values_stored == len(ring.checkpoints) * 2

    result = index.slice(start=points - 1, direction=1, edges=1, return_result=True)
    assert result.vertex_indices == (points - 1, points)
    assert result.first_vertex == (points - 1, 0)
    assert result.last_vertex == (points - 1, 0)
    assert result.decoded_vertices <= 64
    assert result.checkpoint_interval == 64
    assert result.checkpoint_positions[0] > ring.byte_start
    skipped_from_zero = result.checkpoint_positions[0] - ring.byte_start
    assert skipped_from_zero > 0
    assert result.read_start_byte == result.checkpoint_positions[0]
    assert result.read_end_byte <= result.read_start_byte + 200

    reopened = Decoder().decode(result.data)
    assert reopened['type'] == 'LineString'
    assert reopened['coordinates'][0] == [float(points - 1), 0.0]
    assert reopened['coordinates'] == [[float(points - 1), 0.0],
                                       [float(points - 1), 0.0]]


def test_large_ring_wrap_slice_reopens_standalone():
    archive, points = big_archive()
    index = ArchiveIndex(archive, checkpoint_interval=64)
    result = index.slice(start=points, direction=1, edges=1, return_result=True)
    assert result.vertex_indices == (points, 0)
    assert reopened_points(result.data) == [[float(points - 1), 0.0], [0.0, 0.0]]


def reopened_points(pbf):
    return Decoder().decode(pbf)['coordinates']


def test_precision_and_dimensions_are_inherited():
    archive = Encoder().encode({
        'type': 'Polygon',
        'coordinates': [[[0, 0, 5], [8, 0, 6], [8, 8, 7], [0, 8, 8], [0, 0, 5]]],
    }, precision=3, dim=3)
    result = slice_ring_info(archive, start=2, direction=1, edges=2)
    assert result.precision == 3
    assert result.dimensions == 3
    piece = Decoder().decode(result.data)
    assert piece['coordinates'] == [[8.0, 8.0, 7.0], [0.0, 8.0, 8.0],
                                    [0.0, 0.0, 5.0]]


def test_invalid_reference_is_reported():
    archive = Encoder().encode(square_archive())
    with pytest.raises(SliceError):
        slice_ring(archive, start=4)
    with pytest.raises(SliceError):
        slice_ring(archive, ring=1)
    with pytest.raises(SliceError):
        slice_ring(archive, direction='sideways')


def test_every_stored_fixture_ring_matches_its_decoded_ring():
    import glob
    import os
    root = os.path.dirname(__file__)
    for path in glob.glob(os.path.join(root, 'fixtures', '*.json')):
        if os.path.basename(path) == 'precision.json':
            continue
        source = json.loads(open(path).read())
        archive = Encoder().encode(source)
        index = ArchiveIndex(archive)
        decoded = Decoder().decode(archive)
        geometries = ([feature['geometry'] for feature in decoded['features']]
                      if decoded.get('type') == 'FeatureCollection'
                      else [decoded['geometry']] if decoded.get('type') == 'Feature'
                      else [decoded])
        for feature_index, feature in enumerate(index.features):
            geometry = geometries[feature_index]
            if feature.geometry_name not in ('Polygon', 'MultiPolygon'):
                continue
            for polygon in feature.polygons:
                for ring in polygon.rings:
                    if feature.geometry_name == 'Polygon':
                        full_ring = geometry['coordinates'][polygon.polygon_index]
                    else:
                        full_ring = geometry['coordinates'][polygon.polygon_index][ring.ring_index]
                    result = index.slice(feature=feature_index,
                                         polygon=polygon.polygon_index,
                                         ring=ring.ring_index, start=0,
                                         direction=1, edges=ring.vertex_count - 1,
                                         return_result=True)
                    assert [[value / 1e6 for value in coord]
                            for coord in result.coordinates] == full_ring[:-1]


def test_feature_id_string_and_integer_spellings_match():
    archive = Encoder().encode({
        'type': 'FeatureCollection',
        'features': [
            {'type': 'Feature', 'id': 'plot-7', 'geometry': square_archive()},
            {'type': 'Feature', 'id': 7, 'geometry': square_archive()},
        ],
    })
    index = ArchiveIndex(archive)
    assert index.resolve(feature_id='7').feature_id == 7
    assert index.resolve(feature_id=7).feature_id == 7
    exact = index.resolve(feature_id='plot-7')
    assert exact.feature_id == 'plot-7'

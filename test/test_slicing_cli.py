import json

from click.testing import CliRunner

import geobuf
from geobuf.scripts.cli import cli


def square_file(tmp_path):
    path = tmp_path / 'archive.pbf'
    path.write_bytes(geobuf.encode({
        'type': 'Polygon',
        'coordinates': [[[0, 0], [8, 0], [8, 8], [0, 8], [0, 0]]],
    }))
    return str(path)


def test_cli_slice_and_decode(tmp_path):
    archive = square_file(tmp_path)
    runner = CliRunner()
    result = runner.invoke(cli, ['slice-ring', archive, '--start', '3',
                                 '--direction', 'forward', '--edges', '2'])
    assert result.exit_code == 0
    assert result.stdout_bytes != b''
    reopened = runner.invoke(cli, ['decode'], input=result.stdout_bytes)
    assert reopened.exit_code == 0
    assert json.loads(reopened.output)['coordinates'] == [
        [0.0, 8.0], [0.0, 0.0], [8.0, 0.0]]


def test_cli_reverse_slice(tmp_path):
    archive = square_file(tmp_path)
    runner = CliRunner()
    result = runner.invoke(cli, ['slice-ring', archive, '--start', '1',
                                 '--direction', 'reverse', '--edges', '2'])
    assert result.exit_code == 0
    reopened = runner.invoke(cli, ['decode'], input=result.stdout_bytes)
    assert json.loads(reopened.output)['coordinates'] == [
        [8.0, 0.0], [0.0, 0.0], [0.0, 8.0]]


def test_cli_piece_file_reopens_and_archive_stays(tmp_path):
    archive = square_file(tmp_path)
    original = open(archive, 'rb').read()
    runner = CliRunner()
    result = runner.invoke(cli, ['slice-ring', archive, '--start', '3',
                                 '--direction', 'forward', '--edges', '2'])
    assert result.exit_code == 0
    piece_path = tmp_path / 'piece.pbf'
    piece_path.write_bytes(result.stdout_bytes)

    reopened = geobuf.decode(piece_path.read_bytes())
    assert reopened['type'] == 'LineString'
    assert reopened['coordinates'][0] == [0.0, 8.0]
    assert open(archive, 'rb').read() == original

    info = runner.invoke(cli, ['index', archive, '--json-output'])
    ring = json.loads(info.output)['features'][0]['polygons'][0]['rings'][0]
    assert ring['byte_start'] < ring['byte_end'] <= len(original)


def test_cli_index_json(tmp_path):
    archive = square_file(tmp_path)
    runner = CliRunner()
    result = runner.invoke(cli, ['index', archive, '--json-output'])
    assert result.exit_code == 0
    payload = json.loads(result.output)
    ring = payload['features'][0]['polygons'][0]['rings'][0]
    assert ring['vertices'] == 4
    assert ring['first'] == [0, 0]
    assert ring['checkpoints'] >= 1


def test_cli_index_text(tmp_path):
    archive = square_file(tmp_path)
    runner = CliRunner()
    result = runner.invoke(cli, ['index', archive])
    assert result.exit_code == 0
    assert 'features=1 rings=1' in result.output
    assert 'vertices=4' in result.output


def test_cli_slice_reports_bad_reference(tmp_path):
    archive = square_file(tmp_path)
    runner = CliRunner()
    result = runner.invoke(cli, ['slice-ring', archive, '--start', '4'])
    assert result.exit_code == 1

import json
from pathlib import Path

import h3
import pytest

from offline_manifest import (
    Row,
    build_work_order,
    load_fixture,
    minimum_manifest,
    verify_fixture,
)
from offline_manifest.core import expand_cell, group_coverage
from offline_manifest.verify import _trace_expansion
from offline_manifest.receiver import check


@pytest.fixture
def fixture():
    path = Path(__file__).parents[1] / 'fixtures' / 'pentagon_neighbourhood.json'
    return load_fixture(path)


def test_fixture_universe_matches_native_expansion(fixture):
    universe = expand_cell('8009fffffffffff', fixture.target_resolution)
    assert universe == fixture.universe
    assert len(universe) == 41


def test_native_expansion_only_touches_named_cells(fixture):
    trace_sources: set[str] = set()
    for row in fixture.signed_manifest:
        trace_sources.add(row.cell)
        children = h3.uncompact_cells([row.cell], fixture.target_resolution)
        assert children
    assert trace_sources == {
        '81083ffffffffff',
        '8108bffffffffff',
        '8108fffffffffff',
        '81093ffffffffff',
        '81097ffffffffff',
        '8109bffffffffff',
        '820887fffffffff',
        '820907fffffffff',
    }
    assert len(h3.uncompact_cells(['81083ffffffffff'], 2)) == 6  # pentagon
    assert len(h3.uncompact_cells(['8108bffffffffff'], 2)) == 7  # hexagon


def test_signed_manifest_reproduces_both_groups(fixture):
    rows = fixture.signed_manifest
    for group in fixture.teams:
        assert group_coverage(
            rows, group, fixture.target_resolution
        ) == fixture.expected(group)
    verification = verify_fixture(fixture, rows)
    assert verification.valid
    assert not verification.row_limit_ok


def test_withdrawals_keep_only_the_other_group(fixture):
    rows = fixture.signed_manifest
    verification = verify_fixture(fixture, rows)
    red, blue = verification.scenarios

    red_after = _trace_expansion(tuple(r for r in rows if r.group != 'red'), fixture)[0]
    blue_after = _trace_expansion(
        tuple(r for r in rows if r.group != 'blue'), fixture
    )[0]
    assert red_after == fixture.expected('blue')
    assert blue_after == fixture.expected('red')

    shared_raw = (
        set(fixture.teams['red']['sampled_raw'])
        & set(fixture.teams['blue']['sampled_raw'])
    )
    assert len(shared_raw) == 14
    shared_actual = fixture.expected('red') & fixture.expected('blue')
    assert len(shared_actual) == 12
    assert '820887fffffffff' in fixture.expected('blue')
    assert '820887fffffffff' not in fixture.expected('red')
    assert '820907fffffffff' in fixture.expected('red')
    assert '820907fffffffff' not in fixture.expected('blue')

    assert len(red.coverage) == 27 and len(red.unavailable) == 14
    assert len(blue.coverage) == 26 and len(blue.unavailable) == 15
    assert json.dumps(sorted(red.unavailable)) == json.dumps(
        sorted(fixture.universe - fixture.expected('blue'))
    )


def test_minimum_manifest_is_ten_rows_and_reuses_signed_rows(fixture):
    manifest = minimum_manifest(fixture)
    assert manifest.feasible
    assert manifest.row_count == 10
    assert manifest.signed_rows_reused == 10
    assert verify_fixture(fixture, manifest.rows).valid

    per_group = {group: 0 for group in fixture.teams}
    for row in manifest.rows:
        per_group[row.group] += 1
    assert per_group == {'red': 5, 'blue': 5}


def test_insufficient_page_limit_reports_shortage_and_blockers(fixture):
    report = build_work_order(fixture)
    assert report['page_row_limit'] == 9
    assert report['minimum_rows'] == 10
    assert not report['minimum_fits']
    assert report['shortage']

    blocked = report['blocked_includes']
    assert {entry['cell'] for entry in blocked['red']} == {
        '8009fffffffffff', '8108fffffffffff', '8109bffffffffff',
    }
    assert {entry['cell'] for entry in blocked['blue']} == {
        '8009fffffffffff', '81083ffffffffff', '81097ffffffffff',
    }
    root_red = next(
        entry for entry in blocked['red']
        if entry['cell'] == '8009fffffffffff'
    )
    assert len(root_red['excess']) == 15
    assert len(root_red['blocked']) == 14
    assert '820887fffffffff' not in root_red['blocked']


def test_rows_outside_the_allowlist_are_rejected(fixture):
    rows = fixture.signed_manifest + (Row('red', 'include', '820907fffffffff'),)
    with pytest.raises(ValueError, match='not allowed'):
        verify_fixture(fixture, rows)


def test_deduction_outside_its_group_does_not_affect_the_other_group(fixture):
    rows = tuple(
        row for row in fixture.signed_manifest
        if not (row.group == 'blue' and row.role == 'deduct')
    )

    blue_rows = tuple(row for row in rows if row.group == 'blue')
    blue_coverage = group_coverage(blue_rows, 'blue', fixture.target_resolution)
    assert '820887fffffffff' in blue_coverage
    assert '820907fffffffff' in blue_coverage
    red_rows = tuple(row for row in rows if row.group == 'red')
    red_coverage = group_coverage(red_rows, 'red', fixture.target_resolution)
    assert '820887fffffffff' not in red_coverage
    assert red_coverage == fixture.expected('red')


def test_receiver_matches_solver_result(fixture):
    path = Path(__file__).parents[1] / 'fixtures' / 'pentagon_neighbourhood.json'
    data = json.loads(path.read_text())
    result = check(
        data, data['signed_manifest'], fixture.target_resolution, fixture.universe
    )
    assert result['ok']
    assert len(result['combined']) == 41
    assert len(result['withdrawals']['red']['unavailable']) == 14
    assert len(result['withdrawals']['blue']['unavailable']) == 15

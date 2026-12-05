from __future__ import annotations

from dataclasses import dataclass

from .core import Fixture, Row, expand_cell, group_coverage
from .optimizer import Manifest, limit_sensitivity, minimum_manifest, unusable_includes
from .verify import Scenario, Verification, verify_fixture


def _lines(cells: frozenset[str], limit: int | None = None) -> list[str]:
    ordered = sorted(cells)
    if limit is not None:
        ordered = ordered[:limit]
    return ordered


def _row_table(rows: tuple[Row, ...], target_resolution: int) -> list[str]:
    lines = [
        '| # | group | role | cell | children at target |',
        '|---|-------|------|------|--------------------|',
    ]
    for index, row in enumerate(rows, 1):
        lines.append(
            f'| {index} | {row.group} | {row.role} | {row.cell} | '
            f'{len(expand_cell(row.cell, target_resolution))} |'
        )
    return lines


def _scenario_table(verification: Verification, limit: int = 80) -> list[str]:
    lines = [
        '| scenario | rows kept | covered | unavailable | expansion sources |',
        '|----------|-----------|---------|-------------|-------------------|',
    ]
    lines.append(
        f'| full | {len(verification.rows)} | {len(verification.combined)} | '
        f'{len(verification.fixture.universe - verification.combined)} | '
        f'{len(verification.sources)} |'
    )
    for scenario in verification.scenarios:
        lines.append(
            f'| {scenario.name} | {len(scenario.kept_rows)} | '
            f'{len(scenario.coverage)} | {len(scenario.unavailable)} | '
            f'{len(scenario.sources)} |'
        )
    return lines


def build_work_order(fixture: Fixture) -> dict:
    manifest: Manifest = minimum_manifest(fixture)
    verification = verify_fixture(fixture, manifest.rows)
    blocked = unusable_includes(fixture)
    full_limit = fixture.page_row_limit
    shortage = (not manifest.feasible) or manifest.row_count > full_limit

    per_group = {}
    scenarios = {scenario.withdrawn[0]: scenario for scenario in verification.scenarios}
    for group, team in fixture.teams.items():
        after = scenarios[group]
        per_group[group] = {
            'sampled_raw': sorted(team['sampled_raw']),
            'sampled_actual': sorted(team['sampled_actual']),
            'withdraw_coverage': sorted(after.coverage),
            'withdraw_unavailable': sorted(after.unavailable),
        }

    blocking_cells = {}
    for group, entries in blocked.items():
        by_cell: dict[str, list[str]] = {}
        for entry in entries:
            for cell in entry['blocked']:
                by_cell.setdefault(cell, []).append(entry['cell'])
        blocking_cells[group] = {
            cell: sorted(parents) for cell, parents in sorted(by_cell.items())
        }

    limits = limit_sensitivity(fixture, (9, 10, 12, 14))

    raw_by_group = {
        group: set(team['sampled_raw'])
        for group, team in fixture.teams.items()
    }
    actual_by_group = {
        group: set(fixture.expected(group))
        for group in fixture.teams
    }
    asymmetric = []
    for cell in sorted(set.union(*raw_by_group.values())):
        raw_groups = [g for g, cells in raw_by_group.items() if cell in cells]
        actual_groups = [g for g, cells in actual_by_group.items() if cell in cells]
        if len(raw_groups) < 2 or len(actual_groups) != 1:
            continue
        retained = actual_groups[0]
        asymmetric.append({
            'cell': cell,
            'sampled_raw_by': sorted(raw_groups),
            'retained_by': retained,
            'lost_when_withdrawn': sorted(g for g in raw_groups if g != retained),
        })

    return {
        'fixture': fixture.name,
        'page_row_limit': full_limit,
        'minimum_rows': manifest.row_count if manifest.feasible else None,
        'minimum_fits': manifest.feasible and manifest.row_count <= full_limit,
        'signed_rows_reused': manifest.signed_rows_reused,
        'signed_rows_total': len(fixture.signed_manifest),
        'manifest': [row.as_dict() for row in manifest.rows],
        'full_coverage': sorted(verification.combined),
        'full_unavailable': sorted(fixture.universe - verification.combined),
        'expansion_sources': sorted(verification.sources),
        'groups': per_group,
        'blocked_includes': blocked,
        'blocking_cells': blocking_cells,
        'asymmetric_overlaps': asymmetric,
        'limit_checks': limits,
        'expansion_scope_exact': verification.sources == {
            row.cell for row in manifest.rows
        },
        'shortage': shortage,
    }


def render_markdown(fixture: Fixture) -> str:
    report = build_work_order(fixture)
    manifest_rows = tuple(Row.from_dict(row) for row in report['manifest'])
    verification = verify_fixture(fixture, manifest_rows)

    lines = [f'# Offline manifest check: {fixture.name}', '']
    lines.append(
        f'Target resolution {fixture.target_resolution}; universe '
        f'`{min(fixture.universe)}`…`{max(fixture.universe)}` '
        f'({len(fixture.universe)} cells).'
    )
    lines.append(
        f'Expansion touched exactly the {len(verification.sources)} named '
        f'source cells: '
        f'{report["expansion_scope_exact"]}.'
    )
    lines.append('')
    lines.append('## Summary')
    lines.append('')
    lines.append(f'- Row limit per page: {report["page_row_limit"]}')
    lines.append(f'- Minimum reproducible rows: {report["minimum_rows"]}')
    lines.append(
        f'- Signed rows kept: {report["signed_rows_reused"]} of '
        f'{report["signed_rows_total"]}'
    )
    lines.append(f'- Fits the limit: {report["minimum_fits"]}')
    lines.append(f'- Page limit is short: {report["shortage"]}')
    lines.append('')
    lines.append('## Manifest')
    lines.append('')
    lines.extend(_row_table(manifest_rows, fixture.target_resolution))
    lines.append('')
    lines.append('## Coverage by group')
    lines.append('')
    lines.extend(_scenario_table(verification))
    lines.append('')
    for group, data in report['groups'].items():
        lines.append(f'### {group}')
        lines.append('')
        lines.append(
            f'- Before withdrawal: {len(data["sampled_actual"])} actual cells.'
        )
        lines.append(
            f'- After withdrawal: {len(data["withdraw_coverage"])} surviving cells.'
        )
        lines.append(
            f'- Unavailable after withdrawal: '
            f'{len(data["withdraw_unavailable"])} cells '
            '(listed in `work_order.json`).'
        )
        lines.append('')

    lines.append('## Blocked coarse parents')
    lines.append('')
    for group, entries in report['blocked_includes'].items():
        if not entries:
            lines.append(f'- {group}: none.')
            continue
        for entry in entries:
            lines.append(
                f'- {group} `{entry["cell"]}` leaves '
                f'{len(entry["excess"])} excess cells; '
                f'{len(entry["blocked"])} cannot be deducted.'
            )
    lines.append('')
    lines.append('## Page-limit sensitivity')
    lines.append('')
    lines.append('| limit | fits | minimum rows |')
    lines.append('|-------|------|--------------|')
    for check in report['limit_checks']:
        lines.append(
            f'| {check["limit"]} | {check["fits"]} | {check["minimum_rows"]} |'
        )
    lines.append('')
    lines.append('## Asymmetric overlaps')
    lines.append('')
    for item in report['asymmetric_overlaps']:
        lines.append(
            f'- `{item["cell"]}` sampled raw by '
            f'{", ".join(item["sampled_raw_by"])}; retained only by '
            f'{item["retained_by"]}; lost when '
            f'{", ".join(item["lost_when_withdrawn"])} withdraws.'
        )
    if not report['asymmetric_overlaps']:
        lines.append('- None.')
    lines.append('')
    lines.append('## Blocking cells')
    lines.append('')
    for group, by_cell in report['blocking_cells'].items():
        lines.append(f'### {group}')
        lines.append('')
        for cell, parents in by_cell.items():
            lines.append(
                f'- `{cell}` blocks {len(parents)} coarse parent(s): '
                + ', '.join(f'`{parent}`' for parent in parents)
            )
        lines.append('')
    lines.append('## Native expansion check')
    lines.append('')
    lines.append(
        'Run `h3.uncompact_cells([cell], target)` on each manifest row; the '
        'surviving source set is the union of these expansions minus the deduct '
        'expansions.'
    )
    return '\n'.join(lines) + '\n'

from __future__ import annotations

import itertools
from dataclasses import dataclass

from .core import (
    Fixture,
    Row,
    expand_cell,
    expand_rows,
    group_coverage,
)


@dataclass(frozen=True)
class Manifest:
    rows: tuple[Row, ...]
    signed_rows_reused: int
    feasible: bool

    @property
    def row_count(self) -> int:
        return len(self.rows)


def _minimum_deduct_cover(
    excess: frozenset[str],
    deduct_cells: tuple[str, ...],
    target_resolution: int,
    preferred: frozenset[str] = frozenset(),
) -> tuple[str, ...] | None:
    if not excess:
        return ()

    expanded = {cell: expand_cell(cell, target_resolution) for cell in deduct_cells}
    usable = tuple(
        cell for cell in deduct_cells if expanded[cell] & excess
    )
    if not usable:
        return None

    if len(usable) > 16:
        raise ValueError('too many deduct candidates for an exact search')

    positions = {cell: index for index, cell in enumerate(sorted(excess))}
    target_mask = (1 << len(positions)) - 1
    masks = {}
    for cell in usable:
        mask = 0
        for child in expanded[cell] & excess:
            mask |= 1 << positions[child]
        masks[cell] = mask

    for count in range(1, len(usable) + 1):
        candidates = sorted(
            itertools.combinations(usable, count),
            key=lambda chosen: -sum(cell in preferred for cell in chosen),
        )
        for chosen in candidates:
            union = 0
            for cell in chosen:
                union |= masks[cell]
            if union == target_mask:
                return tuple(chosen)
    return None


def _group_manifest(
    group: str,
    expected: frozenset[str],
    signed: frozenset[Row],
    include_cells: tuple[str, ...],
    deduct_cells: tuple[str, ...],
    target_resolution: int,
) -> Manifest:
    best: Manifest | None = None
    expanded = {cell: expand_cell(cell, target_resolution) for cell in include_cells}

    for count in range(0, len(include_cells) + 1):
        if best is not None and count > best.row_count:
            break
        for includes in itertools.combinations(include_cells, count):
            produced: set[str] = set()
            for cell in includes:
                produced.update(expanded[cell])
            if not expected <= produced:
                continue
            excess = frozenset(produced - expected)
            signed_deducts = frozenset(
                row.cell for row in signed
                if row.group == group and row.role == 'deduct'
            )
            deducts = _minimum_deduct_cover(
                excess, deduct_cells, target_resolution, signed_deducts,
            )
            if deducts is None:
                continue
            rows = tuple(
                [Row(group, 'include', cell) for cell in includes]
                + [Row(group, 'deduct', cell) for cell in deducts]
            )
            if group_coverage(rows, group, target_resolution) != expected:
                continue
            reused = sum(row in signed for row in rows)
            candidate = Manifest(rows, reused, True)
            if best is None:
                best = candidate
            elif candidate.row_count < best.row_count:
                best = candidate
            elif (
                candidate.row_count == best.row_count
                and candidate.signed_rows_reused > best.signed_rows_reused
            ):
                best = candidate

    if best is None:
        return Manifest((), 0, False)
    return best


def minimum_manifest(fixture: Fixture, extra_rows: tuple[Row, ...] = ()) -> Manifest:
    signed = frozenset(fixture.signed_manifest) | frozenset(extra_rows)
    all_rows: list[Row] = []
    reused = 0
    feasible = True
    for group, team in fixture.teams.items():
        result = _group_manifest(
            group,
            fixture.expected(group),
            signed,
            tuple(team['allow_include']),
            tuple(team['allow_deduct']),
            fixture.target_resolution,
        )
        feasible = feasible and result.feasible
        all_rows.extend(result.rows)
        reused += result.signed_rows_reused

    rows = tuple(all_rows)
    return Manifest(rows, reused, feasible)


def _allowed_deduct_union(group: dict, target_resolution: int) -> frozenset[str]:
    result: set[str] = set()
    for cell in group['allow_deduct']:
        result.update(expand_cell(cell, target_resolution))
    return frozenset(result)


def unusable_includes(fixture: Fixture) -> dict[str, list[dict]]:
    """Coarse parents whose excess children cannot all be deducted."""

    report: dict[str, list[dict]] = {}
    for group, team in fixture.teams.items():
        expected = fixture.expected(group)
        deductible = _allowed_deduct_union(team, fixture.target_resolution)
        entries = []
        for cell in team['allow_include']:
            produced = expand_cell(cell, fixture.target_resolution)
            excess = produced - expected
            if not excess:
                continue
            blocked = excess - deductible
            if blocked:
                entries.append({
                    'cell': cell,
                    'excess': sorted(excess),
                    'blocked': sorted(blocked),
                })
        report[group] = entries
    return report


def limit_sensitivity(fixture: Fixture, limits: tuple[int, ...]) -> list[dict]:
    baseline = minimum_manifest(fixture)
    checks = []
    for limit in sorted(limits):
        checks.append({
            'limit': limit,
            'fits': baseline.feasible and baseline.row_count <= limit,
            'minimum_rows': baseline.row_count if baseline.feasible else None,
        })
    return checks

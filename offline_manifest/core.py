from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Mapping

import h3

ROLES = ('include', 'deduct')


@dataclass(frozen=True, order=True)
class Row:
    group: str
    role: str
    cell: str

    def as_dict(self) -> dict[str, str]:
        return {'group': self.group, 'role': self.role, 'cell': self.cell}

    @classmethod
    def from_dict(cls, data: Mapping[str, str]) -> 'Row':
        return cls(group=data['group'], role=data['role'], cell=data['cell'])


@dataclass(frozen=True)
class Policy:
    target_resolution: int
    allow_include: Mapping[str, frozenset[str]]
    allow_deduct: Mapping[str, frozenset[str]]

    @classmethod
    def from_fixture(cls, data: Mapping) -> 'Policy':
        target = int(data['target_resolution'])
        allow_include = {}
        allow_deduct = {}
        for group, team in data['teams'].items():
            allow_include[group] = frozenset(team['allow_include'])
            allow_deduct[group] = frozenset(team['allow_deduct'])
        return cls(
            target_resolution=target,
            allow_include=allow_include,
            allow_deduct=allow_deduct,
        )

    def check_cell(self, group: str, role: str, cell: str) -> None:
        if group not in self.allow_include:
            raise ValueError(f'unknown group {group!r}')
        if role not in ROLES:
            raise ValueError(f'unknown role {role!r}')
        allowed = (
            self.allow_include[group]
            if role == 'include'
            else self.allow_deduct[group]
        )
        if cell not in allowed:
            raise ValueError(f'{role} cell {cell} is not allowed for group {group}')


@dataclass(frozen=True)
class Fixture:
    name: str
    target_resolution: int
    universe: frozenset[str]
    page_row_limit: int
    teams: Mapping[str, Mapping]
    policy: Policy
    signed_manifest: tuple[Row, ...]

    def expected(self, group: str) -> frozenset[str]:
        return frozenset(self.teams[group]['sampled_actual'])

    @property
    def expected_combined(self) -> frozenset[str]:
        result: set[str] = set()
        for group in self.teams:
            result.update(self.expected(group))
        return frozenset(result)


def load_fixture(path: str | Path) -> Fixture:
    data = json.loads(Path(path).read_text())
    if data.get('format') != 'h3-offline-delivery-fixture/v1':
        raise ValueError('unsupported fixture format')
    target = int(data['target_resolution'])
    universe = frozenset(data['universe'])
    teams = data['teams']
    signed = tuple(Row.from_dict(row) for row in data['signed_manifest'])
    policy = Policy.from_fixture(data)
    root = data['universe_root']
    if expand_cell(root, target) != universe:
        raise ValueError('universe does not match expansion of universe_root')
    for group, team in teams.items():
        for cell in team['sampled_actual']:
            if not h3.is_valid_cell(cell) or h3.get_resolution(cell) != target:
                raise ValueError(f'invalid target cell {cell}')
            if cell not in universe:
                raise ValueError(f'sampled cell {cell} is outside the universe')
        for cell in team['sampled_raw']:
            if cell not in universe:
                raise ValueError(f'raw sample cell {cell} is outside the universe')
        for role in ROLES:
            allowed = (
                team['allow_include'] if role == 'include' else team['allow_deduct']
            )
            for cell in allowed:
                if not h3.is_valid_cell(cell):
                    raise ValueError(f'invalid allowlist cell {cell}')
                if h3.get_resolution(cell) > target:
                    raise ValueError(f'allowlist cell {cell} is too fine')
                if expand_cell(cell, target) - universe:
                    raise ValueError(f'allowlist cell {cell} leaves the universe')
    for row in signed:
        policy.check_cell(row.group, row.role, row.cell)
    for cell in universe:
        if not h3.is_valid_cell(cell) or h3.get_resolution(cell) != target:
            raise ValueError(f'invalid universe cell {cell}')
    return Fixture(
        name=data['name'],
        target_resolution=target,
        universe=universe,
        page_row_limit=int(data['page_row_limit']),
        teams=teams,
        policy=policy,
        signed_manifest=signed,
    )


def expand_cell(cell: str, target_resolution: int) -> frozenset[str]:
    if not h3.is_valid_cell(cell):
        raise ValueError(f'invalid H3 cell {cell}')
    resolution = h3.get_resolution(cell)
    if resolution > target_resolution:
        raise ValueError(
            f'cell {cell} is finer than target resolution {target_resolution}'
        )
    if resolution == target_resolution:
        return frozenset({cell})
    return frozenset(h3.uncompact_cells([cell], target_resolution))


def expand_rows(
    rows: Iterable[Row],
    target_resolution: int,
) -> frozenset[str]:
    rows = tuple(rows)
    included: set[str] = set()
    deducted: set[str] = set()
    for row in rows:
        if row.role == 'include':
            included.update(expand_cell(row.cell, target_resolution))
        elif row.role == 'deduct':
            deducted.update(expand_cell(row.cell, target_resolution))
        else:
            raise ValueError(f'unknown role {row.role!r}')
    return frozenset(included - deducted)


def group_coverage(
    rows: Iterable[Row],
    group: str,
    target_resolution: int,
) -> frozenset[str]:
    return expand_rows(
        (row for row in rows if row.group == group),
        target_resolution,
    )


def combined_coverage(
    rows: Iterable[Row],
    target_resolution: int,
    groups: Iterable[str] | None = None,
) -> frozenset[str]:
    rows = tuple(rows)
    if groups is None:
        groups = tuple(sorted({row.group for row in rows}))
    result: set[str] = set()
    for group in groups:
        result.update(group_coverage(rows, group, target_resolution))
    return frozenset(result)


def validate_rows(rows: Iterable[Row], policy: Policy) -> None:
    seen = set()
    for row in rows:
        if row in seen:
            raise ValueError(f'duplicate row {row}')
        seen.add(row)
        policy.check_cell(row.group, row.role, row.cell)
        expand_cell(row.cell, policy.target_resolution)

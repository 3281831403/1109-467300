from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

import h3

from .core import (
    Fixture,
    Row,
    combined_coverage,
    expand_rows,
    group_coverage,
    validate_rows,
)


@dataclass
class ExpansionTrace:
    sources: list[str] = field(default_factory=list)

    def record(self, cell: str) -> None:
        self.sources.append(cell)

    @property
    def unique_sources(self) -> frozenset[str]:
        return frozenset(self.sources)


def _trace_expansion(
    rows: Iterable[Row],
    fixture: Fixture,
) -> tuple[frozenset[str], ExpansionTrace]:
    trace = ExpansionTrace()
    included: set[str] = set()
    deducted: set[str] = set()
    for row in rows:
        trace.record(row.cell)
        children = frozenset(
            h3.uncompact_cells([row.cell], fixture.target_resolution)
        )
        if row.role == 'include':
            included.update(children)
        else:
            deducted.update(children)
    return frozenset(included - deducted), trace


@dataclass(frozen=True)
class Scenario:
    name: str
    withdrawn: tuple[str, ...]
    kept_rows: tuple[Row, ...]
    coverage: frozenset[str]
    unavailable: frozenset[str]
    sources: frozenset[str]


@dataclass(frozen=True)
class Verification:
    fixture: Fixture
    rows: tuple[Row, ...]
    combined: frozenset[str]
    sources: frozenset[str]
    scenarios: tuple[Scenario, ...]
    row_limit_ok: bool

    @property
    def valid(self) -> bool:
        return (
            self.combined == self.fixture.expected_combined
            and all(
                scenario.coverage == self._expected_after(scenario.withdrawn)
                for scenario in self.scenarios
            )
        )

    @property
    def ok(self) -> bool:
        return self.valid and self.row_limit_ok

    def _expected_after(self, withdrawn: tuple[str, ...]) -> frozenset[str]:
        result: set[str] = set()
        for group in self.fixture.teams:
            if group not in withdrawn:
                result.update(self.fixture.expected(group))
        return frozenset(result)


def _scenario(
    fixture: Fixture,
    rows: tuple[Row, ...],
    withdrawn: tuple[str, ...],
) -> Scenario:
    kept_rows = tuple(row for row in rows if row.group not in withdrawn)
    coverage, trace = _trace_expansion(kept_rows, fixture)
    if coverage != _expected_after(fixture, withdrawn):
        raise AssertionError(f'withdrawal {withdrawn} changed the surviving coverage')
    unavailable = fixture.universe - coverage
    return Scenario(
        name='withdraw-' + '+'.join(withdrawn),
        withdrawn=withdrawn,
        kept_rows=kept_rows,
        coverage=coverage,
        unavailable=unavailable,
        sources=trace.unique_sources,
    )


def _expected_after(fixture: Fixture, withdrawn: tuple[str, ...]) -> frozenset[str]:
    result: set[str] = set()
    for group in fixture.teams:
        if group not in withdrawn:
            result.update(fixture.expected(group))
    return frozenset(result)


def verify_fixture(
    fixture: Fixture,
    rows: Iterable[Row] | None = None,
) -> Verification:
    rows = tuple(sorted(fixture.signed_manifest if rows is None else rows))
    validate_rows(rows, fixture.policy)

    for group, team in fixture.teams.items():
        actual = group_coverage(rows, group, fixture.target_resolution)
        if actual != fixture.expected(group):
            raise AssertionError(
                f'group {group} does not reproduce its actual coverage'
            )

    trace = ExpansionTrace()
    combined_set: set[str] = set()
    for group in fixture.teams:
        group_rows = tuple(row for row in rows if row.group == group)
        coverage, group_trace = _trace_expansion(group_rows, fixture)
        combined_set.update(coverage)
        trace.sources.extend(group_trace.sources)
    combined = frozenset(combined_set)
    if combined != fixture.expected_combined:
        raise AssertionError(
            'combined coverage does not match the compounded work order'
        )

    scenarios = tuple(
        _scenario(fixture, rows, (group,))
        for group in fixture.teams
    )
    row_limit_ok = len(rows) <= fixture.page_row_limit
    return Verification(
        fixture=fixture,
        rows=rows,
        combined=combined,
        sources=trace.unique_sources,
        scenarios=scenarios,
        row_limit_ok=row_limit_ok,
    )

"""Minimal receiver-side check. Depends only on h3 and the standard library."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import h3


def _expanded(cell: str, target: int) -> frozenset[str]:
    if not h3.is_valid_cell(cell):
        raise ValueError(f'invalid H3 cell {cell}')
    resolution = h3.get_resolution(cell)
    if resolution > target:
        raise ValueError(f'{cell} is finer than target resolution {target}')
    return frozenset(h3.uncompact_cells([cell], target))


def _read_group(
    rows: list[dict],
    group: str,
    target: int,
    allow_include: set[str],
    allow_deduct: set[str],
) -> frozenset[str]:
    included: set[str] = set()
    deducted: set[str] = set()
    for row in rows:
        if row['group'] != group:
            continue
        cell = row['cell']
        if row['role'] == 'include':
            if cell not in allow_include:
                raise ValueError(f'include {cell} is not allowed for {group}')
            included.update(_expanded(cell, target))
        elif row['role'] == 'deduct':
            if cell not in allow_deduct:
                raise ValueError(f'deduct {cell} is not allowed for {group}')
            deducted.update(_expanded(cell, target))
        else:
            raise ValueError(f'unknown role {row["role"]!r}')
    return frozenset(included - deducted)


def check(
    fixture: dict,
    rows: list[dict],
    target: int,
    universe: frozenset[str],
) -> dict:
    groups = fixture['teams']
    per_group = {}
    for group, team in groups.items():
        coverage = _read_group(
            rows,
            group,
            target,
            set(team['allow_include']),
            set(team['allow_deduct']),
        )
        expected = frozenset(team['sampled_actual'])
        per_group[group] = {
            'covered': sorted(coverage),
            'matches_actual': coverage == expected,
            'missing': sorted(expected - coverage),
            'extra': sorted(coverage - expected),
        }

    combined = frozenset(
        cell
        for group in per_group.values()
        for cell in group['covered']
    )

    withdrawals = {}
    for withdrawn in groups:
        survivors = frozenset(
            cell
            for group, data in per_group.items()
            if group != withdrawn
            for cell in data['covered']
        )
        withdrawals[withdrawn] = {
            'covered': sorted(survivors),
            'unavailable': sorted(universe - survivors),
        }

    return {
        'rows': len(rows),
        'groups': per_group,
        'combined': sorted(combined),
        'withdrawals': withdrawals,
        'ok': all(data['matches_actual'] for data in per_group.values()),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog='offline-manifest-receiver')
    parser.add_argument('fixture')
    parser.add_argument(
        '--manifest', help='JSON list of rows; defaults to signed_manifest'
    )
    parser.add_argument('--output')
    args = parser.parse_args(argv)

    fixture = json.loads(Path(args.fixture).read_text())
    if args.manifest:
        rows = json.loads(Path(args.manifest).read_text())
    else:
        rows = fixture['signed_manifest']

    result = check(
        fixture,
        rows,
        int(fixture['target_resolution']),
        frozenset(fixture['universe']),
    )
    text = json.dumps(result, indent=2, sort_keys=True) + '\n'
    if args.output:
        Path(args.output).write_text(text)
    else:
        sys.stdout.write(text)
    return 0 if result['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())

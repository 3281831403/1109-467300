from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .core import Fixture, Row, load_fixture
from .report import build_work_order, render_markdown
from .verify import verify_fixture


def _fixture(path: str) -> Fixture:
    return load_fixture(path)


def _report(args: argparse.Namespace) -> int:
    fixture = _fixture(args.fixture)
    data = build_work_order(fixture)
    if args.format == 'json':
        text = json.dumps(data, indent=2, sort_keys=True) + '\n'
    else:
        text = render_markdown(fixture)
    if args.output:
        Path(args.output).write_text(text)
    else:
        sys.stdout.write(text)
    return 0


def _verify(args: argparse.Namespace) -> int:
    fixture = _fixture(args.fixture)
    rows = None
    if args.rows:
        rows = [Row.from_dict(row) for row in json.loads(Path(args.rows).read_text())]
    verification = verify_fixture(fixture, rows)
    payload = {
        'ok': verification.ok,
        'valid': verification.valid,
        'rows': len(verification.rows),
        'row_limit_ok': verification.row_limit_ok,
        'covered': len(verification.combined),
        'scenarios': [
            {
                'name': scenario.name,
                'rows_kept': len(scenario.kept_rows),
                'covered': len(scenario.coverage),
                'unavailable': len(scenario.unavailable),
            }
            for scenario in verification.scenarios
        ],
    }
    text = json.dumps(payload, indent=2, sort_keys=True) + '\n'
    sys.stdout.write(text)
    return 0 if verification.valid else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog='offline-manifest')
    subparsers = parser.add_subparsers(dest='command', required=True)

    report = subparsers.add_parser('report', help='emit the work order')
    report.add_argument('fixture')
    report.add_argument('--format', choices=('markdown', 'json'), default='markdown')
    report.add_argument('--output')
    report.set_defaults(func=_report)

    verify = subparsers.add_parser(
        'verify', help='verify a manifest against the fixture'
    )
    verify.add_argument('fixture')
    verify.add_argument('--rows', help='JSON list of {group, role, cell} rows')
    verify.set_defaults(func=_verify)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == '__main__':
    raise SystemExit(main())

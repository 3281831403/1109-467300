"""Command-line entry for ambiguous batch layout preview and confirmation.

Unlike :mod:`fixwidth.__main__` (one fixed layout per invocation), this
entry works with several candidate layouts and the two-phase
preview/signature-confirmation workflow from :mod:`fixwidth.batch`.

Exit codes:

* ``0`` -- a single whole layout was confirmed and TSV rows were written.
* ``2`` -- several candidates survive with different formal values.
* ``3`` -- no candidate survives; per-candidate evidence is reported.
* ``1`` -- usage or input error.
"""

import argparse
import atexit
import csv
import json
import sys

from .batch import (
    BatchError,
    confirm_batch,
    load_candidate_layout,
    load_signature,
    preview_batch,
)


def _write_json(payload, output):
    json.dump(payload, output, ensure_ascii=False, indent=2, default=str)
    output.write('\n')


def _write_tsv(rows, fieldnames, output):
    writer = csv.DictWriter(output, delimiter='\t', fieldnames=list(fieldnames),
                            extrasaction='ignore')
    writer.writeheader()
    writer.writerows(rows)


def _write_preview_diagnostics(preview, err):
    err.write('Feasible layouts: {}\n'.format(', '.join(preview.feasible_names)
                                             or '<none>'))
    for column in preview.divergent_columns:
        err.write('Divergent column slot {} names={}\n'.format(
            column.position, column.names))
        for layout_name, values in column.values_by_layout.items():
            err.write('  {}: {!r}\n'.format(layout_name, values))
    for report in preview.reports:
        if not report.feasible:
            err.write(report.evidence() + '\n')


def _write_resolution_evidence(resolution, err):
    err.write('Resolution status: {}\n'.format(resolution.status))
    if resolution.ambiguous:
        err.write('Multiple candidates yield different formal values; '
                  'reviewable candidates:\n')
        for report in resolution.candidates:
            err.write('  - {}\n'.format(report.layout.name))
    for name, failures in resolution.evidence_by_candidate.items():
        if not failures:
            continue
        err.write('Candidate {!r} evidence:\n'.format(name))
        for failure in failures:
            err.write('  - {}\n'.format(failure))


def build_parser():
    """Build the argument parser for ``pyfixwidth-batch``."""

    parser = argparse.ArgumentParser(
        prog='pyfixwidth-batch',
        description='Preview fixed-width batch orders across candidate layouts '
                    'and confirm column semantics with a signature sheet.')
    subparsers = parser.add_subparsers(dest='command', required=True)

    preview_parser = subparsers.add_parser(
        'preview', help='Stage a batch once and preview common values')
    preview_parser.add_argument('data', help='Path to the batch order file')
    preview_parser.add_argument(
        '--layout', action='append', required=True,
        help='Candidate layout file (repeatable for each acceptable layout)')
    preview_parser.add_argument('--spool-dir', default=None,
                                help='Directory for a raw-record spool copy')
    preview_parser.add_argument('--json', action='store_true',
                                help='Write the full JSON preview report')
    preview_parser.add_argument('-o', '--output', type=argparse.FileType('w'),
                                default=sys.stdout,
                                help='Output file (default stdout)')

    confirm_parser = subparsers.add_parser(
        'confirm', help='Apply signature sheet(s) and resolve the batch')
    confirm_parser.add_argument('data', help='Path to the batch order file')
    confirm_parser.add_argument(
        '--layout', action='append', required=True,
        help='Candidate layout file (repeatable)')
    confirm_parser.add_argument(
        '--signature', action='append', default=[],
        help='Signature/approval sheet file (repeatable)')
    confirm_parser.add_argument('--json', action='store_true',
                                help='Write the full JSON resolution report')
    confirm_parser.add_argument('-o', '--output', type=argparse.FileType('w'),
                                 default=sys.stdout,
                                 help='Output file (default stdout)')

    return parser


def cli(argv=None):
    """Parse arguments and run the batch preview/confirm command."""

    parser = build_parser()
    opts = parser.parse_args(argv)
    atexit.register(opts.output.close)

    try:
        layouts = [load_candidate_layout(path) for path in opts.layout]

        if opts.command == 'preview':
            preview = preview_batch(opts.data, layouts,
                                    spool_dir=opts.spool_dir)
            if opts.json:
                _write_json(preview.to_dict(), opts.output)
            else:
                fieldnames = [column.name for column in preview.common_columns]
                _write_tsv([dict(row) for row in preview.common_rows],
                           fieldnames, opts.output)
                _write_preview_diagnostics(preview, sys.stderr)
            return 0

        signatures = [load_signature(path) for path in opts.signature]
        preview = preview_batch(opts.data, layouts)
        resolution = confirm_batch(preview, signatures)

        if opts.json:
            _write_json(resolution.to_dict(), opts.output)
            return 0 if resolution.confirmed else (2 if resolution.ambiguous else 3)

        if resolution.confirmed:
            _write_tsv([dict(row) for row in resolution.rows],
                       resolution.selected.layout.column_names(), opts.output)
            return 0

        _write_resolution_evidence(resolution, sys.stderr)
        return 2 if resolution.ambiguous else 3

    except (BatchError, OSError, ValueError) as exc:
        print('pyfixwidth-batch: error: {}'.format(exc), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(cli())

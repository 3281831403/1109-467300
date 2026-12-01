"""Human-readable rendering of a PreviewResult for the customer-service desk.

The desk needs three clear sections:

1. files opened no matter which allowed inputs are chosen;
2. files opened only under stated conditions, each with a runnable witness;
3. points where an opaque custom step makes further judgment impossible,
   while still listing the files proven reachable beforehand.
"""
from __future__ import annotations

from pypyr.preview.model import PreviewResult


def format_report(result: PreviewResult, pipeline_path=None):
    """Render a PreviewResult as plain text suitable for a console/UI panel.

    Args:
        result: PreviewResult returned by preview_file_reads.
        pipeline_path: optional path label shown in the header.

    Returns:
        A multi-line string.
    """
    lines = []
    header = 'File preview'
    if pipeline_path:
        header = f'{header}: {pipeline_path}'
    lines.append(header)

    lines.append('')
    lines.append('Read on every possible input:')
    if result.unconditional:
        for record in result.unconditional:
            lines.append(f'  - {record.path}')
    else:
        lines.append('  (none)')

    lines.append('')
    lines.append('Read only under these input conditions:')
    if result.conditional:
        for record in result.conditional:
            lines.append(f'  - {record.path}')
            lines.append(f'      when: {record.condition}')
            if record.witness:
                lines.append(
                    f'      example config: {_format_mapping(record.witness)}')
            if record.unresolved_tokens:
                lines.append(
                    f'      unresolved path tokens: '
                    f'{", ".join(record.unresolved_tokens)}')
    else:
        lines.append('  (none)')

    lines.append('')
    lines.append('Cannot be determined past these custom steps:')
    if result.unknown_regions:
        for region in result.unknown_regions:
            location = region.step_name
            if region.line:
                location = f'{location} (line {region.line})'
            lines.append(
                f'  - {location} in group {region.group}: {region.reason}')
            if region.affected_keys:
                lines.append(
                    f'      keys it may change: '
                    f'{", ".join(region.affected_keys)}')
            if region.reads_before:
                lines.append('      files already certain before this point:')
                for path in region.reads_before:
                    lines.append(f'          * {path}')
    else:
        lines.append('  (none)')

    return '\n'.join(lines)


def _format_mapping(mapping):
    return '{' + ', '.join(f'{key}={value!r}'
                           for key, value in sorted(mapping.items())) + '}'

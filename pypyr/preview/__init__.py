"""Preview which original files a pypyr pipeline may open, without running it.

The preview is a static analysis tool for an intake / customer-service desk.
Given a pipeline yaml, the batch number the warehouse submitted and the
finite set of allowed values for any unknown context fields, it reports:

- the fileRead locations reached on every possible path (unconditional);
- the locations reached only under stated input conditions, each with a
  concrete witness configuration that actually reaches the read;
- any opaque custom step beyond which reads can no longer be determined.

It never opens an inbound file and never executes a step.
"""
from pathlib import Path

import pypyr.yaml

from pypyr.preview.analyzer import PreviewAnalyzer
from pypyr.preview.model import (PreviewResult,
                                 ReadRecord,
                                 UnknownRegion)
from pypyr.preview.report import format_report

__all__ = ['PreviewResult', 'ReadRecord', 'UnknownRegion',
           'format_report', 'preview_file_reads', 'load_pipeline_body']


def load_pipeline_body(pipeline_path):
    """Parse a pipeline yaml the same way a real pypyr run would.

    Args:
        pipeline_path: path-like location of the pipeline yaml.

    Returns:
        dict-like pipeline body, including any ``!py`` / ``!sic`` tags.
    """
    with open(pipeline_path, encoding='utf-8') as pipeline_file:
        return pypyr.yaml.get_pipeline_yaml(pipeline_file)


def preview_file_reads(pipeline_path, known=None, domains=None,
                       constraints=None, entry_groups=None):
    """Analyze a pipeline file and classify the files it may open.

    Args:
        pipeline_path: path to the pipeline yaml. Relative fileRead paths are
                       resolved against this file's directory.
        known: inputs already known at intake, e.g. ``{'batch': 'B-7'}`` and
               any inbound kind the warehouse declared.
        domains: mapping of unknown context name to the finite options the
                 dispatcher allows. The preview only ever chooses values from
                 these lists rather than guessing.
        constraints: optional declarative flag relationships:

            {'together': [('a', 'b')],     # flags must share a truthy state
             'mutex': [('north', 'south')]}  # flags never both truthy
        entry_groups: groups the run starts from. Defaults to ``['steps']``.

    Returns:
        PreviewResult.
    """
    pipeline_path = Path(pipeline_path)
    body = load_pipeline_body(pipeline_path)
    analyzer = PreviewAnalyzer(
        pipeline_body=body,
        pipeline_dir=pipeline_path.parent,
        domains=domains,
        constraints=constraints,
        entry_groups=entry_groups)
    return analyzer.analyze(initial_assignment=known)

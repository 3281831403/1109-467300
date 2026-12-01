"""Nightly intake batch (GSB1109-PERSONAL-41870).

This package holds the reference nighttime receipt batch used to exercise the
pypyr validation trace:

- ``batch.pipelines.nightly-batch`` is the parent foreach batch (two source
  files, both carrying serial P7).
- ``batch.pipelines.validate-receipt`` is the shared child validation pype.
- Custom steps live in ``batch.intake`` and are resolved via ``py_dir`` / the
  workspace root on ``sys.path``.

The trace ledger itself is generic pypyr functionality in
:mod:`pypyr.trace`; this package only supplies the warehouse-specific
validation, ticket writing and notification/report rendering.
"""

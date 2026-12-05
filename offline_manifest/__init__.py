"""Offline manifest verification for hierarchical H3 delivery."""

from .core import (
    ROLES,
    Fixture,
    Policy,
    Row,
    combined_coverage,
    expand_cell,
    expand_rows,
    group_coverage,
    load_fixture,
    validate_rows,
)
from .optimizer import minimum_manifest, unusable_includes
from .report import build_work_order, render_markdown
from .verify import verify_fixture

__all__ = [
    'ROLES',
    'Fixture',
    'Policy',
    'Row',
    'combined_coverage',
    'expand_cell',
    'expand_rows',
    'group_coverage',
    'load_fixture',
    'validate_rows',
    'minimum_manifest',
    'unusable_includes',
    'build_work_order',
    'render_markdown',
    'verify_fixture',
]

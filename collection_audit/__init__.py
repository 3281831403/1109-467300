"""Offline audit of saved Crossref ``works`` responses against a policy date.

The package classifies each work by its first visible online/print
publication relative to a policy effective date, producing the three
required lists (definitely on/after the effective day, definitely before it,
and undetermined) together with the original date expressions that support
each decision.

Public entry points::

    from collection_audit import load_corpus, classify_work, build_report
"""

from __future__ import annotations

from .classify import (
    CATEGORY_BEFORE,
    CATEGORY_EFFECTIVE,
    CATEGORY_PENDING,
    CATEGORY_WITHDRAWN,
    Classification,
    WorkState,
    classify_work,
)
from .dates import DateExpression, parse_effective_date, parse_date_parts
from .ingest import Corpus, load_corpus
from .report import build_report, load_previous_report, render_markdown, write_report

__all__ = [
    "CATEGORY_BEFORE",
    "CATEGORY_EFFECTIVE",
    "CATEGORY_PENDING",
    "CATEGORY_WITHDRAWN",
    "Classification",
    "Corpus",
    "DateExpression",
    "WorkState",
    "build_report",
    "classify_work",
    "load_corpus",
    "load_previous_report",
    "parse_date_parts",
    "parse_effective_date",
    "render_markdown",
    "write_report",
]

__version__ = "0.1.0"

"""Ordered acceptance-row engine for dual-caliber XBRL / iXBRL report aggregation.

The package implements the hand-off driven sub-table routing described in the
GSB1109-PERSONAL-59434 task:

* every disclosure concept owns an **ordered** list of acceptance rows;
* each positive row describes the actual ``segment``/``scenario`` shape it
  accepts, the required dimensions, concept-scoped defaults and whether extra
  dimensions are allowed;
* rows may be pure prohibition conditions linked to a positive row;
* a fact reaches a business sub-table only when at least one positive row passes
  and none of the prohibition conditions linked to the adopted row fires;
* the same fact may be routed to several sub-tables, each with its own basis,
  while the fact itself is counted exactly once as an original occurrence;
* corrections are appended to a receipt ledger: membership revocations/grants
  reference the stable original occurrence and are never reported as new facts.

The extraction layer is deliberately small and namespace-faithful: QName
values (for example a typedMember carrying the lexical form ``t:Bay``) are
resolved with the prefix bindings in scope at the exact text location, so a
local ``xmlns:t`` shadowing an upper binding is honoured.

The report runner helpers are loaded lazily so that importing the engine does
not pull in the CLI module.
"""

from xbrl.acceptance.engine import (
    EvaluationResult,
    FactView,
    RowDecision,
    Assignment,
    ProhibitionHit,
    evaluate_document,
    evaluate_source,
)
from xbrl.acceptance.extractor import (
    SourceDocument,
    extract_ixbrl_file,
    extract_ixbrl_text,
    extract_xbrl_file,
    extract_xbrl_text,
)
from xbrl.acceptance.handoff import AcceptanceRow, HandoffCatalog, load_handoff
from xbrl.acceptance.ledger import CorrectionEvent, CorrectionPlan, Receipt, SubmissionLedger

__all__ = [
    "AcceptanceRow",
    "Assignment",
    "CorrectionEvent",
    "CorrectionPlan",
    "EvaluationResult",
    "FactView",
    "HandoffCatalog",
    "ProhibitionHit",
    "Receipt",
    "RowDecision",
    "SourceDocument",
    "SubmissionLedger",
    "build_report",
    "evaluate_document",
    "evaluate_source",
    "extract_ixbrl_file",
    "extract_ixbrl_text",
    "extract_xbrl_file",
    "extract_xbrl_text",
    "load_handoff",
    "load_report",
    "main",
    "write_artifacts",
]

_LAZY_RUNNER_EXPORTS = {"build_report", "load_report", "main", "write_artifacts"}


def __getattr__(name: str):
    if name in _LAZY_RUNNER_EXPORTS:
        from xbrl.acceptance import runner

        return getattr(runner, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

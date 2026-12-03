"""Receiver-side trial archive completeness checking built on odmlib.

Public API::

    from odmlib.archive_check import (
        ArchiveCompletenessChecker, Catalog, TemplateModel, RecordStore,
        ReceiptLedger, load_catalog, load_manual_record, run_check,
        render_text, parse_rule_text, expression_from_dict,
    )

The package implements a safe whitelisted rule language (``and``/``or``,
field equality, explicit ``is_null``), three-valued pending semantics for
unread records versus explicit nulls, visit/form/repeat scoping,
triple-keyed correction merging, ODM ``CollectionExceptionConditionOID``
exemption handling, acyclic catalog dependencies with cycle isolation, and
XML/JSON equivalence for re-read manual records.
"""

from .catalog import (
    Binding,
    Catalog,
    CatalogError,
    DependencyGraph,
    RuleContext,
    analyze_dependencies,
    catalog_from_dict,
    catalog_from_xml_string,
    catalog_to_xml_string,
    load_catalog,
)
from .checker import (
    STATUS_NOT_REQUIRED,
    STATUS_PENDING,
    STATUS_REQUIRED,
    STATUS_REJECTED,
    ArchiveCompletenessChecker,
    ArchiveReport,
    run_check,
)
from .odm_io import load_manual_record, load_odm_root, load_record_store, records_from_odm_root
from .receipts import ReceiptLedger
from .records import InstanceRow, ManualRecord, RecordStore
from .report import render_text
from .rules import (
    And,
    Eq,
    IsNull,
    Node,
    Or,
    RuleParseError,
    expression_from_dict,
    expression_from_json_text,
    parse_rule_text,
)
from .template import ConditionEntry, TemplateModel, load_template
from .tri import Cell, CellKind, Tri

__all__ = [
    # core API
    "ArchiveCompletenessChecker",
    "ArchiveReport",
    "run_check",
    "render_text",
    # catalog
    "Catalog",
    "Binding",
    "RuleContext",
    "CatalogError",
    "DependencyGraph",
    "analyze_dependencies",
    "load_catalog",
    "catalog_from_dict",
    "catalog_from_xml_string",
    "catalog_to_xml_string",
    # template / records / receipts
    "TemplateModel",
    "ConditionEntry",
    "load_template",
    "RecordStore",
    "ManualRecord",
    "InstanceRow",
    "ReceiptLedger",
    "load_manual_record",
    "load_record_store",
    "load_odm_root",
    "records_from_odm_root",
    # rules
    "Node",
    "And",
    "Or",
    "Eq",
    "IsNull",
    "RuleParseError",
    "expression_from_dict",
    "expression_from_json_text",
    "parse_rule_text",
    # tri-state
    "Tri",
    "Cell",
    "CellKind",
    # statuses
    "STATUS_REQUIRED",
    "STATUS_PENDING",
    "STATUS_NOT_REQUIRED",
    "STATUS_REJECTED",
]

__version__ = "0.1.0"

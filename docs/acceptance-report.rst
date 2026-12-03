GSB1109-PERSONAL-59434 分表验收与更正汇总
=========================================

.. versionadded:: 3.0.4

The ``xbrl.acceptance`` package implements the hand-off driven sub-table
routing used by the GSB1109-PERSONAL-59434 report aggregation task. It sits
alongside the generic py-xbrl parser and keeps the namespace-faithful detail
that acceptance routing needs (segment/scenario axis, prefix shadowing and
typed-member value kinds).

Business model
--------------

A **handoff** (``tests/data/acceptance/handoff-v1.json`` and
``handoff-v2-corrected.json``) gives every disclosure concept an *ordered*
list of acceptance rows.

* A **positive row** targets one business sub-table (``table``) and states:

  - the axis it inspects: ``segment``, ``scenario`` or ``any`` (``axis``);
  - the required dimensions (``required_dimensions``) and per-dimension checks
    (explicit member vs typed member and the declared typed value kind);
  - concept-scoped defaults for dimensions left unfilled (``defaults``), for
    example ``port:PortDim -> value "X", member port:PortX``;
  - whether extra dimensions are tolerated (``allow_extra_dimensions``);
  - an ``optional`` flag marking alternative/default-assisted routes.

* A **prohibition row** is a pure blocking condition with ``kind:
  "prohibition"`` and ``linked_row`` pointing at the positive check it guards.
  The only condition type in this task is
  ``typed_qname_resolves_to``: a QName typedMember on the given axis/dimension
  must **resolve** (using the prefix bindings in scope at the QName text) to
  the named namespace/local pair. The lexical form alone (``t:Bay``) is never
  enough: an inner ``xmlns:t`` may shadow an upper binding.

A fact is delivered to a sub-table only when at least one ordered positive
row for that table passes and no prohibition linked to the adopted row fires.
When two sub-tables accept the same fact, each assignment keeps its own
``basis`` (adopted row, effective dimensions, defaults, prohibition checks);
the fact remains one distinct original occurrence in every count.

Correction cycle and receipts
-----------------------------

``SubmissionLedger`` is append-only. The initial run issues release /
quarantine / rejection receipts per fact outcome. A correction
(``correction.json``) is diffed against the previous evaluation of the *same*
source document:

* memberships lost produce ``revocation`` receipts that ``supersedes`` the
  original release receipt;
* new memberships produce ``grant`` receipts;
* events walk facts in source document order and carry the stable
  ``occurrence_id`` (``source#ordinal#context#concept``), so a grant to a third
  table is a re-assignment of the same original occurrence and is never counted
  as a period-new fact (``new_in_period_occurrences == 0``).

Receipts of untouched concepts (the second account's old rejection) and
last-year original-caliber appendix sign-offs (``filing-history.json``) stay
queryable. Source XML/iXBRL files and context ids are never rewritten;
defaulting is an evaluation-time view with ``source: "default"``, while an
explicitly written default member is recorded with ``source: "explicit"`` and
its raw member is preserved.

Typed sub-domain boundary
-------------------------

Only the hand-off-declared typed kinds ``qname``, ``decimal`` and ``text``
are interpreted. An unsupported kind (for example ``date``) or an
unparseable decimal produces an explicit failure reason instead of a guess.

Fixtures and verification
-------------------------

``tests/data/acceptance/`` contains the complete scenario, duplicated in both
channels with identical context ids and fact order:

* ``xbrl/report-ordinary.xml`` — ordinary XBRL instance facts;
* ``ixbrl/report-inline.html`` — iXBRL facts (``ix:nonFraction`` /
  ``ix:nonNumeric``) with the same contexts in ``ix:resources``;
* ``handoff-v1.json`` — first caliber: ``ex:FirstAccount`` gets Port default
  ``X``; ``ex:SecondAccount`` has no Port default; the isolated-Bay
  prohibition guards the Bay review row;
* ``handoff-v2-corrected.json`` — corrected First rows: default ``X -> Y`` and
  a single ``tbl-reconciled`` row replacing the ``tbl-summary`` and
  ``tbl-appendix`` routes; the Bay prohibition is relinked;
* ``correction.json`` — one correction scoped to ``ex:FirstAccount``;
* ``filing-history.json`` — last-year original-caliber appendix sign-off.

Run the engine and emit the report artifacts:

.. code-block:: shell

    python run_acceptance_report.py
    # or: python -m xbrl.acceptance.runner

Artifacts are written to ``acceptance-output/``:

* ``acceptance-report.json`` — full re-readable report (both formats, both
  rounds, per-fact row decisions, assignments, prohibition hits, missing
  dimensions, correction events, parity evidence and the receipt ledger);
* ``fact-readback.jsonl`` — one flat record per fact/format/round with exactly
  the four required read-back views;
* ``receipt-ledger.json`` — reloadable append-only receipt store;
* ``acceptance-report.md`` — Chinese human-readable summary.

Run the verification suite:

.. code-block:: shell

    pytest tests/test_acceptance_report.py

Requirement traceability
------------------------

* Ordered rows per concept (segment/scenario axis, required dimensions,
  defaults, extra-dimension policy): ``xbrl/acceptance/handoff.py`` and
  ``xbrl/acceptance/engine.py``, verified by
  ``tests/test_acceptance_report.py::TestRound1Routing``.
* Positive check plus linked prohibition acceptance:
  ``engine._evaluate_positive_row`` / ``engine._evaluate_prohibition`` and
  ``test_isolated_bay_prohibition_fires_and_quarantines``.
* Same fact accepted by two tables with separate bases but one occurrence
  count: ``Assignment.basis`` and
  ``test_multi_table_bases_keep_one_original_occurrence``.
* Two accounts sharing one original context:
  ``test_two_accounts_share_one_original_context``.
* First account Port default ``X`` -> summary and appendix; second account has
  no default -> missing ``port:PortDim``:
  ``test_first_account_default_enters_summary_and_appendix`` and
  ``test_second_account_lacks_required_port``.
* Shadowed ``t:Bay`` QName resolving to the isolated Bay:
  ``extractor.resolve_qname`` binding chain plus
  ``TestQNameShadowingResolution`` (inner-shadow, outer-isolated,
  sibling-binding cases).
* Sibling-namespace plain text ``t:Bay`` never triggers the prohibition:
  ``test_sibling_plain_text_t_bay_does_not_trigger``.
* Typed sub-domain limited to QName / decimal / literal text:
  ``TestTypedDomainBoundary`` plus the decimal/literal routing tests.
* One correction revoking two table permissions and granting a third:
  ``TestCorrection::test_one_correction_revokes_two_tables_and_grants_third``.
* Fact order and same original occurrence preserved, never reported as
  period-new: ``CorrectionEvent`` identity fields and
  ``test_original_context_files_are_not_modified``.
* Second account old receipt still queryable; original context unchanged:
  ``test_second_old_receipt_remains_queryable`` and
  ``test_ledger_save_and_load_roundtrip``.
* Explicitly written default value kept in the original record:
  ``test_explicit_default_value_is_kept_as_explicit``.
* Re-readable actual table / adopted row / active prohibition / missing
  dimension: ``TestArtifactAndParity`` reloads ``acceptance-report.json`` and
  ``fact-readback.jsonl``.
* Ordinary XBRL and iXBRL each verified with parity evidence:
  ``TestExtractionParity``, the parametrised routing tests and
  ``report.parity``.

Programmatic entry points
-------------------------

.. code-block:: python

    from xbrl.acceptance import (
        extract_xbrl_file, extract_ixbrl_file, load_handoff,
        evaluate_document, SubmissionLedger, build_report, write_artifacts,
    )

    catalog = load_handoff("tests/data/acceptance/handoff-v1.json")
    doc = extract_xbrl_file("tests/data/acceptance/xbrl/report-ordinary.xml")
    result = evaluate_document(doc, catalog)
    for view in result.views:
        print(view.fact.ordinal, view.status,
              [a.table for a in view.assignments],
              [h.prohibition_row_id for h in view.prohibition_hits],
              view.missing_dimensions)

    bundle = build_report("tests/data/acceptance")
    write_artifacts(bundle, "acceptance-output")

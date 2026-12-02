Line Audit (行查小单)
======================

When a template nests groups in two or more layers (for example a cabinet
``CAB`` group containing a card-slot ``SLOT`` group), a source line can match
several template rules at once, a start candidate can fail its own match
condition, or a body line can fall after a group ``_end_`` boundary. The
ordinary result only shows what was merged, so it is hard to tell whether a
label was never recognised or was dropped because it landed in an already
ended group.

TTP can record a per-source-line decision trail during the single real parse
pass and return a small audit ticket (the "行查小单") for one specified
original line. The ticket is generated on demand after ``parse()``; normal
``result()`` output and parser behaviour are unchanged.

The audit is observation-only: every fact is captured while the parser runs
its real regexes and match/group callbacks. Querying a line never re-runs
regexes or callbacks, so counters maintained by match functions such as
``count`` are never incremented a second time.

Querying a line
---------------

After ``parser.parse()`` call ``audit_line`` with a 1-based original line
number (or with the line text):

.. code-block:: python

    from ttp import ttp

    parser = ttp(data=data_text, template=template_text)
    parser.parse()

    ticket = parser.audit_line(line_number=2)
    print(ticket["summary"])
    print(parser.audit_line(line_number=2, as_text=True))

    # locate a line by its text (exact match, then substring)
    ticket = parser.audit_line(line_text="SLOT BAD")

The same ticket is available through the formatter route, which returns the
rendered Chinese ticket next to the normal results API:

.. code-block:: python

    ticket_text = parser.result(format="line_audit", line_number=2)[0]
    print(ticket_text)

Convenience aliases ``line_audit``, ``trace_line``, ``line_trace`` and
``get_line_audit`` call the same entry point. When several datums/templates
match the selector a list of tickets is returned; use ``template`` and
``input_name`` filters to disambiguate.

Ticket contents
---------------

The returned dictionary contains:

* ``query`` — resolved line number and original line text.
* ``touched_rules`` — whether the line produced any rule match event.
* ``rule_events`` — one entry per regex match on the line with the rule
  locator (group path, template line number and template line text, action,
  ``_line_`` flag, compiled regex), raw captured values, the full match
  variable function chain with inputs/outputs/flags, and the first condition
  that returned ``flag=False`` (``rejection``).
* ``decision`` — the cross-rule choice TTP made for the shared span: all
  candidates, which candidate was selected, the outcome
  (``false_start_rejected``, ``parent_ended_skipped``,
  ``group_ended_skipped``, ``ended_group_reopened`` or ``dispatched``), and
  the ``started_groups``/``ended_groups`` snapshots before and after the
  decision.
* ``instances`` — the real group start/end ledger. Every successful start
  action gets a unique ``instance_id`` with its resolved result path, source
  start line and rule; ``_end_`` actions close the matching instance with the
  actual end line. Same dynamic key (for example two ``CAB=A`` cabinets in
  one file) produces separate instances keyed by the real start action and
  source line, never by the last value of the merged result key.
* ``end_windows`` / ``boundary_purges_at_line`` — ``_end_`` window truncation
  and cleanup events.
* ``resolution`` — the final verdict: ``rejected_by_match_condition``,
  ``blocked_by_ended_group``, ``blocked_by_group_boundary``,
  ``merged_into_record``, ``group_end_recorded`` or ``no_rule_match``, plus the
  concrete cabinet/slot record instance the line merged into or the boundary
  that blocked it.
* ``summary`` — a one-line Chinese conclusion.

Sample scenario
---------------

The repository ships a runnable two-``CAB=A`` sample under
``examples/line_audit/``:

* ``inspection_data.txt`` — two cabinet blocks both starting with ``CAB=A``.
  In the first cabinet line ``SLOT BAD`` matches both the slot start rule
  ``SLOT {{ slot | equal("OK") }}`` and the whole-line description capture
  ``{{ note | _line_ }}``; the start value ``BAD`` fails ``equal("OK")``.
  The false start candidate wins the multi-candidate decision and marks the
  slot template group ended, so the description candidate is not stored.
* In the second cabinet the same wording with value ``OK`` passes the
  condition and opens ``slots.SLOT-OK``; ``SLOT_CLOSE done`` matches the
  ``SLOT_CLOSE {{ ignore }} {{ _end_ }}`` end rule at line 7; the repeated
  description body at line 8 lies after the end line and is blocked by the
  group boundary.

Run it with the repository virtual environment:

.. code-block:: bash

    .venv/bin/python examples/line_audit/demo.py

The pytest coverage for this feature lives in
``test/pytest/test_line_audit.py`` and asserts the deciding rule and group
state for the first ambiguous line, the real start/end ledger for the second
cabinet, the boundary reason for the repeated line, unchanged normal results,
JSON serializability and the no-callback-reinvoke guarantee.

Limitations
-----------

* The recorder is populated for single-process parsing (the default for small
  inputs). Parsing large inputs in multiple processes does not return the
  recorder through the worker queue; normal results are unaffected.
* Line numbers refer to the supplied input text after input plugin functions
  have run; plain text inputs keep the user-visible 1-based numbering.

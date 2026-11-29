# SPDX-License-Identifier: MIT

"""
Tests for exception groups with attrs fields and position-tracked receipts.
"""

from __future__ import annotations

import pytest

import attr

from attr.exceptions import (
    BatchReport,
    BatchScheduler,
    ReceiptError,
)


# ---------------------------------------------------------------------------
# Test fixtures / domain exceptions
# ---------------------------------------------------------------------------


class ColumnHeaderError(ValueError):
    pass


class BadRow(Exception):
    pass


class PartitionTimeout(TimeoutError):
    pass


class ConnectionReset(ConnectionError):
    pass


def make_partition(timeout):
    return ExceptionGroup(
        "partition-group",
        [BadRow("bad row"), timeout, ConnectionReset("reset")],
    )


def make_batch(timeout, *, batch="b-001"):
    return BatchReport(
        "BATCH-1",
        [
            ColumnHeaderError("bad header"),
            make_partition(timeout),
            make_partition(timeout),
        ],
        batch=batch,
    )


def leaves(group):
    out = []

    def walk(node):
        for child in node.exceptions:
            if isinstance(child, BaseExceptionGroup):
                walk(child)
            else:
                out.append(child)

    walk(group)
    return out


def shape(group):
    if group is None:
        return None
    if isinstance(group, BaseExceptionGroup):
        return (group.message, [shape(c) for c in group.exceptions])

    return type(group).__name__


def call_record(group, method, predicate):
    seen = []

    def recorder(exc):
        seen.append(
            (
                getattr(exc, "message", None),
                "GROUP"
                if isinstance(exc, BaseExceptionGroup)
                else type(exc).__name__,
            )
        )
        return predicate(exc)

    getattr(group, method)(recorder)

    return seen


# ---------------------------------------------------------------------------
# Construction / attrs integration
# ---------------------------------------------------------------------------


class TestConstruction:
    def test_is_native_exception_group(self):
        report = BatchReport("m", [ValueError("v")], batch="b")

        assert isinstance(report, ExceptionGroup)
        assert isinstance(report, Exception)
        assert report.message == "m"
        assert len(report.exceptions) == 1
        assert report.batch == "b"

    def test_has_attrs_fields(self):
        report = BatchReport("m", [ValueError("v")], batch="b")

        assert attr.has(type(report))
        names = {field.name for field in attr.fields(type(report))}
        assert {"batch", "_paths", "_registration"} <= names

    def test_native_repr_and_args(self):
        report = BatchReport("hello", [ValueError("v")], batch="b")

        assert report.args[0] == "hello"
        assert isinstance(report.args[1], list)
        assert len(report.args[1]) == 1
        assert "hello (1 sub-exception)" == str(report)
        assert repr(report).startswith("BatchReport(")

    def test_leaf_paths_track_positions(self):
        timeout = PartitionTimeout("t")
        report = make_batch(timeout)

        assert report.leaf_paths == (
            (0,),
            (1, 0),
            (1, 1),
            (1, 2),
            (2, 0),
            (2, 1),
            (2, 2),
        )


# ---------------------------------------------------------------------------
# split / subgroup parity with the built-in implementation
# ---------------------------------------------------------------------------


class TestNativeParity:
    @pytest.fixture
    def timeout(self):
        return PartitionTimeout("same-object")

    @pytest.fixture
    def predicates(self, timeout):
        return [
            lambda exc: isinstance(exc, TimeoutError),
            lambda exc: isinstance(exc, BaseExceptionGroup),
            lambda exc: exc is timeout,
            lambda exc: False,
            lambda exc: True,
            lambda exc: isinstance(exc, Exception),
            lambda exc: (
                isinstance(exc, BaseExceptionGroup) and exc.message == "inner"
            ),
            lambda exc: isinstance(exc, ValueError),
        ]

    def _tree(self, cls, timeout):
        return cls(
            "root",
            [
                ValueError("v"),
                cls("inner", [timeout, ValueError("v2")]),
                timeout,
                cls("sibling", [ConnectionReset("c")]),
            ],
        )

    def test_call_records_match_native(self, timeout, predicates):
        for predicate in predicates:
            for method in ("split", "subgroup"):
                native = self._tree(ExceptionGroup, timeout)
                mine = self._tree(BatchReport, timeout)

                assert call_record(native, method, predicate) == call_record(
                    mine, method, predicate
                )

    def test_tree_shapes_match_native(self, timeout, predicates):
        for predicate in predicates:
            native = self._tree(ExceptionGroup, timeout)
            mine = self._tree(BatchReport, timeout)

            native_match, native_rest = native.split(predicate)
            my_match, my_rest = mine.split(predicate)

            assert shape(native_match) == shape(my_match)
            assert shape(native_rest) == shape(my_rest)
            assert shape(native.subgroup(predicate)) == shape(
                mine.subgroup(predicate)
            )

    def test_leaf_identity_preserved(self, timeout):
        report = self._tree(BatchReport, timeout)

        match, _ = report.split(PartitionTimeout)

        assert all(leaf is timeout for leaf in leaves(match))
        assert len(leaves(match)) == 2

    def test_group_match_prunes_descendants(self):
        timeout = PartitionTimeout("t")
        report = make_batch(timeout)
        seen = []

        def whole_partition(exc):
            seen.append(exc)
            return (
                isinstance(exc, BaseExceptionGroup)
                and exc.message == "partition-group"
            )

        report.subgroup(whole_partition)

        # The leaves of a selected group are never handed to the predicate.
        assert not any(
            isinstance(exc, (BadRow, PartitionTimeout, ConnectionReset))
            for exc in seen
        )

    def test_wholesale_root_identity(self):
        report = BatchReport("r", [ValueError("v")])

        assert report.subgroup(Exception) is report
        match, rest = report.split(Exception)
        assert match is report
        assert rest is None

    def test_no_match_returns_none_side(self):
        report = BatchReport("r", [ValueError("v")])

        match, rest = report.split(ZeroDivisionError)

        assert match is None
        assert rest is not None
        assert rest is not report
        assert report.subgroup(ZeroDivisionError) is None

    def test_empty_intermediate_groups_are_pruned(self, timeout):
        report = BatchReport(
            "root",
            [ExceptionGroup("inner", [timeout]), ValueError("v")],
        )

        match, rest = report.split(TimeoutError)

        assert shape(match) == (
            "root",
            [("inner", ["PartitionTimeout"])],
        )
        assert shape(rest) == ("root", ["ValueError"])

    @pytest.mark.parametrize(
        "bad",
        [42, "no", None, (TimeoutError, 42), object()],
    )
    def test_invalid_predicate_rejected(self, bad):
        report = BatchReport("r", [ValueError("v")])

        with pytest.raises(TypeError, match="expected a function"):
            report.split(bad)
        with pytest.raises(TypeError, match="expected a function"):
            report.subgroup(bad)

    def test_tuple_predicate(self):
        report = BatchReport(
            "r", [TimeoutError("t"), ValueError("v"), KeyError("k")]
        )

        match, rest = report.split((TimeoutError, ValueError))

        assert len(match.exceptions) == 2
        assert rest is not None
        assert len(rest.exceptions) == 1


# ---------------------------------------------------------------------------
# Position tracking through derivation
# ---------------------------------------------------------------------------


class TestPositionTracking:
    def test_split_type_keeps_root_positions(self):
        timeout = PartitionTimeout("t")
        report = make_batch(timeout)

        match, rest = report.split(TimeoutError)

        assert isinstance(match, BatchReport)
        assert match.batch == "b-001"
        assert match.leaf_paths == ((1, 1), (2, 1))
        # The leading column header error is gone from the timeout report.
        assert rest.leaf_paths == (
            (0,),
            (1, 0),
            (1, 2),
            (2, 0),
            (2, 2),
        )
        assert type(rest.exceptions[0]) is ColumnHeaderError

    def test_second_occurrence_predicate(self):
        timeout = PartitionTimeout("t")
        report = make_batch(timeout)
        match, _ = report.split(TimeoutError)

        seen = []

        def second_only(exc):
            seen.append(exc)
            return exc is timeout and sum(1 for e in seen if e is timeout) == 2

        second, first = match.split(second_only)

        # Both occurrences are visible to the predicate.
        assert seen.count(timeout) == 2
        assert second.leaf_paths == ((2, 1),)
        assert first.leaf_paths == ((1, 1),)
        assert len(second.exceptions) == 1
        assert len(first.exceptions) == 1
        assert second.exceptions[0].exceptions[0] is timeout
        assert first.exceptions[0].exceptions[0] is timeout

    def test_subgroup_whole_partition(self):
        timeout = PartitionTimeout("t")
        _, rest = make_batch(timeout).split(TimeoutError)

        def whole_partition(exc):
            return (
                isinstance(exc, BaseExceptionGroup)
                and exc.message == "partition-group"
            )

        selected = rest.subgroup(whole_partition)

        assert isinstance(selected, BatchReport)
        assert len(selected.exceptions) == 2
        assert all(
            group.message == "partition-group" for group in selected.exceptions
        )


# ---------------------------------------------------------------------------
# Settlement semantics
# ---------------------------------------------------------------------------


def _second_only(timeout):
    seen = []

    def predicate(exc):
        seen.append(exc)
        return exc is timeout and sum(1 for e in seen if e is timeout) == 2

    return predicate


class TestSettlement:
    def test_full_scenario(self):
        timeout = PartitionTimeout("t")
        scheduler = BatchScheduler(batch_converter=str.upper)
        report = make_batch(timeout)
        submission = scheduler.register(report)

        # The batch converter runs exactly once at registration.
        assert report.batch == "B-001"

        match, _ = report.split(TimeoutError)
        second, first = match.split(_second_only(timeout))

        # Hand back the second occurrence first.
        assert submission.submit(second) == ((2, 1),)
        assert submission.open_paths == (
            (0,),
            (1, 0),
            (1, 1),
            (1, 2),
            (2, 0),
            (2, 2),
        )

        # A fresh report from the current pending work keeps the first timeout.
        fresh = submission.remaining_report()
        assert fresh.leaf_paths == (
            (0,),
            (1, 0),
            (1, 1),
            (1, 2),
            (2, 0),
            (2, 2),
        )
        assert isinstance(fresh.exceptions[1].exceptions[1], TimeoutError)

        # Now the old report holding the first occurrence closes its position.
        assert submission.submit(first) == ((1, 1),)
        assert submission.open_paths == (
            (0,),
            (1, 0),
            (1, 2),
            (2, 0),
            (2, 2),
        )

        # Bad rows, resets and the header survive in original order.
        assert [
            type(exc).__name__ for exc in leaves(submission.remaining_report())
        ] == [
            "ColumnHeaderError",
            "BadRow",
            "ConnectionReset",
            "BadRow",
            "ConnectionReset",
        ]

    def test_reversed_settlement_order(self):
        timeout = PartitionTimeout("t")
        report = make_batch(timeout)
        submission = BatchScheduler().register(report)
        match, _ = report.split(TimeoutError)
        second, first = match.split(_second_only(timeout))

        assert submission.submit(first) == ((1, 1),)
        assert submission.open_paths == (
            (0,),
            (1, 0),
            (1, 2),
            (2, 0),
            (2, 1),
            (2, 2),
        )
        assert submission.submit(second) == ((2, 1),)

    def test_duplicate_and_late_submissions_close_nothing(self):
        timeout = PartitionTimeout("t")
        report = make_batch(timeout)
        submission = BatchScheduler().register(report)
        match, _ = report.split(TimeoutError)
        second, first = match.split(_second_only(timeout))

        assert submission.submit(second) == ((2, 1),)
        # Repeating either report closes nothing further.
        assert submission.submit(second) == ()
        assert submission.submit(first) == ((1, 1),)
        assert submission.submit(first) == ()

    def test_report_submit_convenience(self):
        timeout = PartitionTimeout("t")
        report = make_batch(timeout)
        BatchScheduler().register(report)
        match, _ = report.split(TimeoutError)

        assert match.submit() == ((1, 1), (2, 1))
        assert match.submit() == ()

    def test_receipt_from_other_submission_rejected(self):
        timeout = PartitionTimeout("t")
        scheduler = BatchScheduler()
        first = scheduler.register(make_batch(timeout))
        other_report = make_batch(timeout)
        other = scheduler.register(other_report)
        match, _ = other_report.split(TimeoutError)
        subgroup = match.subgroup(TimeoutError)

        with pytest.raises(ReceiptError, match="different batch submission"):
            first.submit(match)
        with pytest.raises(ReceiptError, match="different batch submission"):
            first.submit(subgroup)
        # The owning submission accepts its own derived reports.
        assert other.submit(subgroup) == ((1, 1), (2, 1))

    def test_unregistered_report_rejected(self):
        report = BatchReport("r", [ValueError("v")])

        with pytest.raises(ReceiptError, match="has not been registered"):
            report.submit()

    def test_plain_value_rejected_as_receipt(self):
        timeout = PartitionTimeout("t")
        submission = BatchScheduler().register(make_batch(timeout))

        with pytest.raises(ReceiptError, match="must be BatchReport"):
            submission.submit(ValueError("not a report"))

    def test_reused_tree_and_batch_number_settle_independently(self):
        timeout = PartitionTimeout("t")
        scheduler = BatchScheduler(batch_converter=str.upper)

        first = scheduler.register(make_batch(timeout))
        second_report = make_batch(timeout, batch="b-001")
        second = scheduler.register(second_report)

        assert first.batch == "B-001"
        assert second.batch == "B-001"
        full_paths = (
            (0,),
            (1, 0),
            (1, 1),
            (1, 2),
            (2, 0),
            (2, 1),
            (2, 2),
        )
        assert first.open_paths == full_paths
        assert second.open_paths == full_paths

        # Closing a position in the second batch leaves the first untouched.
        match, _ = second_report.split(TimeoutError)
        second_only, _ = match.split(_second_only(timeout))
        assert second.submit(second_only) == ((2, 1),)

        assert first.open_paths == full_paths

    def test_remaining_report_prunes_and_keeps_order(self):
        timeout = PartitionTimeout("t")
        report = make_batch(timeout)
        submission = BatchScheduler().register(report)
        match, _ = report.split(TimeoutError)
        second, first = match.split(_second_only(timeout))

        submission.submit(second)
        submission.submit(first)

        remaining = submission.remaining_report()
        assert remaining.leaf_paths == (
            (0,),
            (1, 0),
            (1, 2),
            (2, 0),
            (2, 2),
        )

    def test_remaining_report_empty(self):
        report = BatchReport("r", [ValueError("v")])
        submission = BatchScheduler().register(report)
        match, _ = report.split(ValueError)
        submission.submit(match)

        assert submission.remaining_report() is None

    def test_remaining_report_is_a_submittable_receipt(self):
        report = BatchReport(
            "root", [TimeoutError("t"), ValueError("v")], batch="B"
        )
        submission = BatchScheduler().register(report)

        fresh = submission.remaining_report()

        assert fresh._registration is submission._registration
        assert fresh.submit() == ((0,), (1,))
        assert submission.open_paths == ()

    def test_remaining_report_custom_message(self):
        report = BatchReport(
            "original", [ValueError("h"), TimeoutError("t")], batch="B2"
        )
        submission = BatchScheduler().register(report)

        fresh = submission.remaining_report(message="fresh-report")

        assert fresh.message == "fresh-report"
        assert fresh.args[0] == "fresh-report"
        assert fresh.batch == "B2"
        assert fresh._registration is submission._registration
        assert fresh.leaf_paths == ((0,), (1,))
        # The renamed report is still a valid, settle-able receipt.
        assert fresh.submit() == ((0,), (1,))
        assert submission.open_paths == ()

    def test_nested_report_partial_match_stays_registered(self):
        timeout = PartitionTimeout("t")
        inner = BatchReport("inner", [ValueError("v"), timeout], batch="B-in")
        outer = BatchReport("outer", [inner, KeyError("k")], batch="B-out")
        submission = BatchScheduler().register(outer)

        match, _ = outer.split(TimeoutError)
        nested = match.exceptions[0]

        assert isinstance(nested, BatchReport)
        assert nested._registration is submission._registration
        assert nested.leaf_paths == ((0, 1),)
        assert nested.batch == "B-in"
        # The nested derived report is itself a valid receipt.
        assert nested.submit() == ((0, 1),)
        assert submission.open_paths == ((0, 0), (1,))
        # Re-submitting the containing report closes nothing twice.
        assert submission.submit(match) == ()

    def test_nested_report_wholesale_match_reanchors_paths(self):
        timeout = PartitionTimeout("t")
        inner = BatchReport("inner", [ValueError("v"), timeout], batch="B-in")
        outer = BatchReport("outer", [inner, KeyError("k")], batch="B-out")
        submission = BatchScheduler().register(outer)

        def select_inner(exc):
            return isinstance(exc, BatchReport) and exc.message == "inner"

        selected = outer.subgroup(select_inner)

        assert isinstance(selected, BatchReport)
        assert selected._registration is submission._registration
        assert selected.leaf_paths == ((0, 0), (0, 1))
        assert selected.submit() == ((0, 0), (0, 1))
        assert submission.open_paths == ((1,),)

    def test_same_leaf_object_at_distinct_positions(self):
        timeout = PartitionTimeout("dup")
        report = BatchReport(
            "dup",
            [timeout, ExceptionGroup("x", [timeout, timeout])],
            batch="D",
        )
        submission = BatchScheduler().register(report)

        assert report.leaf_paths == ((0,), (1, 0), (1, 1))
        match, _ = report.split(TimeoutError)

        assert match.leaf_paths == ((0,), (1, 0), (1, 1))
        assert submission.submit(match) == ((0,), (1, 0), (1, 1))
        assert submission.open_paths == ()


# ---------------------------------------------------------------------------
# Metadata preservation
# ---------------------------------------------------------------------------


class TestMetadata:
    def test_notes_cause_and_suppression(self):
        timeout = PartitionTimeout("t")
        report = BatchReport(
            "root",
            [ValueError("v"), ExceptionGroup("inner", [timeout])],
            batch="B",
        )
        report.add_note("root-note")
        report.__cause__ = ValueError("cause")
        report.exceptions[1].add_note("inner-note")

        match, _ = report.split(TimeoutError)

        assert match.__notes__ == ["root-note"]
        assert match.__cause__.args == ("cause",)
        assert match.__suppress_context__ is True
        assert match.exceptions[0].__notes__ == ["inner-note"]
        assert match.exceptions[0].__suppress_context__ is True

    def test_notes_are_copied_not_shared(self):
        report = BatchReport("r", [ValueError("v"), TimeoutError("t")])
        report.add_note("n")

        match, _ = report.split(TimeoutError)

        assert match.__notes__ == ["n"]
        assert match.__notes__ is not report.__notes__

    def test_traceback_only_on_top_level(self):
        timeout = PartitionTimeout("t")
        report = BatchReport(
            "root", [ExceptionGroup("inner", [timeout])], batch="B"
        )
        captured = {}

        try:
            raise report
        except ExceptionGroup as caught:
            match, _ = caught.split(TimeoutError)
            captured["top"] = match.__traceback__
            captured["inner"] = match.exceptions[0].__traceback__

        assert captured["top"] is not None
        assert captured["inner"] is None

    def test_raisable_and_catchable_with_except_star(self):
        timeout = PartitionTimeout("t")
        report = BatchReport("r", [timeout], batch="B")

        with pytest.raises(ExceptionGroup):
            raise report

        captured = {}
        try:
            raise report
        except* TimeoutError as caught:
            captured["group"] = caught

        assert isinstance(captured["group"], BatchReport)
        assert captured["group"].batch == "B"

    def test_subclass_and_batch_preserved_through_derivation(self):
        @attr.s(
            slots=True,
            init=False,
            eq=False,
            repr=False,
            auto_attribs=True,
        )
        class WarehouseReport(BatchReport):
            warehouse: str = attr.ib(default="wh")

            def __init__(
                self, message, exceptions, *, batch=None, warehouse="wh"
            ):
                super().__init__(message, exceptions, batch=batch)
                self.warehouse = warehouse

        report = WarehouseReport(
            "W",
            [ExceptionGroup("p", [ValueError("v"), PartitionTimeout("t")])],
            batch="B7",
            warehouse="north",
        )
        BatchScheduler().register(report)
        match, rest = report.split(TimeoutError)

        assert isinstance(match, WarehouseReport)
        assert match.warehouse == "north"
        assert match.batch == "B7"
        assert rest.warehouse == "north"


# ---------------------------------------------------------------------------
# Converter and registration
# ---------------------------------------------------------------------------


class TestRegistration:
    def test_converter_runs_once(self):
        calls = []

        def convert(value):
            calls.append(value)
            return f"conv-{value}"

        timeout = PartitionTimeout("t")
        report = make_batch(timeout, batch=42)
        scheduler = BatchScheduler(batch_converter=convert)
        scheduler.register(report)

        match, rest = report.split(TimeoutError)
        match.split(TimeoutError)
        rest.subgroup(ValueError)

        assert calls == [42]
        assert match.batch == "conv-42"
        assert rest.batch == "conv-42"

    def test_original_report_remains_viewable(self):
        timeout = PartitionTimeout("t")
        report = make_batch(timeout)
        scheduler = BatchScheduler()
        submission = scheduler.register(report)

        match, _ = report.split(TimeoutError)
        submission.submit(match)

        # The original tree and derived reports stay viewable as-is.
        assert report.leaf_paths == (
            (0,),
            (1, 0),
            (1, 1),
            (1, 2),
            (2, 0),
            (2, 1),
            (2, 2),
        )
        assert match.leaf_paths == ((1, 1), (2, 1))

    def test_duplicate_registration_rejected(self):
        report = BatchReport("r", [ValueError("v")])
        scheduler = BatchScheduler()
        scheduler.register(report)

        with pytest.raises(ReceiptError, match="already been registered"):
            scheduler.register(report)

    def test_only_reports_can_register(self):
        with pytest.raises(TypeError, match="only BatchReport"):
            BatchScheduler().register(ExceptionGroup("r", [ValueError("v")]))


# ---------------------------------------------------------------------------
# Backwards compatibility
# ---------------------------------------------------------------------------


class TestBackwardsCompatibility:
    def test_plain_attrs_exception_unchanged(self):
        @attr.define
        class BadRowError(Exception):
            row: int
            reason: str

        error = BadRowError(7, "nope")

        assert error.row == 7
        assert attr.asdict(error) == {"row": 7, "reason": "nope"}

    def test_plain_exception_group_uses_native_behavior(self):
        group = ExceptionGroup("n", [TimeoutError("t"), ValueError("v")])

        match, rest = group.split(TimeoutError)

        assert type(match) is ExceptionGroup
        assert type(rest) is ExceptionGroup
        assert not hasattr(match, "batch")

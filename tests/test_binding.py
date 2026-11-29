# SPDX-License-Identifier: MIT

import pickle

import pytest

import attr
import attrs

from attr.binding import Binding
from attr.exceptions import BindingError


# ---------------------------------------------------------------------------
# Helpers mirroring the warehouse domain language.
# ---------------------------------------------------------------------------


def loose(raw):
    """``散N`` scans as N pieces everywhere."""
    if isinstance(raw, str) and raw.startswith("散"):
        return int(raw[1:])
    return raw


def box(pieces_per_box):
    """``乙货N箱`` scans as N boxes, each worth a field-specific piece count."""

    def _convert(raw):
        raw = loose(raw)
        if isinstance(raw, str) and raw.endswith("箱"):
            return int(raw[2:-1]) * pieces_per_box
        return raw

    return _convert


def max_total(limit):
    def _check(inst, attribute, value):
        if sum(value) > limit:
            raise ValueError("total %d exceeds limit %d" % (sum(value), limit))

    return _check


def same_as(other_name):
    def _check(inst, attribute, value):
        if list(value) != list(getattr(inst, other_name)):
            raise ValueError("the two fields disagree on the candidate")

    return _check


@attr.s
class Legacy:
    items = attr.ib(binding=True)


class TestFieldOptIn:
    def test_attribute_flag_defaults_off(self):
        @attrs.define
        class C:
            x: int = attrs.field()

        assert attrs.fields(C).x.binding is False

    def test_attribute_flag_exposed(self):
        @attrs.define
        class C:
            x: list = attrs.field(binding=True)

        assert attrs.fields(C).x.binding is True

    def test_attrib_keyword(self):
        assert Legacy.__attrs_attrs__[0].binding is True

    def test_frozen_classes_reject_binding_fields(self):
        with pytest.raises(ValueError, match="binding"):

            @attrs.frozen
            class Frozen:
                x: list = attrs.field(binding=True, default=[])

    @pytest.mark.parametrize("slots", [True, False])
    def test_construction_attaches_field(self, slots):
        @attrs.define(slots=slots)
        class Doc:
            items: list = attrs.field(binding=True, default=[])

        binding = Binding([1, 2])
        doc = Doc(items=binding)

        assert doc.items is binding

    def test_pickle_keeps_flag(self):
        @attrs.define
        class Doc:
            items: list = attrs.field(binding=True, default=[])

        restored = pickle.loads(pickle.dumps(attrs.fields(Doc).items))

        assert restored.binding is True

    def test_regular_field_after_binding_keeps_normal_init(self):
        import inspect

        @attrs.define
        class Mixed:
            bound: list = attrs.field(binding=True, default=[])
            plain: int = attrs.field(converter=int, default=0)

        source = inspect.getsource(Mixed.__init__)

        # The binding field routes through the setattr hook ...
        assert "setattr(self, 'bound', bound)" in source
        # ... while the regular field keeps the ordinary assignment and is
        # never pulled into the binding hook by an earlier field.
        assert "setattr(self, 'plain'" not in source
        assert "_setattr('plain'" in source

        doc = Mixed(bound=Binding([1]), plain="2")
        assert list(doc.bound) == [1]
        assert doc.plain == 2


class TestReplace:
    def test_commits_on_success(self):
        @attrs.define
        class Doc:
            items: list = attrs.field(binding=True, converter=int, default=[])

        binding = Binding([4, 5])
        doc = Doc(items=binding)

        binding.replace(1, "6")

        assert list(binding) == [4, 6]
        assert list(doc.items) == [4, 6]

    def test_confirmed_entries_are_carried_over(self):
        converted = []

        def recording(raw):
            converted.append(raw)
            return int(raw)

        @attrs.define
        class Doc:
            items: list = attrs.field(
                binding=True, converter=recording, default=[]
            )

        binding = Binding([4, 5])
        # Keep the participant alive; the registry only holds weak refs.
        doc = Doc(items=binding)

        binding.replace(1, "6")

        # Only the newly scanned entry is converted; 4 keeps its value.
        assert converted == ["6"]
        assert list(binding) == [4, 6]
        assert list(doc.items) == [4, 6]

    def test_rolls_back_on_validator_failure(self):
        @attrs.define
        class Doc:
            items: list = attrs.field(
                binding=True,
                converter=int,
                validator=max_total(15),
                default=[],
            )

        binding = Binding([4, 5])
        doc = Doc(items=binding)

        with pytest.raises(BindingError) as exc_info:
            binding.replace(1, "12")

        failure = exc_info.value.failures[0]
        assert failure.raw_value == "12"
        assert failure.slice == 1
        assert failure.attribute.name == "items"
        assert failure.converted_value == [4, 12]
        assert isinstance(failure.error, ValueError)
        assert list(binding) == [4, 5]
        assert list(doc.items) == [4, 5]

    def test_rolls_back_on_converter_failure(self):
        def boom(raw):
            raise RuntimeError("cannot read label")

        @attrs.define
        class Doc:
            items: list = attrs.field(binding=True, converter=boom)

        binding = Binding([1])
        doc = Doc(items=binding)

        with pytest.raises(BindingError) as exc_info:
            binding.replace(0, "x")

        failure = exc_info.value.failures[0]
        assert failure.raw_value == "x"
        assert failure.converted_value is None
        assert isinstance(failure.error, RuntimeError)
        assert list(binding) == [1]
        assert list(doc.items) == [1]

    def test_range_slice_splits_entries(self):
        @attrs.define
        class Doc:
            items: list = attrs.field(binding=True, converter=int, default=[])

        binding = Binding([1, 2, 3])
        doc = Doc(items=binding)

        binding.replace(slice(1, 2), ["4", "5"])

        assert list(binding) == [1, 4, 5, 3]
        assert list(doc.items) == [1, 4, 5, 3]

    def test_read_protocol(self):
        binding = Binding([1, 2, 3])

        assert len(binding) == 3
        assert binding[0] == 1
        assert list(binding) == [1, 2, 3]
        assert 2 in binding
        assert binding.count(1) == 1
        assert binding.index(3) == 2
        assert binding.copy() == [1, 2, 3]
        assert binding == [1, 2, 3]
        assert binding != [1]

    def test_global_validator_switch_is_honored(self):
        @attrs.define
        class Doc:
            items: list = attrs.field(
                binding=True,
                converter=int,
                validator=max_total(0),
                default=[],
            )

        binding = Binding([1])
        doc = Doc(items=binding)

        attr.set_run_validators(False)
        try:
            binding.replace(0, "2")
        finally:
            attr.set_run_validators(True)

        assert list(binding) == [2]
        assert list(doc.items) == [2]


class TestSharedCandidate:
    def test_two_fields_see_one_candidate(self):
        seen = {}

        def watch(other):
            def _check(inst, attribute, value):
                seen[attribute.name] = (
                    list(value),
                    list(getattr(inst, other)),
                )

            return _check

        @attrs.define
        class Doc:
            receiving: list = attrs.field(
                binding=True, validator=watch("review"), default=[]
            )
            review: list = attrs.field(
                binding=True, validator=watch("receiving"), default=[]
            )

        binding = Binding([1, 2])
        doc = Doc(receiving=binding, review=binding)

        binding.replace(0, 5)

        assert seen == {
            "receiving": ([5, 2], [5, 2]),
            "review": ([5, 2], [5, 2]),
        }
        assert list(doc.receiving) == [5, 2]
        assert list(doc.review) == [5, 2]

    def test_old_reference_sees_last_committed(self):
        observed = {}

        def spy(inst, attribute, value):
            observed["old"] = list(inst.old_ref)
            observed["new"] = list(value)
            if sum(value) > 10:
                raise ValueError("reject")

        @attrs.define
        class Holder:
            new: list = attrs.field(binding=True, validator=spy, default=[])
            old_ref: list = attrs.field(binding=True, default=[])

        old = Binding([1])
        target = Binding([9])
        holder = Holder(new=target, old_ref=old)

        with pytest.raises(BindingError):
            target.replace(0, 42)

        assert observed == {"old": [1], "new": [42]}
        assert list(old) == [1]
        assert list(target) == [9]
        assert list(holder.old_ref) == [1]

    def test_non_participating_fields_keep_working(self):
        calls = []

        @attrs.define
        class Mixed:
            bound: list = attrs.field(binding=True, default=[])
            plain: list = attrs.field(
                validator=lambda i, a, v: calls.append(v), default=[]
            )

        binding = Binding([1])
        doc = Mixed(bound=binding)
        calls.clear()

        binding.replace(0, 2)

        assert list(doc.bound) == [2]
        assert doc.plain == []
        assert calls == []

    def test_plain_assignment_detaches_field(self):
        @attrs.define
        class Doc:
            items: list = attrs.field(binding=True, default=[])

        binding = Binding([1])
        doc = Doc(items=binding)

        doc.items = [2]

        assert doc.items == [2]
        binding.replace(0, 3)
        assert list(binding) == [3]
        assert doc.items == [2]


class TestDisagreement:
    def test_different_interpretations_name_both_fields(self):
        @attrs.define
        class Doc:
            a: list = attrs.field(binding=True, converter=box(6), default=[])
            b: list = attrs.field(binding=True, converter=box(8), default=[])

        binding = Binding([4, 6])
        doc = Doc(a=binding, b=binding)

        with pytest.raises(BindingError) as exc_info:
            binding.replace(1, "乙货2箱")

        failures = exc_info.value.failures
        assert {failure.attribute.name for failure in failures} == {"a", "b"}
        by_name = {failure.attribute.name: failure for failure in failures}
        assert by_name["a"].converted_value == [4, 12]
        assert by_name["b"].converted_value == [4, 16]
        assert by_name["a"].slice == by_name["b"].slice == 1
        assert "a" in str(by_name["a"].error)
        assert "b" in str(by_name["a"].error)
        # No interpretation is adopted.
        assert list(binding) == [4, 6]
        assert list(doc.a) == [4, 6]

    def test_agreement_across_instances_commits(self):
        @attrs.define
        class First:
            items: list = attrs.field(binding=True, converter=int, default=[])

        @attrs.define
        class Second:
            items: list = attrs.field(binding=True, converter=int, default=[])

        binding = Binding([1])
        first = First(items=binding)
        second = Second(items=binding)

        binding.replace(0, "7")

        assert list(binding) == [7]
        assert list(first.items) == [7]
        assert list(second.items) == [7]


class TestTakeOver:
    def test_rejected_takeover_changes_nothing(self):
        @attrs.define
        class Doc:
            review: list = attrs.field(
                binding=True, validator=max_total(15), default=[]
            )

        source = Binding([4, 6])
        target = Binding([16])
        doc = Doc(review=source)

        with pytest.raises(BindingError):
            doc.review = target

        assert doc.review is source
        assert list(source) == [4, 6]
        assert list(target) == [16]

    def test_successful_takeover_moves_field(self):
        @attrs.define
        class Doc:
            review: list = attrs.field(
                binding=True, validator=max_total(15), default=[]
            )

        source = Binding([4, 6])
        target = Binding([7])
        doc = Doc(review=source)

        doc.review = target

        assert doc.review is target
        assert list(source) == [4, 6]
        # The field now participates in the new binding only.
        target.replace(0, 8)
        assert list(target) == [8]
        assert list(source) == [4, 6]

    def test_take_over_method(self):
        @attrs.define
        class Doc:
            items: list = attrs.field(binding=True, default=[])

        source = Binding([1])
        target = Binding([2])
        doc = Doc(items=source)

        source.take_over(target, doc, attrs.fields(Doc).items)

        assert doc.items is target

    def test_take_over_requires_binding(self):
        @attrs.define
        class Doc:
            items: list = attrs.field(binding=True, default=[])

        source = Binding([1])
        doc = Doc(items=source)

        with pytest.raises(TypeError):
            source.take_over([2], doc, attrs.fields(Doc).items)


class TestWarehouseStory:
    """The full acceptance scenario, expressed with the domain language."""

    def test_end_to_end(self):
        @attrs.define
        class ReceiptA:
            receiving: list = attrs.field(
                binding=True, converter=box(6), default=[]
            )
            review: list = attrs.field(
                binding=True,
                converter=box(6),
                validator=same_as("receiving"),
                default=[],
            )

        @attrs.define
        class AuditB:
            review: list = attrs.field(
                binding=True,
                converter=box(8),
                validator=max_total(15),
                default=[],
            )

        sequence_s = Binding([4, 5])
        sequence_t = Binding([16])

        a = ReceiptA(receiving=sequence_s, review=sequence_s)
        b = AuditB(review=sequence_s)

        sequence_s.replace(1, "散6")
        assert list(sequence_s) == [4, 6]
        assert list(a.receiving) == [4, 6]
        assert list(a.review) == [4, 6]
        assert list(b.review) == [4, 6]

        with pytest.raises(BindingError):
            b.review = sequence_t
        assert b.review is sequence_s
        assert list(sequence_s) == [4, 6]
        assert list(sequence_t) == [16]

        with pytest.raises(BindingError) as exc_info:
            sequence_s.replace(1, "散12")
        failure = exc_info.value.failures[0]
        assert failure.raw_value == "散12"
        assert failure.slice == 1
        assert failure.converted_value == [4, 12]
        assert list(sequence_s) == [4, 6]

        with pytest.raises(BindingError):
            sequence_s.replace(1, "乙货2箱")
        assert list(sequence_s) == [4, 6]
        assert list(sequence_t) == [16]

        sequence_t[:] = [7]
        b.review = sequence_t
        assert b.review is sequence_t

        sequence_s.replace(1, "乙货2箱")
        assert list(sequence_s) == [4, 12]
        assert list(a.receiving) == [4, 12]
        assert list(a.review) == [4, 12]
        assert list(b.review) == [7]

        with pytest.raises(BindingError):
            sequence_t.replace(0, "散16")
        assert list(sequence_t) == [7]
        assert list(sequence_s) == [4, 12]


class TestRegistryLifecycle:
    def test_dead_instances_are_dropped(self):
        import gc

        @attrs.define
        class Doc:
            items: list = attrs.field(binding=True, default=[])

        binding = Binding([1])
        doc = Doc(items=binding)
        assert sum(1 for _ in binding._entries()) == 1

        del doc
        gc.collect()

        assert list(binding._entries()) == []

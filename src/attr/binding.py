# SPDX-License-Identifier: MIT

"""
Shared, transactional bindings for fields that opt into keeping one common
managed value.

A `Binding` is a managed sequence that can live in more than one field at a
time, including fields on different instances and classes.  Every field
sharing a binding keeps seeing the same object, so ordinary attribute access
keeps working.

Updates are negotiated before they become visible.  A slice replacement hands
the *same* original raw value to every participating field; each field runs
its own converter and its own validator on its interpretation.  The committed
content changes only once all fields accept and their normalized results are
identical.  While a proposal is being validated, participating fields see the
candidate through a context-local overlay, whereas readers of any other
binding keep seeing the last committed value.

.. versionadded:: 26.2.0
"""

from __future__ import annotations

import contextvars
import weakref

from . import _config, setters
from ._make import Attribute, Converter
from .exceptions import BindingError


__all__ = [
    "Binding",
    "BindingFailure",
    "binding_setattr",
]


# binding id -> candidate sequence visible while that binding is negotiating.
# Context-local so that only code running inside the operation (for example a
# validator reading a sibling field) ever sees a candidate; every other
# reader falls back to the last committed content.
_pending: contextvars.ContextVar[dict | None] = contextvars.ContextVar(
    "attrs_binding_pending", default=None
)


def _pending_overlays():
    return _pending.get() or {}


class BindingFailure:
    """
    Explains why one field rejected a binding operation.

    Attributes:
        attribute: The field whose rules rejected the candidate.
        raw_value: The original value handed to the operation before any
            conversion.
        slice: The slice position the operation targeted, or `None` when a
            whole binding was taken over.
        converted_value: The candidate produced by the field's own converter
            (equal to *raw_value* if the field has no converter).
        error: The original exception raised by the converter or validator.

    .. versionadded:: 26.2.0
    """

    __slots__ = (
        "attribute",
        "converted_value",
        "error",
        "raw_value",
        "slice",
    )

    def __init__(self, attribute, raw_value, slice, converted_value, error):
        self.attribute = attribute
        self.raw_value = raw_value
        self.slice = slice
        self.converted_value = converted_value
        self.error = error

    def __repr__(self):
        return (
            "BindingFailure(attribute=%r, raw_value=%r, slice=%r, "
            "converted_value=%r, error=%r)"
            % (
                self.attribute.name,
                self.raw_value,
                self.slice,
                self.converted_value,
                self.error,
            )
        )

    def __str__(self):
        location = (
            "slice %r" % (self.slice,)
            if self.slice is not None
            else "whole binding"
        )
        return "field %r rejected raw value %r at %s: %s" % (
            self.attribute.name,
            self.raw_value,
            location,
            self.error,
        )


def _convert(attribute, raw_value, instance):
    """
    Run *attribute*'s own converter on *raw_value*.
    """
    converter = attribute.converter
    if converter is None:
        return raw_value

    if not isinstance(converter, Converter):
        converter = Converter(converter)

    return converter(raw_value, instance, attribute)


def _validate(instance, attribute, value):
    """
    Run *attribute*'s own validator on *value*, honoring the global switch.
    """
    if _config._run_validators is False:
        return

    validator = attribute.validator
    if validator is not None:
        validator(instance, attribute, value)


class _MemberRegistry:
    """
    Maps participating instances to their bound fields.

    Entries are keyed by ``id()`` and hold a weak reference (plus a
    finalizer that drops the entry) so unhashable but weak-referenceable
    instances -- the common ``attrs.define`` case -- don't keep the binding
    alive.  Instances that cannot be weakly referenced are held strongly.
    """

    __slots__ = ("_strong", "_weak")

    def __init__(self):
        # id -> (weakref, {attribute name: Attribute})
        self._weak: dict = {}
        # id -> (instance, {attribute name: Attribute})
        self._strong: dict = {}

    def add(self, instance, attribute):
        instance_id = id(instance)
        entry = self._weak.get(instance_id) or self._strong.get(instance_id)
        if entry is not None:
            entry[1][attribute.name] = attribute
            return

        try:
            ref = weakref.ref(instance)
        except TypeError:
            self._strong[instance_id] = (
                instance,
                {attribute.name: attribute},
            )
            return

        fields = {attribute.name: attribute}
        self._weak[instance_id] = (ref, fields)
        weakref.finalize(instance, self._weak.pop, instance_id, None)

    def remove(self, instance, attribute):
        instance_id = id(instance)
        entry = self._weak.get(instance_id) or self._strong.get(instance_id)
        if entry is None:
            return

        entry[1].pop(attribute.name, None)
        if not entry[1]:
            self._weak.pop(instance_id, None)
            self._strong.pop(instance_id, None)

    def entries(self):
        for ref, fields in list(self._weak.values()):
            instance = ref()
            if instance is None:
                continue

            for attribute in list(fields.values()):
                yield instance, attribute

        for instance, fields in list(self._strong.values()):
            for attribute in list(fields.values()):
                yield instance, attribute


class Binding(list):
    """
    A managed sequence that can be shared by several fields.

    The binding behaves like an ordinary list for readers, but slice
    replacements (`replace`) and binding takeovers (`take_over`) are
    transactional: they only change the committed content once every
    participating field has accepted its own converted and validated
    interpretation.

    Args:
        values: Initial committed content.  Every entry is treated as an
            already confirmed value.

    .. versionadded:: 26.2.0
    """

    __slots__ = ("_members",)

    def __init__(self, values=()):
        super().__init__(values)
        self._members = _MemberRegistry()

    def __repr__(self):
        return "Binding(%r)" % (list(self._view()),)

    def _view(self):
        """
        The content currently visible: a negotiated candidate if one is
        active for this binding in this context, else the committed list.
        """
        return _pending_overlays().get(id(self), self)

    def __getitem__(self, index):
        return list.__getitem__(self._view(), index)

    def __iter__(self):
        return list.__iter__(self._view())

    def __len__(self):
        return list.__len__(self._view())

    def __contains__(self, item):
        return list.__contains__(self._view(), item)

    def __eq__(self, other):
        return list.__eq__(list(self._view()), other)

    def __ne__(self, other):
        return list.__ne__(list(self._view()), other)

    def count(self, value):
        return list.count(self._view(), value)

    def index(self, value, *args):
        return list.index(self._view(), value, *args)

    def copy(self):
        return list(self._view())

    # A Binding, like the list it subclasses, is mutable and unhashable.
    __hash__ = None

    def attach(self, instance, attribute):
        """
        Register *attribute* of *instance* as a participant of this binding.
        """
        if not isinstance(attribute, Attribute):
            msg = "expected an attrs Attribute, got %r" % (attribute,)
            raise TypeError(msg)

        self._members.add(instance, attribute)

    def detach(self, instance, attribute):
        """
        Remove *attribute* of *instance* from this binding's participants.
        """
        self._members.remove(instance, attribute)

    def _entries(self):
        return self._members.entries()

    def _interpret_slice(
        self, committed, position, raw_value, instance, attribute
    ):
        """
        Build one field's candidate by keeping the confirmed entries and
        converting only the newly scanned entries.

        *position* is an integer index or a `slice`; a slice expects
        *raw_value* to be an iterable of raw entries (for splitting or
        moving a range) and each entry is converted independently.
        """
        candidate = list(committed)
        if isinstance(position, slice):
            converted = [
                _convert(attribute, item, instance) for item in raw_value
            ]
        else:
            converted = _convert(attribute, raw_value, instance)
        candidate[position] = converted
        return candidate

    def _run_member(
        self,
        instance,
        attribute,
        converted_candidate,
        raw_value,
        position,
        view_ids,
    ):
        """
        Validate one member's already converted candidate, exposing it
        through every binding named by *view_ids* while the validator runs.
        """
        overlay = dict.fromkeys(view_ids, converted_candidate)
        token = _pending.set({**_pending_overlays(), **overlay})
        try:
            _validate(instance, attribute, converted_candidate)
        except Exception as error:  # noqa: BLE001
            return BindingFailure(
                attribute, raw_value, position, converted_candidate, error
            )
        finally:
            _pending.reset(token)

        return converted_candidate

    def _disagreement_failures(self, accepted, raw_value, position):
        """
        Turn differing normalized results into one failure per field that
        names both fields the two interpretations came from.
        """
        failures = []
        reference_field, reference = accepted[0]
        for other_field, other_candidate in accepted[1:]:
            if other_candidate == reference:
                continue

            for losing_field, losing, counterpart, counterpart_value in (
                (
                    reference_field,
                    reference,
                    other_field,
                    other_candidate,
                ),
                (
                    other_field,
                    other_candidate,
                    reference_field,
                    reference,
                ),
            ):
                error = ValueError(
                    "field %r interprets %r as %r, but field %r interprets "
                    "the same raw value as %r"
                    % (
                        losing_field.name,
                        raw_value,
                        losing,
                        counterpart.name,
                        counterpart_value,
                    )
                )
                failures.append(
                    BindingFailure(
                        losing_field, raw_value, position, losing, error
                    )
                )

        return failures

    def _negotiate(self, raw_candidate, raw_value, position):
        """
        Let every member interpret and validate *raw_candidate*.

        Already confirmed entries are carried over unchanged; only the
        scanned entries are converted per field.  Returns the common
        converted content, or raises `BindingError` without changing
        anything.
        """
        committed = list(self)
        accepted = []
        failures = []
        for instance, attribute in self._entries():
            try:
                candidate = self._interpret_slice(
                    committed, position, raw_value, instance, attribute
                )
            except Exception as error:  # noqa: BLE001
                failures.append(
                    BindingFailure(attribute, raw_value, position, None, error)
                )
                continue

            result = self._run_member(
                instance,
                attribute,
                candidate,
                raw_value,
                position,
                (id(self),),
            )
            if isinstance(result, BindingFailure):
                failures.append(result)
            else:
                accepted.append((attribute, result))

        if len(accepted) >= 2:
            failures.extend(
                self._disagreement_failures(accepted, raw_value, position)
            )

        if failures:
            raise BindingError(failures)

        return accepted[0][1] if accepted else raw_candidate

    def replace(self, position, raw_value):
        """
        Replace the entry at *position* with the raw *raw_value*.

        *position* is either an integer index or a `slice` object.  With a
        range slice, *raw_value* must be an iterable of raw entries, which
        lets one scan split or move part of the sequence.  Every member
        converts the scanned entries with its own converter and validates
        the whole resulting sequence with its own validator; entries that
        were already confirmed keep their values.  The committed content
        changes only if every member accepts and all normalized results
        agree.

        Raises:
            attrs.exceptions.BindingError: If a member rejects the candidate
                or the interpretations disagree.  Nothing is changed.
        """
        raw_candidate = list(self)
        if isinstance(position, slice):
            raw_candidate[position] = list(raw_value)
        else:
            raw_candidate[position] = raw_value

        committed = self._negotiate(raw_candidate, raw_value, position)

        self[:] = committed

    def accept_takeover(self, instance, attribute, current):
        """
        Validate that *attribute* may join this binding.

        *current* is the binding (or other value) the field still holds
        while the takeover is being negotiated.  This binding's content is
        already confirmed, so the joining field validates it as-is without
        re-running its converter; its validator still sees the candidate
        through the old reference.  Returns the binding on success, raises
        `BindingError` otherwise.
        """
        candidate = list(self)
        view_ids = {id(self)}
        if isinstance(current, Binding):
            view_ids.add(id(current))

        result = self._run_member(
            instance,
            attribute,
            candidate,
            candidate,
            None,
            tuple(view_ids),
        )
        if isinstance(result, BindingFailure):
            raise BindingError([result])

        if isinstance(current, Binding):
            current.detach(instance, attribute)
        self.attach(instance, attribute)
        return self

    def take_over(self, other, instance, attribute):
        """
        Make *attribute* of *instance* share the *other* binding instead.

        The field must accept *other*'s committed content under its own
        conversion and validation rules.  On success the field leaves this
        binding, joins *other* and its stored value becomes *other*.  On
        failure `attrs.exceptions.BindingError` is raised and nothing moves.
        """
        if not isinstance(other, Binding):
            msg = "can only take over another Binding, got %r" % (other,)
            raise TypeError(msg)

        other.accept_takeover(instance, attribute, self)
        object.__setattr__(instance, attribute.name, other)


def binding_setattr(instance, attribute, new_value):
    """
    ``on_setattr`` hook installed on fields that opt into shared bindings.

    Assigning a `Binding` attaches the field to it (validating a takeover
    when the field already holds another binding); assigning any other
    value detaches the field from its current binding and runs the field's
    ordinary converter and validator.
    """
    try:
        current = getattr(instance, attribute.name)
    except AttributeError:
        current = None

    if isinstance(new_value, Binding):
        if isinstance(current, Binding) and current is not new_value:
            return new_value.accept_takeover(instance, attribute, current)

        new_value.attach(instance, attribute)
        return new_value

    if isinstance(current, Binding):
        current.detach(instance, attribute)

    converted = setters.convert(instance, attribute, new_value)
    setters.validate(instance, attribute, converted)
    return converted

"""
Non fail-fast validation and cross-reference diagnostics.

``load`` intentionally stops at the first problem.  Editors need a different
view: all problems which are definitely present, plus hints describing what is
still unresolved and which fields have to be fixed before a conclusion can be
drawn.  :func:`validate_all` provides that view::

    result = validate_all(yaml_string, schema)
    for problem in result.confirmed:
        print(problem.message)
    for hint in result.pending:
        print(hint.message)

The result is also iterable (over confirmed problems followed by pending
hints) and exposes ``.diagnostics``, ``.issues``, ``.errors`` and ``.hints``.
"""

from strictyaml.compound import Map, MapCombined, MapPattern, Seq, UniqueSeq, FixedSeq
from strictyaml.exceptions import YAMLValidationError
from strictyaml.references import Reference, Targets
from strictyaml.ruamel.comments import CommentedMap, CommentedSeq
from strictyaml.validators import OrValidator, Validator
from strictyaml import parser as _parser


class DiagnosticLocation(object):
    """A line/column that a diagnostic refers to."""

    def __init__(self, path, line=None, column=None, label=None, text=None):
        self.path = tuple(path)
        self.line = line
        self.column = column
        self.label = label
        self.text = text

    @property
    def pointer(self):
        return "/" + "/".join(str(part) for part in self.path) if self.path else "/"

    def as_dict(self):
        return {
            "path": list(self.path),
            "pointer": self.pointer,
            "line": self.line,
            "column": self.column,
            "label": self.label,
        }

    def __repr__(self):
        return "DiagnosticLocation({0!r}, line={1!r}, column={2!r})".format(
            self.path, self.line, self.column
        )


class Diagnostic(object):
    """
    One message for an editor.

    ``status`` is either ``"confirmed"`` (the problem is definitely present) or
    ``"pending"`` (a conclusion cannot be reached until ``pending_on`` fields
    are fixed).
    """

    def __init__(
        self,
        code,
        message,
        status="confirmed",
        path=(),
        location=None,
        field=None,
        value=None,
        related=(),
        pending_on=(),
        target=None,
        source=None,
        defaulted=(),
        severity="error",
    ):
        self.code = code
        self.message = message
        self.status = status
        self.path = tuple(path)
        self.location = location
        self.field = field
        self.value = value
        self.related = list(related)
        self.pending_on = list(pending_on)
        self.target = target
        self.source = source
        self.defaulted = tuple(defaulted)
        self.severity = severity

    @property
    def confirmed(self):
        return self.status == "confirmed"

    @property
    def pending(self):
        return self.status == "pending"

    @property
    def is_confirmed(self):
        return self.confirmed

    @property
    def is_pending(self):
        return self.pending

    @property
    def line(self):
        return self.location.line if self.location is not None else None

    @property
    def column(self):
        return self.location.column if self.location is not None else None

    @property
    def pointer(self):
        return (
            self.location.pointer
            if self.location is not None
            else "/" + "/".join(str(part) for part in self.path)
        )

    @property
    def pending_fields(self):
        return self.pending_on

    def as_dict(self):
        return {
            "code": self.code,
            "message": self.message,
            "severity": self.severity,
            "status": self.status,
            "path": list(self.path),
            "pointer": self.pointer,
            "field": self.field,
            "value": self.value,
            "line": self.line,
            "column": self.column,
            "related": [item.as_dict() for item in self.related],
            "pending_on": [
                item.as_dict() if hasattr(item, "as_dict") else item
                for item in self.pending_on
            ],
            "defaulted": list(self.defaulted),
        }

    def __str__(self):
        if self.location is not None and self.location.line is not None:
            return "{0} (line {1}, column {2})".format(
                self.message, self.location.line, self.location.column
            )
        return self.message

    def __repr__(self):
        return "Diagnostic({0!r}, status={1!r}, path={2!r})".format(
            self.code, self.status, self.path
        )


class PendingField(object):
    """A field which has to become valid before a reference can be resolved."""

    def __init__(self, path, field, reason=None, location=None):
        self.path = tuple(path)
        self.field = field
        self.reason = reason
        self.location = location

    @property
    def pointer(self):
        if self.location is not None:
            return self.location.pointer
        return "/" + "/".join(str(part) for part in self.path)

    def as_dict(self):
        return {
            "path": list(self.path),
            "pointer": self.pointer,
            "field": self.field,
            "reason": self.reason,
        }

    def __repr__(self):
        return "PendingField({0!r}, {1!r})".format(self.path, self.field)


class ValidationResult(object):
    """The result of :func:`validate_all`."""

    def __init__(self, document=None, confirmed=None, pending=None, data=None):
        self.document = document
        self.confirmed = list(confirmed or [])
        self.pending = list(pending or [])
        self.data = data

    @property
    def diagnostics(self):
        return self.confirmed + self.pending

    @property
    def issues(self):
        return self.confirmed

    @property
    def errors(self):
        return self.confirmed

    @property
    def problems(self):
        return self.confirmed

    @property
    def hints(self):
        return self.pending

    @property
    def ok(self):
        return not self.confirmed

    @property
    def valid(self):
        return not self.confirmed

    def __iter__(self):
        return iter(self.diagnostics)

    def __len__(self):
        return len(self.confirmed)

    def __getitem__(self, index):
        return self.diagnostics[index]

    def __bool__(self):
        return bool(self.confirmed)

    __nonzero__ = __bool__

    def __repr__(self):
        return "ValidationResult(confirmed={0}, pending={1})".format(
            len(self.confirmed), len(self.pending)
        )


class _FieldState(object):
    """Partial knowledge about one value in the document."""

    def __init__(self, path, chunk, kind, validator=None):
        self.path = tuple(path)
        self.chunk = chunk
        self.kind = kind
        self.validator = validator
        self.children = {}
        self.items = []
        self.present = True
        self.valid = True
        self.defaulted = False
        self.value = None
        self.reference = None
        self.references = []
        self._location = None

    def location(self):
        if self._location is not None:
            return self._location
        return _chunk_location(self.chunk, self.path)

    def child(self, key):
        return self.children.get(key)

    def __repr__(self):
        return "_FieldState({0!r}, kind={1!r}, valid={2!r})".format(
            self.path, self.kind, self.valid
        )


class _Walker(object):
    def __init__(self, document, schema, label):
        self.document = document
        self.schema = schema
        self.label = label
        self.problems = []
        self.root = None
        self.by_path = {}
        self.references = []

    def walk(self):
        self.root = self._walk(self.schema, self.document, (), None)
        self._resolve_references()
        return self

    # -- schema walking ---------------------------------------------------

    def _walk(self, validator, chunk, path, owner, location=None):
        state = _FieldState(path, chunk, "unknown", validator)
        state._location = location if location is not None else _chunk_location(
            chunk, path
        )
        self.by_path[path] = state

        if isinstance(validator, Reference):
            # A bare Reference annotation: validate like Any.
            state.kind = "any"
            state.value = chunk.contents
            return state
        if isinstance(validator, Targets):
            return self._walk(
                validator.validator, chunk, path, owner, state._location
            )

        if isinstance(validator, Map):
            self._walk_map(validator, chunk, state)
        elif isinstance(validator, MapPattern):
            self._walk_map_pattern(validator, chunk, state)
        elif isinstance(validator, MapCombined):
            self._walk_map_combined(validator, chunk, state)
        elif isinstance(validator, (Seq, UniqueSeq)):
            self._walk_sequence(validator, chunk, state, validator._validator)
            self._register_references(validator, state)
        elif isinstance(validator, FixedSeq):
            self._walk_fixed_sequence(validator, chunk, state)
        elif isinstance(validator, OrValidator):
            self._walk_or(validator, chunk, state)
        elif isinstance(validator, Validator):
            if isinstance(chunk.contents, (CommentedMap, CommentedSeq)):
                state.valid = False
                state.value = None
                self._add_scalar_problem(
                    chunk,
                    path,
                    "",
                    "expected {0}, found {1}".format(
                        _rule_description(validator), chunk.found()
                    ),
                    location=state.location(),
                )
            else:
                self._walk_scalar(validator, chunk, state)
        else:
            state.kind = "unknown"
            state.value = chunk.contents
        return state

    def _walk_map(self, validator, chunk, state):
        state.kind = "map"
        if not chunk.is_mapping():
            state.valid = False
            state.value = None
            self._add_scalar_problem(
                chunk, state.path, "a mapping", "expected a mapping, found {0}".format(chunk.found())
            )
            return
        state.value = {}
        raw_items = chunk.expect_mapping()
        seen = set()
        schema_keys = set(validator._validator_dict.keys())
        for key_chunk, value_chunk in raw_items:
            raw_key = key_chunk.contents
            key_path = state.path + (raw_key,)
            key_state = _FieldState(key_path, key_chunk, "key", validator._key_validator)
            key_state._location = _chunk_location(key_chunk, key_path)
            try:
                validator._key_validator(key_chunk)
                key_state.value = raw_key
            except YAMLValidationError as error:
                key_state.valid = False
                self._add_validation_problem(error, key_chunk, key_path, "key")
            if raw_key not in schema_keys:
                self._add_scalar_problem(
                    key_chunk,
                    key_path,
                    "a mapping",
                    "unexpected key not in schema '{0}'".format(raw_key),
                    code="unexpected-field",
                )
                continue
            seen.add(raw_key)
            child_validator = validator._validator_dict[raw_key]
            child_path = state.path + (raw_key,)
            child_state = self._walk(
                child_validator,
                value_chunk,
                child_path,
                state,
                _value_location(chunk, raw_key, child_path, value_chunk),
            )
            state.children[raw_key] = child_state
            if child_state.valid:
                state.value[raw_key] = child_state.value

        for key in schema_keys:
            if key in seen:
                continue
            child_validator = validator._validator_dict[key]
            child_path = state.path + (key,)
            if key in validator._defaults:
                default = validator._defaults[key]
                child_state = _FieldState(child_path, chunk, "scalar", child_validator)
                child_state.present = False
                child_state.defaulted = True
                child_state.value = default
                child_state._location = _chunk_location(chunk, state.path)
                state.children[key] = child_state
                state.value[key] = default
            elif key in validator._required_keys:
                child_state = _FieldState(child_path, chunk, "missing", child_validator)
                child_state.present = False
                child_state.valid = False
                child_state._location = _chunk_location(chunk, state.path)
                state.children[key] = child_state
                state.valid = False
                self._add_scalar_problem(
                    chunk,
                    child_path,
                    "a mapping",
                    "required key '{0}' not found".format(key),
                    code="missing-field",
                    anchor_path=state.path,
                )
            else:
                child_state = _FieldState(child_path, chunk, "missing", child_validator)
                child_state.present = False
                child_state.value = None
                child_state._location = _chunk_location(chunk, state.path)
                state.children[key] = child_state

        self._register_references(validator, state)

    def _register_references(self, validator, state):
        state.reference = getattr(validator, "_reference", None)
        state.references = list(getattr(validator, "_references", ()) or ())
        for reference in ([state.reference] if state.reference is not None else []):
            self.references.append((reference, state))
        for reference in state.references:
            self.references.append((reference, state))

    def _walk_map_pattern(self, validator, chunk, state):
        state.kind = "map"
        if not chunk.is_mapping():
            state.valid = False
            self._add_scalar_problem(
                chunk, state.path, "a mapping", "expected a mapping, found {0}".format(chunk.found())
            )
            return
        state.value = {}
        for key_chunk, value_chunk in chunk.expect_mapping():
            raw_key = key_chunk.contents
            key_path = state.path + (raw_key,)
            key_state = _FieldState(key_path, key_chunk, "key", validator.key_validator)
            try:
                validator.key_validator(key_chunk)
                key_state.value = raw_key
            except YAMLValidationError as error:
                key_state.valid = False
                self._add_validation_problem(error, key_chunk, key_path, "key")
            child_state = self._walk(
                validator._value_validator,
                value_chunk,
                key_path,
                state,
                _value_location(chunk, raw_key, key_path, value_chunk),
            )
            state.children[raw_key] = child_state
            if child_state.valid:
                state.value[raw_key] = child_state.value

    def _walk_map_combined(self, validator, chunk, state):
        if not chunk.is_mapping():
            state.valid = False
            self._add_scalar_problem(
                chunk, state.path, "a mapping", "expected a mapping, found {0}".format(chunk.found())
            )
            return
        state.kind = "map"
        state.value = {}
        schema_keys = set(validator._validator_dict.keys())
        for key_chunk, value_chunk in chunk.expect_mapping():
            raw_key = key_chunk.contents
            child_validator = validator._validator_dict.get(
                raw_key, validator._value_validator
            )
            child_path = state.path + (raw_key,)
            child_state = self._walk(
                child_validator,
                value_chunk,
                child_path,
                state,
                _value_location(chunk, raw_key, child_path, value_chunk),
            )
            state.children[raw_key] = child_state
            if child_state.valid:
                state.value[raw_key] = child_state.value

    def _walk_sequence(self, validator, chunk, state, item_validator):
        state.kind = "sequence"
        if not chunk.is_sequence():
            state.valid = False
            self._add_scalar_problem(
                chunk, state.path, "a sequence", "expected a sequence, found {0}".format(chunk.found())
            )
            return
        state.value = []
        for index, item_chunk in enumerate(chunk.expect_sequence()):
            item_path = state.path + (index,)
            item_state = self._walk(
                item_validator,
                item_chunk,
                item_path,
                state,
                _index_location(chunk, index, item_path),
            )
            state.items.append(item_state)
            state.children[index] = item_state
            if item_state.valid:
                state.value.append(item_state.value)

    def _walk_fixed_sequence(self, validator, chunk, state):
        state.kind = "sequence"
        if not chunk.is_sequence():
            state.valid = False
            self._add_scalar_problem(
                chunk, state.path, "a sequence", "expected a sequence, found {0}".format(chunk.found())
            )
            return
        sequence = chunk.expect_sequence()
        if len(sequence) != len(validator._validators):
            state.valid = False
            self._add_scalar_problem(
                chunk,
                state.path,
                "",
                "expected a sequence of {0} elements, found {1}".format(
                    len(validator._validators), len(sequence)
                ),
            )
        state.value = []
        for index, (item_chunk, item_validator) in enumerate(
            zip(sequence, validator._validators)
        ):
            item_path = state.path + (index,)
            item_state = self._walk(
                item_validator,
                item_chunk,
                item_path,
                state,
                _index_location(chunk, index, item_path),
            )
            state.items.append(item_state)
            state.children[index] = item_state
            if item_state.valid:
                state.value.append(item_state.value)

    def _walk_or(self, validator, chunk, state):
        errors = []
        for branch in _or_branches(validator):
            try:
                result = branch(chunk)
                state.kind = "or"
                state.value = result.data
                state.valid = True
                return
            except YAMLValidationError as error:
                errors.append(error)
        state.kind = "or"
        state.valid = False
        state.value = None
        if errors:
            self._add_validation_problem(
                errors[0], chunk, state.path, "value", location=state.location()
            )

    def _walk_scalar(self, validator, chunk, state):
        state.kind = "scalar"
        try:
            result = validator(chunk)
            state.value = result.data
            state.valid = True
        except YAMLValidationError as error:
            state.valid = False
            state.value = None
            self._add_validation_problem(
                error, chunk, state.path, "value", location=state.location()
            )
        except Exception as error:  # pragma: no cover - defensive
            state.valid = False
            state.value = None
            self._add_scalar_problem(
                chunk,
                state.path,
                "a value",
                str(error),
                code="invalid-scalar",
                location=state.location(),
            )

    # -- problem helpers --------------------------------------------------

    def _add_validation_problem(self, error, chunk, path, field, location=None):
        message = _validation_message(error)
        self._add_scalar_problem(
            chunk,
            path,
            "",
            message,
            code="invalid-scalar",
            field=field,
            value=getattr(chunk, "contents", None),
            location=location,
        )

    def _add_scalar_problem(
        self,
        chunk,
        path,
        expecting,
        message,
        code="invalid-scalar",
        field=None,
        value=None,
        anchor_path=None,
        location=None,
    ):
        if location is None:
            location = _chunk_location(
                chunk, anchor_path if anchor_path is not None else path
            )
        label = _format_path(anchor_path if anchor_path is not None else path)
        if field == "value" and path:
            field = _last_field(path)
        text = "{0}: {1}".format(label, message) if label else message
        self.problems.append(
            Diagnostic(
                code=code,
                message=text,
                status="confirmed",
                path=path,
                location=location,
                field=field,
                value=value if value is None else str(value),
            )
        )

    # -- references -------------------------------------------------------

    def _resolve_references(self):
        for reference, source_state in self.references:
            source_items = _source_items(reference, source_state, self.root, self.by_path)
            target_state = _find_record(self.by_path, reference.target_path)
            if target_state is None and reference.target_validator is not None:
                target_state = _find_record_by_validator(
                    self.by_path, reference.target_validator
                )
            for item in source_items:
                self._resolve_one(reference, item, target_state)

    def _resolve_one(self, reference, source, target_state):
        if target_state is None or target_state.kind != "sequence":
            # The target collection is not shaped like a sequence of targets.
            # This is a schema annotation problem, not a user data problem.
            return

        source_key = {}
        source_unknown = []
        for field in reference.match_fields:
            child = source.child(field)
            if child is None or not child.valid or not (
                child.present or child.defaulted
            ):
                source_unknown.append(field)
            else:
                source_key[field] = child.value
        if source_unknown:
            # The source itself is invalid; its own scalar problem is reported.
            # Do not invent a reference problem from incomplete data.
            return

        targets = target_state.items
        possible = []
        confirmed = []
        for target in targets:
            target_info = _target_info(reference, target)
            matches_possible = True
            matches_confirmed = True
            for field in reference.match_fields:
                known = field in target_info["values"]
                if known:
                    if target_info["values"][field] != source_key.get(field):
                        matches_possible = False
                        matches_confirmed = False
                        break
                else:
                    matches_confirmed = False
            if matches_possible:
                possible.append((target, target_info))
            if matches_confirmed:
                confirmed.append((target, target_info))

        key_text = "/".join(str(source_key[field]) for field in reference.match_fields)
        source_text = _format_path(source.path)
        source_location = source.location()

        if len(confirmed) >= 2:
            related = [_target_location(target) for target, _ in confirmed]
            default_notes = _default_notes(confirmed)
            message = "{0} is ambiguous: {1} targets match '{2}'".format(
                source_text, len(confirmed), key_text
            )
            if default_notes:
                message += " ({0})".format("; ".join(default_notes))
            self.problems.append(
                Diagnostic(
                    code="ambiguous-target",
                    message=message,
                    status="confirmed",
                    path=source.path,
                    location=source_location,
                    target=target_state.path,
                    source=source.path,
                    related=related,
                    defaulted=_defaulted_fields(confirmed),
                )
            )
            return

        if len(confirmed) == 1 and len(possible) == 1:
            target, target_info = confirmed[0]
            self._apply_requirements(reference, source, target, target_info, key_text)
            return

        if len(possible) == 0:
            self.problems.append(
                Diagnostic(
                    code="missing-target",
                    message="{0}: no target matches '{1}'".format(source_text, key_text),
                    status="confirmed",
                    path=source.path,
                    location=source_location,
                    target=target_state.path,
                    source=source.path,
                )
            )
            return

        # At least one target might match, but some of its fields are still
        # invalid (or there are several such targets).  Do not claim a missing
        # target or a missing partion key yet - report what to fix instead.
        pending_on = []
        for target, target_info in possible:
            for field in target_info["unknown"]:
                pending_on.append(
                    PendingField(
                        target.path + (field,),
                        field,
                        "{0}.{1} is not valid yet".format(_format_path(target.path), field),
                        _field_location(target, field),
                    )
                )
        if len(confirmed) == 1 and len(possible) > 1:
            other_fields = []
            for target, target_info in possible:
                if target is confirmed[0][0]:
                    continue
                for field in target_info["unknown"]:
                    other_fields.append(
                        PendingField(
                            target.path + (field,),
                            field,
                            "{0}.{1} could still make this reference ambiguous".format(
                                _format_path(target.path), field
                            ),
                            _field_location(target, field),
                        )
                    )
            if other_fields:
                pending_on = other_fields
        deduped = _dedupe_pending(pending_on)
        if not deduped:
            deduped = [
                PendingField(
                    target.path,
                    reference.match_fields[0] if reference.match_fields else "target",
                    "target fields are not resolved yet",
                    target.location(),
                )
                for target, _ in possible
            ]
        self.problems.append(
            Diagnostic(
                code="reference-pending",
                message="{0}: waiting for {1} before the target '{2}' can be confirmed".format(
                    source_text,
                    ", ".join(
                        "{0}.{1}".format(_format_path(item.path[:-1]), item.field)
                        for item in deduped
                    ),
                    key_text,
                ),
                status="pending",
                path=source.path,
                location=source_location,
                target=target_state.path,
                source=source.path,
                related=[_target_location(target) for target, _ in possible],
                pending_on=deduped,
            )
        )

    def _apply_requirements(self, reference, source, target, target_info, key_text):
        target_text = _format_path(target.path)
        for required_field in reference.requirements:
            condition_field, condition_value = reference.requirements[required_field]
            condition_child = target.child(condition_field)
            condition_known = condition_child is not None and condition_child.valid
            condition_defaulted = bool(condition_child and condition_child.defaulted)
            if condition_known and (
                condition_child.present or condition_child.defaulted
            ):
                actual = condition_child.value
            elif condition_child is None and condition_field == reference.partitioned_field:
                actual = reference.default_partitioned
                condition_known = True
                condition_defaulted = True
            elif (
                condition_known
                and not condition_child.present
                and condition_field == reference.partitioned_field
            ):
                actual = reference.default_partitioned
                condition_defaulted = True
            elif (
                condition_known
                and not condition_child.present
                and condition_field == reference.warehouse_field
            ):
                actual = reference.default_warehouse
                condition_defaulted = True
            else:
                actual = None

            if not condition_known:
                pending = PendingField(
                    target.path + (condition_field,),
                    condition_field,
                    "{0}.{1} is not valid yet".format(target_text, condition_field),
                    _field_location(target, condition_field),
                )
                message = "{0}: waiting for {1}.{2} before deciding whether '{3}' is required".format(
                    _format_path(source.path), target_text, condition_field, required_field
                )
                self.problems.append(
                    Diagnostic(
                        code="reference-pending",
                        message=message,
                        status="pending",
                        path=source.path,
                        location=source.location(),
                        target=target.path,
                        source=source.path,
                        related=[_target_location(target)],
                        pending_on=[pending],
                    )
                )
                continue

            if not _condition_matches(actual, condition_value):
                continue

            source_field = source.child(required_field)
            missing = source_field is None or (
                not source_field.present and not source_field.defaulted
            )
            if source_field is not None and source_field.present and source_field.valid:
                continue
            if source_field is not None and source_field.present and not source_field.valid:
                # The scalar problem for the source field is already reported.
                continue
            if missing:
                notes = []
                if condition_defaulted:
                    notes.append(
                        "{0} was omitted and defaults to {1}".format(
                            condition_field, _display_value(condition_value)
                        )
                    )
                for field in reference.match_fields:
                    child = target.child(field)
                    if child is not None and child.defaulted:
                        notes.append(
                            "{0} was omitted and defaults to {1}".format(
                                field, _display_value(child.value)
                            )
                        )
                note_text = " ({0})".format("; ".join(notes)) if notes else ""
                location = source.location()
                path = source.path
                message = "{0}: target {1} matches '{2}' and has {3} enabled, so '{4}' is required{5}".format(
                    _format_path(source.path),
                    target_text,
                    key_text,
                    condition_field,
                    required_field,
                    note_text,
                )
                self.problems.append(
                    Diagnostic(
                        code="missing-partition-key"
                        if required_field == reference.partition_key_field
                        else "missing-required-field",
                        message=message,
                        status="confirmed",
                        path=path,
                        location=location,
                        field=required_field,
                        target=target.path,
                        source=source.path,
                        related=[_target_location(target)],
                        defaulted=tuple(
                            [condition_field] if condition_defaulted else []
                        ),
                    )
                )


def validate_all(yaml_string, schema=None, label="<unicode string>"):
    """
    Validate *yaml_string* without stopping at the first problem.

    Returns a :class:`ValidationResult`.  ``load`` is unchanged and still raises
    on the first problem.
    """
    from strictyaml.any_validator import Any

    if schema is None:
        schema = Any()
    try:
        document = _parser.generic_load(yaml_string, schema=Any(), label=label)
    except Exception as error:
        if not hasattr(error, "problem"):
            raise
        location = DiagnosticLocation(
            (),
            line=getattr(getattr(error, "problem_mark", None), "line", 0) + 1,
            column=getattr(getattr(error, "problem_mark", None), "column", 0) + 1,
            label=label,
        )
        message = "{0}: {1}".format(
            getattr(error, "context", None) or "while parsing",
            getattr(error, "problem", str(error)),
        )
        return ValidationResult(
            document=None,
            confirmed=[
                Diagnostic(
                    code="parse-error",
                    message=message,
                    status="confirmed",
                    path=(),
                    location=location,
                )
            ],
            pending=[],
            data=None,
        )
    walker = _Walker(document._chunk, schema, label).walk()
    result_data = _document_data(walker.root)
    return ValidationResult(
        document=document,
        confirmed=[item for item in walker.problems if item.status == "confirmed"],
        pending=[item for item in walker.problems if item.status == "pending"],
        data=result_data,
    )


def diagnostics(yaml_string, schema=None, label="<unicode string>"):
    """Alias for :func:`validate_all`."""
    return validate_all(yaml_string, schema=schema, label=label)


def check(yaml_string, schema=None, label="<unicode string>"):
    """Alias for :func:`validate_all`."""
    return validate_all(yaml_string, schema=schema, label=label)


def load_all(yaml_string, schema=None, label="<unicode string>"):
    """Alias for :func:`validate_all`."""
    return validate_all(yaml_string, schema=schema, label=label)


# -- helpers --------------------------------------------------------------


def _or_branches(validator):
    if isinstance(validator, OrValidator):
        return _or_branches(validator._validator_a) + _or_branches(
            validator._validator_b
        )
    return [validator]


def _rule_description(validator):
    description = getattr(validator, "rule_description", None)
    if description:
        return description
    return "a {0}".format(validator.__class__.__name__.lower())


def _last_field(path):
    return path[-1] if path else None


def _format_path(path):
    if not path:
        return "<document>"
    result = ""
    for part in path:
        if isinstance(part, int):
            result += "[{0}]".format(part)
        elif result == "":
            result = str(part)
        else:
            result += "." + str(part)
    return result


def _display_value(value):
    if isinstance(value, bool):
        return "yes" if value else "no"
    if value is None:
        return "null"
    return str(value)


def _condition_matches(actual, expected):
    if isinstance(expected, bool):
        if isinstance(actual, bool):
            return actual == expected
        if isinstance(actual, str):
            return actual.strip().lower() in (
                ("yes", "true", "on", "1", "y")
                if expected
                else ("no", "false", "off", "0", "n")
            )
    return actual == expected


def _validation_message(error):
    problem = getattr(error, "problem", None) or str(error).split("\n")[0]
    context = getattr(error, "context", None)
    if context and context.startswith("when expecting"):
        return "{0} {1}".format(context, problem)
    if context:
        return "{0}: {1}".format(context, problem)
    return problem


def _chunk_location(chunk, path):
    contents = chunk.contents
    line = None
    column = None
    if hasattr(contents, "lc"):
        try:
            line = contents.lc.line
            column = contents.lc.col
        except (AttributeError, KeyError, TypeError):
            line = None
            column = None
        if line is None and path:
            last = path[-1]
            if isinstance(last, int):
                try:
                    line, column = contents.lc.item(last)
                except (AttributeError, KeyError, TypeError):
                    line = None
            else:
                try:
                    line, column = contents.lc.key(last)
                except (AttributeError, KeyError, TypeError):
                    line = None
    if line is None:
        try:
            line = chunk.start_line() - 1
            column = 0
        except Exception:
            line = 0
            column = 0
    return DiagnosticLocation(path, line=line + 1, column=(column or 0) + 1)


def _value_location(chunk, raw_key, path, value_chunk=None):
    contents = chunk.contents
    try:
        line, column = contents.lc.value(raw_key)
    except (AttributeError, KeyError, TypeError):
        return _chunk_location(value_chunk if value_chunk is not None else chunk, path)
    return DiagnosticLocation(path, line=line + 1, column=column + 1)


def _index_location(chunk, index, path):
    contents = chunk.contents
    try:
        line, column = contents.lc.item(index)
    except (AttributeError, KeyError, TypeError):
        return _chunk_location(chunk, path)
    return DiagnosticLocation(path, line=line + 1, column=column + 1)


def _find_record(by_path, path):
    if path is None:
        return None
    return by_path.get(tuple(path))


def _find_record_by_validator(by_path, validator):
    for state in by_path.values():
        if state.validator is validator:
            return state
    return None


def _target_info(reference, target):
    values = {}
    unknown = []
    defaulted = []
    for field in set(reference.match_fields) | set(
        [condition for condition, _ in reference.requirements.values()]
    ):
        child = target.child(field)
        if child is not None and child.valid and (
            child.present or child.defaulted
        ):
            values[field] = child.value
            if child.defaulted:
                defaulted.append(field)
        elif child is None and field == reference.partitioned_field:
            values[field] = reference.default_partitioned
            defaulted.append(field)
        elif child is None and field == reference.warehouse_field:
            values[field] = reference.default_warehouse
            defaulted.append(field)
        elif (
            child is not None
            and child.valid
            and not child.present
            and not child.defaulted
            and field == reference.partitioned_field
        ):
            values[field] = reference.default_partitioned
            defaulted.append(field)
        elif (
            child is not None
            and child.valid
            and not child.present
            and not child.defaulted
            and field == reference.warehouse_field
        ):
            values[field] = reference.default_warehouse
            defaulted.append(field)
        else:
            unknown.append(field)
    return {
        "values": values,
        "unknown": unknown,
        "defaulted": defaulted,
    }


def _field_location(target, field):
    child = target.child(field)
    if child is not None and child.present:
        return child.location()
    return target.location()


def _target_location(target):
    location = target.location()
    return DiagnosticLocation(
        target.path, line=location.line, column=location.column, label=location.label
    )


def _defaulted_fields(candidates):
    fields = []
    for _, info in candidates:
        for field in info["defaulted"]:
            if field not in fields:
                fields.append(field)
    return tuple(fields)


def _default_notes(candidates):
    notes = []
    for target, info in candidates:
        for field in info["defaulted"]:
            note = "{0}.{1} defaults to {2}".format(
                _format_path(target.path), field, _display_value(info["values"][field])
            )
            if note not in notes:
                notes.append(note)
    return notes


def _dedupe_pending(items):
    seen = set()
    result = []
    for item in items:
        key = (item.path, item.field)
        if key in seen:
            continue
        seen.add(key)
        result.append(item)
    return result


def _source_items(reference, source_state, root, by_path):
    if source_state.kind == "map":
        return [source_state]
    if source_state.kind == "sequence":
        return list(source_state.items)
    return []


def _document_data(state):
    if state is None:
        return None
    if state.kind == "map":
        return dict(
            (key, _document_data(child))
            for key, child in state.children.items()
            if child.valid
        )
    if state.kind == "sequence":
        return [_document_data(item) for item in state.items if item.valid]
    return state.value

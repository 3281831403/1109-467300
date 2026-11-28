import enum
import re
import typing as t
from collections.abc import Mapping

import jsonschema
import regress


class RegexVariantName(enum.Enum):
    default = "default"
    nonunicode = "nonunicode"
    python = "python"


class UnsupportedRegexError(ValueError):
    """A schema regex could not be compiled by the selected regex engine."""

    def __init__(self, pattern: str, engine_name: str, cause: Exception) -> None:
        self.pattern = pattern
        self.engine_name = engine_name
        self.cause = cause
        super().__init__(
            f"the {engine_name!r} regex variant does not support the schema regex "
            f"{pattern!r}: {cause}"
        )


class RegexImplementation:
    """
    A high-level interface for getting at the different possible
    implementations of regex behaviors.
    """

    _concrete: "_ConcreteImplementation"

    def __init__(self, variant: RegexVariantName) -> None:
        self.variant = variant

        if self.variant == RegexVariantName.default:
            self._concrete = _RegressImplementation()
        elif self.variant == RegexVariantName.nonunicode:
            self._concrete = _NonunicodeRegressImplementation()
        else:
            self._concrete = _PythonImplementation()

        self.check_format = self._concrete.check_format
        self.engine_name = self._concrete.engine_name
        self.pattern_keyword = self._concrete.pattern_keyword
        self.patternProperties_keyword = self._concrete.patternProperties_keyword
        self.additionalProperties_keyword = (
            self._concrete.additionalProperties_keyword
        )
        self.unevaluatedProperties_keyword = (
            self._concrete.unevaluatedProperties_keyword
        )
        self.unevaluatedProperties_draft2019_keyword = (
            self._concrete.unevaluatedProperties_draft2019_keyword
        )

    def ensure_valid_pattern(self, pattern: str) -> None:
        self._concrete.ensure_valid_pattern(pattern)


class _ConcreteImplementation(t.Protocol):
    def check_format(self, instance: t.Any) -> bool: ...

    def ensure_valid_pattern(self, pattern: str) -> None: ...

    def pattern_keyword(
        self, validator: t.Any, pattern: str, instance: str, schema: t.Any
    ) -> t.Iterator[jsonschema.ValidationError]: ...

    def patternProperties_keyword(
        self,
        validator: t.Any,
        patternProperties: dict[str, t.Any],
        instance: dict[str, t.Any],
        schema: t.Any,
    ) -> t.Iterator[jsonschema.ValidationError]: ...

    def additionalProperties_keyword(
        self,
        validator: t.Any,
        additionalProperties: t.Any,
        instance: dict[str, t.Any],
        schema: t.Any,
    ) -> t.Iterator[jsonschema.ValidationError]: ...

    def unevaluatedProperties_keyword(
        self,
        validator: t.Any,
        unevaluatedProperties: t.Any,
        instance: dict[str, t.Any],
        schema: t.Any,
    ) -> t.Iterator[jsonschema.ValidationError]: ...

    def unevaluatedProperties_draft2019_keyword(
        self,
        validator: t.Any,
        unevaluatedProperties: t.Any,
        instance: dict[str, t.Any],
        schema: t.Any,
    ) -> t.Iterator[jsonschema.ValidationError]: ...


def _extras_msg(extras: list[str]) -> tuple[str, str]:
    verb = "was" if len(extras) == 1 else "were"
    return ", ".join(repr(extra) for extra in extras), verb


def _is_valid(errs_it: t.Iterator[jsonschema.ValidationError]) -> bool:
    return next(errs_it, None) is None


def _lookup_recursive_ref(resolver: t.Any) -> t.Any:
    # mirror jsonschema's 2019-09 handling of '$recursiveRef'
    resolved = resolver.lookup("#")
    if isinstance(resolved.contents, Mapping) and resolved.contents.get(
        "$recursiveAnchor"
    ):
        for uri, _ in resolver.dynamic_scope():
            next_resolved = resolver.lookup(uri)
            if not isinstance(
                next_resolved.contents, Mapping
            ) or not next_resolved.contents.get("$recursiveAnchor"):
                break
            resolved = next_resolved
    return resolved


class _PatternKeywords:
    """
    Keyword implementations which must use the selected regex engine.

    jsonschema's built-in implementations of these keywords use python's ``re``
    module internally, which can disagree with (or fail outright under) the
    regex engine selected on the command line. In particular, ``patternProperties``
    membership in these keywords must be decided by the same engine which
    validates the matching subschema.
    """

    engine_name: str

    def _compile_pattern(self, pattern: str) -> t.Any:  # pragma: no cover
        raise NotImplementedError

    def _match(self, compiled: t.Any, value: str) -> t.Any:  # pragma: no cover
        raise NotImplementedError

    def _pattern_matches(self, pattern: str, value: str) -> bool:
        return bool(self._match(self._compile_pattern(pattern), value))

    def ensure_valid_pattern(self, pattern: str) -> None:
        try:
            self._compile_pattern(pattern)
        except Exception as e:
            raise UnsupportedRegexError(pattern, self.engine_name, e) from e

    def pattern_keyword(
        self, validator: t.Any, pattern: str, instance: str, schema: t.Any
    ) -> t.Iterator[jsonschema.ValidationError]:
        if not validator.is_type(instance, "string"):
            return

        if not self._pattern_matches(pattern, instance):
            yield jsonschema.ValidationError(f"{instance!r} does not match {pattern!r}")

    def patternProperties_keyword(
        self,
        validator: t.Any,
        patternProperties: dict[str, t.Any],
        instance: dict[str, t.Any],
        schema: t.Any,
    ) -> t.Iterator[jsonschema.ValidationError]:
        if not validator.is_type(instance, "object"):
            return

        for pattern, subschema in patternProperties.items():
            regress_pattern = self._compile_pattern(pattern)
            for k, v in instance.items():
                if self._match(regress_pattern, k):
                    yield from validator.descend(
                        v,
                        subschema,
                        path=k,
                        schema_path=pattern,
                    )

    def _is_property_covered(self, schema: t.Any, property: str) -> bool:
        properties = schema.get("properties", {})
        if isinstance(properties, dict) and property in properties:
            return True
        for pattern in schema.get("patternProperties", {}):
            if self._pattern_matches(pattern, property):
                return True
        return False

    def additionalProperties_keyword(
        self,
        validator: t.Any,
        additionalProperties: t.Any,
        instance: dict[str, t.Any],
        schema: t.Any,
    ) -> t.Iterator[jsonschema.ValidationError]:
        if not validator.is_type(instance, "object"):
            return

        extras = [
            property
            for property in instance
            if not self._is_property_covered(schema, property)
        ]

        if validator.is_type(additionalProperties, "object"):
            for extra in extras:
                yield from validator.descend(
                    instance[extra],
                    additionalProperties,
                    path=extra,
                )
        elif not additionalProperties and extras:
            if "patternProperties" in schema:
                verb = "does" if len(extras) == 1 else "do"
                joined = ", ".join(repr(each) for each in sorted(extras))
                patterns = ", ".join(
                    repr(each) for each in sorted(schema["patternProperties"])
                )
                error = f"{joined} {verb} not match any of the regexes: {patterns}"
                yield jsonschema.ValidationError(error)
            else:
                error = "Additional properties are not allowed (%s %s unexpected)"
                yield jsonschema.ValidationError(
                    error % _extras_msg(sorted(extras, key=str))
                )

    def _find_evaluated_property_keys_by_schema(
        self,
        validator: t.Any,
        instance: dict[str, t.Any],
        schema: t.Any,
        _path: frozenset[int] = frozenset(),
    ) -> list[str]:
        if id(schema) in _path:
            return []
        path = _path | {id(schema)}

        if validator.is_type(schema, "boolean"):
            return []
        evaluated_keys: list[str] = []

        ref = schema.get("$ref")
        if ref is not None:
            resolved = validator._resolver.lookup(ref)
            evolved = validator.evolve(
                schema=resolved.contents,
                _resolver=resolved.resolver,
            )
            evaluated_keys.extend(
                self._find_evaluated_property_keys_by_schema(
                    evolved, instance, resolved.contents, path
                )
            )

        dynamic_ref = schema.get("$dynamicRef")
        if dynamic_ref is not None:
            resolved = validator._resolver.lookup(dynamic_ref)
            evolved = validator.evolve(
                schema=resolved.contents,
                _resolver=resolved.resolver,
            )
            evaluated_keys.extend(
                self._find_evaluated_property_keys_by_schema(
                    evolved, instance, resolved.contents, path
                )
            )

        if "$recursiveRef" in schema:
            resolved = _lookup_recursive_ref(validator._resolver)
            evolved = validator.evolve(
                schema=resolved.contents,
                _resolver=resolved.resolver,
            )
            evaluated_keys.extend(
                self._find_evaluated_property_keys_by_schema(
                    evolved, instance, resolved.contents, path
                )
            )

        properties = schema.get("properties")
        if validator.is_type(properties, "object"):
            evaluated_keys += properties.keys() & instance.keys()

        for keyword in ("additionalProperties", "unevaluatedProperties"):
            if (subschema := schema.get(keyword)) is None:
                continue
            evaluated_keys += [
                key
                for key, value in instance.items()
                if _is_valid(validator.descend(value, subschema))
            ]

        if "patternProperties" in schema:
            for property in instance:
                for pattern in schema["patternProperties"]:
                    if self._pattern_matches(pattern, property):
                        evaluated_keys.append(property)

        if "dependentSchemas" in schema:
            for property, subschema in schema["dependentSchemas"].items():
                if property not in instance:
                    continue
                evaluated_keys += self._find_evaluated_property_keys_by_schema(
                    validator, instance, subschema, path
                )

        for keyword in ("allOf", "oneOf", "anyOf"):
            for subschema in schema.get(keyword, []):
                if not _is_valid(validator.descend(instance, subschema)):
                    continue
                evaluated_keys += self._find_evaluated_property_keys_by_schema(
                    validator, instance, subschema, path
                )

        if "if" in schema:
            if validator.evolve(schema=schema["if"]).is_valid(instance):
                evaluated_keys += self._find_evaluated_property_keys_by_schema(
                    validator, instance, schema["if"], path
                )
                if "then" in schema:
                    evaluated_keys += self._find_evaluated_property_keys_by_schema(
                        validator, instance, schema["then"], path
                    )
            elif "else" in schema:
                evaluated_keys += self._find_evaluated_property_keys_by_schema(
                    validator, instance, schema["else"], path
                )

        return evaluated_keys

    def unevaluatedProperties_keyword(
        self,
        validator: t.Any,
        unevaluatedProperties: t.Any,
        instance: dict[str, t.Any],
        schema: t.Any,
    ) -> t.Iterator[jsonschema.ValidationError]:
        return self._unevaluated_properties(
            validator,
            unevaluatedProperties,
            instance,
            schema,
            self._find_evaluated_property_keys_by_schema,
        )

    def unevaluatedProperties_draft2019_keyword(
        self,
        validator: t.Any,
        unevaluatedProperties: t.Any,
        instance: dict[str, t.Any],
        schema: t.Any,
    ) -> t.Iterator[jsonschema.ValidationError]:
        # draft 2019-09 defines "evaluated" differently from 2020-12: an
        # 'additionalProperties'/'unevaluatedProperties' subschema marks every
        # property it names as evaluated, without requiring the value to be valid
        return self._unevaluated_properties(
            validator,
            unevaluatedProperties,
            instance,
            schema,
            self._find_evaluated_property_keys_draft2019,
        )

    def _unevaluated_properties(
        self,
        validator: t.Any,
        unevaluatedProperties: t.Any,
        instance: dict[str, t.Any],
        schema: t.Any,
        find_evaluated_keys: t.Callable[
            [t.Any, dict[str, t.Any], t.Any], list[str]
        ],
    ) -> t.Iterator[jsonschema.ValidationError]:
        if not validator.is_type(instance, "object"):
            return

        evaluated_keys = find_evaluated_keys(validator, instance, schema)
        unevaluated_keys: list[str] = []
        for property in instance:
            if property in evaluated_keys:
                continue
            for _ in validator.descend(
                instance[property],
                unevaluatedProperties,
                path=property,
                schema_path=property,
            ):
                unevaluated_keys.append(property)

        if unevaluated_keys:
            if unevaluatedProperties is False:
                error = "Unevaluated properties are not allowed (%s %s unexpected)"
                yield jsonschema.ValidationError(
                    error % _extras_msg(sorted(unevaluated_keys, key=str))
                )
            else:
                error = (
                    "Unevaluated properties are not valid under "
                    "the given schema (%s %s unevaluated and invalid)"
                )
                yield jsonschema.ValidationError(
                    error % _extras_msg(unevaluated_keys)
                )

    def _find_evaluated_property_keys_draft2019(
        self,
        validator: t.Any,
        instance: dict[str, t.Any],
        schema: t.Any,
        _path: frozenset[int] = frozenset(),
    ) -> list[str]:
        # track the active recursion path only, so that a subschema shared by
        # sibling branches is still analyzed in each of them
        if id(schema) in _path:
            return []
        path = _path | {id(schema)}

        if validator.is_type(schema, "boolean"):
            return []
        evaluated_keys: list[str] = []

        ref = schema.get("$ref")
        if ref is not None:
            resolved = validator._resolver.lookup(ref)
            evolved = validator.evolve(
                schema=resolved.contents,
                _resolver=resolved.resolver,
            )
            evaluated_keys.extend(
                self._find_evaluated_property_keys_draft2019(
                    evolved, instance, resolved.contents, path
                )
            )

        if "$recursiveRef" in schema:
            resolved = _lookup_recursive_ref(validator._resolver)
            evolved = validator.evolve(
                schema=resolved.contents,
                _resolver=resolved.resolver,
            )
            evaluated_keys.extend(
                self._find_evaluated_property_keys_draft2019(
                    evolved, instance, resolved.contents, path
                )
            )

        for keyword in (
            "properties",
            "additionalProperties",
            "unevaluatedProperties",
        ):
            if keyword not in schema:
                continue
            schema_value = schema[keyword]
            if validator.is_type(schema_value, "boolean") and schema_value:
                evaluated_keys += instance.keys()
            elif validator.is_type(schema_value, "object"):
                for property in schema_value:
                    if property in instance:
                        evaluated_keys.append(property)

        if "patternProperties" in schema:
            for property in instance:
                for pattern in schema["patternProperties"]:
                    if self._pattern_matches(pattern, property):
                        evaluated_keys.append(property)

        if "dependentSchemas" in schema:
            for property, subschema in schema["dependentSchemas"].items():
                if property not in instance:
                    continue
                evaluated_keys += self._find_evaluated_property_keys_draft2019(
                    validator, instance, subschema, path
                )

        for keyword in ("allOf", "oneOf", "anyOf"):
            if keyword not in schema:
                continue
            for subschema in schema[keyword]:
                if _is_valid(validator.descend(instance, subschema)):
                    evaluated_keys += self._find_evaluated_property_keys_draft2019(
                        validator, instance, subschema, path
                    )

        if "if" in schema:
            if validator.evolve(schema=schema["if"]).is_valid(instance):
                evaluated_keys += self._find_evaluated_property_keys_draft2019(
                    validator, instance, schema["if"], path
                )
                if "then" in schema:
                    evaluated_keys += self._find_evaluated_property_keys_draft2019(
                        validator, instance, schema["then"], path
                    )
            elif "else" in schema:
                evaluated_keys += self._find_evaluated_property_keys_draft2019(
                    validator, instance, schema["else"], path
                )

        return evaluated_keys


class _RegressImplementation(_PatternKeywords):
    engine_name = "default"

    def _compile_pattern(self, pattern: str) -> regress.Regex:
        return regress.Regex(pattern, flags="u")

    def _match(self, compiled: regress.Regex, value: str) -> t.Any:
        return compiled.find(value)

    def check_format(self, instance: t.Any) -> bool:
        if not isinstance(instance, str):
            return True
        try:
            self._compile_pattern(instance)
        except regress.RegressError:
            return False
        return True


class _NonunicodeRegressImplementation(_RegressImplementation):
    engine_name = "nonunicode"

    def _compile_pattern(self, pattern: str) -> regress.Regex:
        return regress.Regex(pattern)


class _PythonImplementation(_PatternKeywords):
    engine_name = "python"

    def _compile_pattern(self, pattern: str) -> re.Pattern[str]:
        return re.compile(pattern)

    def _match(self, compiled: re.Pattern[str], value: str) -> t.Any:
        return compiled.search(value)

    def check_format(self, instance: t.Any) -> bool:
        if not isinstance(instance, str):
            return True
        try:
            self._compile_pattern(instance)
        except re.error:
            return False
        return True

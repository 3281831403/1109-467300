from __future__ import annotations

import functools
import pathlib
import typing as t
import urllib.error
import urllib.parse

import jsonschema
from referencing import Registry

from ..builtin_schemas import get_builtin_schema
from ..formats import FormatOptions, format_checker_for_regex_impl, make_format_checker
from ..parsers import ParserSet
from ..regex_variants import RegexImplementation, UnsupportedRegexError
from ..utils import is_url_ish
from .errors import UnsupportedUrlScheme
from .readers import HttpSchemaReader, LocalSchemaReader, StdinSchemaReader
from .resolver import make_reference_registry


def _extend_with_default(
    validator_class: type[jsonschema.protocols.Validator],
) -> type[jsonschema.Validator]:
    validate_properties = validator_class.VALIDATORS["properties"]

    def set_defaults_then_validate(
        validator: jsonschema.Validator,
        properties: dict[str, dict[str, t.Any]],
        instance: dict[str, t.Any],
        schema: dict[str, t.Any],
    ) -> t.Iterator[jsonschema.ValidationError]:
        for property_name, subschema in properties.items():
            if "default" in subschema and property_name not in instance:
                instance[property_name] = subschema["default"]

        yield from validate_properties(
            validator,
            properties,
            instance,
            schema,
        )

    return jsonschema.validators.extend(
        validator_class,
        {"properties": set_defaults_then_validate},
    )


def _extend_with_pattern_implementation(
    validator_class: type[jsonschema.protocols.Validator],
    regex_impl: RegexImplementation,
) -> type[jsonschema.Validator]:
    validators: dict[str, t.Any] = {
        "pattern": regex_impl.pattern_keyword,
        "patternProperties": regex_impl.patternProperties_keyword,
    }

    # 'additionalProperties' consults 'patternProperties' to decide which
    # properties are "additional". It must use the selected regex engine too,
    # otherwise e.g. a property matched by 'patternProperties' may still be
    # reported as an additional property (or vice versa). Only replace the stock
    # implementation, so that custom validator classes keep their own keywords.
    stock_additional_properties = jsonschema.Draft202012Validator.VALIDATORS.get(
        "additionalProperties"
    )
    if (
        validator_class.VALIDATORS.get("additionalProperties")
        is stock_additional_properties
    ):
        validators["additionalProperties"] = (
            regex_impl.additionalProperties_keyword
        )

    # 'unevaluatedProperties' is absent from older drafts, and draft 2019-09
    # uses different (legacy) evaluated-property semantics from 2020-12
    unevaluated_impl = validator_class.VALIDATORS.get("unevaluatedProperties")
    if unevaluated_impl is not None:
        draft2019_impl = jsonschema.Draft201909Validator.VALIDATORS.get(
            "unevaluatedProperties"
        )
        draft202012_impl = jsonschema.Draft202012Validator.VALIDATORS.get(
            "unevaluatedProperties"
        )
        if unevaluated_impl is draft2019_impl:
            validators["unevaluatedProperties"] = (
                regex_impl.unevaluatedProperties_draft2019_keyword
            )
        elif unevaluated_impl is draft202012_impl:
            validators["unevaluatedProperties"] = (
                regex_impl.unevaluatedProperties_keyword
            )

    return jsonschema.validators.extend(validator_class, validators)


class SchemaLoaderBase:
    def get_validator(
        self,
        path: pathlib.Path | str,
        instance_doc: dict[str, t.Any],
        format_opts: FormatOptions,
        regex_impl: RegexImplementation,
        fill_defaults: bool,
    ) -> jsonschema.protocols.Validator:
        raise NotImplementedError


class SchemaLoader(SchemaLoaderBase):
    validator_class: type[jsonschema.protocols.Validator] | None = None
    disable_cache: bool = True
    validate_schema: t.ClassVar[bool] = True

    def __init__(
        self,
        schemafile: str,
        *,
        base_uri: str | None = None,
        validator_class: type[jsonschema.protocols.Validator] | None = None,
        disable_cache: bool = True,
    ) -> None:
        # record input parameters (these are not to be modified)
        self.schemafile = schemafile
        self.disable_cache = disable_cache
        self.base_uri = base_uri
        self.validator_class = validator_class

        # if the schema location is a URL, which may include a file:// URL, parse it
        self.url_info = None
        if is_url_ish(self.schemafile):
            self.url_info = urllib.parse.urlparse(self.schemafile)

        # setup a parser collection
        self._parsers = ParserSet()

        # setup a schema reader lazily, when needed
        self._reader: (
            LocalSchemaReader | HttpSchemaReader | StdinSchemaReader | None
        ) = None

    @property
    def reader(self) -> LocalSchemaReader | HttpSchemaReader | StdinSchemaReader:
        if self._reader is None:
            self._reader = self._get_schema_reader()
        return self._reader

    def _get_schema_reader(
        self,
    ) -> LocalSchemaReader | HttpSchemaReader | StdinSchemaReader:
        if self.schemafile == "-":
            return StdinSchemaReader()

        if self.url_info is None or self.url_info.scheme in ("file", ""):
            return LocalSchemaReader(self.schemafile)

        if self.url_info.scheme in ("http", "https"):
            return HttpSchemaReader(self.schemafile, self.disable_cache)
        else:
            raise UnsupportedUrlScheme(
                "check-jsonschema only supports http, https, and local files. "
                f"detected parsed URL had an unrecognized scheme: {self.url_info}"
            )

    def get_schema_retrieval_uri(self) -> str | None:
        return self.reader.get_retrieval_uri()

    def get_schema(self) -> dict[str, t.Any]:
        data = self.reader.read_schema()
        if self.base_uri is not None:
            data["$id"] = self.base_uri
        return data

    def get_validator(
        self,
        path: pathlib.Path | str,
        instance_doc: dict[str, t.Any],
        format_opts: FormatOptions,
        regex_impl: RegexImplementation,
        fill_defaults: bool,
    ) -> jsonschema.protocols.Validator:
        return self._get_validator(format_opts, regex_impl, fill_defaults)

    @functools.lru_cache
    def _get_validator(
        self,
        format_opts: FormatOptions,
        regex_impl: RegexImplementation,
        fill_defaults: bool,
    ) -> jsonschema.protocols.Validator:
        retrieval_uri = self.get_schema_retrieval_uri()
        schema = self.get_schema()
        schema_dialect = _dialect_of_schema(schema)

        # format checker (which may be None)
        format_checker = make_format_checker(format_opts, schema_dialect)

        # reference resolution
        # with support for YAML, TOML, and other formats from the parsers
        reference_registry = make_reference_registry(
            self._parsers, retrieval_uri, schema, self.disable_cache
        )

        if self.validator_class is None:
            # get the correct validator class and check the schema under its metaschema
            validator_cls = jsonschema.validators.validator_for(schema)

            if self.validate_schema:
                _check_schema(validator_cls, schema, regex_impl=regex_impl)
        else:
            # for a user-provided validator class, don't check_schema
            # on the grounds that it might *not* be valid but the user wants to use
            # their custom validator anyway
            #
            # in fact, there's no real guarantee that a user-provided
            # validator_class properly conforms to the jsonschema.Validator protocol
            # we *hope* that it does, but we can't be fully sure
            validator_cls = self.validator_class

        # extend the validator class with default-filling behavior if appropriate
        if fill_defaults:
            validator_cls = _extend_with_default(validator_cls)

        # set the regex variant for 'pattern' keywords
        validator_cls = _extend_with_pattern_implementation(validator_cls, regex_impl)

        # now that we know it's safe to try to create the validator instance, do it
        #
        # TODO: remove type ignore
        #       mypy flags this because of an incorrect signature in typeshed
        #       see: https://github.com/python/typeshed/pull/14327
        validator = validator_cls(  # type: ignore[call-arg]
            schema,
            registry=reference_registry,
            format_checker=format_checker,
        )
        return t.cast(jsonschema.protocols.Validator, validator)


def _iter_schema_regexes(
    schema: t.Any,
    path: list[str | int],
    seen: set[int],
) -> t.Iterator[tuple[list[str | int], str]]:
    """Yield (schema path, regex) for every regex-valued schema keyword."""
    if isinstance(schema, bool) or not isinstance(schema, dict):
        return
    if id(schema) in seen:
        return
    seen.add(id(schema))

    pattern = schema.get("pattern")
    if isinstance(pattern, str):
        yield [*path, "pattern"], pattern

    pattern_properties = schema.get("patternProperties")
    if isinstance(pattern_properties, dict):
        for regex, subschema in pattern_properties.items():
            yield [*path, "patternProperties", regex], regex
            yield from _iter_schema_regexes(
                subschema, [*path, "patternProperties", regex], seen
            )

    for keyword in (
        "additionalProperties",
        "unevaluatedProperties",
        "propertyNames",
        "items",
        "additionalItems",
        "contains",
        "unevaluatedItems",
        "not",
        "if",
        "then",
        "else",
    ):
        if keyword not in schema:
            continue
        value = schema[keyword]
        if isinstance(value, list):
            for index, subschema in enumerate(value):
                yield from _iter_schema_regexes(
                    subschema, [*path, keyword, index], seen
                )
        else:
            yield from _iter_schema_regexes(value, [*path, keyword], seen)

    for keyword in ("allOf", "anyOf", "oneOf", "prefixItems"):
        subschemas = schema.get(keyword)
        if isinstance(subschemas, list):
            for index, subschema in enumerate(subschemas):
                yield from _iter_schema_regexes(
                    subschema, [*path, keyword, index], seen
                )

    for keyword in (
        "properties",
        "dependentSchemas",
        "dependencies",
        "$defs",
        "definitions",
    ):
        subschemas = schema.get(keyword)
        if isinstance(subschemas, dict):
            for name, subschema in subschemas.items():
                yield from _iter_schema_regexes(
                    subschema, [*path, keyword, name], seen
                )


def _check_schema_regexes(
    schema: dict[str, t.Any],
    *,
    regex_impl: RegexImplementation,
) -> None:
    for path, regex in _iter_schema_regexes(schema, [], set()):
        try:
            regex_impl.ensure_valid_pattern(regex)
        except UnsupportedRegexError as e:
            error = jsonschema.ValidationError(
                str(e),
                validator="format",
                validator_value="regex",
                instance=regex,
                schema={"format": "regex"},
                path=path,
            )
            raise jsonschema.exceptions.SchemaError.create_from(error)


def _check_schema(
    validator_cls: type[jsonschema.protocols.Validator],
    schema: dict[str, t.Any],
    *,
    regex_impl: RegexImplementation,
) -> None:
    """A variant definition of Validator.check_schema which uses the regex
    implementation and format checker specified."""
    # compile every schema regex with the selected engine before doing anything
    # else, so that unsupported syntax is reported as a schema error rather than
    # surfacing as a crash while validating an instance
    _check_schema_regexes(schema, regex_impl=regex_impl)

    # construct the metaschema validator class (with customized regex impl)
    schema_validator_cls = jsonschema.validators.validator_for(
        validator_cls.META_SCHEMA, default=validator_cls
    )
    schema_validator_cls = _extend_with_pattern_implementation(
        schema_validator_cls, regex_impl
    )

    # construct a specialized format checker (again, customized regex impl)
    metaschema_dialect = _dialect_of_schema(validator_cls.META_SCHEMA)
    format_checker = format_checker_for_regex_impl(regex_impl, metaschema_dialect)

    # now, construct and apply the actual validator
    schema_validator = schema_validator_cls(
        validator_cls.META_SCHEMA,
        registry=Registry(),
        format_checker=format_checker,
    )
    for error in schema_validator.iter_errors(schema):
        raise jsonschema.exceptions.SchemaError.create_from(error)


def _dialect_of_schema(schema: dict[str, t.Any] | bool) -> str | None:
    if not isinstance(schema, dict):
        return None

    schema_dialect = schema.get("$schema")
    if schema_dialect is not None and not isinstance(schema_dialect, str):
        schema_dialect = None
    return schema_dialect


class BuiltinSchemaLoader(SchemaLoader):
    # disable schema validation for builtin schemas
    # they are already checked under the metaschema checker when they are updated/added
    validate_schema: t.ClassVar[bool] = False

    def __init__(self, schema_name: str, *, base_uri: str | None = None) -> None:
        self.schema_name = schema_name
        self.base_uri = base_uri
        self._parsers = ParserSet()

    def get_schema_retrieval_uri(self) -> str | None:
        return None

    def get_schema(self) -> dict[str, t.Any]:
        data = get_builtin_schema(self.schema_name)
        if self.base_uri is not None:
            data["$id"] = self.base_uri
        return data


class MetaSchemaLoader(SchemaLoaderBase):
    def __init__(self, *, base_uri: str | None = None) -> None:
        if base_uri is not None:
            raise NotImplementedError(
                "'--base-uri' was used with '--metaschema'. "
                "This combination is not supported."
            )

    def get_validator(
        self,
        path: pathlib.Path | str,
        instance_doc: dict[str, t.Any],
        format_opts: FormatOptions,
        regex_impl: RegexImplementation,
        fill_defaults: bool,
    ) -> jsonschema.protocols.Validator:
        schema_validator = jsonschema.validators.validator_for(instance_doc)
        meta_validator_class = jsonschema.validators.validator_for(
            schema_validator.META_SCHEMA, default=schema_validator
        )

        # format checker (which may be None)
        meta_schema_dialect = schema_validator.META_SCHEMA.get("$schema")
        format_checker = make_format_checker(format_opts, meta_schema_dialect)

        meta_validator = meta_validator_class(
            schema_validator.META_SCHEMA,
            registry=Registry(),
            format_checker=format_checker,
        )
        return meta_validator

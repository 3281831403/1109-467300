"""Validated partial updates (patches) of already-validated models.

The entry point used by [`BaseModel.model_patch`][pydantic.BaseModel.model_patch]
validates only the values handed over by the caller. Values that were already
validated when the original model was accepted are carried through untouched, so
their validators, conversions and default factories do not run a second time.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any
from weakref import WeakKeyDictionary

from pydantic_core import PydanticUndefined, core_schema

from ..aliases import AliasChoices
from ..errors import PydanticUserError
from ..plugin._schema_validator import create_schema_validator
from . import _config, _utils

if TYPE_CHECKING:
    from pydantic_core import SchemaValidator
    from pydantic_core.core_schema import CoreSchema

    from ..fields import FieldInfo
    from ..main import BaseModel

__all__ = ('model_patch',)


# Patch validators only depend on the model class and the set of patched field
# names, so they can be reused across calls. The weak keys drop the cache with
# the model class, and the stored source schema invalidates entries after a
# `model_rebuild()`.
_patch_validator_cache: WeakKeyDictionary[type, dict[Any, tuple[Any, SchemaValidator]]] = WeakKeyDictionary()
_ROOT_MODEL_KEY = object()


class _PatchMarker:
    """Wraps an existing, already-validated value so its field schema is skipped."""

    __slots__ = ('value',)

    def __init__(self, value: Any) -> None:
        self.value = value


def _unwrap_markers(value: Any) -> Any:
    # Outermost validator: turn markers back into real values before any user
    # defined model-level validator can observe the synthetic input.
    if isinstance(value, dict):
        return {
            key: (item.value if isinstance(item, _PatchMarker) else item)
            for key, item in value.items()
        }
    return value


def _iter_schema_nodes(node: Any):
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from _iter_schema_nodes(value)
    elif isinstance(node, (list, tuple)):
        for item in node:
            yield from _iter_schema_nodes(item)


def _find_node(schema: CoreSchema, node_type: str) -> CoreSchema | None:
    for node in _iter_schema_nodes(schema):
        if isinstance(node, dict) and node.get('type') == node_type:
            return node
    return None


def copy_patch_input(value: Any) -> Any:
    """Copy the mutable containers of a patch payload without touching model instances.

    Model instances are returned as-is so that pydantic-core's
    `revalidate_instances='never'` short-circuit keeps their already-validated
    state. Plain containers are rebuilt so validators cannot mutate the caller's
    payload or the source model's containers.
    """
    from ..main import BaseModel

    if isinstance(value, BaseModel):
        return value
    if isinstance(value, (list, tuple, set, frozenset)):
        return type(value)(copy_patch_input(item) for item in value)
    if isinstance(value, dict):
        return {key: copy_patch_input(item) for key, item in value.items()}
    return value


def _field_aliases(field: FieldInfo) -> tuple[str, ...]:
    aliases: list[str] = []
    if field.alias is not None:
        aliases.append(field.alias)
    validation_alias = field.validation_alias
    if isinstance(validation_alias, AliasChoices):
        aliases.extend(choice for choice in validation_alias.choices if isinstance(choice, str))
    elif isinstance(validation_alias, str):
        aliases.append(validation_alias)
    return tuple(aliases)


def _resolve_field_name(fields: Mapping[str, FieldInfo], key: str) -> str | None:
    if key in fields:
        return key
    for name, field in fields.items():
        if key in _field_aliases(field):
            return name
    return None


def _check_alias_flags(by_alias: bool | None, by_name: bool | None) -> None:
    if by_alias is False and by_name is not True:
        raise PydanticUserError(
            'At least one of `by_alias` or `by_name` must be set to True.',
            code='validate-by-alias-and-name-false',
        )


def _build_patch_validator(
    cls: type[BaseModel], patched_field_names: frozenset[str]
) -> SchemaValidator:
    class_cache = _patch_validator_cache.setdefault(cls, {})
    cached = class_cache.get(patched_field_names)
    if cached is not None and cached[0] is cls.__pydantic_core_schema__:
        return cached[1]

    schema: CoreSchema = _utils.smart_deepcopy(cls.__pydantic_core_schema__)

    for node in _iter_schema_nodes(schema):
        if not (isinstance(node, dict) and node.get('type') == 'model'):
            continue
        # Accepted model instances pass through even when a class is configured
        # with `revalidate_instances='always'`.
        node['revalidate_instances'] = 'never'
        if node.get('cls') is not cls:
            continue
        model_fields_node = _find_node(node['schema'], 'model-fields')
        if model_fields_node is None:
            continue
        for name, field_node in model_fields_node['fields'].items():
            if name not in patched_field_names:
                # Trust the existing value: no field validator, conversion or
                # default factory runs for fields the caller did not touch.
                original_schema = field_node['schema']
                field_node['schema'] = core_schema.any_schema(
                    # Keep custom serializers/metadata attached to the field so
                    # that dumping an untouched value behaves exactly as before.
                    serialization=original_schema.get('serialization'),
                    metadata=original_schema.get('metadata'),
                )

    schema = core_schema.no_info_before_validator_function(_unwrap_markers, schema)
    validator = _new_schema_validator(cls, schema)
    class_cache[patched_field_names] = (cls.__pydantic_core_schema__, validator)
    return validator


def _build_root_patch_validator(cls: type[BaseModel]) -> SchemaValidator:
    class_cache = _patch_validator_cache.setdefault(cls, {})
    cached = class_cache.get(_ROOT_MODEL_KEY)
    if cached is not None and cached[0] is cls.__pydantic_core_schema__:
        return cached[1]

    schema: CoreSchema = _utils.smart_deepcopy(cls.__pydantic_core_schema__)
    for node in _iter_schema_nodes(schema):
        if isinstance(node, dict) and node.get('type') == 'model':
            node['revalidate_instances'] = 'never'

    validator = _new_schema_validator(cls, schema)
    class_cache[_ROOT_MODEL_KEY] = (cls.__pydantic_core_schema__, validator)
    return validator


def _new_schema_validator(cls: type[BaseModel], schema: CoreSchema) -> SchemaValidator:
    config_wrapper = _config.ConfigWrapper(cls.model_config, check=False)
    return create_schema_validator(
        schema,
        cls,
        cls.__module__,
        cls.__qualname__,
        'BaseModel',
        config_wrapper.core_config(cls.__name__),
        config_wrapper.plugin_settings,
        # The schema was deliberately rewritten, so pydantic-core must not
        # substitute validators cached for the original (unpatched) schema.
        _use_prebuilt=False,
    )


def _resolve_patch_inputs(
    fields: Mapping[str, FieldInfo],
    update: Mapping[str, Any],
    *,
    accept_field_name: bool,
    accept_alias: bool,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Split raw patch values into resolved field values and unknown keys."""
    resolved: dict[str, Any] = {}
    unknown: dict[str, Any] = {}
    for key, value in update.items():
        field_name = _resolve_field_name(fields, key)
        if field_name is not None:
            if (key == field_name and not accept_field_name) or (
                key in _field_aliases(fields[field_name]) and not accept_alias
            ):
                field_name = None
        if field_name is None:
            # Let the model's `extra` setting ignore, allow or reject the key.
            unknown[key] = copy_patch_input(value)
        else:
            resolved[field_name] = copy_patch_input(value)
    return resolved, unknown


def _build_synthetic_input(
    instance: BaseModel,
    resolved: Mapping[str, Any],
    unknown: Mapping[str, Any],
) -> dict[str, Any]:
    """Build the single merged dict the cross-field validators will observe."""
    patched_field_names = frozenset(resolved)
    synthetic_input: dict[str, Any] = dict(resolved)

    # Feed accepted values back as marked, trusted inputs. Their field schemas
    # are bypassed, so no validator/conversion/default factory runs again.
    for name in instance.__pydantic_fields__:
        if name not in patched_field_names:
            current_value = instance.__dict__.get(name, PydanticUndefined)
            synthetic_input[name] = _PatchMarker(copy_patch_input(current_value))

    synthetic_input.update(unknown)

    # Preserve previously accepted extras (only relevant for `extra='allow'`).
    if instance.__pydantic_extra__:
        for key, value in instance.__pydantic_extra__.items():
            synthetic_input.setdefault(key, copy_patch_input(value))

    return synthetic_input


def model_patch(
    instance: BaseModel,
    update: Mapping[str, Any],
    *,
    context: Any = None,
    by_alias: bool | None = None,
    by_name: bool | None = None,
) -> BaseModel:
    """Validate a partial update against a copy of an already-validated model."""
    __tracebackhide__ = True

    _check_alias_flags(by_alias, by_name)
    if not isinstance(update, Mapping):
        raise TypeError('The `update` argument of `model_patch()` must be a mapping.')

    cls = type(instance)
    if cls.__pydantic_root_model__:
        return _patch_root_model(instance, update, context=context, by_alias=by_alias, by_name=by_name)

    # `None` leaves both lookup styles enabled, mirroring the core defaults used
    # by `__init__`; an explicit `False` disables the corresponding style.
    resolved, unknown = _resolve_patch_inputs(
        cls.__pydantic_fields__,
        update,
        accept_field_name=by_name is not False,
        accept_alias=by_alias is not False,
    )
    if not resolved:
        raise PydanticUserError(
            '`model_patch()` requires at least one field to update, but none of the provided keys '
            'match a field name or validation alias enabled for this model.',
            code='model-patch-no-fields',
        )

    patched_field_names = frozenset(resolved)
    synthetic_input = _build_synthetic_input(instance, resolved, unknown)

    # Canonicalized field names are validated with both lookup modes enabled, so
    # restricting `by_alias`/`by_name` on the call cannot break the markers.
    validator = _build_patch_validator(cls, patched_field_names)
    result = validator.validate_python(
        synthetic_input, context=context, by_alias=True, by_name=True
    )

    result.__pydantic_fields_set__ = set(instance.__pydantic_fields_set__) | patched_field_names

    # A field absent from the source instance (e.g. built via `model_construct`)
    # must not materialize just because a sentinel flowed through validation.
    for name in cls.__pydantic_fields__:
        if name not in instance.__dict__ and name in result.__dict__:
            del result.__dict__[name]

    return result


def _patch_root_model(
    instance: BaseModel,
    update: Mapping[str, Any],
    *,
    context: Any,
    by_alias: bool | None,
    by_name: bool | None,
) -> BaseModel:
    cls = type(instance)
    root_field = cls.__pydantic_fields__['root']
    root_aliases = _field_aliases(root_field)

    matched_key: str | None = None
    for key in update:
        if key == 'root' or key in root_aliases:
            matched_key = key
        else:
            raise PydanticUserError(
                f'Root models only expose the `root` field; {key!r} does not match it.',
                code='model-patch-no-fields',
            )

    if matched_key is None:
        raise PydanticUserError(
            '`model_patch()` requires a new `root` value for root models.',
            code='model-patch-no-fields',
        )

    payload = copy_patch_input(update[matched_key])

    validator = _build_root_patch_validator(cls)
    validated = validator.validate_python(payload, context=context, by_alias=by_alias, by_name=by_name)
    return cls.model_construct(
        root=validated.root,
        _fields_set=set(instance.__pydantic_fields_set__) | {'root'},
    )

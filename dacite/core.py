import re
from dataclasses import is_dataclass
from itertools import zip_longest
from typing import TypeVar, Type, Optional, Mapping, Any, Collection, MutableMapping

from dacite.cache import cache
from dacite.config import Config
from dacite.data import Data
from dacite.dataclasses import (
    get_default_value_for_field,
    DefaultValueNotFoundError,
    is_frozen,
)
from dacite.exceptions import (
    ForwardReferenceError,
    WrongTypeError,
    DaciteError,
    UnionMatchError,
    MissingValueError,
    DaciteFieldError,
    UnexpectedDataError,
    StrictUnionMatchError,
    PluginBindingError,
)
from dacite.plugins import active_version, binding_namespace, deactivate
from dacite.types import (
    is_instance,
    is_generic_collection,
    is_union,
    extract_generic,
    is_optional,
    extract_origin_collection,
    is_init_var,
    extract_init_var,
    is_subclass,
)

from dacite.generics import get_concrete_type_hints, get_fields, orig

T = TypeVar("T")


def from_dict(data_class: Type[T], data: Data, config: Optional[Config] = None) -> T:
    """Create a data class instance from a dictionary.

    :param data_class: a data class type
    :param data: a dictionary of a input data
    :param config: a configuration of the creation process
    :return: an instance of a data class
    """
    config = config or Config()
    plugin = config.plugin
    if plugin is None:
        return _convert(data_class=data_class, data=data, config=config)
    token = plugin.activate()
    try:
        return _convert(data_class=data_class, data=data, config=config)
    finally:
        deactivate(token)


def _convert(data_class: Type[T], data: Data, config: Config) -> T:
    init_values: MutableMapping[str, Any] = {}
    post_init_values: MutableMapping[str, Any] = {}

    try:
        if config.plugin is not None:
            version = active_version(config.plugin)
            namespace = binding_namespace(config.plugin, version, getattr(orig(data_class), "__module__", None))
            data_class_hints = cache(get_concrete_type_hints)(data_class, localns=namespace)
        else:
            data_class_hints = cache(get_concrete_type_hints)(
                data_class, localns=config.hashable_forward_references
            )
    except NameError as error:
        raise ForwardReferenceError(str(error)) from None
    except PluginBindingError as error:
        if error.field_path is None:
            field_name = _field_referencing_name(orig(data_class), error.name)
            if field_name is not None:
                error.update_path(field_name)
        raise
    data_class_fields = cache(get_fields)(data_class)

    if config.strict:
        extra_fields = set(data.keys()) - {f.name for f in data_class_fields}
        if extra_fields:
            raise UnexpectedDataError(keys=extra_fields)

    for field in data_class_fields:
        field_type = data_class_hints[field.name]
        key = config.convert_key(field.name)

        if key in data:
            try:
                value = _build_value(type_=field_type, data=data[key], config=config)
            except DaciteFieldError as error:
                error.update_path(field.name)
                raise
            if config.check_types and not is_instance(value, field_type):
                raise WrongTypeError(field_path=field.name, field_type=field_type, value=value)
        else:
            try:
                value = get_default_value_for_field(field, field_type)
            except DefaultValueNotFoundError:
                if not field.init:
                    continue
                raise MissingValueError(field.name) from None
        if field.init:
            init_values[field.name] = value
        elif not is_frozen(data_class):
            post_init_values[field.name] = value

    instance = data_class(**init_values)

    for key, value in post_init_values.items():
        setattr(instance, key, value)

    return instance


def _field_referencing_name(data_class: Type, name: str) -> Optional[str]:
    annotations = getattr(data_class, "__annotations__", {})
    pattern = re.compile(rf"\b{re.escape(name)}\b")
    for field in cache(get_fields)(data_class):
        if pattern.search(str(annotations.get(field.name, ""))):
            return field.name
    return None


def _build_value(type_: Type, data: Any, config: Config) -> Any:
    if is_init_var(type_):
        type_ = extract_init_var(type_)
    if type_ in config.type_hooks:
        data = config.type_hooks[type_](data)
    if is_optional(type_) and data is None:
        return data
    if is_union(type_):
        data = _build_value_for_union(union=type_, data=data, config=config)
    elif is_generic_collection(type_):
        data = _build_value_for_collection(collection=type_, data=data, config=config)
    elif cache(is_dataclass)(orig(type_)) and isinstance(data, Mapping):
        data = _convert(data_class=type_, data=data, config=config)
    for cast_type in config.cast:
        if is_subclass(type_, cast_type):
            if is_generic_collection(type_):
                data = extract_origin_collection(type_)(data)
            else:
                data = type_(data)
            break
    return data


def _build_value_for_union(union: Type, data: Any, config: Config) -> Any:
    types = extract_generic(union)
    if is_optional(union) and len(types) == 2:
        return _build_value(type_=types[0], data=data, config=config)
    union_matches = {}
    for inner_type in types:
        try:
            # noinspection PyBroadException
            try:
                value = _build_value(type_=inner_type, data=data, config=config)
            except PluginBindingError:
                raise
            except Exception:  # pylint: disable=broad-except
                continue
            if is_instance(value, inner_type):
                if config.strict_unions_match:
                    union_matches[inner_type] = value
                else:
                    return value
        except PluginBindingError:
            raise
        except DaciteError:
            pass
    if config.strict_unions_match and union_matches:
        if len(union_matches) > 1:
            raise StrictUnionMatchError(union_matches)
        return union_matches.popitem()[1]
    if not config.check_types:
        return data
    raise UnionMatchError(field_type=union, value=data)


def _build_collection_item(index: Any, item_type: Type, item: Any, config: Config) -> Any:
    try:
        return _build_value(type_=item_type, data=item, config=config)
    except DaciteFieldError as error:
        error.update_path(index)
        raise


def _build_value_for_collection(collection: Type, data: Any, config: Config) -> Any:
    data_type = data.__class__
    if isinstance(data, Mapping) and is_subclass(collection, Mapping):
        item_type = extract_generic(collection, defaults=(Any, Any))[1]
        return data_type((key, _build_collection_item(key, item_type, value, config)) for key, value in data.items())
    elif is_subclass(collection, tuple):
        if not data:
            return data_type()
        types = extract_generic(collection)
        if len(types) == 2 and types[1] == Ellipsis:
            return data_type(_build_collection_item(index, types[0], item, config) for index, item in enumerate(data))
        return data_type(
            _build_collection_item(index, type_, item, config)
            for index, (item, type_) in enumerate(zip_longest(data, types))
        )
    elif isinstance(data, Collection) and is_subclass(collection, Collection):
        item_type = extract_generic(collection, defaults=(Any,))[0]
        return data_type(
            _build_collection_item(index, item_type, item, config) for index, item in enumerate(data)
        )
    return data

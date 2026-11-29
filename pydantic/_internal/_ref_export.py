"""Serialization support for exporting shared model references."""

from __future__ import annotations

import dataclasses
import json
import threading
from collections.abc import Callable
from copy import deepcopy
from typing import Any

from pydantic_core import PydanticSerializationError, SchemaSerializer, core_schema

REF_KEY = '$ref'
_BODY_MARKER = '__pydantic_reference_id__'
_REF_MARKER = '__pydantic_reference__'

__all__ = ('REF_KEY', 'ReferenceSerializer', 'serialize_reference_field')

_export_state = threading.local()

_PYTHON_ARGS = frozenset(
    {
        'mode',
        'include',
        'exclude',
        'context',
        'by_alias',
        'exclude_unset',
        'exclude_defaults',
        'exclude_none',
        'exclude_computed_fields',
        'round_trip',
        'warnings',
        'fallback',
        'serialize_as_any',
        'polymorphic_serialization',
    }
)


def _graph_active() -> bool:
    return getattr(_export_state, 'active', False)


def serialize_reference_field(value: Any, handler: Callable[[Any], Any], info: Any) -> Any:
    """Serialize a field annotated with ``Reference[...]``."""
    if _graph_active():
        return {_REF_MARKER: id(value)}
    return handler(value)


def _is_trackable(value: Any) -> bool:
    if isinstance(value, type):
        return False
    return dataclasses.is_dataclass(value) or hasattr(value, '__pydantic_fields__')


def _wrap_model_schemas(schema: Any, callback: Callable[[Any, Any, Any], Any]) -> Any:
    if isinstance(schema, list):
        return [_wrap_model_schemas(item, callback) for item in schema]
    if not isinstance(schema, dict):
        return schema
    wrapped = {key: _wrap_model_schemas(value, callback) for key, value in schema.items()}
    if wrapped.get('type') in ('model', 'dataclass'):
        ref = wrapped.pop('ref', None)
        outer: dict[str, Any] = {
            'type': 'function-wrap',
            'serialization': {
                'type': 'function-wrap',
                'function': callback,
                'info_arg': True,
                'schema': wrapped,
            },
        }
        if ref is not None:
            outer['ref'] = ref
        return outer
    return wrapped


def _collect_bodies(value: Any, bodies: dict[int, int]) -> None:
    if isinstance(value, dict):
        marker = value.get(_BODY_MARKER)
        if marker is not None and marker not in bodies:
            bodies[marker] = len(bodies)
        for key, item in value.items():
            if key != _BODY_MARKER:
                _collect_bodies(item, bodies)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _collect_bodies(item, bodies)


def _replace_markers(value: Any, bodies: dict[int, int], emitted: set[int]) -> Any:
    if isinstance(value, dict):
        if _REF_MARKER in value:
            identity = value[_REF_MARKER]
            try:
                return {REF_KEY: bodies[identity]}
            except KeyError:
                raise PydanticSerializationError(
                    'Cannot export a reference: the referenced object has no serialized body.'
                ) from None
        if _BODY_MARKER in value:
            identity = value[_BODY_MARKER]
            if identity in emitted:
                return {REF_KEY: bodies[identity]}
            emitted.add(identity)
        return {
            key: _replace_markers(item, bodies, emitted)
            for key, item in value.items()
            if key != _BODY_MARKER
        }
    if isinstance(value, list):
        return [_replace_markers(item, bodies, emitted) for item in value]
    if isinstance(value, tuple):
        return tuple(_replace_markers(item, bodies, emitted) for item in value)
    return value


class ReferenceSerializer:
    """Serialize a value, exporting each shared model body only once."""

    def __init__(self, schema: core_schema.CoreSchema) -> None:
        self._active: set[int] = set()
        self._serializer = SchemaSerializer(
            _wrap_model_schemas(deepcopy(schema), self._serialize_model), _use_prebuilt=False
        )

    def _serialize_model(self, value: Any, handler: Callable[[Any], Any], info: Any) -> Any:
        if not _is_trackable(value):
            return handler(value)
        identity = id(value)
        if identity in self._active:
            return {_REF_MARKER: identity}
        self._active.add(identity)
        try:
            body = handler(value)
        finally:
            self._active.discard(identity)
        if isinstance(body, dict):
            return {**body, _BODY_MARKER: identity}
        return body

    def _finalize(self, value: Any) -> Any:
        bodies: dict[int, int] = {}
        _collect_bodies(value, bodies)
        return _replace_markers(value, bodies, set())

    def to_python(self, value: Any, **kwargs: Any) -> Any:
        previous = getattr(_export_state, 'active', False)
        _export_state.active = True
        try:
            result = self._serializer.to_python(value, **{k: v for k, v in kwargs.items() if k in _PYTHON_ARGS})
        finally:
            _export_state.active = previous
        return self._finalize(result)

    def to_json(self, value: Any, **kwargs: Any) -> bytes:
        indent = kwargs.get('indent')
        ensure_ascii = kwargs.get('ensure_ascii', False)
        python_kwargs = {k: v for k, v in kwargs.items() if k in _PYTHON_ARGS}
        python_kwargs['mode'] = 'json'
        result = self.to_python(value, **python_kwargs)
        separators = (',', ':') if indent is None else None
        return json.dumps(result, ensure_ascii=ensure_ascii, indent=indent, separators=separators).encode()

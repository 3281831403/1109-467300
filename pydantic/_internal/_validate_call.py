from __future__ import annotations as _annotations

import collections.abc as _cabc
import functools
import inspect
from collections.abc import Awaitable, Callable
from functools import partial
from typing import Any, get_origin

import pydantic_core

from ..config import ConfigDict
from ..plugin._schema_validator import create_schema_validator
from . import _roundtrip
from ._config import ConfigWrapper
from ._generate_schema import GenerateSchema, ValidateCallSupportedTypes
from ._namespace_utils import MappingNamespace, NsResolver, ns_for_function
from ._typing_extra import get_function_type_hints, signature_no_eval


def extract_function_name(func: ValidateCallSupportedTypes) -> str:
    """Extract the name of a `ValidateCallSupportedTypes` object."""
    return f'partial({func.func.__name__})' if isinstance(func, functools.partial) else func.__name__


def extract_function_qualname(func: ValidateCallSupportedTypes) -> str:
    """Extract the qualname of a `ValidateCallSupportedTypes` object."""
    return f'partial({func.func.__qualname__})' if isinstance(func, functools.partial) else func.__qualname__


def update_wrapper_attributes(wrapped: ValidateCallSupportedTypes, wrapper: Callable[..., Any]):
    """Update the `wrapper` function with the attributes of the `wrapped` function. Return the updated function."""
    if inspect.iscoroutinefunction(wrapped):

        @functools.wraps(wrapped)
        async def wrapper_function(*args, **kwargs):  # type: ignore
            return await wrapper(*args, **kwargs)
    else:

        @functools.wraps(wrapped)
        def wrapper_function(*args, **kwargs):
            return wrapper(*args, **kwargs)

    # We need to manually update this because `partial` object has no `__name__` and `__qualname__`.
    wrapper_function.__name__ = extract_function_name(wrapped)
    wrapper_function.__qualname__ = extract_function_qualname(wrapped)
    wrapper_function.raw_function = wrapped  # type: ignore

    return wrapper_function


class ValidateCallWrapper:
    """This is a wrapper around a function that validates the arguments passed to it, and optionally the return value."""

    __slots__ = (
        'function',
        'validate_return',
        'roundtrip',
        'schema_type',
        'module',
        'qualname',
        'ns_resolver',
        'config_wrapper',
        '__pydantic_complete__',
        '__pydantic_validator__',
        '__return_pydantic_validator__',
        '__roundtrip_validators__',
    )

    def __init__(
        self,
        function: ValidateCallSupportedTypes,
        config: ConfigDict | None,
        validate_return: bool,
        parent_namespace: MappingNamespace | None,
        roundtrip: bool = False,
    ) -> None:
        self.function = function
        self.validate_return = validate_return
        self.roundtrip = roundtrip
        if isinstance(function, partial):
            self.schema_type = function.func
            self.module = function.func.__module__
        else:
            self.schema_type = function
            self.module = function.__module__
        self.qualname = extract_function_qualname(function)

        self.ns_resolver = NsResolver(
            namespaces_tuple=ns_for_function(self.schema_type, parent_namespace=parent_namespace)
        )
        self.config_wrapper = ConfigWrapper(config)
        self.__roundtrip_validators__: tuple[Any, ...] | None = None
        if not self.config_wrapper.defer_build:
            self._create_validators()
        else:
            self.__pydantic_complete__ = False

    def _create_validators(self) -> None:
        gen_schema = GenerateSchema(self.config_wrapper, self.ns_resolver)
        schema = gen_schema.clean_schema(gen_schema.generate_schema(self.function))
        core_config = self.config_wrapper.core_config(title=self.qualname)

        self.__pydantic_validator__ = create_schema_validator(
            schema,
            self.schema_type,
            self.module,
            self.qualname,
            'validate_call',
            core_config,
            self.config_wrapper.plugin_settings,
        )
        if self.validate_return and not self.roundtrip:
            signature = signature_no_eval(self.function)
            return_type = signature.return_annotation if signature.return_annotation is not signature.empty else Any
            gen_schema = GenerateSchema(self.config_wrapper, self.ns_resolver)
            schema = gen_schema.clean_schema(gen_schema.generate_schema(return_type))
            validator = create_schema_validator(
                schema,
                self.schema_type,
                self.module,
                self.qualname,
                'validate_call',
                core_config,
                self.config_wrapper.plugin_settings,
            )
            if inspect.iscoroutinefunction(self.function):

                async def return_val_wrapper(aw: Awaitable[Any]) -> None:
                    return validator.validate_python(await aw)

                self.__return_pydantic_validator__ = return_val_wrapper
            else:
                self.__return_pydantic_validator__ = validator.validate_python
        else:
            self.__return_pydantic_validator__ = None

        if self.roundtrip:
            self.__roundtrip_validators__ = self._create_roundtrip_validators(core_config)
        else:
            self.__roundtrip_validators__ = None

        self.__pydantic_complete__ = True

    def _create_roundtrip_validators(self, core_config: Any) -> tuple[str, Any, Any, Any]:
        """Build the yield/send/return validators of a round-trip generator annotation.

        Missing or unparameterized generator arguments fall back to `Any`, which leaves
        the corresponding values untouched. Synchronous return values are only validated
        when the third `Generator` parameter is something other than `Any`.
        """
        from ..errors import PydanticUserError

        is_async = inspect.isasyncgenfunction(self.function)
        if not is_async and not inspect.isgeneratorfunction(self.function):
            raise PydanticUserError(
                f'`roundtrip=True` requires {extract_function_qualname(self.function)} to be a generator function',
                code='validate-call-type',
            )

        globalns, localns = self.ns_resolver.types_namespace
        type_hints = get_function_type_hints(self.function, globalns=globalns, localns=localns, include_keys={'return'})
        annotation = type_hints.get('return', Any)
        origin = get_origin(annotation)
        if origin is None and isinstance(annotation, type):
            origin = annotation
        args = annotation.__args__ if origin is not None and hasattr(annotation, '__args__') else ()

        expected_origin = _cabc.AsyncGenerator if is_async else _cabc.Generator
        if origin is not None and issubclass(origin, expected_origin):
            if is_async:
                yield_type, send_type = (args + (Any, Any))[:2]
                return_annotation = Any
            else:
                yield_type, send_type, return_annotation = (args + (Any, Any, Any))[:3]
        else:
            yield_type, send_type, return_annotation = Any, Any, Any

        def build_validator(type_annotation: Any) -> Any:
            gen_schema = GenerateSchema(self.config_wrapper, self.ns_resolver)
            schema = gen_schema.clean_schema(gen_schema.generate_schema(type_annotation))
            validator = create_schema_validator(
                schema,
                self.schema_type,
                self.module,
                self.qualname,
                'validate_call',
                core_config,
                self.config_wrapper.plugin_settings,
            )
            return validator.validate_python

        yield_validator = build_validator(yield_type)
        send_validator = build_validator(send_type)
        return_validator = build_validator(return_annotation) if return_annotation is not Any else None
        return 'async' if is_async else 'sync', yield_validator, send_validator, return_validator

    def __call__(self, /, *args: Any, **kwargs: Any) -> Any:
        if not self.__pydantic_complete__:
            self._create_validators()

        res = self.__pydantic_validator__.validate_python(pydantic_core.ArgsKwargs(args, kwargs))
        roundtrip_validators = self.__roundtrip_validators__
        if roundtrip_validators is not None:
            kind, yield_validator, send_validator, return_validator = roundtrip_validators
            if kind == 'async':
                return _roundtrip._AsyncRoundtripGenerator(
                    res,
                    yield_validator=yield_validator,
                    send_validator=send_validator,
                    title=self.qualname,
                )
            return _roundtrip._SyncRoundtripGenerator(
                res,
                yield_validator=yield_validator,
                send_validator=send_validator,
                return_validator=return_validator,
                title=self.qualname,
            )
        if self.__return_pydantic_validator__:
            return self.__return_pydantic_validator__(res)
        else:
            return res

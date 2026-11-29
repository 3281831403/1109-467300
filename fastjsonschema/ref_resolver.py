# pylint: disable=import-outside-toplevel

"""
JSON Schema URI resolution scopes and dereferencing

https://tools.ietf.org/id/draft-zyp-json-schema-04.html#rfc.section.7

Code adapted from https://github.com/Julian/jsonschema
"""

import contextlib
import json
import re
import sys
from collections.abc import Callable, Iterator, Mapping
from typing import Any
from urllib import parse as urlparse
from urllib.parse import unquote

from .exceptions import JsonSchemaDefinitionException
from .policy import (
    DefaultReferencePolicy,
    FetchTrace,
    ReferenceDeniedException,
    ReferenceFetchPolicy,
    ResourceIdentityConflictException,
    ResourceSource,
)

MAX_SCHEMA_WALK_DEPTH = min(500, sys.getrecursionlimit() // 2)


def get_id(schema: dict[str, Any]) -> str:
    """
    Originally ID was `id` and since v7 it's `$id`.
    """
    return schema.get('$id', schema.get('id', ''))


def resolve_path(schema: Any, fragment: str) -> Any:
    """
    Return definition from path.

    Path is unescaped according https://tools.ietf.org/html/rfc6901
    """
    fragment = fragment.lstrip('/')
    parts = unquote(fragment).split('/') if fragment else []
    for part in parts:
        part = part.replace('~1', '/').replace('~0', '~')
        if isinstance(schema, list):
            schema = schema[int(part)]
        elif part in schema:
            schema = schema[part]
        else:
            raise JsonSchemaDefinitionException('Unresolvable ref: {}'.format(part))
    return schema


def normalize(uri: str) -> str:
    return urlparse.urlsplit(uri).geturl()


def resolve_remote(uri: str, handlers: Mapping[str, Callable[[str], Any]]) -> Any:
    """
    Resolve a remote ``uri``.

    .. note::

        urllib library is used to fetch requests from the remote ``uri``
        if handlers does notdefine otherwise.
    """
    scheme = urlparse.urlsplit(uri).scheme
    if scheme in handlers:
        result = handlers[scheme](uri)
    else:
        from urllib.request import urlopen

        with urlopen(uri) as response:
            encoding = response.info().get_content_charset() or 'utf-8'
            try:
                result = json.loads(response.read().decode(encoding),)
            except ValueError as exc:
                raise JsonSchemaDefinitionException('{} failed to decode'.format(uri)) from exc
    return result


class RefResolver:
    """
    Resolve JSON References.

    When a :class:`~fastjsonschema.policy.ReferenceFetchPolicy` is provided,
    every remote fetch goes through it: requests, redirect targets, declared
    resource identities and response sizes are checked, and every accepted
    resource together with its entry points and redirect history is recorded in
    :meth:`sources`. Without a policy, the permissive
    :class:`~fastjsonschema.policy.DefaultReferencePolicy` is used, preserving
    the historical ``handlers`` behavior.
    """

    # pylint: disable=dangerous-default-value,too-many-arguments
    def __init__(
        self,
        base_uri: str,
        schema: dict[str, Any] | bool,
        store: dict[str, Any] = {},
        cache: bool = True,
        handlers: Mapping[str, Callable[[str], Any]] = {},
        policy: ReferenceFetchPolicy | None = None,
    ) -> None:
        """
        `base_uri` is URI of the referring document from the `schema`.
        `store` is an dictionary that will be used to cache the fetched schemas
        (if `cache=True`).

        Please notice that you can have caching problems when compiling schemas
        with colliding `$ref`. To force overwriting use `cache=False` or
        explicitly pass the `store` argument (with a brand new dictionary)
        """
        self.base_uri = base_uri
        self.resolution_scope = base_uri
        self.schema = schema
        self.store = store
        self.cache = cache
        self.handlers = handlers
        self.policy = policy or DefaultReferencePolicy(handlers=handlers)
        # Declared identity (or final response URI) -> accepted resource.
        self.resources: dict[str, ResourceSource] = {}
        # Every accepted entry point (request, final, identity URI) -> identity.
        self.address_index: dict[str, str] = {}
        self._resource_stack: list[str] = []
        self._walked_uris: set[str] = set()
        self.walk(schema)
        self._walked_uris.add(normalize(base_uri) if base_uri else '')

    @classmethod
    def from_schema(
        cls,
        schema: dict[str, Any] | bool,
        handlers: Mapping[str, Callable[[str], Any]] = {},
        policy: ReferenceFetchPolicy | None = None,
        **kwargs: Any,
    ) -> 'RefResolver':
        """
        Construct a resolver from a JSON schema object.
        """
        return cls(
            get_id(schema) if isinstance(schema, dict) else '',
            schema,
            handlers=handlers,
            policy=policy,
            **kwargs
        )

    def sources(self) -> tuple[ResourceSource, ...]:
        """
        Return every contract resource accepted during compilation, with their
        entry points, redirect histories and declared subresources.
        """
        return tuple(self.resources.values())

    @contextlib.contextmanager
    def in_scope(self, scope: str) -> Iterator[None]:
        """
        Context manager to handle current scope.
        """
        old_scope = self.resolution_scope
        self.resolution_scope = urlparse.urljoin(old_scope, scope)
        try:
            yield
        finally:
            self.resolution_scope = old_scope

    @contextlib.contextmanager
    def resolving(self, ref: str) -> Iterator[Any]:
        """
        Context manager which resolves a JSON ``ref`` and enters the
        resolution scope of this ref.
        """
        new_uri = urlparse.urljoin(self.resolution_scope, ref)
        uri, fragment = urlparse.urldefrag(new_uri)

        if not uri:
            document_uri = self.base_uri
            schema = self.schema
        else:
            normalized = normalize(uri)
            if normalized in self.address_index:
                document_uri = self.address_index[normalized]
                schema = self.resources[document_uri].document
            elif normalized in self.store:
                schema = self.store[normalized]
                document_uri = normalized
            elif normalized == normalize(self.base_uri):
                schema = self.schema
                document_uri = self.base_uri
            else:
                source = self._fetch_remote(uri)
                schema = source.document
                document_uri = source.identity

        old_base_uri, old_schema = self.base_uri, self.schema
        self.base_uri, self.schema = document_uri, schema
        self._resource_stack.append(document_uri)
        try:
            with self.in_scope(document_uri):
                self._ensure_walked(document_uri, schema)
                if fragment and not fragment.startswith('/'):
                    plain_name = normalize(urlparse.urljoin(document_uri, '#' + fragment))
                    if plain_name in self.store:
                        yield self.store[plain_name]
                        return
                    raise JsonSchemaDefinitionException('Unresolvable ref: {}'.format(fragment))
                yield resolve_path(schema, fragment)
        finally:
            self._resource_stack.pop()
            self.base_uri, self.schema = old_base_uri, old_schema

    def _fetch_remote(self, uri: str) -> ResourceSource:
        normalized_request = normalize(uri)
        if normalized_request in self.address_index:
            return self.resources[self.address_index[normalized_request]]

        result = self.policy.fetch(uri)
        document = result.document
        final_uri = normalize(result.final_uri)

        declared = get_id(document) if isinstance(document, dict) else ''
        if declared:
            # A relative $id is resolved against the final response address,
            # not the initially requested one.
            identity = normalize(urlparse.urljoin(result.final_uri, declared))
            if not self.policy.allow_identity(identity):
                raise ReferenceDeniedException(identity, reason='identity')
        else:
            identity = final_uri

        if identity in self.resources:
            existing = self.resources[identity]
            if existing.document == document:
                self._accept_refetch(existing, normalized_request, final_uri, result.redirect_chain)
                return existing
            raise ResourceIdentityConflictException(
                identity=identity,
                requested_uri=normalized_request,
                final_uri=final_uri,
                existing=existing,
                redirect_chain=result.redirect_chain,
            )

        source = ResourceSource(identity=identity, document=document)
        self._register_entry(source, normalized_request)
        self._register_entry(source, final_uri)
        if declared:
            self._register_entry(source, identity)
        source.fetches.append(FetchTrace(
            requested_uri=normalized_request,
            final_uri=final_uri,
            redirect_chain=result.redirect_chain,
        ))
        self.resources[identity] = source
        if self._resource_stack:
            parent = self.resources.get(self._resource_stack[-1])
            if parent is not None and identity not in parent.subresources:
                parent.subresources.append(identity)

        # Walk starting at the final address so relative $id declarations are
        # based on it; nested relative refs then resolve against the declared
        # identity because the root $id enters that scope while walking.
        old_scope = self.resolution_scope
        self.resolution_scope = result.final_uri
        try:
            self.walk(document, rewrite_refs=False)
        finally:
            self.resolution_scope = old_scope
        self._walked_uris.update((identity, final_uri, normalized_request))
        return source

    def _accept_refetch(
        self,
        source: ResourceSource,
        requested_uri: str,
        final_uri: str,
        redirect_chain: tuple[str, ...],
    ) -> None:
        self._register_entry(source, requested_uri)
        self._register_entry(source, final_uri)
        source.fetches.append(FetchTrace(
            requested_uri=requested_uri,
            final_uri=final_uri,
            redirect_chain=redirect_chain,
        ))
        self._walked_uris.update((requested_uri, final_uri))

    def _register_entry(self, source: ResourceSource, entry: str) -> None:
        if entry not in source.entry_points:
            source.entry_points.append(entry)
        self.address_index[entry] = source.identity

    def _ensure_walked(self, uri: str, schema: Any) -> None:
        normalized = normalize(uri) if uri else ''
        if normalized in self._walked_uris:
            return
        self.walk(schema, rewrite_refs=False)
        self._walked_uris.add(normalized)

    def get_uri(self) -> str:
        return normalize(self.resolution_scope)

    def get_scope_name(self) -> str:
        """
        Get current scope and return it as a valid function name.
        """
        name = 'validate_' + unquote(self.resolution_scope).replace('~1', '_').replace('~0', '_').replace('"', '')
        name = re.sub(r'($[^a-zA-Z]|[^a-zA-Z0-9])', '_', name)
        name = name.lower().rstrip('_')
        return name

    def walk(self, node: dict[str, Any] | bool, depth: int = 0, rewrite_refs: bool = True) -> None:
        """
        Walk thru schema and dereferencing ``id`` and ``$ref`` instances
        """
        if depth >= MAX_SCHEMA_WALK_DEPTH:
            raise JsonSchemaDefinitionException(
                'Schema is too deeply nested (maximum depth is {})'.format(MAX_SCHEMA_WALK_DEPTH)
            )

        if isinstance(node, bool):
            pass
        elif '$ref' in node and isinstance(node['$ref'], str):
            if rewrite_refs:
                ref = node['$ref']
                node['$ref'] = urlparse.urljoin(self.resolution_scope, ref)
        elif ('$id' in node or 'id' in node) and isinstance(get_id(node), str):
            with self.in_scope(get_id(node)):
                self.store[normalize(self.resolution_scope)] = node
                for _, item in node.items():
                    if isinstance(item, dict):
                        self.walk(item, depth + 1, rewrite_refs)
        else:
            for _, item in node.items():
                if isinstance(item, dict):
                    self.walk(item, depth + 1, rewrite_refs)

"""
Reference fetching policies.

A :class:`ReferenceFetchPolicy` encapsulates every network-related decision made
while resolving remote ``$ref`` pointers during a single compilation:

* which URIs may be requested,
* which redirect targets may be followed,
* which declared resource identities (``$id`` / ``id``) are acceptable,
* how large a response may be,
* and how bytes are actually transported (real HTTP, a local double, ...).

Policy refusals, transport failures and resource identity conflicts are reported
with distinct exception types so callers can react differently.
"""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib import parse as urlparse

from .exceptions import JsonSchemaException


class ReferenceResolutionException(JsonSchemaException):
    """Base class for every failure while fetching a remote reference."""


class ReferenceDeniedException(ReferenceResolutionException):
    """
    Raised when the policy refuses a request, a redirect target or a declared
    resource identity. No data is fetched from the refused target.
    """

    def __init__(self, uri: str, target: str | None = None, reason: str = 'request', detail: str = '') -> None:
        self.uri = uri
        self.target = target
        self.reason = reason
        if reason == 'identity':
            message = 'Declared resource identity {!r} is denied by the fetch policy'.format(uri)
        elif target is None:
            message = 'Reference request to {!r} is denied by the fetch policy'.format(uri)
        else:
            message = 'Redirect from {!r} to {!r} is denied by the fetch policy ({})'.format(
                uri, target, reason,
            )
        if detail:
            message = '{}: {}'.format(message, detail)
        super().__init__(message)


class ReferenceTransportException(ReferenceResolutionException):
    """
    Raised when an allowed request could not be completed: the transport raised,
    the response was too large or the body could not be decoded.
    """

    def __init__(self, uri: str, reason: str, final_uri: str | None = None) -> None:
        self.uri = uri
        self.final_uri = final_uri
        self.reason = reason
        super().__init__('Transport of {!r} failed: {}'.format(uri, reason))


class ResourceIdentityConflictException(ReferenceResolutionException):
    """
    Raised when a fetched document declares a resource identity that is already
    held by a different document. The conflicting document is never accepted, so
    neither its addresses nor its declared subresources enter the provenance.
    """

    def __init__(
        self,
        identity: str,
        requested_uri: str,
        final_uri: str,
        existing: 'ResourceSource',
        redirect_chain: tuple[str, ...],
    ) -> None:
        self.conflicting_identity = identity
        self.requested_uri = requested_uri
        self.final_uri = final_uri
        self.existing = existing
        self.redirect_chain = redirect_chain
        super().__init__(
            'Resource identity conflict for {!r}: document fetched from {!r} '
            '(final address {!r}) differs from the already accepted document'.format(
                identity, requested_uri, final_uri,
            )
        )


@dataclass
class TransportResponse:
    """
    One low-level transport round trip.

    A redirect is reported instead of followed: the policy framework checks the
    target before opening it, so a refused redirect is never requested.
    """

    uri: str
    redirect_to: str | None
    body: bytes = b''
    content_type: str | None = None

    @classmethod
    def json_document(cls, uri: str, document: Any) -> 'TransportResponse':
        return cls(uri=uri, redirect_to=None, body=json.dumps(document).encode('utf-8'),
                   content_type='application/json')

    @classmethod
    def redirect(cls, uri: str, target: str) -> 'TransportResponse':
        return cls(uri=uri, redirect_to=target)


@dataclass
class FetchResult:
    """The outcome of following a (possibly redirected) fetch."""

    document: Any
    final_uri: str
    redirect_chain: tuple[str, ...]

    @property
    def requested_uri(self) -> str:
        return self.redirect_chain[0]


@dataclass
class FetchTrace:
    """Provenance of a single accepted fetch."""

    requested_uri: str
    final_uri: str
    redirect_chain: tuple[str, ...]


@dataclass
class ResourceSource:
    """
    An accepted contract resource and everything known about its origins.

    ``entry_points`` lists every normalized URI that resolves to the resource:
    the initial request addresses, the final response addresses and the declared
    identities. ``fetches`` keeps the full redirect history of every fetch that
    reached the resource.
    """

    identity: str
    document: Any
    entry_points: list[str] = field(default_factory=list)
    fetches: list[FetchTrace] = field(default_factory=list)
    subresources: list[str] = field(default_factory=list)


Transport = Callable[[str], TransportResponse]
RedirectRule = Callable[[str, str], bool]


class ReferenceFetchPolicy(ABC):
    """
    Abstract reference fetching policy.

    Concrete policies implement the admission rules (:meth:`allow_request`,
    :meth:`allow_redirect`, :meth:`allow_identity`) and optionally replace the
    transport. :meth:`fetch` is the shared template method that enforces the
    rules, follows redirects, caps response sizes and decodes the body.
    """

    def __init__(
        self,
        max_response_bytes: int | None = None,
        transport: Transport | None = None,
        handlers: Mapping[str, Callable[[str], Any]] | None = None,
    ) -> None:
        self.max_response_bytes = max_response_bytes
        self._transport = transport
        self.handlers = dict(handlers) if handlers else {}

    @abstractmethod
    def allow_request(self, uri: str) -> bool:
        """Whether ``uri`` may be opened at all."""

    @abstractmethod
    def allow_redirect(self, source_uri: str, target_uri: str) -> bool:
        """Whether a redirect from ``source_uri`` to ``target_uri`` may be followed."""

    @abstractmethod
    def allow_identity(self, identity_uri: str) -> bool:
        """Whether a document declaring ``identity_uri`` may be accepted."""

    def open(self, uri: str) -> TransportResponse:
        """Perform one transport round trip without following redirects."""
        if self._transport is not None:
            return self._transport(uri)
        scheme = urlparse.urlsplit(uri).scheme
        if scheme in self.handlers:
            return TransportResponse.json_document(uri, self.handlers[scheme](uri))
        return self._open_with_urllib(uri)

    def fetch(self, uri: str) -> FetchResult:
        """
        Fetch ``uri``, consulting every admission rule before each network step.
        """
        if not self.allow_request(uri):
            raise ReferenceDeniedException(uri, reason='request')

        chain = [uri]
        current = uri
        while True:
            try:
                response = self.open(current)
            except ReferenceResolutionException:
                raise
            except Exception as exc:
                raise ReferenceTransportException(
                    current, 'transport raised {!r}: {}'.format(type(exc).__name__, exc),
                    final_uri=current,
                ) from exc

            if response.redirect_to is None:
                break

            target = urlparse.urljoin(current, response.redirect_to)
            if not self.allow_request(target):
                raise ReferenceDeniedException(current, target=target, reason='request-target')
            if not self.allow_redirect(current, target):
                raise ReferenceDeniedException(current, target=target, reason='redirect')
            chain.append(target)
            current = target

        body = response.body
        if self.max_response_bytes is not None and len(body) > self.max_response_bytes:
            raise ReferenceTransportException(
                uri,
                'response of {} bytes exceeds the limit of {} bytes'.format(
                    len(body), self.max_response_bytes,
                ),
                final_uri=current,
            )

        encoding = 'utf-8'
        try:
            document = json.loads(body.decode(encoding))
        except (UnicodeDecodeError, ValueError) as exc:
            raise ReferenceTransportException(
                uri, 'response failed to decode as JSON: {}'.format(exc), final_uri=current,
            ) from exc

        return FetchResult(document=document, final_uri=current, redirect_chain=tuple(chain))

    @staticmethod
    def _open_with_urllib(uri: str) -> TransportResponse:
        from urllib.request import build_opener, HTTPRedirectHandler

        class _StopRedirects(HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, hdrs, newurl):
                raise _ManualRedirect(newurl)

        opener = build_opener(_StopRedirects)
        try:
            with opener.open(uri) as response:
                return TransportResponse(
                    uri=response.geturl(),
                    redirect_to=None,
                    body=response.read(),
                    content_type=response.headers.get_content_type(),
                )
        except _ManualRedirect as redirect:
            return TransportResponse.redirect(uri, redirect.target)


class _ManualRedirect(Exception):
    def __init__(self, target: str) -> None:
        super().__init__(target)
        self.target = target


class DefaultReferencePolicy(ReferenceFetchPolicy):
    """
    Permissive policy preserving the historical ``handlers`` behavior: every
    address, redirect and identity is admitted and response size is uncapped.
    """

    def allow_request(self, uri: str) -> bool:
        return True

    def allow_redirect(self, source_uri: str, target_uri: str) -> bool:
        return True

    def allow_identity(self, identity_uri: str) -> bool:
        return True


class RestrictiveReferencePolicy(ReferenceFetchPolicy):
    """
    Prefix-based restrictive policy.

    Requests, redirect targets and declared identities must start with one of
    ``allowed_prefixes``. Redirects can additionally be constrained with a
    custom ``redirect_rule`` (called with the source and target URIs).
    """

    def __init__(
        self,
        allowed_prefixes: tuple[str, ...] | list[str] = (),
        redirect_rule: RedirectRule | None = None,
        max_response_bytes: int | None = None,
        transport: Transport | None = None,
        handlers: Mapping[str, Callable[[str], Any]] | None = None,
    ) -> None:
        super().__init__(max_response_bytes=max_response_bytes, transport=transport, handlers=handlers)
        self.allowed_prefixes = tuple(allowed_prefixes)
        self._redirect_rule = redirect_rule

    def _matches_allowlist(self, uri: str) -> bool:
        return any(uri.startswith(prefix) for prefix in self.allowed_prefixes)

    def allow_request(self, uri: str) -> bool:
        return self._matches_allowlist(uri)

    def allow_redirect(self, source_uri: str, target_uri: str) -> bool:
        if not self._matches_allowlist(target_uri):
            return False
        if self._redirect_rule is not None:
            return self._redirect_rule(source_uri, target_uri)
        return True

    def allow_identity(self, identity_uri: str) -> bool:
        return self._matches_allowlist(identity_uri)

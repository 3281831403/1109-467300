"""Apply a release order to a shared collector configuration.

Two collector generations read the same TOML document.  Each source in
``[[catalog.sources]]`` is identified by its ``name``; a source-level
``endpoint`` wins in both generations.  Without one, the old generation
resolves ``old_pool`` under ``[legacy]`` and the new generation resolves
``new_pool`` under ``[current]``, each yielding a pool's ``endpoint``.
Pool names are single keys and may contain dots.

:func:`apply_release` rewrites the document so that the sources named by
the release order read the requested address in *both* generations, while
every other source keeps the address each generation read before — even
when those two addresses differ.  Source-level endpoints already present
are manual pins: they are kept verbatim and never count against the
quota of newly added source-level endpoints.  Plans are chosen to first
add as few source-level endpoints as possible and then to change as few
pool addresses as possible, and are canonical, so a release order whose
entries are listed in a different order still produces byte-identical
output.  Any validation error leaves the document untouched.
"""

from __future__ import annotations

from collections.abc import Iterable
from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import field
from itertools import product
from typing import Any

from tomlkit.exceptions import TOMLKitError
from tomlkit.items import AoT
from tomlkit.items import InlineTable
from tomlkit.items import Table
from tomlkit.toml_document import TOMLDocument


class ReleaseError(TOMLKitError):
    """Base class for errors raised while applying a release order."""


class DuplicateSourceError(ReleaseError):
    """A source name appears more than once, in the document or the order."""

    def __init__(self, names: Iterable[str]) -> None:
        self.names = tuple(names)
        super().__init__(f"Duplicate source name(s): {', '.join(self.names)}")


class UnknownSourceError(ReleaseError):
    """The release order names a source that the document does not have."""

    def __init__(self, names: Iterable[str]) -> None:
        self.names = tuple(names)
        super().__init__(f"Unknown source(s) in release order: {', '.join(self.names)}")


class SourceAlreadyPinnedError(ReleaseError):
    """A release order target already has a manually fixed endpoint."""

    def __init__(self, names: Iterable[str]) -> None:
        self.names = tuple(names)
        super().__init__(
            "Source(s) already have a fixed endpoint: " + ", ".join(self.names)
        )


class UnresolvablePoolError(ReleaseError):
    """A source without an endpoint references a pool that cannot be resolved."""

    def __init__(self, references: Iterable[tuple[str, str, str | None]]) -> None:
        self.references = tuple(references)
        details = []
        for source, field_name, pool in self.references:
            if pool is None:
                details.append(f"source {source!r} declares no {field_name!r}")
            else:
                details.append(
                    f"pool {pool!r} referenced by source {source!r} via {field_name!r}"
                )
        super().__init__("Unresolvable pool reference(s): " + "; ".join(details))


class InsufficientQuotaError(ReleaseError):
    """The release needs more new source-level endpoints than the quota allows."""

    def __init__(self, required: int, allowed: int) -> None:
        self.required = required
        self.allowed = allowed
        super().__init__(
            f"Release order requires at least {required} new source-level"
            f" endpoint(s), but max_new_endpoints is {allowed}"
        )


@dataclass(frozen=True)
class ReleaseOrder:
    """A release order: which sources switch to which address, and how.

    :param endpoints: source name to the address both generations must read
        after the release; a mapping or an iterable of ``(name, address)``
        pairs.
    :param pools: names of pools whose addresses may be changed.
    :param max_new_endpoints: how many source-level ``endpoint`` entries the
        release may add at most.
    """

    endpoints: Mapping[str, str] | Iterable[tuple[str, str]]
    pools: Iterable[str] = ()
    max_new_endpoints: int = 0


@dataclass(frozen=True)
class ReleaseResult:
    """What a release changed.

    :param added_endpoints: source name to the newly added source-level
        ``endpoint`` value.
    :param changed_pools: ``(side, pool name)`` to ``(old, new)`` address,
        where ``side`` is ``"legacy"`` or ``"current"``.
    """

    added_endpoints: dict[str, str] = field(default_factory=dict)
    changed_pools: dict[tuple[str, str], tuple[str, str]] = field(default_factory=dict)


@dataclass
class _Source:
    name: str
    table: Table
    endpoint: str | None
    old_pool: str | None
    new_pool: str | None
    old_address: str | None = None
    new_address: str | None = None


_LEGACY = "legacy"
_CURRENT = "current"


def apply_release(
    document: TOMLDocument, order: ReleaseOrder | Mapping[str, Any]
) -> ReleaseResult:
    """Apply a release order to a shared collector configuration document.

    The document is edited in place, preserving its formatting, comments and
    ordering; serialize it with ``tomlkit.dumps`` afterwards.  Sources named
    in ``order.endpoints`` must not have a source-level ``endpoint`` yet and
    will read the given address in both generations afterwards.  Every other
    source keeps the address each generation read before.  On any error the
    document is left untouched.

    :param document: the parsed configuration document.
    :param order: a :class:`ReleaseOrder` or a mapping with the keys
        ``endpoints``, ``pools`` and ``max_new_endpoints``.
    :return: a :class:`ReleaseResult` describing the applied changes.
    """
    if isinstance(order, Mapping):
        order = ReleaseOrder(**order)
    targets = _normalize_targets(order.endpoints)
    allowed_pools = frozenset(order.pools)
    if order.max_new_endpoints < 0:
        raise ValueError("max_new_endpoints must not be negative")

    sources = _collect_sources(document)

    unknown = sorted(name for name in targets if name not in sources)
    if unknown:
        raise UnknownSourceError(unknown)
    pinned = sorted(name for name in targets if sources[name].endpoint is not None)
    if pinned:
        raise SourceAlreadyPinnedError(pinned)

    legacy = document[_LEGACY] if _LEGACY in document else None
    current = document[_CURRENT] if _CURRENT in document else None
    pool_values = _resolve_addresses(sources, legacy, current)

    additions, pool_targets = _plan(sources, targets, allowed_pools, pool_values)
    if len(additions) > order.max_new_endpoints:
        raise InsufficientQuotaError(len(additions), order.max_new_endpoints)

    changed_pools = {}
    for side, pool in sorted(pool_targets):
        target = pool_targets[(side, pool)]
        original = pool_values[(side, pool)]
        if original == target:
            continue
        _write_pool(legacy if side == _LEGACY else current, pool, target)
        changed_pools[(side, pool)] = (original, target)
    for name in sorted(additions):
        sources[name].table["endpoint"] = additions[name]

    return ReleaseResult(
        added_endpoints={name: additions[name] for name in sorted(additions)},
        changed_pools=changed_pools,
    )


def _normalize_targets(
    endpoints: Mapping[str, str] | Iterable[tuple[str, str]],
) -> dict[str, str]:
    pairs = endpoints.items() if isinstance(endpoints, Mapping) else endpoints
    targets: dict[str, str] = {}
    duplicates = []
    for name, address in pairs:
        if name in targets and name not in duplicates:
            duplicates.append(name)
        targets[name] = address
    if duplicates:
        raise DuplicateSourceError(duplicates)
    return targets


def _collect_sources(document: TOMLDocument) -> dict[str, _Source]:
    if "catalog" not in document:
        raise ReleaseError("Document has no [catalog] table")
    catalog = document["catalog"]
    if "sources" not in catalog:
        raise ReleaseError("Document has no [[catalog.sources]] array")
    sources = catalog["sources"]
    if not isinstance(sources, AoT):
        raise ReleaseError("catalog.sources must be an array of tables")

    collected: dict[str, _Source] = {}
    duplicates = []
    for element in sources:
        if "name" not in element:
            raise ReleaseError("A source in [[catalog.sources]] has no 'name'")
        name = str(element["name"])
        if name in collected:
            duplicates.append(name)
            continue
        collected[name] = _Source(
            name=name,
            table=element,
            endpoint=str(element["endpoint"]) if "endpoint" in element else None,
            old_pool=str(element["old_pool"]) if "old_pool" in element else None,
            new_pool=str(element["new_pool"]) if "new_pool" in element else None,
        )
    if duplicates:
        raise DuplicateSourceError(sorted(set(duplicates)))
    return collected


def _resolve_addresses(
    sources: dict[str, _Source], legacy: Any, current: Any
) -> dict[tuple[str, str], str]:
    """Resolve the address each generation reads for every unpinned source."""
    pool_values: dict[tuple[str, str], str] = {}
    unresolvable = []
    for name in sorted(sources):
        source = sources[name]
        if source.endpoint is not None:
            continue
        for side, pools, pool_name in (
            (_LEGACY, legacy, source.old_pool),
            (_CURRENT, current, source.new_pool),
        ):
            address = (
                _pool_address(pools, pool_name)
                if pools is not None and pool_name is not None
                else None
            )
            if address is None:
                field_name = "old_pool" if side == _LEGACY else "new_pool"
                unresolvable.append((name, field_name, pool_name))
                continue
            assert pool_name is not None
            pool_values[(side, pool_name)] = address
            if side == _LEGACY:
                source.old_address = address
            else:
                source.new_address = address
    if unresolvable:
        raise UnresolvablePoolError(unresolvable)
    return pool_values


def _resolve_pool(pools: Any, name: str) -> tuple[Any, str] | None:
    """Find pool ``name`` in ``pools`` as ``(container, key)``.

    The pool name is one whole key, even if it contains dots; a dotted
    lookup is only a fallback for documents that wrote the name as a
    dotted path.
    """
    if name in pools:
        return pools, name
    parts = name.split(".")
    current = pools
    for part in parts[:-1]:
        if not isinstance(current, (Table, InlineTable)) or part not in current:
            return None
        current = current[part]
    if isinstance(current, (Table, InlineTable)) and parts[-1] in current:
        return current, parts[-1]
    return None


def _pool_address(pools: Any, name: str) -> str | None:
    resolved = _resolve_pool(pools, name)
    if resolved is None:
        return None
    container, key = resolved
    entry = container[key]
    if isinstance(entry, (Table, InlineTable)):
        if "endpoint" not in entry:
            return None
        return str(entry["endpoint"])
    return str(entry)


def _write_pool(pools: Any, name: str, address: str) -> None:
    resolved = _resolve_pool(pools, name)
    assert resolved is not None  # guaranteed by _resolve_addresses
    container, key = resolved
    entry = container[key]
    if isinstance(entry, (Table, InlineTable)):
        entry["endpoint"] = address
    else:
        container[key] = address


def _plan(
    sources: dict[str, _Source],
    targets: dict[str, str],
    allowed_pools: frozenset[str],
    pool_values: dict[tuple[str, str], str],
) -> tuple[dict[str, str], dict[tuple[str, str], str]]:
    """Choose new source-level endpoints and pool addresses.

    Every named source either gets a source-level endpoint or has both of
    its pools set to the target address; every combination is feasible
    unless it breaks a source whose generations read different addresses.
    The plan with the fewest added endpoints wins, ties are broken by the
    fewest changed pools and then by canonical enumeration order, so the
    result does not depend on the release order's entry order.
    """
    named = sorted(targets)
    floating = [
        sources[name]
        for name in sorted(sources)
        if name not in targets and sources[name].endpoint is None
    ]
    best: tuple[tuple[int, int], dict[str, str], dict[tuple[str, str], str]] | None = (
        None
    )
    for choices in product((False, True), repeat=len(named)):
        pool_targets: dict[tuple[str, str], str] = {}
        additions: dict[str, str] = {}
        feasible = True
        for name, via_endpoint in zip(named, choices):
            source = sources[name]
            target = targets[name]
            if via_endpoint:
                additions[name] = target
                continue
            for side, pool in (
                (_LEGACY, source.old_pool),
                (_CURRENT, source.new_pool),
            ):
                assert pool is not None  # endpoint-less sources were resolved
                if pool not in allowed_pools:
                    feasible = False
                    break
                key = (side, pool)
                if key in pool_targets and pool_targets[key] != target:
                    feasible = False
                    break
                pool_targets[key] = target
            if not feasible:
                break
        if not feasible:
            continue
        for source in floating:
            # endpoint-less sources were resolved, so their pools and
            # addresses are all known here
            assert source.old_pool is not None and source.new_pool is not None
            assert source.old_address is not None and source.new_address is not None
            old_after = pool_targets.get((_LEGACY, source.old_pool), source.old_address)
            new_after = pool_targets.get(
                (_CURRENT, source.new_pool), source.new_address
            )
            if old_after == source.old_address and new_after == source.new_address:
                continue
            if source.old_address != source.new_address:
                feasible = False
                break
            additions[source.name] = source.old_address
        if not feasible:
            continue
        changes = sum(
            1 for key, value in pool_targets.items() if pool_values[key] != value
        )
        cost = (len(additions), changes)
        if best is None or cost < best[0]:
            best = (cost, additions, pool_targets)
    assert best is not None  # the all-endpoints combination is always feasible
    return best[1], best[2]

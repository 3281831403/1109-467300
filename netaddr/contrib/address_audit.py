# -----------------------------------------------------------------------------
#   Copyright (c) 2008 by David P. D. Moss. All rights reserved.
#
#   Released under the BSD license. See the LICENSE file for details.
# -----------------------------------------------------------------------------
"""
Address inventory audit ledger (contrib).

This module builds auditable, versioned inventories of IP address *capacity*
(the ranges a site is authorised to hand out) and *usage* (the ranges actually
claimed), both of which may be corrected over time.

A query is always a concrete time window ``[start, end)`` plus a concrete
address scope.  For every such query the ledger reports:

* the legal address-seconds (denominator): distinct addresses inside the
  authorised capacity, counted per second of the window;
* the used address-seconds (numerator): distinct addresses actually claimed,
  counted per second, with renewal overlaps and duplicate reports folded into
  one;
* the conflicting pieces: claims that fall outside the capacity at that
  instant, with the orders and source documents behind them.

Design points required by the audit rules:

* Time intervals are half-open.  Adjacent segments ``[a, b)`` and ``[b, c)``
  neither gap nor double-count the instant ``b``.
* Quantities are *address-seconds* computed from ``IPSet`` unions, never CIDR
  entry counts, so overlapping or split prefixes are counted once.
* Corrections never mutate history: every record carries ``recorded_at`` and
  optional ``supersedes`` / ``revoke`` links.  Snapshots (v1, v2, ...) are
  frozen views over the records and normalization rules known at a point in
  time, so the version sent to finance stays queryable after corrections land.
* Records keep their raw source prefixes.  Whether IPv4-mapped IPv6 ranges
  (``::ffff:a.b.c.d``) fold onto canonical IPv4 addresses is decided by
  explicit, time-effective :class:`PolicyRule` orders, per site and optionally
  scoped to specific ranges.  A usage order spanning a rule switch is therefore
  folded on one side of the switch and raw on the other, while the same source
  document backs both versions.
"""

from dataclasses import dataclass
from datetime import datetime
from enum import Enum

from netaddr import IPAddress, IPNetwork, IPSet, IPRange

__all__ = [
    'Normalization',
    'NormalizationPolicy',
    'PolicyRule',
    'Record',
    'Ledger',
    'AuditResult',
    'AuditSegment',
    'SegmentDiff',
    'ConflictPiece',
    'DuplicatePiece',
    'SourceTraceback',
    'to_ip_set',
]

CAPACITY = 'capacity'
USAGE = 'usage'


class Normalization(Enum):
    """How IPv4-mapped IPv6 ranges are treated by a site."""

    RAW = 'raw'
    CANONICAL = 'canonical'


class NormalizationPolicy:
    """Per-site normalization convention, used as a ledger-wide default."""

    def __init__(self, site_a=Normalization.CANONICAL,
                 site_b=Normalization.CANONICAL):
        self._by_site = {
            'A': Normalization(site_a),
            'B': Normalization(site_b),
        }

    @classmethod
    def canonical(cls):
        """Both sites fold mapped IPv6 onto canonical IPv4."""
        return cls(Normalization.CANONICAL, Normalization.CANONICAL)

    @classmethod
    def preserve(cls):
        """Both sites keep every prefix in its reported family."""
        return cls(Normalization.RAW, Normalization.RAW)

    def for_site(self, site):
        return self._by_site.get(site, Normalization.CANONICAL)

    def sites(self):
        return tuple(self._by_site)

    def __repr__(self):
        return 'NormalizationPolicy(%r)' % (self._by_site,)


@dataclass(frozen=True)
class PolicyRule:
    """An explicit normalization order effective from ``effective_at``.

    :param site: site whose convention this rule sets.
    :param effective_at: inclusive instant the convention switches.
    :param normalization: ``CANONICAL`` folds mapped IPv6 onto IPv4, ``RAW``
        keeps the reported family.
    :param scope: optional IPSet (any notation) restricting which ranges the
        folding applies to.  ``None`` means every range of the site.  Scopes
        are themselves canonicalized before matching.
    :param source: id of the authorization document.
    :param recorded_at: when the rule became known; drives snapshots.
    """

    site: str
    effective_at: datetime
    normalization: Normalization
    source: str
    recorded_at: datetime
    scope: object = None

    def __post_init__(self):
        object.__setattr__(
            self, 'normalization', Normalization(self.normalization)
        )
        if self.scope is not None:
            object.__setattr__(
                self, 'scope', _canonical_set(to_ip_set(self.scope))
            )


def to_ip_set(value):
    """Coerce a CIDR/range/address/IPSet/iterable into an :class:`IPSet`."""
    if isinstance(value, IPSet):
        return IPSet(value)
    if isinstance(value, (IPNetwork, IPRange)):
        return IPSet(value)
    if isinstance(value, IPAddress):
        return IPSet(IPNetwork(value))
    if isinstance(value, str):
        return IPSet([value])
    return IPSet(list(value))


def _canonical_set(addresses):
    """Fold IPv4-mapped IPv6 pieces onto their canonical IPv4 addresses."""
    result = IPSet()
    for cidr in addresses.iter_cidrs():
        first = cidr[0]
        last = cidr[-1]
        if first.version == 6 and first.is_ipv4_mapped():
            if not last.is_ipv4_mapped():
                raise ValueError(
                    'range %s mixes mapped and native IPv6 addresses' % cidr
                )
            result = result | IPSet(
                IPRange(first.to_canonical(), last.to_canonical())
            )
        else:
            result = result | IPSet([cidr])
    return result


def _mapped_back(canonical_addresses):
    """Rebuild ``::ffff:`` IPv6 ranges from canonical IPv4 sets."""
    result = IPSet()
    for cidr in canonical_addresses.iter_cidrs():
        if cidr.version != 4:
            result = result | IPSet([cidr])
            continue
        first = IPAddress('::ffff:%s' % cidr[0])
        last = IPAddress('::ffff:%s' % cidr[-1])
        result = result | IPSet(IPRange(first, last))
    return result


@dataclass(frozen=True)
class Record:
    """One capacity or usage declaration from a source document.

    Addresses are stored in the raw notation in which they were reported;
    normalization is applied at query time from :class:`PolicyRule` orders.

    :param order_id: stable id of the grant / renewal / correction order.
    :param kind: ``capacity`` (authorised space) or ``usage`` (claimed space).
    :param sites: sites the record applies to; capacity may be site-less.
    :param start: inclusive start of the half-open validity interval.
    :param end: exclusive end of the half-open validity interval.
    :param addresses: address range, accepted as CIDR, range, set or string.
    :param source: id of the source document (kept on every derived view).
    :param source_prefixes: original prefix strings as signed in the source.
    :param recorded_at: when the source became known; drives snapshots.
    :param supersedes: order ids replaced while this record is active.
    :param revoke: if ``True`` the addresses are removed from the kind's union
        instead of added (used for the "four addresses only" capacity cut).
    :param prev: previous record id in the document's correction chain.
    """

    order_id: str
    kind: str
    sites: tuple
    start: datetime
    end: datetime
    addresses: object
    source: str
    source_prefixes: tuple = ()
    recorded_at: datetime = None
    supersedes: tuple = ()
    revoke: bool = False
    prev: str = None

    def __post_init__(self):
        if self.kind not in (CAPACITY, USAGE):
            raise ValueError("kind must be 'capacity' or 'usage'")
        if not self.start < self.end:
            raise ValueError('half-open interval requires start < end')
        if self.recorded_at is None:
            raise ValueError('recorded_at is required for versioned audits')
        object.__setattr__(self, 'sites', tuple(self.sites))
        object.__setattr__(
            self, 'source_prefixes', tuple(self.source_prefixes)
        )
        object.__setattr__(self, 'supersedes', tuple(self.supersedes))
        object.__setattr__(self, 'addresses', to_ip_set(self.addresses))


@dataclass(frozen=True)
class ConflictPiece:
    """A piece of usage with no matching capacity at that instant."""

    site: str
    start: datetime
    end: datetime
    addresses: IPSet
    order_ids: tuple
    sources: tuple

    @property
    def address_seconds(self):
        return self.addresses.size * int(
            (self.end - self.start).total_seconds()
        )


@dataclass(frozen=True)
class DuplicatePiece:
    """Orders claiming the same site/address at the same instant.

    Overlaps are still counted only once in ``used_seconds``; this piece is
    informational, showing which renewal orders overlapped.
    """

    site: str
    start: datetime
    end: datetime
    addresses: IPSet
    order_ids: tuple

    @property
    def address_seconds(self):
        return self.addresses.size * int(
            (self.end - self.start).total_seconds()
        )


@dataclass(frozen=True)
class AuditSegment:
    """One constant-state slice of the audit timeline."""

    start: datetime
    end: datetime
    capacity: IPSet
    used: IPSet
    authorized: IPSet
    unauthorized: IPSet
    conflicts: tuple = ()
    duplicates: tuple = ()

    @property
    def seconds(self):
        return int((self.end - self.start).total_seconds())

    @property
    def denominator_seconds(self):
        return self.capacity.size * self.seconds

    @property
    def used_seconds(self):
        return self.used.size * self.seconds

    @property
    def authorized_seconds(self):
        return self.authorized.size * self.seconds

    @property
    def unauthorized_seconds(self):
        return self.unauthorized.size * self.seconds

    @property
    def conflict_seconds(self):
        return sum(piece.address_seconds for piece in self.conflicts)


@dataclass
class AuditResult:
    """Full answer for one version, window and scope."""

    version: str
    window_start: datetime
    window_end: datetime
    scope: IPSet
    segments: list

    @property
    def seconds(self):
        return int((self.window_end - self.window_start).total_seconds())

    @property
    def denominator_seconds(self):
        """Legal address-seconds covered by the window."""
        return sum(segment.denominator_seconds for segment in self.segments)

    @property
    def used_seconds(self):
        """Distinct claimed address-seconds (overlaps folded to one)."""
        return sum(segment.used_seconds for segment in self.segments)

    @property
    def authorized_seconds(self):
        return sum(
            segment.authorized_seconds for segment in self.segments
        )

    @property
    def unauthorized_seconds(self):
        return sum(
            segment.unauthorized_seconds for segment in self.segments
        )

    @property
    def conflict_seconds(self):
        return sum(segment.conflict_seconds for segment in self.segments)

    @property
    def conflicts(self):
        return [
            piece
            for segment in self.segments
            for piece in segment.conflicts
        ]

    @property
    def duplicates(self):
        return [
            piece
            for segment in self.segments
            for piece in segment.duplicates
        ]


@dataclass(frozen=True)
class SegmentDiff:
    """Numerator/denominator difference between two versions on one slice."""

    start: datetime
    end: datetime
    old_denominator: int
    new_denominator: int
    old_used: int
    new_used: int
    old_unauthorized: int
    new_unauthorized: int
    old_capacity: IPSet
    new_capacity: IPSet
    old_unauthorized_set: IPSet
    new_unauthorized_set: IPSet

    @property
    def denominator_delta(self):
        return self.new_denominator - self.old_denominator

    @property
    def used_delta(self):
        return self.new_used - self.old_used

    @property
    def unauthorized_delta(self):
        return self.new_unauthorized - self.old_unauthorized


@dataclass(frozen=True)
class SourceTraceback:
    """Receipt line: the source declaration backing one address at one time."""

    version: str
    order_id: str
    kind: str
    sites: tuple
    start: datetime
    end: datetime
    source: str
    source_prefixes: tuple
    matched_prefix: str
    active: bool
    superseded_by: tuple


class Ledger:
    """Versioned, correction-tracking inventory of capacity and usage."""

    def __init__(self, policy=None):
        self.default_policy = policy or NormalizationPolicy.canonical()
        self._records = []
        self._rules = []
        self._snapshots = {}

    # ------------------------------------------------------------------ load
    def add(self, record):
        """Register one :class:`Record` in its raw source notation."""
        if not isinstance(record, Record):
            raise TypeError('expected a Record instance')
        self._records.append(record)
        return record

    def add_many(self, records):
        for record in records:
            self.add(record)

    def add_policy(self, rule):
        """Register an explicit normalization :class:`PolicyRule`."""
        if not isinstance(rule, PolicyRule):
            raise TypeError('expected a PolicyRule instance')
        self._rules.append(rule)
        return rule

    # ------------------------------------------------------------- versions
    def snapshot(self, version, as_of):
        """Freeze the records and rules known at ``as_of`` under a label."""
        records = tuple(
            sorted(
                (
                    record
                    for record in self._records
                    if record.recorded_at <= as_of
                ),
                key=lambda item: (item.recorded_at, item.order_id),
            )
        )
        rules = tuple(
            sorted(
                (rule for rule in self._rules if rule.recorded_at <= as_of),
                key=lambda item: (item.recorded_at, item.effective_at),
            )
        )
        self._snapshots[version] = (as_of, records, rules)
        return records

    def _view_for(self, version, as_of=None):
        if as_of is not None:
            records = tuple(
                record
                for record in self._records
                if record.recorded_at <= as_of
            )
            rules = tuple(
                rule for rule in self._rules if rule.recorded_at <= as_of
            )
            return records, rules
        if version not in self._snapshots:
            raise KeyError(
                'unknown version %r; take a snapshot() or pass as_of='
                % version
            )
        _, records, rules = self._snapshots[version]
        return records, rules

    # ------------------------------------------------- normalization at time
    def _conventions(self, rules, at):
        """Effective rules per site at ``at``, newest rule first."""
        chains = {}
        effective = [
            rule for rule in rules if rule.effective_at <= at
        ]
        effective.sort(key=lambda rule: rule.effective_at, reverse=True)
        for rule in effective:
            chains.setdefault(rule.site, []).append(rule)
        return chains

    def _apply_chain(self, raw, chain, default_normalization):
        """Resolve one raw range through a site's newest-first rule chain.

        A scoped rule only governs the portion inside its scope; the
        remainder falls through to older rules and finally to the ledger
        default convention.
        """
        remaining = IPSet(raw)
        result = IPSet()
        for rule in chain:
            if not remaining.size:
                break
            if rule.scope is None:
                piece = remaining
                remaining = IPSet()
            else:
                piece = _intersect_any(
                    remaining, _scope_variants(rule.scope)
                )
                remaining = remaining - piece
            if rule.normalization is Normalization.CANONICAL:
                result = result | _canonical_set(piece)
            else:
                result = result | piece
        if remaining.size:
            if default_normalization is Normalization.CANONICAL:
                result = result | _canonical_set(remaining)
            else:
                result = result | remaining
        return result

    def _view_addresses(self, record, conventions):
        """Apply the normalization conventions in effect for a segment."""
        if record.sites:
            sites = record.sites
        else:
            # Site-less declarations (e.g. capacity) follow every known
            # site convention, including the ledger-wide defaults.
            sites = tuple(
                set(self.default_policy.sites()) | set(conventions)
            )
        result = IPSet()
        for site in sites:
            result = result | self._apply_chain(
                record.addresses,
                conventions.get(site, ()),
                self.default_policy.for_site(site),
            )
        return result

    # ----------------------------------------------------------------- audit
    def audit(self, version, start, end, scope, as_of=None):
        """Audit ``[start, end)`` restricted to ``scope`` for one version."""
        if not start < end:
            raise ValueError('half-open window requires start < end')
        records, rules = self._view_for(version, as_of)
        scope_set = to_ip_set(scope)
        scope_variants = _scope_variants(scope_set)
        relevant = [
            record
            for record in records
            if record.start < end and record.end > start
            and _intersects_any(record.addresses, scope_variants)
        ]
        breaks = {start, end}
        for record in relevant:
            if record.start > start:
                breaks.add(record.start)
            if record.end < end:
                breaks.add(record.end)
        for rule in rules:
            if start < rule.effective_at < end:
                breaks.add(rule.effective_at)
        timeline = sorted(breaks)

        segments = []
        for t0, t1 in zip(timeline, timeline[1:]):
            active = [
                record
                for record in relevant
                if record.start <= t0 and record.end >= t1
            ]
            suppressed = {
                old_id
                for record in active
                for old_id in record.supersedes
            }
            active = [
                record
                for record in active
                if record.order_id not in suppressed
            ]
            conventions = self._conventions(rules, t0)
            segments.append(
                self._build_segment(
                    t0, t1, active, conventions, scope_variants
                )
            )
        return AuditResult(version, start, end, IPSet(scope_set), segments)

    def _build_segment(self, t0, t1, active, conventions, scope_variants):
        capacity = IPSet()
        revocations = IPSet()
        usage_by_site = {}

        for record in active:
            viewed = self._view_addresses(record, conventions)
            addresses = _intersect_any(viewed, scope_variants)
            if not addresses.size:
                continue
            if record.kind == CAPACITY:
                if record.revoke:
                    revocations = revocations | addresses
                else:
                    capacity = capacity | addresses
            else:
                for site in record.sites or ('',):
                    bucket = usage_by_site.setdefault(site, {})
                    bucket.setdefault(record.order_id, IPSet())
                    bucket[record.order_id] = bucket[record.order_id] | addresses

        capacity = capacity - revocations

        used = IPSet()
        authorized = IPSet()
        unauthorized = IPSet()
        conflicts = []
        duplicates = []

        for site, orders in sorted(usage_by_site.items()):
            site_used = IPSet()
            order_sources = {}
            for order_id, addresses in orders.items():
                site_used = site_used | addresses
                order_sources[order_id] = sorted(
                    {
                        record.source
                        for record in active
                        if record.order_id == order_id
                        and site in (record.sites or ('',))
                    }
                )
            site_authorized = site_used & capacity
            site_unauthorized = site_used - capacity
            used = used | site_used
            authorized = authorized | site_authorized
            unauthorized = unauthorized | site_unauthorized

            if site_unauthorized.size:
                conflicts.append(
                    ConflictPiece(
                        site=site,
                        start=t0,
                        end=t1,
                        addresses=IPSet(site_unauthorized),
                        order_ids=tuple(sorted(orders)),
                        sources=tuple(
                            sorted(
                                {
                                    source
                                    for sources in order_sources.values()
                                    for source in sources
                                }
                            )
                        ),
                    )
                )

            order_items = list(orders.items())
            duplicated = IPSet()
            duplicate_orders = set()
            for left in range(len(order_items)):
                left_id, left_set = order_items[left]
                for right in range(left + 1, len(order_items)):
                    right_id, right_set = order_items[right]
                    overlap = left_set & right_set
                    if overlap.size:
                        duplicated = duplicated | overlap
                        duplicate_orders.update((left_id, right_id))
            if duplicated.size:
                duplicates.append(
                    DuplicatePiece(
                        site=site,
                        start=t0,
                        end=t1,
                        addresses=duplicated,
                        order_ids=tuple(sorted(duplicate_orders)),
                    )
                )

        return AuditSegment(
            start=t0,
            end=t1,
            capacity=capacity,
            used=used,
            authorized=authorized,
            unauthorized=unauthorized,
            conflicts=tuple(conflicts),
            duplicates=tuple(duplicates),
        )

    # ------------------------------------------------------------------- diff
    def diff(self, old_version, new_version, start, end, scope,
             old_as_of=None, new_as_of=None):
        """Per-segment numerator/denominator deltas between two snapshots."""
        old_result = self.audit(
            old_version, start, end, scope, as_of=old_as_of
        )
        new_result = self.audit(
            new_version, start, end, scope, as_of=new_as_of
        )
        old_map = {
            (segment.start, segment.end): segment
            for segment in old_result.segments
        }
        new_map = {
            (segment.start, segment.end): segment
            for segment in new_result.segments
        }
        empty = IPSet()
        differences = []
        for key in sorted(set(old_map) | set(new_map)):
            t0, t1 = key
            old_segment = old_map.get(key)
            new_segment = new_map.get(key)
            differences.append(
                SegmentDiff(
                    start=t0,
                    end=t1,
                    old_denominator=(
                        old_segment.denominator_seconds
                        if old_segment else 0
                    ),
                    new_denominator=(
                        new_segment.denominator_seconds
                        if new_segment else 0
                    ),
                    old_used=(
                        old_segment.used_seconds if old_segment else 0
                    ),
                    new_used=(
                        new_segment.used_seconds if new_segment else 0
                    ),
                    old_unauthorized=(
                        old_segment.unauthorized_seconds
                        if old_segment else 0
                    ),
                    new_unauthorized=(
                        new_segment.unauthorized_seconds
                        if new_segment else 0
                    ),
                    old_capacity=(
                        old_segment.capacity if old_segment else empty
                    ),
                    new_capacity=(
                        new_segment.capacity if new_segment else empty
                    ),
                    old_unauthorized_set=(
                        old_segment.unauthorized if old_segment else empty
                    ),
                    new_unauthorized_set=(
                        new_segment.unauthorized if new_segment else empty
                    ),
                )
            )
        return differences

    # ---------------------------------------------------------------- receipt
    def trace(self, version, address, at, as_of=None):
        """Look up every source declaration covering ``address`` at ``at``.

        The address may use either notation (IPv4 or IPv4-mapped IPv6); both
        forms are checked against the raw source prefixes.  Superseded
        declarations are returned with ``active=False`` and the superseding
        order ids, so a receipt can be rebuilt from either version and the
        original source prefixes.
        """
        records, _ = self._view_for(version, as_of)
        target = IPAddress(address)
        candidates = [target]
        if target.version == 6 and target.is_ipv4_mapped():
            candidates.append(target.to_canonical())
        elif target.version == 4:
            candidates.append(IPAddress('::ffff:%s' % target))

        active_ids = {
            old_id
            for record in records
            if record.start <= at < record.end
            for old_id in record.supersedes
        }

        receipts = []
        for record in records:
            if not record.start <= at < record.end:
                continue
            matched = None
            for candidate in candidates:
                if candidate in record.addresses:
                    matched = str(candidate)
                    break
            if matched is None:
                continue
            receipts.append(
                SourceTraceback(
                    version=version,
                    order_id=record.order_id,
                    kind=record.kind,
                    sites=record.sites,
                    start=record.start,
                    end=record.end,
                    source=record.source,
                    source_prefixes=record.source_prefixes,
                    matched_prefix=matched,
                    active=record.order_id not in active_ids,
                    superseded_by=tuple(
                        sorted(
                            {
                                other.order_id
                                for other in records
                                if record.order_id in other.supersedes
                                and other.start <= at < other.end
                            }
                        )
                    ),
                )
            )
        return receipts


def _scope_variants(scope):
    """Every notation the scope can take: raw, canonical and mapped-back.

    Records keep their source notation and the active normalization rule may
    fold them, so a v4 scope must also match ``::ffff:`` v6 records and vice
    versa.  Default routes (``0.0.0.0/0``, ``::/0``) cover the whole family
    and are represented by an empty IPSet marker meaning "unrestricted".
    """
    raw = IPSet(scope)
    canonical = _canonical_set(raw)
    candidates = []
    for candidate in (raw, canonical, _mapped_back(canonical)):
        if candidate.size == 0:
            continue
        if any(candidate == existing for existing in candidates):
            continue
        candidates.append(candidate)
    variants = []
    for candidate in candidates:
        if _is_default_route(candidate):
            return [IPSet()]
        variants.append(candidate)
    if not variants:
        variants.append(scope)
    return variants


def _is_default_route(addresses):
    cidrs = list(addresses.iter_cidrs())
    return len(cidrs) == 1 and cidrs[0].prefixlen == 0


def _intersect_any(addresses, scope_variants):
    """Intersect a viewed set with each scope notation and union the hits."""
    result = IPSet()
    for scope in scope_variants:
        if scope.size == 0:
            return IPSet(addresses)
        result = result | (addresses & scope)
    return result


def _intersects_any(addresses, scope_variants):
    return bool(_intersect_any(addresses, scope_variants).size)

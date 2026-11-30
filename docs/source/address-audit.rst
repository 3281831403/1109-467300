.. currentmodule:: netaddr.contrib.address_audit

====================================
How to run a versioned address audit
====================================

The :mod:`netaddr.contrib.address_audit` ledger answers one question: for a
concrete time window and a concrete address scope, how many *legal
address-seconds* (denominator) and *used address-seconds* (numerator) exist,
and which pieces conflict?

It is built for inventories whose capacity and usage declarations are
corrected over time.  Every declaration is a :class:`Record` with a half-open
validity interval ``[start, end)``, a source document id and the original
source prefixes.  Quantities always come from :class:`~netaddr.IPSet` unions,
so overlapping renewals and split prefixes count once and CIDR entry counts
are never used.

---------------------------------
Declaring versions and corrections
---------------------------------

Suppose a ``/28`` is claimed from 08:00, with a renewal from 12:00 that only
covers the first half.  A later correction says the second half moves to
another site at noon and the capacity loses its last four addresses from
noon::

    from datetime import datetime
    from netaddr.contrib.address_audit import (
        CAPACITY, USAGE, Ledger, Record,
    )

    def t(hour):
        return datetime(2026, 11, 15, hour, 0)

    v1 = datetime(2026, 11, 10, 9, 0)   # sent to finance
    v2 = datetime(2026, 11, 12, 9, 0)   # corrected inventory

    ledger = Ledger()
    ledger.add_many([
        Record('C1', CAPACITY, (), t(8), t(18), '10.1.0.0/28',
               source='S-cap-v1', source_prefixes=('10.1.0.0/28',),
               recorded_at=v1),
        Record('U1', USAGE, ('A',), t(8), t(18), '10.1.0.0/28',
               source='S-use-v1', source_prefixes=('10.1.0.0/28',),
               recorded_at=v1),
        Record('U2', USAGE, ('A',), t(12), t(18), '10.1.0.0/29',
               source='S-renew-v1', source_prefixes=('10.1.0.0/29',),
               recorded_at=v1),
    ])
    ledger.snapshot('v1', v1)

    ledger.add_many([
        # Original morning claim corrected to end at noon.
        Record('U1b', USAGE, ('A',), t(8), t(12), '10.1.0.0/28',
               source='S-use-v2', source_prefixes=('10.1.0.0/28',),
               recorded_at=v2, supersedes=('U1',)),
        # Second half relocated to site B at noon.
        Record('U3', USAGE, ('B',), t(12), t(18), '10.1.0.8/29',
               source='S-relocate-v2', source_prefixes=('10.1.0.8/29',),
               recorded_at=v2, supersedes=('U1',)),
        # Capacity cut of exactly four addresses, that segment only.
        Record('C2', CAPACITY, (), t(12), t(18), '10.1.0.12/30',
               source='S-cap-v2', source_prefixes=('10.1.0.12/30',),
               recorded_at=v2, revoke=True),
    ])
    ledger.snapshot('v2', v2)

Snapshots freeze the records known at a point in time, so ``v1`` stays
queryable after the corrections land.  A superseded order is suppressed while
its replacement is active; a ``revoke`` capacity record subtracts instead of
adding, which is how the four-address-only correction is expressed.

--------------------------------
Auditing one window and one range
--------------------------------

Call :meth:`Ledger.audit` with a version, the half-open window and a scope in
any notation::

    result = ledger.audit('v2', t(8), t(16), '10.1.0.0/28')

    result.denominator_seconds     # legal address-seconds in the window
    result.used_seconds            # distinct claimed address-seconds
    result.unauthorized_seconds    # claimed but outside capacity
    result.conflicts               # ConflictPiece list with orders/sources
    result.duplicates              # same-site renewal overlaps (counted once)

Adjacent segments use a left-closed, right-open boundary, so the 08:00-12:00
and 12:00-16:00 slices neither gap nor double-count noon.  In ``v2`` the
afternoon capacity holds 12 addresses (the last four are revoked) while usage
still covers 16 distinct addresses across both sites; the four revoked
addresses appear as one :class:`ConflictPiece` backed by order ``U3`` and
source ``S-relocate-v2``.

To compare the two versions over the same cross-noon window::

    for piece in ledger.diff('v1', 'v2', t(8), t(16), '10.1.0.0/28'):
        piece.start, piece.end
        piece.denominator_delta    # -4 addresses * 4 hours in the afternoon
        piece.used_delta           # 0: distinct used count is unchanged
        piece.unauthorized_delta   # +4 addresses * 4 hours

Narrowing the scope to one prefix (for example ``10.1.0.12/30``) audits only
that range; years and network segments not touched by a correction never need
to be rescanned.

------------------------------------------------
IPv4-mapped IPv6 ranges and folding conventions
------------------------------------------------

Some classes report ranges as IPv4-mapped IPv6 (``::ffff:10.0.0.0/120``) in
two sources.  Whether such a report denotes the same address as its canonical
IPv4 form is an explicit, time-effective decision, modelled with
:class:`PolicyRule` orders.  Each site may use a different convention and a
rule may be restricted to a scope::

    from netaddr.contrib.address_audit import Normalization, PolicyRule

    # Site A stops folding mapped IPv6 onto IPv4 at noon; site B keeps folding.
    ledger.add_policy(PolicyRule(
        site='A', effective_at=t(12), normalization=Normalization.RAW,
        source='S-policy-v2', recorded_at=v2,
    ))

A usage order spanning the rule switch is folded before noon and kept raw
after noon, so the actually-used overlap area changes between versions while
the same source document signs both.  Rules are themselves versioned through
``recorded_at``, so an earlier snapshot keeps the earlier convention.

-------------------
Rebuilding receipts
-------------------

:meth:`Ledger.trace` returns every source declaration covering one address at
one instant, accepting either the IPv4 or the mapped IPv6 notation::

    ledger.trace('v2', '10.1.0.13', t(13))

Each :class:`SourceTraceback` carries the order id, kind, sites, validity
interval, source id, the original signed prefixes and whether the declaration
is currently active or superseded (and by which order).  A receipt can
therefore be rebuilt from either version and traced back to the real source
prefix.

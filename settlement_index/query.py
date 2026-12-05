"""Conjunctive equality query engine.

Hard rules enforced here:

* a condition may only use an approved, queryable tag; version numbers,
  physical group numbers, array subscripts and current order are rejected;
* every condition value must come from the work order's finite value set;
* predicates are pure equality, combined by conjunction (AND);
* predicates on a related group must hold on one and the same actual member;
* the same predicate set is reused unchanged on every wire version;
* a query is accepted only when it returns exactly one physical detail in
  every version and that detail is the approved target.

Sealed tags are matched on their raw label (the unseal table is a fixed
bijection), so scanning the tape never force-opens labels.  Unsealing is an
explicit, billed event performed once per distinct raw label at planning time.
"""
from . import tags
from .model import SCOPE_SELF, SCOPE_PARENT, SCOPE_RELATED


class ForbiddenConditionError(ValueError):
    """Raised when a condition uses a tag that may not be queried."""


class Predicate(object):
    """One approved equality condition.

    For sealed tags ``value`` is the unsealed plain value (checked against the
    work order finite set) while ``raw_label`` is the sealed wire value used
    for matching and one-time billing.
    """

    def __init__(self, tag, scope, value, raw_label=None):
        self.tag = tag
        self.scope = scope
        self.value = value
        self.raw_label = raw_label

    def __eq__(self, other):
        return (self.tag, self.scope, self.value, self.raw_label) == \
               (other.tag, self.scope, other.value, other.raw_label)

    def __hash__(self):
        return hash((self.tag, self.scope, self.value, self.raw_label))

    def __repr__(self):
        return 'Predicate(%s@%s=%r)' % (
            tags.CATALOG[self.tag].name, self.scope, self.value)


class Query(object):
    """An immutable conjunction of predicates targeting one deal."""

    def __init__(self, deal_id, target, predicates):
        self.deal_id = deal_id
        # target: (cabinet_id, lot_cert) physical detail inside the deal
        self.target = tuple(target)
        self.predicates = tuple(sorted(
            predicates, key=lambda p: (p.tag, p.scope, p.value)))

    @property
    def key(self):
        return tuple((p.tag, p.scope, p.value) for p in self.predicates)

    def __repr__(self):
        return 'Query(%s: %s)' % (self.deal_id, list(self.predicates))


def validate_predicate(predicate, approval, work_order, versions_present):
    """Check approval, finite-value and tag-availability legality."""
    meta = tags.CATALOG[predicate.tag]
    if not meta.queryable:
        raise ForbiddenConditionError(
            'tag %s cannot be used as a lookup condition' % meta.name)
    grant = approval.grant_for(predicate.tag, predicate.scope)
    if grant is None:
        raise ForbiddenConditionError(
            'deal %s has no approval for %s@%s'
            % (approval.deal_id, meta.name, predicate.scope))
    if not work_order.allowed(predicate.tag, predicate.value):
        raise ForbiddenConditionError(
            'value %r is not in the work order finite set for %s'
            % (predicate.value, meta.name))
    if any(version < meta.present_from for version in versions_present):
        raise ForbiddenConditionError(
            'tag %s is absent on an older version; it cannot be part of the '
            'version-shared condition set' % meta.name)
    if meta.sealed and not grant.allow_unseal:
        raise ForbiddenConditionError(
            'sealed tag %s has no unseal permission' % meta.name)


def _value_on_side(predicate, raw_value):
    """Equality test that routes sealed tags to their raw label."""
    if tags.CATALOG[predicate.tag].sealed:
        return raw_value == predicate.raw_label
    return raw_value == predicate.value


def _cabinet_matches(cabinet, predicates):
    cabinet_values = {
        tags.CABINET_ID: cabinet.cabinet_id,
        tags.SEAL_ID: cabinet.seal_raw,
    }
    return all(_value_on_side(p, cabinet_values.get(p.tag))
               for p in predicates if p.scope == SCOPE_PARENT)


def _related_matches(related_records, cabinet_id, predicates):
    related_preds = [p for p in predicates if p.scope == SCOPE_RELATED]
    if not related_preds:
        return True
    for member in related_records:
        if member.bound_cabinet != cabinet_id:
            continue
        values = {tags.RELATED_ID: member.related_id,
                  tags.RELATED_REF: member.bound_cabinet}
        # The whole related predicate set must hold on this single member.
        if all(_value_on_side(p, values.get(p.tag))
               for p in related_preds):
            return True
    return False


def _lot_matches(lot, predicates):
    content = lot.content()
    return all(_value_on_side(p, content.get(p.tag))
               for p in predicates if p.scope == SCOPE_SELF)


def run_on_version(query, tape, version):
    """Execute the query across every envelope of one tape version.

    Returns matched physical details keyed by the opaque lot token, so two
    distinct lots carrying identical content are still counted as two hits.
    Each key is ``(deal_id, cabinet_id, lot_cert, lot_token)``.  All deals on
    the tape are scanned, so cross-deal collisions are detected rather than
    assumed away.
    """
    hits = set()
    for deal in tape.all_deals():
        payload = deal.versions.get(version)
        if payload is None:
            continue
        for cabinet in payload['cabinets']:
            if not _cabinet_matches(cabinet, query.predicates):
                continue
            if not _related_matches(payload['related'], cabinet.cabinet_id,
                                    query.predicates):
                continue
            for lot in cabinet.lots:
                if _lot_matches(lot, query.predicates):
                    hits.add((deal.deal_id, cabinet.cabinet_id, lot.cert,
                              lot.token))
    return hits


def evaluate(query, tape, approval, work_order):
    """Full legality + per-version uniqueness evaluation.

    ``unique_everywhere`` is True only when the query returns exactly the
    target detail in every version, independently and in parallel.
    """
    deal = tape.deals[query.deal_id]
    versions = sorted(deal.versions)
    for predicate in query.predicates:
        validate_predicate(predicate, approval, work_order, versions)

    per_version = {}
    for version in versions:
        hits = run_on_version(query, tape, version)
        target_lot = deal.cabinet(version, query.target[0]).lot_by_cert(
            query.target[1])
        expected = (query.deal_id, query.target[0], query.target[1],
                    target_lot.token)
        per_version[version] = {
            'hits': hits,
            'unique': len(hits) == 1,
            'on_target': hits == {expected},
        }
    unique_everywhere = all(v['unique'] and v['on_target']
                            for v in per_version.values())
    return {
        'query': query,
        'versions': per_version,
        'unique_everywhere': unique_everywhere,
    }

"""Approvals, read scopes, work-order finite values and the price list."""
from . import tags

# Read scopes relative to the target physical detail.
SCOPE_SELF = 'self'        # tag read on the target's own group member
SCOPE_PARENT = 'parent'    # tag read on the containing parent group member
SCOPE_RELATED = 'related'  # tag read on a related member of the same envelope

APPROVAL_OFFICIAL = 'official'      # formal original path, in force
APPROVAL_CANDIDATE = 'candidate'    # pending record, awaiting verification


class Grant(object):
    """Permission to use one tag as a lookup condition, within a scope."""

    def __init__(self, tag, scope, allow_unseal=False):
        meta = tags.CATALOG[tag]
        if not meta.queryable:
            raise ValueError('tag %s is not approvable as a condition'
                             % meta.name)
        self.tag = tag
        self.scope = scope
        # Sealed tags need explicit unseal permission, and are billed once.
        self.allow_unseal = allow_unseal

    def __repr__(self):
        return 'Grant(%s@%s)' % (tags.CATALOG[self.tag].name, self.scope)


class Approval(object):
    """Approval attached to one deal: status plus the granted readable labels."""

    def __init__(self, deal_id, status, grants):
        self.deal_id = deal_id
        if status not in (APPROVAL_OFFICIAL, APPROVAL_CANDIDATE):
            raise ValueError('unknown approval status %r' % status)
        self.status = status
        self.grants = {(g.tag, g.scope): g for g in grants}

    def grant_for(self, tag, scope):
        return self.grants.get((tag, scope))

    def scopes_for(self, tag):
        return {scope for (t, scope) in self.grants if t == tag}


class WorkOrder(object):
    """Finite values the ticketing system allows in each condition.

    A query value must be drawn from this set; free-text values are rejected.
    """

    def __init__(self, finite_values):
        self._values = dict(finite_values)

    def allowed(self, tag, value):
        return value in self._values.get(tag, ())

    def values_for(self, tag):
        return tuple(self._values.get(tag, ()))


class PriceList(object):
    """Fees used to recompute query cost from source labels.

    ``condition_fee`` is charged per equality predicate.  ``unseal_fee`` is
    charged once per distinct sealed raw label, even when both queries reuse
    the same unsealed label.
    """

    def __init__(self, condition_fee, unseal_fee_by_raw):
        self._condition_fee = dict(condition_fee)
        self._unseal_fee = dict(unseal_fee_by_raw)

    def condition_cost(self, tag):
        return self._condition_fee[tag]

    def unseal_fee(self, raw):
        return self._unseal_fee[raw]

    def recompute(self, queries):
        """Recompute the combined bill for a set of queries.

        Sealed labels are billed once per distinct raw label, even when both
        queries reuse the same unsealed label.
        """
        condition_total = 0
        opened = set()
        for query in queries:
            for predicate in query.predicates:
                condition_total += self.condition_cost(predicate.tag)
                meta = tags.CATALOG[predicate.tag]
                if meta.sealed:
                    opened.add(predicate.raw_label)
        unseal_total = sum(self.unseal_fee(raw) for raw in sorted(opened))
        return {
            'condition_fee': condition_total,
            'unseal_fee': unseal_total,
            'opened_labels': sorted(opened),
            'total': condition_total + unseal_total,
            'qualifier_count': sum(len(q.predicates) for q in queries),
        }

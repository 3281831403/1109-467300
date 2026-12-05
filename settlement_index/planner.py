"""Joint query planning and failure diagnosis.

The planner enumerates every legal conjunctive query for each approved deal,
keeps only those that return the single target detail in every wire version,
and chooses the pair minimising the *combined* bill.  Sealed raw labels shared
by the two queries are unsealed once and billed once.  Ties on total price are
broken by the total number of predicates (qualifiers).

When no legal query exists, the failure is classified as either:

* ``EVIDENCE_CONTENTION``: two physical details carry identical values on every
  approved label, so the evidence itself fights over one record; or
* ``AUTHORIZATION_GAP``: the records are separable in the raw tape, but the
  separating label is not approved / not unsealable / outside the finite value
  set.  The colliding legal delivery path is reported so the mis-capture can be
  traced to the concrete envelope that caused it.
"""
import itertools

from . import tags
from .model import SCOPE_SELF, SCOPE_PARENT, SCOPE_RELATED
from .query import Predicate, Query, evaluate, validate_predicate

EVIDENCE_CONTENTION = 'evidence_contention'
AUTHORIZATION_GAP = 'authorization_gap'
AMBIGUOUS_TARGET = 'ambiguous_target'


class Planner(object):
    def __init__(self, tape, approvals, work_order, price_list, unseal_table):
        self.tape = tape
        self.approvals = {a.deal_id: a for a in approvals}
        self.work_order = work_order
        self.price_list = price_list
        # Reverse unseal map: plain value -> raw label, per sealed tag.
        self._plain_to_raw = {plain: raw for raw, plain in unseal_table.items()}

    # -- candidate generation ---------------------------------------------
    def _predicates_for_deal(self, deal_id):
        approval = self.approvals[deal_id]
        versions = sorted(self.tape.deals[deal_id].versions)
        predicates = []
        for (tag, scope), grant in sorted(approval.grants.items()):
            meta = tags.CATALOG[tag]
            for value in self.work_order.values_for(tag):
                raw_label = None
                if meta.sealed:
                    raw_label = self._plain_to_raw.get(value)
                    if raw_label is None:
                        continue
                predicate = Predicate(tag, scope, value, raw_label)
                try:
                    validate_predicate(predicate, approval, self.work_order,
                                       versions)
                except ValueError:
                    continue
                predicates.append(predicate)
        return predicates

    def _candidate_queries(self, deal_id, target):
        available = self._predicates_for_deal(deal_id)
        approval = self.approvals[deal_id]
        candidates = []
        # Every non-empty conjunction, capped to keep enumeration bounded.
        for size in range(1, min(len(available), 5) + 1):
            for subset in itertools.combinations(available, size):
                query = Query(deal_id, target, subset)
                result = evaluate(query, self.tape, approval, self.work_order)
                if result['unique_everywhere']:
                    candidates.append((query, result))
        return candidates

    # -- joint optimisation ------------------------------------------------
    def plan(self, requests):
        """:param requests: list of ``(deal_id, target)`` tuples."""
        per_deal = {}
        failures = {}
        for deal_id, target in requests:
            candidates = self._candidate_queries(deal_id, target)
            if not candidates:
                failures[deal_id] = self._diagnose(deal_id, target)
                continue
            per_deal[deal_id] = candidates

        if failures:
            return {
                'solved': False,
                'failures': failures,
                'selected': None,
            }

        best = None
        for combo in itertools.product(*(per_deal[d] for d, _ in requests)):
            queries = [item[0] for item in combo]
            # Costing dedupes sealed labels itself; the shared unseal registry
            # is only touched once the winning pair is known, so enumerating
            # rejected candidates never opens (or bills) a raw label.
            bill = self.price_list.recompute(queries)
            score = (bill['total'], bill['qualifier_count'])
            if best is None or score < best[0]:
                best = (score, queries, bill)

        _, queries, bill = best
        self._register_unseals(queries)
        return {
            'solved': True,
            'failures': None,
            'selected': self._describe(queries, bill),
        }

    def _register_unseals(self, queries):
        for query in queries:
            for predicate in query.predicates:
                if predicate.raw_label is not None:
                    self.tape.unseals.unseal(predicate.raw_label)

    # -- reporting ----------------------------------------------------------
    def _describe(self, queries, bill):
        selected = []
        for query in queries:
            approval = self.approvals[query.deal_id]
            detail = []
            for version in sorted(self.tape.deals[query.deal_id].versions):
                path = self.tape.deals[query.deal_id].find_lot_path(
                    version, query.target[1])
                detail.append({
                    'version': version,
                    'cabinet_id': path[0],
                    'lot_cert': path[1].cert,
                    'batch_code': path[1].batch_code,
                    'parent_cert': path[1].parent_cert,
                })
            source_labels = sorted({
                (tags.CATALOG[p.tag].name, p.value, p.raw_label)
                for p in query.predicates
            })
            selected.append({
                'deal_id': query.deal_id,
                'approval_status': approval.status,
                'target': query.target,
                'predicates': [
                    {
                        'tag': tags.CATALOG[p.tag].name,
                        'tag_no': p.tag,
                        'scope': p.scope,
                        'value': p.value,
                        'raw_label': p.raw_label,
                    } for p in query.predicates
                ],
                'source_labels': source_labels,
                'original_paths': detail,
            })
        return {
            'queries': selected,
            'bill': bill,
            'unsealed_once': list(bill['opened_labels']),
        }

    # -- failure diagnosis --------------------------------------------------
    def _diagnose(self, deal_id, target):
        """Distinguish evidence contention from an authorization gap."""
        approval = self.approvals[deal_id]
        versions = sorted(self.tape.deals[deal_id].versions)
        report = {'deal_id': deal_id, 'target': target, 'per_version': {}}

        for version in versions:
            colliding_paths = self._colliding_legal_paths(
                deal_id, target, version)
            separable = self._separable_in_raw(deal_id, target, version)
            if colliding_paths and not separable:
                category = EVIDENCE_CONTENTION
            elif colliding_paths and separable:
                category = AUTHORIZATION_GAP
            else:
                category = AMBIGUOUS_TARGET
            report['per_version'][version] = {
                'category': category,
                'colliding_paths': colliding_paths,
                'raw_distinguishers': separable,
            }

        categories = {v['category'] for v in report['per_version'].values()}
        if EVIDENCE_CONTENTION in categories:
            report['category'] = EVIDENCE_CONTENTION
        elif AUTHORIZATION_GAP in categories:
            report['category'] = AUTHORIZATION_GAP
        else:
            report['category'] = AMBIGUOUS_TARGET
        return report

    def _target_detail(self, deal_id, target, version):
        deal = self.tape.deals[deal_id]
        cabinet = deal.cabinet(version, target[0])
        if cabinet is None:
            return None
        lot = cabinet.lot_by_cert(target[1])
        if lot is None:
            return None
        return cabinet, lot

    def _approved_signature(self, cabinet, lot, related_records, approval):
        """Values visible through the approved grants on one physical detail."""
        signature = {}
        content = lot.content()
        for (tag, scope) in approval.grants:
            if scope == SCOPE_SELF:
                signature[(tag, scope)] = content.get(tag)
            elif scope == SCOPE_PARENT:
                if tag == tags.SEAL_ID:
                    signature[(tag, scope)] = cabinet.seal_raw
            elif scope == SCOPE_RELATED:
                if tag == tags.RELATED_ID:
                    signature[(tag, scope)] = tuple(sorted(
                        member.related_id for member in related_records
                        if member.bound_cabinet == cabinet.cabinet_id))
        return signature

    def _colliding_details(self, deal_id, target, version):
        """Physical details sharing the full approved signature of the target.

        Details are identified by the parsed lot object itself, not by its
        content tuple: in a true evidence contention two distinct physical
        lots carry identical content, so tuple identity would merge them.
        Returns ``(path_tuple, cabinet, lot)`` triples.
        """
        approval = self.approvals[deal_id]
        deal = self.tape.deals[deal_id]
        target_detail = self._target_detail(deal_id, target, version)
        if target_detail is None:
            return []
        target_cabinet, target_lot = target_detail
        target_sig = self._approved_signature(
            target_cabinet, target_lot,
            deal.versions[version]['related'], approval)
        collisions = []
        for other_deal in self.tape.all_deals():
            payload = other_deal.versions.get(version)
            if payload is None:
                continue
            for cabinet in payload['cabinets']:
                for lot in cabinet.lots:
                    if other_deal.deal_id == deal_id and lot is target_lot:
                        continue
                    sig = self._approved_signature(
                        cabinet, lot, payload['related'], approval)
                    if sig == target_sig:
                        path = (other_deal.deal_id, cabinet.cabinet_id,
                                lot.cert)
                        collisions.append((path, cabinet, lot,
                                           payload['related']))
        return collisions

    def _colliding_legal_paths(self, deal_id, target, version):
        return [path for path, _, _, _ in
                self._colliding_details(deal_id, target, version)]

    def _separable_in_raw(self, deal_id, target, version):
        """Raw labels (approved or not) that would separate the target.

        A label counts only when the target and every colliding detail differ
        on it, proving the evidence itself is not ambiguous.
        """
        deal = self.tape.deals[deal_id]
        target_detail = self._target_detail(deal_id, target, version)
        if target_detail is None:
            return []
        target_cabinet, target_lot = target_detail
        collisions = self._colliding_details(deal_id, target, version)
        if not collisions:
            return []
        target_related = deal.versions[version]['related']

        raw_tags = [t for t, meta in tags.CATALOG.items()
                    if meta.queryable
                    and meta.level in (tags.LEVEL_LOT, tags.LEVEL_CABINET,
                                       tags.LEVEL_RELATED)]
        approval = self.approvals[deal_id]
        granted_tags = {granted_tag for granted_tag, _scope in approval.grants}
        distinguishers = []
        for tag in raw_tags:
            target_value = self._read_raw(target_cabinet, target_lot,
                                          target_related, tag)
            differs_everywhere = True
            for _path, other_cabinet, other_lot, other_related in collisions:
                if self._read_raw(other_cabinet, other_lot,
                                  other_related, tag) == target_value:
                    differs_everywhere = False
                    break
            if differs_everywhere:
                meta = tags.CATALOG[tag]
                distinguishers.append({
                    'tag': meta.name,
                    'tag_no': tag,
                    'target_value': target_value,
                    'approved': tag in granted_tags,
                })
        return distinguishers

    def _read_raw(self, cabinet, lot, related_records, tag):
        if tag in lot.content():
            return lot.content()[tag]
        if tag == tags.CABINET_ID:
            return cabinet.cabinet_id
        if tag == tags.SEAL_ID:
            return cabinet.seal_raw
        if tag == tags.RELATED_ID:
            return tuple(sorted(member.related_id for member in related_records
                                if member.bound_cabinet == cabinet.cabinet_id))
        return None

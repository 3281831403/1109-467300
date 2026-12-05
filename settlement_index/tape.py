"""Tape parsing into canonical, position-independent semantic records.

The legacy index stored the *array subscript* of a cabinet/lot inside a
repeating group.  A supplier reorder moved the members but the subscripts stayed
the same, so cabinet A's delivery was silently pointed at cabinet B.

The parser here uses pyfixmsg to materialise the real repeating-group
relationships and then re-keys every node on content identity.  Subscripts are
used only as transient parse positions; they never become record identity or
query conditions.
"""
from pyfixmsg.codecs.stringfix import Codec
from pyfixmsg.fixmessage import FixFragment

from . import tags
from .spec_builder import build_specs


class LotRecord(object):
    """One lot inside a cabinet, keyed by its certificate content id."""

    def __init__(self, seq, cert, batch_code, parent_cert, seal_raw, token):
        self.seq = seq                      # parse-time position, not identity
        self.cert = cert
        self.batch_code = batch_code
        self.parent_cert = parent_cert
        self.seal_raw = seal_raw
        # Opaque physical-row token. It identifies the parsed object within a
        # single tape version for uniqueness accounting, but is never a query
        # condition and never the cross-version index (that stays content-keyed).
        self.token = token

    def content(self):
        return {
            tags.LOT_SEQ: self.seq,
            tags.LOT_CERT: self.cert,
            tags.BATCH_CODE: self.batch_code,
            tags.PARENT_CERT: self.parent_cert,
            tags.LOT_SEAL: self.seal_raw,
        }


class CabinetRecord(object):
    """One physical cabinet with its nested lots, keyed by cabinet label."""

    def __init__(self, cabinet_id, seal_raw, lots):
        self.cabinet_id = cabinet_id
        self.seal_raw = seal_raw
        self.lots = lots                    # list of LotRecord, real nesting

    def lot_by_cert(self, cert):
        for lot in self.lots:
            if lot.cert == cert:
                return lot
        return None


class RelatedRecord(object):
    """A related-party member bound to a cabinet in the same envelope."""

    def __init__(self, related_id, bound_cabinet):
        self.related_id = related_id
        self.bound_cabinet = bound_cabinet  # content link, not an index


class DealRecord(object):
    """One delivery, covering every wire version that mentions the same id."""

    def __init__(self, deal_id):
        self.deal_id = deal_id
        # version -> parsed payload, the real group relationships per version
        self.versions = {}

    def add_version(self, version, cabinets, related):
        self.versions[version] = {
            'cabinets': cabinets,
            'related': related,
        }

    def cabinet(self, version, cabinet_id):
        for cabinet in self.versions[version]['cabinets']:
            if cabinet.cabinet_id == cabinet_id:
                return cabinet
        return None

    def find_lot_path(self, version, cert):
        """Return the real ``(cabinet_id, lot_cert)`` path for a certificate."""
        for cabinet in self.versions[version]['cabinets']:
            lot = cabinet.lot_by_cert(cert)
            if lot is not None:
                return cabinet.cabinet_id, lot
        return None

    def related_for(self, version, cabinet_id):
        return [r.related_id for r in self.versions[version]['related']
                if r.bound_cabinet == cabinet_id]


class UnsealRegistry(object):
    """Tracks sealed raw labels so each is unsealed and billed at most once."""

    def __init__(self, unseal_table):
        self._table = dict(unseal_table)
        self._unsealed = {}                 # raw label -> plain value

    def unseal(self, raw):
        if raw is None:
            return None
        if raw not in self._unsealed:
            if raw not in self._table:
                raise KeyError('no unseal mapping for sealed label %r' % raw)
            self._unsealed[raw] = self._table[raw]
        return self._unsealed[raw]

    def unsealed_labels(self):
        """Distinct raw labels actually opened, in first-use order."""
        return list(self._unsealed.keys())

    def cost(self, price_list):
        return sum(price_list.unseal_fee(raw) for raw in self._unsealed)


class CanonicalTape(object):
    """Parses the full tape and holds deal records keyed by content identity."""

    def __init__(self, wire_lines, unseal_table):
        versions = sorted({line[1] for line in wire_lines})
        self._codecs = {
            version: Codec(spec=spec, fragment_class=FixFragment)
            for version, spec in build_specs(versions).items()
        }
        self.deals = {}
        self.unseals = UnsealRegistry(unseal_table)
        self._next_token = 0
        for line_no, version, wire in wire_lines:
            self._ingest(line_no, version, wire)

    def _new_token(self):
        self._next_token += 1
        return 'LOT-%06d' % self._next_token

    def _ingest(self, line_no, version, wire):
        codec = self._codecs[version]
        parsed = codec.parse(wire, separator=';')
        deal_id = parsed[tags.DEAL_ID]
        deal = self.deals.setdefault(deal_id, DealRecord(deal_id))

        cabinets = []
        for cabinet_frag in parsed[tags.CABINET_GROUP]:
            lots = []
            for lot_frag in cabinet_frag.get(tags.LOT_GROUP, []):
                lots.append(LotRecord(
                    seq=lot_frag.get(tags.LOT_SEQ),
                    cert=lot_frag.get(tags.LOT_CERT),
                    batch_code=lot_frag.get(tags.BATCH_CODE),
                    parent_cert=lot_frag.get(tags.PARENT_CERT),
                    seal_raw=lot_frag.get(tags.LOT_SEAL),
                    token=self._new_token(),
                ))
            cabinets.append(CabinetRecord(
                cabinet_id=cabinet_frag[tags.CABINET_ID],
                seal_raw=cabinet_frag.get(tags.SEAL_ID),
                lots=lots,
            ))

        related = []
        if tags.RELATED_GROUP in parsed:
            for rel_frag in parsed[tags.RELATED_GROUP]:
                related.append(RelatedRecord(
                    related_id=rel_frag[tags.RELATED_ID],
                    bound_cabinet=rel_frag[tags.RELATED_REF],
                ))

        deal.add_version(version, cabinets, related)

    def all_deals(self):
        return sorted(self.deals.values(), key=lambda d: d.deal_id)

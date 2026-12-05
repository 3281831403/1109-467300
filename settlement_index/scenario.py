"""Concrete settlement tape, approvals, work order and price list.

The scenario mirrors the ticket:

* two deliveries, D1 (official) on cabinet A with two lots and D2 (candidate)
  on cabinet B;
* each old version is explained by one batch code (X1 for D1, X2 for D2);
* the next version adds a supplemental parent certificate showing that only
  one of D1's two lots shares the common parent with D2's lot;
* the supplier reorders cabinet members in the new version, which is exactly
  what poisoned the legacy subscript-based index;
* one sealed lot label (``Z-common``) appears in both queries and must be
  unsealed and billed only once;
* the candidate's cheap single-condition query stops being unique in the new
  version, and the cabinet-seal route would force opening two extra labels.
"""
from pyfixmsg.fixmessage import FixFragment

from . import tags
from .spec_builder import build_specs
from .model import (Approval, Grant, WorkOrder, PriceList,
                    SCOPE_SELF, SCOPE_PARENT, SCOPE_RELATED,
                    APPROVAL_OFFICIAL, APPROVAL_CANDIDATE)

UNSEAL_TABLE = {
    'Z-common': 'zcommon',
    'Z-other': 'zother',
    'S-A': 'sealA',
    'S-B': 'sealB',
}

CONDITION_FEES = {
    tags.BATCH_CODE: 2,
    tags.LOT_CERT: 3,
    tags.LOT_SEAL: 2,
    tags.SEAL_ID: 2,
    tags.RELATED_ID: 7,
}

UNSEAL_FEES = {
    'Z-common': 8,
    'Z-other': 8,
    'S-A': 9,
    'S-B': 9,
}


def _lot(seq, cert, batch, seal, parent=None):
    fragment = FixFragment({
        tags.LOT_SEQ: str(seq),
        tags.LOT_CERT: cert,
        tags.BATCH_CODE: batch,
        tags.LOT_SEAL: seal,
    })
    if parent is not None:
        fragment[tags.PARENT_CERT] = parent
    return fragment


def _cabinet(cabinet_id, seal, lots):
    fragment = FixFragment({
        tags.CABINET_ID: cabinet_id,
        tags.SEAL_ID: seal,
    })
    # A zero-count nested group is unsafe in this codec's recursive path, so
    # lot-less cabinets simply omit the lot group tag altogether.
    if lots:
        fragment[tags.LOT_GROUP] = lots
    return fragment


def _related(members):
    return [FixFragment({tags.RELATED_ID: rid, tags.RELATED_REF: ref})
            for rid, ref in members]


def _build_messages():
    """Return structured messages as ``(line_no, version, dict)``."""
    related = _related([('R-A', 'A'), ('R-B', 'B')])

    def envelope(seq, deal_id, version, cabinets):
        return FixFragment({
            8: 'FIX.4.4', 35: '8', 34: str(seq),
            tags.DEAL_ID: deal_id, tags.SCHEMA_VERSION: str(version),
            tags.CABINET_GROUP: cabinets,
            tags.RELATED_GROUP: related,
        })

    # --- version 1: no parent certificates, B carries a single lot --------
    d1_v1 = envelope(1, 'D1', 1, [
        _cabinet('A', 'S-A', [
            _lot(1, 'C-A1', 'X1', 'Z-common'),
            _lot(2, 'C-A2', 'X1', 'Z-other'),
        ]),
        _cabinet('B', 'S-B', []),
    ])
    d2_v1 = envelope(2, 'D2', 1, [
        _cabinet('B', 'S-B', [
            _lot(1, 'C-B1', 'X2', 'Z-common'),
        ]),
        _cabinet('A', 'S-A', []),
    ])

    # --- version 2: supplier swaps cabinet order; supplemental parent cert;
    # D2 gains a second lot under the same batch code -----------------------
    d1_v2 = envelope(3, 'D1', 2, [
        _cabinet('B', 'S-B', []),
        _cabinet('A', 'S-A', [
            _lot(1, 'C-A1', 'X1', 'Z-common', parent='P-COM'),
            _lot(2, 'C-A2', 'X1', 'Z-other'),
        ]),
    ])
    d2_v2 = envelope(4, 'D2', 2, [
        _cabinet('A', 'S-A', []),
        _cabinet('B', 'S-B', [
            _lot(1, 'C-B1', 'X2', 'Z-common', parent='P-COM'),
            _lot(2, 'C-B2', 'X2', 'Z-other'),
        ]),
    ])
    return [
        (1, 1, d1_v1), (2, 1, d2_v1),
        (3, 2, d1_v2), (4, 2, d2_v2),
    ]


def build_wire_lines():
    """Serialise the structured messages to FIX wire bytes per version."""
    specs = build_specs([1, 2])
    lines = []
    for line_no, version, message in _build_messages():
        from pyfixmsg.codecs.stringfix import Codec
        codec = Codec(spec=specs[version], fragment_class=FixFragment)
        wire = codec.serialise(message, separator=';')
        lines.append((line_no, version, wire))
    return lines


def build_approvals():
    return [
        Approval('D1', APPROVAL_OFFICIAL, [
            Grant(tags.BATCH_CODE, SCOPE_SELF),
            Grant(tags.LOT_SEAL, SCOPE_SELF, allow_unseal=True),
            Grant(tags.SEAL_ID, SCOPE_PARENT, allow_unseal=True),
        ]),
        Approval('D2', APPROVAL_CANDIDATE, [
            Grant(tags.BATCH_CODE, SCOPE_SELF),
            Grant(tags.LOT_SEAL, SCOPE_SELF, allow_unseal=True),
            Grant(tags.SEAL_ID, SCOPE_PARENT, allow_unseal=True),
            Grant(tags.RELATED_ID, SCOPE_RELATED),
        ]),
    ]


def build_work_order():
    return WorkOrder({
        tags.BATCH_CODE: ('X1', 'X2'),
        tags.LOT_SEAL: ('zcommon', 'zother'),
        tags.SEAL_ID: ('sealA', 'sealB'),
        tags.RELATED_ID: ('R-A', 'R-B'),
    })


def build_price_list():
    return PriceList(CONDITION_FEES, UNSEAL_FEES)


def build_requests():
    """Approved targets: D1 -> cabinet A lot C-A1, D2 -> cabinet B lot C-B1."""
    return [
        ('D1', ('A', 'C-A1')),
        ('D2', ('B', 'C-B1')),
    ]

"""Semantic FIX tag catalogue for the settlement index.

Tag numbers are stable identifiers that mean the same thing in every schema
version.  Version markers, physical group numbers and positional sequence
numbers exist on the wire but are explicitly marked as non-queryable: an
approval can never grant them, so no query can ever be written against them.
"""

# --- envelope level -------------------------------------------------------
DEAL_ID = 9001            # content id of the delivery (deal), stable
SCHEMA_VERSION = 9002     # wire version marker, FORBIDDEN as a query condition

# --- cabinet repeating group (outer group), count tag 9100 ---------------
CABINET_GROUP = 9100
CABINET_ID = 9101         # physical cabinet label, not approvable for lookup
SEAL_ID = 9130            # sealed raw source label, unsealed at most once

# --- lot repeating group (nested in a cabinet), count tag 9110 -----------
LOT_GROUP = 9110
LOT_SEQ = 9111            # array position on the wire, FORBIDDEN
LOT_CERT = 9112           # lot certificate, content identity
BATCH_CODE = 9113         # batch code under which an old version is explained
PARENT_CERT = 9114        # supplemental parent certificate (new version only)
LOT_SEAL = 9115           # sealed per-lot raw label, unsealed at most once

# --- related-party repeating group (same outer envelope), count 9200 -----
RELATED_GROUP = 9200
RELATED_ID = 9201
RELATED_REF = 9202        # cabinet id the related member is bound to

MSG_TYPE = b'8'

# Anchoring level of a tag inside the envelope tree.
LEVEL_ENVELOPE = 'envelope'
LEVEL_CABINET = 'cabinet'
LEVEL_LOT = 'lot'
LEVEL_RELATED = 'related'


class TagSpec(object):
    """Metadata for one semantic tag."""

    def __init__(self, tag, name, level, sealed=False, queryable=True,
                 present_from=1):
        self.tag = tag
        self.name = name
        self.level = level
        self.sealed = sealed
        # Non-queryable tags can be read for path narration but an approval
        # can never grant them as lookup conditions.
        self.queryable = queryable
        # First schema version in which the tag appears on the wire.
        self.present_from = present_from

    def __repr__(self):
        return 'TagSpec({})'.format(self.name)


CATALOG = {
    DEAL_ID: TagSpec(DEAL_ID, 'DealID', LEVEL_ENVELOPE, queryable=False),
    SCHEMA_VERSION: TagSpec(SCHEMA_VERSION, 'SchemaVersion', LEVEL_ENVELOPE,
                            queryable=False),
    CABINET_GROUP: TagSpec(CABINET_GROUP, 'CabinetGroup', LEVEL_CABINET,
                           queryable=False),
    CABINET_ID: TagSpec(CABINET_ID, 'CabinetID', LEVEL_CABINET,
                        queryable=False),
    SEAL_ID: TagSpec(SEAL_ID, 'SealID', LEVEL_CABINET, sealed=True),
    LOT_GROUP: TagSpec(LOT_GROUP, 'LotGroup', LEVEL_LOT, queryable=False),
    LOT_SEQ: TagSpec(LOT_SEQ, 'LotSeq', LEVEL_LOT, queryable=False),
    LOT_CERT: TagSpec(LOT_CERT, 'LotCert', LEVEL_LOT),
    BATCH_CODE: TagSpec(BATCH_CODE, 'BatchCode', LEVEL_LOT),
    PARENT_CERT: TagSpec(PARENT_CERT, 'ParentCert', LEVEL_LOT,
                         present_from=2),
    LOT_SEAL: TagSpec(LOT_SEAL, 'LotSeal', LEVEL_LOT, sealed=True),
    RELATED_GROUP: TagSpec(RELATED_GROUP, 'RelatedGroup', LEVEL_RELATED,
                           queryable=False),
    RELATED_ID: TagSpec(RELATED_ID, 'RelatedID', LEVEL_RELATED),
    RELATED_REF: TagSpec(RELATED_REF, 'RelatedRef', LEVEL_RELATED,
                         queryable=False),
}

# Count tag -> first member tag, as required by the stringfix codec.
GROUP_FIRST_TAG = {
    CABINET_GROUP: CABINET_ID,
    LOT_GROUP: LOT_SEQ,
    RELATED_GROUP: RELATED_ID,
}

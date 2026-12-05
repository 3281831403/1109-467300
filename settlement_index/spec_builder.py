"""Programmatic FIX spec construction.

The real deployment feeds a QuickFIX XML file to ``FixSpec``.  The tape in this
workspace uses private tags, so we build an equivalent in-memory ``FixSpec``
from :mod:`settlement_index.tags` instead of shipping an XML file.  The codec
receives an ordinary :class:`pyfixmsg.reference.FixSpec` either way; nothing in
the parsing/query layer depends on how the spec was built.
"""
from pyfixmsg.reference import (FixSpec, FixTag, TagsReference, MessageType,
                                Group, _extract_sorting_key)

from . import tags


def _build_spec(version, lot_members):
    """Build one FixSpec for one wire version.

    :param version: schema version number, only used for the spec label.
    :param lot_members: ordered ``FixTag`` members of the lot group.  Old
        versions omit tags that were introduced later, mirroring real version
        drift on the wire.
    """
    spec = FixSpec.__new__(FixSpec)
    spec.version = 'FIX.4.4-SETTLE-v%d' % version
    spec.source = 'in-memory:%d' % version
    spec.tree = None
    spec._eager = False

    fix_tags = {}
    for tag_no, meta in tags.CATALOG.items():
        fix_tags[tag_no] = FixTag(meta.name, tag_no)
    spec.tags = TagsReference(set(fix_tags.values()))
    spec.header_tags = [fix_tags[8] if 8 in fix_tags else FixTag('BeginString', 8),
                        FixTag('MsgType', 35),
                        FixTag('MsgSeqNum', 34)]
    spec.trailer_tags = [FixTag('CheckSum', 10)]

    def comp(meta_list):
        return [(fix_tags[m.tag], False) for m in meta_list]

    lot_group = Group(
        fix_tags[tags.LOT_GROUP],
        comp(lot_members),
        spec,
    )
    cabinet_group = Group(
        fix_tags[tags.CABINET_GROUP],
        comp([tags.CATALOG[tags.CABINET_ID],
              tags.CATALOG[tags.SEAL_ID]]) + [(lot_group, False)],
        spec,
    )
    related_group = Group(
        fix_tags[tags.RELATED_GROUP],
        comp([tags.CATALOG[tags.RELATED_ID],
              tags.CATALOG[tags.RELATED_REF]]),
        spec,
    )

    msg_type = MessageType.__new__(MessageType)
    msg_type.msgtype = '8'
    msg_type.name = 'SettlementExecutionReport'
    msg_type._spec = spec
    msg_type.composition = (
        comp([tags.CATALOG[tags.DEAL_ID],
              tags.CATALOG[tags.SCHEMA_VERSION]])
        + [(cabinet_group, False), (related_group, False)])
    msg_type.groups = {
        tags.CABINET_GROUP: cabinet_group,
        tags.LOT_GROUP: lot_group,
        tags.RELATED_GROUP: related_group,
    }
    msg_type._sorting_key = None
    spec.msg_types = {'8': msg_type, b'8': msg_type}
    # Populate the sorting key once so serialisation stays deterministic.
    _extract_sorting_key(msg_type.composition, spec)
    return spec


def lot_members_for_version(version):
    """Lot group member tags available on a given wire version."""
    members = [tags.CATALOG[tags.LOT_SEQ],
               tags.CATALOG[tags.LOT_CERT],
               tags.CATALOG[tags.BATCH_CODE],
               tags.CATALOG[tags.LOT_SEAL]]
    if version >= 2:
        members.append(tags.CATALOG[tags.PARENT_CERT])
    return members


def build_specs(versions):
    """Return ``{version: FixSpec}`` for the given wire versions."""
    return {version: _build_spec(version, lot_members_for_version(version))
            for version in versions}

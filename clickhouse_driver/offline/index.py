import json
import os

from .. import errors
from ..protocol import ServerPacketTypes


class OuterPacket(object):
    """
    One entry of the trusted outer index.

    An entry describes a single native packet as it was captured: the
    query id it belongs to, the node that produced it, the packet type
    (see :class:`~clickhouse_driver.protocol.ServerPacketTypes`) and the
    absolute start offset plus length of the raw packet inside the
    archive. ``sequence`` keeps the original on-wire order of the node's
    packets.
    """

    __slots__ = (
        'query_id', 'node', 'type', 'start', 'length', 'sequence'
    )

    def __init__(self, query_id, node, packet_type, start, length,
                 sequence):
        self.query_id = query_id
        self.node = node
        self.type = packet_type
        self.start = start
        self.length = length
        self.sequence = sequence

    @property
    def end(self):
        return self.start + self.length

    @property
    def type_name(self):
        return ServerPacketTypes.to_str(self.type)

    def to_dict(self):
        return {
            'query_id': self.query_id,
            'node': self.node,
            'type': self.type,
            'start': self.start,
            'length': self.length,
            'sequence': self.sequence,
        }

    @classmethod
    def from_dict(cls, item):
        return cls(
            query_id=item['query_id'],
            node=item['node'],
            packet_type=item['type'],
            start=item['start'],
            length=item['length'],
            sequence=item.get('sequence', 0),
        )

    def __repr__(self):
        return (
            '<OuterPacket(query_id={!r}, node={!r}, type={}, '
            'start={}, length={}, sequence={})>'.format(
                self.query_id, self.node, self.type_name,
                self.start, self.length, self.sequence
            )
        )


class OuterIndex(object):
    """
    Trusted outer index of an offline archive.

    The index is produced and saved separately from the captured bytes
    and is the only source of truth about where packets start. It can be
    checked independently of the inner payload with :meth:`verify`,
    which confirms that every range is inside the archive and that no
    two ranges overlap.
    """

    def __init__(self, packets=None, archive_size=None):
        self.packets = list(packets or [])
        self.archive_size = archive_size

    @classmethod
    def load(cls, path, archive_size=None):
        with open(path, 'r', encoding='utf-8') as f:
            raw = json.load(f)

        if isinstance(raw, dict):
            entries = raw['packets']
            raw_archive_size = raw.get('archive_size')
        else:
            entries = raw
            raw_archive_size = None

        packets = [OuterPacket.from_dict(item) for item in entries]

        if archive_size is None:
            archive_size = raw_archive_size

        index = cls(packets, archive_size)
        index.validate()
        return index

    def save(self, path):
        payload = {
            'archive_size': self.archive_size,
            'packets': [packet.to_dict() for packet in self.packets],
        }
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(payload, f, indent=2)

    def validate(self):
        ranges = sorted(
            (packet.start, packet.end) for packet in self.packets
        )
        previous_end = -1
        for start, end in ranges:
            if start < 0 or end < start:
                raise errors.OfflineArchiveError(
                    'Negative offset or length in outer index'
                )
            if self.archive_size is not None and end > self.archive_size:
                raise errors.OfflineArchiveError(
                    'Outer packet range [{}, {}) exceeds archive '
                    'size {}'.format(start, end, self.archive_size)
                )
            if start < previous_end:
                raise errors.OfflineArchiveError(
                    'Overlapping outer packets in index at offset {}'
                    .format(start)
                )
            previous_end = end

    def verify(self, archive_path):
        """
        Independently checks the index against the archive on disk.

        Confirms the recorded archive size matches the file size and
        re-runs the structural validation.
        """
        actual_size = os.path.getsize(archive_path)
        if self.archive_size is not None and \
                self.archive_size != actual_size:
            raise errors.OfflineArchiveError(
                'Archive size mismatch: index records {}, file has {} '
                'bytes'.format(self.archive_size, actual_size)
            )

        verified = OuterIndex(self.packets, actual_size)
        verified.validate()
        return True

    def for_query(self, query_id):
        return [
            packet for packet in self.packets
            if packet.query_id == query_id
        ]

    def nodes(self, query_id):
        seen = set()
        result = []
        for packet in self.for_query(query_id):
            if packet.node not in seen:
                seen.add(packet.node)
                result.append(packet.node)
        return result

    def for_query_and_node(self, query_id, node):
        return [
            packet for packet in self.packets
            if packet.query_id == query_id and packet.node == node
        ]

    def __len__(self):
        return len(self.packets)

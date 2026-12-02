from struct import error as StructError

from .. import defines, errors
from ..connection import ServerInfo
from ..context import Context
from ..progress import Progress
from ..protocol import ServerPacketTypes
from ..reader import read_binary_str
from ..readhelpers import read_exception
from ..streams.native import BlockInputStream
from ..varint import read_varint
from .index import OuterIndex
from .memory import MemoryReader


DATA = 'data'
TOTALS = 'totals'
EXTREMES = 'extremes'
PROGRESS = 'progress'
END_OF_STREAM = 'end_of_stream'
EXCEPTION = 'exception'
OTHER = 'other'

_KIND_BY_PACKET_TYPE = {
    ServerPacketTypes.DATA: DATA,
    ServerPacketTypes.TOTALS: TOTALS,
    ServerPacketTypes.EXTREMES: EXTREMES,
    ServerPacketTypes.PROGRESS: PROGRESS,
    ServerPacketTypes.END_OF_STREAM: END_OF_STREAM,
    ServerPacketTypes.EXCEPTION: EXCEPTION,
}


class OfflineRecord(object):
    """
    One decoded outer packet with its full provenance.

    ``outer`` is the trusted :class:`~clickhouse_driver.offline.index.
    OuterPacket` entry (node, absolute start, length, sequence). Block
    packets expose ``rows`` and ``columns_with_types``; progress packets
    expose ``progress``. A packet whose inner payload could not be
    decoded carries the exception in ``error`` and never hides the
    failure: the reader simply moves on to the next trusted outer start.
    """

    __slots__ = (
        'outer', 'kind', 'rows', 'columns_with_types', 'progress',
        'error', 'error_message', 'server_exception'
    )

    def __init__(self, outer, kind):
        self.outer = outer
        self.kind = kind
        self.rows = ()
        self.columns_with_types = []
        self.progress = None
        self.error = None
        self.error_message = None
        self.server_exception = False

    @property
    def node(self):
        return self.outer.node

    @property
    def sequence(self):
        return self.outer.sequence

    @property
    def start(self):
        return self.outer.start

    @property
    def length(self):
        return self.outer.length

    @property
    def is_corrupt(self):
        return self.error is not None

    def __repr__(self):
        return '<OfflineRecord(node={!r}, kind={}, start={}, rows={})>' \
            .format(
                self.node, self.kind, self.start, len(self.rows)
            )


class OfflineNodeResult(object):
    """
    Decoded state of one node's share of a query.

    Business rows (``DATA``), ``TOTALS`` and ``EXTREMES`` are kept apart
    even when their contents are identical. Progress is accumulated
    independently, so it is observable before any business column has
    been read. ``reached_end_of_stream`` only reflects the terminator
    packet; ``complete`` additionally requires that no packet was
    corrupt.
    """

    def __init__(self, node):
        self.node = node
        self.records = []
        self.columns_with_types = []
        self.data = []
        self.totals = []
        self.extremes = []
        self.progress_records = []
        self.progress = Progress()
        self.errors = []
        self.reached_end_of_stream = False

    @property
    def complete(self):
        return self.reached_end_of_stream and not self.errors

    @property
    def data_rows(self):
        rows = []
        for record in self.data:
            rows.extend(record.rows)
        return rows

    @property
    def totals_rows(self):
        rows = []
        for record in self.totals:
            rows.extend(record.rows)
        return rows

    @property
    def extremes_rows(self):
        rows = []
        for record in self.extremes:
            rows.extend(record.rows)
        return rows

    def issue(self):
        if self.errors:
            record = self.errors[0]
            if record.server_exception:
                description = 'server exception'
            else:
                description = 'corrupt packet'
            return 'node {!r}: {} at offset {}: {}'.format(
                self.node, description, record.start,
                record.error_message
            )
        if not self.reached_end_of_stream:
            return 'node {!r}: end of stream was never received'.format(
                self.node
            )
        return None


class OfflineQueryResult(object):
    """
    Per-query view over the decoded archive.

    Results stay separated by the real originating node and by packet
    kind; nothing is merged across nodes implicitly. The whole query is
    only reported complete when every node reached ``END_OF_STREAM``
    without a corrupt packet.
    """

    def __init__(self, query_id, expected_nodes=None):
        self.query_id = query_id
        self.expected_nodes = list(expected_nodes or [])
        self.nodes = {}

    def _node(self, name):
        node = self.nodes.get(name)
        if node is None:
            node = OfflineNodeResult(name)
            self.nodes[name] = node
        return node

    def node_names(self):
        return list(self.nodes)

    def node(self, name):
        return self.nodes[name]

    def records(self, kind=None, node=None):
        result = []
        for node_name, node_result in self._iter_nodes(node):
            for record in node_result.records:
                if kind is None or record.kind == kind:
                    result.append(record)
        return result

    def data_rows(self, node=None):
        result = []
        for _, node_result in self._iter_nodes(node):
            result.extend(node_result.data_rows)
        return result

    def totals_rows(self, node=None):
        result = []
        for _, node_result in self._iter_nodes(node):
            result.extend(node_result.totals_rows)
        return result

    def extremes_rows(self, node=None):
        result = []
        for _, node_result in self._iter_nodes(node):
            result.extend(node_result.extremes_rows)
        return result

    def progress(self, node=None):
        if node is not None:
            return self.nodes[node].progress

        merged = Progress()
        for _, node_result in self.nodes.items():
            merged.increment(node_result.progress)
        return merged

    @property
    def is_complete(self):
        if not self.nodes or not self.expected_nodes:
            return False
        if set(self.nodes) != set(self.expected_nodes):
            return False
        return all(
            node_result.complete for node_result in self.nodes.values()
        )

    def issues(self):
        result = []
        for node_name in self.expected_nodes:
            node_result = self.nodes.get(node_name)
            if node_result is None:
                result.append(
                    'node {!r}: no packets received yet'.format(node_name)
                )
            else:
                issue = node_result.issue()
                if issue is not None:
                    result.append(issue)
        return result

    def _iter_nodes(self, node):
        if node is not None:
            return iter(((node, self.nodes[node]),))
        return iter(self.nodes.items())


def _build_context(revision):
    server_info = ServerInfo(
        name='Offline archive',
        version_major=defines.CLIENT_VERSION_MAJOR,
        version_minor=defines.CLIENT_VERSION_MINOR,
        version_patch=defines.CLIENT_VERSION_PATCH,
        revision=revision,
        timezone='UTC',
        display_name='offline',
        used_revision=revision,
    )

    context = Context()
    context.server_info = server_info
    context.settings = {}
    context.client_settings = {
        'strings_as_bytes': False,
        'strings_encoding': defines.STRINGS_ENCODING,
        'use_numpy': False,
        'input_format_null_as_default': False,
        'namedtuple_as_json': True,
        'server_side_params': False,
    }
    return context


class OfflineArchiveReader(object):
    """
    Batch-oriented reader for an offline native-packet archive.

    The archive is a flat binary file produced by concatenating raw
    native server packets; packet boundaries come exclusively from the
    separately saved, independently verifiable
    :class:`~clickhouse_driver.offline.index.OuterIndex`. Every packet is
    decoded from a reader bounded to its own verified ``[start, end)``
    range, so a corrupt inner packet cannot spill into its neighbours:
    the failure is recorded and decoding resumes at the next trusted
    outer start.

    The live driver path is untouched. This reader is only used when an
    archive is explicitly opened; otherwise :class:`~clickhouse_driver.
    client.Client` keeps returning its ordinary results.
    """

    def __init__(self, archive_path, index, revision=defines.CLIENT_REVISION):
        with open(archive_path, 'rb') as f:
            self.data = f.read()

        if isinstance(index, OuterIndex):
            self.index = index
        else:
            self.index = OuterIndex.load(index)

        # Check the independently saved index against the actual file
        # before trusting any recorded offset.
        self.index.verify(archive_path)
        self.index.archive_size = len(self.data)

        self.archive_path = archive_path
        self.context = _build_context(revision)
        self._queries = {}
        self._cursors = {}

    @classmethod
    def open(cls, archive_path, index_path, **kwargs):
        return cls(archive_path, index_path, **kwargs)

    def query_ids(self):
        seen = set()
        result = []
        for packet in self.index.packets:
            if packet.query_id not in seen:
                seen.add(packet.query_id)
                result.append(packet.query_id)
        return result

    def read_query(self, query_id):
        for _ in self.stream(query_id):
            pass
        return self.query(query_id)

    def query(self, query_id):
        result = self._queries.get(query_id)
        if result is None:
            raise errors.OfflineArchiveError(
                'Unknown query id {!r} in archive'.format(query_id)
            )
        return result

    def stream(self, query_id):
        """
        Yields :class:`OfflineRecord` one outer packet at a time.

        Node and query state is updated incrementally, so progress and
        the rows decoded so far are observable after every yielded
        record. Re-entering the stream resumes at the first not-yet-
        decoded outer packet instead of decoding a packet twice.
        """
        packets = self.index.for_query(query_id)
        if not packets:
            raise errors.OfflineArchiveError(
                'Unknown query id {!r} in archive'.format(query_id)
            )

        query = self._queries.setdefault(
            query_id,
            OfflineQueryResult(
                query_id, self.index.nodes(query_id)
            )
        )
        cursor = self._cursors.get(query_id, 0)

        while cursor < len(packets):
            outer = packets[cursor]
            cursor += 1
            self._cursors[query_id] = cursor

            node = query._node(outer.node)
            record = self._decode_packet(outer)
            self._store_record(node, record)
            yield record

    def _decode_packet(self, outer):
        kind = _KIND_BY_PACKET_TYPE.get(outer.type, OTHER)
        record = OfflineRecord(outer, kind)
        reader = MemoryReader(self.data, outer.start, outer.end)

        try:
            packet_type = read_varint(reader)
            if packet_type != outer.type:
                raise errors.OfflineArchiveError(
                    'Packet type byte {} at offset {} does not match '
                    'outer index type {}'.format(
                        packet_type, outer.start, outer.type
                    )
                )

            if kind in (DATA, TOTALS, EXTREMES):
                self._read_block(record, reader)

            elif kind == PROGRESS:
                progress = Progress()
                progress.read(self.context.server_info, reader)
                record.progress = progress

            elif kind == EXCEPTION:
                record.error = read_exception(reader)
                record.error_message = str(record.error)
                record.server_exception = True

            elif kind == END_OF_STREAM:
                pass

            elif kind == OTHER:
                raise errors.OfflineArchiveError(
                    'Unsupported packet type {} at offset {}'.format(
                        outer.type, outer.start
                    )
                )

            if reader.remaining:
                raise errors.OfflineArchiveError(
                    '{} trailing bytes after packet payload at offset {}'
                    .format(reader.remaining, outer.start)
                )

        except (errors.Error, EOFError, ValueError, StructError) \
                as exception:
            record.error = exception
            record.error_message = str(exception)

        return record

    def _read_block(self, record, reader):
        revision = self.context.server_info.used_revision
        if revision >= defines.DBMS_MIN_REVISION_WITH_TEMPORARY_TABLES:
            read_binary_str(reader)

        block = BlockInputStream(reader, self.context).read()
        record.columns_with_types = block.columns_with_types
        if block.num_rows:
            record.rows = block.get_rows()

    def _store_record(self, node, record):
        node.records.append(record)

        if record.columns_with_types and not node.columns_with_types:
            node.columns_with_types = record.columns_with_types

        if record.is_corrupt:
            node.errors.append(record)
            return

        kind = record.kind
        if kind == DATA:
            node.data.append(record)

        elif kind == TOTALS:
            node.totals.append(record)

        elif kind == EXTREMES:
            node.extremes.append(record)

        elif kind == PROGRESS:
            node.progress_records.append(record)
            node.progress.increment(record.progress)

        elif kind == END_OF_STREAM:
            node.reached_end_of_stream = True

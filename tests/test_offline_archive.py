import os
import struct
import tempfile
from io import BytesIO
from unittest import TestCase

from clickhouse_driver import defines, errors
from clickhouse_driver.connection import Connection, ServerInfo
from clickhouse_driver.context import Context
from clickhouse_driver.offline import (
    DATA, TOTALS, EXTREMES, PROGRESS, END_OF_STREAM, EXCEPTION,
    MemoryReader, OfflineArchiveReader, OuterIndex, OuterPacket,
)
from clickhouse_driver.protocol import ServerPacketTypes
from clickhouse_driver.streams.native import BlockInputStream
from clickhouse_driver.varint import make_varint, write_varint
from clickhouse_driver.writer import (
    write_binary_int32, write_binary_str, write_binary_uint8,
)


QUERY_ID = 'query-1'
NODE_A = 'node-a'
NODE_B = 'node-b'


class _Sink(object):
    def __init__(self, buffer):
        self.buffer = buffer

    def write(self, data):
        self.buffer.write(data)

    def flush(self):
        pass


def _block_info(sink):
    write_varint(1, sink)
    write_binary_uint8(0, sink)
    write_varint(2, sink)
    write_binary_int32(-1, sink)
    write_varint(0, sink)


def _encode_block(columns, rows):
    buffer = BytesIO()
    sink = _Sink(buffer)

    _block_info(sink)
    write_varint(len(columns), sink)
    write_varint(len(rows), sink)

    for name, column_type, payload in columns:
        write_binary_str(name, sink)
        write_binary_str(column_type, sink)
        write_binary_uint8(0, sink)
        if rows:
            sink.write(payload)

    return buffer.getvalue()


def _int32_payload(values):
    return b''.join(struct.pack('<i', value) for value in values)


def _int32_block(values):
    return _encode_block(
        [('x', 'Int32', _int32_payload(values))], values
    )


def _string_payload(values):
    buffer = BytesIO()
    for value in values:
        write_binary_str(value, _Sink(buffer))
    return buffer.getvalue()


def _mixed_block(ids, names):
    return _encode_block([
        ('id', 'Int32', _int32_payload(ids)),
        ('name', 'String', _string_payload(names)),
    ], ids)


def _encode_progress(rows=10, read_bytes=80, total_rows=100,
                     total_bytes=800, written_rows=0, written_bytes=0,
                     elapsed_ns=7):
    buffer = BytesIO()
    sink = _Sink(buffer)
    for value in (rows, read_bytes, total_rows, total_bytes,
                  written_rows, written_bytes, elapsed_ns):
        write_varint(value, sink)
    return buffer.getvalue()


def _encode_exception():
    buffer = BytesIO()
    sink = _Sink(buffer)
    write_binary_int32(999, sink)
    write_binary_str('DB::Exception', sink)
    write_binary_str('boom', sink)
    write_binary_str('stack', sink)
    write_binary_uint8(0, sink)
    return buffer.getvalue()


class ArchiveBuilder(object):
    """
    Builds a raw native archive together with its trusted outer index.

    Every appended packet is one contiguous ``[start, start + length)``
    range; the index records the real node, packet type, absolute start,
    length and per-node sequence, exactly as an offline capture station
    would register it.
    """

    def __init__(self, query_id=QUERY_ID):
        self.query_id = query_id
        self.buffer = BytesIO()
        self.packets = []
        self._sequences = {}

    def add(self, node, packet_type, body=b''):
        start = self.buffer.tell()
        write_varint(packet_type, _Sink(self.buffer))
        self.buffer.write(body)
        length = self.buffer.tell() - start

        sequence = self._sequences.get(node, 0)
        self._sequences[node] = sequence + 1
        self.packets.append(OuterPacket(
            self.query_id, node, packet_type, start, length, sequence
        ))
        return self

    def block(self, node, packet_type, values):
        body = BytesIO()
        write_binary_str('', _Sink(body))
        body.write(_int32_block(values))
        return self.add(node, packet_type, body.getvalue())

    def raw_block(self, node, packet_type, block_bytes):
        body = BytesIO()
        write_binary_str('', _Sink(body))
        body.write(block_bytes)
        return self.add(node, packet_type, body.getvalue())

    def empty_block(self, node, packet_type=ServerPacketTypes.DATA):
        body = BytesIO()
        write_binary_str('', _Sink(body))
        body.write(_int32_block([]))
        return self.add(node, packet_type, body.getvalue())

    def progress(self, node, **kwargs):
        return self.add(
            node, ServerPacketTypes.PROGRESS, _encode_progress(**kwargs)
        )

    def end_of_stream(self, node):
        return self.add(node, ServerPacketTypes.END_OF_STREAM)

    def exception(self, node):
        return self.add(
            node, ServerPacketTypes.EXCEPTION, _encode_exception()
        )

    def _mutate_last_data_block(self, mutate):
        data_packets = [
            packet for packet in self.packets
            if packet.type == ServerPacketTypes.DATA
        ]
        last = data_packets[-1]
        raw = bytearray(self.buffer.getvalue())
        type_size = len(make_varint(last.type))
        # packet type, external table name (length-prefixed), then the
        # block: an 8-byte block info followed by n_columns / n_rows.
        name_size_pos = last.start + type_size
        block_start = name_size_pos + 1 + raw[name_size_pos]
        block = raw[block_start:last.end]
        mutate(block)
        raw[block_start:last.end] = block
        self.buffer = BytesIO(bytes(raw))
        return last.start

    def corrupt_last_data_block(self):
        # Inflate the declared row count so the column runs past the
        # verified outer range. Range length is untouched, so recovery
        # must land exactly on the next trusted outer start.
        def mutate(block):
            assert block[8] == 1  # n_columns
            assert block[9] == 2  # n_rows
            block[9] = 64

        return self._mutate_last_data_block(mutate)

    def shrink_last_data_block(self):
        # Declare fewer rows than the block carries: decoding succeeds
        # early and leaves trailing bytes inside the verified range.
        def mutate(block):
            assert block[9] == 2
            block[9] = 1

        return self._mutate_last_data_block(mutate)

    def write(self, directory, name='archive.bin'):
        archive_path = os.path.join(directory, name)
        index_path = os.path.join(directory, name + '.index.json')
        with open(archive_path, 'wb') as f:
            f.write(self.buffer.getvalue())
        OuterIndex(self.packets, len(self.buffer.getvalue())).save(
            index_path
        )
        return archive_path, index_path


def build_healthy_archive():
    builder = ArchiveBuilder()

    # Node A: header-only DATA, one progress, two real DATA blocks
    # (three business rows), a TOTALS equal to one of the business rows
    # and its own terminator.
    builder.empty_block(NODE_A)
    builder.progress(NODE_A)
    builder.block(NODE_A, ServerPacketTypes.DATA, [1, 2])
    builder.block(NODE_A, ServerPacketTypes.DATA, [3])
    builder.block(NODE_A, ServerPacketTypes.TOTALS, [3])
    builder.end_of_stream(NODE_A)

    # Node B: EXTREMES, an empty DATA, a real DATA and its terminator.
    builder.block(NODE_B, ServerPacketTypes.EXTREMES, [1, 3])
    builder.empty_block(NODE_B)
    builder.block(NODE_B, ServerPacketTypes.DATA, [7, 8])
    builder.end_of_stream(NODE_B)

    return builder


class OfflineArchiveTestCase(TestCase):
    def setUp(self):
        self.directory = tempfile.mkdtemp()
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        for name in os.listdir(self.directory):
            os.remove(os.path.join(self.directory, name))
        os.rmdir(self.directory)

    def open(self, builder):
        archive_path, index_path = builder.write(self.directory)
        return OfflineArchiveReader.open(archive_path, index_path)

    def test_healthy_archive_decodes_by_node_and_kind(self):
        reader = self.open(build_healthy_archive())
        result = reader.read_query(QUERY_ID)

        self.assertTrue(result.is_complete)
        self.assertEqual(result.node_names(), [NODE_A, NODE_B])

        node_a = result.node(NODE_A)
        self.assertEqual(node_a.data_rows, [(1,), (2,), (3,)])
        # The TOTALS row is equal to a business row but stays separate.
        self.assertEqual(node_a.totals_rows, [(3,)])
        self.assertEqual(node_a.extremes_rows, [])
        self.assertTrue(node_a.complete)
        self.assertEqual(
            node_a.columns_with_types, [('x', 'Int32')]
        )

        node_b = result.node(NODE_B)
        # The empty DATA block produced neither rows nor a completion.
        self.assertEqual(node_b.data_rows, [(7,), (8,)])
        self.assertEqual(node_b.extremes_rows, [(1,), (3,)])
        self.assertEqual(node_b.totals_rows, [])
        self.assertTrue(node_b.complete)

        # Identical row content is still two occurrences.
        self.assertEqual(
            result.data_rows().count((3,)), 1
        )
        self.assertEqual(
            result.totals_rows().count((3,)), 1
        )
        self.assertEqual(result.extremes_rows(), [
            (1,), (3,)
        ])

    def test_mixed_int_and_string_columns_decode(self):
        builder = ArchiveBuilder()
        builder.raw_block(
            NODE_A, ServerPacketTypes.DATA,
            _mixed_block([1, 2], ['alice', 'bob'])
        )
        builder.end_of_stream(NODE_A)
        reader = self.open(builder)

        result = reader.read_query(QUERY_ID)
        node_a = result.node(NODE_A)
        self.assertEqual(
            node_a.data_rows, [(1, 'alice'), (2, 'bob')]
        )
        self.assertEqual(
            node_a.columns_with_types,
            [('id', 'Int32'), ('name', 'String')]
        )
        self.assertTrue(result.is_complete)

    def test_empty_data_emits_no_row_and_no_completion(self):
        reader = self.open(build_healthy_archive())
        result = reader.read_query(QUERY_ID)

        empty_records = [
            record for record in result.records(kind=DATA)
            if not record.rows
        ]
        self.assertEqual(
            {(record.node, record.start) for record in empty_records},
            {(NODE_A, reader.index.packets[0].start),
             (NODE_B, reader.index.packets[7].start)}
        )
        self.assertTrue(all(not record.rows for record in empty_records))

    def test_duplicate_business_row_kept_as_two_occurrences(self):
        reader = self.open(build_healthy_archive())
        result = reader.read_query(QUERY_ID)

        data_rows = result.node(NODE_A).data_rows
        totals_rows = result.node(NODE_A).totals_rows
        self.assertIn((3,), data_rows)
        self.assertIn((3,), totals_rows)
        self.assertEqual(data_rows.count((3,)) + totals_rows.count((3,)), 2)

    def test_progress_visible_before_business_columns(self):
        builder = build_healthy_archive()
        archive_path, index_path = builder.write(self.directory)
        reader = OfflineArchiveReader.open(archive_path, index_path)

        records = reader.stream(QUERY_ID)

        first = next(records)  # empty header DATA
        self.assertEqual(first.kind, DATA)
        second = next(records)  # progress, no business column read yet
        self.assertEqual(second.kind, PROGRESS)

        partial = reader.query(QUERY_ID)
        node_a = partial.node(NODE_A)
        self.assertEqual(node_a.progress.rows, 10)
        self.assertEqual(node_a.progress.total_rows, 100)
        self.assertEqual(node_a.progress.elapsed_ns, 7)
        self.assertEqual(node_a.data_rows, [])
        self.assertFalse(partial.is_complete)

        for _ in records:
            pass
        self.assertTrue(reader.query(QUERY_ID).is_complete)

    def test_node_a_completes_while_node_b_has_not_arrived(self):
        reader = self.open(build_healthy_archive())

        for record in reader.stream(QUERY_ID):
            if record.node == NODE_A and record.kind == END_OF_STREAM:
                break

        partial = reader.query(QUERY_ID)
        self.assertTrue(partial.node(NODE_A).complete)
        self.assertNotIn(NODE_B, partial.node_names())
        self.assertFalse(partial.is_complete)

        for _ in reader.stream(QUERY_ID):
            pass
        # Re-reading the same query keeps returning accumulated state.
        self.assertTrue(reader.query(QUERY_ID).is_complete)

    def test_corrupt_inner_packet_resumes_at_next_outer_start(self):
        builder = build_healthy_archive()
        corrupt_start = builder.corrupt_last_data_block()
        # The healthy archive already carries node B's terminator after
        # this DATA packet: it must still be decoded from its own range.
        reader = self.open(builder)

        result = reader.read_query(QUERY_ID)

        # Node A is fully intact and still queryable.
        self.assertTrue(result.node(NODE_A).complete)
        self.assertEqual(
            result.node(NODE_A).data_rows, [(1,), (2,), (3,)]
        )

        node_b = result.node(NODE_B)
        self.assertFalse(node_b.complete)
        self.assertTrue(node_b.reached_end_of_stream)
        self.assertEqual(node_b.data_rows, [])
        issue = node_b.issue()
        self.assertIn('corrupt packet at offset {}'.format(corrupt_start),
                      issue)

        corrupt = [
            record for record in result.records() if record.is_corrupt
        ]
        self.assertEqual(len(corrupt), 1)
        self.assertEqual(corrupt[0].node, NODE_B)
        self.assertEqual(corrupt[0].start, corrupt_start)
        self.assertIsInstance(corrupt[0].error, EOFError)

        # The terminator after the corrupt packet was decoded from its
        # own trusted range, so recovery never guessed into raw bytes.
        terminators = result.records(
            kind=END_OF_STREAM, node=NODE_B
        )
        self.assertEqual(len(terminators), 1)
        self.assertFalse(result.is_complete)
        self.assertTrue(result.issues())

    def test_missing_node_b_terminator_keeps_whole_query_open(self):
        builder = build_healthy_archive()
        # Drop node B's END_OF_STREAM packet from the archive.
        builder.packets = [
            packet for packet in builder.packets
            if not (packet.node == NODE_B
                    and packet.type == ServerPacketTypes.END_OF_STREAM)
        ]
        reader = self.open(builder)

        result = reader.read_query(QUERY_ID)

        self.assertTrue(result.node(NODE_A).complete)
        self.assertEqual(
            result.node(NODE_A).data_rows, [(1,), (2,), (3,)]
        )

        node_b = result.node(NODE_B)
        self.assertFalse(node_b.complete)
        self.assertFalse(node_b.reached_end_of_stream)
        self.assertEqual(node_b.data_rows, [(7,), (8,)])
        self.assertIn('end of stream was never received',
                      node_b.issue())
        self.assertFalse(result.is_complete)

    def test_corrupt_and_missing_terminator_report_differently(self):
        corrupt_builder = build_healthy_archive()
        corrupt_builder.corrupt_last_data_block()
        corrupt_reader = self.open(corrupt_builder)
        corrupt_result = corrupt_reader.read_query(QUERY_ID)

        truncated_builder = build_healthy_archive()
        truncated_builder.packets = [
            packet for packet in truncated_builder.packets
            if not (packet.node == NODE_B
                    and packet.type == ServerPacketTypes.END_OF_STREAM)
        ]
        truncated_reader = self.open(truncated_builder)
        truncated_result = truncated_reader.read_query(QUERY_ID)

        self.assertNotEqual(
            corrupt_result.node(NODE_B).issue(),
            truncated_result.node(NODE_B).issue()
        )
        self.assertIn('corrupt packet',
                      corrupt_result.node(NODE_B).issue())
        self.assertIn('end of stream was never received',
                      truncated_result.node(NODE_B).issue())

    def test_records_keep_outer_provenance_and_order(self):
        reader = self.open(build_healthy_archive())
        result = reader.read_query(QUERY_ID)

        for node in (NODE_A, NODE_B):
            records = [
                record for record in result.records()
                if record.node == node
            ]
            sequences = [record.sequence for record in records]
            self.assertEqual(sequences, list(range(len(records))))
            for record in records:
                self.assertEqual(
                    record.length,
                    reader.index.for_query_and_node(
                        QUERY_ID, node
                    )[record.sequence].length
                )

        kinds = [record.kind for record in result.records(node=NODE_A)]
        self.assertEqual(kinds, [
            DATA, PROGRESS, DATA, DATA, TOTALS, END_OF_STREAM
        ])
        kinds_b = [
            record.kind for record in result.records(node=NODE_B)
        ]
        self.assertEqual(kinds_b, [
            EXTREMES, DATA, DATA, END_OF_STREAM
        ])

    def test_server_exception_packet_marks_node_incomplete(self):
        builder = ArchiveBuilder()
        builder.empty_block(NODE_A)
        builder.block(NODE_A, ServerPacketTypes.DATA, [5])
        builder.exception(NODE_A)
        reader = self.open(builder)

        result = reader.read_query(QUERY_ID)
        node_a = result.node(NODE_A)
        self.assertFalse(node_a.complete)
        self.assertEqual(node_a.data_rows, [(5,)])
        record = result.records(kind=EXCEPTION, node=NODE_A)[0]
        self.assertTrue(record.server_exception)
        self.assertIn('boom', record.error_message)

    def test_multiple_queries_are_separated(self):
        first = build_healthy_archive()
        second = ArchiveBuilder(query_id='query-2')
        second.block(NODE_A, ServerPacketTypes.DATA, [42])
        second.end_of_stream(NODE_A)

        merged = ArchiveBuilder()
        merged.packets = first.packets + second.packets
        merged.buffer = BytesIO(
            first.buffer.getvalue() + second.buffer.getvalue()
        )
        # Recompute absolute offsets after concatenation.
        offset = 0
        for packet in merged.packets:
            packet.start = offset
            offset += packet.length

        reader = self.open(merged)
        self.assertEqual(reader.query_ids(), [QUERY_ID, 'query-2'])

        first_result = reader.read_query(QUERY_ID)
        second_result = reader.read_query('query-2')
        self.assertTrue(first_result.is_complete)
        self.assertTrue(second_result.is_complete)
        self.assertEqual(
            second_result.node(NODE_A).data_rows, [(42,)]
        )

    def test_outer_index_is_verified_independently(self):
        builder = build_healthy_archive()
        archive_path, index_path = builder.write(self.directory)

        with open(archive_path, 'ab') as f:
            f.write(b'\x00')

        with self.assertRaises(errors.OfflineArchiveError):
            OfflineArchiveReader.open(archive_path, index_path)

    def test_index_rejects_overlapping_and_out_of_range_entries(self):
        builder = build_healthy_archive()
        archive_path, index_path = builder.write(self.directory)
        size = os.path.getsize(archive_path)

        overlapping = OuterIndex([
            OuterPacket(QUERY_ID, NODE_A, ServerPacketTypes.DATA, 0, 10, 0),
            OuterPacket(QUERY_ID, NODE_A, ServerPacketTypes.DATA, 5, 10, 1),
        ], size)
        with self.assertRaises(errors.OfflineArchiveError):
            overlapping.validate()

        out_of_range = OuterIndex([
            OuterPacket(QUERY_ID, NODE_A, ServerPacketTypes.DATA,
                        size, 1, 0),
        ], size)
        with self.assertRaises(errors.OfflineArchiveError):
            out_of_range.validate()

    def test_index_roundtrip(self):
        builder = build_healthy_archive()
        _, index_path = builder.write(self.directory)

        loaded = OuterIndex.load(index_path)
        self.assertEqual(len(loaded), len(builder.packets))
        for original, restored in zip(builder.packets, loaded.packets):
            self.assertEqual(restored.query_id, original.query_id)
            self.assertEqual(restored.node, original.node)
            self.assertEqual(restored.type, original.type)
            self.assertEqual(restored.start, original.start)
            self.assertEqual(restored.length, original.length)
            self.assertEqual(restored.sequence, original.sequence)

    def test_memory_reader_is_bounded_to_outer_range(self):
        reader = MemoryReader(b'abcdef', 1, 4)
        self.assertEqual(reader.read(2), b'bc')
        self.assertEqual(reader.read_one(), ord('d'))
        with self.assertRaises(EOFError):
            reader.read_one()
        with self.assertRaises(EOFError):
            reader.read(1)

    def test_trailing_bytes_are_reported_as_corruption(self):
        builder = build_healthy_archive()
        builder.shrink_last_data_block()
        reader = self.open(builder)

        result = reader.read_query(QUERY_ID)
        self.assertTrue(
            any(record.is_corrupt
                for record in result.records(node=NODE_B))
        )
        self.assertFalse(result.is_complete)

    def test_packet_type_mismatch_with_index_is_corruption(self):
        builder = build_healthy_archive()
        first = builder.packets[0]
        raw = bytearray(builder.buffer.getvalue())
        raw[first.start] = ServerPacketTypes.TOTALS
        builder.buffer = BytesIO(bytes(raw))
        reader = self.open(builder)

        result = reader.read_query(QUERY_ID)
        self.assertTrue(result.records()[0].is_corrupt)
        self.assertFalse(result.is_complete)


class FakeSocket(object):
    def __init__(self, data):
        self.data = data
        self.position = 0

    def recv_into(self, buffer):
        chunk = self.data[self.position:self.position + len(buffer)]
        if not chunk:
            return 0
        buffer[:len(chunk)] = chunk
        self.position += len(chunk)
        return len(chunk)


class LiveDriverUnaffectedTestCase(TestCase):
    """
    The offline reader is an opt-in side path: without opening an
    archive the original connection-driven native decode keeps working.
    """

    def test_connection_still_decodes_native_packets(self):
        body = BytesIO()
        write_binary_str('', _Sink(body))
        body.write(_int32_block([9]))

        wire = BytesIO()
        write_varint(ServerPacketTypes.DATA, _Sink(wire))
        wire.write(body.getvalue())
        write_varint(ServerPacketTypes.END_OF_STREAM, _Sink(wire))

        connection = Connection('localhost')
        revision = defines.CLIENT_REVISION
        connection.server_info = ServerInfo(
            'ClickHouse', defines.CLIENT_VERSION_MAJOR,
            defines.CLIENT_VERSION_MINOR, defines.CLIENT_VERSION_PATCH,
            revision, 'UTC', 'test', revision
        )
        context = Context()
        context.server_info = connection.server_info
        context.settings = {}
        context.client_settings = {
            'strings_as_bytes': False,
            'strings_encoding': defines.STRINGS_ENCODING,
            'use_numpy': False,
            'input_format_null_as_default': False,
            'namedtuple_as_json': True,
            'server_side_params': False,
        }
        connection.context = context

        from clickhouse_driver.bufferedreader import BufferedSocketReader
        connection.fin = BufferedSocketReader(
            FakeSocket(wire.getvalue()), defines.BUFFER_SIZE
        )
        connection.block_in = BlockInputStream(
            connection.fin, context
        )

        data_packet = connection.receive_packet()
        self.assertEqual(data_packet.type, ServerPacketTypes.DATA)
        self.assertEqual(data_packet.block.get_rows(), [(9,)])

        end_packet = connection.receive_packet()
        self.assertEqual(
            end_packet.type, ServerPacketTypes.END_OF_STREAM
        )

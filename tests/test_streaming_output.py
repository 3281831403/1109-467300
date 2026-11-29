import io

import pytest

import yaml
from yaml import events as yaml_events
from yaml.emitter import EmitterError
from yaml.streaming import (
    DeliveryFailure,
    safe_stream_dump_all,
    stream_emit,
)


ENCODING = 'utf-16-le'
OPTIONS = dict(
    encoding=ENCODING,
    explicit_end=True,
    allow_unicode=True,
    sort_keys=True,
)
DOCUMENTS = [
    {'name': 'café \U0001f600', 'q': 1},
    {'items': ['a', 'b'], 'done': True},
]
BOM = b'\xff\xfe'
EMOJI = '\U0001f600'.encode(ENCODING)
END_MARKER = '...'.encode(ENCODING)


class CountingIterator:
    # Forward-only iterator that records how many documents it handed out and
    # refuses any attempt to restart it.
    def __init__(self, items):
        self._it = iter(items)
        self.pulled = 0

    def __iter__(self):
        return self

    def __next__(self):
        value = next(self._it)
        self.pulled += 1
        return value


class FullSink:
    def __init__(self):
        self.buffer = bytearray()

    def write(self, data):
        self.buffer.extend(data)
        return len(data)


def reference_bytes():
    return yaml.safe_dump_all(DOCUMENTS, **OPTIONS)


def reference_boundaries(ref):
    sink = FullSink()
    controller = safe_stream_dump_all(iter(DOCUMENTS), sink, **OPTIONS)
    while not controller.finished:
        controller.drive()
    assert bytes(sink.buffer) == ref
    return controller.delivered_documents()


def test_full_delivery_is_byte_identical_to_legacy_entry():
    ref = reference_bytes()
    sink = FullSink()
    controller = safe_stream_dump_all(
        CountingIterator(DOCUMENTS), sink, window=16, **OPTIONS)
    while not controller.finished:
        controller.drive()
    assert bytes(sink.buffer) == ref
    documents = controller.delivered_documents()
    assert [index for index, _, _ in documents] == [0, 1]
    for _, start, end in documents:
        assert ref[start:end] == bytes(sink.buffer)[start:end]


def test_safedumper_sink_drive_pauses_and_resumes_without_replay():
    # Direct entry point on SafeDumper: feed raw events from a forward-only
    # generator and confirm pause/resume never repeats the BOM or an event.
    source_text = yaml.safe_dump_all(DOCUMENTS, allow_unicode=True,
            sort_keys=True, explicit_end=True)
    parsed = list(yaml.parse(io.StringIO(source_text)))
    events = [yaml_events.StreamStartEvent(encoding=ENCODING)]
    events.extend(parsed[1:-1])
    events.append(yaml_events.StreamEndEvent())

    emitter_opts = dict(encoding=ENCODING, allow_unicode=True)
    reference = io.BytesIO()
    legacy = yaml.SafeDumper(reference, **emitter_opts)
    for event in events:
        legacy.emit(event)
    legacy.dispose()
    ref = reference.getvalue()

    class OneByteAtATime:
        def __init__(self):
            self.buffer = bytearray()
            self.confirmed = 0

        def write(self, data):
            accepted = min(1, len(data))
            self.buffer.extend(data[:accepted])
            self.confirmed += accepted
            return accepted

    sink = OneByteAtATime()
    dumper = yaml.SafeDumper(io.BytesIO(), **emitter_opts)
    dumper.attach_sink(sink)

    receipt = None
    drives = 0
    for receipt in _drive_until(dumper, iter(events), limit=4):
        assert bytes(sink.buffer) == ref[:sink.confirmed]
        drives += 1
        assert drives < 5000
    assert bytes(sink.buffer) == ref
    assert receipt['finished'] is True
    assert receipt['documents'] == reference_boundaries(ref)
    dumper.detach_sink()


def _drive_until(dumper, source, limit=None):
    # Generator yielding a receipt per drive until the stream is finished.
    while True:
        receipt = dumper.drive(source, limit=limit)
        yield receipt
        if receipt['finished']:
            return


def test_scripted_partial_writes_acknowledge_only_confirmed_documents():
    ref = reference_bytes()
    boundaries = reference_boundaries(ref)
    doc1_start, doc1_end = boundaries[0][1], boundaries[0][2]

    assert ref[:2] == BOM
    emoji_offset = ref.find(EMOJI)
    end_marker_offset = ref.find(END_MARKER)
    # The endpoint fails halfway through the second document.
    fail_offset = (doc1_end + len(ref)) // 2
    assert doc1_end < fail_offset < len(ref)

    class ScriptedSink:
        def __init__(self):
            self.confirmed = 0
            self.buffer = bytearray()
            self.bom_half_done = False
            self.emoji_split_done = False
            self.zero_returned = False
            self.failed = False

        def write(self, data):
            start = self.confirmed
            # Writing continues at the half-way point: the next attempt fails.
            if start >= fail_offset:
                self.failed = True
                raise OSError("output endpoint went away")

            if not self.bom_half_done:
                # First write: accept only one of the two BOM bytes.
                assert start == 0 and data[:2] == BOM
                self.bom_half_done = True
                return self._take(data, 1)

            emoji_cap = emoji_offset + 2
            if not self.emoji_split_done \
                    and start < emoji_cap < start + len(data):
                # Accept only the first half of the multi-byte character.
                self.emoji_split_done = True
                return self._take(data, emoji_cap - start)

            if not self.zero_returned \
                    and start <= end_marker_offset < start + len(data):
                # Refuse the end marker exactly once.
                self.zero_returned = True
                return 0

            # Never confirm past the half-way failure point.
            return self._take(data, min(len(data), fail_offset - start))

        def _take(self, data, count):
            count = max(0, min(count, len(data)))
            self.buffer.extend(data[:count])
            self.confirmed += count
            return count

    sink = ScriptedSink()
    source = CountingIterator(DOCUMENTS)
    controller = safe_stream_dump_all(source, sink, window=12, **OPTIONS)

    # Drive up to and including the single zero-length acceptance.
    receipt = controller.drive()
    while not sink.zero_returned:
        assert bytes(sink.buffer) == ref[:sink.confirmed]
        pulled_before = source.pulled
        receipt = controller.drive()
        if sink.zero_returned:
            # A zero-length write pulls no further input on that drive.
            assert source.pulled == pulled_before
            assert receipt['paused'] is True
            break

    assert sink.bom_half_done is True
    assert sink.emoji_split_done is True
    # The end marker has not been fully accepted, so document 1 is not yet
    # acknowledged even though its data bytes were emitted.
    assert sink.confirmed < end_marker_offset + len(END_MARKER)
    assert all(index != 0 for index, _, _ in receipt['documents'])
    assert source.pulled == 1  # the second document was never pre-read

    # Resume until document 1's terminating bytes are actually confirmed.
    while not controller.delivered_documents():
        receipt = controller.drive()
        assert bytes(sink.buffer) == ref[:sink.confirmed]
    acked = controller.delivered_documents()
    assert acked == [(0, doc1_start, doc1_end)]
    assert sink.confirmed >= doc1_end
    assert bytes(sink.buffer)[:doc1_end] == ref[:doc1_end]

    # Continue into document 2 until the endpoint fails halfway.
    failure = None
    while True:
        try:
            receipt = controller.drive()
        except DeliveryFailure as exc:
            failure = exc
            receipt = exc.receipt
            break
        assert bytes(sink.buffer) == ref[:sink.confirmed]

    assert failure is not None
    assert sink.failed is True
    assert controller.failed is True
    assert controller.finished is False
    # Only the confirmed prefix was delivered, byte-for-byte, and the batch is
    # never reported as a whole success.
    assert sink.confirmed == fail_offset
    assert bytes(sink.buffer) == ref[:fail_offset]
    assert [index for index, _, _ in receipt['documents']] == [0]
    assert receipt['in_flight_document'] == doc1_end
    assert receipt['failed'] is True
    assert receipt['finished'] is False
    with pytest.raises(DeliveryFailure):
        controller.drive()


def test_zero_acceptance_does_not_drain_the_input_iterator():
    class AlwaysZero:
        def __init__(self):
            self.buffer = bytearray()
            self.calls = 0

        def write(self, data):
            self.calls += 1
            return 0

    sink = AlwaysZero()
    source = CountingIterator(DOCUMENTS)
    controller = safe_stream_dump_all(source, sink, window=8, **OPTIONS)

    first = controller.drive()
    pulled = source.pulled
    for _ in range(5):
        receipt = controller.drive()
        assert receipt['paused'] is True
        assert source.pulled == pulled
    assert bytes(sink.buffer) == b''
    assert first['confirmed_bytes'] == 0


def test_unconfirmed_window_is_bounded_and_document_is_not_buffered_whole():
    # A large single document must be emitted incrementally: the unconfirmed
    # buffer stays near the window rather than holding the whole document.
    large = {'item%04d' % i: 'value number %d' % i for i in range(500)}
    window = 32

    class PerCall:
        def __init__(self, per):
            self.per = per
            self.buffer = bytearray()

        def write(self, data):
            accepted = min(self.per, len(data))
            self.buffer.extend(data[:accepted])
            return accepted

    sink = PerCall(2)
    controller = safe_stream_dump_all(
            CountingIterator([large]), sink, window=window,
            encoding=ENCODING)
    peak = 0
    receipt = controller.drive()
    while not controller.finished:
        peak = max(peak, receipt['unconfirmed_bytes'])
        receipt = controller.drive()

    reference = yaml.safe_dump_all([large], encoding=ENCODING)
    assert bytes(sink.buffer) == reference
    assert len(reference) > window * 100  # the document really is large
    assert peak < window * 4              # bounded by the window, not the doc
    assert peak < len(reference) * 0.02


def test_invalid_sink_byte_count_raises_and_stream_emit_wraps_events():
    class BadSink:
        def write(self, data):
            return len(data) + 1

    dumper = yaml.SafeDumper(io.BytesIO(), encoding=ENCODING)
    dumper.attach_sink(BadSink())
    with pytest.raises(EmitterError):
        dumper.drive(iter([yaml_events.StreamStartEvent(encoding=ENCODING)]))

    # Build one deterministic event sequence, then prove that the sink-driven
    # emitter produces byte-identical output to the legacy direct-stream
    # emitter for the same events and options.
    source_text = yaml.safe_dump_all(DOCUMENTS, allow_unicode=True,
            sort_keys=True, explicit_end=True)
    parsed = list(yaml.parse(io.StringIO(source_text)))
    events = [yaml_events.StreamStartEvent(encoding=ENCODING)]
    events.extend(parsed[1:-1])
    events.append(yaml_events.StreamEndEvent())

    reference = io.BytesIO()
    legacy = yaml.SafeDumper(reference, encoding=ENCODING, allow_unicode=True)
    for event in events:
        legacy.emit(event)
    legacy.dispose()
    ref = reference.getvalue()

    sink = FullSink()
    controller = stream_emit(iter(events), sink, window=8,
            encoding=ENCODING, allow_unicode=True)
    while not controller.finished:
        controller.drive()
    assert bytes(sink.buffer) == ref

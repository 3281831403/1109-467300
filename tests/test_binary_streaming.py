"""Tests for field-gated, streaming ``!!binary`` attachment hand-off."""

import base64
import hashlib
import io

import pytest

import yaml
from yaml.binary import (
    AcceptedAttachment,
    Base64AttachmentSink,
    Base64StreamError,
    SourceLocation,
)


class ChunkedReader(io.RawIOBase):
    """File-like source that hands out only a few bytes per ``read``."""

    def __init__(self, text, chunk_size):
        self._buffer = text.encode('utf-8')
        self._chunk_size = chunk_size
        self._position = 0

    def readable(self):
        return True

    def read(self, size=-1):
        if self._position >= len(self._buffer):
            return b''
        size = self._chunk_size if size is None or size < 0 else min(
                size, self._chunk_size)
        end = min(self._position + size, len(self._buffer))
        chunk = self._buffer[self._position:end]
        self._position = end
        return chunk


class RecordingSink(Base64AttachmentSink):
    """Sink double that records peak retained buffering and lifecycle calls."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.peak_buffered = 0
        self.peak_pending = 0
        self.peak_text = 0
        self.write_calls = 0
        self.accept_calls = 0
        self.discard_calls = 0
        self.artifacts = []

    def receive_text(self, text, mark=None):
        self.peak_text = max(self.peak_text, len(text))
        return super().receive_text(text, mark)

    def prepare(self):
        artifact = io.BytesIO()
        self.artifacts.append(artifact)
        return artifact

    def write_artifact(self, data):
        self.peak_buffered = max(self.peak_buffered, len(self._out))
        self.peak_pending = max(self.peak_pending, len(self._pending))
        self.write_calls += 1
        super().write_artifact(data)

    def accept_artifact(self):
        self.accept_calls += 1
        return super().accept_artifact()

    def abandon_artifact(self):
        self.discard_calls += 1
        super().abandon_artifact()


def make_sink(flush_size=256):
    return RecordingSink(flush_size=flush_size)


def fold_base64(payload, width, style, indent=2):
    encoded = base64.b64encode(payload).decode('ascii')
    lines = [encoded[i:i + width]
            for i in range(0, len(encoded), width)]
    pad = ' ' * indent
    header = '!!binary %s\n' % style
    return header + ''.join(pad + line + '\n' for line in lines)


def literal_document(payload, key='payload', width=7):
    return ('before: 1\n'
            '%s: ' % key) + fold_base64(payload, width, '|') + \
            'after: 2\n'


def folded_document(payload, key='payload', width=5):
    return ('title: 标题\n'
            '%s: ' % key) + fold_base64(payload, width, '>') + \
            'tail: 结束\n'


def expected(payload):
    return len(payload), hashlib.sha256(payload).hexdigest()


@pytest.mark.parametrize('style,builder', [
    ('|', literal_document),
    ('>', folded_document),
])
def test_streamed_attachment_matches_original_bytes(style, builder):
    payload = bytes(range(256)) * 30
    document = builder(payload)

    data, attachments = yaml.safe_load_attachments(
            io.StringIO(document), {('payload',): make_sink})

    assert len(attachments) == 1
    attachment = attachments[0]
    assert isinstance(attachment, AcceptedAttachment)
    assert isinstance(data['payload'], AcceptedAttachment)
    assert data['payload'] is attachment

    want_length, want_hash = expected(payload)
    assert attachment.length == want_length
    assert attachment.sha256 == want_hash
    assert attachment.artifact.getvalue() == payload
    # Ordinary fields before and after the scalar stay in the same document.
    assert data['before'] == 1 if style == '|' else data['title'] == '标题'
    assert data['after'] == 2 if style == '|' else data['tail'] == '结束'


def test_ordinal_order_and_hashes_reflect_encounter_sequence():
    first = b'first attachment ' * 10
    second = b'second attachment, somewhat longer ' * 20
    document = (
            'name: 名称\n'
            'first: ' + fold_base64(first, 6, '|') +
            'middle: ok\n'
            'second: ' + fold_base64(second, 9, '>') +
            'last: true\n')

    data, attachments = yaml.safe_load_attachments(
            io.StringIO(document),
            {('first',): make_sink, ('second',): make_sink})

    assert [a.ordinal for a in attachments] == [0, 1]
    assert [a.path for a in attachments] == [('first',), ('second',)]
    assert attachments[0].sha256 == hashlib.sha256(first).hexdigest()
    assert attachments[1].sha256 == hashlib.sha256(second).hexdigest()
    assert attachments[0].artifact.getvalue() == first
    assert attachments[1].artifact.getvalue() == second
    assert data['middle'] == 'ok' and data['last'] is True


def test_quad_crosses_lines_and_read_chunks_with_split_padding():
    # Width 3 guarantees a four-character base64 group spans two source lines;
    # a one-byte reader guarantees every group, including the final padded
    # group, spans multiple read chunks.
    payload = bytes(range(250)) * 40
    document = literal_document(payload, width=3)

    data, attachments = yaml.safe_load_attachments(
            ChunkedReader(document, 1), {('payload',): make_sink})

    attachment = attachments[0]
    want_length, want_hash = expected(payload)
    assert attachment.length == want_length
    assert attachment.sha256 == want_hash
    assert attachment.artifact.getvalue() == payload
    assert data['after'] == 2


def test_bad_character_reports_source_range_and_discards_staging():
    # A legal quad on the last content line followed by an illegal '@'.
    document = 'p: !!binary |\n  QUJD\n  REV@\nq: 1\n'
    sink = make_sink()

    with pytest.raises(Base64StreamError) as excinfo:
        yaml.safe_load_attachments(
                io.StringIO(document), {('p',): lambda: sink})

    error = excinfo.value
    rng = error.source_range
    assert document[rng.start.index:rng.end.index] == '@'
    assert (rng.start.line, rng.start.column) == (3, 6)
    assert (rng.end.line, rng.end.column) == (3, 7)
    assert rng.start.index < rng.end.index
    # The staging artifact was abandoned, never accepted.
    assert sink.accept_calls == 0
    assert sink.discard_calls == 1


def test_incomplete_tail_group_reports_group_range_and_discards_staging():
    # Valid body followed by a dangling two-character group on the final line.
    document = 'p: !!binary |\n  QUJD\n  RE\nq: 1\n'
    sink = make_sink()

    with pytest.raises(Base64StreamError) as excinfo:
        yaml.safe_load_attachments(
                io.StringIO(document), {('p',): lambda: sink})

    error = excinfo.value
    rng = error.source_range
    assert document[rng.start.index:rng.end.index] == 'RE'
    assert (rng.start.line, rng.start.column) == (3, 3)
    assert (rng.end.line, rng.end.column) == (3, 5)
    assert sink.accept_calls == 0
    assert sink.discard_calls == 1


def test_source_range_locates_error_after_multibyte_prefix():
    document = '名称: 值\n附件: !!binary |\n  QUJD\n  REV@\n尾部: 1\n'
    with pytest.raises(Base64StreamError) as excinfo:
        yaml.safe_load_attachments(
                io.StringIO(document),
                {('附件',): lambda: make_sink()})
    rng = excinfo.value.source_range
    assert document[rng.start.index:rng.end.index] == '@'
    assert rng.start.line == 4


def test_extra_space_does_not_grow_with_attachment_size():
    flush_size = 256
    small = b'abc'
    large = bytes(range(256)) * 200  # ~50 KiB decoded

    small_sink = RecordingSink(flush_size=flush_size)
    yaml.safe_load_attachments(
            io.StringIO(literal_document(small, width=5)),
            {('payload',): lambda: small_sink})

    large_sink = RecordingSink(flush_size=flush_size)
    _, large_attachments = yaml.safe_load_attachments(
            ChunkedReader(literal_document(large, width=5), 7),
            {('payload',): lambda: large_sink})

    assert large_attachments[0].artifact.getvalue() == large
    # The decoded chunk buffer is bounded by the flush size plus at most one
    # three-byte base64 group, however large the attachment is.
    assert large_sink.peak_buffered <= flush_size + 3
    assert large_sink.peak_pending <= 4
    assert large_sink.peak_buffered < len(large)
    # Both stay in the same bounded regime; the large one does not scale.
    assert large_sink.peak_buffered <= small_sink.peak_buffered + flush_size + 3


def test_single_very_long_line_is_forwarded_in_bounded_chunks():
    from yaml.scanner import _BINARY_STREAM_CHUNK

    payload = bytes((i * 7) % 256 for i in range(20000))
    encoded = base64.b64encode(payload).decode('ascii')
    # One unbroken content line, far longer than the streaming chunk size.
    document = 'p: !!binary |\n  ' + encoded + '\nq: 1\n'

    sink = RecordingSink(flush_size=128)
    _, attachments = yaml.safe_load_attachments(
            io.StringIO(document), {('p',): lambda: sink})

    assert attachments[0].artifact.getvalue() == payload
    assert sink.peak_text <= _BINARY_STREAM_CHUNK
    assert sink.peak_text < len(encoded)


def test_unenabled_safe_loader_returns_bytes():
    document = 'p: !!binary |\n  SGVsbG8=\nq: 1\n'
    result = yaml.safe_load(document)
    assert result['p'] == b'Hello'
    assert isinstance(result['p'], bytes)
    assert result['q'] == 1


def test_unselected_binary_field_keeps_bytes_type():
    document = ('a: !!binary |\n  SGVsbG8=\n'
                'b: !!binary |\n  V29ybGQ=\n')
    data, attachments = yaml.safe_load_attachments(
            io.StringIO(document), {('b',): make_sink})
    assert data['a'] == b'Hello'
    assert isinstance(data['a'], bytes)
    assert isinstance(data['b'], AcceptedAttachment)
    assert len(attachments) == 1


def test_selected_flow_scalar_falls_back_to_bytes():
    document = 'p: !!binary "SGVsbG8="\nq: 1\n'
    sink = make_sink()
    data, attachments = yaml.safe_load_attachments(
            io.StringIO(document), {('p',): lambda: sink})
    assert data['p'] == b'Hello'
    assert isinstance(data['p'], bytes)
    assert attachments == []
    assert sink.accept_calls == 0


def test_nested_sequence_path_with_non_ascii_keys():
    document = (
            '元数据: 1\n'
            'items:\n'
            '  - 名称: 第一个\n'
            '    blob: !!binary |\n'
            '      SGVsbG8=\n'
            '  - blob: !!binary |\n'
            '      V29ybGQ=\n'
            '尾: z\n')
    data, attachments = yaml.safe_load_attachments(
            io.StringIO(document),
            {('items', 0, 'blob'): make_sink})
    assert isinstance(data['items'][0]['blob'], AcceptedAttachment)
    assert data['items'][1]['blob'] == b'World'
    assert attachments[0].path == ('items', 0, 'blob')
    assert data['尾'] == 'z'


def test_safe_load_attachments_all_yields_per_document_artifacts():
    payload = b'doc two payload'
    documents = (
            'one: 1\n---\n'
            'two: ' + fold_base64(payload, 4, '|') + 'end: 9\n')
    results = list(yaml.safe_load_attachments_all(
            io.StringIO(documents), {('two',): make_sink}))
    assert len(results) == 2
    first_data, first_atts = results[0]
    second_data, second_atts = results[1]
    assert first_data == {'one': 1} and first_atts == []
    assert second_data['end'] == 9
    assert second_atts[0].artifact.getvalue() == payload


def test_empty_attachment_still_publishes_accepted_artifact():
    document = 'p: !!binary |\nq: 1\n'
    data, attachments = yaml.safe_load_attachments(
            io.StringIO(document), {('p',): make_sink})
    attachment = attachments[0]
    assert attachment.length == 0
    assert attachment.sha256 == hashlib.sha256(b'').hexdigest()
    assert attachment.artifact.getvalue() == b''
    assert data['q'] == 1


def test_source_location_uses_one_based_lines_and_columns():
    loc = SourceLocation.from_mark(type('MarkStub', (), {
        'index': 4, 'line': 2, 'column': 5})())
    assert (loc.index, loc.line, loc.column) == (4, 3, 6)


def test_failed_stream_does_not_publish_attachment_but_document_intact_after():
    # A second, valid attachment still streams after the first one fails, and
    # the failed staging area never appears among accepted attachments.
    good = b'good payload'
    document = (
            'bad: !!binary |\n  QUJD\n  REV@\n'
            'good: ' + fold_base64(good, 5, '|') + 'done: 3\n')
    sinks = []

    def factory():
        sink = make_sink()
        sinks.append(sink)
        return sink

    with pytest.raises(Base64StreamError):
        yaml.safe_load_attachments(
                io.StringIO(document),
                {('bad',): factory, ('good',): factory})

    assert all(not sink.accept_calls for sink in sinks)
    assert any(sink.discard_calls for sink in sinks)

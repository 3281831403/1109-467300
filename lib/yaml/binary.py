"""Field-gated, constant-memory hand-off for embedded ``!!binary`` attachments.

The ordinary :class:`yaml.SafeLoader` path constructs a ``!!binary`` scalar by
keeping the whole base64 text in the node and then materializing the complete
decoded value, so a single attachment larger than the available memory makes
loading impossible and a corrupt tail only produces an error without a location
that can be traced back to the source.

This module streams a selected block ``!!binary`` scalar straight into an
artifact the caller can prepare and abandon:

* base64 characters are decoded a four-character group at a time,
* decoded bytes are written in bounded chunks,
* a content hash is accumulated incrementally,
* every decoded character remembers its position in the *original* source, so a
  bad character or an incomplete tail group reports a source range,
* the staging artifact is only published as an accepted attachment once the
  whole scalar validates.

The selection is explicit per field and everything here is opt-in; a loader
that does not arm a sink keeps the historical in-memory ``bytes`` behaviour.
"""

__all__ = [
    'BINARY_TAG',
    'SourceLocation',
    'SourceRange',
    'Base64StreamError',
    'AcceptedAttachment',
    'Base64AttachmentSink',
    'SafeAttachmentLoader',
    'safe_load_attachments',
    'safe_load_attachments_all',
]

import base64
import binascii
import hashlib
import os

from .loader import SafeLoader
from .nodes import ScalarNode

BINARY_TAG = 'tag:yaml.org,2002:binary'

# Marker stored on a streamed scalar node; the real payload never resides in
# the node value.
_STREAMED_BINARY_VALUE = '<yaml !!binary streamed attachment>'

_B64_ALPHABET = frozenset(
        'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/')
_PADDING = '='
# Separators a block scalar can produce between base64 characters.
_LINE_BREAKS = '\r\n\x85\u2028\u2029'
_WHITESPACE = frozenset(' \t\x0b\x0c' + _LINE_BREAKS)


class SourceLocation:
    """A position in the original YAML source.

    ``line`` and ``column`` are 1-based to match the convention used by
    :class:`yaml.Mark` in error messages, while ``index`` is the 0-based
    character offset into the source.
    """

    __slots__ = ('index', 'line', 'column')

    def __init__(self, index, line, column):
        self.index = index
        self.line = line
        self.column = column

    @classmethod
    def from_mark(cls, mark):
        return cls(mark.index, mark.line + 1, mark.column + 1)

    def __repr__(self):
        return 'SourceLocation(index=%d, line=%d, column=%d)' % (
                self.index, self.line, self.column)


class SourceRange:
    """A half-open ``[start, end)`` range in the original YAML source."""

    __slots__ = ('start', 'end')

    def __init__(self, start, end):
        self.start = start
        self.end = end

    def __repr__(self):
        return 'SourceRange(start=%r, end=%r)' % (self.start, self.end)


class Base64StreamError(Exception):
    """Raised while streaming a ``!!binary`` scalar.

    Carries a :class:`SourceRange` pointing back at the offending source text
    so an on-call engineer can locate the problem without re-reading the whole
    attachment.
    """

    def __init__(self, message, source_range):
        super().__init__(message)
        self.source_range = source_range

    def __str__(self):
        rng = self.source_range
        return '%s (source line %d column %d through line %d column %d, ' \
                'offsets %d..%d)' % (
                        super().__str__(),
                        rng.start.line, rng.start.column,
                        rng.end.line, rng.end.column,
                        rng.start.index, rng.end.index)


class AcceptedAttachment:
    """A fully validated attachment published after a successful stream."""

    __slots__ = ('path', 'ordinal', 'artifact', 'length', 'sha256',
            'start_mark', 'end_mark')

    def __init__(self, path, ordinal, artifact, length, sha256,
            start_mark=None, end_mark=None):
        # The field path (tuple of mapping keys / sequence indices) of the
        # scalar in the document.
        self.path = path
        # 0-based order in which attachments were encountered in the stream.
        self.ordinal = ordinal
        # The accepted artifact returned by the sink (open file object, ...).
        self.artifact = artifact
        self.length = length
        self.sha256 = sha256
        self.start_mark = start_mark
        self.end_mark = end_mark

    def __repr__(self):
        return ('AcceptedAttachment(path=%r, ordinal=%d, length=%d, '
                'sha256=%r)') % (self.path, self.ordinal, self.length,
                        self.sha256)


class Base64AttachmentSink:
    """Incremental base64 decoder bound to one staging artifact.

    A sink handles exactly one scalar. The scanner feeds it the logical scalar
    text through :meth:`receive_text`; decoded bytes are flushed in bounded
    chunks and the artifact is either abandoned on failure or published through
    :meth:`finish` on success.

    Subclasses (or test doubles) may override :meth:`prepare`,
    :meth:`write_artifact`, :meth:`accept_artifact` and
    :meth:`abandon_artifact` to redirect the payload or observe buffering.
    """

    def __init__(self, path=None, ordinal=0, *, open_artifact=None,
            discard_artifact=None, flush_size=64 * 1024):
        self.path = path
        self.ordinal = ordinal
        self._open_artifact = open_artifact
        self._discard_artifact = discard_artifact
        self._flush_size = max(1, int(flush_size))

        # Bounded decoding state: at most three pending base64 characters plus
        # a fixed-size output buffer, independent of the attachment size.
        self._pending = []
        self._group_start_loc = None
        self._terminated = False
        self._out = bytearray()
        self._hasher = hashlib.sha256()
        self._length = 0
        self._artifact = None
        self._opened = False
        self._finished = False
        self._abandoned = False

        # Running position in the original source.
        self._loc = SourceLocation(0, 1, 1)
        self._start_mark = None
        self._end_mark = None
        self._claimed = False

    #-- artifact seams -----------------------------------------------------

    def prepare(self):
        """Return a writable binary stream used as the staging artifact."""
        if self._open_artifact is not None:
            return self._open_artifact()
        import tempfile
        return tempfile.TemporaryFile(mode='w+b')

    def write_artifact(self, data):
        """Write a bounded chunk of decoded bytes to the staging artifact."""
        self._artifact.write(data)

    def accept_artifact(self):
        """Flush and return the artifact after a successful validation.

        The artifact is left open and ownership is transferred to the caller.
        """
        artifact = self._artifact
        if hasattr(artifact, 'flush'):
            artifact.flush()
        return artifact

    def abandon_artifact(self):
        """Discard the staging artifact after a failure."""
        artifact = self._artifact
        if artifact is None:
            return
        if self._discard_artifact is not None:
            self._discard_artifact(artifact)
            return
        try:
            if hasattr(artifact, 'close'):
                artifact.close()
        finally:
            name = getattr(artifact, 'name', None)
            if isinstance(name, str) and os.path.exists(name):
                try:
                    os.unlink(name)
                except OSError:
                    pass

    #-- scanner interface --------------------------------------------------

    def scalar_value(self):
        """The placeholder stored in the scalar node (never the payload)."""
        return _STREAMED_BINARY_VALUE

    def receive_text(self, text, mark=None):
        """Feed one logical chunk of scalar text.

        ``mark`` is the :class:`yaml.Mark` at the first character of the chunk
        when the chunk is a source content line; separator chunks omit it. The
        running source position is advanced for every character so a later
        failure can report its exact origin.
        """
        if mark is not None:
            self._loc = SourceLocation.from_mark(mark)
            if self._start_mark is None:
                self._start_mark = mark
        for char in text:
            loc = SourceLocation(self._loc.index, self._loc.line,
                    self._loc.column)
            self._advance(char)
            if char in _WHITESPACE:
                continue
            self._feed_character(char, loc)
        if mark is not None:
            self._end_mark = mark

    def claim(self):
        """Mark this sink as the consumer of an actual block scalar."""
        self._claimed = True

    def is_claimed(self):
        return self._claimed

    def _advance(self, char):
        loc = self._loc
        loc.index += 1
        if char in _LINE_BREAKS:
            loc.line += 1
            loc.column = 1
        else:
            loc.column += 1

    #-- decoding state machine ---------------------------------------------

    def _feed_character(self, char, loc):
        if self._terminated:
            self._fail('base64 data %r found after completed padding'
                    % char, loc, loc)
        if char != _PADDING and char not in _B64_ALPHABET:
            self._fail('invalid base64 character %r' % char, loc, loc)
        if not self._pending:
            self._group_start_loc = loc
        self._pending.append((char, loc))
        if len(self._pending) == 4:
            self._complete_group()

    def _complete_group(self):
        chars = ''.join(char for char, _loc in self._pending)
        group_end = self._pending[-1][1]
        core = chars.rstrip(_PADDING)
        pad_count = len(chars) - len(core)
        # Only ABC=, AB== and an unpadded group are well formed.
        if pad_count > 2 or len(core) < 2:
            self._fail('malformed base64 padding in group %r' % chars,
                    self._group_start_loc, group_end)
        try:
            decoded = base64.b64decode(chars.encode('ascii'), validate=True)
        except (binascii.Error, ValueError) as exc:
            self._fail('failed to decode base64 group %r: %s' % (chars, exc),
                    self._group_start_loc, group_end)
        self._emit(decoded)
        self._pending = []
        self._group_start_loc = None
        if pad_count:
            self._terminated = True

    def _emit(self, decoded):
        if not decoded:
            return
        if not self._opened:
            self._artifact = self.prepare()
            self._opened = True
        self._length += len(decoded)
        self._hasher.update(decoded)
        self._out.extend(decoded)
        if len(self._out) >= self._flush_size:
            self._flush()

    def _flush(self):
        if self._out:
            self.write_artifact(bytes(self._out))
            self._out.clear()

    def _fail(self, message, start_loc, end_loc):
        # Build an exclusive end position; offending base64 characters are
        # never line breaks, so advancing one column covers the final char.
        end = SourceLocation(end_loc.index + 1, end_loc.line,
                end_loc.column + 1)
        self.abandon()
        raise Base64StreamError(message, SourceRange(start_loc, end))

    def abandon(self):
        """Abandon the stream and discard any staged bytes."""
        if not self._abandoned:
            self._abandoned = True
            self.abandon_artifact()

    def is_done(self):
        return self._finished or self._abandoned

    def finish(self):
        """Validate the tail and publish an :class:`AcceptedAttachment`."""
        if self._finished:
            raise RuntimeError('attachment sink finished more than once')
        self._finished = True
        if self._pending:
            chars = ''.join(char for char, _loc in self._pending)
            group_end = self._pending[-1][1]
            self._fail('incomplete trailing base64 group %r' % chars,
                    self._group_start_loc, group_end)
        self._flush()
        if not self._opened:
            # Empty attachment: still prepare an artifact so callers receive a
            # uniform, accepted object.
            self._artifact = self.prepare()
            self._opened = True
        artifact = self.accept_artifact()
        return AcceptedAttachment(
                path=self.path,
                ordinal=self.ordinal,
                artifact=artifact,
                length=self._length,
                sha256=self._hasher.hexdigest(),
                start_mark=self._start_mark,
                end_mark=self._end_mark)


class _AttachmentConstructorMixin:
    """Return accepted attachments instead of re-decoding streamed nodes."""

    def construct_yaml_binary(self, node):
        result = getattr(node, 'binary_result', None)
        if result is not None:
            return result
        return super().construct_yaml_binary(node)


class SafeAttachmentLoader(_AttachmentConstructorMixin, SafeLoader):
    """SafeLoader with explicit per-field binary attachment streaming.

    ``binary_fields`` maps a field path tuple (mapping keys and sequence
    indices from the document root) to a zero-argument sink factory returning a
    fresh :class:`Base64AttachmentSink`. Fields not listed keep the normal
    in-memory ``bytes`` behaviour.
    """

    def __init__(self, stream, binary_fields=None):
        super().__init__(stream)
        self._binary_fields = dict(binary_fields or {})
        self._path = ()
        self._ordinal = 0
        self.binary_stream = None
        self.attachments = []

    def _new_sink(self, path):
        factory = self._binary_fields[path]
        sink = factory()
        sink.path = path
        sink.ordinal = self._ordinal
        self._ordinal += 1
        return sink

    def compose_node(self, parent, index):
        saved_path = self._path
        step = None
        if isinstance(index, int) and not isinstance(index, bool):
            step = index
        elif isinstance(index, ScalarNode):
            step = index.value
        if step is not None:
            self._path = saved_path + (step,)

        sink = None
        if step is not None and self._path in self._binary_fields:
            sink = self._new_sink(self._path)
            self.binary_stream = sink
        try:
            node = super().compose_node(parent, index)
            if sink is not None and sink.is_claimed():
                self._accept_sink(sink, node)
        finally:
            if sink is not None and not sink.is_done():
                sink.abandon()
            self.binary_stream = None
            self._path = saved_path
        return node

    def _accept_sink(self, sink, node):
        if not isinstance(node, ScalarNode) or node.tag != BINARY_TAG:
            sink.abandon()
            return
        attachment = sink.finish()
        attachment.start_mark = node.start_mark
        attachment.end_mark = node.end_mark
        node.binary_result = attachment
        self.attachments.append(attachment)


SafeAttachmentLoader.add_constructor(
        BINARY_TAG, _AttachmentConstructorMixin.construct_yaml_binary)



def safe_load_attachments(stream, binary_fields, Loader=SafeAttachmentLoader):
    """Load the first document, streaming selected binary fields.

    Returns a ``(data, attachments)`` pair where ``data`` is the normally
    constructed document (selected binary fields hold
    :class:`AcceptedAttachment` objects) and ``attachments`` lists every
    accepted attachment in encounter order.
    """
    loader = Loader(stream, binary_fields=binary_fields)
    try:
        data = loader.get_single_data()
        return data, list(loader.attachments)
    finally:
        loader.dispose()


def safe_load_attachments_all(stream, binary_fields,
        Loader=SafeAttachmentLoader):
    """Yield ``(data, attachments)`` for every document in the stream."""
    loader = Loader(stream, binary_fields=binary_fields)
    try:
        while loader.check_data():
            before = len(loader.attachments)
            data = loader.get_data()
            yield data, list(loader.attachments[before:])
    finally:
        loader.dispose()

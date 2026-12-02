"""
Incremental, forward-only conversion of an XML document into EBML.

Unlike `ebmlite.util.xml2ebml()`, which parses an entire XML document into a
tree and seeks back in the output to fill in master-element sizes, this module
consumes XML as it arrives (e.g. from a socket) and only ever writes forward.

Each complete top-level ("root") element is treated as a self-contained
recording package. A package is held in memory until its closing XML tag is
seen; only then is it validated and written to the output stream, so a package
that cannot be encoded (for example, one whose payload does not fit in its
size descriptor) never contributes a byte to the output. Already-delivered
packages are not retained, so memory use is bounded by the contents of the
single package currently being assembled, not by the whole document.
"""
__all__ = ['ElementSizeOverflowError', 'StreamXml2Ebml', 'streamXml2ebml']

from pathlib import Path
from typing import BinaryIO, List, Optional, Union
from xml.etree import ElementTree as ET

from . import core
from . import encoding
from .util import (_resolveElementClass, _resolveSizeLength,
                   _leafPayloadAndSize)


# ==============================================================================
# Errors
# ==============================================================================

class ElementSizeOverflowError(IOError):
    """ Raised when an element's encoded payload is too large to fit in the
        EBML size descriptor requested for it. The offending master package
        has not been written to the output stream.

        :ivar elementName: The XML/EBML name (tag) of the element whose size
            descriptor overflowed.
        :ivar elementId: The element's numeric EBML ID, or `None` if it could
            not be determined.
        :ivar sizeLength: The width, in bytes, of the size descriptor that
            could not hold the payload size.
        :ivar payloadSize: The actual payload size, in bytes, that had to be
            represented.
        :ivar maxSize: The largest payload size representable with
            `sizeLength` bytes.
        :ivar path: The names of the elements from the package root to the
            overflowing element, inclusive.
    """

    def __init__(self, elementName: str, elementId, sizeLength: int,
                 payloadSize: int, path: Optional[List[str]] = None):
        self.elementName = elementName
        self.elementId = elementId
        self.sizeLength = sizeLength
        self.payloadSize = payloadSize
        # An EBML size of n bytes stores 7*n bits; the all-ones value is
        # reserved for the 'unknown' size, leaving 2**(7*n) - 2 as the max.
        self.maxSize = (1 << (7 * sizeLength)) - 2
        self.path = list(path or [elementName])

        idText = "" if elementId is None else " (ID 0x%X)" % elementId
        location = "/".join(self.path)
        message = (
            "EBML element %r%s in package %s has a payload of %d bytes, which "
            "does not fit in its %d-byte size descriptor (maximum %d bytes)"
            % (elementName, idText, location, payloadSize, sizeLength,
               self.maxSize))
        super().__init__(message)


# ==============================================================================
# Internal bookkeeping
# ==============================================================================

class _MasterFrame:
    """ Accumulator for one EBML element while its XML is being received.

        :ivar cls: The resolved EBML `Element` subclass.
        :ivar encId: The element's encoded EBML ID.
        :ivar name: The element's XML name (for error reporting).
        :ivar sizeLength: The width of the element's EBML size descriptor.
        :ivar isMaster: Whether the element is a master (container) element.
        :ivar discarded: Set when the package containing this frame has
            failed; its bytes must never reach the output.
        :ivar payload: The encoded EBML bytes of a master's children.
        :ivar xmlEl: Lightweight stand-in for the source XML element, holding
            the attributes and text needed to encode a leaf element.
    """
    __slots__ = ("cls", "encId", "name", "sizeLength", "isMaster",
                 "discarded", "payload", "xmlEl")

    def __init__(self, cls, encId: bytes, name: str, sizeLength: int,
                 isMaster: bool, xmlEl: "_AttrElement"):
        self.cls = cls
        self.encId = encId
        self.name = name
        self.sizeLength = sizeLength
        self.isMaster = isMaster
        self.discarded = False
        self.payload = bytearray()
        self.xmlEl = xmlEl


class _AttrElement:
    """ Minimal stand-in for an `xml.etree.ElementTree.Element`, exposing the
        tag/attributes/text the shared encoders need, without building a DOM.
    """
    __slots__ = ("tag", "attrib", "text")

    def __init__(self, tag, attrib):
        self.tag = tag
        self.attrib = dict(attrib)
        self.text = ""

    def get(self, key, default=None):
        return self.attrib.get(key, default)


# ==============================================================================
# Streaming converter
# ==============================================================================

class StreamXml2Ebml:
    """ Incrementally convert a stream of XML into EBML, writing one complete
        top-level package at a time to a forward-only output stream.

        Use :meth:`feed` to hand over XML fragments as they arrive and call
        :meth:`close` once the full document has been supplied. Malformed XML
        is reported via the standard `xml.etree.ElementTree.ParseError`; an
        element whose payload overflows its size descriptor raises
        `ElementSizeOverflowError`. In that case the whole package is
        discarded (none of its bytes are written) and, once its remaining
        closing tags have been consumed, conversion of later packages can
        continue.

        :param ebmlFile: An open, writable binary stream. It is never seeked.
        :param schema: The EBML schema to use.
        :param sizeLength: The default width, in bytes, of each element's size
            descriptor. An XML ``sizeLength`` attribute overrides this for
            that element, matching `ebmlite.util.xml2ebml()`.
        :param headers: If `True`, write the standard ``EBML`` header element
            before the first package, unless the document supplies one.
        :param unknown: If `True`, unregistered element names are permitted
            provided they carry a numeric ``id`` attribute.
    """

    def __init__(self,
                 ebmlFile: BinaryIO,
                 schema: core.Schema,
                 sizeLength: Optional[int] = None,
                 headers: bool = True,
                 unknown: bool = True):
        if not isinstance(schema, core.Schema):
            schema = core.loadSchema(schema)
        if not hasattr(ebmlFile, "write"):
            raise TypeError("ebmlFile must be a writable binary stream")

        self.ebmlFile = ebmlFile
        self.schema = schema
        self.defaultSizeLength = sizeLength
        self.unknown = unknown

        #: The number of EBML bytes written to the output stream so far.
        self.bytesWritten = 0
        #: The number of complete top-level packages written.
        self.packagesWritten = 0

        self._stack = []       # Open _MasterFrames, outermost first
        self._depth = 0        # XML nesting depth, including any document tag
        self._wrapperTag = None  # Document-level tag whose children are packages
        self._closed = False
        self._pendingError = None  # Error captured inside a parser callback
        self._wantHeaders = headers and 'EBML' in schema
        self._parser = ET.XMLParser(target=self)

    # -- XMLParser target interface -----------------------------------------

    def start(self, tag, attrs):
        """ Called by the XML parser for each opening tag. """
        if self._closed:
            raise IOError("Cannot feed XML after the converter is closed")

        if self._depth == 0:
            self._startDocument(tag)

        self._depth += 1

        # A document wrapper contributes no EBML bytes itself.
        if self._wrapperTag is not None and self._depth == 1:
            return

        # Emit the standard EBML header before the first real element, but not
        # when the document supplies its own EBML element.
        if self._wantHeaders and not self._stack:
            if tag != 'EBML':
                self._write(self.schema.document.encodePayload(
                    self.schema.document._createHeaders()))
            self._wantHeaders = False

        xmlEl = _AttrElement(tag, attrs)
        cls, encId = _resolveElementClass(self.schema, xmlEl, self.unknown)
        isMaster = issubclass(cls, core.MasterElement)

        if isMaster:
            # Reproduce the seek-based writer's inheritance: a master uses its
            # parent master's resolved sizeLength unless it specifies its own;
            # a top-level master uses the converter's default (then 4 bytes).
            inherited = (self._stack[-1].sizeLength
                         if self._stack else self.defaultSizeLength)
            sl = _resolveSizeLength(xmlEl, inherited)
        else:
            # Leaves never inherit: an explicit sizeLength attribute only,
            # otherwise the minimum width needed for the payload is used.
            slAttr = xmlEl.get('sizeLength')
            sl = int(slAttr) if slAttr is not None else None

        self._stack.append(_MasterFrame(
            cls, encId, tag, sl, isMaster, xmlEl))

    def end(self, tag):
        """ Called by the XML parser for each closing tag. """
        self._depth -= 1

        if self._wrapperTag is not None and self._depth == 0:
            if tag != self._wrapperTag:
                raise ET.ParseError("mismatched document end tag: %r" % tag)
            self._wrapperTag = None
            return

        try:
            frame = self._stack.pop()
        except IndexError:
            # Malformed XML; the parser normally catches this first.
            raise ET.ParseError("mismatched end tag: %r" % tag)

        if frame.discarded:
            # The package this frame belongs to already failed; unwind without
            # writing or appending anything.
            return

        try:
            encoded = self._finishFrame(frame)
        except ElementSizeOverflowError as err:
            # Do not let the exception propagate through the XML parser: doing
            # so aborts it and prevents later packages from being parsed.
            # Capture it, discard the whole package, and re-raise once the
            # current feed has finished.
            self._discardPackage(frame)
            self._pendingError = err
            return

        if self._stack:
            self._stack[-1].payload.extend(encoded)
        else:
            self._emitPackage(frame, encoded)

    def data(self, data):
        """ Called by the XML parser for character data. Only leaf elements
            use text (binary payloads); it is buffered on the open frame.
        """
        if self._stack and data:
            self._stack[-1].xmlEl.text += data

    def close(self):
        """ Flush the underlying XML parser and verify all elements closed.
            Safe to call more than once. Any package error captured on the
            final parser events is raised here.
        """
        if self._closed:
            return
        self._closed = True
        self._parser.close()  # Re-enters this method; the guard above returns.
        if self._stack:
            raise IOError("Unterminated XML element(s) at end of document: %s"
                          % ", ".join(f.name for f in self._stack))
        self._raisePendingError()

    # -- Feeding -------------------------------------------------------------

    def feed(self, data: Union[bytes, bytearray, str]) -> int:
        """ Supply a fragment of the XML document. Returns the number of EBML
            bytes written to the output stream as a result of this call.

            The underlying parser can defer an end-tag event when a fragment
            happens to end exactly on the closing ``>``. It is flushed after
            every feed so a completed package is handed over immediately,
            without waiting for the next fragment or for the whole document.

            :raises ElementSizeOverflowError: if a package cannot be encoded.
                The package is discarded first, so none of its bytes reach the
                output and the converter remains usable for later packages.
        """
        if self._closed:
            raise IOError("Cannot feed XML after the converter is closed")
        before = self.bytesWritten
        if isinstance(data, str):
            data = data.encode('utf_8')
        self._parser.feed(data)
        self._flushParser()
        self._raisePendingError()
        return self.bytesWritten - before

    def _raisePendingError(self):
        """ Re-raise an error captured inside a parser callback. """
        err = self._pendingError
        if err is not None:
            self._pendingError = None
            raise err

    def _flushParser(self):
        """ Force out parser events deferred at a fragment boundary. No-op on
            Python builds whose `XMLParser` lacks `flush()` (older than 3.x),
            where the event will instead be delivered on the next feed.
        """
        flush = getattr(self._parser, "flush", None)
        if flush is not None:
            flush()

    # -- Internals -----------------------------------------------------------

    def _startDocument(self, tag):
        """ Handle the outermost XML element: either a document wrapper whose
            children are the packages, or the single package itself. This
            mirrors `ebmlite.util.xml2ebml()`.
        """
        documentName = self.schema.document.__name__
        if tag == documentName:
            self._wrapperTag = tag
        elif tag in self.schema:
            self._wrapperTag = None
        else:
            raise NameError("XML element %s not an element or document in "
                            "schema %s (wrong schema)" % (tag, self.schema.name))

    def _finishFrame(self, frame: _MasterFrame) -> bytes:
        """ Produce the complete encoded bytes for a just-closed element,
            raising `ElementSizeOverflowError` if its size cannot be encoded.
        """
        if frame.isMaster:
            payload = bytes(frame.payload)
            self._checkSize(frame, len(payload), frame.sizeLength)
            return (frame.encId
                    + encoding.encodeSize(len(payload), frame.sizeLength)
                    + payload)

        # Leaf element: reuse the exact payload encoder the seek-based path
        # uses, so headers, size widths and payloads are byte-identical.
        payload, size, sl = _leafPayloadAndSize(frame.xmlEl, frame.cls)
        width = sl if sl is not None else encoding.getLength(size)
        self._checkSize(frame, size, width)
        return frame.encId + encoding.encodeSize(size, sl) + payload

    def _checkSize(self, frame: _MasterFrame, payloadSize: int,
                   sizeLength: int):
        """ Ensure `payloadSize` is representable in the size field.
        """
        maxSize = (1 << (7 * sizeLength)) - 2
        if payloadSize > maxSize:
            path = [f.name for f in self._stack] + [frame.name]
            raise ElementSizeOverflowError(
                frame.name, getattr(frame.cls, "id", None),
                sizeLength, payloadSize, path)

    def _discardPackage(self, failedFrame: _MasterFrame):
        """ Mark every frame of the package containing `failedFrame` as
            discarded, so the rest of its closing tags produce no output, and
            release the package's buffered bytes immediately.
        """
        failedFrame.discarded = True
        failedFrame.payload = bytearray()
        for frame in self._stack:
            frame.discarded = True
            frame.payload = bytearray()

    def _emitPackage(self, frame: _MasterFrame, encoded: bytes):
        """ Write a finished top-level package and release its storage. """
        self._write(encoded)
        self.packagesWritten += 1
        # Drop every reference to the package's payload bytes.
        frame.payload = bytearray()
        frame.xmlEl.text = ""

    def _write(self, data: bytes):
        self.ebmlFile.write(data)
        self.bytesWritten += len(data)


# ==============================================================================
# Convenience function
# ==============================================================================

def streamXml2ebml(xmlSource,
                   ebmlFile: BinaryIO,
                   schema: Union[str, Path, core.Schema],
                   sizeLength: Optional[int] = None,
                   headers: bool = True,
                   unknown: bool = True,
                   chunkSize: int = 1 << 16) -> int:
    """ Convert an XML source to EBML incrementally, without seeking in the
        output. See `StreamXml2Ebml` for semantics.

        :param xmlSource: Raw XML as `bytes`/`bytearray`, a filename, or an
            open binary/text file-like stream.
        :param ebmlFile: An open, writable binary stream.
        :param schema: The EBML schema, as a filename or `Schema` instance.
        :param sizeLength: Default size-descriptor width; per-element
            ``sizeLength`` XML attributes take precedence.
        :param headers: Whether to write the standard ``EBML`` header when
            the document does not include one.
        :param unknown: Whether unregistered, numeric-ID elements are allowed.
        :param chunkSize: Bytes read per iteration from file-like sources.
        :return: The number of EBML bytes written.
    """
    writer = StreamXml2Ebml(ebmlFile, schema, sizeLength=sizeLength,
                            headers=headers, unknown=unknown)
    try:
        if isinstance(xmlSource, (bytes, bytearray)):
            writer.feed(xmlSource)
        elif isinstance(xmlSource, (str, Path)):
            with open(xmlSource, 'rb') as f:
                _pump(f, writer, chunkSize)
        else:
            _pump(xmlSource, writer, chunkSize)
    finally:
        writer.close()
    return writer.bytesWritten


def _pump(stream, writer: StreamXml2Ebml, chunkSize: int):
    """ Feed a file-like XML source to a writer in fixed-size chunks. """
    while True:
        chunk = stream.read(chunkSize)
        if not chunk:
            break
        if isinstance(chunk, str):
            chunk = chunk.encode('utf_8')
        writer.feed(chunk)

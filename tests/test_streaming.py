"""
Tests for the incremental, forward-only XML -> EBML converter in
`ebmlite.streaming`.

The reference output in every byte-comparison is produced by the existing
seek-based converter (`ebmlite.util.xml2ebml` / `xmlElement2ebml`): given the
same XML and schema, a successful package must have identical element headers,
explicit size-descriptor widths and payloads.
"""
import base64
import unittest
from io import BytesIO

from ebmlite import core, util
from ebmlite.streaming import (StreamXml2Ebml, ElementSizeOverflowError,
                               streamXml2ebml)


SCHEMA_XML = """<?xml version="1.0"?>
<Schema>
    <MasterElement name="Recorder" id="0x5200">
        <MasterElement name="Block" id="0x5210">
            <UIntegerElement name="Sample" id="0x5211" multiple="1"/>
            <FloatElement name="Gain" id="0x5213"/>
            <StringElement name="Tag" id="0x5214"/>
            <BinaryElement name="Blob" id="0x5212"/>
        </MasterElement>
        <UIntegerElement name="Temp" id="0x5215"/>
        <UIntegerElement name="Fixed" id="0x5216" length="4"/>
    </MasterElement>
</Schema>
"""


class ForwardOnlyStream(BytesIO):
    """ A writable binary stream that forbids every operation a forward-only
        device (e.g. a socket wrapper) cannot provide.
    """

    def seek(self, *args, **kwargs):
        raise AssertionError("streaming converter must not seek")

    def tell(self):
        raise AssertionError("streaming converter must not tell")

    def truncate(self, *args, **kwargs):
        raise AssertionError("streaming converter must not truncate")


def buildSchema():
    return core.parseSchema(SCHEMA_XML, name='streaming-test')


def wrap(schema, *packages):
    """ Wrap package XML fragments in the schema's document tag. """
    doc = schema.document.__name__
    body = b"".join(packages)
    return b"<" + doc.encode() + b">" + body + b"</" + doc.encode() + b">"


def referenceBytes(schema, data, headers=False):
    """ Output of the existing seek-based converter. """
    out = BytesIO()
    util.xml2ebml(BytesIO(data), out, schema, headers=headers)
    return out.getvalue()


def feedInChunks(writer, data, chunkSize):
    """ Feed `data` to a writer in fixed-size fragments. """
    for pos in range(0, len(data), chunkSize):
        writer.feed(data[pos:pos + chunkSize])


def retainedPayloadSize(writer):
    """ Total payload bytes currently buffered inside the converter. """
    return sum(len(frame.payload) for frame in writer._stack)


class TestStreamXml2Ebml(unittest.TestCase):

    def setUp(self):
        self.schema = buildSchema()
        # Package 1: nested masters, parent and child with their own explicit
        # sizeLength, plus an unregistered scalar addressed by numeric ID.
        self.package1 = (
            '<Recorder sizeLength="4">'
            '<Block sizeLength="2">'
            '<Sample value="1"/><Sample value="2"/>'
            '<Gain value="1.5"/><Tag value="abc"/>'
            '<Blob encoding="base64">%s</Blob>'
            '<Probe id="0x6001">Bw==</Probe>'
            '</Block>'
            '<Temp value="42"/><Fixed value="7"/>'
            '</Recorder>'
        ) % base64.b64encode(b"\x00\x01\x02\x03").decode()
        self.package1 = self.package1.encode()
        self.package2 = (
            '<Recorder sizeLength="4"><Block sizeLength="2">'
            '<Sample value="3"/></Block></Recorder>'
        ).encode()

    # -- Delivery semantics -------------------------------------------------

    def testPackageDeliveredBeforeNextArrives(self):
        """ A complete top-level package is handed over as soon as its XML is
            fully received, even when the next package has not started.
        """
        doc = b"<" + self.schema.document.__name__.encode() + b">"
        for chunkSize in (1, 3, 17):
            out = BytesIO()
            writer = StreamXml2Ebml(out, self.schema, headers=False)
            writer.feed(doc)
            feedInChunks(writer, self.package1, chunkSize)
            self.assertEqual(writer.packagesWritten, 1)
            self.assertTrue(out.getvalue())
            # The first package is independently openable with the schema.
            document = self.schema.loads(bytes(out.getvalue()))
            roots = list(document)
            self.assertEqual(len(roots), 1)
            self.assertEqual(roots[0].name, "Recorder")

    def testNoSeekOrTellOnOutput(self):
        """ Conversion works against a strictly forward-only output stream. """
        out = ForwardOnlyStream()
        writer = StreamXml2Ebml(out, self.schema, headers=False)
        writer.feed(wrap(self.schema, self.package1, self.package2))
        writer.close()
        expected = referenceBytes(
            self.schema, wrap(self.schema, self.package1, self.package2))
        self.assertEqual(out.getvalue(), expected)

    def testChunkedFeedsByteIdentical(self):
        """ Any fragment size, including one byte at a time, yields the same
            bytes as the seek-based converter.
        """
        data = wrap(self.schema, self.package1, self.package2)
        expected = referenceBytes(self.schema, data)
        for chunkSize in (1, 2, 5, 64, 4096):
            out = BytesIO()
            writer = StreamXml2Ebml(out, self.schema, headers=False)
            feedInChunks(writer, data, chunkSize)
            writer.close()
            self.assertEqual(out.getvalue(), expected,
                             "mismatch for chunk size %d" % chunkSize)

    def testSingleRootDocument(self):
        """ A document with a single top-level element (no document wrapper)
            is handled and matches the reference converter.
        """
        expected = referenceBytes(self.schema, self.package1)
        out = BytesIO()
        writer = StreamXml2Ebml(out, self.schema, headers=False)
        feedInChunks(writer, self.package1, 7)
        writer.close()
        self.assertEqual(out.getvalue(), expected)

    def testHeadersMatchReference(self):
        """ Auto-generated EBML headers match the seek-based converter. """
        expected = referenceBytes(self.schema, self.package1, headers=True)
        out = BytesIO()
        writer = StreamXml2Ebml(out, self.schema, headers=True)
        writer.feed(self.package1)
        writer.close()
        self.assertEqual(out.getvalue(), expected)

    # -- Structure and explicit widths --------------------------------------

    def testNestedSizeLengthsAndUnknownId(self):
        """ Parent/child sizeLength widths and numeric-ID unknown scalars are
            encoded exactly as the seek-based converter encodes them.
        """
        out = BytesIO()
        writer = StreamXml2Ebml(out, self.schema, headers=False)
        writer.feed(self.package1)
        writer.close()
        expected = referenceBytes(self.schema, self.package1)
        self.assertEqual(out.getvalue(), expected)

        # Verify the explicit widths survived: 4-byte Recorder size, 2-byte
        # Block size (prefix 0x40), and the unknown element's numeric ID.
        raw = out.getvalue()
        self.assertEqual(raw[0:2], b"\x52\x00")           # Recorder ID
        self.assertEqual(raw[2], 0x10)                    # 4-byte size prefix
        blockAt = raw.index(b"\x52\x10")
        self.assertEqual(raw[blockAt + 2] & 0xC0, 0x40)   # 2-byte size prefix
        unknown = [el for root in self.schema.loads(raw)
                   for el in util.flatiter(root)
                   if getattr(el, "id", None) == 0x6001]
        self.assertEqual(len(unknown), 1)
        self.assertEqual(bytes(unknown[0].value), b"\x07")

    # -- Overflow handling ---------------------------------------------------

    def _oversizedPackage(self, blockSizeLength):
        # A Block payload larger than a 1-byte size descriptor (max 126) but
        # legal in a 2-byte descriptor.
        blob = base64.b64encode(b"A" * 200).decode()
        return (
            '<Recorder sizeLength="4">'
            '<Block sizeLength="%d">'
            '<Sample value="9"/>'
            '<Blob encoding="base64">%s</Blob>'
            '</Block></Recorder>'
        ) % (blockSizeLength, blob)

    def testOverflowRejectsWholePackage(self):
        """ A package whose master size field overflows contributes no bytes;
            the error names the package, the element and the failing width,
            and later valid packages still convert.
        """
        bad = self._oversizedPackage(1).encode()
        good = self._oversizedPackage(2).encode()

        out = BytesIO()
        writer = StreamXml2Ebml(out, self.schema, headers=False)
        openDoc = b"<" + self.schema.document.__name__.encode() + b">"
        closeDoc = b"</" + self.schema.document.__name__.encode() + b">"
        writer.feed(openDoc)
        writer.feed(self.package1)
        self.assertEqual(writer.packagesWritten, 1)
        before = len(out.getvalue())

        # Keep consuming the failed package's remaining fragments.
        error = None
        for pos in range(0, len(bad), 13):
            try:
                writer.feed(bad[pos:pos + 13])
            except ElementSizeOverflowError as exc:
                error = exc
        self.assertIsInstance(error, ElementSizeOverflowError)
        self.assertEqual(error.elementName, "Block")
        self.assertEqual(error.elementId, 0x5210)
        self.assertEqual(error.sizeLength, 1)
        self.assertGreater(error.payloadSize, error.maxSize)
        self.assertEqual(error.path, ["Recorder", "Block"])

        # Nothing of the failed package (including its already-valid children)
        # reached the output, and its frames have unwound and been released.
        self.assertEqual(len(out.getvalue()), before)
        self.assertEqual(writer._stack, [])
        self.assertEqual(retainedPayloadSize(writer), 0)

        # A corrected package then matches the reference output exactly.
        writer.feed(good)
        writer.feed(closeDoc)
        writer.close()
        expected = referenceBytes(
            self.schema, wrap(self.schema, self.package1, good))
        self.assertEqual(out.getvalue(), expected)
        self.assertEqual(writer.packagesWritten, 2)

    def testLeafSizeLengthOverflow(self):
        """ An explicit, too-small sizeLength on a leaf element is reported
            with that element's width, and its package is discarded.
        """
        # 200-byte Blob forced into a 1-byte size field (max 126).
        blob = base64.b64encode(b"B" * 200).decode()
        bad = (
            '<Recorder sizeLength="4"><Block sizeLength="4">'
            '<Blob sizeLength="1" encoding="base64">%s</Blob>'
            '</Block></Recorder>' % blob
        ).encode()

        out = BytesIO()
        writer = StreamXml2Ebml(out, self.schema, headers=False)
        openDoc = b"<" + self.schema.document.__name__.encode() + b">"
        closeDoc = b"</" + self.schema.document.__name__.encode() + b">"
        writer.feed(openDoc)
        with self.assertRaises(ElementSizeOverflowError) as context:
            writer.feed(bad)
        error = context.exception
        self.assertEqual(error.elementName, "Blob")
        self.assertEqual(error.sizeLength, 1)
        self.assertEqual(error.path, ["Recorder", "Block", "Blob"])
        self.assertEqual(out.getvalue(), b"")
        # The failed package has fully unwound and been released.
        self.assertEqual(writer._stack, [])

        # A corrected package then converts normally.
        writer.feed(self.package2)
        writer.feed(closeDoc)
        writer.close()
        self.assertEqual(out.getvalue(), referenceBytes(self.schema,
                                                         self.package2))

    # -- Memory bounds -------------------------------------------------------

    def testMemoryDoesNotGrowWithCompletedPackages(self):
        """ Buffered state is bounded by the single in-progress package;
            delivered packages leave no payload bytes behind.
        """
        out = BytesIO()
        writer = StreamXml2Ebml(out, self.schema, headers=False)
        bigBlob = base64.b64encode(b"X" * 4096).decode()
        bigPackage = (
            '<Recorder sizeLength="4"><Block sizeLength="4">'
            '<Blob encoding="base64">%s</Blob></Block></Recorder>' % bigBlob
        ).encode()

        writer.feed(b"<" + self.schema.document.__name__.encode() + b">")
        for _ in range(5):
            writer.feed(bigPackage)
            self.assertEqual(writer._stack, [])
            self.assertEqual(retainedPayloadSize(writer), 0)
        writer.feed(b"</" + self.schema.document.__name__.encode() + b">")
        writer.close()
        # Output accumulates all five packages; the converter retained none.
        self.assertEqual(writer.packagesWritten, 5)
        self.assertEqual(len(out.getvalue()),
                         5 * len(referenceBytes(self.schema, bigPackage)))

    # -- Convenience wrapper and errors --------------------------------------

    def testStreamFunctionFromBytesAndStream(self):
        data = wrap(self.schema, self.package1, self.package2)
        expected = referenceBytes(self.schema, data)

        out1 = BytesIO()
        written = streamXml2ebml(BytesIO(data), out1, self.schema,
                                 headers=False, chunkSize=23)
        self.assertEqual(out1.getvalue(), expected)
        self.assertEqual(written, len(expected))

        out2 = BytesIO()
        streamXml2ebml(data, out2, self.schema, headers=False)
        self.assertEqual(out2.getvalue(), expected)

    def testMalformedXmlRaises(self):
        from xml.etree import ElementTree as ET
        writer = StreamXml2Ebml(BytesIO(), self.schema, headers=False)
        with self.assertRaises(ET.ParseError):
            writer.feed(b"<Recorder><Block></Recorder>")

    def testUnknownNameWithoutIdRaises(self):
        writer = StreamXml2Ebml(BytesIO(), self.schema, headers=False,
                                unknown=False)
        with self.assertRaises(NameError):
            writer.feed(b'<Recorder><Mystery value="1"/></Recorder>')


if __name__ == "__main__":
    unittest.main()

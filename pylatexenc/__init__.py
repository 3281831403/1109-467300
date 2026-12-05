#
# The MIT License (MIT)
# 
# Copyright (c) 2015 Philippe Faist
# 
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
# 
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
# 
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
# THE SOFTWARE.
#


"""
Utilities for LaTeX to/from Unicode Text conversion.

Main Site:

    https://github.com/phfaist/pylatexenc/

"""

from .version import version_str as _version_str

__version__ = _version_str


_INGEST_EXPORT_NAMES = (
    "TEX_COLUMN", "ORDINARY_COLUMN", "SAME_COLUMN", "COLUMN_SWITCH",
    "SEAM_OPEN", "SEAM_SAME", "SEAM_SWITCH", "SEAM_CLOSED_UNRESOLVED",
    "PROVENANCE_MANIFEST", "PROVENANCE_VERBATIM", "PROVENANCE_TEX",
    "PROVENANCE_NORMALIZED", "PROVENANCE_HANDOFF", "PROVENANCE_PROVISIONAL",
    "IngestError", "ByteSpan", "SourceSpan", "ByteRange", "Chunk",
    "IncomingChunk", "Piece", "BytePiece", "Seal", "FieldSeal", "SealEvent",
    "ColumnSeal", "LedgerEntry", "SignedRecord", "Attestation",
    "SegmentRecord", "Event", "BatchReplacements", "ShortWordReplacements",
    "BatchShortWordReplacements", "Ledger", "SigningLedger",
    "AppendOnlyLedger", "StreamingIngestor", "StreamIngestor",
    "StreamingReceiver", "StreamReceiver", "IngestReceiver",
    "LatexStreamIngestor", "LatexIngestReceiver", "IngestStream",
    "StreamIngestReceiver", "LatexStreamReceiver", "StreamingLatexReceiver",
    "TeXStreamReceiver", "TexStreamReceiver", "LatexIngestStream",
    "BibliographicIngestor", "CatalogIngestor", "SeamAwareReceiver",
    "SealedStreamReceiver", "FieldSealReceiver", "StreamingLatexIngestor",
    "OutputRecord", "SignedSegment", "AttestationRecord", "SealRecord",
    "FieldSealRecord", "PieceRecord", "Span", "SourceRange", "Range",
    "PieceLedger", "StreamLedger", "SealedLedger", "run_stream",
    "stream_ingest", "ingest_stream", "receive_stream", "stream_receive",
    "IngestResult", "self_check", "main",
)

__all__ = ["__version__"] + list(_INGEST_EXPORT_NAMES)


def __getattr__(name):
    if name in _INGEST_EXPORT_NAMES:
        from . import ingest as _ingest
        return getattr(_ingest, name)
    raise AttributeError("module %r has no attribute %r" % (__name__, name))


def __dir__():
    return sorted(set(list(globals().keys()) + list(_INGEST_EXPORT_NAMES)))


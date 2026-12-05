"""Digest helpers and the two forensic hash bases used by receipts.

Two hash bases are kept strictly separate:

* ``content`` — the bytes a client gets after removing the MIME transfer
  encoding, i.e. :meth:`email.message.Message.get_payload` with
  ``decode=True``. Two transmissions of the same file are identical here even
  when their wire encodings differ.
* ``representation`` — the exact encoded body bytes that were transmitted,
  read straight from the original ``.eml`` without re-encoding (see
  :mod:`audit.wire`). Gateway line re-folding changes this digest while
  leaving the content digest untouched.

RFC references: RFC 2045 section 6.7 (base64 line breaks are a transport
artifact, not part of the decoded data); RFC 2046 section 5.1.1 (the CRLF
before a boundary delimiter belongs to the delimiter line).
"""

import hashlib

CONTENT = "content"
REPRESENTATION = "representation"


def sha256_hex(data):
    """Return the lowercase hex SHA-256 digest of a byte string.

    Args:
        data (bytes): bytes to hash.

    Returns:
        str: 64-character lowercase hexadecimal digest.
    """
    return hashlib.sha256(data).hexdigest()


def fingerprint(content_bytes, representation_bytes):
    """Compute both digest bases for one attachment occurrence.

    Args:
        content_bytes (bytes): transfer-decoded file bytes.
        representation_bytes (bytes): exact on-wire encoded body bytes.

    Returns:
        dict: ``content`` and ``representation`` SHA-256 hex digests.
    """
    return {
        CONTENT: sha256_hex(content_bytes),
        REPRESENTATION: sha256_hex(representation_bytes),
    }

"""Faithful MIME wire extraction for the inventory notice audit.

The Python ``email`` package (and therefore ``mail-parser``) normalizes a
part's body: :meth:`email.message.Message.get_payload` strips the
terminating CRLF and :meth:`as_bytes` re-folds base64 to 76 columns.
Neither representation is the bytes the gateway actually transmitted, so a
representation digest must be computed from the original file octets.

This module walks the raw bytes of an ``.eml`` file using only the
boundary delimiters declared on the wire.  It never re-encodes a payload.
The structural result is cross-checked against ``mail-parser`` in
:mod:`audit.index_mail`, which is also where the decoded (content) bytes
come from.

RFC references: RFC 2045 section 6 (transfer encodings), RFC 2046 section 5.1
(multipart boundary delimiters) and section 5.2.1 (message/rfc822).
"""

import re

CRLF = b"\r\n"
HEADER_BODY_SEP = b"\r\n\r\n"


def _split_header_body(block):
    """Split a MIME entity block into header bytes and body bytes.

    Args:
        block (bytes): raw bytes of one MIME entity, headers then body.

    Returns:
        tuple[bytes, bytes]: the header block and the body block. A bodyless
        entity returns an empty body.
    """
    sep = block.find(HEADER_BODY_SEP)
    if sep < 0:
        return block, b""
    return block[:sep], block[sep + len(HEADER_BODY_SEP):]


def _header_value(header_bytes, name):
    """Read an un-folded header value from a raw header block by name.

    Args:
        header_bytes (bytes): raw header section of one entity.
        name (str): lower-cased header field name to look for.

    Returns:
        str | None: the unfolded, ASCII-decoded field value, or None.
    """
    pattern = re.compile(
        rb"(?im)^" + re.escape(name.encode("ascii")) + rb":\s*(.*?)\s*$"
    )
    match = pattern.search(header_bytes)
    if match is None:
        return None
    folded = match.group(1)
    unfolded = re.sub(rb"\r?\n[ \t]+", b" ", folded)
    return unfolded.decode("ascii", "surrogateescape")


def _content_type(header_bytes):
    """Return the declared Content-Type, lower-cased, or None."""
    value = _header_value(header_bytes, "content-type")
    if value is None:
        return None
    return value.split(";", 1)[0].strip().lower()


def _boundary(header_bytes):
    """Extract the multipart boundary parameter from Content-Type.

    Args:
        header_bytes (bytes): raw header section of a multipart entity.

    Returns:
        bytes | None: the boundary token without its ``--`` prefix.
    """
    value = _header_value(header_bytes, "content-type")
    if value is None:
        return None
    match = re.search(r'boundary="?([^";]+)"?', value)
    if match is None:
        return None
    return match.group(1).encode("ascii")


def _filename(header_bytes):
    """Extract the attachment filename from Content-Disposition/Type.

    Args:
        header_bytes (bytes): raw header section of a leaf entity.

    Returns:
        str | None: the declared filename, or None.
    """
    for header_name in ("content-disposition", "content-type"):
        value = _header_value(header_bytes, header_name)
        if value is None:
            continue
        match = re.search(r'filename="?([^";]+)"?', value)
        if match:
            return match.group(1)
    return None


def _multipart_children(body, boundary):
    """Split a multipart body into its raw child entity blocks.

    The CRLF immediately preceding a boundary delimiter belongs to that
    delimiter line (RFC 2046 section 5.1.1), not to the preceding part, so it
    is removed from the child block. Line breaks inside the part's own body
    are kept byte-for-byte.

    Args:
        body (bytes): raw multipart body, starting at the first boundary.
        boundary (bytes): boundary token declared in Content-Type.

    Returns:
        list[bytes]: raw bytes of each child entity, each including its own
        headers and body but excluding the surrounding boundary lines.
    """
    delimiter = b"--" + boundary
    marks = []
    cursor = 0
    while True:
        idx = body.find(delimiter, cursor)
        if idx < 0:
            break
        after = idx + len(delimiter)
        closing = body[after:after + 2] == b"--"
        marks.append((idx, closing))
        cursor = after + (2 if closing else 0)

    children = []
    for index, (start, closing) in enumerate(marks):
        if closing or index + 1 >= len(marks):
            break
        block_start = _skip_line_break(body, start + len(delimiter))
        block_end = marks[index + 1][0]
        if body[block_end - 2:block_end] == CRLF:
            block_end -= 2
        elif body[block_end - 1:block_end] == b"\n":
            block_end -= 1
        children.append(body[block_start:block_end])
    return children


def _skip_line_break(data, index):
    """Advance past a CRLF (or bare LF) following a boundary line."""
    if data[index:index + 2] == CRLF:
        return index + 2
    if data[index:index + 1] == b"\n":
        return index + 1
    return index


def walk_wire(entity_bytes, path="1"):
    """Recursively walk raw MIME bytes without re-encoding anything.

    Args:
        entity_bytes (bytes): raw bytes of a message or MIME entity.
        path (str): dotted 1-based MIME path of this entity.

    Yields:
        dict: one record per entity with its ``path``, content type,
        filename, raw ``headers``, exact on-wire ``body`` bytes and the
        full ``raw`` block. Container bodies are yielded as well so callers
        can prove a missing layer.
    """
    headers, body = _split_header_body(entity_bytes)
    ctype = _content_type(headers)
    record = {
        "path": path,
        "content_type": ctype,
        "filename": _filename(headers),
        "headers": headers,
        "body": body,
        "raw": entity_bytes,
    }
    yield record
    if ctype and ctype.startswith("multipart/"):
        boundary = _boundary(headers)
        if boundary is not None:
            for child_index, child in enumerate(
                _multipart_children(body, boundary), start=1
            ):
                yield from walk_wire(child, f"{path}.{child_index}")
    elif ctype == "message/rfc822":
        if body:
            embedded = body[:-2] if body.endswith(CRLF) else body
            yield from walk_wire(embedded, f"{path}.1")

"""Reopen original EML files with mail-parser and index each attachment.

For every attachment occurrence the index keeps:

* the original mail file and its RFC 5322 ``Message-ID``;
* its dotted MIME path (1-based, ``message/rfc822`` adds one level);
* the transfer-decoded file bytes (the "actual attachment");
* the exact on-wire encoded body bytes from :mod:`audit.wire`;
* both digest bases from :mod:`audit.hashing`.

The two extraction routes are cross-checked: the bytes mail-parser decodes
must equal an independent decode of the raw wire block, and mail-parser's own
undecoded payload must match the wire block apart from the boundary CRLF that
RFC 2046 assigns to the delimiter line. A disagreement raises rather than
silently indexing evidence that cannot be reconciled.

RFC references: RFC 2045 section 6 (transfer encoding), RFC 2046 sections 5.1
and 5.2.1 (multipart and message/rfc822 structure).
"""

import base64
from pathlib import Path

import mailparser

from audit.hashing import fingerprint
from audit.wire import walk_wire

CRLF = b"\r\n"


def _email_leaves(message, path="1", enclosing_message_id=None):
    """Yield (message_id, mime_path, leaf_part) for filename-bearing parts.

    The reported message id is the one carried by the RFC 5322 message that
    encloses the part, so an attachment nested in a ``message/rfc822`` is
    attributed to the inner Message-ID rather than the outer envelope.

    Args:
        message (email.message.Message): current MIME entity.
        path (str): dotted MIME path of this entity.
        enclosing_message_id (str | None): Message-ID of the enclosing
            message.

    Yields:
        tuple[str, str, email.message.Message]: enclosing Message-ID, path
        and leaf part.
    """
    content_type = message.get_content_type()
    if enclosing_message_id is None:
        enclosing_message_id = (message.get("message-id") or "").strip()
    if content_type == "message/rfc822":
        nested = message.get_payload()
        if nested:
            yield from _email_leaves(
                nested[0], f"{path}.1", nested[0].get("message-id", "").strip()
            )
        return
    if message.is_multipart():
        for index, child in enumerate(message.get_payload(), start=1):
            yield from _email_leaves(
                child, f"{path}.{index}", enclosing_message_id
            )
        return
    if message.get_filename():
        yield enclosing_message_id, path, message


def _strip_trailing_crlf(data):
    """Remove at most one trailing CRLF (or bare LF) from a byte string."""
    if data.endswith(CRLF):
        return data[:-2]
    if data.endswith(b"\n"):
        return data[:-1]
    return data


def _decode_wire(part, wire_body):
    """Independently decode a wire body using the part's transfer encoding.

    Args:
        part (email.message.Message): mail-parser's leaf part.
        wire_body (bytes): exact on-wire encoded body.

    Returns:
        bytes: transfer-decoded bytes from the wire block.
    """
    encoding = (part.get("content-transfer-encoding") or "").strip().lower()
    if encoding == "base64":
        clean = bytes(byte for byte in wire_body if byte not in (13, 10))
        return base64.b64decode(clean + b"=" * (-len(clean) % 4))
    if encoding == "quoted-printable":
        from quopri import decodestring

        return decodestring(wire_body)
    return wire_body


def index_mail(mail_path):
    """Index every attachment occurrence in one original EML file.

    Args:
        mail_path (str | Path): path to the original ``.eml`` file.

    Returns:
        dict: ``message_id``, ``source_file`` and an ``occurrences`` list.

    Raises:
        ValueError: if the mail-parser and raw-wire views cannot be
        reconciled for any attachment.
    """
    mail_path = Path(mail_path)
    raw = mail_path.read_bytes()
    parsed = mailparser.parse_from_file(mail_path)
    message_id = (parsed.message_id or "").strip()

    wire_by_path = {
        record["path"]: record
        for record in walk_wire(raw)
        if record["filename"]
    }
    occurrences = []
    for enclosing_id, path, part in _email_leaves(parsed.message):
        wire_record = wire_by_path.get(path)
        if wire_record is None:
            raise ValueError(
                f"{mail_path.name}:{path} missing on the wire view"
            )
        wire_body = wire_record["body"]

        content_bytes = part.get_payload(decode=True)
        wire_decoded = _decode_wire(part, wire_body)
        if content_bytes != wire_decoded:
            raise ValueError(
                f"{mail_path.name}:{path} mail-parser and wire decode differ"
            )

        undecoded = part.get_payload(decode=False)
        if isinstance(undecoded, str):
            undecoded = undecoded.encode()
        if _strip_trailing_crlf(undecoded) != _strip_trailing_crlf(wire_body):
            raise ValueError(
                f"{mail_path.name}:{path} wire representation disagrees "
                "with mail-parser's undecoded payload"
            )

        entity_offset = raw.index(wire_record["raw"])
        body_offset = (
            entity_offset + len(wire_record["headers"]) + len(CRLF) * 2
        )
        wire_lines = wire_body.splitlines()
        occurrences.append(
            {
                "message_id": enclosing_id,
                "filename": part.get_filename(),
                "mime_path": path,
                "content_type": part.get_content_type(),
                "transfer_encoding": (
                    part.get("content-transfer-encoding") or ""
                )
                .strip()
                .lower(),
                "content_bytes": content_bytes,
                "representation_bytes": wire_body,
                "wire_headers": wire_record["headers"],
                "encoding_location": {
                    "entity_offset": entity_offset,
                    "body_offset": body_offset,
                    "body_length": len(wire_body),
                    "line_count": len(wire_lines),
                    "max_line_width": max(
                        (len(line) for line in wire_lines), default=0
                    ),
                },
                "digests": fingerprint(content_bytes, wire_body),
            }
        )

    return {
        "message_id": message_id,
        "source_file": mail_path.name,
        "occurrences": occurrences,
    }


def index_all(mail_paths):
    """Index multiple mail files as distinct physical attachment occurrences.

    The same Message-ID can occur in several files (a separately registered
    return copy), and the same outer message can exist in complete and
    incomplete variants, so the physical key includes the source file.

    Args:
        mail_paths (Iterable[str | Path]): original EML file paths.

    Returns:
        list[dict]: every attachment occurrence across the files, each with
        ``source_file``, enclosing ``message_id``, ``mime_path``, bytes and
        both digests.
    """
    occurrences = []
    for mail_path in mail_paths:
        result = index_mail(mail_path)
        for occurrence in result["occurrences"]:
            occurrences.append(
                {**occurrence, "source_file": result["source_file"]}
            )
    return occurrences


def physical_key(occurrence):
    """Return the key identifying one physical attachment occurrence.

    Args:
        occurrence (dict): an indexed occurrence.

    Returns:
        tuple[str, str, str]: source file, enclosing Message-ID and path.
    """
    return (
        occurrence["source_file"],
        occurrence["message_id"],
        occurrence["mime_path"],
    )

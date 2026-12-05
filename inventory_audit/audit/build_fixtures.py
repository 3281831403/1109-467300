"""Build the inventory-notice EML fixtures, receipts and reference tables.

Everything is generated deterministically so a reviewer can reproduce every
byte and every digest. Three physical mail files are produced:

* ``relay_notice.eml`` - the outer relay envelope. It carries an outer
  ``stock.csv`` (base64 on a single 76-column line) and an embedded
  ``message/rfc822`` whose own ``stock.csv`` was re-folded by a gateway to
  narrow 12-column lines. Both decode to the identical CSV bytes.
* ``returned_origin.eml`` - the inner envelope re-registered on its own when
  the message was sent back. It keeps the original ``Message-ID`` but is a
  distinct transmission (different fold width, its own transit layer).
* ``relay_notice_incomplete.eml`` - the same outer envelope with the inner
  message/rfc822 layer removed, used to prove an unprovable candidate.

The two digest bases are written into receipts and tables by the builder so
they cannot be hand-typed into agreement.
"""

import base64
import json
from pathlib import Path

from audit.hashing import CONTENT, REPRESENTATION, sha256_hex

ROOT = Path(__file__).resolve().parents[1]

RELAY_ID = "<notice@relay.example>"
ORIGIN_ID = "<notice@origin.example>"

CSV_BYTES = (
    b"sku,warehouse,qty\r\n"
    b"SKU-001,WH-A,10\r\n"
    b"SKU-002,WH-A,7\r\n"
    b"SKU-003,WH-B,25\r\n"
)


def _fold_base64(data, width, eol=b"\r\n"):
    """Base64-encode bytes and fold the text at a fixed column width.

    Args:
        data (bytes): decoded payload.
        width (int): maximum line width in columns.
        eol (bytes): line ending to write.

    Returns:
        bytes: folded base64 text ending in the line ending.
    """
    encoded = base64.b64encode(data)
    lines = [encoded[i:i + width] for i in range(0, len(encoded), width)]
    return eol.join(lines) + eol


def _csv_part(boundary_index, encoded_body, extra_headers=b""):
    """Build one stock.csv attachment MIME part.

    Args:
        boundary_index (str): marker used only in comments, not boundaries.
        encoded_body (bytes): already transfer-encoded attachment body.
        extra_headers (bytes): optional additional header lines.

    Returns:
        bytes: the attachment part bytes.
    """
    return (
        b'Content-Type: text/csv; name="stock.csv"\r\n'
        b"Content-Transfer-Encoding: base64\r\n"
        b'Content-Disposition: attachment; filename="stock.csv"\r\n'
        + extra_headers
        + b"\r\n"
        + encoded_body
    )


def _inner_message(encoded_body):
    """Build the forwarded original (inner) message bytes.

    Args:
        encoded_body (bytes): gateway-refolded base64 attachment body.

    Returns:
        bytes: complete inner RFC 5322 message.
    """
    return (
        b"Message-ID: " + ORIGIN_ID.encode() + b"\r\n"
        b"Subject: Inventory stock notice (original)\r\n"
        b"Date: Mon, 30 Nov 2026 09:00:00 +0000\r\n"
        b"MIME-Version: 1.0\r\n"
        b'Content-Type: multipart/mixed; boundary="INNER"\r\n\r\n'
        b"--INNER\r\n"
        b"Content-Type: text/plain; charset=utf-8\r\n\r\n"
        b"Original stock notice, see stock.csv.\r\n"
        b"--INNER\r\n"
        + _csv_part("inner", encoded_body)
        + b"--INNER--\r\n"
    )


def build_relay_notice(outer_body, inner_body, include_inner=True):
    """Build the outer relay envelope.

    Args:
        outer_body (bytes): base64 body for the outer attachment.
        inner_body (bytes): gateway-refolded base64 body for the inner one.
        include_inner (bool): when False, omit message/rfc822 entirely.

    Returns:
        bytes: complete outer RFC 5322 message.
    """
    message = (
        b"Message-ID: " + RELAY_ID.encode() + b"\r\n"
        b"Subject: FW: Inventory stock notice\r\n"
        b"Date: Mon, 30 Nov 2026 10:30:00 +0000\r\n"
        b"MIME-Version: 1.0\r\n"
        b'Content-Type: multipart/mixed; boundary="OUTER"\r\n\r\n'
        b"--OUTER\r\n"
        b"Content-Type: text/plain; charset=utf-8\r\n\r\n"
        b"Forwarding the inventory notice for review.\r\n"
        b"--OUTER\r\n"
        + _csv_part("outer", outer_body)
    )
    if include_inner:
        message += (
            b"--OUTER\r\n"
            b"Content-Type: message/rfc822\r\n"
            b"Content-Disposition: inline\r\n\r\n"
            + _inner_message(inner_body)
            + b"\r\n"
        )
    message += b"--OUTER--\r\n"
    return message


def build_returned_origin(returned_body):
    """Build the standalone re-registered inner envelope.

    Args:
        returned_body (bytes): base64 body used on this transmission.

    Returns:
        bytes: complete RFC 5322 message reusing the origin Message-ID.
    """
    return (
        b"Message-ID: " + ORIGIN_ID.encode() + b"\r\n"
        b"Subject: Re: Inventory stock notice (returned copy)\r\n"
        b"Date: Tue, 01 Dec 2026 14:00:00 +0000\r\n"
        b"MIME-Version: 1.0\r\n"
        b'Content-Type: multipart/mixed; boundary="RETURN"\r\n\r\n'
        b"--RETURN\r\n"
        b"Content-Type: text/plain; charset=utf-8\r\n\r\n"
        b"Returning the original notice envelope separately.\r\n"
        b"--RETURN\r\n"
        + _csv_part("return", returned_body)
        + b"--RETURN--\r\n"
    )


def _write_json(path, payload):
    """Write JSON with stable formatting, creating parent directories."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n")


def build(output_root=ROOT):
    """Generate all fixture files, receipts and reference tables.

    Args:
        output_root (Path): directory under which ``mail``, ``receipts`` and
            ``tables`` are written. Defaults to the package root.

    Returns:
        dict: the concrete digest values used, for cross-checking.
    """
    mail_dir = Path(output_root) / "mail"
    receipt_dir = Path(output_root) / "receipts"
    table_dir = Path(output_root) / "tables"

    outer_wire = _fold_base64(CSV_BYTES, 76)
    inner_wire = _fold_base64(CSV_BYTES, 12)
    return_wire = _fold_base64(CSV_BYTES, 30)

    mail_dir.mkdir(parents=True, exist_ok=True)
    (mail_dir / "relay_notice.eml").write_bytes(
        build_relay_notice(outer_wire, inner_wire)
    )
    (mail_dir / "relay_notice_incomplete.eml").write_bytes(
        build_relay_notice(outer_wire, inner_wire, include_inner=False)
    )
    (mail_dir / "returned_origin.eml").write_bytes(
        build_returned_origin(return_wire)
    )

    content_digest = sha256_hex(CSV_BYTES)
    # The representation digest covers the encoded part body as carried on the
    # wire, excluding the CRLF that RFC 2046 section 5.1.1 assigns to the
    # following boundary delimiter. This is exactly what mail-parser's
    # get_payload(decode=False) returns, so a receipt can be re-checked both
    # against the raw bytes and the reopened parsed part.
    outer_rep = sha256_hex(outer_wire[:-2])
    inner_rep = sha256_hex(inner_wire[:-2])
    return_rep = sha256_hex(return_wire[:-2])

    relay_outer = {"message_id": RELAY_ID, "mime_path": "1.2"}
    relay_inner = {"message_id": ORIGIN_ID, "mime_path": "1.3.1.2"}
    returned = {"message_id": ORIGIN_ID, "mime_path": "1.2"}

    _write_json(
        table_dir / "message_registry.json",
        [
            {
                "message_id": RELAY_ID,
                "source_file": "relay_notice.eml",
                "layer": "outer-envelope",
                "note": "relay envelope that wraps the forwarded original",
            },
            {
                "message_id": ORIGIN_ID,
                "source_file": "relay_notice.eml",
                "layer": "embedded-message/rfc822",
                "mime_path": "1.3.1",
                "note": "original envelope nested inside the relay message",
            },
            {
                "message_id": ORIGIN_ID,
                "source_file": "returned_origin.eml",
                "layer": "standalone-return",
                "note": "same Message-ID, separately registered transit layer",
            },
        ],
    )

    _write_json(
        table_dir / "transit_relations.json",
        [
            {
                "from_message": ORIGIN_ID,
                "to_message": RELAY_ID,
                "relation": "forwarded-as-message/rfc822",
                "trusted": True,
                "attachment_layer": "1.3.1.2",
                "allows_reuse": False,
                "note": "outer and inner stock.csv decode to the same file "
                "but reuse across sign batches is not authorised",
            },
            {
                "from_message": ORIGIN_ID,
                "to_message": ORIGIN_ID,
                "relation": "separate-return-registration",
                "trusted": True,
                "source_file_to": "returned_origin.eml",
                "allows_reuse": False,
                "note": "same Message-ID does not carry a confirmed "
                "attachment onto a different transit layer",
            },
        ],
    )

    receipts = [
        {
            "receipt_id": "R-A1",
            "sign_batch": "A",
            "date": "2026-12-02",
            "filename": "stock.csv",
            "basis": CONTENT,
            "digest": content_digest,
            "mime_path": None,
        },
        {
            "receipt_id": "R-B1",
            "sign_batch": "B",
            "date": "2026-12-03",
            "filename": "stock.csv",
            "basis": CONTENT,
            "digest": content_digest,
            "mime_path": None,
        },
        {
            "receipt_id": "R-B2",
            "sign_batch": "B",
            "date": "2026-12-03",
            "filename": "stock.csv",
            "basis": REPRESENTATION,
            "digest": outer_rep,
            "mime_path": None,
        },
        {
            "receipt_id": "R-C1",
            "sign_batch": "C",
            "date": "2026-12-04",
            "filename": "stock.csv",
            "basis": REPRESENTATION,
            "digest": return_rep,
            "mime_path": None,
        },
        {
            "receipt_id": "R-D1",
            "sign_batch": "D",
            "date": "2026-12-05",
            "filename": "stock.csv",
            "basis": CONTENT,
            "digest": content_digest,
            "mime_path": None,
        },
    ]
    for receipt in receipts:
        _write_json(receipt_dir / f"{receipt['receipt_id']}.json", receipt)

    candidate_table = {
        "baseline": {
            "R-A1": [relay_outer, relay_inner],
            "R-B1": [relay_outer, relay_inner],
            "R-B2": [relay_outer, relay_inner],
            "R-C1": [returned],
            "R-D1": [
                {
                    "message_id": ORIGIN_ID,
                    "mime_path": "1.3.1.2",
                    "source_file": "relay_notice_incomplete.eml",
                }
            ],
        },
        "a_outer_only": {
            "R-A1": [
                {
                    "message_id": RELAY_ID,
                    "mime_path": "1.2",
                    "source_file": "relay_notice.eml",
                }
            ],
            "R-B1": [relay_outer, relay_inner],
            "R-B2": [relay_outer, relay_inner],
            "R-C1": [returned],
            "R-D1": [
                {
                    "message_id": ORIGIN_ID,
                    "mime_path": "1.3.1.2",
                    "source_file": "relay_notice_incomplete.eml",
                }
            ],
        },
    }
    _write_json(table_dir / "receipt_candidates.json", candidate_table)

    return {
        "content": content_digest,
        "outer_representation": outer_rep,
        "inner_representation": inner_rep,
        "return_representation": return_rep,
    }


if __name__ == "__main__":
    print(json.dumps(build(), indent=2))

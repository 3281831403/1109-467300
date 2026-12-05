"""Raw wire fidelity: representation bytes must never be re-encoded."""

import hashlib

from audit.build_fixtures import build
from audit.hashing import CONTENT, REPRESENTATION
from audit.index_mail import index_all, index_mail


def _fixture(tmp_path):
    """Build the deterministic fixture set in a temp directory."""
    build(tmp_path)
    return tmp_path


def test_outer_and_inner_decode_to_identical_content(tmp_path):
    root = _fixture(tmp_path)
    occurrences = index_all(sorted((root / "mail").glob("*.eml")))
    relay = [
        item
        for item in occurrences
        if item["source_file"] == "relay_notice.eml"
    ]
    assert len(relay) == 2
    content_digests = {item["digests"][CONTENT] for item in relay}
    assert len(content_digests) == 1
    assert relay[0]["content_bytes"] == relay[1]["content_bytes"]


def test_gateway_refolding_changes_only_representation(tmp_path):
    root = _fixture(tmp_path)
    relay = index_mail(root / "mail" / "relay_notice.eml")
    outer, inner = relay["occurrences"]

    assert outer["mime_path"] == "1.2"
    assert inner["mime_path"] == "1.3.1.2"
    assert (
        outer["digests"][REPRESENTATION]
        != inner["digests"][REPRESENTATION]
    )
    # The inner part is the gateway re-folded narrow representation.
    assert inner["encoding_location"]["max_line_width"] == 12
    # The outer part keeps the standard RFC 2045 76-column encoding, so it
    # uses fewer, wider lines than the re-folded inner representation.
    assert outer["encoding_location"]["max_line_width"] == 76
    assert outer["encoding_location"]["line_count"] < inner[
        "encoding_location"
    ]["line_count"]


def test_representation_matches_bytes_at_recorded_location(tmp_path):
    root = _fixture(tmp_path)
    mail_path = root / "mail" / "relay_notice.eml"
    raw = mail_path.read_bytes()
    for occurrence in index_mail(mail_path)["occurrences"]:
        location = occurrence["encoding_location"]
        start = location["body_offset"]
        end = start + location["body_length"]
        on_disk = raw[start:end]
        assert on_disk == occurrence["representation_bytes"]
        assert (
            hashlib.sha256(on_disk).hexdigest()
            == occurrence["digests"][REPRESENTATION]
        )


def test_same_message_id_keeps_distinct_transmission_digests(tmp_path):
    root = _fixture(tmp_path)
    occurrences = index_all(sorted((root / "mail").glob("*.eml")))
    origin = [
        item
        for item in occurrences
        if item["message_id"] == "<notice@origin.example>"
    ]
    source_files = {item["source_file"] for item in origin}
    assert source_files == {"relay_notice.eml", "returned_origin.eml"}
    representation_digests = {
        item["digests"][REPRESENTATION] for item in origin
    }
    assert len(representation_digests) == 2

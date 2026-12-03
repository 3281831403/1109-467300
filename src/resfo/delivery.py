"""
Delivery (交割) workflow alias module.

The factory handover implementation lives in :mod:`resfo.handover`; this
module re-exports the same public API under the ``delivery`` name for
callers that refer to the handover package as the delivery package.
"""

from __future__ import annotations

from resfo.handover import (
    CharCursor,
    DamageEvent,
    EffectiveLengthTable,
    HandoverCell,
    HandoverManifest,
    HandoverReader,
    HandoverRecord,
    HandoverVolume,
    LengthEntry,
    RecordAnchor,
    VerificationReport,
    build_verification_report,
    character_binary_array,
    character_member_bytes,
    format_handover_record,
    handover_to_unformatted_bytes,
    parse_handover,
    parse_handover_chunks,
    parse_handover_text,
    read_handover,
    read_length_table,
    read_manifest,
    recover_effective_value,
    recover_handover,
    reopen_and_verify,
    verify_delivery,
    verify_handover_file,
    verify_handover_text,
    write_handover,
    write_handover_text,
    write_length_table,
    write_manifest,
)

# Descriptive aliases for the delivery-domain vocabulary.
DeliveryCursor = CharCursor
DeliveryCell = HandoverCell
DeliveryRecord = HandoverRecord
DeliveryVolume = HandoverVolume
DeliveryDamageEvent = DamageEvent
DeliveryAnchor = RecordAnchor
DeliveryManifest = HandoverManifest
LengthTable = EffectiveLengthTable
LengthRow = LengthEntry
DeliveryVerificationReport = VerificationReport

read_delivery = read_handover
parse_delivery = parse_handover
parse_delivery_text = parse_handover_text
parse_delivery_chunks = parse_handover_chunks
write_delivery = write_handover
write_delivery_text = write_handover_text
verify_delivery_file = verify_handover_file
verify_delivery_text = verify_handover_text

__all__ = [
    "CharCursor",
    "HandoverReader",
    "DeliveryCursor",
    "HandoverCell",
    "DeliveryCell",
    "HandoverRecord",
    "DeliveryRecord",
    "HandoverVolume",
    "DeliveryVolume",
    "DamageEvent",
    "DeliveryDamageEvent",
    "RecordAnchor",
    "DeliveryAnchor",
    "HandoverManifest",
    "DeliveryManifest",
    "LengthEntry",
    "LengthRow",
    "EffectiveLengthTable",
    "LengthTable",
    "VerificationReport",
    "DeliveryVerificationReport",
    "build_verification_report",
    "character_member_bytes",
    "character_binary_array",
    "recover_effective_value",
    "parse_handover_text",
    "parse_handover_chunks",
    "parse_handover",
    "read_handover",
    "parse_delivery_text",
    "parse_delivery_chunks",
    "parse_delivery",
    "read_delivery",
    "format_handover_record",
    "write_handover_text",
    "write_handover",
    "write_delivery_text",
    "write_delivery",
    "write_length_table",
    "read_length_table",
    "write_manifest",
    "read_manifest",
    "verify_handover_text",
    "verify_handover_file",
    "verify_delivery",
    "verify_delivery_text",
    "verify_delivery_file",
    "reopen_and_verify",
    "recover_handover",
    "handover_to_unformatted_bytes",
]

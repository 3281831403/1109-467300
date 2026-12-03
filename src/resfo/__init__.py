from .errors import ResfoFieldError, ResfoParsingError, ResfoWriteError, SourcePosition
from .format import Format
from .handover import (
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
from .read import lazy_read, read
from .types import MESS, ArrayValue, MessType
from .version import __version__
from .write import write

# Delivery-domain aliases for the factory handover workflow.
LengthTable = EffectiveLengthTable
DeliveryManifest = HandoverManifest
DeliveryRecord = HandoverRecord
DeliveryVolume = HandoverVolume
read_delivery = read_handover
parse_delivery = parse_handover
parse_delivery_text = parse_handover_text
parse_delivery_chunks = parse_handover_chunks
write_delivery = write_handover
write_delivery_text = write_handover_text

__author__ = "Equinor"
__email__ = "fg_sib-scout@equinor.com"

__all__ = [
    "read",
    "lazy_read",
    "write",
    "Format",
    "MESS",
    "MessType",
    "ResfoParsingError",
    "ResfoWriteError",
    "ResfoFieldError",
    "SourcePosition",
    "ArrayValue",
    "__version__",
    # Factory handover convention
    "CharCursor",
    "HandoverReader",
    "HandoverCell",
    "HandoverRecord",
    "HandoverVolume",
    "DamageEvent",
    "RecordAnchor",
    "HandoverManifest",
    "LengthEntry",
    "EffectiveLengthTable",
    "VerificationReport",
    "character_member_bytes",
    "character_binary_array",
    "recover_effective_value",
    "parse_handover_text",
    "parse_handover_chunks",
    "parse_handover",
    "read_handover",
    "format_handover_record",
    "write_handover_text",
    "write_handover",
    "write_length_table",
    "read_length_table",
    "write_manifest",
    "read_manifest",
    "build_verification_report",
    "verify_handover_text",
    "verify_handover_file",
    "verify_delivery",
    "reopen_and_verify",
    "recover_handover",
    "handover_to_unformatted_bytes",
    # Delivery-domain aliases
    "LengthTable",
    "DeliveryManifest",
    "DeliveryRecord",
    "DeliveryVolume",
    "read_delivery",
    "parse_delivery",
    "parse_delivery_text",
    "parse_delivery_chunks",
    "write_delivery",
    "write_delivery_text",
]

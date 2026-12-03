"""
Formatted-layer alias for the factory handover workflow.

The implementation lives in :mod:`resfo.handover`; this module re-exports
it for callers that expect the handover support alongside the formatted
reader/writer modules.
"""

from __future__ import annotations

from resfo.handover import *  # noqa: F401,F403
from resfo.handover import (  # noqa: F401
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

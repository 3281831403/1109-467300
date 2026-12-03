"""
Transfer workflow alias module.

The factory handover / delivery implementation lives in
:mod:`resfo.handover` (with the :mod:`resfo.delivery` naming alias); this
module re-exports the same public API under the ``transfer`` name.
"""

from __future__ import annotations

from resfo.delivery import *  # noqa: F401,F403
from resfo.delivery import (
    CharCursor,
    DeliveryManifest,
    DeliveryRecord,
    DeliveryVolume,
    EffectiveLengthTable,
    HandoverManifest,
    HandoverReader,
    HandoverRecord,
    HandoverVolume,
    LengthTable,
    parse_delivery,
    parse_delivery_chunks,
    parse_delivery_text,
    read_delivery,
    recover_handover,
    reopen_and_verify,
    verify_delivery,
    write_delivery,
    write_delivery_text,
)

TransferReader = HandoverReader
TransferManifest = DeliveryManifest
LengthRegister = LengthTable

__all__ = [
    "CharCursor",
    "HandoverReader",
    "TransferReader",
    "HandoverManifest",
    "DeliveryManifest",
    "TransferManifest",
    "HandoverRecord",
    "DeliveryRecord",
    "HandoverVolume",
    "DeliveryVolume",
    "EffectiveLengthTable",
    "LengthTable",
    "LengthRegister",
    "read_delivery",
    "parse_delivery",
    "parse_delivery_text",
    "parse_delivery_chunks",
    "write_delivery",
    "write_delivery_text",
    "verify_delivery",
    "reopen_and_verify",
    "recover_handover",
]

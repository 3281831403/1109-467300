"""X12 return-to-original-field reconciliation layer.

Public entry points:

* :class:`~x12.reconcile.physical.PhysicalMessage` /
  :class:`~x12.reconcile.physical.PhysicalSegment` -- physical segment and
  empty-preserving component evidence;
* :class:`~x12.reconcile.approval.Approval` /
  :class:`~x12.reconcile.approval.ReturnNotice` -- approval sheets and return
  notices;
* :func:`~x12.reconcile.mapper.reconcile_case_dir` -- run the full
  per-return mapping, conflict detection and group recomputation.

The ordinary ``x12.parser.parse`` output is never replaced; it is run as a
baseline alongside the physical reconciliation layer.
"""

from x12.reconcile.approval import Approval, ReturnNotice, load_returns
from x12.reconcile.mapper import (
    CaseResult,
    Reconciler,
    reconcile_case_dir,
    write_json,
)
from x12.reconcile.physical import (
    ComponentSlot,
    PhysicalMessage,
    PhysicalSegment,
    Separators,
)

__all__ = [
    "Approval",
    "ReturnNotice",
    "load_returns",
    "CaseResult",
    "Reconciler",
    "reconcile_case_dir",
    "write_json",
    "ComponentSlot",
    "PhysicalMessage",
    "PhysicalSegment",
    "Separators",
]

"""Synthetic collection audit support for CDISC ODM study data.

The subpackage reconstructs, from the auditable objects of an ODM 1.3.2
document, which forms and fields a data-entry session could display at two
points of view:

* the *as-entered* view - what the controlling skip condition evaluated to
  with the values that were signed at collection time, and
* the *current-preview* view - what a fresh session would show after later
  corrections have been applied.

Nothing in this package mutates the source ODM objects.  The two public
entry points are :class:`~audit.engine.CollectionAuditor` (the reconstruction
engine) and :func:`~audit.engine.load_odm` (a read-only loader helper).
"""
from audit.engine import (
    AuditFinding,
    CollectionAuditor,
    DisplayStatus,
    Reconstruction,
    load_odm,
)

__all__ = [
    "AuditFinding",
    "CollectionAuditor",
    "DisplayStatus",
    "Reconstruction",
    "load_odm",
]

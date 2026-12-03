"""Three-valued logic and cell state for archive completeness checks.

The receiver distinguishes three states for every registered value:

* :data:`CellKind.ABSENT` -- the column/record was never read (the manual
  record does not contain the value).  A rule that depends on it can only be
  *pending input*.
* :data:`CellKind.NULL` -- an explicit null was received
  (``ItemData IsNull="Yes"`` in ODM XML/JSON, or JSON ``null``).  Equality
  against a concrete literal is definitively false; only an explicit
  ``is_null`` rule matches.
* :data:`CellKind.VALUE` -- a concrete value was received.  An empty string
  is a concrete (empty) value, distinct from an explicit null.

Rule results use Kleene's three-valued logic (:class:`Tri`): ``true``,
``false`` and ``unknown`` (pending).
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any, Optional


class Tri(str, Enum):
    """Three-valued truth value used by the safe rule evaluator."""

    TRUE = "true"
    FALSE = "false"
    UNKNOWN = "unknown"

    @property
    def is_true(self) -> bool:
        return self is Tri.TRUE

    @property
    def is_false(self) -> bool:
        return self is Tri.FALSE

    @property
    def is_unknown(self) -> bool:
        return self is Tri.UNKNOWN


def tri_not(value: Tri) -> Tri:
    """Kleene negation."""
    if value is Tri.TRUE:
        return Tri.FALSE
    if value is Tri.FALSE:
        return Tri.TRUE
    return Tri.UNKNOWN


def tri_and(*values: Tri) -> Tri:
    """Kleene conjunction: false wins, then unknown, then true."""
    result = Tri.TRUE
    for value in values:
        if value is Tri.FALSE:
            return Tri.FALSE
        if value is Tri.UNKNOWN:
            result = Tri.UNKNOWN
    return result


def tri_or(*values: Tri) -> Tri:
    """Kleene disjunction: true wins, then unknown, then false."""
    result = Tri.FALSE
    for value in values:
        if value is Tri.TRUE:
            return Tri.TRUE
        if value is Tri.UNKNOWN:
            result = Tri.UNKNOWN
    return result


class CellKind(str, Enum):
    """How a single field value was observed in a manual record."""

    ABSENT = "absent"
    NULL = "null"
    VALUE = "value"


@dataclass(frozen=True)
class Cell:
    """One observed field cell.

    ``value`` is the string value when :attr:`kind` is
    :data:`CellKind.VALUE` (including ``""`` for an explicitly empty cell).
    ``source_id`` names the record document/revision that supplied the cell
    after triple-keyed column replacement.
    """

    kind: CellKind
    value: Optional[str] = None
    source_id: Optional[str] = None
    raw: Any = None

    @classmethod
    def absent(cls, source_id: Optional[str] = None) -> "Cell":
        return cls(kind=CellKind.ABSENT, source_id=source_id)

    @classmethod
    def null(cls, source_id: Optional[str] = None, raw: Any = None) -> "Cell":
        return cls(kind=CellKind.NULL, value=None, source_id=source_id, raw=raw)

    @classmethod
    def from_value(cls, value: Any, source_id: Optional[str] = None, raw: Any = None) -> "Cell":
        if value is None:
            return cls.null(source_id=source_id, raw=raw)
        return cls(kind=CellKind.VALUE, value=str(value), source_id=source_id, raw=raw)

    @property
    def is_explicit_null(self) -> bool:
        return self.kind is CellKind.NULL

    @property
    def is_unread(self) -> bool:
        return self.kind is CellKind.ABSENT

    def to_public_dict(self) -> dict:
        return {"state": self.kind.value, "value": self.value}

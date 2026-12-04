"""Exceptions raised by yaml_include."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import PurePosixPath

__all__ = ["IncludeError", "IncludeCycleError", "IncludeSnapshotError"]


class IncludeError(Exception):
    """Base class for errors raised while expanding ``!inc`` include statements."""


class IncludeCycleError(IncludeError):
    """Raised when included files form a cycle through ``!inc`` statements.

    A file-include cycle is distinct from a YAML anchor cycle (``&anchor`` /
    ``*alias``): anchors only share an in-memory object and never open another
    file, so they are legal and are not reported here.

    Attributes:
        include_chain: The resolved file paths visited before the repeated file,
            ending with the repeated path that closes the cycle.
    """

    def __init__(self, include_chain: Sequence[str | PurePosixPath]):
        self.include_chain: list[str] = [str(p) for p in include_chain]
        super().__init__("cyclic file include detected: " + " -> ".join(self.include_chain))


class IncludeSnapshotError(IncludeError):
    """Raised when a snapshot expansion cannot be completed from one directory version.

    This happens when a file read during an expansion carries a different
    revision than the revision pinned for the snapshot. The partially expanded
    temporary object graph is discarded; the original lazy object graph (with
    its :class:`.Data` placeholders and YAML anchors) stays untouched and can be
    expanded again against a newer snapshot.

    Attributes:
        path: The included file whose revision changed mid-expansion.
        expected_revision: The revision pinned when the snapshot was opened.
        actual_revision: The revision observed when the file was read.
        include_chain: Resolved file paths from the snapshot root down to the
            file that detected the change.
    """

    def __init__(
        self,
        path: str | PurePosixPath,
        expected_revision: object,
        actual_revision: object,
        include_chain: Sequence[str | PurePosixPath] = (),
    ):
        self.path: str = str(path)
        self.expected_revision = expected_revision
        self.actual_revision = actual_revision
        self.include_chain: list[str] = [str(p) for p in include_chain]
        message = (
            f"directory revision changed while expanding includes: {self.path} "
            f"pinned at {expected_revision!r} but observed {actual_revision!r}"
        )
        if self.include_chain:
            message += " (include chain: " + " -> ".join([*self.include_chain, self.path]) + ")"
        super().__init__(message)

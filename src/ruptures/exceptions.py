"""The `ruptures.exceptions` module includes all custom warnings and error
classes used across ruptures."""

from typing import Optional

__all__ = [
    "BadSegmentationParameters",
    "NoJointSegmentation",
    "NotEnoughPoints",
]


class NotEnoughPoints(Exception):
    """Raise this exception when there is not enough point to calculate a cost
    function."""


class BadSegmentationParameters(Exception):
    """Raise this exception when a segmentation is not possible given the
    parameters."""


class NoJointSegmentation(BadSegmentationParameters):
    """Raised when no shared boundary set satisfies every constraint.

    It subclasses :class:`BadSegmentationParameters` so existing callers keep
    their usual exception handling.  The ``conflicts`` attribute is a list of
    dictionaries.  Each dictionary has at least a ``type`` and a human-readable
    ``message``; it names the concrete requirement that could not be met
    (upper count, a line's budget, a line's minimum segment length, or an empty
    shared candidate set).
    """

    def __init__(self, message: str, conflicts: Optional[list[dict]] = None) -> None:
        self.conflicts = list(conflicts or [])
        details = "; ".join(conflict["message"] for conflict in self.conflicts)
        if details:
            message = "{} {}".format(message.rstrip(), details)
        super().__init__(message)

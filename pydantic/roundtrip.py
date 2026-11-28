"""Public types for generator round-trip validation through `validate_call(roundtrip=True)`.

A cleaner hands readings to a warehouse one at a time. The warehouse confirms a
reading by sending the number of items it received, and the cleaner only asks the
device for the next reading once that confirmation has been validated.

`Rescan` is thrown into a generator to request a replacement reading without moving
the scanning position. The acknowledgement exception hierarchy reports problems that
are specific to asynchronous streams, where several warehouse tasks may wait on the
same confirmation identified by a reading occurrence and a request id.
"""

from __future__ import annotations

__all__ = (
    'Rescan',
    'AcknowledgementError',
    'AcknowledgementConflict',
    'StaleAcknowledgement',
    'StreamClosedError',
)


class Rescan(Exception):
    """Exception thrown into a round-trip generator to request the same reading again.

    The generator receives it through `Generator.throw` / `AsyncGenerator.athrow`, may
    catch it and re-yield a replacement reading, and the scanning position is not
    advanced. The replacement reading is validated like any other reading.
    """


class AcknowledgementError(ValueError):
    """Base class for errors reported when acknowledging an asynchronous reading."""


class AcknowledgementConflict(AcknowledgementError):
    """Raised when a request id is reused with a different acknowledged value.

    The original confirmation keeps driving the device; the conflicting call never
    reaches the device.
    """


class StaleAcknowledgement(AcknowledgementError):
    """Raised when an unknown request id acknowledges an occurrence already handed over."""


class StreamClosedError(AcknowledgementError):
    """Raised when a new confirmation is started after the stream began closing."""

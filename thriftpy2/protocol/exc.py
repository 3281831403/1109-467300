from ..thrift import TException


class TProtocolException(TException):
    """Custom Protocol Exception class"""

    UNKNOWN = 0
    INVALID_DATA = 1
    NEGATIVE_SIZE = 2
    SIZE_LIMIT = 3
    BAD_VERSION = 4

    def __init__(self, type=UNKNOWN, message=None):
        self.type = type
        self.message = message

    def __str__(self):
        if self.message:
            return self.message

        if self.type == self.UNKNOWN:
            return 'Unknown protocol exception'
        elif self.type == self.INVALID_DATA:
            return 'Invalid data'
        elif self.type == self.NEGATIVE_SIZE:
            return 'Negative size'
        elif self.type == self.SIZE_LIMIT:
            return 'Size limit'
        elif self.type == self.BAD_VERSION:
            return 'Bad version'
        else:
            return 'Default (unknown) TProtocolException'


class TMessageTruncatedException(TProtocolException):
    """Raised when an Apache JSON message ends before its array closes.

    ``start`` is the absolute byte offset of the truncated message inside the
    transport stream, not counting leading whitespace. Messages fully read
    before the truncated one remain valid.
    """

    def __init__(self, start, message=None):
        super().__init__(
            TProtocolException.INVALID_DATA,
            message or 'Apache JSON message was truncated before its '
                       'closing bracket')
        self.start = start

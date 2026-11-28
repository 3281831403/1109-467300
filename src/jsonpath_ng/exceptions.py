class JSONPathError(Exception):
    pass


class JsonPathLexerError(JSONPathError):
    pass


class JsonPathParserError(JSONPathError):
    pass


class PaginationError(JSONPathError, ValueError):
    """Base class for errors raised while paging through a JSONPath query."""


class ReceiptError(PaginationError):
    """A page receipt cannot be used to continue a query."""


class InvalidReceiptError(ReceiptError):
    """A page receipt is malformed or was written by an unsupported version."""


class SourceUnavailableError(ReceiptError):
    """The original JSON document cannot be opened."""


class SourceMismatchError(ReceiptError):
    """The JSON document does not belong to the receipt's source version."""


class QueryMismatchError(ReceiptError):
    """A receipt was created for a different JSONPath expression."""


class CursorMismatchError(ReceiptError):
    """The receipt's cursor does not fit the supplied document."""


SourceUnavailable = SourceUnavailableError
SourceMismatch = SourceMismatchError
QueryMismatch = QueryMismatchError
CursorMismatch = CursorMismatchError

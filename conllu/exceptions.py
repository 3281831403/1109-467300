class ParseException(Exception):
    pass


# Stable machine-readable reasons recorded on quarantined lines / column values.
REASON_INVALID_DECLARATION = "invalid_column_declaration"
REASON_WRONG_COLUMN_COUNT = "wrong_column_count"
REASON_EXTRA_COLUMNS = "extra_columns"
REASON_MISSING = "missing"
REASON_NOT_APPLICABLE = "not_applicable"


class InvalidColumns(ParseException):
    """A CoNLL-U Plus delivery segment declares columns that can't be used."""
    def __init__(self, reason: str, message: str):
        self.reason = reason
        super().__init__(message)


class InvalidLine(ParseException):
    """A token line doesn't match the columns of its delivery segment."""
    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(reason)

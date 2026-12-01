"""Domain errors for the nightly receipt validation batch."""
from pypyr.errors import Error


class ReceiptFormatError(Error):
    """The source receipt failed format validation and must be supplemented.

    This is the non-retryable 格式错误 that the child validation group raises
    on the first (bad) source file. It is the original rejection reason that
    must survive any failure-handler error nesting.
    """


class RetryableReceiptError(Error):
    """A temporary validation error that the retry decorator may retry."""


class SupplementTicketWriteError(Error):
    """The supplement-ticket (补件票) writing step itself failed."""

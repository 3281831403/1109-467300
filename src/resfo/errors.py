from dataclasses import dataclass
from typing import Optional


class ResfoParsingError(ValueError):
    """
    Indicates an error occurred during reading of an res file.
    """

    pass


class ResfoWriteError(ValueError):
    """
    Indicates an error occurred during writing of an res file.
    """

    pass


@dataclass(frozen=True)
class SourcePosition:
    """
    A position in a text volume.

    :param offset: Zero-based character offset from the start of the
        logical (chunk-concatenated) volume.
    :param line: One-based line number, when known.
    :param column: One-based column number, when known.
    """

    offset: int
    line: Optional[int] = None
    column: Optional[int] = None

    def __str__(self) -> str:
        parts = [f"offset={self.offset}"]
        if self.line is not None:
            parts.append(f"line={self.line}")
        if self.column is not None:
            parts.append(f"column={self.column}")
        return ", ".join(parts)


class ResfoFieldError(ResfoParsingError):
    """
    A malformed character field in a formatted handover volume.

    The error carries the operator-facing context required by the factory
    handover convention: the one-based record occurrence number, the
    one-based value (cell) index within that record and the source position
    of the offending character. The parser never truncates or skips the
    offending value silently.

    :param message: Human readable description (English and Chinese).
    :param record_index: One-based occurrence number of the record.
    :param value_index: One-based index of the value inside the record,
        or ``None`` when the error is in a header token.
    :param position: Source position of the offending character.
    :param kind: Machine readable error kind, e.g. ``unpaired_quote``,
        ``width_exceeded``, ``non_ascii``, ``unterminated_quote`` or
        ``missing_quote``.
    """

    def __init__(
        self,
        message: str,
        *,
        record_index: Optional[int] = None,
        value_index: Optional[int] = None,
        position: Optional[SourcePosition] = None,
        kind: str = "field_error",
    ) -> None:
        super().__init__(message)
        self.record_index = record_index
        self.value_index = value_index
        self.position = position
        self.kind = kind

    def context(self) -> str:
        """
        Returns the record/value/source-location part of the error.
        """
        record = self.record_index if self.record_index is not None else "?"
        value = self.value_index if self.value_index is not None else "-"
        position = str(self.position) if self.position is not None else "unknown"
        return f"record={record}, value={value}, source {position}"

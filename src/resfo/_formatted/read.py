from typing import IO, Optional

import numpy as np
from numpy.typing import ArrayLike

import resfo.types as res_types
from resfo.array_entry import ResArray
from resfo.errors import ResfoFieldError, ResfoParsingError, SourcePosition
from resfo.types import ArrayValue


def drop_while_space(stream: IO[str]) -> None:
    """
    Forwards the stream to the first non-space character.
    Assumes the stream is in text mode.
    """
    first_non_space = stream.tell()
    while stream.read(1).isspace():
        first_non_space = stream.tell()
    stream.seek(first_non_space)


class FormattedArray(ResArray):
    """
    An array entry in an formatted res file.
    """

    def read_array(self) -> ArrayValue:
        if self._keyword is None:
            self._read()
        return self._read_array()

    def update(
        self, *, keyword: Optional[str] = None, array: Optional[ArrayLike] = None
    ) -> None:
        raise NotImplementedError("Update is not implemented for formatted files")

    @classmethod
    def parse(cls, stream: IO[str]):
        """
        Parse a formatted res file and yield :class:`FormattedArray`
        entries with one-based ``record_index`` occurrence numbers
        assigned so field errors can name the offending record.
        """
        record = cls(stream)
        record.record_index = 1
        record._read()

        record_index = 1
        while not record._is_eof:
            new_record = cls(stream)
            record_index += 1
            new_record.record_index = record_index
            yield record
            new_record._read()
            record = new_record

    def _read_logical(self) -> bool:
        """
        Read one fortran logical ('T' or 'F') from
        the beginning of the stream and returns it.
        """
        drop_while_space(self.stream)
        current_char = self.stream.read(1)
        if current_char == "T":
            return True
        elif current_char == "F":
            return False
        else:
            raise ResfoParsingError(f"Could not parse logical value {current_char}")

    def _field_context(self, value_index: Optional[int]) -> str:
        value = value_index if value_index is not None else "-"
        return f"(record {self.record_index}, value {value})"

    def _raise_field_error(
        self,
        message: str,
        *,
        kind: str,
        value_index: Optional[int],
        offset: Optional[int],
    ) -> None:
        position = SourcePosition(offset=offset) if offset is not None else None
        raise ResfoFieldError(
            f"{message} {self._field_context(value_index)}",
            record_index=self.record_index,
            value_index=value_index,
            position=position,
            kind=kind,
        )

    def _check_effective_width(
        self, value: str, width: int, value_index: Optional[int], open_offset: int
    ) -> None:
        try:
            effective_bytes = len(value.encode("ascii"))
        except UnicodeEncodeError:
            self._raise_field_error(
                "Character field contains non-ASCII bytes; the factory "
                "handover convention only supports ASCII. "
                "字段含非 ASCII 字节。",
                kind="non_ascii",
                value_index=value_index,
                offset=open_offset,
            )
        if effective_bytes > width:
            self._raise_field_error(
                f"Effective ASCII length {effective_bytes} exceeds the "
                f"declared character width {width}; refusing to truncate. "
                f"有效 ASCII 字节幅 {effective_bytes} 超出声明宽度 {width}，"
                "不悄悄切短。",
                kind="width_exceeded",
                value_index=value_index,
                offset=open_offset,
            )

    def _read_quote_separated(
        self,
        *,
        value_index: Optional[int] = None,
        width: Optional[int] = None,
    ) -> str:
        """
        Read one single-quote delimited string from the start of the
        stream and returns its decoded value.

        The factory handover convention (Fortran character literal
        escaping) is understood: two consecutive single quotes inside
        the field encode one real apostrophe, so ``'O''BRIEN'`` is
        read as ``O'BRIEN`` and ``'A'''`` as ``A'``. A quote that is
        not paired with another quote and not followed by whitespace or
        end-of-file is reported as an unpaired apostrophe with the
        record/value/source context instead of being silently
        mis-parsed.

        :param value_index: One-based index of the value when reading a
            data cell (used in error reports); ``None`` for header
            tokens.
        :param width: Declared character width of the enclosing type
            (``CHAR``/``C0nn``); when given, the decoded effective ASCII
            length is checked against it.
        """
        drop_while_space(self.stream)
        open_offset = self.stream.tell()
        current_char = self.stream.read(1)
        if current_char != "'":
            raise ResfoParsingError(
                f'Expected "\'" before keyword, got {current_char} at {self.stream.tell()}'
            )

        word: list[str] = []
        while True:
            current_char = self.stream.read(1)
            if not current_char:
                self._raise_field_error(
                    f"Reached end-of-file while reading quoted field {''.join(word)!r}; "
                    "quoted string is not terminated. 引号字符串未闭合。",
                    kind="unterminated_quote",
                    value_index=value_index,
                    offset=open_offset,
                )
            if current_char == "'":
                quote_offset = self.stream.tell() - 1
                following_char = self.stream.read(1)
                if following_char == "'":
                    # Doubled quote: one real apostrophe.
                    word.append("'")
                    continue
                if not following_char or following_char.isspace():
                    # This quote closes the field; the consumed
                    # separator/EOF character is skipped by the next
                    # drop_while_space call.
                    break
                self._raise_field_error(
                    "Unpaired apostrophe inside quoted character field: a "
                    "literal apostrophe must be written as two quotes \"''\", "
                    "and the closing quote must be followed by whitespace or "
                    f"end of file; found {following_char!r} after the quote. "
                    "字段里的撇号没有配对。",
                    kind="unpaired_quote",
                    value_index=value_index,
                    offset=quote_offset,
                )
            word.append(current_char)

        value = "".join(word)
        if width is not None:
            self._check_effective_width(value, width, value_index, open_offset)
        return value

    def _read_number(self) -> str:
        """
        Read one number from the stream and returns it as a string.
        """
        drop_while_space(self.stream)
        word = ""

        current_char = self.stream.read(1)
        while current_char in "0123456789DE.+-":
            word += current_char
            current_char = self.stream.read(1)
            if not current_char:
                raise ResfoParsingError(
                    f"Reached end-of-file while reading number {word} at {self.stream.tell()}"
                )

        if not current_char.isspace() and current_char:
            raise ResfoParsingError(
                f"Expected space after number at {self.stream.tell()} got {current_char}"
            )

        if not word:
            raise ResfoParsingError(f"Could not read number at {self.stream.tell()}")

        return word.replace("D", "E")

    def _read_keyword(self) -> None:
        self._keyword = self._read_quote_separated()

    def _read_type(self) -> None:
        self._type = self._read_quote_separated().encode("ascii")

    def _read_length(self) -> None:
        drop_while_space(self.stream)
        digits = ""
        while True:
            current_char = self.stream.read(1)
            if not current_char:
                raise ResfoParsingError(
                    f"Reached end-of-file while reading length at {self.stream.tell()}"
                )
            if current_char.isdigit():
                digits += current_char
                continue
            if not current_char.isspace():
                raise ResfoParsingError(
                    f"Expected integer length at {self.stream.tell()} "
                    f"got {current_char!r}"
                )
            break
        if not digits:
            raise ResfoParsingError(f"Could not read length at {self.stream.tell()}")
        self._length = int(digits)

    def _read_array(self) -> ArrayValue:
        assert self._data_start is not None
        assert self._type is not None
        assert self._length is not None
        self.stream.seek(self._data_start)
        drop_while_space(self.stream)
        if self._type == b"MESS":
            return res_types.MESS
        if res_types.is_character_type(self._type):
            width = res_types.character_width(self._type)
            return np.array(
                [
                    self._read_quote_separated(value_index=index, width=width)
                    for index in range(1, self._length + 1)
                ]
            )
        elif self._type == b"LOGI":
            return np.array([self._read_logical() for _ in range(self._length)])
        else:
            return np.array(
                [self._read_number() for _ in range(self._length)],
                dtype=res_types.to_np_type(self._type),
            )

    def _read(self) -> None:
        """
        See resfo.array_entry.ResArray._read()
        """
        self.stream.seek(self.start)
        drop_while_space(self.stream)
        if not self.stream.read(1):
            self._is_eof = True
            return
        else:
            self.stream.seek(self.start)
        self._read_keyword()
        self._read_length()
        self._read_type()
        self._data_start = self.stream.tell()
        self._read_array()

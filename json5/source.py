"""Extract ``source=`` comments from a JSON5 document.

This module is deliberately separate from the normal decoder. Parsing a
document with :func:`json5.loads` returns exactly the same value it always
did, whether or not the document contains ``source=`` comments. The functions
here additionally report which comment supplied the source for each object
member.

The association rules are:

* A block comment of the form ``/* source=A */`` immediately before a member
  applies to that member.
* A line comment of the form ``// source=B`` after the member's value, on the
  same line as the end of the value and after the member's comma, applies to
  the member that just ended.
* Annotations do not cross an object boundary. A comment outside an object
  (or inside a nested object) never supplies a source for a member of the
  enclosing object.
* Text that merely looks like a comment inside a string is ignored, including
  when the string uses a backslash-newline continuation.

Every ``source=`` comment that cannot be associated with a member is returned
in :attr:`SourceReport.pending` so that it can be reviewed separately.
"""

import bisect
import re
import unicodedata
from typing import Any, Dict, List, NamedTuple, Optional, Tuple, Union

from json5.lib import _join_surrogate_pairs, loads

PathPart = Union[str, int]

_SOURCE_RE = re.compile(r'^\s*source\s*=\s*(.*?)\s*$', re.DOTALL)
_NUMBER_RE = re.compile(
    r'[+-]?(?:0[xX][0-9a-fA-F]+'
    r'|Infinity|NaN'
    r'|(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)'
)
_IDENT_RE = re.compile(r'^[A-Za-z_$][A-Za-z0-9_$]*$')
_EOL_CHARS = '\u000a\u000d  '
_SPACE_CHARS = ' \u0009\u000b\u000c ﻿'
_ESCAPE_CHARS = {
    'b': '\u0008',
    'f': '\u000c',
    'n': '\u000a',
    'r': '\u000d',
    't': '\u0009',
    'v': '\u000b',
}


class SourceComment(NamedTuple):
    """A comment in the input, with the ``source=`` value parsed out."""

    kind: str
    text: str
    start: int
    end: int
    line: int
    column: int
    end_line: int
    end_column: int
    source: Optional[str]

    @property
    def is_source(self) -> bool:
        return self.source is not None

    @property
    def location(self) -> str:
        return f'{self.line}:{self.column}'

    def to_dict(self) -> Dict[str, Any]:
        return {
            'kind': self.kind,
            'text': self.text,
            'source': self.source,
            'line': self.line,
            'column': self.column,
            'end_line': self.end_line,
            'end_column': self.end_column,
            'location': self.location,
        }


class SourceEntry(NamedTuple):
    """The source adopted for one object member occurrence."""

    path: str
    path_parts: Tuple[PathPart, ...]
    key: str
    key_form: str
    occurrence: int
    position: str
    source: str
    comment: SourceComment

    @property
    def line(self) -> int:
        return self.comment.line

    @property
    def column(self) -> int:
        return self.comment.column

    @property
    def comment_position(self) -> str:
        return self.comment.location

    @property
    def comment_text(self) -> str:
        return self.comment.text

    def to_dict(self) -> Dict[str, Any]:
        return {
            'path': self.path,
            'path_parts': self.path_parts,
            'key': self.key,
            'key_form': self.key_form,
            'occurrence': self.occurrence,
            'position': self.position,
            'source': self.source,
            'comment': self.comment.text,
            'line': self.line,
            'column': self.column,
            'comment_position': self.comment_position,
        }

    def to_row(self) -> Dict[str, Any]:
        """Return the compact side-table row for this member."""
        return {
            'path': self.path,
            'occurrence': self.occurrence,
            'source': self.source,
            'position': self.position,
            'comment_position': self.comment_position,
        }


class SourceReport(NamedTuple):
    """The normal decoded value plus the source annotations found for it."""

    value: Any
    entries: Tuple[SourceEntry, ...]
    pending: Tuple[SourceComment, ...]

    @property
    def unattached(self) -> Tuple[SourceComment, ...]:
        return self.pending

    @property
    def rows(self) -> List[Dict[str, Any]]:
        return self.to_rows()

    def to_rows(self) -> List[Dict[str, Any]]:
        return [entry.to_row() for entry in self.entries]

    def pending_rows(self) -> List[Dict[str, Any]]:
        return [comment.to_dict() for comment in self.pending]

    def __len__(self) -> int:
        return len(self.entries)

    def __iter__(self):
        return iter(self.entries)

    def __getitem__(self, index):
        return self.entries[index]


class _Comment(NamedTuple):
    kind: str
    text: str
    start: int
    end: int
    line: int
    column: int
    end_line: int
    end_column: int
    source: Optional[str]


def _is_eol(ch: str) -> bool:
    return ch in _EOL_CHARS


def _is_space(ch: str) -> bool:
    return ch in _SPACE_CHARS or unicodedata.category(ch) == 'Zs'


def _is_id_start(ch: str) -> bool:
    return ch in ('$', '_') or unicodedata.category(ch) in (
        'Lu',
        'Ll',
        'Lt',
        'Lm',
        'Lo',
        'Nl',
    )


def _is_id_continue(ch: str) -> bool:
    return _is_id_start(ch) or unicodedata.category(ch) in (
        'Mn',
        'Mc',
        'Nd',
        'Pc',
    ) or ch in ('‌', '‍')


def _path_string(parts: Tuple[PathPart, ...]) -> str:
    path = '$'
    for part in parts:
        if isinstance(part, int):
            path += f'[{part}]'
        elif _IDENT_RE.match(part):
            path += '.' + part
        else:
            escaped = part.replace('\\', '\\\\').replace("'", "\\'")
            path += "['" + escaped + "']"
    return path


class _Scanner:
    def __init__(self, s: str, start: int = 0):
        self.s = s
        self.n = len(s)
        self.i = start
        self.line_starts = self._find_line_starts()
        self.annotations: List[_Comment] = []
        self._entry_records: List[Tuple[int, SourceEntry]] = []
        self.consumed: set = set()

    def _find_line_starts(self) -> List[int]:
        starts = [0]
        i = 0
        while i < self.n:
            ch = self.s[i]
            if ch == '\r':
                if i + 1 < self.n and self.s[i + 1] == '\n':
                    i += 1
                starts.append(i + 1)
            elif ch in '\u000a  ':
                starts.append(i + 1)
            i += 1
        return starts

    def _line_col(self, pos: int) -> Tuple[int, int]:
        line_index = bisect.bisect_right(self.line_starts, pos) - 1
        return line_index + 1, pos - self.line_starts[line_index] + 1

    def _line_of(self, pos: int) -> int:
        return self._line_col(pos)[0]

    def _consume_eol(self) -> None:
        if self.s[self.i] == '\r' and self.s[self.i + 1 : self.i + 2] == '\n':
            self.i += 2
        else:
            self.i += 1

    def _read_comment(self) -> _Comment:
        start = self.i
        line, column = self._line_col(start)
        if self.s.startswith('//', start):
            self.i += 2
            body_start = self.i
            while self.i < self.n and not _is_eol(self.s[self.i]):
                self.i += 1
            text = self.s[start : self.i]
            body = self.s[body_start : self.i]
            kind = 'line'
        else:
            self.i += 2
            body_start = self.i
            end = self.s.find('*/', self.i)
            if end == -1:
                self.i = self.n
                text = self.s[start:]
                body = text[2:]
            else:
                self.i = end + 2
                text = self.s[start : self.i]
                body = self.s[body_start:end]
            kind = 'block'

        end_line, end_column = self._line_col(self.i)
        match = _SOURCE_RE.match(body)
        source = match.group(1) if match else None
        comment = _Comment(
            kind,
            text,
            start,
            self.i,
            line,
            column,
            end_line,
            end_column,
            source,
        )
        if source is not None:
            self.annotations.append(comment)
        return comment

    def _skip_space(self) -> List[_Comment]:
        comments = []
        while self.i < self.n:
            ch = self.s[self.i]
            if _is_eol(ch):
                self._consume_eol()
            elif _is_space(ch):
                self.i += 1
            elif self.s.startswith('//', self.i) or self.s.startswith(
                '/*', self.i
            ):
                comments.append(self._read_comment())
            else:
                break
        return comments

    def _read_string(self) -> str:
        quote = self.s[self.i]
        self.i += 1
        chars = []
        while self.i < self.n:
            ch = self.s[self.i]
            if ch == quote:
                self.i += 1
                return _join_surrogate_pairs(''.join(chars))
            if ch != '\\':
                chars.append(ch)
                self.i += 1
                continue

            self.i += 1
            if self.i >= self.n:
                break
            esc = self.s[self.i]
            if _is_eol(esc):
                self._consume_eol()
            elif esc in _ESCAPE_CHARS:
                chars.append(_ESCAPE_CHARS[esc])
                self.i += 1
            elif esc == 'x':
                chars.append(chr(int(self.s[self.i + 1 : self.i + 3], 16)))
                self.i += 3
            elif esc == 'u':
                chars.append(chr(int(self.s[self.i + 1 : self.i + 5], 16)))
                self.i += 5
            elif esc == '0' and not (
                self.i + 1 < self.n and self.s[self.i + 1].isdigit()
            ):
                chars.append('\u0000')
                self.i += 1
            else:
                chars.append(esc)
                self.i += 1
        return _join_surrogate_pairs(''.join(chars))

    def _read_identifier(self) -> str:
        chars = []
        while self.i < self.n:
            ch = self.s[self.i]
            if ch == '\\':
                if self.s[self.i + 1 : self.i + 2] != 'u':
                    break
                chars.append(chr(int(self.s[self.i + 2 : self.i + 6], 16)))
                self.i += 6
            elif _is_id_continue(ch):
                chars.append(ch)
                self.i += 1
            else:
                break
        return _join_surrogate_pairs(''.join(chars))

    def _read_key(self) -> Tuple[str, str]:
        if self.s[self.i] in ('"', "'"):
            key_form = 'quoted'
            key = self._read_string()
        else:
            key_form = 'bare'
            key = self._read_identifier()
        self._skip_space()
        if self.i >= self.n or self.s[self.i] != ':':
            raise ValueError('expected ":" after object key')
        self.i += 1
        self._skip_space()
        return key, key_form

    def _leading_comment(
        self, comments: List[_Comment]
    ) -> Optional[_Comment]:
        if comments:
            comment = comments[-1]
            if comment.kind == 'block' and comment.source is not None:
                return comment
        return None

    def _trailing_comment(
        self, comments: List[_Comment], value_end: int
    ) -> Optional[_Comment]:
        value_line = self._line_of(max(value_end - 1, 0))
        for comment in comments:
            if comment.kind == 'line' and comment.source is not None:
                if comment.line == value_line:
                    return comment
        return None

    def _add_entry(
        self,
        path: Tuple[PathPart, ...],
        key: str,
        key_form: str,
        occurrence: int,
        position: str,
        comment: _Comment,
        member_start: int,
    ) -> None:
        entry = SourceEntry(
            _path_string(path),
            path,
            key,
            key_form,
            occurrence,
            position,
            comment.source or '',
            SourceComment(*comment),
        )
        self._entry_records.append((member_start, entry))
        self.consumed.add(comment.start)

    def _parse_object(self, path: Tuple[PathPart, ...]) -> None:
        self.i += 1
        occurrences: Dict[str, int] = {}
        before_member = self._skip_space()

        while True:
            if self.i >= self.n:
                raise ValueError('unterminated object')
            if self.s[self.i] == '}':
                self.i += 1
                return

            leading = self._leading_comment(before_member)

            member_start = self.i
            key, key_form = self._read_key()
            occurrence = occurrences.get(key, 0) + 1
            occurrences[key] = occurrence

            self._parse_value(path + (key,))
            value_end = self.i

            self._skip_space()
            has_comma = self.i < self.n and self.s[self.i] == ','
            after_comma: List[_Comment] = []
            if has_comma:
                self.i += 1
                after_comma = self._skip_space()

            trailing = None
            if has_comma:
                trailing = self._trailing_comment(after_comma, value_end)

            if trailing is not None:
                self._add_entry(
                    path + (key,),
                    key,
                    key_form,
                    occurrence,
                    'trailing',
                    trailing,
                    member_start,
                )
            elif leading is not None:
                self._add_entry(
                    path + (key,),
                    key,
                    key_form,
                    occurrence,
                    'preceding',
                    leading,
                    member_start,
                )

            if self.i >= self.n:
                raise ValueError('unterminated object')
            if self.s[self.i] == '}':
                continue
            if not has_comma:
                raise ValueError('expected "," or "}" after object member')
            before_member = [
                comment
                for comment in after_comma
                if comment.start not in self.consumed
            ]

    def _parse_array(self, path: Tuple[PathPart, ...]) -> None:
        self.i += 1
        self._skip_space()
        index = 0
        while True:
            if self.i >= self.n:
                raise ValueError('unterminated array')
            if self.s[self.i] == ']':
                self.i += 1
                return
            self._parse_value(path + (index,))
            index += 1
            self._skip_space()
            if self.i < self.n and self.s[self.i] == ',':
                self.i += 1
                self._skip_space()
            elif self.i < self.n and self.s[self.i] == ']':
                continue
            else:
                raise ValueError('expected "," or "]" in array')

    def _parse_value(self, path: Tuple[PathPart, ...]) -> None:
        if self.i >= self.n:
            raise ValueError('unexpected end of input')
        ch = self.s[self.i]
        if ch == '{':
            self._parse_object(path)
        elif ch == '[':
            self._parse_array(path)
        elif ch in ('"', "'"):
            self._read_string()
        else:
            match = _NUMBER_RE.match(self.s, self.i)
            if match is not None:
                self.i = match.end()
                return
            for literal in ('null', 'true', 'false'):
                if self.s.startswith(literal, self.i):
                    self.i += len(literal)
                    return
            raise ValueError(f'unexpected value at offset {self.i}')

    def scan(self, consume_trailing: bool) -> SourceReport:
        self._skip_space()
        self._parse_value(())
        if consume_trailing:
            self._skip_space()
        entries = tuple(entry for _, entry in sorted(self._entry_records))
        pending = tuple(
            SourceComment(*comment)
            for comment in self.annotations
            if comment.start not in self.consumed
        )
        return SourceReport(None, entries, pending)


def parse_sources(
    s: Union[str, bytes],
    *,
    encoding: Optional[str] = None,
    cls: Any = None,
    object_hook: Any = None,
    parse_float: Any = None,
    parse_int: Any = None,
    parse_constant: Any = None,
    strict: bool = True,
    object_pairs_hook: Any = None,
    allow_duplicate_keys: bool = True,
    consume_trailing: bool = True,
    start: Optional[int] = None,
) -> SourceReport:
    """Parse ``s`` and report the source adopted by each object member.

    The ``value`` on the returned :class:`SourceReport` is produced by the
    normal decoder and is unaffected by the source annotations. The keyword
    arguments have the same meaning as they do for :func:`json5.loads`.
    """
    value = loads(
        s,
        encoding=encoding,
        cls=cls,
        object_hook=object_hook,
        parse_float=parse_float,
        parse_int=parse_int,
        parse_constant=parse_constant,
        strict=strict,
        object_pairs_hook=object_pairs_hook,
        allow_duplicate_keys=allow_duplicate_keys,
        consume_trailing=consume_trailing,
        start=start,
    )
    if isinstance(s, bytes):
        s = s.decode(encoding or 'utf-8')
    scanner = _Scanner(s, start or 0)
    report = scanner.scan(consume_trailing)
    return SourceReport(value, report.entries, report.pending)


def loads_with_sources(s: Union[str, bytes], **kwargs) -> SourceReport:
    """Alias for :func:`parse_sources`."""
    return parse_sources(s, **kwargs)


def load_with_sources(
    fp, *, encoding: Optional[str] = None, **kwargs
) -> SourceReport:
    """Read a JSON5 document from ``fp`` and report its sources."""
    s = fp.read()
    return parse_sources(s, encoding=encoding, **kwargs)


def import_sources(s: Union[str, bytes], **kwargs) -> SourceReport:
    """Alias for :func:`parse_sources`."""
    return parse_sources(s, **kwargs)


def source_table(s: Union[str, bytes], **kwargs) -> List[Dict[str, Any]]:
    """Return only the compact source table for ``s``."""
    return parse_sources(s, **kwargs).to_rows()


def pending_sources(s: Union[str, bytes], **kwargs) -> List[Dict[str, Any]]:
    """Return annotations that could not be attached to a member."""
    return parse_sources(s, **kwargs).pending_rows()


__all__ = [
    'SourceComment',
    'SourceEntry',
    'SourceReport',
    'import_sources',
    'load_with_sources',
    'loads_with_sources',
    'parse_sources',
    'pending_sources',
    'source_table',
]

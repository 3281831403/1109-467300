import re
import typing as T

from conllu.exceptions import (
    REASON_EXTRA_COLUMNS, REASON_INVALID_DECLARATION, REASON_MISSING, REASON_NOT_APPLICABLE,
    REASON_WRONG_COLUMN_COUNT, InvalidColumns, InvalidLine, ParseException,
)
from conllu.models import Metadata, QuarantineError, Token, TokenList

_IdType = T.Union[int, T.Tuple[int, str, int]]
_FieldParserType = T.Callable[[T.List[str], int], T.Any]
_MetadataParserType = T.Callable[[str, T.Optional[str]], T.Any]

DEFAULT_FIELDS = ('id', 'form', 'lemma', 'upos', 'xpos', 'feats', 'head', 'deprel', 'deps', 'misc')

# CoNLL-U Plus delivery segments are introduced by this metadata comment. It
# declares the column names of that segment; each segment may differ from the
# preceding one, so the declaration never carries over to following sentences.
GLOBAL_COLUMNS_PREFIX = '# global.columns = '

# Standard CoNLL-U columns keep their usual parsing types. A column listed here
# is never treated as an added annotation column, even if a delivery segment
# re-declares it.
STANDARD_FIELDS = frozenset(DEFAULT_FIELDS)

# Column kinds a CoNLL-U Plus delivery manifest can assign to an added column.
# confidence: a numeric annotation score ('0' parses to 0, '_' is missing)
# review:     a review value that only ordinary words carry
# tag:        an opaque source-annotator label, kept verbatim as a string
CONFIDENCE_COLUMN = "confidence"
REVIEW_COLUMN = "review"
TAG_COLUMN = "tag"

# Canonical retrieval-table column names for the typed kinds. A plain tag keeps
# the name it was declared with, so two same-named source columns can land in
# two different table columns.
CONFIDENCE_OUTPUT = "confidence"
REVIEW_OUTPUT = "review"

# Source column names used by the merged delivery this parser ships with.
CONF_FIELD = "conf"
REVIEW_FIELD = "review"

# Per-segment manifest, aligned with the order of the global.columns delivery
# segments. Each entry maps an added column name to one of the column kinds
# above. The front half measures annotation confidence; in the back half the
# same CONF column carries the source annotator's label instead.
DEFAULT_SEGMENT_MANIFEST: T.List[T.Dict[str, str]] = [
    {CONF_FIELD: CONFIDENCE_COLUMN, REVIEW_FIELD: REVIEW_COLUMN},
    {REVIEW_FIELD: REVIEW_COLUMN, CONF_FIELD: TAG_COLUMN},
]

# An added column maps to (kind, output column name).
_AnnotationColumn = T.Tuple[str, str]
SegmentManifest = T.List[T.Dict[str, str]]


class AnnotationValue(T.NamedTuple):
    """A value read from an added CoNLL-U Plus annotation column.

    value is the parsed value; reason is set instead of a value when the column
    exists but carries no usable value: REASON_MISSING for an explicit '_' on a
    confidence column and REASON_NOT_APPLICABLE for a column that does not
    apply to the node (e.g. REVIEW on an empty node).
    """
    value: T.Any
    reason: T.Optional[str]


def is_empty_node(token_id: T.Any) -> bool:
    # Empty (decimal) nodes parse to (int, ".", int); multiword ranges use "-".
    return isinstance(token_id, tuple) and len(token_id) == 3 and token_id[1] == "."


def output_name_for(kind: str, declared_name: str) -> str:
    if kind == CONFIDENCE_COLUMN:
        return CONFIDENCE_OUTPUT
    if kind == REVIEW_COLUMN:
        return REVIEW_OUTPUT
    return declared_name


def parse_annotation_value(kind: str, value: T.Any, token_id: T.Any) -> AnnotationValue:
    if kind == REVIEW_COLUMN and is_empty_node(token_id):
        # REVIEW only annotates ordinary words; never guess a value on a node.
        return AnnotationValue(None, REASON_NOT_APPLICABLE)

    if kind == CONFIDENCE_COLUMN and value is None:
        # The column is declared and present, but the source gave '_'.
        return AnnotationValue(None, REASON_MISSING)

    return AnnotationValue(value, None)


def resolve_declaration(
    raw_columns: T.Sequence[str],
    segment_manifest: T.Optional[T.Dict[str, str]] = None,
) -> T.Tuple[T.List[str], T.Dict[str, _AnnotationColumn], T.Dict[str, _FieldParserType]]:
    """Turn a global.columns declaration into fields, annotation columns and parsers.

    segment_manifest maps the added columns of this delivery segment to their
    kind. Raises InvalidColumns when the declaration can't be used: duplicate
    column names or an added column whose kind is unknown.
    """
    fields = [column.lower() for column in raw_columns]

    duplicates = {column for column in fields if fields.count(column) > 1}
    if duplicates:
        name = sorted(duplicates)[0]
        raise InvalidColumns(
            REASON_INVALID_DECLARATION,
            "Duplicate column in global.columns declaration: '{}'.".format(name),
        )

    segment_manifest = segment_manifest or {}
    annotation_columns: T.Dict[str, _AnnotationColumn] = {}
    field_parsers = DEFAULT_FIELD_PARSERS.copy()

    for field in fields:
        if field in STANDARD_FIELDS:
            continue

        kind = segment_manifest.get(field, TAG_COLUMN)
        if kind not in (CONFIDENCE_COLUMN, REVIEW_COLUMN, TAG_COLUMN):
            raise InvalidColumns(
                REASON_INVALID_DECLARATION,
                "Unknown column kind '{}' for added column '{}'.".format(kind, field),
            )

        annotation_columns[field] = (kind, output_name_for(kind, field))
        if kind == CONFIDENCE_COLUMN:
            # Confidence is numeric: '0' parses to 0, '_' becomes None and is
            # reported as missing by parse_annotation_value.
            field_parsers[field] = lambda line, i: parse_int_value(line[i])

    return fields, annotation_columns, field_parsers


DEFAULT_FIELD_PARSERS: T.Dict[str, _FieldParserType] = {
    "id": lambda line, i: parse_id_value(line[i]),
    "xpos": lambda line, i: parse_nullable_value(line[i]),
    "feats": lambda line, i: parse_dict_value(line[i]),
    "head": lambda line, i: parse_int_value(line[i]),
    "deps": lambda line, i: parse_paired_list_value(line[i]),
    "misc": lambda line, i: parse_dict_value(line[i]),
}
DEFAULT_METADATA_PARSERS: T.Dict[str, _MetadataParserType] = {
    "newpar": lambda key, value: (key, value),
    "newdoc": lambda key, value: (key, value),
}

def parse_sentences(in_file: T.TextIO) -> T.Iterator[str]:
    buf: T.List[str] = []
    seen_first_line = False
    for line in in_file:
        if not seen_first_line:
            seen_first_line = True
            # A UTF-8 byte order mark at the start of the file is an encoding
            # artifact, not content: strip it so the first line parses like
            # any other (files opened with encoding='utf-8' keep it).
            line = line.lstrip('\ufeff')
        if line.strip() == "":
            if not buf:
                continue
            yield "".join(buf).rstrip()
            buf = []
        else:
            buf.append(line)
    if buf:
        yield "".join(buf).rstrip()


# A sentence block is its non-empty source lines (already stripped) paired with
# the 1-based line number each line had in the source file.
SentenceBlock = T.List[T.Tuple[int, str]]

def iter_sentence_blocks(in_file: T.TextIO) -> T.Iterator[SentenceBlock]:
    buf: SentenceBlock = []
    seen_first_line = False
    for line_no, raw_line in enumerate(in_file, start=1):
        if not seen_first_line:
            seen_first_line = True
            # A UTF-8 byte order mark at the start of the file is an encoding
            # artifact, not content: strip it so the first line parses like
            # any other (files opened with encoding='utf-8' keep it).
            raw_line = raw_line.lstrip('﻿')

        line = raw_line.strip()
        if line == "":
            if not buf:
                continue
            yield list(buf)
            buf = []
        else:
            buf.append((line_no, line))
    if buf:
        yield list(buf)

def parse_sentence_block(
    numbered_lines: T.List[T.Tuple[int, str]],
    fields: T.Sequence[str],
    field_parsers: T.Dict[str, _FieldParserType],
    annotation_columns: T.Dict[str, _AnnotationColumn],
    metadata_parsers: T.Optional[T.Dict[str, _MetadataParserType]] = None,
    errors: T.Optional[T.List[QuarantineError]] = None,
) -> TokenList:
    """Parse a declared delivery segment's sentence, preserving source line numbers.

    Malformed token rows are quarantined (line number + expected column count)
    instead of aborting the whole sentence.
    """
    tokens: T.List[Token] = []
    metadata = Metadata()
    collected_errors: T.List[QuarantineError] = errors if errors is not None else []
    expected_cols = len(fields)

    for line_no, line in numbered_lines:
        if line.startswith('#'):
            pairs = parse_comment_line(line, metadata_parsers=metadata_parsers)
            for key, value in pairs:
                metadata[key] = value
            continue

        try:
            tokens.append(parse_line(line, fields, field_parsers, annotation_columns))
        except InvalidLine as exception:
            collected_errors.append(QuarantineError(line_no, line, expected_cols, exception.reason))

    return TokenList(tokens, metadata, default_fields=fields, errors=collected_errors)

def parse_token_and_metadata(data: str, fields: T.Optional[T.Sequence[str]] = None,
                             field_parsers: T.Optional[T.Dict[str, _FieldParserType]] = None,
                             metadata_parsers: T.Optional[T.Dict[str, _MetadataParserType]] = None,
                             annotation_columns: T.Optional[T.Dict[str, _AnnotationColumn]] = None,
                             errors: T.Optional[T.List[QuarantineError]] = None
                             ) -> TokenList:

    if not data:
        raise ParseException("Can't create TokenList, no data sent to constructor.")

    fields = fields or DEFAULT_FIELDS

    if not field_parsers:
        field_parsers = DEFAULT_FIELD_PARSERS.copy()
    elif sorted(field_parsers.keys()) != sorted(fields):
        new_field_parsers = DEFAULT_FIELD_PARSERS.copy()
        new_field_parsers.update(field_parsers)
        field_parsers = new_field_parsers

    tokens = []
    metadata = Metadata()
    declared_segment = annotation_columns is not None
    collected_errors: T.List[QuarantineError] = errors if errors is not None else []

    for line_no, raw_line in enumerate(data.split('\n'), start=1):
        line = raw_line.strip()

        if not line:
            continue

        if line.startswith('#'):
            pairs = parse_comment_line(line, metadata_parsers=metadata_parsers)
            for key, value in pairs:
                metadata[key] = value
        elif declared_segment:
            # Inside a declared delivery segment a malformed row is quarantined
            # with its source line and the expected column count, then skipped so
            # the remaining valid rows of the sentence are still delivered.
            try:
                tokens.append(parse_line(line, fields, field_parsers, annotation_columns))
            except InvalidLine as exception:
                collected_errors.append(QuarantineError(line_no, line, len(fields), exception.reason))
        else:
            tokens.append(parse_line(line, fields, field_parsers))

    return TokenList(tokens, metadata, default_fields=fields, errors=collected_errors)

def parse_line(line: str,
               fields: T.Sequence[str], field_parsers: T.Optional[T.Dict[str, _FieldParserType]] = None,
               annotation_columns: T.Optional[T.Dict[str, _AnnotationColumn]] = None
               ) -> Token:
    # Be backwards compatible if people called parse_line without field_parsers before
    field_parsers = field_parsers or DEFAULT_FIELD_PARSERS

    # Support xpostag/upostag as aliases for xpos/upos (both ways)
    if "xpostag" not in field_parsers and "xpos" in field_parsers:
        field_parsers["xpostag"] = field_parsers["xpos"]
    if "xpos" not in field_parsers and "xpostag" in field_parsers:
        field_parsers["xpos"] = field_parsers["xpostag"]

    if "upostag" not in field_parsers and "upos" in field_parsers:
        field_parsers["upostag"] = field_parsers["upos"]
    if "upos" not in field_parsers and "upostag" in field_parsers:
        field_parsers["upos"] = field_parsers["upostag"]

    line_split = re.split(r"\t| {2,}", line)

    # Inside a declared delivery segment every line must match the declared
    # column count; a short (or long, or column-less) row is a genuinely broken
    # row and is quarantined rather than silently truncated or name-guessed.
    if annotation_columns is not None and len(line_split) != len(fields):
        reason = REASON_EXTRA_COLUMNS if len(line_split) > len(fields) else REASON_WRONG_COLUMN_COUNT
        raise InvalidLine(reason)

    if len(line_split) == 1:
        raise ParseException("Invalid line format, line must contain either tabs or two spaces.")

    data = Token()

    for i, field in enumerate(fields):
        # Allow parsing CoNNL-U files with fewer columns
        if i >= len(line_split):
            break

        if field in field_parsers:
            try:
                value = field_parsers[field](line_split, i)
            except ParseException as e:
                raise ParseException("Failed parsing field '{}': ".format(field) + str(e))

        else:
            value = line_split[i]

        if annotation_columns is not None and field in annotation_columns:
            kind, output_name = annotation_columns[field]
            annotation = parse_annotation_value(kind, value, data.get("id"))
            data[output_name] = annotation.value
            if annotation.reason is not None:
                data[output_name + "_reason"] = annotation.reason
        else:
            data[str(field)] = value

    return data

def parse_comment_line(line: str,
                       metadata_parsers: T.Optional[T.Dict[str, _MetadataParserType]] = None
                       ) -> T.List[T.Tuple[str, T.Optional[str]]]:
    line = line.strip()

    if line[0] != '#':
        raise ParseException("Invalid comment format, comment must start with '#'")

    key, value = parse_pair_value(line[1:])

    if not metadata_parsers:
        metadata_parsers = DEFAULT_METADATA_PARSERS.copy()
    else:
        new_metadata_parsers = DEFAULT_METADATA_PARSERS.copy()
        new_metadata_parsers.update(metadata_parsers)
        metadata_parsers = new_metadata_parsers

    custom_result = None
    if key in metadata_parsers:
        custom_result = metadata_parsers[key](key, value)
    elif "__fallback__" in metadata_parsers:
        custom_result = metadata_parsers["__fallback__"](key, value)

    # Allow returning pair instead of list of pairs from metadata parsers
    if custom_result:
        if isinstance(custom_result, tuple):
            key, value = custom_result
            return [(str(key), value)]
        return [(str(key), value) for key, value in custom_result]

    if not key or not value:
        # Lines without value are invalid by default
        return []

    return [(str(key), value)]

def parse_pair_value(value: str) -> T.Tuple[str, T.Optional[str]]:
    key_maybe_value = value.split('=', 1)
    key = key_maybe_value[0].strip()
    value_new = None if len(key_maybe_value) == 1 else key_maybe_value[1].strip()

    return key, value_new


INTEGER = re.compile(r"0|(\-?[1-9][0-9]*)")

def parse_int_value(value: str) -> T.Optional[int]:
    if value == '_':
        return None

    if re.fullmatch(INTEGER, value):
        return int(value)
    else:
        raise ParseException("'{}' is not a valid value for parse_int_value.".format(value))


ID_SINGLE = re.compile(r"(?:0|[1-9][0-9]*)")
ID_RANGE = re.compile(r"[1-9][0-9]*\-[1-9][0-9]*")
ID_DOT_ID = re.compile(r"[0-9][0-9]*\.[1-9][0-9]*")

def parse_id_value(value: str) -> T.Optional[_IdType]:
    if not value or value == '_':
        return None

    if re.fullmatch(ID_SINGLE, value):
        return int(value)

    elif re.fullmatch(ID_RANGE, value):
        from_str, to_str = value.split("-")
        from_, to = int(from_str), int(to_str)
        if to >= from_:
            return (int(from_), "-", int(to))

    elif re.fullmatch(ID_DOT_ID, value):
        return (int(value.split(".")[0]), ".", int(value.split(".")[1]))

    raise ParseException("'{}' is not a valid ID.".format(value))


ANY_ID = re.compile(ID_SINGLE.pattern + "|" + ID_RANGE.pattern + "|" + ID_DOT_ID.pattern)
DEPS_RE = re.compile("(" + ANY_ID.pattern + r")(:[^\d:_\-|][^:|]*)+")
MULTI_DEPS_PATTERN = re.compile(r"{}(\|{})*".format(DEPS_RE.pattern, DEPS_RE.pattern))

def parse_paired_list_value(value: str) -> T.Union[T.Optional[str], T.List[T.Tuple[str, T.Optional[_IdType]]]]:
    if re.fullmatch(MULTI_DEPS_PATTERN, value):
        return [
            (part.split(":", 1)[1], parse_id_value(part.split(":")[0]))
            for part in value.split("|")
        ]

    return parse_nullable_value(value)

def parse_dict_value(value: str) -> T.Optional[T.Dict[str, T.Optional[str]]]:
    if parse_nullable_value(value) is None:
        return None

    return {
        part.split("=")[0]: parse_nullable_value(part.split("=")[1]) if "=" in part else ""
        for part in value.split("|") if parse_nullable_value(part.split("=")[0]) is not None
    }

def parse_nullable_value(value: str) -> T.Optional[str]:
    if not value or value == "_":
        return None

    return value

# DEPRECATED: Mantain old paths until next major version
def serialize(tokenlist: TokenList) -> str:
    from conllu.serializer import serialize as new_serialize
    return new_serialize(tokenlist)

def serialize_field(field: T.Any) -> str:
    from conllu.serializer import serialize_field as new_serialize_field
    return new_serialize_field(field)

def head_to_token(sentence: TokenList) -> T.Dict[int, T.List[Token]]:
    return TokenList.head_to_token(sentence)

import typing as T
from io import StringIO

from conllu.exceptions import InvalidColumns
from conllu.models import (
    Metadata, QuarantineError, SentenceGenerator, SentenceList, Token, TokenList, TokenTree,
)
from conllu.parser import (
    DEFAULT_SEGMENT_MANIFEST, GLOBAL_COLUMNS_PREFIX, SegmentManifest,
    _FieldParserType, _MetadataParserType, iter_sentence_blocks, parse_sentence_block,
    parse_sentences, parse_token_and_metadata, resolve_declaration,
)

__all__ = [
    "parse", "parse_incr", "parse_tree", "parse_tree_incr",
    "SentenceGenerator", "SentenceList", "TokenList", "TokenTree", "Token", "Metadata",
    "QuarantineError",
    "parse_sentences", "parse_token_and_metadata",
]

def parse(data: str, fields: T.Optional[T.Sequence[str]] = None,
          field_parsers: T.Optional[T.Dict[str, _FieldParserType]] = None,
          metadata_parsers: T.Optional[T.Dict[str, _MetadataParserType]] = None,
          segment_manifest: T.Optional[SegmentManifest] = None
          ) -> SentenceList:
    generator = parse_incr(
        StringIO(data),
        fields=fields,
        field_parsers=field_parsers,
        metadata_parsers=metadata_parsers,
        segment_manifest=segment_manifest,
    )
    return SentenceList(generator, errors=generator.errors)

def parse_incr(in_file: T.TextIO, fields: T.Optional[T.Sequence[str]] = None,
               field_parsers: T.Optional[T.Dict[str, _FieldParserType]] = None,
               metadata_parsers: T.Optional[T.Dict[str, _MetadataParserType]] = None,
               segment_manifest: T.Optional[SegmentManifest] = None
               ) -> SentenceGenerator:

    if not hasattr(in_file, 'read'):
        raise FileNotFoundError("Invalid file, 'parse_incr' needs an opened file as input")

    manifest = segment_manifest if segment_manifest is not None else DEFAULT_SEGMENT_MANIFEST

    # Cumulative audit trail of everything that could not be parsed. The
    # generator appends to it; callers read it via SentenceGenerator.errors.
    errors: T.List[QuarantineError] = []

    def generator() -> T.Iterator[TokenList]:
        # Each global.columns declaration opens a new delivery segment.
        #   plain:     no declaration seen yet; ordinary CoNLL-U, explicit fields
        #   active:    a valid segment governs the current sentences
        #   suspended: a declaration broke; nothing is delivered until a later
        #              segment declares usable columns again
        mode = "plain"
        segment_index = 0
        active_fields: T.Optional[T.List[str]] = None
        active_annotation_columns: T.Optional[T.Dict[str, T.Tuple[str, str]]] = None
        active_field_parsers: T.Optional[T.Dict[str, _FieldParserType]] = None

        for numbered_lines in iter_sentence_blocks(in_file):
            declaration = next(
                ((line_no, line) for line_no, line in numbered_lines
                 if line.startswith(GLOBAL_COLUMNS_PREFIX)),
                None,
            )

            if declaration is not None:
                declaration_line_no, declaration_line = declaration
                raw_columns = declaration_line[len(GLOBAL_COLUMNS_PREFIX):].split()
                segment_rules = manifest[segment_index] if segment_index < len(manifest) else {}
                segment_index += 1

                try:
                    active_fields, active_annotation_columns, active_field_parsers = \
                        resolve_declaration(raw_columns, segment_rules)
                except InvalidColumns as exception:
                    # The declaration itself is unusable: quarantine it and stop
                    # delivering until a later segment declares valid columns.
                    errors.append(
                        QuarantineError(declaration_line_no, declaration_line, None, exception.reason)
                    )
                    mode = "suspended"
                    continue

                mode = "active"

            if mode == "plain":
                # Ordinary CoNLL-U before any delivery segment: keep the explicit
                # fields/parsers the caller passed.
                block_text = '\n'.join(line for _, line in numbered_lines)
                yield parse_token_and_metadata(
                    block_text,
                    fields=fields,
                    field_parsers=field_parsers,
                    metadata_parsers=metadata_parsers,
                )
                continue

            if mode == "suspended":
                # Between a broken declaration and the next valid segment the
                # rows can't be mapped to trusted columns, so they are withheld.
                continue

            # mode == "active": a valid declaration populated all three.
            assert active_fields is not None
            assert active_annotation_columns is not None
            assert active_field_parsers is not None

            sentence_errors: T.List[QuarantineError] = []
            tokenlist = parse_sentence_block(
                numbered_lines,
                fields=active_fields,
                field_parsers=active_field_parsers,
                annotation_columns=active_annotation_columns,
                metadata_parsers=metadata_parsers,
                errors=sentence_errors,
            )
            errors.extend(sentence_errors)
            yield tokenlist

    return SentenceGenerator(generator(), errors=errors)

def parse_tree(data: str) -> T.List[TokenTree]:
    return list(parse_tree_incr(StringIO(data)))

def parse_tree_incr(in_file: T.TextIO) -> T.Iterator[TokenTree]:
    for tokenlist in parse_incr(in_file):
        yield tokenlist.to_tree()

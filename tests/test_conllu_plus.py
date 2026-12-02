import unittest
from io import StringIO
from textwrap import dedent

from conllu import parse, parse_incr
from conllu.exceptions import (
    REASON_EXTRA_COLUMNS, REASON_INVALID_DECLARATION, REASON_MISSING, REASON_NOT_APPLICABLE,
    REASON_WRONG_COLUMN_COUNT, InvalidColumns, InvalidLine,
)
from conllu.models import QuarantineError, SentenceGenerator, SentenceList, Token, TokenList
from conllu.parser import (
    CONFIDENCE_COLUMN, REVIEW_COLUMN, TAG_COLUMN, AnnotationValue, is_empty_node,
    iter_sentence_blocks, output_name_for, parse_annotation_value, parse_line,
    parse_sentence_block, parse_token_and_metadata, resolve_declaration,
)

STANDARD_HEADER = "ID FORM LEMMA UPOS XPOS FEATS HEAD DEPREL DEPS MISC"
# The eight standard columns that follow ID and FORM (lemma .. misc).
STD = "_\t_\t_\t_\t_\t_\t_\t_"
HEADER_CONF_REVIEW = "# global.columns = " + STANDARD_HEADER + " CONF REVIEW"
HEADER_REVIEW_CONF = "# global.columns = " + STANDARD_HEADER + " REVIEW CONF"
HEADER_CONF = "# global.columns = " + STANDARD_HEADER + " CONF"


class TestAnnotationHelpers(unittest.TestCase):
    def test_is_empty_node(self):
        self.assertTrue(is_empty_node((2, ".", 1)))
        self.assertFalse(is_empty_node(2))
        self.assertFalse(is_empty_node((1, "-", 2)))
        self.assertFalse(is_empty_node((1, 2)))
        self.assertFalse(is_empty_node(None))

    def test_output_name_for(self):
        self.assertEqual(output_name_for(CONFIDENCE_COLUMN, "conf"), "confidence")
        self.assertEqual(output_name_for(REVIEW_COLUMN, "review"), "review")
        self.assertEqual(output_name_for(TAG_COLUMN, "conf"), "conf")
        self.assertEqual(output_name_for(TAG_COLUMN, "parseme:mwe"), "parseme:mwe")

    def test_parse_annotation_value_review_only_on_ordinary_words(self):
        self.assertEqual(
            parse_annotation_value(REVIEW_COLUMN, "r1", (2, ".", 1)),
            AnnotationValue(None, REASON_NOT_APPLICABLE),
        )
        self.assertEqual(
            parse_annotation_value(REVIEW_COLUMN, "r1", 2),
            AnnotationValue("r1", None),
        )

    def test_parse_annotation_value_confidence_missing_vs_value(self):
        self.assertEqual(
            parse_annotation_value(CONFIDENCE_COLUMN, None, 2),
            AnnotationValue(None, REASON_MISSING),
        )
        self.assertEqual(
            parse_annotation_value(CONFIDENCE_COLUMN, 0, 2),
            AnnotationValue(0, None),
        )

    def test_parse_annotation_value_tag_is_verbatim(self):
        self.assertEqual(parse_annotation_value(TAG_COLUMN, "0", 2), AnnotationValue("0", None))
        self.assertEqual(parse_annotation_value(TAG_COLUMN, "_", 2), AnnotationValue("_", None))


class TestResolveDeclaration(unittest.TestCase):
    def test_standard_only_columns_have_no_added_annotations(self):
        fields, annotation_columns, field_parsers = resolve_declaration(STANDARD_HEADER.split())
        self.assertEqual(fields, STANDARD_HEADER.lower().split())
        self.assertEqual(annotation_columns, {})
        self.assertIn("id", field_parsers)
        self.assertNotIn("conf", field_parsers)

    def test_confidence_column_is_typed_numeric(self):
        header = STANDARD_HEADER.split() + ["CONF"]
        fields, annotation_columns, field_parsers = resolve_declaration(
            header, {"conf": CONFIDENCE_COLUMN}
        )
        self.assertEqual(annotation_columns, {"conf": (CONFIDENCE_COLUMN, "confidence")})
        self.assertEqual(field_parsers["conf"](["0"], 0), 0)
        self.assertIsNone(field_parsers["conf"](["_"], 0))
        self.assertEqual(fields[-1], "conf")

    def test_review_column_keeps_its_name(self):
        header = STANDARD_HEADER.split() + ["REVIEW"]
        _, annotation_columns, _ = resolve_declaration(header, {"review": REVIEW_COLUMN})
        self.assertEqual(annotation_columns, {"review": (REVIEW_COLUMN, "review")})

    def test_undeclared_added_column_defaults_to_verbatim_tag(self):
        header = STANDARD_HEADER.split() + ["CONF"]
        _, annotation_columns, field_parsers = resolve_declaration(header)
        self.assertEqual(annotation_columns, {"conf": (TAG_COLUMN, "conf")})
        self.assertNotIn("conf", field_parsers)

    def test_duplicate_column_breaks_the_declaration(self):
        with self.assertRaises(InvalidColumns) as context:
            resolve_declaration(["ID", "FORM", "CONF", "CONF"])
        self.assertEqual(context.exception.reason, REASON_INVALID_DECLARATION)

    def test_unknown_column_kind_breaks_the_declaration(self):
        with self.assertRaises(InvalidColumns) as context:
            resolve_declaration(["ID", "FORM", "CONF"], {"conf": "mystery"})
        self.assertEqual(context.exception.reason, REASON_INVALID_DECLARATION)


class TestSentenceBlocks(unittest.TestCase):
    def test_groups_lines_and_numbers_them_from_the_file_start(self):
        data = dedent("""\
            # sent_id = s1
            1\ta
            2\tb

            # sent_id = s2
            1\tc
        """)
        blocks = list(iter_sentence_blocks(StringIO(data)))
        self.assertEqual(blocks[0], [(1, "# sent_id = s1"), (2, "1\ta"), (3, "2\tb")])
        self.assertEqual(blocks[1], [(5, "# sent_id = s2"), (6, "1\tc")])

    def test_collapses_repeated_blank_lines_and_handles_no_trailing_newline(self):
        blocks = list(iter_sentence_blocks(StringIO("1\ta\n\n\n2\tb")))
        self.assertEqual(blocks, [[(1, "1\ta")], [(4, "2\tb")]])

    def test_strips_a_leading_byte_order_mark(self):
        blocks = list(iter_sentence_blocks(StringIO("﻿1\ta")))
        self.assertEqual(blocks, [[(1, "1\ta")]])

    def test_empty_input_and_trailing_blank_lines_yield_nothing(self):
        self.assertEqual(list(iter_sentence_blocks(StringIO(""))), [])
        self.assertEqual(list(iter_sentence_blocks(StringIO("\n\n  \n"))), [])
        self.assertEqual(
            list(iter_sentence_blocks(StringIO("1\ta\n\n\n"))),
            [[(1, "1\ta")]],
        )


class TestParseLineSegments(unittest.TestCase):
    def _declared(self, manifest=None):
        header = STANDARD_HEADER.split() + ["CONF", "REVIEW"]
        return resolve_declaration(header, manifest)

    def test_confidence_numeric_and_review_not_applicable_on_empty_node(self):
        fields, annotation_columns, field_parsers = self._declared(
            {"conf": CONFIDENCE_COLUMN, "review": REVIEW_COLUMN}
        )
        token = parse_line("2.1\tnode\t" + STD + "\t0\t_", fields, field_parsers, annotation_columns)
        self.assertEqual(token["id"], (2, ".", 1))
        self.assertEqual(token["confidence"], 0)
        self.assertIsInstance(token["confidence"], int)
        self.assertIsNone(token["review"])
        self.assertEqual(token["review_reason"], REASON_NOT_APPLICABLE)

    def test_explicit_underscore_is_missing_not_none_collision(self):
        fields, annotation_columns, field_parsers = self._declared(
            {"conf": CONFIDENCE_COLUMN, "review": REVIEW_COLUMN}
        )
        token = parse_line("2\tb\t" + STD + "\t_\tr2", fields, field_parsers, annotation_columns)
        self.assertIsNone(token["confidence"])
        self.assertEqual(token["confidence_reason"], REASON_MISSING)
        self.assertEqual(token["review"], "r2")

    def test_tag_column_keeps_zero_as_a_string(self):
        fields, annotation_columns, field_parsers = self._declared()
        token = parse_line("1\ta\t" + STD + "\t0\tr1", fields, field_parsers, annotation_columns)
        self.assertEqual(token["conf"], "0")
        self.assertIsInstance(token["conf"], str)
        self.assertNotIn("confidence", token)

    def test_short_line_is_a_broken_row(self):
        fields, annotation_columns, field_parsers = self._declared()
        with self.assertRaises(InvalidLine) as context:
            parse_line("1\ta\t" + STD, fields, field_parsers, annotation_columns)
        self.assertEqual(context.exception.reason, REASON_WRONG_COLUMN_COUNT)

    def test_long_line_is_a_broken_row(self):
        fields, annotation_columns, field_parsers = self._declared()
        with self.assertRaises(InvalidLine) as context:
            parse_line(
                "1\ta\t" + STD + "\t0\tr1\textra", fields, field_parsers, annotation_columns
            )
        self.assertEqual(context.exception.reason, REASON_EXTRA_COLUMNS)

    def test_plain_call_without_annotation_columns_keeps_lenient_fewer_columns(self):
        token = parse_line("1\tThe\tthe", fields=["id", "form", "lemma"])
        self.assertEqual(token, Token([("id", 1), ("form", "The"), ("lemma", "the")]))

    def test_columnless_row_inside_a_segment_is_a_broken_row(self):
        fields, annotation_columns, field_parsers = self._declared()
        with self.assertRaises(InvalidLine) as context:
            parse_line("no-separator-here", fields, field_parsers, annotation_columns)
        self.assertEqual(context.exception.reason, REASON_WRONG_COLUMN_COUNT)


class TestParseSentenceBlock(unittest.TestCase):
    def test_quarantines_broken_row_but_keeps_the_valid_rows(self):
        header = STANDARD_HEADER.split() + ["CONF", "REVIEW"]
        fields, annotation_columns, field_parsers = resolve_declaration(
            header, {"conf": CONFIDENCE_COLUMN, "review": REVIEW_COLUMN}
        )
        numbered_lines = [
            (10, "# sent_id = s1"),
            (11, "1\ta\t" + STD + "\t0\tr1"),
            (12, "2\tb\t" + STD),
        ]
        errors = []
        tokenlist = parse_sentence_block(
            numbered_lines, fields, field_parsers, annotation_columns, errors=errors
        )
        self.assertEqual([token["form"] for token in tokenlist], ["a"])
        self.assertEqual(tokenlist.metadata, {"sent_id": "s1"})
        self.assertEqual(errors, [QuarantineError(12, "2\tb\t" + STD, 12, REASON_WRONG_COLUMN_COUNT)])
        self.assertEqual(tokenlist.errors, errors)

    def test_without_an_error_list_none_is_not_required(self):
        header = ["ID", "FORM", "CONF"]
        fields, annotation_columns, field_parsers = resolve_declaration(header)
        tokenlist = parse_sentence_block(
            [(1, "1\ta\t0")], fields, field_parsers, annotation_columns
        )
        self.assertEqual(tokenlist.errors, [])
        self.assertEqual(tokenlist[0]["conf"], "0")


class TestParseTokenAndMetadataSegment(unittest.TestCase):
    def test_declared_segment_collects_line_numbered_errors(self):
        header = STANDARD_HEADER.split() + ["CONF"]
        fields, annotation_columns, field_parsers = resolve_declaration(
            header, {"conf": CONFIDENCE_COLUMN}
        )
        errors = []
        data = dedent("""\
            # sent_id = s1
            1\ta\t""" + STD + """\t0
            2\tb\t""" + STD)
        tokenlist = parse_token_and_metadata(
            data, fields=fields, field_parsers=field_parsers,
            annotation_columns=annotation_columns, errors=errors,
        )
        self.assertEqual([token["form"] for token in tokenlist], ["a"])
        self.assertEqual(tokenlist[0]["confidence"], 0)
        self.assertEqual(errors[0].line_no, 3)
        self.assertEqual(errors[0].expected_cols, 11)
        self.assertEqual(errors[0].reason, REASON_WRONG_COLUMN_COUNT)


class TestMergedDelivery(unittest.TestCase):
    maxDiff = None

    def _data(self):
        return dedent("""\
            """ + HEADER_CONF_REVIEW + """
            # sent_id = shared
            # text = alpha beta
            1\talpha\t""" + STD + """\t0\tok1
            2\tbeta\t""" + STD + """\t_\tok2
            2.1\tnode\t""" + STD + """\t0\t_

            """ + HEADER_REVIEW_CONF + """
            # sent_id = shared
            # text = alpha beta
            1\talpha\t""" + STD + """\tok1\t0
            2\tbeta\t""" + STD + """\tok2\t_
            2.1\tnode\t""" + STD + """\t_\t0
        """)

    def test_front_half_confidence_is_numeric_and_review_is_scoped(self):
        sentence = parse(self._data())[0]
        self.assertEqual(sentence[0]["confidence"], 0)
        self.assertIsInstance(sentence[0]["confidence"], int)
        self.assertEqual(sentence[0]["review"], "ok1")

        self.assertIsNone(sentence[1]["confidence"])
        self.assertEqual(sentence[1]["confidence_reason"], REASON_MISSING)
        self.assertEqual(sentence[1]["review"], "ok2")

        empty = sentence[2]
        self.assertEqual(empty["id"], (2, ".", 1))
        self.assertEqual(empty["confidence"], 0)
        self.assertIsNone(empty["review"])
        self.assertEqual(empty["review_reason"], REASON_NOT_APPLICABLE)
        self.assertNotIn("conf", sentence[0])

    def test_back_half_conf_is_a_string_tag_and_never_merges_with_underscore(self):
        sentence = parse(self._data())[1]
        self.assertEqual(sentence[0]["review"], "ok1")
        self.assertEqual(sentence[0]["conf"], "0")
        self.assertIsInstance(sentence[0]["conf"], str)
        self.assertEqual(sentence[1]["conf"], "_")
        self.assertNotIn("confidence", sentence[1])
        self.assertNotIn("confidence_reason", sentence[1])

        empty = sentence[2]
        self.assertIsNone(empty["review"])
        self.assertEqual(empty["review_reason"], REASON_NOT_APPLICABLE)
        self.assertEqual(empty["conf"], "0")

    def test_standard_fields_keep_their_normal_parsing_types(self):
        token = parse(self._data())[0][0]
        self.assertEqual(token["id"], 1)
        self.assertIsNone(token["xpos"])
        self.assertIsNone(token["head"])
        self.assertEqual(token["deprel"], "_")

    def test_two_segments_land_in_two_different_table_columns(self):
        front, back = parse(self._data())
        self.assertIn("confidence", front[0])
        self.assertNotIn("conf", front[0])
        self.assertIn("conf", back[0])
        self.assertNotIn("confidence", back[0])


class TestQuarantineAndRecovery(unittest.TestCase):
    def test_broken_row_keeps_its_line_and_expected_count_and_later_sentences_survive(self):
        data = dedent("""\
            # global.columns = ID FORM CONF
            # sent_id = s1
            1\ta\t0
            2\tb

            # sent_id = s2
            1\tc\t7
        """)
        sentences = parse(data)
        self.assertEqual([token["form"] for token in sentences[0]], ["a"])
        self.assertEqual(sentences[1][0]["form"], "c")

        error = sentences.errors[0]
        self.assertEqual(error.line_no, 4)
        self.assertEqual(error.line, "2\tb")
        self.assertEqual(error.expected_cols, 3)
        self.assertEqual(error.reason, REASON_WRONG_COLUMN_COUNT)
        self.assertEqual(sentences[0].errors, [error])

    def test_extra_columns_are_quarantined_with_their_own_reason(self):
        data = dedent("""\
            # global.columns = ID FORM CONF
            1\ta\t0\tunexpected
        """)
        sentences = parse(data)
        self.assertEqual(sentences.errors[0].reason, REASON_EXTRA_COLUMNS)
        self.assertEqual(sentences.errors[0].expected_cols, 3)

    def test_broken_declaration_suspends_until_the_next_valid_segment(self):
        data = dedent("""\
            # global.columns = ID FORM CONF CONF
            # sent_id = suspended
            1\ta\t0\t1

            # global.columns = ID FORM CONF
            # sent_id = recovered
            1\tc\t7
        """)
        sentences = parse(data)
        self.assertEqual(len(sentences), 1)
        self.assertEqual(sentences[0].metadata["sent_id"], "recovered")
        declaration_error = sentences.errors[0]
        self.assertEqual(declaration_error.line_no, 1)
        self.assertIsNone(declaration_error.expected_cols)
        self.assertEqual(declaration_error.reason, REASON_INVALID_DECLARATION)

    def test_incremental_generator_accumulates_the_same_ledger(self):
        data = dedent("""\
            # global.columns = ID FORM CONF CONF
            1\ta\t0\t1

            # global.columns = ID FORM CONF
            1\tc\t7
        """)
        generator = parse_incr(StringIO(data))
        sentences = list(generator)
        self.assertEqual(len(sentences), 1)
        self.assertEqual(generator.errors[0].reason, REASON_INVALID_DECLARATION)

    def test_recovery_works_after_a_segment_that_had_been_valid(self):
        data = dedent("""\
            # global.columns = ID FORM CONF
            # sent_id = valid-before
            1\ta\t0

            # global.columns = ID FORM CONF CONF
            # sent_id = suspended
            1\tx\t0\t1

            # global.columns = ID FORM CONF
            # sent_id = valid-after
            1\tc\t7
        """)
        sentences = parse(data, segment_manifest=[])
        self.assertEqual(
            [sentence.metadata["sent_id"] for sentence in sentences],
            ["valid-before", "valid-after"],
        )
        self.assertEqual(sentences[0][0]["conf"], "0")
        self.assertEqual(sentences[1][0]["conf"], "7")
        self.assertEqual(
            [error.reason for error in sentences.errors],
            [REASON_INVALID_DECLARATION],
        )

    def test_plain_conllu_before_any_segment_uses_explicit_fields(self):
        data = "1\tThe\ttest\n2\tdogs\ttest\n"
        sentences = parse(data, fields=["id", "form", "lemma"])
        self.assertEqual(
            sentences[0],
            TokenList([
                Token([("id", 1), ("form", "The"), ("lemma", "test")]),
                Token([("id", 2), ("form", "dogs"), ("lemma", "test")]),
            ]),
        )
        self.assertEqual(sentences.errors, [])


class TestManifestAndRemovedColumn(unittest.TestCase):
    def test_removing_review_does_not_reuse_its_name_for_an_extra_column(self):
        data = dedent("""\
            """ + HEADER_CONF + """
            # sent_id = s3
            1\ta\t""" + STD + """\t5
            2\tb\t""" + STD + """\t_
        """)
        # A later delivery segment that drops REVIEW: CONF is a source label
        # here, and no column may be silently re-named REVIEW.
        sentence = parse(data, segment_manifest=[{"conf": TAG_COLUMN}])[0]
        self.assertEqual(sentence[0]["conf"], "5")
        self.assertEqual(sentence[1]["conf"], "_")
        self.assertNotIn("review", sentence[0])
        self.assertNotIn("review_reason", sentence[0])

    def test_custom_manifest_overrides_the_default_segment_typing(self):
        data = dedent("""\
            # global.columns = ID FORM CONF
            1\ta\t0
        """)
        manifest = [{"conf": TAG_COLUMN}]
        sentence = parse(data, segment_manifest=manifest)[0]
        self.assertEqual(sentence[0]["conf"], "0")
        self.assertNotIn("confidence", sentence[0])

    def test_segments_beyond_the_manifest_default_to_verbatim_tags(self):
        data = dedent("""\
            # global.columns = ID FORM CONF
            1\ta\t0

            # global.columns = ID FORM CONF
            1\tb\t1
        """)
        sentences = parse(data, segment_manifest=[])
        self.assertEqual(sentences[0][0]["conf"], "0")
        self.assertEqual(sentences[1][0]["conf"], "1")
        self.assertEqual(sentences.errors, [])


class TestModelErrorContainers(unittest.TestCase):
    def test_tokenlist_tracks_and_copies_errors(self):
        error = QuarantineError(3, "2\tb", 3, REASON_WRONG_COLUMN_COUNT)
        tokenlist = TokenList([Token([("id", 1)])], errors=[error])
        self.assertEqual(tokenlist.errors, [error])
        self.assertEqual(tokenlist.copy().errors, [error])
        tokenlist.clear()
        self.assertEqual(tokenlist.errors, [])

    def test_sentencelist_tracks_and_copies_errors(self):
        error = QuarantineError(1, "bad", 2, REASON_EXTRA_COLUMNS)
        sentences = SentenceList([], errors=[error])
        self.assertEqual(sentences.errors, [error])
        self.assertEqual(sentences.copy().errors, [error])
        sentences.clear()
        self.assertEqual(sentences.errors, [])

    def test_sentence_generator_exposes_the_shared_ledger(self):
        error = QuarantineError(1, "bad", 2, REASON_WRONG_COLUMN_COUNT)

        def items():
            yield TokenList()

        generator = SentenceGenerator(items(), errors=[error])
        list(generator)
        self.assertEqual(generator.errors, [error])

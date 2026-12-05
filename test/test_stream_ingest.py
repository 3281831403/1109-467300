# -*- coding: utf-8 -*-
"""Streaming ingestion tests for pylatexenc.ingest.

These tests encode the delayed-piece / field-seal scenario from the GSB1109
task specification:

* a settleable title is emitted before the seal;
* ``\\al`` + ``pha`` is signed as one ``alpha`` control word with both byte
  ranges when the seal confirms the same TeX column;
* a column switch settles the old column as ``al`` and inserts a separately
  recorded handoff ``{}`` before the new ordinary column's ``pha``;
* ``e`` + combining accent composes only across a confirmed same column;
* the original ``%`` comment newline keeps the next column readable;
* seam review exposes sources that were still unconfirmed at the time.
"""

from __future__ import print_function, absolute_import, unicode_literals

import dataclasses
import json
import unittest

from pylatexenc.ingest import (
    BatchReplacements,
    ByteSpan,
    Chunk,
    COLUMN_SWITCH,
    PROVENANCE_HANDOFF,
    PROVENANCE_MANIFEST,
    PROVENANCE_NORMALIZED,
    PROVENANCE_VERBATIM,
    Seal,
    StreamingIngestor,
    TEX_COLUMN,
    ORDINARY_COLUMN,
    run_stream,
    self_check,
)
from pylatexenc.streaming import StreamingIngestor as StreamingIngestorFromTop
from pylatexenc.latexencode.ingest import StreamingIngestor as StreamingIngestorFromLenc
from pylatexenc.latexencode.streaming import StreamingIngestor as StreamingIngestorFromLencStream
from pylatexenc.latexwalker.streaming import StreamingIngestor as StreamingIngestorFromWalker

from pylatexenc.latexwalker import LatexWalker, LatexCommentNode, LatexMacroNode, LatexCharsNode
from pylatexenc.latex2text import LatexNodes2Text


TITLE = "A Settled Catalog Title"
COMBINING_ACUTE = "\N{COMBINING ACUTE ACCENT}"
PRECOMPOSED_E_ACUTE = "\N{LATIN SMALL LETTER E WITH ACUTE}"


def build_alpha_case(replacement_rules=()):
    receiver = StreamingIngestor(replacements=replacement_rules)
    receiver.feed(
        TITLE, chunk_id="title-1", field="title", kind=ORDINARY_COLUMN, settled=True
    )
    receiver.feed(
        r"\al", chunk_id="al-1", field="tex", kind=TEX_COLUMN, verbatim=True
    )
    receiver.feed("pha", chunk_id="pha-1", field="tex", kind=TEX_COLUMN)
    return receiver


def seam_dict(review, after_chunk):
    matches = [seam for seam in review["seams"] if seam["after_chunk"] == after_chunk]
    assert len(matches) == 1, review["seams"]
    return matches[0]


class TestStreamingIngestScenario(unittest.TestCase):

    def test_import_paths_share_implementation(self):
        self.assertIs(StreamingIngestorFromTop, StreamingIngestor)
        self.assertIs(StreamingIngestorFromLenc, StreamingIngestor)
        self.assertIs(StreamingIngestorFromLencStream, StreamingIngestor)
        self.assertIs(StreamingIngestorFromWalker, StreamingIngestor)

    def test_self_check_passes(self):
        self.assertTrue(self_check())

    def test_title_emitted_before_seal_and_seam_held(self):
        receiver = build_alpha_case()

        self.assertEqual(receiver.output, TITLE)
        self.assertEqual(len(receiver.ledger), 1)
        title_entry = receiver.ledger.entries[0]
        self.assertEqual(title_entry.name, "segment:title-1")
        self.assertEqual(title_entry.text, TITLE)
        self.assertEqual(title_entry.field, "title")
        self.assertEqual(
            title_entry.spans, (ByteSpan("title-1", 0, len(TITLE.encode("utf-8"))),)
        )
        self.assertEqual(title_entry.provenance, PROVENANCE_NORMALIZED)

        self.assertEqual(receiver.pending_text, r"\alpha")
        self.assertFalse(
            any(entry.name == "alpha" for entry in receiver.ledger.entries)
        )

        before = receiver.review()
        seam = seam_dict(before, "al-1")
        self.assertEqual(seam["status"], "open")
        source_ids = [source["chunk_id"] for source in seam["sources"]]
        self.assertEqual(source_ids, ["al-1", "pha-1"])
        self.assertTrue(all(source["confirmed"] is False for source in seam["sources"]))

        event_kinds = [event["kind"] for event in before["timeline"]]
        self.assertEqual(
            event_kinds, ["chunk", "emit", "chunk", "chunk"]
        )

    def test_same_column_seals_two_positions_into_one_alpha(self):
        receiver = build_alpha_case()
        entries_before = len(receiver.ledger)

        created = receiver.seal(
            Seal.same_column(
                "seal-same", after_chunk="al-1", field="tex", kind=TEX_COLUMN
            )
        )

        self.assertEqual(receiver.output, TITLE + r"\alpha")
        self.assertEqual(len(receiver.ledger), entries_before + 1)
        self.assertEqual(len(created), 1)

        alpha = receiver.ledger.entries[-1]
        self.assertEqual(alpha.name, "alpha")
        self.assertEqual(alpha.kind, "control")
        self.assertEqual(alpha.text, r"\alpha")
        self.assertEqual(alpha.field, "tex")
        self.assertEqual(alpha.seal_id, "seal-same")
        self.assertTrue(alpha.confirmed)
        self.assertEqual(
            [span.chunk_id for span in alpha.spans], ["al-1", "pha-1"]
        )
        self.assertEqual((alpha.spans[0].start, alpha.spans[0].end), (0, 3))
        self.assertEqual((alpha.spans[1].start, alpha.spans[1].end), (0, 3))
        self.assertEqual(alpha.source_chunk_ids, ("al-1", "pha-1"))

        review = receiver.review()
        seam = seam_dict(review, "al-1")
        self.assertEqual(seam["status"], "confirmed_same_column")
        self.assertEqual(seam["resolution"], "same")
        self.assertEqual(seam["seal_id"], "seal-same")
        self.assertTrue(all(source["confirmed"] for source in seam["sources"]))
        self.assertEqual(seam["entry_seqs"], [alpha.seq])

        timeline = review["timeline"]
        seal_clock = next(e["clock"] for e in timeline if e["kind"] == "seal")
        alpha_clock = alpha.clock
        self.assertGreater(alpha_clock, seal_clock)
        self.assertTrue(
            any(e["kind"] == "seal" and e["resolution"] == "same" for e in timeline)
        )

        nodes, _pos, _length = LatexWalker(receiver.output).get_latex_nodes()
        macros = [node for node in nodes if isinstance(node, LatexMacroNode)]
        self.assertEqual([node.macroname for node in macros], ["alpha"])
        rendered = LatexNodes2Text().latex_to_text(receiver.output)
        self.assertIn("\N{GREEK SMALL LETTER ALPHA}", rendered)

    def test_switch_column_settles_al_and_records_handoff_braces(self):
        receiver = build_alpha_case([("pha", "PHA")])
        receiver.seal(
            Seal.new_column(
                "seal-switch",
                after_chunk="al-1",
                field="tex",
                kind=TEX_COLUMN,
                new_field="ordinary-2",
                new_kind=ORDINARY_COLUMN,
            )
        )

        self.assertEqual(receiver.output, TITLE + r"\al{}PHA")

        by_name = {}
        for entry in receiver.ledger.entries:
            by_name.setdefault(entry.name, []).append(entry)

        al_entries = by_name["al"]
        self.assertEqual(len(al_entries), 1)
        al = al_entries[0]
        self.assertEqual(al.kind, "control")
        self.assertEqual(al.text, r"\al")
        self.assertEqual(al.field, "tex")
        self.assertEqual(al.seal_id, "seal-switch")
        self.assertEqual([span.chunk_id for span in al.spans], ["al-1"])
        self.assertEqual(al.provenance, PROVENANCE_VERBATIM)

        handoffs = [e for e in receiver.ledger.entries if e.provenance == PROVENANCE_HANDOFF]
        self.assertEqual(len(handoffs), 1)
        handoff = handoffs[0]
        self.assertEqual(handoff.text, "{}")
        self.assertEqual(handoff.spans, ())
        self.assertEqual(handoff.name, "handoff:empty-braces")
        self.assertEqual(handoff.meta["generated_by"], "handoff")
        self.assertEqual(handoff.meta["reason"], "column_boundary_control_word_delimiter")
        self.assertEqual(handoff.seal_id, "seal-switch")

        pha_entries = [e for e in receiver.ledger.entries if e.text == "PHA"]
        self.assertEqual(len(pha_entries), 1)
        pha = pha_entries[0]
        self.assertEqual(pha.kind, "word")
        self.assertEqual(pha.field, "ordinary-2")
        self.assertEqual(pha.provenance, PROVENANCE_NORMALIZED)
        self.assertEqual([span.chunk_id for span in pha.spans], ["pha-1"])
        self.assertEqual(pha.meta["source_text"], "pha")

        texts = [entry.text for entry in receiver.ledger.entries]
        self.assertEqual("".join(texts), receiver.output)
        self.assertLess(al.seq, handoff.seq)
        self.assertLess(handoff.seq, pha.seq)

        review = receiver.review()
        seam = seam_dict(review, "al-1")
        self.assertEqual(seam["status"], "confirmed_column_switch")
        self.assertEqual(seam["resolution"], COLUMN_SWITCH)
        self.assertIn(al.seq, seam["entry_seqs"])
        self.assertIn(handoff.seq, seam["entry_seqs"])
        self.assertIn(pha.seq, seam["entry_seqs"])

        nodes, _pos, _length = LatexWalker(receiver.output).get_latex_nodes()
        macros = [node for node in nodes if isinstance(node, LatexMacroNode)]
        self.assertEqual([node.macroname for node in macros], ["al"])
        self.assertFalse(any(node.macroname == "alpha" for node in macros))

    def test_switch_without_replacements_keeps_literal_pha(self):
        receiver = build_alpha_case()
        receiver.seal(
            Seal.new_column(
                "seal-switch", after_chunk="al-1",
                field="tex", kind=TEX_COLUMN, new_field="ordinary-2",
            )
        )
        self.assertEqual(receiver.output, TITLE + r"\al{}pha")
        self.assertEqual(
            [e.text for e in receiver.ledger.entries if e.kind == "word"], ["pha"]
        )

    def test_teax_column_bytes_are_not_rewritten_by_replacements(self):
        receiver = StreamingIngestor(
            replacements=[("al", "REPLACED-AL"), ("pha", "REPLACED-PHA")]
        )
        receiver.feed(r"\al", chunk_id="al-1", field="tex", kind=TEX_COLUMN, verbatim=True)
        receiver.feed("pha", chunk_id="pha-1", field="tex", kind=TEX_COLUMN)
        receiver.seal(Seal.same_column("s", after_chunk="al-1", field="tex", kind=TEX_COLUMN))
        self.assertEqual(receiver.output, r"\alpha")
        self.assertEqual(
            [e.text for e in receiver.ledger.entries if e.name == "alpha"], [r"\alpha"]
        )

    def test_ordered_short_word_replacements_apply_in_order(self):
        rules = BatchReplacements([("a", "b"), ("b", "c")])
        receiver = StreamingIngestor(replacements=rules)
        receiver.feed("a", chunk_id="w-1", field="ord", kind=ORDINARY_COLUMN, settled=True)
        self.assertEqual(receiver.output, "c")

        receiver2 = StreamingIngestor(replacements=[("al", "AL"), ("pha", "PHA")])
        receiver2.feed("al pha", chunk_id="w-2", field="ord", kind=ORDINARY_COLUMN, settled=True)
        self.assertEqual(receiver2.output, "AL PHA")

        receiver3 = StreamingIngestor(
            replacements=[(__import__("re").compile(r"pha"), "PH?")]
        )
        receiver3.feed("pha", chunk_id="w-3", field="ord", kind=ORDINARY_COLUMN, settled=True)
        self.assertEqual(receiver3.output, "PH?")

    def test_combining_accent_composes_only_in_same_column(self):
        same = StreamingIngestor()
        same.feed("e", chunk_id="e-1", kind=ORDINARY_COLUMN)
        same.feed(COMBINING_ACUTE, chunk_id="ac-1", kind=ORDINARY_COLUMN)
        self.assertEqual(same.pending_text, "e" + COMBINING_ACUTE)
        same.seal(Seal.same_column("seal-ac", after_chunk="e-1", kind=ORDINARY_COLUMN))
        self.assertEqual(same.output, PRECOMPOSED_E_ACUTE)
        self.assertEqual(len(same.ledger.entries), 1)
        composed = same.ledger.entries[0]
        self.assertEqual(composed.text, PRECOMPOSED_E_ACUTE)
        self.assertEqual(
            [span.chunk_id for span in composed.spans], ["e-1", "ac-1"]
        )

        split = StreamingIngestor()
        split.feed("e", chunk_id="e-1", kind=ORDINARY_COLUMN)
        split.feed(COMBINING_ACUTE, chunk_id="ac-1", kind=ORDINARY_COLUMN)
        split.seal(
            Seal.new_column("seal-ac2", after_chunk="e-1", new_kind=ORDINARY_COLUMN)
        )
        self.assertEqual(split.output, "e" + COMBINING_ACUTE)
        self.assertNotIn(PRECOMPOSED_E_ACUTE, split.output)
        self.assertEqual(
            [entry.text for entry in split.ledger.entries], ["e", COMBINING_ACUTE]
        )
        self.assertFalse(
            any(entry.provenance == PROVENANCE_HANDOFF for entry in split.ledger.entries)
        )

    def test_comment_newline_keeps_next_column_readable(self):
        source = "% bibliography note\nNextColumn"
        source_bytes = source.encode("utf-8")
        receiver = StreamingIngestor()
        receiver.feed(source, chunk_id="cmt-1", field="tex", kind=TEX_COLUMN, settled=True)
        self.assertEqual(receiver.output, source)
        segment_entry = receiver.ledger.entries[0]
        self.assertEqual(segment_entry.text, source)
        self.assertEqual(
            segment_entry.spans, (ByteSpan("cmt-1", 0, len(source_bytes)),)
        )

        nodes, _pos, _length = LatexWalker(receiver.output).get_latex_nodes()
        comments = [node for node in nodes if isinstance(node, LatexCommentNode)]
        chars = [node for node in nodes if isinstance(node, LatexCharsNode)]
        self.assertEqual(len(comments), 1)
        self.assertEqual(comments[0].comment, " bibliography note")
        self.assertEqual(comments[0].comment_post_space, "\n")
        self.assertEqual([node.chars for node in chars], ["NextColumn"])

    def test_streaming_comment_fragment_keeps_its_newline(self):
        receiver = StreamingIngestor()
        receiver.feed("% bibliography note\n", chunk_id="cmt-1", field="tex", kind=TEX_COLUMN)
        comment_entry = receiver.ledger.entries[0]
        self.assertEqual(comment_entry.kind, "comment")
        self.assertTrue(comment_entry.text.endswith("\n"))
        self.assertEqual(comment_entry.text, "% bibliography note\n")
        receiver.feed("NextColumn", chunk_id="next-1", field="bib", kind=ORDINARY_COLUMN)
        receiver.close()
        self.assertTrue(receiver.output.startswith("% bibliography note\nNextColumn"))
        nodes, _pos, _length = LatexWalker(receiver.output).get_latex_nodes()
        comment = next(node for node in nodes if isinstance(node, LatexCommentNode))
        self.assertEqual(comment.comment_post_space, "\n")
        self.assertIn("NextColumn", [n.chars for n in nodes if isinstance(n, LatexCharsNode)])

    def test_split_comment_newline_is_preserved_across_pieces(self):
        receiver = StreamingIngestor()
        receiver.feed("% note", chunk_id="c1", field="tex", kind=TEX_COLUMN)
        self.assertEqual(receiver.output, "")
        self.assertEqual(receiver.pending_text, "% note")
        receiver.feed("\nNext", chunk_id="c2", field="tex", kind=TEX_COLUMN)
        receiver.close()
        self.assertEqual(receiver.output, "% note\nNext")

        nodes, _pos, _length = LatexWalker(receiver.output).get_latex_nodes()
        comment = next(node for node in nodes if isinstance(node, LatexCommentNode))
        chars = [node.chars for node in nodes if isinstance(node, LatexCharsNode)]
        self.assertEqual(comment.comment, " note")
        self.assertEqual(comment.comment_post_space, "\n")
        self.assertEqual(chars, ["Next"])

    def test_verified_tex_segment_is_byte_for_byte(self):
        raw = r"\textbf{Café} % remark" + "\n"
        raw_bytes = raw.encode("utf-8")
        receiver = StreamingIngestor()
        receiver.feed_chunk(
            Chunk("verified-1", raw_bytes, field="bib", kind=TEX_COLUMN, verified=True)
        )
        entry = receiver.ledger.entries[0]
        self.assertEqual(entry.provenance, PROVENANCE_MANIFEST)
        self.assertEqual(entry.text.encode("utf-8"), raw_bytes)
        self.assertEqual(entry.spans, (ByteSpan("verified-1", 0, len(raw_bytes)),))

    def test_ledger_is_append_only_and_records_are_immutable(self):
        receiver = build_alpha_case()
        receiver.seal(Seal.same_column("s", after_chunk="al-1", field="tex"))
        alpha = receiver.ledger.entries[-1]
        with self.assertRaises(dataclasses.FrozenInstanceError):
            alpha.text = r"\beta"  # type: ignore[misc]
        with self.assertRaises(AttributeError):
            receiver.ledger.entries = ()  # type: ignore[attr-defined]
        self.assertTrue(hasattr(receiver.ledger, "append"))
        self.assertFalse(hasattr(receiver.ledger, "update"))
        self.assertFalse(hasattr(receiver.ledger, "delete"))
        json.dumps(receiver.review())

    def test_close_without_seal_keeps_uncertainty_visible(self):
        receiver = StreamingIngestor()
        receiver.feed(TITLE, chunk_id="title-1", field="title",
                      kind=ORDINARY_COLUMN, settled=True)
        receiver.feed(r"\al", chunk_id="al-1", field="tex", kind=TEX_COLUMN, verbatim=True)
        receiver.feed("pha", chunk_id="pha-1", field="tex", kind=TEX_COLUMN)
        entries = receiver.close()
        self.assertEqual(receiver.output, TITLE + r"\alpha")
        alpha = [e for e in entries if e.name == "alpha"][0]
        self.assertFalse(alpha.confirmed)
        self.assertEqual(alpha.provenance, "provisional")
        seam = seam_dict(receiver.review(), "al-1")
        self.assertEqual(seam["status"], "closed_unresolved")

    def test_scripted_run_stream_helper(self):
        result = run_stream(
            [
                Chunk("title-1", TITLE, field="title", kind=ORDINARY_COLUMN, settled=True),
                Chunk("al-1", r"\al", field="tex", kind=TEX_COLUMN, verbatim=True),
                Chunk("pha-1", "pha", field="tex", kind=TEX_COLUMN),
                Seal.new_column(
                    "seal", after_chunk="al-1", field="tex", kind=TEX_COLUMN,
                    new_field="new-col", new_kind=ORDINARY_COLUMN,
                ),
                ("close",),
            ],
            replacements=[("pha", "P")],
        )
        self.assertEqual(result.output, TITLE + r"\al{}P")
        self.assertEqual(len(result.ledger), 4)
        self.assertTrue(any(s["status"] == "confirmed_column_switch"
                            for s in result.review["seams"]))

    def test_piece_end_without_seal_keeps_control_word_held(self):
        receiver = StreamingIngestor()
        receiver.feed(
            TITLE, chunk_id="title-1", field="title", kind=ORDINARY_COLUMN, settled=True
        )
        receiver.feed(r"\al", chunk_id="al-1", field="tex", kind=TEX_COLUMN, verbatim=True)
        receiver.piece_end("al-1")
        self.assertEqual(receiver.output, TITLE)
        self.assertEqual(receiver.pending_text, r"\al")
        self.assertEqual(len(receiver.ledger), 1)
        self.assertEqual(
            [event["kind"] for event in receiver.timeline()],
            ["chunk", "emit", "chunk", "piece_end"],
        )

    def test_on_emit_callback_fires_at_signing_time(self):
        emitted = []
        receiver = StreamingIngestor(on_emit=emitted.append)
        receiver.feed(
            TITLE, chunk_id="title-1", field="title", kind=ORDINARY_COLUMN, settled=True
        )
        self.assertEqual([entry.name for entry in emitted], ["segment:title-1"])
        receiver.feed(r"\al", chunk_id="al-1", field="tex", kind=TEX_COLUMN, verbatim=True)
        receiver.feed("pha", chunk_id="pha-1", field="tex", kind=TEX_COLUMN)
        self.assertEqual([entry.name for entry in emitted], ["segment:title-1"])
        receiver.seal(Seal.same_column("s", after_chunk="al-1", field="tex", kind=TEX_COLUMN))
        self.assertEqual([entry.name for entry in emitted], ["segment:title-1", "alpha"])
        self.assertIs(emitted[-1], receiver.ledger.entries[-1])

    def test_invalid_events_raise(self):
        receiver = StreamingIngestor()
        with self.assertRaises(Exception):
            receiver.seal(Seal("bad", resolution="maybe"))
        with self.assertRaises(Exception):
            receiver.feed(None)
        with self.assertRaises(Exception):
            receiver.feed_chunk(Chunk("dup", "x"))
            receiver.feed_chunk(Chunk("dup", "y"))


if __name__ == "__main__":
    unittest.main()

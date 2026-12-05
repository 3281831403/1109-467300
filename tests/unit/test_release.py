"""
Tests for the release preflight over licensed CoNLL-U interviews.
"""

import pytest

from pyconll.release import (
    AppendixEntry,
    PhraseEntry,
    PreflightError,
    PreflightReport,
    RecordKey,
    SentenceInput,
    Span,
    TokenCoverage,
    WordEntry,
    preflight,
)

SOURCE_A = (
    "# sent_id = fr-001\n"
    "# text = I saw New York.\n"
    "1	I	I	PRON	_	_	2	nsubj	_	_\n"
    "2	saw	see	VERB	_	_	0	root	_	_\n"
    "3-4	New York	_	_	_	_	_	_	_	_\n"
    "3	New	new	PROPN	_	_	4	compound	_	_\n"
    "4	York	york	PROPN	_	_	2	obj	_	_\n"
    "5	.	.	PUNCT	_	_	2	punct	_	_\n"
    "5.1	gone	go	VERB	_	_	2	orphan	_	_\n"
    "5.2	home	home	NOUN	_	_	2	orphan	_	_\n"
    "\n"
    "# sent_id = fr-002\n"
    "# text = She left home.\n"
    "1	She	she	PRON	_	_	2	nsubj	_	_\n"
    "2-3	left home	_	_	_	_	_	_	_	_\n"
    "2	left	leave	VERB	_	_	0	root	_	_\n"
    "3	home	home	NOUN	_	_	2	obj	_	_\n"
    "4	.	.	PUNCT	_	_	2	punct	_	_\n"
)

SOURCE_B = (
    "# sent_id = fr-001\n"
    "# text = I saw New York.\n"
    "1	I	I	PRON	_	_	2	nsubj	_	_\n"
    "2	saw	see	VERB	_	_	0	root	_	_\n"
    "3-4	New York	_	_	_	_	_	_	_	_\n"
    "3	New	new	PROPN	_	_	4	compound	_	_\n"
    "4	York	york	PROPN	_	_	2	obj	_	_\n"
    "5	.	.	PUNCT	_	_	2	punct	_	_\n"
)

COVERAGE_FR_001 = (
    TokenCoverage("1", Span(0, 1)),
    TokenCoverage("2", Span(2, 5)),
    TokenCoverage(
        "3",
        Span(6, 9),
        extra_spans=(Span(9, 10),),
        detach_annotations=frozenset({"lemma"}),
    ),
    TokenCoverage("4", Span(10, 14)),
    TokenCoverage("5", Span(14, 15)),
)

COVERAGE_FR_002 = (
    TokenCoverage("1", Span(0, 3)),
    TokenCoverage(
        "2",
        Span(4, 8),
        extra_spans=(Span(8, 9),),
        detach_annotations=frozenset({"lemma"}),
    ),
    TokenCoverage("3", Span(9, 13)),
    TokenCoverage("4", Span(13, 14)),
)

PHRASEBOOK = (
    PhraseEntry("p-101", "source-a", "fr-001", "3-4"),
    PhraseEntry("p-102", "source-a", "fr-002", "2-3"),
    PhraseEntry("p-201", "source-b", "fr-001", "3-4"),
)


def build_inputs():
    return (
        SentenceInput(
            "source-a",
            "fr-001",
            (Span(0, 9), Span(10, 15)),
            COVERAGE_FR_001,
            movable_empty_nodes=frozenset({"5.1"}),
        ),
        SentenceInput("source-a", "fr-002", (Span(0, 14),), COVERAGE_FR_002),
        SentenceInput(
            "source-b",
            "fr-001",
            (Span(0, 10), Span(11, 15)),
            COVERAGE_FR_001,
        ),
    )


def build_sources():
    return {"source-a": SOURCE_A, "source-b": SOURCE_B}


def test_masked_text_keeps_line_and_positions():
    report = preflight(build_sources(), build_inputs(), PHRASEBOOK)

    by_key = {sentence.key: sentence for sentence in report.sentences}

    masked_a = by_key[RecordKey("source-a", "fr-001")]
    assert masked_a.original_text == "I saw New York."
    assert masked_a.masked_text == "I saw New█York."
    assert len(masked_a.masked_text) == len(masked_a.original_text)
    assert masked_a.masked_text[9] == "█"
    assert masked_a.masked_text[:9] == masked_a.original_text[:9]

    masked_b = by_key[RecordKey("source-b", "fr-001")]
    assert masked_b.masked_text == "I saw New █ork."
    assert len(masked_b.masked_text) == len(masked_b.original_text)

    fully_open = by_key[RecordKey("source-a", "fr-002")]
    assert fully_open.masked_text == "She left home."


def test_same_sent_id_across_sources_stays_two_records():
    report = preflight(build_sources(), build_inputs(), PHRASEBOOK)

    keys = {sentence.key for sentence in report.sentences}
    assert RecordKey("source-a", "fr-001") in keys
    assert RecordKey("source-b", "fr-001") in keys
    assert len(keys) == 3

    a_words = [entry for entry in report.word_entries if entry.key.source_id == "source-a"]
    b_words = [entry for entry in report.word_entries if entry.key.source_id == "source-b"]
    assert a_words and b_words
    assert all(entry.key.source_id == "source-b" for entry in b_words)


def test_word_desk_only_gets_licensed_basic_words():
    report = preflight(build_sources(), build_inputs(), PHRASEBOOK)

    ids = {(entry.key, entry.token_id) for entry in report.word_entries}
    assert all(token_id not in {"3-4", "5.1", "5.2"} for _, token_id in ids)

    key_a = RecordKey("source-a", "fr-001")
    a_entries = {entry.token_id: entry for entry in report.word_entries if entry.key == key_a}
    assert set(a_entries) == {"1", "2", "3", "4", "5"}
    assert a_entries["3"].form == "New"
    assert a_entries["3"].lemma == "new"
    assert a_entries["2"].lemma is None
    assert a_entries["4"].form == "York"

    key_b = RecordKey("source-b", "fr-001")
    b_entries = {entry.token_id: entry for entry in report.word_entries if entry.key == key_b}
    assert "4" not in b_entries
    assert "3" in b_entries


def test_mwt_phrase_blocked_by_subword_space_blocks_literal():
    report = preflight(build_sources(), build_inputs(), PHRASEBOOK)

    decisions = {decision.surface_id: decision for decision in report.phrase_decisions}

    blocked = decisions["p-101"]
    assert not blocked.allowed
    assert blocked.literal_span == Span(6, 14)
    assert blocked.mwt_surface == "New York"
    assert blocked.blocking_offset == 9
    assert blocked.blocking_kind == "space"

    character_blocked = decisions["p-201"]
    assert not character_blocked.allowed
    assert character_blocked.blocking_offset == 10
    assert character_blocked.blocking_kind == "character"

    allowed = decisions["p-102"]
    assert allowed.allowed
    assert allowed.blocking_offset is None
    assert allowed.mwt_surface == "left home"

    assert report.allowed_phrase_refs == ["p-102"]
    assert report.rejected_phrase_refs == ["p-101", "p-201"]


def test_subword_entries_never_carry_blocked_mwt_literal():
    report = preflight(build_sources(), build_inputs(), PHRASEBOOK)
    assert report.find_surface_leaks() == []

    key = RecordKey("source-a", "fr-001")
    leaking_report = PreflightReport(
        phrase_decisions=list(report.phrase_decisions),
        word_entries=[
            WordEntry(key=key, token_id="3", form="New York", lemma=None),
        ],
    )
    leaks = leaking_report.find_surface_leaks()
    assert len(leaks) == 1
    assert leaks[0].form == "New York"


def test_empty_nodes_go_to_appendix_without_touching_body():
    report = preflight(build_sources(), build_inputs(), PHRASEBOOK)

    key = RecordKey("source-a", "fr-001")
    entries = [entry for entry in report.appendix if entry.key == key]
    assert entries == [
        AppendixEntry(key, "5.1", "5", True, 0),
        AppendixEntry(key, "5.2", "5", False, 1),
    ]

    sentence = next(item for item in report.sentences if item.key == key)
    assert "5.1" in sentence.observed_token_ids
    assert "5.2" in sentence.observed_token_ids

    word_ids = {entry.token_id for entry in report.word_entries if entry.key == key}
    assert "5.1" not in word_ids and "5.2" not in word_ids


def test_two_movable_empty_nodes_under_one_anchor_rejected():
    inputs = list(build_inputs())
    inputs[0] = SentenceInput(
        "source-a",
        "fr-001",
        (Span(0, 9), Span(10, 15)),
        COVERAGE_FR_001,
        movable_empty_nodes=frozenset({"5.1", "5.2"}),
    )

    with pytest.raises(PreflightError):
        preflight(build_sources(), inputs, PHRASEBOOK)


def test_license_outside_text_rejected():
    inputs = [
        SentenceInput("source-a", "fr-002", (Span(0, 99),), COVERAGE_FR_002),
    ]
    with pytest.raises(PreflightError):
        preflight(build_sources(), inputs, ())


def test_coverage_span_must_match_reread_form():
    bad_coverage = (TokenCoverage("1", Span(0, 2)),) + COVERAGE_FR_001[1:]
    inputs = [
        SentenceInput("source-a", "fr-002", (Span(0, 14),), bad_coverage),
    ]
    with pytest.raises(PreflightError):
        preflight(build_sources(), inputs, ())


def test_phrasebook_unknown_sentence_rejected():
    phrasebook = (PhraseEntry("p-x", "source-a", "missing", "1-2"),)
    with pytest.raises(PreflightError):
        preflight(build_sources(), build_inputs(), phrasebook)


def test_unknown_movable_empty_node_rejected():
    inputs = [
        SentenceInput(
            "source-a",
            "fr-002",
            (Span(0, 14),),
            COVERAGE_FR_002,
            movable_empty_nodes=frozenset({"9.1"}),
        ),
    ]
    with pytest.raises(PreflightError):
        preflight(build_sources(), inputs, ())


def test_duplicate_phrase_surface_id_rejected():
    phrasebook = (
        PhraseEntry("p-dup", "source-a", "fr-002", "2-3"),
        PhraseEntry("p-dup", "source-b", "fr-001", "3-4"),
    )
    with pytest.raises(PreflightError):
        preflight(build_sources(), build_inputs(), phrasebook)


def test_report_to_dict_is_serializable():
    report = preflight(build_sources(), build_inputs(), PHRASEBOOK)
    dumped = report.to_dict()

    assert {item["key"]["source_id"] for item in dumped["sentences"]} == {"source-a", "source-b"}
    assert dumped["rejected_phrase_refs"] == ["p-101", "p-201"]
    blocked = next(
        item for item in dumped["phrase_decisions"] if item["surface_id"] == "p-101"
    )
    assert blocked["allowed"] is False
    assert blocked["key"] == {"source_id": "source-a", "sent_id": "fr-001"}
    assert blocked["literal_span"] == {"start": 6, "end": 14}

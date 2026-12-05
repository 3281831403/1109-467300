"""
Release preflight for delivering licensed portions of CoNLL-U interviews.

The archive sends a selection of interviews from two sources to the indexing desk.
Licenses are granted as character ranges over the original ``# text`` comment. The
original text must keep its line and character positions; only characters that are
not cleared for release may be masked.

Downstream consumers have different contracts:

- The retrieval desk queries an existing phrasebook by the surface id of multiword
  token (MWT) entries. A phrase may only survive when every character of its literal
  span, including spaces owned by another subword, is licensed.
- The word form desk only pulls basic words. Empty nodes live in a separate appendix
  and never alter the sentence body.
- Each real token carries the original spans it may cover and which of its
  annotations (for example its lemma) may be detached from the layer above.

All offsets are half open character offsets relative to the sentence's original
``# text`` value.
"""

from dataclasses import dataclass, field
from typing import Iterator, Optional, Sequence

from pyconll.conllu import Sentence, Token, conllu

DEFAULT_MASK_CHAR = "█"


class PreflightError(ValueError):
    """
    Raised when an input to the release preflight is internally inconsistent.

    Examples are licenses outside the original text, coverage spans that do not match
    the token forms re-read by pyconll, or more than one movable empty node under the
    same anchor.
    """


@dataclass(frozen=True)
class Span:
    """
    A half open character span over the original sentence text.
    """

    start: int
    end: int

    def __post_init__(self) -> None:
        if not isinstance(self.start, int) or not isinstance(self.end, int):
            raise PreflightError("Span boundaries must be integers.")
        if self.start < 0 or self.end < self.start:
            raise PreflightError(f"Illegal span boundaries: {self.start}-{self.end}.")

    def __len__(self) -> int:
        return self.end - self.start

    def __iter__(self) -> Iterator[int]:
        yield self.start
        yield self.end


@dataclass(frozen=True)
class TokenCoverage:
    """
    The original spans a real token may cover, along with its detachment rights.

    ``word_span`` covers the token form itself. ``extra_spans`` covers adjacent
    characters the business assigns to the token, typically spaces. A span in
    ``detach_annotations`` names an annotation (for example ``"lemma"``) that may be
    released independently even when the enclosing multiword token is not.
    """

    token_id: str
    word_span: Span
    extra_spans: tuple[Span, ...] = ()
    detach_annotations: frozenset[str] = frozenset()

    @property
    def all_spans(self) -> tuple[Span, ...]:
        return (self.word_span,) + tuple(self.extra_spans)


@dataclass(frozen=True)
class PhraseEntry:
    """
    A phrasebook entry on the retrieval desk, keyed by its multiword surface id.
    """

    surface_id: str
    source_id: str
    sent_id: str
    mwt_id: str


@dataclass(frozen=True)
class SentenceInput:
    """
    The business rules for one sentence coming from one source.
    """

    source_id: str
    sent_id: str
    licenses: tuple[Span, ...]
    coverage: tuple[TokenCoverage, ...]
    movable_empty_nodes: frozenset[str] = frozenset()


@dataclass(frozen=True)
class RecordKey:
    """
    The provenance key of an original record.

    The source is part of the identity: identical text and sentence final punctuation
    coming from the two sources remain two separate original records.
    """

    source_id: str
    sent_id: str


@dataclass(frozen=True)
class WordEntry:
    """
    A releasable basic word entry for the word form desk.

    Multiword token lines and empty nodes never produce entries. The lemma is only
    populated when the word's own characters are fully licensed and the lemma
    annotation was allowed to detach.
    """

    key: RecordKey
    token_id: str
    form: str
    lemma: Optional[str]


@dataclass(frozen=True)
class PhraseDecision:
    """
    The preflight decision for one phrasebook entry.
    """

    surface_id: str
    key: RecordKey
    mwt_id: str
    allowed: bool
    literal_span: Span
    mwt_surface: str
    blocking_offset: Optional[int] = None
    blocking_kind: Optional[str] = None


@dataclass(frozen=True)
class AppendixEntry:
    """
    An empty node carried in the appendix without touching the sentence body.

    At most one entry per anchor may have ``may_move`` set. Entries that may not move
    keep their original id and position.
    """

    key: RecordKey
    empty_node_id: str
    anchor_id: str
    may_move: bool
    appendix_index: int


@dataclass(frozen=True)
class SentenceRelease:
    """
    The masked view of one original sentence.
    """

    key: RecordKey
    original_text: str
    masked_text: str
    observed_token_ids: tuple[str, ...]


@dataclass
class PreflightReport:
    """
    The full preflight result across every source and phrasebook entry.
    """

    sentences: list[SentenceRelease] = field(default_factory=list)
    word_entries: list[WordEntry] = field(default_factory=list)
    phrase_decisions: list[PhraseDecision] = field(default_factory=list)
    appendix: list[AppendixEntry] = field(default_factory=list)

    @property
    def rejected_phrase_refs(self) -> list[str]:
        """
        The phrase surface ids whose references cannot remain on the retrieval desk.
        """
        return [decision.surface_id for decision in self.phrase_decisions if not decision.allowed]

    @property
    def allowed_phrase_refs(self) -> list[str]:
        """
        The phrase surface ids that still match a fully licensed literal span.
        """
        return [decision.surface_id for decision in self.phrase_decisions if decision.allowed]

    def find_surface_leaks(self) -> list[WordEntry]:
        """
        Find word entries that illegally carry a blocked multiword literal.

        A subword entry must never be a copy of the enclosing multiword surface,
        otherwise the retrieval desk could match a phrase whose literal span is not
        fully licensed.
        """
        blocked_surfaces = {
            decision.mwt_surface for decision in self.phrase_decisions if not decision.allowed
        }
        leaks = []
        for entry in self.word_entries:
            if entry.form in blocked_surfaces or entry.lemma in blocked_surfaces:
                leaks.append(entry)
        return leaks

    def to_dict(self) -> dict:
        """
        Serialize the report to plain dictionaries suitable for JSON output.
        """

        def dump(value):
            if isinstance(value, RecordKey):
                return {"source_id": value.source_id, "sent_id": value.sent_id}
            if isinstance(value, Span):
                return {"start": value.start, "end": value.end}
            if hasattr(value, "__dataclass_fields__"):
                return {name: dump(getattr(value, name)) for name in value.__dataclass_fields__}
            if isinstance(value, list):
                return [dump(item) for item in value]
            return value

        return {
            "sentences": [dump(sentence) for sentence in self.sentences],
            "word_entries": [dump(entry) for entry in self.word_entries],
            "phrase_decisions": [dump(decision) for decision in self.phrase_decisions],
            "appendix": [dump(entry) for entry in self.appendix],
            "rejected_phrase_refs": self.rejected_phrase_refs,
        }


def _licensed_positions(licenses: Sequence[Span], text_length: int) -> bytearray:
    """
    Build a per character flag array from the licensed ranges.
    """
    allowed = bytearray(text_length)
    for span in licenses:
        if span.end > text_length:
            raise PreflightError(
                f"License {span.start}-{span.end} exceeds text length {text_length}."
            )
        allowed[span.start : span.end] = b"\x01" * len(span)
    return allowed


def _is_fully_licensed(span: Span, allowed: bytearray) -> bool:
    return all(allowed[span.start : span.end])


def _first_unlicensed(span: Span, allowed: bytearray) -> int:
    for offset in range(span.start, span.end):
        if not allowed[offset]:
            return offset
    raise PreflightError(f"Span {span.start}-{span.end} is fully licensed.")


def _parse_sources(source_conllu: dict[str, str]) -> dict[RecordKey, Sentence]:
    """
    Re-read every source CoNLL-U with pyconll and index sentences by provenance key.
    """
    parsed: dict[RecordKey, Sentence] = {}
    for source_id, buffer in source_conllu.items():
        for sentence in conllu.load_from_string(buffer):
            sent_id = sentence.meta.get("sent_id")
            if not sent_id:
                raise PreflightError(
                    f"Sentence without sent_id in source {source_id!r} cannot be released."
                )
            key = RecordKey(source_id, sent_id)
            if key in parsed:
                raise PreflightError(f"Duplicate sentence key {key}.")
            parsed[key] = sentence
    return parsed


def _mwt_subword_ids(mwt_id: str) -> list[str]:
    start_text, end_text = mwt_id.split("-")
    return [str(index) for index in range(int(start_text), int(end_text) + 1)]


def _empty_anchor(empty_node_id: str) -> str:
    return empty_node_id.split(".")[0]


def _original_text(sentence: Sentence, key: RecordKey) -> str:
    """
    Return the original ``# text`` value, failing loudly when it is missing.
    """
    text = sentence.meta["text"]
    if text is None:
        raise PreflightError(f"Sentence {key} has no original text.")
    return text


def _build_sentence_release(
    sentence_input: SentenceInput,
    sentence: Sentence,
    allowed: bytearray,
    mask_char: str,
) -> SentenceRelease:
    text = _original_text(sentence, RecordKey(sentence_input.source_id, sentence_input.sent_id))

    masked = "".join(
        character if allowed[index] else mask_char for index, character in enumerate(text)
    )
    if len(masked) != len(text):
        raise PreflightError("Masking must preserve the original text length.")

    return SentenceRelease(
        key=RecordKey(sentence_input.source_id, sentence_input.sent_id),
        original_text=text,
        masked_text=masked,
        observed_token_ids=tuple(token.id for token in sentence.tokens),
    )


def _build_word_entries(
    sentence_input: SentenceInput,
    sentence: Sentence,
    tokens_by_id: dict[str, Token],
    allowed: bytearray,
) -> list[WordEntry]:
    entries: list[WordEntry] = []
    key = RecordKey(sentence_input.source_id, sentence_input.sent_id)
    text = _original_text(sentence, key)

    for coverage in sentence_input.coverage:
        token = tokens_by_id.get(coverage.token_id)
        if token is None:
            raise PreflightError(
                f"Coverage references unknown token {coverage.token_id} in {key}."
            )
        if token.is_multiword() or token.is_empty_node():
            raise PreflightError(
                f"Coverage may only target real tokens; {coverage.token_id} in {key} is not one."
            )
        if text[coverage.word_span.start : coverage.word_span.end] != token.form:
            raise PreflightError(
                f"Coverage span for {coverage.token_id} in {key} does not match its re-read form."
            )

        if not _is_fully_licensed(coverage.word_span, allowed):
            continue

        lemma = None
        if "lemma" in coverage.detach_annotations:
            lemma = token.lemma
        entries.append(
            WordEntry(
                key=key,
                token_id=coverage.token_id,
                form=text[coverage.word_span.start : coverage.word_span.end],
                lemma=lemma,
            )
        )

    return entries


def _build_phrase_decisions(
    sentence_input: SentenceInput,
    sentence: Sentence,
    tokens_by_id: dict[str, Token],
    coverage_by_id: dict[str, TokenCoverage],
    allowed: bytearray,
    phrasebook: Sequence[PhraseEntry],
) -> list[PhraseDecision]:
    decisions: list[PhraseDecision] = []
    key = RecordKey(sentence_input.source_id, sentence_input.sent_id)
    text = _original_text(sentence, key)

    for entry in phrasebook:
        if entry.source_id != key.source_id or entry.sent_id != key.sent_id:
            continue

        mwt_token = tokens_by_id.get(entry.mwt_id)
        if mwt_token is None or not mwt_token.is_multiword():
            raise PreflightError(
                f"Phrase {entry.surface_id} references non multiword id {entry.mwt_id} in {key}."
            )

        subword_coverage = []
        for subword_id in _mwt_subword_ids(entry.mwt_id):
            coverage = coverage_by_id.get(subword_id)
            if coverage is None:
                raise PreflightError(
                    f"Phrase {entry.surface_id} has no coverage for subword {subword_id}."
                )
            subword_coverage.append(coverage)

        literal_start = min(
            span.start for coverage in subword_coverage for span in coverage.all_spans
        )
        literal_end = max(span.end for coverage in subword_coverage for span in coverage.all_spans)
        literal_span = Span(literal_start, literal_end)
        literal_surface = text[literal_start:literal_end]
        if literal_surface != mwt_token.form:
            raise PreflightError(
                f"Re-read MWT form {mwt_token.form!r} does not match literal {literal_surface!r} "
                f"for phrase {entry.surface_id}."
            )

        if _is_fully_licensed(literal_span, allowed):
            decisions.append(
                PhraseDecision(
                    surface_id=entry.surface_id,
                    key=key,
                    mwt_id=entry.mwt_id,
                    allowed=True,
                    literal_span=literal_span,
                    mwt_surface=literal_surface,
                )
            )
        else:
            blocking_offset = _first_unlicensed(literal_span, allowed)
            blocking_kind = "space" if text[blocking_offset].isspace() else "character"
            decisions.append(
                PhraseDecision(
                    surface_id=entry.surface_id,
                    key=key,
                    mwt_id=entry.mwt_id,
                    allowed=False,
                    literal_span=literal_span,
                    mwt_surface=literal_surface,
                    blocking_offset=blocking_offset,
                    blocking_kind=blocking_kind,
                )
            )

    return decisions


def _build_appendix(
    sentence_input: SentenceInput, sentence: Sentence
) -> list[AppendixEntry]:
    key = RecordKey(sentence_input.source_id, sentence_input.sent_id)
    empty_nodes = [token for token in sentence.tokens if token.is_empty_node()]
    groups: dict[str, list[Token]] = {}
    for token in empty_nodes:
        groups.setdefault(_empty_anchor(token.id), []).append(token)

    empty_ids = {token.id for token in empty_nodes}
    unknown_movable = sentence_input.movable_empty_nodes - empty_ids
    if unknown_movable:
        raise PreflightError(
            f"Movable empty node ids {sorted(unknown_movable)} do not exist in {key}."
        )

    entries: list[AppendixEntry] = []
    appendix_index = 0
    for anchor_id in sorted(groups, key=int):
        group = sorted(groups[anchor_id], key=lambda token: token.id)
        movable = [token for token in group if token.id in sentence_input.movable_empty_nodes]
        if len(movable) > 1:
            raise PreflightError(
                f"At most one empty node under anchor {anchor_id} may move in {key}, "
                f"but {len(movable)} were marked movable."
            )
        for token in group:
            entries.append(
                AppendixEntry(
                    key=key,
                    empty_node_id=token.id,
                    anchor_id=anchor_id,
                    may_move=token.id in sentence_input.movable_empty_nodes,
                    appendix_index=appendix_index,
                )
            )
            appendix_index += 1
    return entries


def preflight(
    source_conllu: dict[str, str],
    sentence_inputs: Sequence[SentenceInput],
    phrasebook: Sequence[PhraseEntry],
    mask_char: str = DEFAULT_MASK_CHAR,
) -> PreflightReport:
    """
    Run the release preflight over the licensed interview sentences.

    Args:
        source_conllu: Mapping from source id to the original CoNLL-U text from that
            source.
        sentence_inputs: The licenses, token coverage and empty node movement rules
            for each sentence selected for release.
        phrasebook: The existing retrieval desk phrase entries, queried by surface id.
        mask_char: The single character used to replace every character that is not
            covered by a license.

    Returns:
        The report with masked sentence views, basic word entries, phrase decisions
        and the empty node appendix.

    Raises:
        PreflightError: If the business rules or the re-read CoNLL-U data are
            inconsistent.
    """
    if len(mask_char) != 1:
        raise PreflightError("The mask character must be a single character.")

    surface_ids = [entry.surface_id for entry in phrasebook]
    if len(surface_ids) != len(set(surface_ids)):
        duplicates = sorted(
            {surface_id for surface_id in surface_ids if surface_ids.count(surface_id) > 1}
        )
        raise PreflightError(f"Phrasebook surface ids must be unique; duplicates: {duplicates}.")

    parsed = _parse_sources(source_conllu)
    report = PreflightReport()

    for sentence_input in sentence_inputs:
        key = RecordKey(sentence_input.source_id, sentence_input.sent_id)
        sentence = parsed.get(key)
        if sentence is None:
            raise PreflightError(f"No re-read sentence found for {key}.")
        if sentence.meta.get("sent_id") != sentence_input.sent_id:
            raise PreflightError(f"sent_id mismatch for {key}.")

        text = sentence.meta["text"]
        if text is None:
            raise PreflightError(f"Sentence {key} has no original text.")

        allowed = _licensed_positions(sentence_input.licenses, len(text))
        tokens_by_id = {token.id: token for token in sentence.tokens}
        coverage_by_id = {coverage.token_id: coverage for coverage in sentence_input.coverage}

        report.sentences.append(
            _build_sentence_release(sentence_input, sentence, allowed, mask_char)
        )
        report.word_entries.extend(
            _build_word_entries(sentence_input, sentence, tokens_by_id, allowed)
        )
        report.phrase_decisions.extend(
            _build_phrase_decisions(
                sentence_input,
                sentence,
                tokens_by_id,
                coverage_by_id,
                allowed,
                phrasebook,
            )
        )
        report.appendix.extend(_build_appendix(sentence_input, sentence))

    referenced = {(entry.source_id, entry.sent_id) for entry in phrasebook}
    known = {(item.source_id, item.sent_id) for item in sentence_inputs}
    unknown = referenced - known
    if unknown:
        raise PreflightError(f"Phrasebook references unknown sentences: {sorted(unknown)}.")

    return report

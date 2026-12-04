"""Tests for merging several Marshmallow Regexp validators into one
whole-string device pattern (see ``apispec.ext.marshmallow.regex_merge``).

The work order requires the merged pattern to accept exactly the strings that
the original start-anchored ``re.match`` entry point accepts for *all* regex
validators plus the length judgement.  These tests pin the concrete cases
from the ticket and run a bounded differential oracle over generated
pattern sets.
"""

import itertools
import random
import re

import pytest
from marshmallow import validate

from apispec.ext.marshmallow.regex_merge import (
    merge_patterns,
    merge_regexp_validators,
)


FLAGSHIP_PATTERNS = [r"AB[0-9]{1,3}", r"A[BCD][13579][0-9]$"]


def full_accepts(pattern, value):
    return re.fullmatch(pattern, value) is not None


def original_conjunction(patterns, value):
    return all(re.compile(p).match(value) is not None for p in patterns)


def test_flagship_column_merges_to_canonical_pattern():
    result = merge_patterns(FLAGSHIP_PATTERNS)
    assert result.pattern == "AB[13579][0-9]"
    assert result.merged_indexes == [0, 1]
    assert result.issues == []
    assert result.conflicts == []
    assert result.empty is False


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("AB10", True),  # matches both original expressions
        ("AB14", True),
        ("AB99", True),
        ("AB30", True),
        ("AB20", False),  # matches only AB[0-9]{1,3}
        ("AB29", False),
        ("AB00", False),  # position 3 must be in [13579]
        ("AC14", False),  # matches only A[BCD][13579][0-9]$
        ("AC19", False),
        ("AD13", False),
        ("AB1", False),  # the end-anchored second expression needs 4 chars
        ("AB100", False),
        ("ab10", False),
    ],
)
def test_flagship_acceptance_matches_original_conjunction(value, expected):
    merged = merge_patterns(FLAGSHIP_PATTERNS).pattern
    assert full_accepts(merged, value) is expected
    assert original_conjunction(FLAGSHIP_PATTERNS, value) is expected


def test_flagship_merged_pattern_is_compact_and_not_enumerated():
    pattern = merge_patterns(FLAGSHIP_PATTERNS).pattern
    # The contract must stay compositional: no giant alternation enumerating
    # the 50 possible identifiers.
    assert "|" not in pattern
    assert len(pattern) < 40
    re.compile(pattern)  # valid for the device engine too


@pytest.mark.parametrize(
    ("patterns", "valid_with_suffix", "invalid_prefix"),
    [
        (
            [r"[A-Z]{2}[0-9]{3}", r"[A-Z]{2}[0-9]{2}"],
            "AB123-BATCH7",
            "AB12",
        ),
        (
            [r"AB-[0-9]{4}", r"[A-Z]{2}-[0-9]{4}"],
            "AB-1234-X2026",
            "AB-12",
        ),
        (
            [r"SRV-[A-Z]{2}[0-9]{3}", r"SRV-[A-Z]{2}"],
            "SRV-AB123-EXTRA",
            "SRV-X1",
        ),
    ],
)
def test_prefix_expressions_keep_allowed_suffix(patterns, valid_with_suffix, invalid_prefix):
    result = merge_patterns(patterns)
    assert result.pattern is not None
    # The original entry really does accept the suffix-bearing number.
    assert original_conjunction(patterns, valid_with_suffix)
    # The new whole-string contract must not truncate the tail.
    assert full_accepts(result.pattern, valid_with_suffix)
    # A value missing the required prefix is still rejected.
    assert not full_accepts(result.pattern, invalid_prefix)
    assert not original_conjunction(patterns, invalid_prefix)


def test_suffix_is_not_blindly_anchored():
    # A single non-end-anchored expression must be encoded with a wildcard
    # tail so whole-string matching preserves re.match prefix semantics.
    result = merge_patterns([r"AB[0-9]{1,3}"])
    assert result.pattern.endswith(".*")
    assert full_accepts(result.pattern, "AB10-WHATEVER")
    assert original_conjunction([r"AB[0-9]{1,3}"], "AB10-WHATEVER")


def test_mutually_exclusive_patterns_report_conflicts():
    patterns = [r"[0-9]{3}$", r"[A-Z]{3}$"]
    result = merge_patterns(patterns)
    assert result.pattern is None
    assert result.empty is True
    assert result.issues == []
    assert result.conflicts
    conflict = result.conflicts[0]
    assert conflict["indexes"] == [0, 1]
    assert conflict["patterns"] == patterns


def test_epsilon_intersection_is_empty_string_language():
    # Both expressions only admit the empty string together (their non-empty
    # languages are disjoint); the merger reports the degenerate {""} pattern
    # rather than claiming a contradiction.
    result = merge_patterns([r"B*$", r"(1{3}0{1,3})*$"])
    assert result.empty is False
    assert result.pattern == ""
    assert full_accepts(result.pattern, "")
    assert not full_accepts(result.pattern, "B")


@pytest.mark.parametrize(
    ("pattern", "reason_fragment"),
    [
        (r"AB(?=1)[0-9]", "look-around"),
        (r"AB(?!1)[0-9]", "look-around"),
        (r"(?<=AB)[0-9]", "look-behind"),
        (r"(?<!AB)[0-9]", "look-behind"),
        (r"(AB)\1", "back-reference"),
        (r"AB\d", "shorthand"),
        (r"AB\w", "shorthand"),
        (r"(?i)ab[0-9]", "flags"),
        (r"AB[^0-9]", "negated character class"),
        (r"AB_[0-9]", "outside the ASCII"),
    ],
)
def test_unsupported_expressions_are_listed_for_review(pattern, reason_fragment):
    result = merge_patterns([pattern, r"AB[0-9]"])
    assert result.pattern == "AB[0-9].*"  # supported subset still merged
    assert len(result.issues) == 1
    issue = result.issues[0]
    assert issue["index"] == 0
    assert issue["pattern"] == pattern
    assert reason_fragment in issue["reason"]


def test_compiled_pattern_with_flags_is_review_issue():
    compiled = re.compile(r"AB[0-9]", re.IGNORECASE)
    result = merge_patterns([compiled, r"AB[0-9]"])
    assert result.pattern == "AB[0-9].*"
    assert result.issues and "flags" in result.issues[0]["reason"]


def test_byte_pattern_is_review_issue():
    result = merge_patterns([b"AB[0-9]", r"AB[0-9]"])
    assert result.issues and "byte" in result.issues[0]["reason"]


def test_length_clash_is_reported():
    regex_validators = [validate.Regexp(r"AB[0-9]{2}$")]
    length_validators = [validate.Length(min=10, max=80)]
    result = merge_regexp_validators(regex_validators, length_validators)
    assert result.pattern == "AB[0-9]{2}"
    assert result.length_conflict is not None
    assert "Length" in result.length_conflict["reason"]


def test_length_range_compatible_with_pattern():
    regex_validators = [
        validate.Regexp(r"AB[0-9]{1,3}"),
        validate.Regexp(r"A[BCD][13579][0-9]$"),
    ]
    length_validators = [validate.Length(max=80)]
    result = merge_regexp_validators(regex_validators, length_validators)
    assert result.pattern == "AB[13579][0-9]"
    assert result.length_conflict is None


def test_complex_combination_is_budgeted_to_review_not_hang():
    monster = [
        r"0{1,3}A*|((-)[0-9]{2}(A{0,2}1*B))+",
        r"1*1+|((0{0,2}-{2}-{1,3}){1,3}(?:A{1,2})B?){1,2}",
    ]
    result = merge_patterns(monster)
    assert result.pattern is None
    assert result.issues and "budget" in result.issues[0]["reason"]


# ---------------------------------------------------------------------------
# Deterministic differential property check over the ticket grammar family.
# ---------------------------------------------------------------------------

_FUZZ_ALPHABET = "AB01-"
_FUZZ_CLASSES = ["[0-9]", "[A-Z]", "[BCD]", "[13579]", "[AB0-9-]", "[A0]", "[-A]"]
_FUZZ_QUANTS = ["", "?", "*", "+", "{1}", "{2}", "{1,2}", "{1,3}"]


def _fuzz_atom(rng, depth=0):
    roll = rng.random()
    if depth >= 1 or roll < 0.45:
        return rng.choice("AB01-")
    if roll < 0.75:
        return rng.choice(_FUZZ_CLASSES)
    inner = "".join(
        rng.choice("AB01-") + rng.choice(_FUZZ_QUANTS)
        for _ in range(rng.randint(1, 2))
    )
    return "(" + inner + ")"


def _fuzz_regex(rng):
    source = "".join(
        _fuzz_atom(rng) + rng.choice(_FUZZ_QUANTS)
        for _ in range(rng.randint(1, 4))
    )
    if rng.random() < 0.2:
        source = "^" + source
    if rng.random() < 0.4:
        source = source + "$"
    return source


def _fuzz_corpus():
    corpus = []
    for length in range(0, 6):
        for combo in itertools.product(_FUZZ_ALPHABET, repeat=length):
            corpus.append("".join(combo))
    rng = random.Random(4242)
    for _ in range(600):
        corpus.append(
            "".join(
                rng.choice("ABCDEFGH0123456789-XYZ_. ")
                for _ in range(rng.randint(0, 24))
            )
        )
    return corpus


def test_merged_patterns_are_equivalent_to_original_conjunction():
    rng = random.Random(20261205)
    corpus = _fuzz_corpus()
    checked = 0
    for _trial in range(400):
        patterns = [_fuzz_regex(rng) for _ in range(rng.randint(2, 3))]
        result = merge_patterns(patterns)
        if result.issues or result.pattern is None:
            continue
        merged = re.compile(result.pattern)
        originals = [re.compile(p) for p in patterns]
        for value in corpus:
            expected = all(p.match(value) is not None for p in originals)
            actual = merged.fullmatch(value) is not None
            assert actual == expected, (
                patterns,
                result.pattern,
                repr(value),
                expected,
                actual,
            )
        checked += 1
    assert checked >= 40  # the seed must exercise the merge path


def test_every_emitted_pattern_uses_device_dialect():
    rng = random.Random(77)
    forbidden = ("(?=", "(?!", "(?<=", "(?<!", r"\1", r"\2")
    for _trial in range(100):
        patterns = [_fuzz_regex(rng) for _ in range(rng.randint(2, 3))]
        result = merge_patterns(patterns)
        if result.pattern is None or result.issues:
            continue
        assert not any(token in result.pattern for token in forbidden)
        re.compile(result.pattern)

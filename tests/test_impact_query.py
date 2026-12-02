from pathlib import Path

import pytest

from tools.impact_query import (
    diff_lexicons,
    load_directory,
    load_lexicon,
    main,
    run_impact,
)

EXAMPLES = Path(__file__).parent.parent / "tools" / "examples" / "impact"


@pytest.fixture(scope="module")
def report():
    directory = load_directory(EXAMPLES / "directory.yml")
    old = load_lexicon(EXAMPLES / "lexicon_old.yml")
    new = load_lexicon(EXAMPLES / "lexicon_new.yml")
    return run_impact(directory, old, new)


def test_lexicon_diff_is_scoped_to_the_change_page():
    old = load_lexicon(EXAMPLES / "lexicon_old.yml")
    new = load_lexicon(EXAMPLES / "lexicon_new.yml")
    changed = diff_lexicons(old, new)
    # the restored German spelling and the un-merged abbreviation:
    assert changed["ag"] == ("", "ag")
    assert changed["aktiengesellschaft"] == ("", "aktiengesellschaft")
    # the other entry on the same change page:
    assert changed["mbh"] == ("mbh", "gmbh")
    # untouched entries are not part of the diff:
    assert "gesellschaft mit beschrankter haftung" not in changed
    assert len(changed) == 3


def test_only_hit_aliases_are_rescanned(report):
    # the whole partition is never re-fingerprinted for one page of changes
    assert sorted(report.rescanned) == ["a1", "b1", "d1", "f1"]
    assert sorted(report.skipped) == ["a2", "b2", "c1", "d2", "d3", "e1", "g1"]
    assert not report.drift_warnings


def test_token_hit_is_not_proof_of_impact(report):
    # d1 hits the restored word only inside dropped brackets, so its
    # re-run fingerprint is unchanged
    assert report.hit_unchanged == ["d1"]
    impact = next(i for i in report.impacts if i.alias.id == "d1")
    assert impact.rescanned and not impact.affected
    assert impact.new_fp == "holding munchen schulz" == impact.alias.fingerprint


def test_jia_and_yi_are_no_longer_candidates(report):
    # 甲's rename record and 乙 leave their shared pending group because the
    # restored German spelling now stays in a1's fingerprint while b1 keeps
    # its own formal name token "ag"
    assert [(r.left, r.right) for r in report.invalidated] == [("E-A", "E-B")]
    relation = report.invalidated[0]
    assert relation.fingerprint == "muller"
    assert any("a1" in r and "aktiengesellschaft muller" in r for r in relation.reasons)
    assert any("b1" in r and "ag muller" in r for r in relation.reasons)
    # the original fields that used to support the dropped relation:
    assert relation.support["E-A"] == ["Müller Aktiengesellschaft"]
    assert relation.support["E-B"] == ["Muller Ag"]


def test_yi_and_bing_stay_candidates_with_evidence(report):
    kept = {(r.left, r.right): r for r in report.kept}
    relation = kept[("E-B", "E-C")]
    assert relation.fingerprint == "muller trading"
    assert relation.support["E-B"] == ["Muller Trading"]
    assert relation.support["E-C"] == ["MULLER TRADING"]


def test_confirmed_aliases_of_jia_are_not_revoked(report):
    assert len(report.confirmed) == 1
    pair = report.confirmed[0]
    assert (pair.left, pair.right) == ("a1", "a2")
    assert pair.entity == "E-A"  # the signed entity ID is untouched
    assert pair.preserved
    assert "not revoked" in pair.note
    # a1's fingerprint moved, the confirmation still stands:
    assert "a1" in pair.note


def test_support_count_not_dropped_by_unchanged_rerun(report):
    kept = {(r.left, r.right): r for r in report.kept}
    relation = kept[("E-D", "E-E")]
    # d1 was re-run but its fingerprint did not change, so all three
    # original fields of 丁 still support the relation
    assert relation.support["E-D"] == [
        "SCHULZ HOLDING MÜNCHEN",
        "Schulz Holding (Aktiengesellschaft) München",
        "Schulz Holding München",
    ]
    assert relation.support["E-E"] == ["Schulz Holding München"]


def test_added_relation_is_reported_with_support(report):
    assert [(r.left, r.right) for r in report.added] == [("E-F", "E-G")]
    relation = report.added[0]
    assert relation.fingerprint == "gmbh schulz"
    assert relation.support["E-F"] == ["Schulz Mbh"]
    assert relation.support["E-G"] == ["Schulz GmbH"]


def test_query_is_read_only():
    snapshot = EXAMPLES / "directory.yml"
    before = snapshot.read_bytes()
    assert main([str(snapshot), "--lexicon-old", str(EXAMPLES / "lexicon_old.yml"),
                 "--lexicon-new", str(EXAMPLES / "lexicon_new.yml"), "--json"]) == 0
    assert snapshot.read_bytes() == before


def test_cli_text_output(capsys):
    assert main([str(EXAMPLES / "directory.yml"),
                 "--lexicon-old", str(EXAMPLES / "lexicon_old.yml"),
                 "--lexicon-new", str(EXAMPLES / "lexicon_new.yml")]) == 0
    out = capsys.readouterr().out
    assert "INVALIDATED E-A <-> E-B" in out
    assert "KEPT E-B <-> E-C" in out
    assert "ADDED E-F <-> E-G" in out
    # drafts are listed with their actual language:
    assert '"Muller Ag"' in out and "[zh]" in out
    assert '"Müller Aktiengesellschaft"' in out and "[de]" in out

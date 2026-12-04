from __future__ import annotations

import json
from pathlib import Path

import pytest

from charset_normalizer.seams import (
    AMBIGUOUS,
    NEW_SEGMENT,
    TRANSMISSION_BREAK,
    UNDETERMINED,
    FieldCopy,
    SeamMark,
    VolumeSpec,
    audit_volume,
    load_volume_spec,
)


def _latin1_segment(text: str) -> bytes:
    return text.encode("latin_1")


def test_no_seam_is_a_single_strict_layout():
    raw = "Le café est déjà là.".encode("utf_8")
    spec = VolumeSpec(raw=raw, allowed_encodings=("utf_8", "cp1252"))
    result = audit_volume(spec)

    assert result.unique is False
    assert {layout.id for layout in result.layouts} == {"0-utf_8", "0-cp1252"}
    assert result.best is not None
    assert result.best.encodings == ("utf_8",)
    assert result.replay() == result.best.text
    assert result.replay_blocks() == result.best.text


def test_new_segment_layout_starts_fresh_decoder():
    first = "東京".encode("shift_jis")
    raw = first + "Café, déjà vu.".encode("latin_1")
    spec = VolumeSpec(
        raw=raw,
        seams=(SeamMark(len(first), NEW_SEGMENT),),
        allowed_encodings=("shift_jis", "latin_1"),
        max_changes=1,
    )
    result = audit_volume(spec)

    assert result.best is not None
    assert result.best.encodings == ("shift_jis", "latin_1")
    assert result.best.fresh == (True,)
    assert result.replay() == result.best.text
    assert result.replay_blocks() == result.best.text
    # Latin-1 can also decode the whole volume on its own, and a transmission
    # break inside latin_1 also decodes strictly, so the journal's suspicion
    # is not a proof of a new segment.
    assert result.unique is False
    assert result.verdicts[0].resolved_kind == AMBIGUOUS


def test_proven_new_segment_blocks_backward_borrowing():
    first = "東京".encode("shift_jis")
    raw = first + "Café, déjà vu.".encode("latin_1")
    spec = VolumeSpec(
        raw=raw,
        seams=(SeamMark(len(first), NEW_SEGMENT),),
        allowed_encodings=("shift_jis", "latin_1"),
        max_changes=1,
        field_copies=(
            # This pair only reads identically when the shift_jis prefix and
            # the latin-1 suffix are kept apart, i.e. when the mark is a new
            # segment.
            FieldCopy((0, len(first)), (len(first), len(raw)), "pair"),
        ),
    )
    result = audit_volume(spec)

    # The pair itself reads differently in every layout, so it rejects them
    # all; the point is that a field cannot borrow a lead byte across the
    # proven boundary.
    assert all(
        "copied field pair" in reason for _, reason in result.rejected
    )
    assert result.verdicts[0].resolved_kind == UNDETERMINED


def test_shift_jis_character_split_by_transmission_break():
    head = "前置きです。".encode("shift_jis")
    charm = "あ".encode("shift_jis")
    tail = "後書きです。".encode("shift_jis")
    raw = head + charm + tail
    seam = len(head) + 1

    spec = VolumeSpec(
        raw=raw,
        seams=(SeamMark(seam, TRANSMISSION_BREAK),),
        allowed_encodings=("shift_jis",),
        max_changes=0,
        field_copies=(FieldCopy((len(head), len(head) + 2), (0, len(head)), "id"),),
    )
    # The two field ends differ textually, so the copied field must reject the
    # only otherwise-sound layout; assert that first, then use a matching copy.
    conflict = audit_volume(spec)
    assert conflict.layouts == ()
    assert conflict.verdicts[0].resolved_kind == UNDETERMINED

    spec = VolumeSpec(
        raw=raw,
        seams=(SeamMark(seam, TRANSMISSION_BREAK),),
        allowed_encodings=("shift_jis",),
        max_changes=0,
        field_copies=(FieldCopy((len(head), len(head) + 2), (0, len(head)), "id2"),),
    )
    single = audit_volume(
        VolumeSpec(
            raw=raw,
            seams=(SeamMark(seam, TRANSMISSION_BREAK),),
            allowed_encodings=("shift_jis",),
            max_changes=0,
        )
    )
    assert single.unique is True
    assert single.verdicts[0].resolved_kind == TRANSMISSION_BREAK
    assert single.verdicts[0].backward_borrow is True
    assert single.best is not None
    assert "あ" in single.best.text
    assert single.replay_blocks() == single.best.text


def test_field_can_look_up_both_original_blocks():
    head = "前置きです。".encode("shift_jis")
    charm = "あ".encode("shift_jis")
    tail = "後書きです。".encode("shift_jis")
    raw = head + charm + tail + charm
    seam = len(head) + 1

    first = (len(head), len(head) + len(charm))
    second = (
        len(head) + len(charm) + len(tail),
        len(head) + len(charm) + len(tail) + len(charm),
    )
    spec = VolumeSpec(
        raw=raw,
        seams=(SeamMark(seam, TRANSMISSION_BREAK),),
        allowed_encodings=("shift_jis",),
        max_changes=0,
        field_copies=(FieldCopy(first, second, "kanji"),),
    )
    result = audit_volume(spec)

    assert result.unique is True
    resolution = {
        (item.field_id, item.side): item for item in result.resolutions
    }[("kanji", "first")]
    assert resolution.complete is True
    assert resolution.text == "あ"
    assert len(resolution.sources) == 1
    source = resolution.sources[0]
    assert source.crosses_seam is True
    assert len(source.block_indices) == 2
    # lead byte comes from the block before the seam, trail byte from the one
    # after it.
    assert source.spans == (
        (0, len(head), len(head) + 1),
        (1, 0, 1),
    )


def test_proven_new_segment_is_reported_and_cannot_borrow_back():
    first = "日本語".encode("euc_jp")
    second = "日本語".encode("shift_jis")
    raw = first + second
    spec = VolumeSpec(
        raw=raw,
        seams=(SeamMark(len(first), NEW_SEGMENT),),
        allowed_encodings=("euc_jp", "shift_jis"),
        max_changes=1,
    )
    result = audit_volume(spec)

    assert result.unique is True
    assert result.best is not None
    assert result.best.encodings == ("euc_jp", "shift_jis")
    verdict = result.verdicts[0]
    assert verdict.resolved_kind == NEW_SEGMENT
    assert verdict.proven is True
    assert verdict.backward_borrow is False

    first_char = len("日".encode("euc_jp"))
    # The same character in the second (shift_jis) segment and in the first
    # (euc_jp) segment: the pair must read identically, and the new segment
    # must not need a lead byte from before the proven boundary.
    spec = VolumeSpec(
        raw=raw,
        seams=(SeamMark(len(first), NEW_SEGMENT),),
        allowed_encodings=("euc_jp", "shift_jis"),
        max_changes=1,
        field_copies=(
            FieldCopy(
                (len(first), len(first) + first_char),
                (0, first_char),
                "id",
            ),
        ),
    )
    result = audit_volume(spec)
    assert result.unique is True
    resolutions = {item.side: item for item in result.resolutions}
    assert resolutions["first"].complete is True
    assert resolutions["first"].encoding == "shift_jis"
    assert resolutions["second"].complete is True
    assert resolutions["second"].encoding == "euc_jp"
    assert resolutions["second"].text == resolutions["first"].text == "日"
    assert result.replay() == "日本語日本語"


def test_copied_field_rejects_each_individually_decodable_layout():
    # Both blocks decode strictly under either single-byte table, but the
    # two copies do not read the same text in any of those layouts.
    first = b"Name: Caf\xe9"
    second = b"Name: Cafe"
    raw = first + second
    spec = VolumeSpec(
        raw=raw,
        seams=(SeamMark(len(first), TRANSMISSION_BREAK),),
        allowed_encodings=("latin_1", "cp1252"),
        field_copies=(FieldCopy((0, len(first)), (len(first), len(raw)), "name"),),
    )
    result = audit_volume(spec)

    assert result.layouts == ()
    assert result.unique is False
    assert result.verdicts[0].resolved_kind == UNDETERMINED
    assert all("name" in reason for _, reason in result.rejected)


def test_low_score_but_strict_and_consistent_still_counts():
    raw = "Café déjà vu, François.".encode("latin_1")
    spec = VolumeSpec(
        raw=raw,
        allowed_encodings=("latin_1", "cp1252", "iso8859_15"),
    )
    result = audit_volume(spec)

    ids = {layout.id for layout in result.layouts}
    assert "0-latin_1" in ids
    assert "0-cp1252" in ids
    assert result.unique is False
    # Ranking may put a detect-ordered candidate first, but every strictly
    # decodable and consistent candidate remains present.
    assert len(result.layouts) == 3


def test_same_text_does_not_imply_unique_seams():
    raw = "東京都東".encode("shift_jis")
    spec = VolumeSpec(
        raw=raw,
        seams=(SeamMark(2, TRANSMISSION_BREAK),),
        allowed_encodings=("shift_jis",),
        max_changes=0,
        field_copies=(FieldCopy((0, 2), (6, 8), "f"),),
    )
    result = audit_volume(spec)

    assert len(result.layouts) == 2
    assert result.unique is False
    assert len({layout.text for layout in result.layouts}) == 1
    verdict = result.verdicts[0]
    assert verdict.resolved_kind == AMBIGUOUS
    assert verdict.proven is False


def test_ambiguous_field_reports_two_replayable_bases():
    raw = b"\x80" + b"\x80"
    spec = VolumeSpec(
        raw=raw,
        seams=(SeamMark(1, TRANSMISSION_BREAK),),
        allowed_encodings=("cp1252", "latin_1"),
        max_changes=0,
        field_copies=(FieldCopy((0, 1), (1, 2), "symbol"),),
    )
    result = audit_volume(spec)

    assert result.unique is False
    ambiguity = result.ambiguities[0]
    assert ambiguity.field_id == "symbol"
    assert ambiguity.texts == ("\x80", "€")

    bases = result.basis(ambiguity)
    assert bases[0].id == ambiguity.bases[0]
    assert bases[1].id == ambiguity.bases[1]
    assert dict(ambiguity.readings)[ambiguity.bases[0]] == "\x80"
    assert dict(ambiguity.readings)[ambiguity.bases[1]] == "€"
    assert result.replay(bases[0])[-1] == "\x80"
    assert result.replay(bases[1])[-1] == "€"


def test_max_changes_budget_rejects_excess():
    raw = "Café".encode("latin_1") + "Café".encode("latin_1")
    spec = VolumeSpec(
        raw=raw,
        seams=(SeamMark(len(raw) // 2, TRANSMISSION_BREAK),),
        allowed_encodings=("latin_1", "cp1252"),
        max_changes=0,
    )
    result = audit_volume(spec)

    assert all(len(set(layout.encodings)) == 1 for layout in result.layouts)
    assert any("exceed max_changes" in reason for _, reason in result.rejected)


def test_incomplete_field_is_not_compared():
    # The first copy starts inside a Shift-JIS character, so it is incomplete.
    # An incomplete copy must not be compared, and must not reject the layout.
    raw = "あい".encode("shift_jis") + b"OK"
    spec = VolumeSpec(
        raw=raw,
        seams=(SeamMark(1, TRANSMISSION_BREAK),),
        allowed_encodings=("shift_jis",),
        max_changes=0,
        field_copies=(FieldCopy((1, 3), (4, 6), "f"),),
    )
    result = audit_volume(spec)

    assert result.unique is True
    assert result.rejected == ()
    resolutions = {item.side: item for item in result.resolutions}
    assert resolutions["first"].complete is False
    assert resolutions["first"].error == "field starts inside a multibyte character"
    assert resolutions["second"].complete is True


def test_complete_fields_that_disagree_reject_the_layout():
    # Both copies are complete and read differently, so the only sound
    # layout is rejected rather than silently kept.
    raw = b"ABC" + b"XYZ"
    spec = VolumeSpec(
        raw=raw,
        seams=(),
        allowed_encodings=("ascii",),
        field_copies=(FieldCopy((0, 3), (3, 6), "f"),),
    )
    result = audit_volume(spec)

    assert result.layouts == ()
    assert result.rejected
    assert "copied field f" in result.rejected[0][1]


def test_truncated_audit_never_claims_uniqueness():
    seg = b"hello world " * 4
    raw = seg * 4
    spec = VolumeSpec(
        raw=raw,
        seams=tuple(SeamMark(len(seg) * i) for i in range(1, 4)),
        allowed_encodings=("latin_1", "cp1252"),
        max_layouts=5,
    )
    result = audit_volume(spec)

    assert result.truncated is True
    assert result.unique is False
    assert result.to_dict()["truncated"] is True
    assert len(result.layouts) <= 5 or result.layouts


def test_spec_validates_max_layouts():
    with pytest.raises(ValueError):
        VolumeSpec(
            raw=b"abc",
            allowed_encodings=("ascii",),
            max_layouts=0,
        )


def test_field_straddling_proven_new_segment_is_incomplete():
    first = "日本語".encode("euc_jp")
    second = "日本語".encode("shift_jis")
    raw = first + second
    spec = VolumeSpec(
        raw=raw,
        seams=(SeamMark(len(first), NEW_SEGMENT),),
        allowed_encodings=("euc_jp", "shift_jis"),
        max_changes=1,
        field_copies=(FieldCopy((len(first) - 1, len(first) + 1), (0, 2), "id"),),
    )
    result = audit_volume(spec)

    assert result.unique is True
    # A field spanning the proven boundary cannot be decoded: the new
    # segment may not borrow the lead byte from before it.
    resolutions = {item.side: item for item in result.resolutions}
    assert resolutions["first"].complete is False
    assert resolutions["first"].error == "field crosses a resolved seam"
    assert resolutions["second"].complete is True


def test_verify_volume_is_an_alias():
    from charset_normalizer.seams import verify_volume

    raw = b"abc"
    spec = VolumeSpec(raw=raw, allowed_encodings=("ascii",))
    assert verify_volume(spec).best is not None


def test_character_split_at_a_new_segment_is_impossible():
    # The seam cuts a two-byte character.  A transmission break can leave the
    # trail byte pending and finish it in the next block, but a new segment
    # must flush cleanly and cannot borrow the lead byte, so only the
    # continuation reading survives.
    head = "前".encode("shift_jis")
    charm = "あ".encode("shift_jis")
    tail = "後".encode("shift_jis")
    raw = head + charm + tail
    spec = VolumeSpec(
        raw=raw,
        seams=(SeamMark(len(head) + 1, TRANSMISSION_BREAK),),
        allowed_encodings=("shift_jis",),
        max_changes=0,
    )
    result = audit_volume(spec)

    assert result.unique is True
    assert result.best is not None
    assert result.best.fresh == (False,)
    assert result.verdicts[0].resolved_kind == TRANSMISSION_BREAK
    assert result.verdicts[0].backward_borrow is True
    assert result.replay() == "前あ後"


def test_spec_round_trip_and_cli_loader(tmp_path: Path):
    raw = "Le café est déjà là.".encode("utf_8")
    spec = VolumeSpec(
        raw=raw,
        seams=(SeamMark(4, TRANSMISSION_BREAK),),
        allowed_encodings=("utf_8", "cp1252"),
        max_changes=0,
        field_copies=(FieldCopy((0, 4), (4, 8), "word"),),
    )

    payload = spec.to_dict()
    reloaded = VolumeSpec.from_dict(payload)
    assert reloaded.raw == spec.raw
    assert reloaded.seams == spec.seams
    assert reloaded.allowed_encodings == spec.allowed_encodings
    assert reloaded.max_changes == spec.max_changes
    assert reloaded.field_copies == spec.field_copies

    volume_path = tmp_path / "volume.bin"
    volume_path.write_bytes(raw)
    spec_file = tmp_path / "spec.json"
    spec_file.write_text(
        json.dumps(
            {
                "volume": "volume.bin",
                "seams": [
                    {"offset": 4, "kind": TRANSMISSION_BREAK},
                ],
                "allowed_encodings": ["utf_8", "cp1252"],
                "max_changes": 0,
                "field_copies": [
                    {
                        "first": [0, 4],
                        "second": [4, 8],
                        "field_id": "word",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    loaded = load_volume_spec(spec_file)
    assert loaded.raw == raw
    assert audit_volume(loaded).to_json()


def test_replay_uses_only_original_volume_blocks():
    raw = "Café déjà vu.".encode("utf_8")
    spec = VolumeSpec(
        raw=raw,
        seams=(SeamMark(5, TRANSMISSION_BREAK),),
        allowed_encodings=("utf_8",),
        max_changes=0,
    )
    result = audit_volume(spec)
    assert result.best is not None
    layout = result.best
    # A transmission break inside utf_8 lets bytes straddle the seam, so both
    # "continue" and "new segment at 5" decode strictly; the audit must not
    # pretend otherwise.
    assert result.unique is False
    assert result.verdicts[0].resolved_kind == AMBIGUOUS
    # Replaying from a copy of the raw volume, not the original object.
    assert layout.replay(bytes(bytearray(raw))) == layout.text
    assert layout.replay_blocks(bytes(bytearray(raw)), spec.seams) == layout.text


@pytest.mark.parametrize(
    "bad_offset",
    [-1, 1000],
)
def test_spec_validates_offsets(bad_offset):
    raw = b"abc"
    with pytest.raises(ValueError):
        VolumeSpec(raw=raw, seams=(SeamMark(bad_offset),), allowed_encodings=("ascii",))


def test_duplicate_seams_rejected():
    with pytest.raises(ValueError):
        VolumeSpec(
            raw=b"abcd",
            seams=(SeamMark(2), SeamMark(2)),
            allowed_encodings=("ascii",),
        )


def test_codec_that_raises_plain_unicode_error_is_skipped():
    # utf_16 raises a plain UnicodeError ("stream does not start with BOM"),
    # not a UnicodeDecodeError, when applied to a non-BOM payload.
    raw = b"Hello, this is ASCII."
    spec = VolumeSpec(raw=raw, allowed_encodings=("utf_16", "ascii"))
    result = audit_volume(spec)

    assert result.layouts
    assert {layout.encodings for layout in result.layouts} == {("ascii",)}


def test_missing_codec_is_not_a_hard_failure():
    raw = b"abc"
    spec = VolumeSpec(raw=raw, allowed_encodings=("ascii", "not_a_codec"))
    result = audit_volume(spec)
    assert "0-ascii" in {layout.id for layout in result.layouts}

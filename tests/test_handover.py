# SPDX-License-Identifier: MIT

"""
旧版 pickle 进度流接班到新版索引的测试。

场景对应深圳（SZ）/广州（GZ）班次：旧进程用同一个 Pickler 逐段
追加字典段，键是保留前导零票号的冻结 attrs 对象，并在后续段复用
同一键对象；新版索引按仓站 + 去前导零票号重建冻结键。
"""

import pickle

from pathlib import Path

import pytest

from attr.handover import (
    Handover,
    Progress,
    ProgressConflict,
    TicketKey,
    normalize_ticket,
)
from attrs import frozen


@frozen
class LegacyKey:
    """
    旧版键：仓站 + 原始票号（保留前导零）。
    """

    station: str
    ticket: str


def write_stream(path, segments):
    """
    用同一个 Pickler 把各段依次写入文件，返回每段结束的字节偏移。
    """
    bounds = [0]
    with Path(path).open("wb") as stream:
        pickler = pickle.Pickler(stream)
        for segment in segments:
            pickler.dump(segment)
            stream.flush()
            bounds.append(stream.tell())

    return bounds


def copy_prefix(source, target, size):
    with Path(source).open("rb") as stream:
        data = stream.read(size)
    with Path(target).open("wb") as stream:
        stream.write(data)


def build_sz_gz_segments():
    """
    主线三段；第二、三段复用第一段的键对象。
    """
    key_sz = LegacyKey("SZ", "7")
    key_sz_zero = LegacyKey("SZ", "0007")
    key_gz = LegacyKey("GZ", "7")

    segment_one = {
        key_sz: Progress(11, 20),
        key_sz_zero: Progress(10, 24),
    }
    segment_two = {key_sz_zero: Progress(12, 0, revoked=True)}
    segment_three = {
        key_sz: Progress(11, 20),
        key_gz: Progress(1, 6),
    }

    return [segment_one, segment_two, segment_three]


def test_normalize_ticket_strips_leading_zeros():
    assert normalize_ticket("0007") == "7"
    assert normalize_ticket("7") == "7"
    assert normalize_ticket("000") == "0"


def test_legacy_keys_collapse_onto_one_new_key():
    key_a = TicketKey.from_raw("SZ", "7")
    key_b = TicketKey.from_raw("SZ", "0007")

    assert key_a == key_b
    assert hash(key_a) == hash(key_b)
    assert key_a == TicketKey("SZ", "7")


def test_first_takeover_publishes_only_complete_segment(tmp_path):
    complete = tmp_path / "complete.pickle"
    stream = tmp_path / "progress.pickle"
    bounds = write_stream(complete, build_sz_gz_segments())

    # 旧进程只写完第一段，第二段写了一半。
    half_two = bounds[1] + (bounds[2] - bounds[1]) // 2
    copy_prefix(complete, stream, half_two)

    handover = Handover.resume(stream)
    applied = handover.run()

    assert applied == 1
    assert handover.position == bounds[1]
    assert handover.find("SZ", "7") == Progress(11, 20)
    # 用带前导零的旧票号也应命中同一个新键，且高修订覆盖低修订。
    assert handover.find("SZ", "0007") == Progress(11, 20)
    assert handover.find("GZ", "7") is None


def test_resume_after_completion_keeps_revocation_and_gz_entry(tmp_path):
    complete = tmp_path / "complete.pickle"
    stream = tmp_path / "progress.pickle"
    segments = build_sz_gz_segments()
    bounds = write_stream(complete, segments)
    half_two = bounds[1] + (bounds[2] - bounds[1]) // 2
    copy_prefix(complete, stream, half_two)

    # 第一次接班：只确认第一段，随后落盘并结束接班进程。
    first = Handover.resume(stream)
    assert first.run() == 1
    assert first.position == bounds[1]
    first.save()

    # 旧进程补完整个文件；新进程从已确认位置继续。
    copy_prefix(complete, stream, bounds[3])
    second = Handover.resume(stream)
    assert second.position == bounds[1]
    assert second.find("SZ", "7") == Progress(11, 20)
    assert second.run() == 2

    sz_progress = second.find("SZ", "7")
    assert sz_progress.revision == 12
    assert sz_progress.revoked is True
    assert second.find("GZ", "7") == Progress(1, 6)
    assert second.position == bounds[3]
    second.save()

    # 再保存、重启、接班一次：已确认进度不变，已处理段不重复发布。
    third = Handover.resume(stream)
    assert third.run() == 0
    assert third.position == bounds[3]
    assert third.find("SZ", "7") == sz_progress
    assert third.find("GZ", "7") == Progress(1, 6)
    third.save()

    fourth = Handover.resume(stream)
    assert fourth.position == bounds[3]
    assert fourth.find("SZ", "0007").revoked is True


def test_same_revision_same_progress_is_not_a_conflict():
    handover = Handover("unused.pickle")
    key = TicketKey("SZ", "7")

    handover._apply_segment({key: Progress(11, 20)})
    handover._apply_segment({key: Progress(11, 20)})

    assert handover.find("SZ", "7") == Progress(11, 20)


def test_lower_revision_replay_is_ignored():
    handover = Handover("unused.pickle")
    key = TicketKey("SZ", "7")

    handover._apply_segment({key: Progress(12, 0, revoked=True)})
    handover._apply_segment({key: Progress(11, 20)})

    assert handover.find("SZ", "7") == Progress(12, 0, revoked=True)


def test_conflict_segment_is_not_published(tmp_path):
    key_sz = LegacyKey("SZ", "7")
    key_sz_zero = LegacyKey("SZ", "0007")
    key_gz = LegacyKey("GZ", "7")
    segments = [
        {
            key_sz: Progress(11, 20),
            key_sz_zero: Progress(10, 24),
        },
        {key_sz_zero: Progress(12, 0, revoked=True)},
        # 对照段：先广州第 1 版，再把深圳补发改成第 12 版待入库。
        {
            key_gz: Progress(1, 6),
            key_sz: Progress(12, 20),
        },
    ]
    stream = tmp_path / "conflict.pickle"
    bounds = write_stream(stream, segments)

    handover = Handover.resume(stream)
    with pytest.raises(ProgressConflict) as exc_info:
        handover.run()

    conflict = exc_info.value
    assert conflict.key.station == "SZ"
    assert conflict.key.ticket == "7"
    assert conflict.revision == 12
    assert "SZ" in str(conflict)
    assert "7" in str(conflict)
    assert "12" in str(conflict)

    # 接班位置停在第二段末尾，深圳保留撤销，广州本段未发布。
    assert handover.position == bounds[2]
    assert handover.find("SZ", "7") == Progress(12, 0, revoked=True)
    assert handover.find("GZ", "7") is None

    # 落盘重启后状态不变，再次接班仍在同一处冲突。
    handover.save()
    restarted = Handover.resume(stream)
    assert restarted.position == bounds[2]
    with pytest.raises(ProgressConflict):
        restarted.run()
    assert restarted.find("GZ", "7") is None
    assert restarted.find("SZ", "7").revoked is True


def test_partial_tail_is_picked_up_after_growth(tmp_path):
    complete = tmp_path / "complete.pickle"
    stream = tmp_path / "progress.pickle"
    bounds = write_stream(complete, build_sz_gz_segments())
    copy_prefix(complete, stream, bounds[1])

    handover = Handover.resume(stream)
    assert handover.run() == 1
    assert handover.position == bounds[1]

    copy_prefix(complete, stream, bounds[3])
    assert handover.run() == 2
    assert handover.position == bounds[3]


def test_accepts_str_and_pathlike_paths(tmp_path):
    stream = tmp_path / "progress.pickle"
    stream.write_bytes(b"")

    assert Handover(str(stream)).path == Path(stream)
    assert Handover(stream).path == Path(stream)


def test_resume_without_state_starts_afresh(tmp_path):
    stream = tmp_path / "progress.pickle"
    stream.write_bytes(b"")

    handover = Handover.resume(stream)

    assert handover.position == 0
    assert handover.entries == {}
    assert handover.run() == 0


def test_resume_rejects_state_saved_for_another_path(tmp_path):
    stream = tmp_path / "progress.pickle"
    stream.write_bytes(b"")
    Handover(stream).save()

    other = tmp_path / "other.pickle"
    other.write_bytes(b"")
    (tmp_path / "other.pickle.handover").write_bytes(
        (tmp_path / "progress.pickle.handover").read_bytes()
    )

    with pytest.raises(ValueError, match="存档路径"):
        Handover.resume(other)


def test_tuple_and_new_keys_are_normalized_like_legacy_keys():
    handover = Handover("unused.pickle")

    handover._apply_segment({("SZ", "0007"): Progress(11, 20)})
    handover._apply_segment(
        {TicketKey("SZ", "7"): Progress(12, 0, revoked=True)}
    )

    assert handover.find("SZ", "7") == Progress(12, 0, revoked=True)

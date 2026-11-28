# SPDX-License-Identifier: MIT

"""
旧版 pickle 进度流向新版索引的接班工具。

旧版入库进程把每一段进度作为一个字典，用同一个 Pickler 逐段追加
到同一个文件：字典的键是冻结的 attrs 对象，按 *仓站 + 原始票号*
（保留前导零）区分，同一个键对象可能在后续段里复用；值携带该票的
修订号与完整进度，撤销同样占用一个修订号。

新版索引改用 *仓站 + 去掉前导零的票号* 作为冻结键
（:class:`TicketKey`），并保证：

* 高修订号覆盖低修订号，低修订号的补发直接忽略；
* 同一仓站同一票号同一修订号出现两份不同进度时抛出
  :class:`ProgressConflict`，指出仓站、票号与修订号；
* 只有完整读出的段才会发布，文件末尾的半截段留待下次接班；
* 接班位置（字节偏移）可落盘，重启后从已确认位置继续，已处理的
  段不会重新成为待入库进度。
"""

import pickle

from pathlib import Path

from ._next_gen import define, field, frozen


__all__ = [
    "Handover",
    "Progress",
    "ProgressConflict",
    "TicketKey",
    "normalize_ticket",
]


def normalize_ticket(ticket):
    """
    去掉票号的前导零；全零票号归一化为 ``"0"``。
    """
    stripped = ticket.lstrip("0")

    return stripped or "0"


@frozen
class TicketKey:
    """
    新版索引使用的冻结键：仓站 + 去前导零票号。
    """

    station: str
    ticket: str

    @classmethod
    def from_raw(cls, station, raw_ticket):
        """
        用旧版键上的原始票号（可能带前导零）构造新键。
        """
        return cls(station, normalize_ticket(raw_ticket))


@frozen
class Progress:
    """
    一张票在某个修订号下的完整进度。

    撤销也占一个修订号，此时 ``revoked`` 为真、``quantity`` 为 0，
    记录仍保留在索引中而不是被删除。
    """

    revision: int
    quantity: int
    revoked: bool = False


class ProgressConflict(Exception):
    """
    同一仓站、同一票号、同一修订号给出了两份不同进度。
    """

    def __init__(self, key, revision, current, incoming):
        self.key = key
        self.revision = revision
        self.current = current
        self.incoming = incoming
        super().__init__(
            "进度冲突：仓站 %s 票号 %s 修订号 %d 同时出现两份不同进度"
            "（%r 与 %r）"
            % (key.station, key.ticket, revision, current, incoming)
        )


def _to_index_key(old_key):
    """
    把旧版冻结键（或 ``(仓站, 票号)`` 元组）归一化为新键。
    """
    if isinstance(old_key, TicketKey):
        return old_key
    if isinstance(old_key, tuple):
        station, raw_ticket = old_key
    else:
        station = old_key.station
        raw_ticket = old_key.ticket

    return TicketKey.from_raw(station, raw_ticket)


@frozen
class _SavedState:
    """
    接班进程落盘的可恢复状态。
    """

    path: str
    position: int
    entries: dict


def _merge(entries, key, progress):
    """
    把一条记录并入临时索引；冲突时抛出 ProgressConflict。

    调用方负责保证冲突时原索引不被改动。
    """
    current = entries.get(key)
    if current is None or progress.revision > current.revision:
        entries[key] = progress
    elif progress.revision == current.revision and progress != current:
        raise ProgressConflict(key, progress.revision, current, progress)


@define
class Handover:
    """
    针对单个 pickle 进度流的可续接班索引。

    用法::

        handover = Handover.resume("progress.pickle")
        try:
            handover.run()
        except ProgressConflict as conflict:
            ...
        handover.save()

    旧进程持续向文件末尾追加段，:meth:`run` 每次只发布完整读出的
    段，半截段保持未确认；:meth:`save` 与 :meth:`resume` 负责跨进程
    保存和恢复已确认的字节位置与索引内容。
    """

    path: Path = field(converter=Path)
    _entries: dict = field(factory=dict, init=False)
    _position: int = field(default=0, init=False)

    @property
    def entries(self):
        """
        已确认的索引：:class:`TicketKey` 到 :class:`Progress` 的映射。
        """
        return self._entries

    @property
    def position(self):
        """
        已确认的接班位置（文件字节偏移）。
        """
        return self._position

    @classmethod
    def resume(cls, path):
        """
        恢复上次保存的接班状态；没有存档时返回空索引并从头接班。
        """
        handover = cls(path)
        state_path = handover._state_path()
        if state_path.exists():
            with state_path.open("rb") as state_file:
                # 存档由接班进程自己写出，来源可信。
                state = pickle.load(state_file)  # noqa: S301
            if state.path != str(handover.path):
                msg = "存档路径 %r 与当前路径 %r 不一致" % (
                    state.path,
                    handover.path,
                )
                raise ValueError(msg)
            handover._entries = dict(state.entries)
            handover._position = state.position

        return handover

    def run(self):
        """
        从已确认位置继续接班，返回本次新确认的段数。

        旧进程在同一个 Pickler 上逐段追加，后续段会通过 pickle memo
        引用前面段里的对象（例如复用的键对象），所以不能从未确认位置
        直接起一个新的 Unpickler——必须从头重放以重建 memo。重放时
        只发布结束偏移超过已确认位置的段；文件末尾不完整的段会被
        跳过，位置不前移。段内任一记录与已发布进度冲突时，整段都不
        发布并抛出 :class:`ProgressConflict`，接班位置停在该段之前。
        """
        applied = 0
        with self.path.open("rb") as stream:
            unpickler = pickle.Unpickler(stream)  # noqa: S301
            while True:
                try:
                    segment = unpickler.load()
                except (EOFError, pickle.UnpicklingError):
                    # 文件末尾的半截段：等旧进程补完后下次再接。
                    break
                end = stream.tell()
                if end <= self._position:
                    # 重放已确认段只为重建 pickle memo，不重新并入。
                    continue

                self._apply_segment(segment)
                self._position = end
                applied += 1

        return applied

    def save(self):
        """
        原子落盘当前已确认的索引与接班位置。
        """
        state_path = self._state_path()
        temporary_path = state_path.with_name(state_path.name + ".tmp")
        state = _SavedState(
            str(self.path), self._position, dict(self._entries)
        )
        with temporary_path.open("wb") as state_file:
            pickle.dump(state, state_file)
        temporary_path.replace(state_path)

    def find(self, station, raw_ticket):
        """
        用仓站与原始票号查询已确认进度；查不到返回 None。
        """
        return self._entries.get(TicketKey.from_raw(station, raw_ticket))

    def _apply_segment(self, segment):
        # 先在副本上并入整段，冲突时原索引保持上一段的已确认状态，
        # 保证同一段内先并入的记录也不会提前发布。
        pending = dict(self._entries)
        for old_key, progress in segment.items():
            _merge(pending, _to_index_key(old_key), progress)
        self._entries = pending

    def _state_path(self):
        return self.path.with_name(self.path.name + ".handover")

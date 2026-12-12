"""原材料的可查询接口与已交前缀的增量解析缓存。

四个可信查询通道对应题面给出的原始证据：

- ``game_ids`` / ``games``：可信局号（片段按 game_id 归局，不同局不混）；
- ``position_before``：缺片前的局面锚点（完整六字段 FEN）；
- ``overlap_claims``：已知相同着的重叠认领（same_move 真假）；
- ``active_layer``：片段起点与每个令牌的原活动层（RAV depth）。

``PrefixParseCache`` 面向“扩大已确认无关棋谱时，续查不反复解析整个
已交前缀”：交付前缀按追加顺序组织，每个棋局以内容哈希为键缓存
pgn-read 的重读结果；续查只解析新增棋局，已交前缀命中缓存。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path

from pgn_read.core.game import Game
from pgn_read.core.parser import PGN

from .engine import fen_identity, normalize_fen
from .tokens import Fragment


class EvidenceQuery:
    """对扫描档案 JSON 的只读查询面。"""

    def __init__(self, document: dict):
        self.document = document
        self._games = {entry["game_id"]: entry for entry in document["games"]}
        self._fragments: dict[str, dict] = {}
        for entry in document["games"]:
            for item in entry.get("fragments", []):
                self._fragments[item["id"]] = item

    @classmethod
    def from_file(cls, path: str | Path) -> "EvidenceQuery":
        return cls(json.loads(Path(path).read_text(encoding="utf-8")))

    def game_ids(self) -> list[str]:
        """可信局号列表（档案顺序）。"""
        return [entry["game_id"] for entry in self.document["games"]]

    def fragments_of(self, game_id: str) -> list[dict]:
        return list(self._games[game_id].get("fragments", []))

    def fragment(self, fragment_id: str) -> dict:
        return self._fragments[fragment_id]

    def position_before(self, fragment_id: str) -> dict:
        """缺片前局面：返回锚点 FEN（规范化六字段）与活动层。

        片段未自带锚点时返回标准开局，并用 ``anchored=False`` 标明。
        """
        item = self._fragments[fragment_id]
        fen = item.get("start_fen")
        if fen:
            return {
                "fragment_id": fragment_id,
                "fen": normalize_fen(fen),
                "fen_identity": fen_identity(fen),
                "start_depth": int(item.get("start_depth", 0)),
                "anchored": True,
            }
        return {
            "fragment_id": fragment_id,
            "fen": normalize_fen(
                "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"
            ),
            "fen_identity": fen_identity(
                "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"
            ),
            "start_depth": int(item.get("start_depth", 0)),
            "anchored": False,
        }

    def position_after(self, fragment_id: str) -> dict | None:
        item = self._fragments[fragment_id]
        if not item.get("end_fen"):
            return None
        return {
            "fragment_id": fragment_id,
            "fen": normalize_fen(item["end_fen"]),
            "fen_identity": fen_identity(item["end_fen"]),
        }

    def overlap_claims(self, game_id: str | None = None) -> list[dict]:
        """已知相同着重叠认领；可按局过滤。"""
        claims: list[dict] = []
        for entry in self.document["games"]:
            if game_id is not None and entry["game_id"] != game_id:
                continue
            for claim in entry.get("overlap_claims", []):
                claims.append(dict(claim))
        return claims

    def active_layer(self, fragment_id: str) -> dict:
        """片段起点活动层及每个结构令牌的绝对层。"""
        item = self._fragments[fragment_id]
        fragment = Fragment(
            fragment_id=fragment_id,
            text=item["text"],
            start_depth=int(item.get("start_depth", 0)),
            start_fen=item.get("start_fen"),
            game_id=item.get("game_id"),
        )
        return {
            "fragment_id": fragment_id,
            "start_depth": fragment.start_depth,
            "tokens": [
                {
                    "index": token.index,
                    "kind": token.kind,
                    "text": token.text,
                    "depth": token.depth,
                }
                for token in fragment.tokens
            ],
        }

    def evidence_summary(self) -> dict:
        return {
            "game_ids": self.game_ids(),
            "fragment_count": len(self._fragments),
            "claims": self.overlap_claims(),
            "anchors": {
                fid: self.position_before(fid)
                for fid in self._fragments
            },
        }


@dataclass
class CachedGame:
    key: str
    source: str
    game_index: int
    text_sha256: str
    game_ok: bool
    error_count: int
    tag_game_id: str | None
    move_token_count: int


class PrefixParseCache:
    """按追加顺序维护已交付 PGN 前缀的 pgn-read 解析缓存。

    用法：先 ``append`` 已确认前缀中的每个棋局文本（或文件），
    再用 ``query`` 做续查。缓存以棋局文本 sha256 为键；稳定前缀
    再次查询时不调用 ``PGN.read_games``，只有新追加的棋局被解析。
    """

    def __init__(self) -> None:
        self._games: list[CachedGame] = []
        self._by_key: dict[str, CachedGame] = {}
        self.parse_invocations = 0
        self.cache_hits = 0

    @staticmethod
    def content_hash(text: str) -> str:
        return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]

    def append_game_text(self, text: str, source: str = "") -> CachedGame:
        key = self.content_hash(text)
        if key in self._by_key:
            self.cache_hits += 1
            return self._by_key[key]
        self.parse_invocations += 1
        parsed = list(PGN(game_class=Game).read_games(text))
        game = parsed[0] if parsed else None
        tag_id = None
        move_count = 0
        error_count = 0
        game_ok = False
        if game is not None:
            tag_id = game.pgn_tags.get("GameId")
            error_count = len(game._error_list)
            game_ok = bool(game.state is None and not game._error_list)
            move_count = sum(
                1
                for delta in getattr(game, "_position_deltas", [])
                if delta is not None
            )
        cached = CachedGame(
            key=key,
            source=source,
            game_index=len(self._games),
            text_sha256=self.content_hash(text),
            game_ok=game_ok,
            error_count=error_count,
            tag_game_id=tag_id,
            move_token_count=move_count,
        )
        self._games.append(cached)
        self._by_key[key] = cached
        return cached

    def append_pgn_file(self, path: str | Path) -> list[CachedGame]:
        text = Path(path).read_text(encoding="utf-8")
        # 一个交付文件可能含多个棋局；按 PGN 终止边界切分不可靠，
        # 这里直接把整文件作为一个前缀单元解析（文件本身就是多局 PGN）。
        return [self.append_game_text(text, source=str(path))]

    def query(self) -> dict:
        """返回当前前缀的查询结果与缓存统计。"""
        return {
            "prefix_games": len(self._games),
            "parse_invocations": self.parse_invocations,
            "cache_hits": self.cache_hits,
            "games": [
                {
                    "index": g.game_index,
                    "source": g.source,
                    "game_id_tag": g.tag_game_id,
                    "game_ok": g.game_ok,
                    "error_count": g.error_count,
                    "position_deltas": g.move_token_count,
                    "sha256_16": g.text_sha256,
                }
                for g in self._games
            ],
        }

    def resume_cursor(self) -> int:
        """续查游标：已交付前缀的棋局数。"""
        return len(self._games)

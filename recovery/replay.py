"""把装配结果拆成可逐段重放的来源清单。

每条段记录对应渲染 PGN 中的一个步（含合并步的多个来源出现），记录：
活动层、原 SAN 文本（不改写）、来源片段与令牌下标、该着前后的完整
FEN、批注来源。``verify_manifest`` 用实际 pgn-read 从记录的前置 FEN
重新走一遍每一步，确认清单中的 FEN 迁移可独立复算。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field

from .engine import Assembly, iter_steps, play_san
from .tokens import Fragment


@dataclass
class SegmentRecord:
    seq: int
    layer: int
    san: str
    occurrences: list[str]
    source_fragments: list[str]
    token_indices: list[int]
    fen_before: str
    fen_after: str
    comments: list[dict] = field(default_factory=list)
    merged: bool = False
    replay_ok: bool | None = None
    replay_fen_after: str | None = None
    replay_error: str | None = None


def _occurrence_key(occ: tuple[str, int]) -> str:
    return f"{occ[0]}#{occ[1]}"


def build_segments(assembly: Assembly) -> list[SegmentRecord]:
    records: list[SegmentRecord] = []
    seq = 0
    for step in iter_steps(assembly.root):
        occurrences = sorted(step.occurrences)
        comments = [
            {
                "fragment": c.fragment_id,
                "token_index": c.token_index,
                "kind": c.kind,
                "text": c.text,
                "depth": c.depth,
            }
            for c in step.comments
        ]
        records.append(
            SegmentRecord(
                seq=seq,
                layer=step.depth,
                san=step.san,
                occurrences=[_occurrence_key(o) for o in occurrences],
                source_fragments=sorted({o[0] for o in occurrences}),
                token_indices=sorted(o[1] for o in occurrences),
                fen_before=step.rec.fen_before,
                fen_after=step.rec.fen_after,
                comments=comments,
                merged=len(occurrences) > 1,
            )
        )
        seq += 1
    return records


def verify_segments(segments: list[SegmentRecord]) -> dict:
    """用 pgn-read 从每条记录的前置 FEN 独立重放该 SAN。"""
    passed = 0
    failures: list[dict] = []
    for segment in segments:
        try:
            after = play_san(segment.san, segment.fen_before)
        except Exception as error:  # 重放失败必须显式上报
            segment.replay_ok = False
            segment.replay_error = str(error)
            failures.append({"seq": segment.seq, "san": segment.san, "error": str(error)})
            continue
        segment.replay_ok = after == segment.fen_after
        segment.replay_fen_after = after
        if segment.replay_ok:
            passed += 1
        else:
            failures.append(
                {
                    "seq": segment.seq,
                    "san": segment.san,
                    "expected": segment.fen_after,
                    "actual": after,
                }
            )
    return {
        "total": len(segments),
        "replayed_ok": passed,
        "failures": failures,
    }


def fragment_token_index_map(fragments: list[Fragment]) -> dict:
    """供核对认领下标：返回 (fragment, token_index) -> 令牌文本/层。"""
    mapping: dict[str, dict[int, dict]] = {}
    for fragment in fragments:
        mapping[fragment.fragment_id] = {
            token.index: {
                "kind": token.kind,
                "text": token.text,
                "depth": token.depth,
            }
            for token in fragment.tokens
        }
    return mapping


def manifest_for_game(
    game_id: str,
    assembly: Assembly,
    fragments: list[Fragment],
    verify: bool = True,
) -> dict:
    segments = build_segments(assembly)
    verification = verify_segments(segments) if verify else None
    return {
        "game_id": game_id,
        "termination": assembly.termination,
        "segment_count": len(segments),
        "verification": verification,
        "claim_index_table": fragment_token_index_map(fragments),
        "segments": [asdict(segment) for segment in segments],
    }

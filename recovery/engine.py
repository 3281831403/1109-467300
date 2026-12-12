"""锚定重放、装配搜索、PGN 渲染与整局重读校验。

装配只接受同时满足以下条件的拼法：

1. 每个棋步都由实际 pgn-read 从可信完整 FEN 重放为合法着法；
2. 片段接合处的活动层（RAV depth）与完整 FEN（含易位权、过路兵）一致；
3. 重叠认领（overlap_claims）的 same_move 判定在最终结构上成立；
4. 渲染出的 PGN 再由 ``PGN.read_games`` 完整重读为一个无错误棋局。

证据无法唯一决定的多种合法装配会全部保留并去重，交由交付层给出
“两份可核验结果”，不会静默选择第一种。
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field

from pgn_read.core.game import Game
from pgn_read.core.gamedata import generate_fen_for_position
from pgn_read.core.parser import PGN, add_token_to_game

from .tokens import (
    ANNOTATION,
    COMMENT,
    END_RAV,
    MOVE,
    START_RAV,
    TERMINATION,
    CommentRec,
    Fragment,
    FragmentError,
    MoveRec,
    Token,
)

STANDARD_START_FEN = (
    "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"
)
_FEN_FIELDS = 6


def normalize_fen(fen: str) -> str:
    """把四字段简写 FEN 补成六字段；非法输入抛错。"""
    fields = str(fen).split()
    if len(fields) == 4:
        fields.extend(["0", "1"])
    if len(fields) != _FEN_FIELDS:
        raise FragmentError(f"不是合法 FEN：{fen!r}")
    return " ".join(fields)


def fen_identity(fen: str) -> str:
    """局面同一性：棋盘、行棋方、易位权、过路兵四字段。

    半回合/全回合计数不影响局面身份；易位权字段不同即不同局面，
    这正是“同记号、易位权不同”陷阱的判别依据。
    """
    return " ".join(normalize_fen(fen).split()[:4])


def same_position(left: str, right: str) -> bool:
    return fen_identity(left) == fen_identity(right)


def _game_fen(game: Game) -> str:
    return generate_fen_for_position(
        game.piece_placement_data.values(),
        game.active_color,
        game.castling_availability,
        game.en_passant_target_square,
        game.halfmove_clock,
        game.fullmove_number,
    )


def _feed(game: Game, text: str) -> None:
    pos = 0
    while pos < len(text):
        if text[pos].isspace():
            pos += 1
            continue
        end = add_token_to_game(text, game, pos)
        if end is None or end == pos:
            raise FragmentError(f"pgn-read 无法理解令牌：{text!r}")
        pos = end


def play_san(san: str, fen: str) -> str:
    """在以 ``fen`` 开局的隔离 pgn-read 棋局中走一步 SAN。

    返回着法后的完整 FEN；着法非法或解析出错时抛 FragmentError。
    """
    game = Game()
    _feed(game, '[SetUp "1"]')
    _feed(game, f'[FEN "{normalize_fen(fen)}"]')
    error_before = len(game._error_list)
    _feed(game, san + " ")
    if game.state is not None or len(game._error_list) > error_before:
        raise FragmentError(f"着法 {san!r} 从 {fen!r} 不合法")
    return _game_fen(game)


@dataclass
class Step:
    """一个活动层块中的一步棋。"""

    san: str
    rec: MoveRec
    depth: int
    occurrences: set[tuple[str, int]] = field(default_factory=set)
    sources: set[str] = field(default_factory=set)
    comments: list[CommentRec] = field(default_factory=list)
    variations: list["Block"] = field(default_factory=list)

    @property
    def fen_before(self) -> str:
        return self.rec.fen_before

    @property
    def fen_after(self) -> str:
        return self.rec.fen_after


@dataclass
class Block:
    """同一活动层上的一段连续棋步，可挂嵌套变着块。"""

    layer: int
    start_fen: str
    steps: list[Step] = field(default_factory=list)
    leading_comments: list[CommentRec] = field(default_factory=list)
    sources: set[str] = field(default_factory=set)

    @property
    def tip_fen(self) -> str:
        return self.steps[-1].fen_after if self.steps else self.start_fen


@dataclass
class Simulation:
    """单个片段独立重放的结果及其局部块树。"""

    fragment: Fragment
    root: Block | None
    legal: bool
    moves: list[MoveRec] = field(default_factory=list)
    reason: str | None = None
    termination: str | None = None


@dataclass(frozen=True)
class OverlapClaim:
    fragment_a: str
    index_a: int
    fragment_b: str
    index_b: int
    same_move: bool

    def pair(self) -> frozenset[tuple[str, int]]:
        return frozenset(
            {
                (self.fragment_a, self.index_a),
                (self.fragment_b, self.index_b),
            }
        )

    def involves(self, fragment_id: str, index: int) -> bool:
        return (self.fragment_a, self.index_a) == (
            fragment_id,
            index,
        ) or (self.fragment_b, self.index_b) == (fragment_id, index)

    def other(self, fragment_id: str, index: int) -> tuple[str, int]:
        if (self.fragment_a, self.index_a) == (fragment_id, index):
            return (self.fragment_b, self.index_b)
        return (self.fragment_a, self.index_a)


@dataclass
class Assembly:
    """一局棋的一种完整合法嵌套装配。"""

    game_id: str
    root: Block
    termination: str = "*"

    def signature(self) -> tuple:
        parts: list[tuple] = []

        def walk(block: Block) -> None:
            for step in block.steps:
                parts.append(
                    (
                        step.depth,
                        step.san,
                        fen_identity(step.fen_before),
                        fen_identity(step.fen_after),
                        tuple(sorted(step.occurrences)),
                        tuple(sorted(c.text for c in step.comments)),
                    )
                )
                for variation in step.variations:
                    walk(variation)

        walk(self.root)
        return (self.game_id, tuple(parts), self.termination)


@dataclass
class GameResult:
    game_id: str
    assemblies: list[Assembly]
    rejected: list[tuple[str, str]]


@dataclass
class RecoveryReport:
    games: dict[str, GameResult]
    simulations: dict[str, Simulation]
    rejected_global: list[tuple[str, str]]

    @property
    def unambiguous(self) -> dict[str, Assembly]:
        return {
            gid: result.assemblies[0]
            for gid, result in self.games.items()
            if len(result.assemblies) == 1
        }

    @property
    def ambiguous(self) -> list[tuple[str, list[Assembly]]]:
        return [
            (gid, result.assemblies)
            for gid, result in sorted(self.games.items())
            if len(result.assemblies) > 1
        ]


# ---------------------------------------------------------------------------
# 片段重放与局部块树
# ---------------------------------------------------------------------------


def _build_local_tree(fragment: Fragment, root_fen: str) -> Simulation:
    """逐令牌重放片段，并把 RAV 结构建成 Block 树。"""
    root_block = Block(layer=fragment.start_depth, start_fen=root_fen)
    block_stack = [root_block]
    # 每条开放行保存 [当前 FEN, 宿主着法之前的 FEN]。
    line_stack = [[root_fen, root_fen]]
    hosts: dict[int, Step] = {}
    last_step_at_depth: dict[int, Step] = {}
    moves: list[MoveRec] = []
    termination = None

    def current_block() -> Block:
        return block_stack[-1]

    try:
        for token in fragment.tokens:
            if token.kind == MOVE:
                cur_fen = line_stack[-1][0]
                after = play_san(token.text, cur_fen)
                rec = MoveRec(
                    fragment.fragment_id,
                    token.index,
                    token.text,
                    token.depth,
                    cur_fen,
                    after,
                )
                moves.append(rec)
                step = Step(
                    san=token.text,
                    rec=rec,
                    depth=token.depth,
                    occurrences={(fragment.fragment_id, token.index)},
                    sources={fragment.fragment_id},
                )
                current_block().steps.append(step)
                current_block().sources.add(fragment.fragment_id)
                line_stack[-1] = [after, cur_fen]
                last_step_at_depth[token.depth] = step
            elif token.kind == START_RAV:
                parent_step = last_step_at_depth.get(token.depth)
                parent_anchor = (
                    parent_step.fen_before
                    if parent_step is not None
                    else line_stack[-1][1]
                )
                child = Block(layer=token.depth + 1, start_fen=parent_anchor)
                child.sources.add(fragment.fragment_id)
                block_stack.append(child)
                line_stack.append([parent_anchor, parent_anchor])
                if parent_step is not None:
                    hosts[id(child)] = parent_step
                last_step_at_depth[token.depth + 1] = None
            elif token.kind == END_RAV:
                child = block_stack.pop()
                line_stack.pop()
                host = hosts.pop(id(child), None)
                if host is None:
                    # 跨片闭合：闭合的是该片开始前已开放的层，由装配
                    # 阶段按层接合处理；这里保留块但不挂接。
                    root_block.leading_comments.append(
                        CommentRec(
                            fragment.fragment_id,
                            token.index,
                            "end_rav",
                            token.text,
                            token.depth,
                        )
                    )
                else:
                    host.variations.append(child)
            elif token.kind == TERMINATION:
                termination = token.text
            elif token.kind in (COMMENT, ANNOTATION):
                comment = CommentRec(
                    fragment.fragment_id,
                    token.index,
                    token.kind,
                    token.text,
                    token.depth,
                )
                host_step = last_step_at_depth.get(token.depth)
                if host_step is not None:
                    host_step.comments.append(comment)
                else:
                    current_block().leading_comments.append(comment)
    except FragmentError as error:
        return Simulation(
            fragment=fragment,
            root=None,
            legal=False,
            moves=moves,
            reason=str(error),
            termination=termination,
        )

    # 片段切在开放 RAV 中间时，把仍在栈上的子块挂到各自宿主。
    while len(block_stack) > 1:
        child = block_stack.pop()
        line_stack.pop()
        host = hosts.pop(id(child), None)
        if host is not None:
            host.variations.append(child)
        else:
            root_block.steps and None

    if not moves:
        return Simulation(
            fragment=fragment,
            root=None,
            legal=False,
            reason="片段没有棋步",
        )
    if fragment.start_fen is not None and not same_position(
        moves[0].fen_before, fragment.start_fen
    ):
        return Simulation(
            fragment=fragment,
            root=None,
            legal=False,
            moves=moves,
            reason=(
                "起始锚点与重放局面不一致："
                f"档案 {fen_identity(fragment.start_fen)}，"
                f"重放 {fen_identity(moves[0].fen_before)}"
            ),
        )
    if fragment.end_fen is not None:
        last = moves[-1]
        if not same_position(last.fen_after, fragment.end_fen):
            return Simulation(
                fragment=fragment,
                root=None,
                legal=False,
                moves=moves,
                reason=(
                    "结束锚点与重放局面不一致："
                    f"档案 {fen_identity(fragment.end_fen)}，"
                    f"重放 {fen_identity(last.fen_after)}"
                ),
            )
    return Simulation(
        fragment=fragment,
        root=root_block,
        legal=True,
        moves=moves,
        termination=termination,
    )


def simulate_fragment(fragment: Fragment, root_fen: str | None = None) -> Simulation:
    anchor = normalize_fen(root_fen or fragment.start_fen or STANDARD_START_FEN)
    return _build_local_tree(fragment, anchor)


# ---------------------------------------------------------------------------
# 树遍历与深拷贝工具
# ---------------------------------------------------------------------------


def iter_steps(block: Block):
    for step in block.steps:
        yield step
        for variation in step.variations:
            yield from iter_steps(variation)


def iter_blocks(block: Block):
    yield block
    for step in block.steps:
        for variation in step.variations:
            yield from iter_blocks(variation)


def clone_tree(block: Block) -> Block:
    new = Block(
        layer=block.layer,
        start_fen=block.start_fen,
        leading_comments=list(block.leading_comments),
        sources=set(block.sources),
    )
    for step in block.steps:
        new_step = Step(
            san=step.san,
            rec=step.rec,
            depth=step.depth,
            occurrences=set(step.occurrences),
            sources=set(step.sources),
            comments=list(step.comments),
            variations=[clone_tree(v) for v in step.variations],
        )
        new.steps.append(new_step)
    return new


def find_owning_block(root: Block, target: Step) -> Block | None:
    for block in iter_blocks(root):
        if target in block.steps:
            return block
    return None


def occurrence_step_map(root: Block) -> dict[tuple[str, int], Step]:
    mapping: dict[tuple[str, int], Step] = {}
    for step in iter_steps(root):
        for occurrence in step.occurrences:
            mapping[occurrence] = step
    return mapping


def records_equal(left: MoveRec, right: MoveRec) -> bool:
    return (
        left.depth == right.depth
        and fen_identity(left.fen_before) == fen_identity(right.fen_before)
        and fen_identity(left.fen_after) == fen_identity(right.fen_after)
    )


# ---------------------------------------------------------------------------
# 装配搜索
# ---------------------------------------------------------------------------


class Assembler:
    def __init__(
        self,
        fragments: list[Fragment],
        claims: list[OverlapClaim],
        root_fens: dict[str, str] | None = None,
    ):
        self.fragments = {f.fragment_id: f for f in fragments}
        self.claims = claims
        self.root_fens = root_fens or {}
        self.simulations: dict[str, Simulation] = {}
        self.rejected_global: list[tuple[str, str]] = []

    def run(self) -> RecoveryReport:
        for fragment in self.fragments.values():
            sim = simulate_fragment(
                fragment, self.root_fens.get(fragment.fragment_id)
            )
            self.simulations[fragment.fragment_id] = sim
            if not sim.legal:
                self.rejected_global.append(
                    (fragment.fragment_id, sim.reason or "重放失败")
                )
        groups: dict[str, list[str]] = {}
        for fragment in self.fragments.values():
            groups.setdefault(fragment.game_id or "?", []).append(
                fragment.fragment_id
            )
        results: dict[str, GameResult] = {}
        for game_id, ids in sorted(groups.items()):
            results[game_id] = self._assemble_game(game_id, ids)
        return RecoveryReport(results, self.simulations, self.rejected_global)

    def _game_root_identity(self, sims: list[Simulation]) -> str:
        for sim in sims:
            if sim.fragment.fragment_id in self.root_fens:
                return fen_identity(
                    normalize_fen(self.root_fens[sim.fragment.fragment_id])
                )
        return fen_identity(STANDARD_START_FEN)

    def _assemble_game(self, game_id: str, ids: list[str]) -> GameResult:
        sims = [self.simulations[i] for i in ids if self.simulations[i].legal]
        rejected: list[tuple[str, str]] = []
        root_identity = self._game_root_identity(sims)

        # 所有片段着法的终点 + 棋局根局面构成“可到达局面”集合。
        reachable = {root_identity}
        for sim in sims:
            for move in sim.moves:
                reachable.add(fen_identity(move.fen_after))

        placeable: list[Simulation] = []
        for sim in sims:
            fragment = sim.fragment
            start_identity = fen_identity(sim.root.start_fen)
            is_root = (
                fragment.start_depth == 0 and start_identity == root_identity
            )
            if is_root or start_identity in reachable:
                placeable.append(sim)
            else:
                reason = (
                    "起始锚点局面在本棋任何已验证着法的终点中都不存在"
                    "（完整 FEN 含易位权/过路兵字段），属于无法接合的"
                    "错误分支片段"
                )
                rejected.append((fragment.fragment_id, reason))

        roots = [
            sim
            for sim in placeable
            if sim.fragment.start_depth == 0
            and fen_identity(sim.root.start_fen) == root_identity
        ]
        if not roots:
            for sim in placeable:
                rejected.append(
                    (sim.fragment.fragment_id, "没有片段从棋局根局面开始")
                )
            return GameResult(game_id, [], rejected)

        assemblies: dict[tuple, Assembly] = {}
        all_ids = {sim.fragment.fragment_id for sim in placeable}
        for root_sim in roots:
            tree = clone_tree(root_sim.root)
            used = {root_sim.fragment.fragment_id}
            self._search(tree, used, all_ids, game_id, assemblies)

        valid: list[Assembly] = []
        for assembly in assemblies.values():
            if self._final_checks(assembly):
                valid.append(assembly)
        valid.sort(key=lambda a: a.signature())
        if not valid:
            for sim in placeable:
                rejected.append(
                    (sim.fragment.fragment_id, "所有接合方式都未通过证据校验")
                )
        return GameResult(game_id, valid, rejected)

    def _search(
        self,
        tree: Block,
        used: set[str],
        all_ids: set[str],
        game_id: str,
        out: dict[tuple, Assembly],
    ) -> None:
        remaining = [
            self.simulations[fid]
            for fid in sorted(all_ids - used)
            if self.simulations[fid].legal
        ]
        if not remaining:
            assembly = Assembly(game_id=game_id, root=tree)
            out[assembly.signature()] = assembly
            return
        for sim in remaining:
            for new_tree in self._splices(tree, sim):
                new_used = set(used)
                new_used.add(sim.fragment.fragment_id)
                self._search(new_tree, new_used, all_ids, game_id, out)

    # -- 接合方式 ---------------------------------------------------------

    def _splices(self, tree: Block, sim: Simulation) -> list[Block]:
        fragment = sim.fragment
        local = sim.root
        wanted = local.start_fen
        results: list[Block] = []

        # 方式一：同层块在尖端续接（锚点 FEN 等于块末端局面）。
        for block in iter_blocks(tree):
            if block.layer == fragment.start_depth and same_position(
                block.tip_fen, wanted
            ):
                candidate = clone_tree(tree)
                target = self._find_clone_block(candidate, tree, block)
                if target is not None and self._extend(target, local):
                    results.append(candidate)

        # 方式二：作为某宿主着法的下一层变着挂接。
        for step in list(iter_steps(tree)):
            if (
                step.depth == fragment.start_depth - 1
                and same_position(step.fen_before, wanted)
            ):
                candidate = clone_tree(tree)
                target_step = self._find_clone_step(candidate, tree, step)
                if target_step is not None:
                    child = clone_tree(local)
                    target_step.variations.append(child)
                    results.append(candidate)

        # 方式三：依据 same_move=True 的重叠认领，把片段首着并入已有步。
        results.extend(self._overlap_splices(tree, sim))

        return self._dedupe_trees(results)

    @staticmethod
    def _find_clone_block(clone_root: Block, original_root: Block, wanted: Block):
        original_matches = [
            b
            for b in iter_blocks(original_root)
            if b.layer == wanted.layer
            and fen_identity(b.start_fen) == fen_identity(wanted.start_fen)
        ]
        try:
            ordinal = original_matches.index(wanted)
        except ValueError:
            return None
        clone_matches = [
            b
            for b in iter_blocks(clone_root)
            if b.layer == wanted.layer
            and fen_identity(b.start_fen) == fen_identity(wanted.start_fen)
        ]
        return clone_matches[ordinal] if ordinal < len(clone_matches) else None

    @staticmethod
    def _find_clone_step(clone_root: Block, original_root: Block, wanted: Step):
        def key(step: Step):
            return (
                step.depth,
                step.san,
                fen_identity(step.fen_before),
            )

        original_matches = [s for s in iter_steps(original_root) if key(s) == key(wanted)]
        ordinal = original_matches.index(wanted)
        clone_matches = [s for s in iter_steps(clone_root) if key(s) == key(wanted)]
        return clone_matches[ordinal] if ordinal < len(clone_matches) else None

    def _claim_between(
        self, occ_a: tuple[str, int], occ_b: tuple[str, int]
    ) -> OverlapClaim | None:
        pair = frozenset({occ_a, occ_b})
        for claim in self.claims:
            if claim.pair() == pair:
                return claim
        return None

    def _overlap_splices(self, tree: Block, sim: Simulation) -> list[Block]:
        if not sim.root.steps:
            return []
        first = sim.root.steps[0]
        results: list[Block] = []
        for host in iter_steps(tree):
            if host.depth != first.depth:
                continue
            claim = None
            for occ_a in first.occurrences:
                for occ_b in host.occurrences:
                    claim = self._claim_between(occ_a, occ_b)
                    if claim is not None:
                        break
                if claim is not None:
                    break
            if claim is None or not claim.same_move:
                continue
            if not records_equal(first.rec, host.rec):
                continue
            candidate = clone_tree(tree)
            host_clone = self._find_clone_step(candidate, tree, host)
            if host_clone is None:
                continue
            owning = find_owning_block(candidate, host_clone)
            local_clone = clone_tree(sim.root)
            if owning is not None and self._merge_into(
                owning, local_clone, host_clone
            ):
                results.append(candidate)
        return results

    def _merge_into(
        self, host_block: Block, local_block: Block, anchor_step: Step
    ) -> bool:
        start = host_block.steps.index(anchor_step)
        for offset, step in enumerate(local_block.steps):
            position = start + offset
            if position < len(host_block.steps):
                host = host_block.steps[position]
                if not records_equal(host.rec, step.rec):
                    return False
                self._merge_step(host, step)
            else:
                if self._denied_equivalent(step, host_block):
                    return False
                host_block.steps.append(step)
                host_block.sources.update(step.sources)
        return True

    @staticmethod
    def _merge_step(existing: Step, incoming: Step) -> None:
        existing.occurrences.update(incoming.occurrences)
        existing.sources.update(incoming.sources)
        existing.comments.extend(incoming.comments)
        existing.variations.extend(incoming.variations)

    def _denied_equivalent(self, step: Step, block: Block) -> bool:
        """若该出现与块内某等价着法之间存在 same_move=False 认领，则禁止。"""
        for occ in step.occurrences:
            for claim in self.claims:
                if not claim.involves(occ[0], occ[1]) or claim.same_move:
                    continue
                other = claim.other(occ[0], occ[1])
                for host in block.steps:
                    if other in host.occurrences and records_equal(
                        host.rec, step.rec
                    ):
                        return True
        return False

    def _extend(self, target: Block, local: Block) -> bool:
        if target.layer != local.layer:
            return False
        if local.leading_comments:
            target.leading_comments.extend(local.leading_comments)
        for step in local.steps:
            equivalent = next(
                (s for s in target.steps if records_equal(s.rec, step.rec)),
                None,
            )
            if equivalent is not None:
                # 同记录已存在：仅当有 same_move 认领时合并，否则视为冲突。
                claim_ok = self._claims_allow_merge(step, equivalent)
                if not claim_ok:
                    return False
                self._merge_step(equivalent, step)
                continue
            if self._denied_equivalent(step, target):
                return False
            target.steps.append(step)
            target.sources.update(step.sources)
        return True

    def _claims_allow_merge(self, incoming: Step, host: Step) -> bool:
        for occ_a in incoming.occurrences:
            for occ_b in host.occurrences:
                claim = self._claim_between(occ_a, occ_b)
                if claim is not None:
                    return claim.same_move
        # 没有认领却记录相同：不同片段在同一接合点产生重复，拒绝。
        return False

    @staticmethod
    def _dedupe_trees(blocks: list[Block]) -> list[Block]:
        unique: dict[tuple, Block] = {}
        for block in blocks:
            assembly = Assembly("?", block)
            sig = assembly.signature()
            # 签名含 game_id；这里只用树部分。
            tree_sig = sig[1:]
            unique.setdefault(tree_sig, block)
        return list(unique.values())

    # -- 完成态证据校验 ----------------------------------------------------

    def _final_checks(self, assembly: Assembly) -> bool:
        text = render_pgn(assembly, include_provenance=False)
        games = list(PGN(game_class=Game).read_games(text))
        if len(games) != 1:
            return False
        game = games[0]
        if game.state is not None or game._error_list or not game.game_ok:
            return False
        mapping = occurrence_step_map(assembly.root)
        for claim in self.claims:
            step_a = mapping.get((claim.fragment_a, claim.index_a))
            step_b = mapping.get((claim.fragment_b, claim.index_b))
            if step_a is None or step_b is None:
                # 认领涉及被拒绝片段时不在本装配内，跳过（拒绝已单独报告）。
                continue
            merged = step_a is step_b
            if claim.same_move != merged:
                return False
        return True


# ---------------------------------------------------------------------------
# 渲染
# ---------------------------------------------------------------------------


def _comment_text(comment: CommentRec) -> str:
    text = comment.text
    if comment.kind == COMMENT and text.startswith(";"):
        return "{" + text[1:].strip() + "}"
    return text


def render_pgn(
    assembly: Assembly,
    include_provenance: bool = True,
    game_tags: list[tuple[str, str]] | None = None,
) -> str:
    """把装配渲染为普通完整 PGN；原 SAN 文本逐字保留。"""
    lines: list[str] = []
    root_fen = normalize_fen(assembly.root.start_fen)
    if fen_identity(root_fen) != fen_identity(STANDARD_START_FEN):
        lines.append('[SetUp "1"]')
        lines.append(f'[FEN "{root_fen}"]')
    for key, value in game_tags or []:
        lines.append(f'[{key} "{value}"]')
    pieces: list[str] = []
    _render_block(assembly.root, pieces, include_provenance, root_is_main=True)
    pieces.append(assembly.termination)
    lines.append(" ".join(pieces))
    lines.append("")
    return "\n".join(lines)


def _render_block(
    block: Block,
    pieces: list[str],
    include_provenance: bool,
    root_is_main: bool = False,
) -> None:
    for comment in block.leading_comments:
        pieces.append(_comment_text(comment))
    for step in block.steps:
        pieces.append(step.san)
        for comment in step.comments:
            pieces.append(_comment_text(comment))
        if include_provenance and len(step.occurrences) > 1:
            src = ",".join(sorted(f"{f}#{i}" for f, i in step.occurrences))
            pieces.append(f"{{merged occurrences {src} layer {step.depth}}}")
        for variation in step.variations:
            pieces.append("(")
            if include_provenance:
                sources = sorted(
                    {
                        occ[0]
                        for s in iter_steps(variation)
                        for occ in s.occurrences
                    }
                )
                pieces.append(
                    f"{{active layer {variation.layer} sources {','.join(sources)}}}"
                )
            _render_block(variation, pieces, include_provenance)
            pieces.append(")")


def provenance_lines(assembly: Assembly) -> list[str]:
    """逐段输出“层 + 原落子 + 锚点 FEN + 来源片段/令牌下标”。"""
    rows: list[str] = []

    def walk(block: Block) -> None:
        for step in block.steps:
            occ = ",".join(sorted(f"{f}#{i}" for f, i in step.occurrences))
            comments = ";".join(
                f"{c.fragment_id}#{c.token_index}:{c.text}"
                for c in step.comments
            )
            rows.append(
                f"L{step.depth} {step.san} "
                f"{fen_identity(step.fen_before)} -> "
                f"{fen_identity(step.fen_after)} occurrences={occ}"
                + (f" comments=[{comments}]" if comments else "")
            )
            for variation in step.variations:
                walk(variation)

    walk(assembly.root)
    return rows


def validate_pgn_text(text: str) -> list[Game]:
    """用实际 pgn-read 重读一段 PGN，返回解析出的棋局列表。"""
    return list(PGN(game_class=Game).read_games(text))


# ---------------------------------------------------------------------------
# 档案入口
# ---------------------------------------------------------------------------


def parse_claims(raw_claims: list[dict]) -> list[OverlapClaim]:
    return [
        OverlapClaim(
            claim["fragment_a"],
            int(claim["index_a"]),
            claim["fragment_b"],
            int(claim["index_b"]),
            bool(claim["same_move"]),
        )
        for claim in raw_claims
    ]


def fragments_from_game_entry(entry: dict) -> list[Fragment]:
    return [
        Fragment(
            fragment_id=item["id"],
            text=item["text"],
            start_depth=int(item.get("start_depth", 0)),
            start_fen=item.get("start_fen"),
            end_fen=item.get("end_fen"),
            game_id=entry["game_id"],
            closes_layer=bool(item.get("terminates_variation", False)),
        )
        for item in entry.get("fragments", [])
    ]


def assemble_archive(document: dict) -> RecoveryReport:
    """对完整档案（含 games 列表）执行恢复搜索。"""
    fragments: list[Fragment] = []
    claims: list[OverlapClaim] = []
    for entry in document.get("games", []):
        fragments.extend(fragments_from_game_entry(entry))
        claims.extend(parse_claims(entry.get("overlap_claims", [])))
    root_fens = document.get("root_fens", {})
    assembler = Assembler(fragments, claims, root_fens)
    return assembler.run()

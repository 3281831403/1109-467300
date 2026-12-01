"""Legality engine and fragment assembly search.

Fragments are replayed with explicit FEN bookkeeping and every SAN move is
checked in an isolated :mod:`pgn_read` game, so castling rights and the
en-passant target are always honoured and a fragment may be cut at any RAV
depth.

Assemblies are held as nested variation blocks: the main block and, attached
to individual steps, the recursive annotation variation blocks at their real
layer.  Two fragments join only when the active layer and full position FEN
agree, and shared moves are merged only when a librarian overlap claim says
they are the same move.  Every completed assembly is rendered and re-parsed
as one PGN game for a final whole-game legality check.

"""

from dataclasses import dataclass, field

from pgn_read.core.constants import FEN_FIELD_DELIM
from pgn_read.core.game import Game
from pgn_read.core.gamedata import generate_fen_for_position
from pgn_read.core.parser import add_token_to_game

from .fragment import (
    ANNOTATION,
    COMMENT,
    END_RAV,
    MOVE,
    START_RAV,
    TERMINATION,
    Boundary,
    Fragment,
    FragmentError,
    MoveRecord,
)

STANDARD_START_FEN = (
    "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"
)


def current_fen(game):
    """Return the full FEN of the game's current board state."""
    return generate_fen_for_position(
        game.piece_placement_data.values(),
        game.active_color,
        game.castling_availability,
        game.en_passant_target_square,
        game.halfmove_clock,
        game.fullmove_number,
    )


def fen_identity(fen):
    """Return the position identity fields of a FEN (counters ignored)."""
    return FEN_FIELD_DELIM.join(fen.split(FEN_FIELD_DELIM)[:4])


def normalize_fen(fen):
    """Fill in default clock fields so an anchor FEN has six fields."""
    fields = fen.split(FEN_FIELD_DELIM)
    if len(fields) == 4:
        fields.extend(("0", "1"))
    if len(fields) != 6:
        raise FragmentError(f"not a FEN: {fen!r}")
    return FEN_FIELD_DELIM.join(fields)


def same_position(left, right):
    """Return True if two FEN strings name the same board position."""
    return fen_identity(normalize_fen(left)) == fen_identity(
        normalize_fen(right)
    )


@dataclass(frozen=True)
class OverlapClaim:
    """Librarian assertion about two move occurrences.

    same_move True allows the occurrences to be merged as one physical move;
    False forces them to stay apart even if notation and position coincide.

    """

    fragment_a: str
    index_a: int
    fragment_b: str
    index_b: int
    same_move: bool

    def involves(self, fragment_id, token_index):
        """Return True if the claim names the given occurrence."""
        return (self.fragment_a, self.index_a) == (
            fragment_id,
            token_index,
        ) or (self.fragment_b, self.index_b) == (fragment_id, token_index)

    def other(self, fragment_id, token_index):
        """Return the other occurrence in the claim."""
        if (self.fragment_a, self.index_a) == (fragment_id, token_index):
            return self.fragment_b, self.index_b
        return self.fragment_a, self.index_a


@dataclass
class FragmentSimulation:
    """The verified result of replaying one fragment from its anchor."""

    fragment: Fragment
    root_fen: str
    legal: bool
    moves: list = field(default_factory=list)
    boundaries: dict = field(default_factory=dict)
    reason: str = None
    termination: str = None

    @property
    def start_boundary(self):
        """Return the boundary immediately before the first move."""
        return Boundary(self.moves[0].fen_before, self.fragment.start_depth)

    def move_at(self, token_index):
        """Return the MoveRecord recorded for a move token index."""
        for move in self.moves:
            if move.token_index == token_index:
                return move
        raise FragmentError(
            f"fragment {self.fragment.fragment_id!r}: no move at token index "
            f"{token_index}"
        )


def _feed_piece(game, piece):
    """Feed one fragment token's text to pgn_read, consuming all matches."""
    position = 0
    while position < len(piece):
        if piece[position].isspace():
            position += 1
            continue
        end = add_token_to_game(piece, game, position)
        if end is None or end == position:
            raise FragmentError(f"token not understood: {piece!r}")
        position = end


def play_san(san, fen):
    """Play one SAN move in an isolated game set up at fen.

    Returns the full FEN after the move, or raises FragmentError if illegal.

    """
    game = Game()
    _feed_piece(game, '[SetUp "1"]')
    _feed_piece(game, f'[FEN "{normalize_fen(fen)}"]')
    before = len(game._error_list)
    _feed_piece(game, san + " ")
    if game.state is not None or len(game._error_list) > before:
        raise FragmentError(f"illegal move {san!r} from {fen!r}")
    return current_fen(game)


def simulate_fragment(fragment, root_fen=None):
    """Replay a fragment from its anchor and verify every move.

    Positions are tracked as explicit FENs with one independent pgn_read game
    per SAN move, so a fragment cut inside any number of open RAVs needs no
    matching start markers.  A start RAV resets the line to the position
    before the preceding move, as PGN recursive annotation variations do.

    """
    root_fen = normalize_fen(
        root_fen or fragment.start_fen or STANDARD_START_FEN
    )
    terminating = {
        token.index
        for token in fragment.tokens
        if fragment.terminates_variation
        and token.kind == END_RAV
        and token.depth == fragment.start_depth - 1
    }

    moves = []
    boundaries = {-1: (root_fen, fragment.start_depth)}
    # Each open line holds [current FEN, FEN before its latest move].
    lines = [[root_fen, root_fen]]
    local_depth = 0
    termination = None

    try:
        for token in fragment.tokens:
            absolute_depth = fragment.start_depth + local_depth
            if token.kind == MOVE:
                fen_before = lines[local_depth][0]
                fen_after = play_san(token.text, fen_before)
                lines[local_depth] = [fen_after, fen_before]
                moves.append(
                    MoveRecord(
                        fragment.fragment_id,
                        token.index,
                        token.text,
                        absolute_depth,
                        fen_before,
                        fen_after,
                    )
                )
                boundaries[token.index] = (fen_after, absolute_depth)
            elif token.kind == START_RAV:
                parent_anchor = lines[local_depth][1]
                lines.append([parent_anchor, parent_anchor])
                local_depth += 1
                boundaries[token.index] = (
                    parent_anchor,
                    fragment.start_depth + local_depth,
                )
            elif token.kind == END_RAV:
                if token.index in terminating:
                    if local_depth != 0:
                        raise FragmentError(
                            "terminating marker is not at the start layer"
                        )
                    local_depth -= 1
                    boundaries[token.index] = (
                        lines[0][0],
                        fragment.start_depth - 1,
                    )
                    continue
                if local_depth == 0:
                    raise FragmentError(
                        "end RAV without a matching start RAV"
                    )
                lines.pop()
                local_depth -= 1
                boundaries[token.index] = (
                    lines[local_depth][0],
                    fragment.start_depth + local_depth,
                )
            elif token.kind == TERMINATION:
                termination = token.text
                boundaries[token.index] = (
                    lines[local_depth][0],
                    absolute_depth,
                )
            else:
                boundaries[token.index] = (
                    lines[local_depth][0],
                    absolute_depth,
                )
    except FragmentError as error:
        return FragmentSimulation(
            fragment, root_fen, False, moves, boundaries, str(error)
        )

    if not moves:
        return FragmentSimulation(
            fragment, root_fen, False, reason="fragment produced no moves"
        )
    if fragment.start_fen is not None and not same_position(
        moves[0].fen_before, fragment.start_fen
    ):
        return FragmentSimulation(
            fragment,
            root_fen,
            False,
            moves,
            boundaries,
            "start anchor does not match replayed position",
        )
    if fragment.end_fen is not None:
        last_move_index = fragment.move_tokens[-1].index
        if not same_position(
            boundaries[last_move_index][0], fragment.end_fen
        ):
            return FragmentSimulation(
                fragment,
                root_fen,
                False,
                moves,
                boundaries,
                "end anchor does not match replayed position",
            )
    return FragmentSimulation(
        fragment, root_fen, True, moves, boundaries, None, termination
    )


@dataclass
class Step:
    """One move in a block with nested variations attached to it."""

    san: str
    record: MoveRecord
    layer: int
    sources: set = field(default_factory=set)
    comments: list = field(default_factory=list)
    variations: list = field(default_factory=list)
    occurrences: set = field(default_factory=set)

    @property
    def fen_after(self):
        return self.record.fen_after


@dataclass
class Block:
    """A sequence of steps on one variation layer."""

    start_fen: str
    layer: int
    steps: list = field(default_factory=list)
    leading_comments: list = field(default_factory=list)

    @property
    def tip_fen(self):
        """FEN at which this block would accept its next step."""
        if not self.steps:
            return self.start_fen
        return self.steps[-1].fen_after


@dataclass
class Assembly:
    """One complete, legal nested-block assembly for a game."""

    game_id: object
    root: Block
    root_fen: str
    order: tuple = field(default_factory=tuple)
    termination: str = "*"

    def signature(self):
        """Return a structural identity for de-duplicating assemblies."""
        parts = []

        def walk(block):
            for step in block.steps:
                parts.append(
                    (
                        step.layer,
                        step.san,
                        fen_identity(step.record.fen_before),
                        fen_identity(step.record.fen_after),
                        tuple(sorted(step.occurrences)),
                    )
                )
                for variation in step.variations:
                    walk(variation)

        walk(self.root)
        return self.game_id, tuple(parts), self.termination


@dataclass
class ReconstructionReport:
    """Outcome of reconstructing games from the supplied fragments."""

    unambiguous: dict = field(default_factory=dict)
    ambiguous: list = field(default_factory=list)
    rejected: list = field(default_factory=list)
    simulations: dict = field(default_factory=dict)


def _clone_block(block):
    """Deep copy a block and every nested variation block."""
    clone = Block(block.start_fen, block.layer)
    clone.leading_comments = list(block.leading_comments)
    for step in block.steps:
        clone.steps.append(
            Step(
                step.san,
                step.record,
                step.layer,
                set(step.sources),
                list(step.comments),
                [_clone_block(variation) for variation in step.variations],
                set(step.occurrences),
            )
        )
    return clone


def _iter_steps(block):
    """Yield every step in reading order, including nested variations."""
    for step in block.steps:
        yield step
        for variation in step.variations:
            yield from _iter_steps(variation)


def _iter_blocks(block):
    """Yield every block, including nested variation blocks."""
    yield block
    for step in block.steps:
        for variation in step.variations:
            yield from _iter_blocks(variation)


def _local_blocks(simulation):
    """Build nested Block objects for one fragment from its token walk.

    Every RAV block is attached to the step it varies from, including a RAV
    still open when the fragment was cut; the final PGN closes every block.

    """
    fragment = simulation.fragment
    root = Block(simulation.root_fen, fragment.start_depth)
    stack = [root]
    hosts = {}
    last_step = {fragment.start_depth: None}
    for token in fragment.tokens:
        if token.kind == MOVE:
            record = simulation.move_at(token.index)
            step = Step(
                record.san,
                record,
                token.depth,
                {fragment.fragment_id},
                occurrences={(fragment.fragment_id, token.index)},
            )
            stack[-1].steps.append(step)
            last_step[token.depth] = step
        elif token.kind == START_RAV:
            anchor_fen, _ = simulation.boundaries[token.index]
            nested = Block(anchor_fen, token.depth + 1)
            # The '(' token carries the parent layer, so the RAV varies from
            # the latest move on that same layer.
            hosts[id(nested)] = last_step.get(token.depth)
            stack.append(nested)
            last_step[token.depth + 1] = None
        elif token.kind == END_RAV:
            finished = stack.pop()
            host = hosts.pop(id(finished), None)
            if host is None:
                raise FragmentError(
                    f"fragment {fragment.fragment_id!r}: RAV has no move to "
                    "vary from"
                )
            host.variations.append(finished)
        elif token.kind in (COMMENT, ANNOTATION):
            step = last_step.get(token.depth)
            if step is not None:
                step.comments.append((token.kind, token.text))
            else:
                # A comment before the first move of a block stays with the
                # block rather than being silently dropped.
                stack[-1].leading_comments.append(
                    (token.kind, token.text)
                )
        # TERMINATION is handled by the engine, not the block tree.
    for open_block in stack[1:]:
        host = hosts.get(id(open_block))
        if host is None:
            raise FragmentError(
                f"fragment {fragment.fragment_id!r}: open RAV has no move "
                "to vary from"
            )
        host.variations.append(open_block)
    return root


class ReconstructionEngine:
    """Search every legal way to assemble the supplied fragments."""

    def __init__(self, fragments, overlap_claims=None, root_fens=None):
        self.fragments = {
            fragment.fragment_id: fragment for fragment in fragments
        }
        self.overlap_claims = list(overlap_claims or ())
        self.root_fens = dict(root_fens or ())
        self.simulations = {}
        self.report = ReconstructionReport()

    def run(self):
        """Simulate all fragments, then assemble and classify the games."""
        self._simulate_all()
        for game_id, fragment_ids in self._group_fragments().items():
            self._assemble_game(game_id, fragment_ids)
        self.report.simulations = dict(self.simulations)
        return self.report

    def _simulate_all(self):
        for fragment in self.fragments.values():
            simulation = simulate_fragment(
                fragment, self.root_fens.get(fragment.fragment_id)
            )
            self.simulations[fragment.fragment_id] = simulation
            if not simulation.legal:
                self.report.rejected.append(
                    (fragment.fragment_id, simulation.reason)
                )

    def _group_fragments(self):
        groups = {}
        for fragment in self.fragments.values():
            groups.setdefault(fragment.game_id, []).append(
                fragment.fragment_id
            )
        return groups

    def _assemble_game(self, game_id, fragment_ids):
        simulations = [
            self.simulations[fragment_id]
            for fragment_id in fragment_ids
            if self.simulations[fragment_id].legal
        ]
        simulations, unanchorable = self._drop_unanchorable(simulations)
        for fragment_id in unanchorable:
            self.report.rejected.append(
                (
                    fragment_id,
                    "start position is not reached by any other fragment",
                )
            )
        roots = self._root_candidates(simulations)
        if not roots:
            for simulation in simulations:
                self.report.rejected.append(
                    (
                        simulation.fragment.fragment_id,
                        "no fragment starts at a root position",
                    )
                )
            return

        results = {}
        all_ids = {
            simulation.fragment.fragment_id for simulation in simulations
        }
        for root in roots:
            self._attach(
                Block(root.root_fen, 0),
                root,
                results,
                all_ids,
                game_id,
                root.termination or "*",
            )
        assemblies = list(results.values())
        if not assemblies:
            for simulation in simulations:
                self.report.rejected.append(
                    (
                        simulation.fragment.fragment_id,
                        "fragments cannot be joined legally",
                    )
                )
        elif len(assemblies) == 1:
            self.report.unambiguous[game_id] = assemblies[0]
        else:
            self.report.ambiguous.append((game_id, assemblies))

    def _drop_unanchorable(self, simulations):
        """Split off fragments whose start FEN no other fragment reaches.

        A root fragment (layer zero at the shared start position) is always
        kept.  A decoy whose board layout matches but whose castling rights
        or en-passant state differ is dropped here, so it cannot block the
        game reconstructed from the consistent fragments.

        """
        game_root = fen_identity(self._game_root_fen(simulations))
        # Only move endpoints and the genuine game root anchor a fragment;
        # a fragment's own start FEN is never evidence that it is reachable.
        reachable = {game_root}
        for simulation in simulations:
            for move in simulation.moves:
                reachable.add(fen_identity(move.fen_after))
        anchored = []
        unanchorable = []
        for simulation in simulations:
            fragment = simulation.fragment
            start_identity = fen_identity(simulation.start_boundary.fen)
            is_root = (
                fragment.start_depth == 0 and start_identity == game_root
            )
            if is_root or start_identity in reachable:
                anchored.append(simulation)
            else:
                unanchorable.append(fragment.fragment_id)
        return anchored, unanchorable

    def _root_candidates(self, simulations):
        game_root = self._game_root_fen(simulations)
        roots = []
        for simulation in simulations:
            fragment = simulation.fragment
            if fragment.start_depth != 0:
                continue
            if same_position(simulation.start_boundary.fen, game_root):
                roots.append(simulation)
        return roots

    def _game_root_fen(self, simulations):
        """Resolve the game's start FEN from explicit overrides or default."""
        for simulation in simulations:
            fragment_id = simulation.fragment.fragment_id
            if fragment_id in self.root_fens:
                return normalize_fen(self.root_fens[fragment_id])
        return STANDARD_START_FEN

    def _attach(
        self, root_block, simulation, results, all_ids, game_id, termination
    ):
        """Try every legal splice of one fragment and recurse."""
        splices = self._splices(root_block, simulation)
        if not splices:
            return
        if simulation.termination:
            termination = simulation.termination
        used = self._used_fragments(root_block)
        used.add(simulation.fragment.fragment_id)
        remaining = [
            self.simulations[fragment_id]
            for fragment_id in all_ids
            if fragment_id not in used
        ]
        for spliced_root in splices:
            order = tuple(sorted(used))
            if not remaining:
                assembly = self._build_assembly(
                    spliced_root, game_id, order, termination
                )
                if assembly is not None:
                    results[assembly.signature()] = assembly
                continue
            candidates = [
                candidate
                for candidate in remaining
                if self._splices(spliced_root, candidate)
            ]
            for candidate in candidates:
                self._attach(
                    spliced_root,
                    candidate,
                    results,
                    all_ids,
                    game_id,
                    termination,
                )

    @staticmethod
    def _used_fragments(root_block):
        used = set()
        for step in _iter_steps(root_block):
            used.update(step.sources)
        return used

    def _splices(self, root_block, simulation):
        """Return deep-copied roots with this fragment spliced each way."""
        fragment = simulation.fragment
        local_root = _local_blocks(simulation)
        layer = fragment.start_depth
        wanted = simulation.start_boundary.fen
        results = []

        if layer == 0:
            if same_position(root_block.tip_fen, wanted):
                clone = _clone_block(root_block)
                if self._extend_block(clone, _clone_block(local_root)):
                    results.append(clone)
            for clone in self._overlap_splices(root_block, local_root, layer):
                results.append(clone)
            return self._dedupe(results)

        for block in _iter_blocks(root_block):
            if block.layer == layer and same_position(block.tip_fen, wanted):
                clone = _clone_block(root_block)
                target = self._find_block_ordinal(
                    clone, root_block, block
                )
                if target is not None and self._extend_block(
                    target, _clone_block(local_root)
                ):
                    results.append(clone)
            for clone in self._overlap_splices(root_block, local_root, layer):
                results.append(clone)
        for step in _iter_steps(root_block):
            if (
                step.layer == layer - 1
                and same_position(step.record.fen_before, wanted)
            ):
                clone = _clone_block(root_block)
                target = self._find_step_ordinal(
                    clone, root_block, step
                )
                if target is not None and self._open_variation(
                    target, _clone_block(local_root)
                ):
                    results.append(clone)
        return self._dedupe(results)

    @staticmethod
    def _find_step_ordinal(clone_root, original_root, wanted_step):
        """Find the clone step at the same traversal ordinal as wanted.

        Content alone is not enough because distinct moves can share notation
        and position, so the matching steps are paired by ordinal among the
        steps with the same layer, SAN and pre-move position.

        """
        def key(step):
            return (
                step.layer,
                step.san,
                fen_identity(step.record.fen_before),
            )

        original_matches = [
            step
            for step in _iter_steps(original_root)
            if key(step) == key(wanted_step)
        ]
        ordinal = original_matches.index(wanted_step)
        clone_matches = [
            step
            for step in _iter_steps(clone_root)
            if key(step) == key(wanted_step)
        ]
        if ordinal >= len(clone_matches):
            return None
        return clone_matches[ordinal]

    def _overlap_splices(self, root_block, local_block, layer):
        """Align a fragment onto existing steps through same-move claims.

        The fragment's first step overlaps an existing step on the same layer
        via a same_move claim; overlapping steps are merged and any later
        steps extend that block.

        """
        if not local_block.steps:
            return []
        first = local_block.steps[0]
        results = []
        for host_step in _iter_steps(root_block):
            if host_step.layer != layer:
                continue
            claim = self._claim_for_occurrences(first, host_step)
            if claim is None or not claim.same_move:
                continue
            if not self._same_record(first.record, host_step.record):
                continue
            clone = _clone_block(root_block)
            local_clone = _clone_block(local_block)
            target = self._find_step_ordinal(
                clone, root_block, host_step
            )
            if target is None:
                continue
            host_block = self._owning_block(clone, target)
            if host_block is None or not self._merge_from(
                host_block, local_clone, target
            ):
                continue
            results.append(clone)
        return results

    def _merge_from(self, host_block, local_block, anchor_step):
        """Merge a fragment block whose first step equals anchor_step."""
        start = host_block.steps.index(anchor_step)
        for offset, step in enumerate(local_block.steps):
            position = start + offset
            if position < len(host_block.steps):
                host = host_block.steps[position]
                if not self._same_record(host.record, step.record):
                    return False
                claim = self._claim_for_occurrences(step, host)
                if claim is None or not claim.same_move:
                    return False
                self._merge_step(host, step)
            else:
                if self._denied_as_new(step, host_block):
                    return False
                host_block.steps.append(step)
        return True

    def _claim_for_occurrences(self, local_step, host_step):
        for occurrence in local_step.occurrences:
            for host_occurrence in host_step.occurrences:
                claim = self._claim_for_pair(occurrence, host_occurrence)
                if claim is not None:
                    return claim
        return None

    def _claim_for_pair(self, occurrence_a, occurrence_b):
        for claim in self.overlap_claims:
            pair = {
                (claim.fragment_a, claim.index_a),
                (claim.fragment_b, claim.index_b),
            }
            if pair == {occurrence_a, occurrence_b}:
                return claim
        return None

    @staticmethod
    def _owning_block(root_block, target_step):
        def search(block):
            if target_step in block.steps:
                return block
            for step in block.steps:
                for variation in step.variations:
                    found = search(variation)
                    if found is not None:
                        return found
            return None

        return search(root_block)

    def _open_variation(self, host_step, local_block):
        """Attach a fragment's root block as a variation of a host step."""
        if not self._claim_compatible(local_block, host_step.variations + [
            Block(host_step.record.fen_before, host_step.layer)
        ]):
            return False
        for variation in host_step.variations:
            merged = self._try_merge(variation, local_block)
            if merged:
                return True
        host_step.variations.append(local_block)
        return True

    def _try_merge(self, existing_block, local_block):
        """Merge local steps into a variation via a same-move claim."""
        changed = False
        for step in list(local_block.steps):
            equivalent = self._equivalent_step(existing_block, step)
            if equivalent is None:
                continue
            if not self._claimed_same(step, equivalent):
                return False
            self._merge_step(equivalent, step)
            local_block.steps.remove(step)
            changed = True
        if local_block.steps:
            existing_block.steps.extend(local_block.steps)
        return changed or not local_block.steps

    @staticmethod
    def _merge_step(existing, step):
        """Combine a proven-same move occurrence into an existing step."""
        existing.sources.update(step.sources)
        existing.occurrences.update(step.occurrences)
        for nested in step.variations:
            existing.variations.append(nested)

    def _extend_block(self, host_block, local_block):
        """Append a fragment's steps onto an existing block at its tip."""
        if host_block.layer != local_block.layer:
            return False
        if not self._claim_compatible(local_block, [host_block]):
            return False
        if host_block.steps and local_block.leading_comments:
            host_block.steps[-1].comments.extend(
                local_block.leading_comments
            )
        elif local_block.leading_comments:
            host_block.leading_comments.extend(
                local_block.leading_comments
            )
        for step in local_block.steps:
            existing = self._equivalent_step(host_block, step)
            if existing is not None:
                if self._claimed_different(step, existing):
                    return False
                if self._claimed_same(step, existing):
                    self._merge_step(existing, step)
                    continue
            if self._denied_as_new(step, host_block):
                return False
            host_block.steps.append(step)
        return True

    def _claim_compatible(self, local_block, host_blocks):
        """Reject overlap claims contradicted by this splice position."""
        for step in local_block.steps:
            record = step.record
            for claim in self._claims_for(
                record.fragment_id, record.token_index
            ):
                other_id, other_index = claim.other(
                    record.fragment_id, record.token_index
                )
                for block in host_blocks:
                    for host_step in _iter_steps(block):
                        host_record = host_step.record
                        if (
                            host_record.fragment_id,
                            host_record.token_index,
                        ) != (other_id, other_index):
                            continue
                        if claim.same_move != self._same_record(
                            record, host_record
                        ):
                            return False
        return True

    def _denied_as_new(self, step, host_block):
        record = step.record
        for claim in self._claims_for(
            record.fragment_id, record.token_index
        ):
            if claim.same_move:
                continue
            other_id, other_index = claim.other(
                record.fragment_id, record.token_index
            )
            for host_step in host_block.steps:
                host_record = host_step.record
                if (
                    host_record.fragment_id,
                    host_record.token_index,
                ) == (other_id, other_index) and self._same_record(
                    record, host_record
                ):
                    return True
        return False

    def _claimed_same(self, step, existing):
        record = step.record
        for claim in self._claims_for(
            record.fragment_id, record.token_index
        ):
            other_id, other_index = claim.other(
                record.fragment_id, record.token_index
            )
            if (
                existing.record.fragment_id == other_id
                and existing.record.token_index == other_index
            ):
                return claim.same_move
        return False

    def _claimed_different(self, step, existing):
        record = step.record
        return any(
            claim.involves(record.fragment_id, record.token_index)
            and not claim.same_move
            and (
                claim.other(record.fragment_id, record.token_index)
                == (
                    existing.record.fragment_id,
                    existing.record.token_index,
                )
            )
            for claim in self.overlap_claims
        )

    @staticmethod
    def _same_record(left, right):
        return (
            left.depth == right.depth
            and same_position(left.fen_before, right.fen_before)
            and same_position(left.fen_after, right.fen_after)
        )

    def _equivalent_step(self, block, step):
        for candidate in block.steps:
            if self._same_record(candidate.record, step.record):
                return candidate
        return None

    @staticmethod
    def _find_block_ordinal(clone_root, original_root, wanted_block):
        """Find the clone block at the same traversal ordinal as wanted."""
        def key(block):
            return block.layer, fen_identity(block.start_fen)

        original_matches = [
            block
            for block in _iter_blocks(original_root)
            if key(block) == key(wanted_block)
        ]
        ordinal = original_matches.index(wanted_block)
        clone_matches = [
            block
            for block in _iter_blocks(clone_root)
            if key(block) == key(wanted_block)
        ]
        if ordinal >= len(clone_matches):
            return None
        return clone_matches[ordinal]

    def _claims_for(self, fragment_id, token_index):
        return [
            claim
            for claim in self.overlap_claims
            if claim.involves(fragment_id, token_index)
        ]

    @staticmethod
    def _dedupe(blocks):
        unique = {}
        for block in blocks:
            unique[ReconstructionEngine._block_signature(block)] = block
        return list(unique.values())

    @staticmethod
    def _block_signature(block):
        parts = []

        def walk(bl):
            for step in bl.steps:
                parts.append(
                    (
                        step.layer,
                        step.san,
                        fen_identity(step.record.fen_before),
                        tuple(sorted(step.occurrences)),
                    )
                )
                for variation in step.variations:
                    walk(variation)

        walk(block)
        return tuple(parts)

    def _build_assembly(self, root_block, game_id, order, termination):
        assembly = Assembly(
            game_id=game_id,
            root=root_block,
            root_fen=root_block.start_fen,
            order=order,
            termination=termination,
        )
        from .render import validate_assembly

        if not validate_assembly(
            assembly, self.overlap_claims
        ):
            return None
        return assembly

"""recovery 工具包与交付证据的单元测试。

运行：python3 -m unittest discover -s tests -v
或：python3 -m pytest tests -q
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from recovery.engine import (  # noqa: E402
    Assembler,
    OverlapClaim,
    assemble_archive,
    fen_identity,
    play_san,
    render_pgn,
    validate_pgn_text,
)
from recovery.query import EvidenceQuery, PrefixParseCache  # noqa: E402
from recovery.replay import build_segments, verify_segments  # noqa: E402
from recovery.tokens import Fragment  # noqa: E402

CASE = ROOT / "case"
CANONICAL = json.loads((CASE / "canonical_archive.json").read_text("utf-8"))
DEEP = json.loads((CASE / "deep_terminal_case.json").read_text("utf-8"))
COMBINED = {"games": CANONICAL["games"] + DEEP["games"]}

AFTER_E4 = (
    "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq e3 0 1"
)
AFTER_EE_NF3 = (
    "rnbqkbnr/pppp1ppp/8/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R b KQkq - 1 2"
)


class TokenIndexTests(unittest.TestCase):
    def test_claim_indices_match_token_stream(self):
        texts = {
            "A1": "e4 e5 Nf3 Nc6 Bc4 {scan note [Event \"x\"] 1-0} Bc5",
            "V1": "e5 d4 ( Nf3",
            "C1": "e4 e5 Nf3 Nc6",
            "C2": "Nc6 Bc4 Bc5",
        }
        fragments = {
            fid: Fragment(fid, text) for fid, text in texts.items()
        }
        self.assertEqual(fragments["A1"].token_by_index(1).text, "e5")
        self.assertEqual(fragments["A1"].token_by_index(2).text, "Nf3")
        self.assertEqual(fragments["V1"].token_by_index(0).text, "e5")
        self.assertEqual(fragments["V1"].token_by_index(3).text, "Nf3")
        self.assertEqual(fragments["C1"].token_by_index(3).text, "Nc6")
        self.assertEqual(fragments["C2"].token_by_index(0).text, "Nc6")

    def test_comment_result_text_is_one_comment_token(self):
        fragment = Fragment("A1", "Bc4 {scan note [Event \"x\"] 1-0} Bc5")
        comments = [t for t in fragment.tokens if t.kind == "comment"]
        self.assertEqual(len(comments), 1)
        self.assertIn("1-0", comments[0].text)
        self.assertEqual(comments[0].depth, 0)


class AnchorReplayTests(unittest.TestCase):
    def test_known_anchor_fens(self):
        self.assertEqual(play_san("e4", "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"), AFTER_E4)
        self.assertEqual(
            play_san("Nf3", "rnbqkbnr/pppp1ppp/8/4p3/4P3/8/PPPP1PPP/RNBQKBNR w KQkq e6 0 2"),
            AFTER_EE_NF3,
        )

    def test_castling_rights_change_position_identity(self):
        full = "r1bqk1nr/pppp1ppp/2n5/2b1p3/2B1P3/5N2/PPPP1PPP/RNBQK2R w KQkq - 4 4"
        decoy = full.replace(" KQkq ", " KQ ")
        self.assertNotEqual(fen_identity(full), fen_identity(decoy))
        # 同一记号 c3 在两个易位权锚点下都合法。
        self.assertTrue(play_san("c3", full).startswith(
            "r1bqk1nr/pppp1ppp/2n5/2b1p3/2B1P3/2P2N2/PP1P1PPP/RNBQK2R b KQkq"
        ))
        self.assertTrue(play_san("c3", decoy).startswith(
            "r1bqk1nr/pppp1ppp/2n5/2b1p3/2B1P3/2P2N2/PP1P1PPP/RNBQK2R b KQ"
        ))


class AssemblyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.report = assemble_archive(COMBINED)

    def test_game_a_unique_and_decoy_rejected(self):
        result = self.report.games["A"]
        self.assertEqual(len(result.assemblies), 1)
        rejected_ids = [fid for fid, _ in result.rejected]
        self.assertIn("A_DECOY", rejected_ids)
        reason = dict(result.rejected)["A_DECOY"]
        self.assertIn("易位权", reason)
        pgn = render_pgn(result.assemblies[0], include_provenance=False)
        self.assertIn(
            "e4 e5 ( e5 d4 ( Nf3 Nc6 ) Nf6 ) Nf3 Nc6 Bc4 "
            '{scan note [Event "x"] 1-0} Bc5 c3 Nf6 d4 *',
            pgn.replace("\n", " "),
        )

    def test_game_b_has_two_equally_valid_assemblies(self):
        result = self.report.games["B"]
        self.assertEqual(len(result.assemblies), 2)
        signatures = {a.signature() for a in result.assemblies}
        self.assertEqual(len(signatures), 2)
        for assembly in result.assemblies:
            games = validate_pgn_text(
                render_pgn(assembly, include_provenance=False)
            )
            self.assertEqual(len(games), 1)
            self.assertTrue(games[0].game_ok)
        hosts = []
        for assembly in result.assemblies:
            segments = build_segments(assembly)
            verify = verify_segments(segments)
            self.assertEqual(verify["failures"], [])
            b2 = [s for s in segments if "B2#0" in s.occurrences][0]
            self.assertEqual(b2.layer, 1)
            hosts.append(b2)
        # 两个方案中 B2 e4 的前置 FEN 都是标准开局身份。
        for segment in hosts:
            self.assertEqual(fen_identity(segment.fen_before),
                             fen_identity("rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"))

    def test_game_c_merges_positive_overlap(self):
        assembly = self.report.games["C"].assemblies[0]
        mapping = {}
        for step in __import__("recovery.engine", fromlist=["iter_steps"]).iter_steps(assembly.root):
            for occ in step.occurrences:
                mapping[occ] = step
        merged = mapping[("C1", 3)]
        self.assertIs(merged, mapping[("C2", 0)])
        self.assertEqual(merged.sources, {"C1", "C2"})
        segments = build_segments(assembly)
        nc6 = [s for s in segments if s.san == "Nc6"][0]
        self.assertTrue(nc6.merged)
        self.assertEqual(verify_segments(build_segments(assembly))["failures"], [])

    def test_game_d_deep_terminal_comment(self):
        assembly = self.report.games["D"].assemblies[0]
        segments = build_segments(assembly)
        deep = [s for s in segments if s.layer == 2 and s.comments]
        self.assertTrue(deep)
        comment_text = " ".join(c["text"] for s in deep for c in s.comments)
        self.assertIn("终局", comment_text)
        self.assertIn("1-0", comment_text)
        pgn = render_pgn(assembly, include_provenance=True)
        games = validate_pgn_text(pgn)
        self.assertEqual(len(games), 1)
        self.assertTrue(games[0].game_ok)
        self.assertTrue(pgn.rstrip().endswith("*"))

    def test_denied_merge_is_invalid(self):
        # 构造把 A1#1 与 V1#0 合并为同一步的错误装配；deny 认领必须否决。
        after_e5 = play_san("e5", AFTER_E4)
        rec = __import__(
            "recovery.engine", fromlist=["MoveRec"]
        ).MoveRec("WRONG", 0, "e5", 0, AFTER_E4, after_e5)
        step = __import__("recovery.engine", fromlist=["Step"]).Step(
            san="e5",
            rec=rec,
            depth=0,
            occurrences={("A1", 1), ("V1", 0)},
            sources={"A1", "V1"},
        )
        block = __import__("recovery.engine", fromlist=["Block"]).Block(
            layer=0, start_fen=AFTER_E4, steps=[step]
        )
        wrong = __import__("recovery.engine", fromlist=["Assembly"]).Assembly(
            game_id="A", root=block
        )
        claim = OverlapClaim("A1", 1, "V1", 0, False)
        assembler = Assembler([], [claim])
        self.assertFalse(assembler._final_checks(wrong))


class QueryCacheTests(unittest.TestCase):
    def test_evidence_query_channels(self):
        query = EvidenceQuery(CANONICAL)
        self.assertEqual(query.game_ids(), ["A", "B", "C"])
        pos = query.position_before("V1")
        self.assertTrue(pos["anchored"])
        self.assertEqual(fen_identity(pos["fen"]), fen_identity(AFTER_E4))
        layers = query.active_layer("V1")
        nf3 = [t for t in layers["tokens"] if t["text"] == "Nf3"][0]
        self.assertEqual(nf3["depth"], 2)
        claims_a = query.overlap_claims("A")
        self.assertEqual(len(claims_a), 2)
        self.assertTrue(all(c["same_move"] is False for c in claims_a))
        claims_c = query.overlap_claims("C")
        self.assertTrue(claims_c[0]["same_move"] is True)

    def test_prefix_cache_does_not_reparse_stable_prefix(self):
        cache = PrefixParseCache()
        pgn_dir = ROOT / "deliverables" / "confirmed"
        texts = [
            (pgn_dir / "game_A_main_with_variations.pgn").read_text("utf-8"),
            (pgn_dir / "game_C_overlap_merged.pgn").read_text("utf-8"),
            (pgn_dir / "game_D_deep_terminal_annotation.pgn").read_text("utf-8"),
        ]
        for text in texts:
            cache.append_game_text(text)
        self.assertEqual(cache.parse_invocations, 3)
        for text in texts:
            cache.append_game_text(text)
        self.assertEqual(cache.parse_invocations, 3)
        self.assertEqual(cache.cache_hits, 3)
        self.assertTrue(all(g["game_ok"] for g in cache.query()["games"]))


if __name__ == "__main__":
    unittest.main(verbosity=2)

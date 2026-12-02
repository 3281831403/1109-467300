# -*- coding: utf-8 -*-
"""Tests for the CBOR indefinite-text chunk delivery planner."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import cbor
import chunk_plan as cp


BATCH_PATH = ROOT / "batch_notes.json"
BATCH = json.loads(BATCH_PATH.read_text(encoding="utf-8"))
NOTES = {note["id"]: note for note in BATCH["notes"]}


def plan(note_id):
    return cp.plan_note(NOTES[note_id])


def brute_force_best(note):
    """Exhaustive partition oracle using the same evidence checks."""
    text = note["text"]
    body = text.encode("utf-8")
    cap = int(note["chunk_max_bytes"])
    max_chunks = int(note["max_chunks"])
    boundaries = cp.utf8_boundaries(body)

    tickets_at = {}
    for ticket in note.get("tickets", []):
        block, _audit = cp.audit_ticket(ticket, text, body, cap)
        if block is not None:
            start, end = ticket["interval"]
            tickets_at.setdefault((start, end), []).append(
                (len(block), ticket.get("id"), block.hex())
            )

    best = {"key": None, "intervals": None, "reward": None}

    def edge_options(start, end):
        segment_text = body[start:end].decode("utf-8")
        fresh_blob = cbor.dumps(segment_text)
        options = []
        for size, ticket_id, block_hex in tickets_at.get((start, end), []):
            options.append((size, "original_block", ticket_id, block_hex))
        if len(fresh_blob) <= cap:
            options.append((len(fresh_blob), "reencoded", None, fresh_blob.hex()))
        return options

    def enumerate_partitions(boundary_index, edges):
        if boundary_index == len(boundaries) - 1:
            chunk_count = len(edges)
            if chunk_count > max_chunks:
                return
            reward = sum(size for size, kind, _end, _tid, _hex in edges
                         if kind == "original_block")
            cuts = tuple(end for _size, _kind, end, _tid, _hex in edges[:-1])
            key = (-reward, chunk_count, cuts)
            if best["key"] is None or key < best["key"]:
                best["key"] = key
                best["reward"] = reward
                best["edge_ends"] = [edge[2] for edge in edges]
            return
        for next_index in range(boundary_index + 1, len(boundaries)):
            start = boundaries[boundary_index]
            end = boundaries[next_index]
            for size, kind, ticket_id, block_hex in edge_options(start, end):
                if size > cap:
                    continue
                enumerate_partitions(
                    next_index,
                    edges + [(size, kind, end, ticket_id, block_hex)],
                )

    enumerate_partitions(0, [])
    return best


class CanonicalVignetteTests(unittest.TestCase):
    def test_ae_bcd_matches_prescribed_delivery(self):
        result = plan("ae-bcd")
        self.assertEqual(result["status"], "planned")
        self.assertEqual(result["chunk_count"], 2)
        self.assertEqual(result["cuts_byte_offsets"], [3])
        self.assertEqual(
            [chunk["interval"] for chunk in result["chunks"]],
            [[0, 3], [3, 6]],
        )
        first, second = result["chunks"]
        self.assertEqual(first["text"], "Aé")
        self.assertEqual(first["encoding"], "reencoded")
        self.assertEqual(first["encoded_hex"], cbor.dumps("Aé").hex())
        self.assertEqual(first["encoded_bytes"], 4)
        self.assertEqual(second["text"], "BCD")
        self.assertEqual(second["encoding"], "original_block")
        self.assertEqual(second["ticket_id"], "ticket-yi-bcd")
        self.assertEqual(second["source_archive"], "乙档")
        self.assertEqual(second["encoded_hex"], "63424344")
        self.assertEqual(second["encoded_bytes"], 4)
        self.assertEqual(result["preserved_original_encoded_bytes"], 4)
        self.assertEqual(result["stream_hex"], "7f6341c3a963424344ff")
        stream = bytes.fromhex(result["stream_hex"])
        self.assertEqual(cbor.loads(stream), "AéBCD")
        self.assertTrue(result["verification"]["roundtrip_ok"])
        self.assertEqual(
            [used["ticket_id"] for used in result["used_tickets"]],
            ["ticket-yi-bcd"],
        )

    def test_jia_block_verified_but_excluded_by_chunk_limit(self):
        result = plan("ae-bcd")
        audits = {audit["ticket_id"]: audit for audit in result["ticket_audits"]}
        jia = audits["ticket-jia-eb"]
        yi = audits["ticket-yi-bcd"]
        self.assertEqual(jia["status"], "usable")
        self.assertEqual(jia["interval"], [1, 4])
        self.assertEqual(jia["content_text"], "éB")
        self.assertEqual(jia["min_chunks_if_adopted"], 3)
        self.assertFalse(jia["adoptable_within_count_limit"])
        self.assertEqual(yi["min_chunks_if_adopted"], 2)
        self.assertTrue(yi["adoptable_within_count_limit"])

    def test_ascii24_header_is_two_bytes_and_block_over_cap(self):
        result = plan("ascii24-cap25")
        self.assertEqual(result["status"], "planned")
        audit = result["ticket_audits"][0]
        self.assertEqual(audit["status"], "rejected_cap")
        self.assertEqual(audit["encoded_bytes"], 26)
        self.assertIn("26", audit["reason"])
        self.assertEqual(result["preserved_original_encoded_bytes"], 0)
        self.assertEqual(result["chunk_count"], 2)
        self.assertEqual(result["cuts_byte_offsets"], [1])
        for chunk in result["chunks"]:
            self.assertLessEqual(chunk["encoded_bytes"], 25)
        self.assertEqual(
            cbor.loads(bytes.fromhex(result["stream_hex"])),
            "abcdefghijklmnopqrstuvwx",
        )

    def test_duplicate_word_position_is_bound_to_later_ticket(self):
        result = plan("dup-same-word")
        self.assertEqual(result["status"], "planned")
        self.assertEqual(
            [chunk["interval"] for chunk in result["chunks"]],
            [[0, 12], [12, 18]],
        )
        front, back = result["chunks"]
        self.assertEqual(front["text"], "前同签后")
        self.assertEqual(front["encoding"], "reencoded")
        self.assertEqual(front["encoded_hex"], cbor.dumps("前同签后").hex())
        self.assertIsNone(front["ticket_id"])
        self.assertEqual(back["text"], "同签")
        self.assertEqual(back["encoding"], "original_block")
        self.assertEqual(back["ticket_id"], "ticket-later-tongqian")
        self.assertEqual(back["encoded_hex"], "66e5908ce7adbe")
        # The front occurrence bytes are identical to the ticketed wording,
        # but content equality must not transfer the later position's signature.
        self.assertEqual(cbor.dumps("同签").hex(), back["encoded_hex"])
        self.assertTrue(result["verification"]["roundtrip_ok"])

    def test_emoji_character_diagnostic_names_actual_char(self):
        result = plan("emoji-undersized-cap")
        self.assertEqual(result["status"], "infeasible")
        diagnosis = result["diagnosis"]
        self.assertEqual(diagnosis["reason"], "character_exceeds_chunk_cap")
        blockers = diagnosis["blocking_characters"]
        self.assertEqual(len(blockers), 1)
        blocker = blockers[0]
        self.assertEqual(blocker["char"], "😀")
        self.assertEqual(blocker["codepoint"], "U+1F600")
        self.assertEqual(blocker["utf8_hex"], "f09f9880")
        self.assertEqual(blocker["shortest_chunk_bytes"], 5)
        self.assertEqual(blocker["cap_bytes"], 4)

    def test_chunk_count_diagnostic(self):
        result = plan("count-limit-abcde")
        self.assertEqual(result["status"], "infeasible")
        diagnosis = result["diagnosis"]
        self.assertEqual(diagnosis["reason"], "chunk_count_limit")
        self.assertEqual(diagnosis["minimum_chunks_required"], 3)
        self.assertEqual(diagnosis["max_chunks"], 2)
        self.assertEqual(
            diagnosis["greedy_packing_intervals"],
            [[0, 2], [2, 4], [4, 5]],
        )


class TicketEvidenceTests(unittest.TestCase):
    def _note(self, tickets, text="AéBCD", cap=4, max_chunks=2):
        return {
            "id": "evidence",
            "text": text,
            "chunk_max_bytes": cap,
            "max_chunks": max_chunks,
            "tickets": tickets,
        }

    def test_content_mismatch_at_interval_rejected(self):
        note = self._note(
            [{"id": "bad-pos", "archive": "甲档", "interval": [0, 3],
              "block_hex": "63424344"}]
        )
        result = cp.plan_note(note)
        audit = result["ticket_audits"][0]
        self.assertEqual(audit["status"], "rejected_evidence")
        self.assertIn("不一致", audit["reason"])

    def test_interval_out_of_range_rejected(self):
        note = self._note(
            [{"id": "bad-range", "archive": "甲档", "interval": [3, 9],
              "block_hex": "63424344"}]
        )
        result = cp.plan_note(note)
        self.assertEqual(result["ticket_audits"][0]["status"], "rejected_evidence")

    def test_bad_hex_and_non_text_header_rejected(self):
        for block_hex, fragment in [("zzzz", "十六进制"), ("010203", "非 text 头")]:
            note = self._note(
                [{"id": "bad-block", "archive": "甲档", "interval": [0, 1],
                  "block_hex": block_hex}]
            )
            audit = cp.plan_note(note)["ticket_audits"][0]
            self.assertEqual(audit["status"], "rejected_evidence", fragment)

    def test_indefinite_block_header_rejected(self):
        # 0x7F starts an indefinite text item, not a reusable definite chunk.
        note = self._note(
            [{"id": "indef", "archive": "甲档", "interval": [0, 1],
              "block_hex": "7f61ff"}]
        )
        audit = cp.plan_note(note)["ticket_audits"][0]
        self.assertEqual(audit["status"], "rejected_evidence")
        self.assertIn("不定长", audit["reason"])


class OptimizerOracleTests(unittest.TestCase):
    def test_dp_matches_exhaustive_enumeration(self):
        import random

        rng = random.Random(59352)
        alphabet = ["A", "B", "C", "é", "汉", "签", "😀", "x", "y"]
        for trial in range(120):
            char_count = rng.randint(1, 6)
            text = "".join(rng.choice(alphabet) for _ in range(char_count))
            body = text.encode("utf-8")
            boundaries = cp.utf8_boundaries(body)
            cap = rng.randint(2, 9)
            max_chunks = rng.randint(1, 4)
            tickets = []
            for ticket_index in range(rng.randint(0, 3)):
                if rng.random() < 0.7:
                    start_bi = rng.randrange(0, len(boundaries) - 1)
                    end_bi = rng.randrange(start_bi + 1, len(boundaries))
                    start, end = boundaries[start_bi], boundaries[end_bi]
                    fragment = body[start:end].decode("utf-8")
                    block_hex = cbor.dumps(fragment).hex()
                    if rng.random() < 0.25:
                        block_hex = cbor.dumps("完全不同的内容").hex()
                    tickets.append(
                        {"id": "t{0}".format(ticket_index),
                         "archive": rng.choice(["甲档", "乙档"]),
                         "interval": [start, end], "block_hex": block_hex}
                    )
                else:
                    tickets.append(
                        {"id": "bogus{0}".format(ticket_index),
                         "archive": "甲档", "interval": [0, 1],
                         "block_hex": "deadbeef"}
                    )
            note = {
                "id": "random-{0}".format(trial),
                "text": text,
                "chunk_max_bytes": cap,
                "max_chunks": max_chunks,
                "tickets": tickets,
            }
            result = cp.plan_note(note)
            oracle = brute_force_best(note)
            if oracle["key"] is None:
                self.assertEqual(
                    result["status"], "infeasible",
                    "trial {0}: expected infeasible for {1!r} cap={2} M={3}".format(
                        trial, text, cap, max_chunks
                    ),
                )
            else:
                self.assertEqual(
                    result["status"], "planned",
                    "trial {0}: {1}".format(trial, result.get("diagnosis")),
                )
                planned_key = (
                    -result["preserved_original_encoded_bytes"],
                    result["chunk_count"],
                    tuple(result["cuts_byte_offsets"]),
                )
                self.assertEqual(
                    planned_key, oracle["key"],
                    "trial {0} text={1!r} cap={2} M={3} tickets={4}".format(
                        trial, text, cap, max_chunks,
                        [(t["interval"], t["block_hex"][:12]) for t in tickets],
                    ),
                )
                self.assertTrue(result["verification"]["roundtrip_ok"])
                stream = bytes.fromhex(result["stream_hex"])
                self.assertEqual(cbor.loads(stream), text)


class BatchCliTests(unittest.TestCase):
    def test_plan_batch_verifies_every_stream(self):
        report = cp.plan_batch(BATCH)
        self.assertEqual(report["note_count"], 5)
        self.assertEqual(report["planned_count"], 3)
        self.assertEqual(report["infeasible_count"], 2)
        self.assertTrue(report["all_streams_verified"])

    def test_cli_writes_artifacts(self):
        with tempfile.TemporaryDirectory() as tmp:
            batch_copy = Path(tmp) / "batch.json"
            batch_copy.write_text(
                json.dumps(BATCH, ensure_ascii=False), encoding="utf-8"
            )
            out_dir = Path(tmp) / "out"
            exit_code = cp.main([str(batch_copy), "--out", str(out_dir)])
            self.assertEqual(exit_code, 0)
            self.assertTrue((out_dir / "plan_result.json").exists())
            self.assertTrue((out_dir / "PLAN_REPORT.md").exists())
            cbor_file = out_dir / "cbor" / "ae-bcd.cbor"
            self.assertTrue(cbor_file.exists())
            self.assertEqual(
                cbor_file.read_bytes(),
                bytes.fromhex("7f6341c3a963424344ff"),
            )
            report_json = json.loads(
                (out_dir / "plan_result.json").read_text(encoding="utf-8")
            )
            self.assertTrue(report_json["all_streams_verified"])


if __name__ == "__main__":
    unittest.main()

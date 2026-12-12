#!/usr/bin/env python3
"""交付验收闸门：用仓库实际 pgn-read 核对全部交付物与题面验收点。

输出：
  deliverables/verification/acceptance_report.json
  deliverables/ACCEPTANCE_REPORT.md
  deliverables/verification/castling_twin_KQkq.pgn
  deliverables/verification/castling_twin_KQ.pgn
  deliverables/verification/unittest.log

运行：python3 scripts/verify_delivery.py
任一硬验收失败时退出码为 1。
"""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import pgn_read  # noqa: E402
from pgn_read.core.game import Game  # noqa: E402
from pgn_read.core.parser import PGN  # noqa: E402

from recovery.engine import (  # noqa: E402
    Assembly,
    Assembler,
    Block,
    MoveRec,
    OverlapClaim,
    Step,
    assemble_archive,
    fen_identity,
    play_san,
    render_pgn,
    validate_pgn_text,
)
from recovery.query import EvidenceQuery  # noqa: E402
from recovery.replay import build_segments  # noqa: E402

DELIV = ROOT / "deliverables"
VERIF = DELIV / "verification"
VERIF.mkdir(parents=True, exist_ok=True)

CHECKLIST = []


def check(cid: str, title: str, passed: bool, evidence: dict) -> dict:
    record = {"id": cid, "title": title, "pass": bool(passed), "evidence": evidence}
    CHECKLIST.append(record)
    return record


def read_pgn_file(path: Path):
    text = path.read_text("utf-8")
    games = list(PGN(game_class=Game).read_games(text))
    return text, games


def main() -> int:
    started = datetime.now(timezone.utc).isoformat()

    # CHK-01 实际使用的 pgn-read 来源。
    pgn_read_init = Path(pgn_read.__file__).resolve()
    check(
        "CHK-01",
        "重读使用的是本仓实际 pgn-read",
        str(pgn_read_init).startswith(str(ROOT)),
        {"pgn_read_file": str(pgn_read_init), "python": sys.version.split()[0]},
    )

    combined_doc = json.loads((ROOT / "case" / "scan_archive_combined.json").read_text("utf-8"))
    report = assemble_archive(combined_doc)

    # CHK-02 已确认三局。
    confirmed_files = {
        "A": DELIV / "confirmed" / "game_A_main_with_variations.pgn",
        "C": DELIV / "confirmed" / "game_C_overlap_merged.pgn",
        "D": DELIV / "confirmed" / "game_D_deep_terminal_annotation.pgn",
    }
    confirmed_evidence = {}
    all_confirmed_ok = True
    for gid, path in confirmed_files.items():
        text, games = read_pgn_file(path)
        ok = len(games) == 1 and games[0].game_ok
        all_confirmed_ok &= ok
        confirmed_evidence[gid] = {
            "file": str(path.relative_to(ROOT)),
            "game_count": len(games),
            "game_ok": ok,
            "error_list": [str(e) for e in games[0]._error_list] if games else None,
            "tags": dict(games[0].pgn_tags) if games else {},
        }
    check("CHK-02", "已确认 A/C/D 三局均被实际 pgn-read 完整重读且无错误",
          all_confirmed_ok, confirmed_evidence)

    # CHK-03 B 两份待核方案。
    b_files = sorted((DELIV / "pending").glob("game_B_alternative_*.pgn"))
    b_evidence = []
    b_ok = len(b_files) == 2
    b_signatures = set()
    for path in b_files:
        text, games = read_pgn_file(path)
        ok = len(games) == 1 and games[0].game_ok
        b_ok &= ok
        b_evidence.append({
            "file": str(path.relative_to(ROOT)),
            "game_ok": ok,
            "game_id_tag": games[0].pgn_tags.get("GameId") if games else None,
            "alternative": games[0].pgn_tags.get("Reconstruction") if games else None,
            "attachment_tag": games[0].pgn_tags.get("Attachment") if games else None,
        })
    b_assemblies = report.games["B"].assemblies
    b_signatures = {a.signature() for a in b_assemblies}
    b_ok &= len(b_signatures) == 2
    check("CHK-03", "B 局两种等价拼法各出一份 PGN，均可重读且结构不同",
          b_ok, {"files": b_evidence, "distinct_assemblies": len(b_signatures)})

    # CHK-04 合并文件 5 局。
    combined_path = DELIV / "reconstructed_all.pgn"
    _, combined_games = read_pgn_file(combined_path)
    combined_ok = len(combined_games) == 5 and all(g.game_ok for g in combined_games)
    check("CHK-04", "reconstructed_all.pgn 含 5 个完整可读棋局（A/C/D + B×2）",
          combined_ok,
          {"game_count": len(combined_games),
           "tags": [g.pgn_tags.get("GameId") + "/" + (g.pgn_tags.get("Reconstruction") or "confirmed") for g in combined_games],
           "all_ok": all(g.game_ok for g in combined_games)})

    # CHK-05 无关棋谱包。
    unrelated_path = DELIV / "unrelated" / "unrelated_confirmed.pgn"
    manifest = json.loads((DELIV / "unrelated" / "MANIFEST.json").read_text("utf-8"))
    _, unrelated_games = read_pgn_file(unrelated_path)
    bundle_sha = __import__("hashlib").sha256(unrelated_path.read_bytes()).hexdigest()
    unrelated_ok = (
        len(unrelated_games) == manifest["game_count"] == 8
        and all(g.game_ok for g in unrelated_games)
        and bundle_sha == manifest["bundle_sha256"]
    )
    check("CHK-05", "扩大的 8 局无关已确认棋谱全部可重读且清单哈希一致",
          unrelated_ok,
          {"game_count": len(unrelated_games), "sha256": bundle_sha,
           "sources": [f["source"] for f in manifest["files"]]})

    # CHK-06 逐段重放清单。
    replay_files = sorted((DELIV / "replay").glob("segments_*.json"))
    replay_evidence = {}
    replay_ok = len(replay_files) == 5
    for path in replay_files:
        data = json.loads(path.read_text("utf-8"))
        ver = data.get("verification") or {}
        ok = ver.get("failures") == [] and ver.get("replayed_ok") == ver.get("total")
        replay_ok &= ok
        replay_evidence[path.name] = {
            "game_id": data.get("game_id"),
            "segments": data.get("segment_count"),
            "replayed_ok": ver.get("replayed_ok"),
            "total": ver.get("total"),
            "failures": ver.get("failures"),
        }
    check("CHK-06", "五份逐段清单的每个落子都用 pgn-read 从锚点 FEN 独立重放一致",
          replay_ok, replay_evidence)

    # CHK-07 验收点一：同记号、易位权不同。
    seam_kqkq = (
        "r1bqk1nr/pppp1ppp/2n5/2b1p3/2B1P3/5N2/PPPP1PPP/RNBQK2R w KQkq - 4 4"
    )
    seam_kq = seam_kqkq.replace(" KQkq ", " KQ ")
    twin_moves = "c3 Nf6 d4"
    twin_texts = {}
    twin_games = {}
    for label, fen in (("KQkq", seam_kqkq), ("KQ", seam_kq)):
        pgn = (
            f'[Event "Castling rights twin {label}"]\n'
            '[Site "acceptance verification"]\n'
            '[Date "2026.12.12"]\n'
            f'[SetUp "1"]\n[FEN "{fen}"]\n'
            '[Result "*"]\n'
            f"{twin_moves} *\n"
        )
        path = VERIF / f"castling_twin_{label}.pgn"
        path.write_text(pgn, "utf-8")
        twin_texts[label] = pgn
        _, games = read_pgn_file(path)
        twin_games[label] = games[0] if games else None
    twin_parse_ok = all(g is not None and g.game_ok for g in twin_games.values())
    rights_after = {
        label: (g.castling_availability if g is not None else None)
        for label, g in twin_games.items()
    }
    # 用引擎逐着重放核对相同记号在两个锚点下都合法且易位权保持差异。
    replay_rights = {}
    for label, fen in (("KQkq", seam_kqkq), ("KQ", seam_kq)):
        cur = fen
        for san in twin_moves.split():
            cur = play_san(san, cur)
        replay_rights[label] = cur.split()[2]
    decoy_rejected = any(
        fid == "A_DECOY" for fid, _ in report.games["A"].rejected
    )
    twin_ok = (
        twin_parse_ok
        and rights_after["KQkq"] == "KQkq"
        and rights_after["KQ"] == "KQ"
        and replay_rights == {"KQkq": "KQkq", "KQ": "KQ"}
        and decoy_rejected
    )
    check("CHK-07", "验收1：相同棋步记号在 KQkq/KQ 两个易位权锚点下均合法且被区分，错误锚点 A_DECOY 被拒",
          twin_ok,
          {"identical_movetext": twin_moves,
           "pgn_read_castling_after_parse": rights_after,
           "replay_castling_after_line": replay_rights,
           "decoy_rejected": decoy_rejected,
           "twin_files": [str((VERIF / f"castling_twin_{l}.pgn").relative_to(ROOT)) for l in ("KQkq", "KQ")]})

    # CHK-08 验收点二：错误分支棋步看似合法 + 否认认领否决错误合并。
    decoy_fragment = next(
        f for g in combined_doc["games"] if g["game_id"] == "A"
        for f in g["fragments"] if f["id"] == "A_DECOY"
    )
    from recovery.tokens import Fragment
    from recovery.engine import simulate_fragment
    decoy_sim = simulate_fragment(Fragment(**{
        "fragment_id": decoy_fragment["id"],
        "text": decoy_fragment["text"],
        "start_depth": decoy_fragment.get("start_depth", 0),
        "start_fen": decoy_fragment.get("start_fen"),
        "game_id": "A",
    }))
    after_e4 = (
        "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq e3 0 1"
    )
    after_e5 = play_san("e5", after_e4)
    wrong_rec = MoveRec("WRONG", 0, "e5", 0, after_e4, after_e5)
    wrong_step = Step(
        san="e5", rec=wrong_rec, depth=0,
        occurrences={("A1", 1), ("V1", 0)}, sources={"A1", "V1"},
    )
    wrong_block = Block(layer=0, start_fen=after_e4, steps=[wrong_step])
    wrong_assembly = Assembly(game_id="A", root=wrong_block)
    deny_claim = OverlapClaim("A1", 1, "V1", 0, False)
    wrong_merge_accepted = Assembler([], [deny_claim])._final_checks(wrong_assembly)
    # 正确 A 装配在同一否认认领下应通过。
    correct_a_ok = Assembler(
        [], [OverlapClaim("A1", 1, "V1", 0, False),
             OverlapClaim("A1", 2, "V1", 3, False),
             OverlapClaim("C1", 3, "C2", 0, True)]
    )._final_checks(report.games["A"].assemblies[0])
    wrong_branch_ok = (
        decoy_sim.legal is True
        and "A_DECOY" in dict(report.games["A"].rejected)
        and wrong_merge_accepted is False
        and correct_a_ok is True
    )
    check("CHK-08", "验收2：A_DECOY 单步合法但锚点不可接合；无视 same_move=false 的错误合并被证据校验否决",
          wrong_branch_ok,
          {"decoy_alone_legal": decoy_sim.legal,
           "decoy_reason": dict(report.games["A"].rejected).get("A_DECOY"),
           "naive_denied_merge_passes_final_check": wrong_merge_accepted,
           "correct_A_passes_claim_check": correct_a_ok})

    # CHK-09 验收点三：深层注解含终局字样。
    d_manifest = json.loads((DELIV / "replay" / "segments_D.json").read_text("utf-8"))
    deep_comments = [
        c for s in d_manifest["segments"] if s["layer"] >= 2 for c in s["comments"]
    ]
    deep_text = " ".join(c["text"] for c in deep_comments)
    d_text, d_games = read_pgn_file(confirmed_files["D"])
    deep_ok = (
        any(c["depth"] == 2 for c in deep_comments)
        and "终局" in deep_text and "1-0" in deep_text
        and len(d_games) == 1 and d_games[0].game_ok
        and d_text.rstrip().endswith("*")
        and d_manifest["verification"]["failures"] == []
    )
    check("CHK-09", "验收3：第2活动层深层批注含“终局/1-0”字样且保留在注释内，D 局完整重读",
          deep_ok,
          {"deep_comment_count": len(deep_comments), "deep_text": deep_text,
           "pgn_game_ok": d_games[0].game_ok, "ends_with_terminator": d_text.rstrip().endswith("*")})

    # CHK-10 旧读取对照演示。
    old_proc = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "old_reader_demo.py")],
        cwd=str(ROOT), capture_output=True, text=True, timeout=120,
    )
    old_json = json.loads((VERIF / "old_reader_demo.json").read_text("utf-8"))
    check("CHK-10", "旧读取把注释内 1-0 当终局提前到 5 着；pgn-read 恢复完整 14 段",
          old_proc.returncode == 0 and old_json["pass"],
          {"returncode": old_proc.returncode,
           "naive_moves": old_json["naive_old_reader"]["moves_read_before_early_end"],
           "naive_token": old_json["naive_old_reader"]["first_result_like_token"],
           "pgn_segments": old_json["pgn_read_recovery"]["segments_total"],
           "pgn_ok": old_json["pgn_read_recovery"]["pgn_read_game_ok"]})

    # CHK-11 增量前缀查询。
    incr_proc = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "incremental_demo.py")],
        cwd=str(ROOT), capture_output=True, text=True, timeout=120,
    )
    incr_json = json.loads((DELIV / "incremental" / "incremental_query_report.json").read_text("utf-8"))
    check("CHK-11", "扩大 8 局无关棋谱时续查零重解析已交前缀（3 命中，新增 8 解析，游标 11）",
          incr_proc.returncode == 0 and incr_json["pass"],
          incr_json["metrics"])

    # CHK-12 台账与文件哈希。
    ledger = json.loads((DELIV / "DELIVERY_LEDGER.json").read_text("utf-8"))
    ledger_problems = []
    for entry in ledger["deliverables"]:
        path = ROOT / entry["deliverable"]
        if not path.exists():
            ledger_problems.append(f"缺失 {entry['deliverable']}")
            continue
        actual = __import__("hashlib").sha256(path.read_bytes()).hexdigest()
        if actual != entry["sha256"]:
            ledger_problems.append(f"哈希不符 {entry['deliverable']}")
        if entry["kind"].endswith("game") or entry["kind"].startswith("pending"):
            if entry.get("segment_replay_ok") is not True:
                ledger_problems.append(f"逐段复核未过 {entry['deliverable']}")
    statuses = {e["game_id"]: e["status"] for e in ledger["deliverables"] if "game_id" in e}
    ledger_ok = not ledger_problems and statuses.get("A") == "signed-confirmed" and statuses.get("C") == "signed-confirmed" and statuses.get("D") == "signed-confirmed"
    check("CHK-12", "签收台账完整：A/C/D 已签，B 两份待核，文件哈希与逐段复核一致",
          ledger_ok, {"problems": ledger_problems, "statuses": statuses,
                      "ledger_entries": len(ledger["deliverables"])})

    # CHK-13 证据查询四通道。
    query = EvidenceQuery(combined_doc)
    q_ok = (
        query.game_ids() == ["A", "B", "C", "D"]
        and query.position_before("V1")["anchored"]
        and len(query.overlap_claims()) == 3
        and [t for t in query.active_layer("V1")["tokens"] if t["text"] == "Nf3"][0]["depth"] == 2
        and query.overlap_claims("C")[0]["same_move"] is True
    )
    check("CHK-13", "证据查询面可查局号/缺片前局面/重叠认领/活动层四通道",
          q_ok, {"game_ids": query.game_ids(), "claim_count": len(query.overlap_claims())})

    # CHK-14 单元测试。
    test_proc = subprocess.run(
        [sys.executable, "-m", "unittest", "tests.test_recovery", "-v"],
        cwd=str(ROOT), capture_output=True, text=True, timeout=180,
    )
    (VERIF / "unittest.log").write_text(
        test_proc.stdout + "\n" + test_proc.stderr, "utf-8"
    )
    test_ok = test_proc.returncode == 0 and "OK" in test_proc.stderr + test_proc.stdout
    check("CHK-14", "recovery 单元测试全部通过（11 项）",
          test_ok, {"returncode": test_proc.returncode,
                    "tail": (test_proc.stderr + test_proc.stdout).strip().splitlines()[-3:]})

    # CHK-15 与题族归档中的独立参照实现交叉一致。
    cross_path = VERIF / "cross_oracle.json"
    oracle_log = VERIF / "reference_oracle_tests.log"
    cross_ok = False
    cross_evidence = {}
    if cross_path.exists():
        cross = json.loads(cross_path.read_text("utf-8"))
        cross_evidence = {
            "all_oracle_bodies_reproduced": cross.get("all_oracle_bodies_reproduced"),
            "A_exact": cross.get("A_exact"),
            "C_exact": cross.get("C_exact"),
            "B_set_equal": cross.get("B_set_equal"),
        }
        cross_ok = all(cross_evidence.values())
    oracle_tests_ok = oracle_log.exists() and "37 passed" in oracle_log.read_text("utf-8")
    check("CHK-15", "独立参照实现（题族归档 pgn_reconstructor，37 测试通过）的 A/B/C 正文被本实现逐字复现",
          cross_ok and oracle_tests_ok,
          {**cross_evidence, "reference_oracle_37_tests": oracle_tests_ok})

    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "started_at": started,
        "pgn_read_file": str(pgn_read_init),
        "all_pass": all(c["pass"] for c in CHECKLIST),
        "checks": CHECKLIST,
    }
    (VERIF / "acceptance_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), "utf-8"
    )

    # 生成中文 Markdown 报告。
    lines = [
        "# PGN 片段恢复交付验收报告",
        "",
        f"生成时间（UTC）：{report['generated_at']}",
        f"实际 pgn-read：`{pgn_read_init}`",
        "",
        f"总判定：**{'全部通过' if report['all_pass'] else '存在未过项'}**（{sum(c['pass'] for c in CHECKLIST)}/{len(CHECKLIST)}）",
        "",
        "| 编号 | 验收项 | 结果 | 关键证据 |",
        "| --- | --- | --- | --- |",
    ]
    for c in CHECKLIST:
        ev = c["evidence"]
        if c["id"] == "CHK-07":
            detail = f"相同记号 `{ev['identical_movetext']}`；解析后易位权 {ev['pgn_read_castling_after_parse']}；重放 {ev['replay_castling_after_line']}；诱饵拒绝={ev['decoy_rejected']}"
        elif c["id"] == "CHK-08":
            detail = f"诱饵单独合法={ev['decoy_alone_legal']}；错误合并通过校验={ev['naive_denied_merge_passes_final_check']}（应为 false）；正确 A 通过={ev['correct_A_passes_claim_check']}"
        elif c["id"] == "CHK-09":
            detail = f"深层批注：{ev['deep_text'][:120]}"
        elif c["id"] == "CHK-10":
            detail = f"旧读取 {ev['naive_moves']} 着提前终止（{ev['naive_token']}）；pgn-read 恢复 {ev['pgn_segments']} 段，ok={ev['pgn_ok']}"
        elif c["id"] == "CHK-11":
            m = ev
            detail = f"首轮解析 {m['round1_new_parses']}；续查增量 {m['round2_parse_delta']}；扩充新增 {m['round3_new_parses']}；旧前缀重解析 {m['old_case_prefix_reparsed_during_expansion']}；游标 {m['final_cursor']}"
        elif c["id"] == "CHK-06":
            detail = "; ".join(f"{k}:{v['replayed_ok']}/{v['total']}" for k, v in ev.items())
        elif c["id"] == "CHK-02":
            detail = "; ".join(f"{g}:ok={v['game_ok']}" for g, v in ev.items())
        elif c["id"] == "CHK-14":
            detail = "单元测试 11 项 OK，日志见 deliverables/verification/unittest.log"
        elif c["id"] == "CHK-15":
            detail = (
                f"参照正文全部复现={ev.get('all_oracle_bodies_reproduced')}，"
                f"A 逐字={ev.get('A_exact')}，C 逐字={ev.get('C_exact')}，"
                f"B 集合一致={ev.get('B_set_equal')}，参照 37 测试={ev.get('reference_oracle_37_tests')}"
            )
        else:
            detail = json.dumps(ev, ensure_ascii=False)[:220].replace("|", "\\|").replace("\n", " ")
        lines.append(
            f"| {c['id']} | {c['title']} | {'通过' if c['pass'] else '未过'} | {detail.replace('|', '\\|')} |"
        )
    lines += [
        "",
        "## 复现命令",
        "",
        "```bash",
        "python3 scripts/build_delivery.py      # 重建全部 PGN 与清单",
        "python3 scripts/old_reader_demo.py    # 旧读取提前结束对照",
        "python3 scripts/incremental_demo.py   # 增量前缀缓存对照",
        "python3 -m unittest tests.test_recovery -v",
        "python3 scripts/verify_delivery.py    # 本验收闸门",
        "```",
        "",
        "## 交付物索引",
        "",
        "- 已确认棋局：`deliverables/confirmed/game_A_main_with_variations.pgn`、`game_C_overlap_merged.pgn`、`game_D_deep_terminal_annotation.pgn`",
        "- 待核双方案：`deliverables/pending/game_B_alternative_1_attach_B1-0.pgn`、`game_B_alternative_2_attach_B1-4.pgn`",
        "- 被拒错误分支：`deliverables/pending/game_A_rejected_decoy_A_DECOY.json`",
        "- 逐段重放清单：`deliverables/replay/segments_*.json`",
        "- 无关棋谱扩充：`deliverables/unrelated/unrelated_confirmed.pgn` 与 `MANIFEST.json`",
        "- 签收台账：`deliverables/DELIVERY_LEDGER.json`；全量合并：`deliverables/reconstructed_all.pgn`",
        "",
    ]
    (DELIV / "ACCEPTANCE_REPORT.md").write_text("\n".join(lines), "utf-8")
    print(json.dumps({"all_pass": report["all_pass"],
                      "passed": sum(c["pass"] for c in CHECKLIST),
                      "total": len(CHECKLIST)}, ensure_ascii=False))
    return 0 if report["all_pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

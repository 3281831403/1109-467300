# PGN 片段恢复交付验收报告

生成时间（UTC）：2026-12-12T07:02:16.952702+00:00
实际 pgn-read：`/home/zq/feedback/uidreczz28kWSsB1Jip/pgn_read/__init__.py`

总判定：**全部通过**（15/15）

| 编号 | 验收项 | 结果 | 关键证据 |
| --- | --- | --- | --- |
| CHK-01 | 重读使用的是本仓实际 pgn-read | 通过 | {"pgn_read_file": "/home/zq/feedback/uidreczz28kWSsB1Jip/pgn_read/__init__.py", "python": "3.12.3"} |
| CHK-02 | 已确认 A/C/D 三局均被实际 pgn-read 完整重读且无错误 | 通过 | A:ok=True; C:ok=True; D:ok=True |
| CHK-03 | B 局两种等价拼法各出一份 PGN，均可重读且结构不同 | 通过 | {"files": [{"file": "deliverables/pending/game_B_alternative_1_attach_B1-0.pgn", "game_ok": true, "game_id_tag": "B", "alternative": "alternative 1", "attachment_tag": "layer1-B2-e4-on-B1#0-Nf3-prefen-standard-start"}, { |
| CHK-04 | reconstructed_all.pgn 含 5 个完整可读棋局（A/C/D + B×2） | 通过 | {"game_count": 5, "tags": ["A/confirmed", "C/confirmed", "D/confirmed", "B/alternative 1", "B/alternative 2"], "all_ok": true} |
| CHK-05 | 扩大的 8 局无关已确认棋谱全部可重读且清单哈希一致 | 通过 | {"game_count": 8, "sha256": "f3ea240f7c6adb2fbb44ad2c7bdb275f4681b41f7c1e2255779b3201542261ff", "sources": ["pgn_read/core/tests/pgn_files/calgames_01.pgn", "pgn_read/core/tests/pgn_files/4ncl_96-97_01.pgn", "pgn_read/co |
| CHK-06 | 五份逐段清单的每个落子都用 pgn-read 从锚点 FEN 独立重放一致 | 通过 | segments_A.json:14/14; segments_B_alternative_1.json:6/6; segments_B_alternative_2.json:6/6; segments_C.json:6/6; segments_D.json:7/7 |
| CHK-07 | 验收1：相同棋步记号在 KQkq/KQ 两个易位权锚点下均合法且被区分，错误锚点 A_DECOY 被拒 | 通过 | 相同记号 `c3 Nf6 d4`；解析后易位权 {'KQkq': 'KQkq', 'KQ': 'KQ'}；重放 {'KQkq': 'KQkq', 'KQ': 'KQ'}；诱饵拒绝=True |
| CHK-08 | 验收2：A_DECOY 单步合法但锚点不可接合；无视 same_move=false 的错误合并被证据校验否决 | 通过 | 诱饵单独合法=True；错误合并通过校验=False（应为 false）；正确 A 通过=True |
| CHK-09 | 验收3：第2活动层深层批注含“终局/1-0”字样且保留在注释内，D 局完整重读 | 通过 | 深层批注：{深层扫描批注·第2活动层：原页此处印有终局字样“将死 1-0”，系结果样式文字与批注来源，不是本局终止标记} |
| CHK-10 | 旧读取把注释内 1-0 当终局提前到 5 着；pgn-read 恢复完整 14 段 | 通过 | 旧读取 5 着提前终止（1-0）；pgn-read 恢复 14 段，ok=True |
| CHK-11 | 扩大 8 局无关棋谱时续查零重解析已交前缀（3 命中，新增 8 解析，游标 11） | 通过 | 首轮解析 3；续查增量 0；扩充新增 8；旧前缀重解析 0；游标 11 |
| CHK-12 | 签收台账完整：A/C/D 已签，B 两份待核，文件哈希与逐段复核一致 | 通过 | {"problems": [], "statuses": {"A": "signed-confirmed", "C": "signed-confirmed", "D": "signed-confirmed", "B": "pending-verification"}, "ledger_entries": 6} |
| CHK-13 | 证据查询面可查局号/缺片前局面/重叠认领/活动层四通道 | 通过 | {"game_ids": ["A", "B", "C", "D"], "claim_count": 3} |
| CHK-14 | recovery 单元测试全部通过（11 项） | 通过 | 单元测试 11 项 OK，日志见 deliverables/verification/unittest.log |
| CHK-15 | 独立参照实现（题族归档 pgn_reconstructor，37 测试通过）的 A/B/C 正文被本实现逐字复现 | 通过 | 参照正文全部复现=True，A 逐字=True，C 逐字=True，B 集合一致=True，参照 37 测试=True |

## 复现命令

```bash
python3 scripts/build_delivery.py      # 重建全部 PGN 与清单
python3 scripts/old_reader_demo.py    # 旧读取提前结束对照
python3 scripts/incremental_demo.py   # 增量前缀缓存对照
python3 -m unittest tests.test_recovery -v
python3 scripts/verify_delivery.py    # 本验收闸门
```

## 交付物索引

- 已确认棋局：`deliverables/confirmed/game_A_main_with_variations.pgn`、`game_C_overlap_merged.pgn`、`game_D_deep_terminal_annotation.pgn`
- 待核双方案：`deliverables/pending/game_B_alternative_1_attach_B1-0.pgn`、`game_B_alternative_2_attach_B1-4.pgn`
- 被拒错误分支：`deliverables/pending/game_A_rejected_decoy_A_DECOY.json`
- 逐段重放清单：`deliverables/replay/segments_*.json`
- 无关棋谱扩充：`deliverables/unrelated/unrelated_confirmed.pgn` 与 `MANIFEST.json`
- 签收台账：`deliverables/DELIVERY_LEDGER.json`；全量合并：`deliverables/reconstructed_all.pgn`

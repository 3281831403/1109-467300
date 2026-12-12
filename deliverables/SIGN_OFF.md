# 签收单（Sign-off Ledger）

签收规则（题面“改变送达条件无歧义的局可以先签”）：当且仅当一局的
装配在全部原证据下唯一、每个棋步经实际 pgn-read 从可信完整 FEN
重放合法、重叠认领判定成立、渲染 PGN 被 `PGN.read_games` 整局重读
为无错误棋局、逐段重放全部复算一致时，标记 `signed-confirmed`。
证据等价的多方案不签收，转为 `pending-verification` 并同时交付全部
可核验结果。

本单与机器台账 `deliverables/DELIVERY_LEDGER.json`（含每个文件
sha256）一致；总验收见 `deliverables/ACCEPTANCE_REPORT.md`
（15/15 通过，报告 `verification/acceptance_report.json`）。

| 局/方案 | 交付文件 | 状态 | 签署依据 |
| --- | --- | --- | --- |
| A | `deliverables/confirmed/game_A_main_with_variations.pgn` | 已签收 | 唯一装配；A_DECOY 因易位权 FEN 身份不可达被拒；两条 deny 认领保持异层并列；注释内结果文字未终止棋局；14 段重放一致 |
| C | `deliverables/confirmed/game_C_overlap_merged.pgn` | 已签收 | `C1#3` 与 `C2#0` 的 `same_move:true` 认领合并；6 段重放一致 |
| D | `deliverables/confirmed/game_D_deep_terminal_annotation.pgn` | 已签收 | 第 2 活动层批注含终局/1-0 且保留在注释内；7 段重放一致 |
| B 备选 1 | `deliverables/pending/game_B_alternative_1_attach_B1-0.pgn` | 待核 | 与备选 2 同时满足全部证据；挂接点 B1#0（首着 Nf3） |
| B 备选 2 | `deliverables/pending/game_B_alternative_2_attach_B1-4.pgn` | 待核 | 挂接点 B1#4（巡游回到开局后的 Nf3）；两挂点前置 FEN 身份同为标准开局，现有证据不能取舍 |
| A_DECOY | `deliverables/pending/game_A_rejected_decoy_A_DECOY.json` | 驳回 | 单步合法但锚点 `KQ` 与真实 `KQkq` 局面不符且不可达 |
| 无关棋谱包 | `deliverables/unrelated/unrelated_confirmed.pgn`（8 局） | 已签收（扩充前缀） | 8 局 pgn-read 重读全部 `game_ok`；增量查询零重解析旧前缀 |

签收时间：2026-12-12（Asia/Shanghai）。复现签署结论：
`bash scripts/run_pipeline.sh`。

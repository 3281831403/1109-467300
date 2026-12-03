# GSB1109-PERSONAL-59407 库/书签验收表

> 依据**真实完成路径**（成功提交日志 + 既有回执 + driver 替身实发记录）生成；依赖只来自流程声明，不从同一 Python manager 的其他活动猜测。

- 生成时间（UTC）：2026-12-03T20:02:24+00:00
- 核验结论：**全部通过** （24/24 项检查）
- 提交证据 4 条；未提交/撤销尝试 3 条；回执 4 张；driver 替身运行 12 次

## 1. 流程声明的等待关系（依赖的唯一来源）

| 原任务号 | 目标库 | 声明等待的任务 | 固定到的提交尝试 |
| --- | --- | --- | --- |
| `P` | 库甲（`jia`） | 无（源头任务） | — |
| `Q` | 库乙（`yi`） | `P`（取该任务最新已提交） | — |
| `R` | 库甲（`jia`） | 无（源头任务） | — |
| `W` | 库乙（`yi`） | `P`（取该任务最新已提交） | — |

## 2. 真实提交证据台账（只有已提交才入表）

每条成功提交都带**稳定提交尝试号** `attempt_id`、**原任务号** `task_id`、尝试序号 `attempt_no`；重送同一提交保留该号。`observed` 是该事务写会话当时真正收到并采用的跨库书签。

| 稳定提交尝试号 | 原任务号 | 尝试号 | 库 | 产出书签（新已提交） | 当时实际采用的书签 | 回执 | 日志序 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `ATT-P-1` | `P` | 1 | 库甲 | `P1`@库甲 | — | `RCP-P-1` | 1 |
| `ATT-Q-1` | `Q` | 1 | 库乙 | `Q1`@库乙 | `P1`@库甲 | `RCP-Q-1` | 2 |
| `ATT-P-2` | `P` | 2 | 库甲 | `P2`@库甲 | — | `RCP-P-2` | 3 |
| `ATT-Q-2` | `Q` | 2 | 库乙 | `Q2`@库乙 | `P2`@库甲 | `RCP-Q-2` | 4 |

## 3. 开始写但未提交 / 被撤销的尝试（不补回执、不入清单）

| 尝试号 | 原任务号 | 尝试序号 | 库 | 状态 | 说明 |
| --- | --- | --- | --- | --- | --- |
| `ATT-W-1` | `W` | 1 | 库乙 | 未提交已撤销 | 仅开始写 W，未提交后被撤销；无成功提交日志与回执 |
| `ATT-R-1` | `R` | 1 | 库甲 | 驱动已见书签但归档未确认 | 驱动替身已返回 R1 并更新共享 manager，但成功日志/回执尚未确认 |
| `ATT-R-2` | `R` | 2 | 库甲 | 未提交已撤销 | R 的另一次写尝试未提交即撤销 |

- 给 W 补成功回执被拒绝：**是**；拒绝原因：`"no committed evidence for attempt 'ATT-W-1'; a success receipt cannot be issued"`

## 4. 每张小验收的「仅必需书签」读取清单（按库分别核）

### Q1 小验收（已签，冻结在真实看过的 P1）

- 清单标识：`acceptance:ATT-Q-1`；原始书签序列：`P1`, `Q1`

| 库 | 必需书签 | 角色 | 来源任务 | 来源提交尝试 |
| --- | --- | --- | --- | --- |
| 库甲（`jia`） | `P1` | 事务实际观测输入 | `P` | `ATT-P-1` |
| 库乙（`yi`） | `Q1` | 本任务已提交输出 | `Q` | `ATT-Q-1` |

### 抽查 Q1 的最小读取（driver 替身实跑）

- 清单标识：`acceptance:ATT-Q-1`；原始书签序列：`P1`, `Q1`

| 库 | 必需书签 | 角色 | 来源任务 | 来源提交尝试 |
| --- | --- | --- | --- | --- |
| 库甲（`jia`） | `P1` | 事务实际观测输入 | `P` | `ATT-P-1` |
| 库乙（`yi`） | `Q1` | 本任务已提交输出 | `Q` | `ATT-Q-1` |

### Q2 小验收（明确依赖 P2，切换）

- 清单标识：`acceptance:ATT-Q-2`；原始书签序列：`P2`, `Q2`

| 库 | 必需书签 | 角色 | 来源任务 | 来源提交尝试 |
| --- | --- | --- | --- | --- |
| 库甲（`jia`） | `P2` | 事务实际观测输入 | `P` | `ATT-P-2` |
| 库乙（`yi`） | `Q2` | 本任务已提交输出 | `Q` | `ATT-Q-2` |

### 归档重启后凭 Q1 证据补回的 Q1 清单

- 清单标识：`acceptance:ATT-Q-1`；原始书签序列：`P1`, `Q1`

| 库 | 必需书签 | 角色 | 来源任务 | 来源提交尝试 |
| --- | --- | --- | --- | --- |
| 库甲（`jia`） | `P1` | 事务实际观测输入 | `P` | `ATT-P-1` |
| 库乙（`yi`） | `Q1` | 本任务已提交输出 | `Q` | `ATT-Q-1` |

### P2 出现后重算的 Q1 冻结清单（不变）

- 清单标识：`acceptance:ATT-Q-1`；原始书签序列：`P1`, `Q1`

| 库 | 必需书签 | 角色 | 来源任务 | 来源提交尝试 |
| --- | --- | --- | --- | --- |
| 库甲（`jia`） | `P1` | 事务实际观测输入 | `P` | `ATT-P-1` |
| 库乙（`yi`） | `Q1` | 本任务已提交输出 | `Q` | `ATT-Q-1` |

### Q1 写事务的前置计划（仅声明依赖）

- 清单标识：`ATT-Q-1`；原始书签序列：`P1`

| 库 | 必需书签 | 角色 | 来源任务 | 来源提交尝试 |
| --- | --- | --- | --- | --- |
| 库甲（`jia`） | `P1` | 流程声明依赖 | `P` | `ATT-P-1` |

### Q2 写事务的前置计划（固定 ATT-P-2）

- 清单标识：`ATT-Q-2`；原始书签序列：`P2`

| 库 | 必需书签 | 角色 | 来源任务 | 来源提交尝试 |
| --- | --- | --- | --- | --- |
| 库甲（`jia`） | `P2` | 流程声明依赖 | `P` | `ATT-P-2` |

### 互含证明压缩后的清单

- 清单标识：`compaction_mutual_proof`；原始书签序列：`bm-9f3a11`

| 库 | 必需书签 | 角色 | 来源任务 | 来源提交尝试 |
| --- | --- | --- | --- | --- |
| 库甲（`jia`） | `bm-9f3a11` | 流程声明依赖 | `P` | `ATT-P-2` |
- 压缩审计：证明 `PRF-JIA-MUTUAL-001`（库甲）合并 `bm-0d7c2a`, `bm-9f3a11` → 代表 `bm-9f3a11`（依据：database_proof_canonical）

### 无证明对照清单（两条都保留）

- 清单标识：`compaction_no_proof_control`；原始书签序列：`bm-0d7c2a`, `bm-9f3a11`

| 库 | 必需书签 | 角色 | 来源任务 | 来源提交尝试 |
| --- | --- | --- | --- | --- |
| 库甲（`jia`） | `bm-0d7c2a` | 流程声明依赖 | `—` | `—` |
| 库甲（`jia`） | `bm-9f3a11` | 流程声明依赖 | `—` | `—` |

## 5. 本机 driver 替身实际验收到的 bookmarks

替身按真实 `neo4j/_sync/work/workspace.py` 的书签协议调用：`get_bookmarks()` 的返回即发往驱动的书签集合；成功提交后以启动快照调用 `update_bookmarks(previous, new)`；回滚不更新。

| 运行 | 场景 | 模式 | 任务范围 | 目标库 | 替身收到的书签 | 提交返回 | 结果 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `DRV-001` | P 清洗确认提交 P1 | write | `ATT-P-1` | 库甲 | （空） | `P1` | 提交成功 |
| `DRV-002` | Q 依据 P1 做一笔写并提交 Q1 | write | `ATT-Q-1` | 库乙 | `P1` | `Q1` | 提交成功 |
| `DRV-003` | 回放分支 W 仅开始写（同样从 P1 起步） | write | `ATT-W-1` | 库乙 | `P1` | — | 失败回滚（TransactionRolledBack） |
| `DRV-004` | R 写较新一项 R1（归档可能尚未确认） | write | `ATT-R-1` | 库甲 | （空） | `R1` | 提交成功 |
| `DRV-005` | R 的另一次尝试（未提交） | write | `ATT-R-2` | 库甲 | （空） | — | 失败回滚（TransactionRolledBack） |
| `DRV-006` | 抽查 Q1 小验收：等足 P1/Q1 的最小读取 | read | `ATT-Q-1` | 库乙 | `P1`, `Q1` | — | 读取完成 |
| `DRV-007` | 未启用按任务筛选的常规 session 读取（走原接口） | read | `（未启用任务筛选/全局）` | 库乙 | `Q1`, `R1` | — | 读取完成 |
| `DRV-008` | P 的重试返回较新 P2 | write | `ATT-P-2` | 库甲 | （空） | `P2` | 提交成功 |
| `DRV-009` | 新 Q2 明确依赖 P2，写后提交 Q2 | write | `ATT-Q-2` | 库乙 | `P2` | `Q2` | 提交成功 |
| `DRV-010` | 库方互含证明压缩后，替身只收到一条书签 | read | `compaction_mutual_proof` | 库甲 | `bm-9f3a11` | — | 读取完成 |
| `DRV-011` | 无互含证明时两条都保留，替身收到两条 | read | `compaction_no_proof_control` | 库甲 | `bm-0d7c2a`, `bm-9f3a11` | — | 读取完成 |
| `DRV-R-001` | 重启后按 Q1 真实证据补核（全局此时已有 P2） | read | `ATT-Q-1` | 库乙 | `P1`, `Q1` | — | 读取完成 |

## 6. 书签压缩：仅承认库方的相互包含证明

- 库方证明：`PRF-JIA-MUTUAL-001`，签发方 `db-authority:jia`，类型 `mutual_containment`，`bm-0d7c2a` ↔ `bm-9f3a11`，证明指定规范令牌 `bm-9f3a11`。
- 若按不透明字符串排序，字典序最小会选中 `bm-0d7c2a`；系统按证明规范/完成路径选择代表 `bm-9f3a11`。
- 互含证明压缩后替身实收：`bm-9f3a11`
- 无证明对照保留：`bm-0d7c2a`, `bm-9f3a11`；无证明压缩记录数 = 0
- 仅单向包含事实（P1 包含 P2）时保留：`P1`, `P2`；压缩记录数 = 0

## 7. 归档重启回放、幂等消费与依赖补回

| 回放指标 | 数量 |
| --- | --- |
| 消费的提交日志/尝试条目 | 8（首次应用 7，重复忽略 1） |
| 消费的回执条目 | 5（首次应用 4，重复忽略 1） |
| 回放后台账提交记录数 | 4（同一 Q1 只认一次） |
| 回放后未提交尝试数 | 3 |

### 重启时的 P2 隔离与旧接口兼容

- 重启后全局 manager（模拟此时已更新 P2/R1）未筛选读取：`P2`, `R1`
- 同一重启台账上按 Q1 证据的验收读取，替身实收：`P1`, `Q1`（不含 P2）
- 现有 `Neo4jBookmarkManager` 初始集+supplier 读取：`init-1`, `init-2`, `supp-1`
- 现有 manager 链式更新后读取：`init-2`, `new-1`, `supp-1`
- 任务型 manager 在**未启用**任务 scope 时的常规读取：`Q1`, `R1`（与全局集合一致）

## 8. 逐项核验结果

| 结果 | 编号 | 核验项 | 证据细节 |
| --- | --- | --- | --- |
| ✅ 通过 | `P1_COMMIT` | 库甲先提交 P1，带稳定尝试号 ATT-P-1 与原任务号 P | run=DRV-001 new=('P1',) receipt=RCP-P-1 |
| ✅ 通过 | `P1_NO_PREREQ` | P1 是源头任务，写会话不携带任何前置书签 | wire=() |
| ✅ 通过 | `Q1_SEES_P1` | Q1 的乙库写会话实际收到并采用库甲 P1（流程声明 Q 等 P） | wire=('P1',) observed=('P1',) |
| ✅ 通过 | `Q1_COMMIT_EVIDENCE` | Q1 提交证据稳定标识为 ATT-Q-1 / 任务 Q / 尝试号 1，回执 RCP-Q-1 | record=ATT-Q-1 |
| ✅ 通过 | `W_STARTED_FROM_P1` | W 分支确实从 P1 起步（写会话收到 P1），但事务被撤销 | failed_run=DRV-003 |
| ✅ 通过 | `W_NO_COMMIT` | W 没有任何已提交证据，不能进入书签清单或补成功回执 | ATT-W-1 absent from commits |
| ✅ 通过 | `W_RECEIPT_REFUSED` | 对未提交撤销的 W 补成功回执被拒绝 | "no committed evidence for attempt 'ATT-W-1'; a success receipt cannot be issued" |
| ✅ 通过 | `R1_MANAGER_ONLY` | R1 进入共享 manager 的全局集合，但台账无已提交证据（尚未确认） | global=['Q1', 'R1'] |
| ✅ 通过 | `R2_ROLLBACK_NO_BLOCK` | R 的另一次未提交尝试被撤销，不产生书签、不改动全局集合、不阻塞 Q | global=['Q1', 'R1'] |
| ✅ 通过 | `Q_CHECK_EXACT_LIST` | 抽查 Q 的 driver 替身恰好收到必需书签 {P1, Q1}（分库可核） | wire=('P1', 'Q1') by_db={'jia': ['P1'], 'yi': ['Q1']} |
| ✅ 通过 | `Q_CHECK_NO_R1_LEAK` | 不因共享 manager 里更新的 R1 数值而把 R1 当作 Q 的甲库因果要求 | shared_global=['Q1', 'R1']; q_wire=('P1', 'Q1') |
| ✅ 通过 | `Q_CHECK_ROLES` | 清单角色可分别核：P1=已观测跨库来源，Q1=本任务已提交输出 | [('jia', 'P1', 'observed_input'), ('yi', 'Q1', 'committed_output')] |
| ✅ 通过 | `LEGACY_STOCK_MANAGER` | 现有 Neo4jBookmarkManager 的初始集+supplier+链式更新+consumer 行为不变 | read=['init-1', 'init-2', 'supp-1'] chained=['init-2', 'new-1', 'supp-1'] |
| ✅ 通过 | `LEGACY_UNSCOPED_TASK_MANAGER` | TaskScopedBookmarkManager 未进入任务 scope 时照常返回全局书签集合 | unscoped_wire=('Q1', 'R1') global=['Q1', 'R1'] |
| ✅ 通过 | `P2_COMMIT` | P 重试以新稳定尝试号 ATT-P-2 提交 P2，成为 P 的最新已提交项 | latest_P=ATT-P-2 |
| ✅ 通过 | `Q1_PINNED_TO_P1` | P2 出现后，已签 Q1 的验收清单仍冻结在它真实曾看的 P1，不被全局 P2 改写 | q1_list_after_p2=('P1', 'Q1') |
| ✅ 通过 | `Q2_SWITCH_TO_P2` | 明确依赖 P2 的新 Q2 写会话收到 P2（不再是 P1），验收清单为 {P2, Q2} | q2_wire=('P2',) list=('P2', 'Q2') |
| ✅ 通过 | `Q1_Q2_LISTS_DISTINCT` | Q1 与 Q2 两份小验收清单各自正确：Q1=P1/Q1，Q2=P2/Q2 | q1=('P1', 'Q1') q2=('P2', 'Q2') unpinned_next=('P2',) |
| ✅ 通过 | `COMPACTION_PROOF_ONLY` | 仅有库方相互包含证明才压成一条，且代表取证明指定的规范令牌（非字典序） | lexical_min=bm-0d7c2a representative=bm-9f3a11 wire=('bm-9f3a11',) |
| ✅ 通过 | `COMPACTION_NO_PROOF_KEEPS_BOTH` | 无证明或仅有单向包含事实时不压缩，driver 替身仍收到两条 | no_proof=['bm-0d7c2a', 'bm-9f3a11'] oneway=['P1', 'P2'] control_wire=('bm-0d7c2a', 'bm-9f3a11') |
| ✅ 通过 | `REPLAY_IDEMPOTENT` | 重启回放消费日志+回执，Q1 重复条目只认一次；重送保留同一尝试号/任务号 | report=7/8 dup_log=1 dup_rcp=1 total_dup_consumptions=3 |
| ✅ 通过 | `REPLAY_RECOVER_Q1_P1` | 凭 Q1 真实提交证据（其 observed 输入）补回它原来采用的 P1，而非当前最新 P | recovered=('P1', 'Q1') observed=('P1',) |
| ✅ 通过 | `REPLAY_W_NO_RECEIPT` | 回放中 W 仅开始写并撤销，重启后同样不能给 W 补成功回执 | "no committed evidence for attempt 'ATT-W-1'; a success receipt cannot be issued" |
| ✅ 通过 | `REPLAY_P2_DOES_NOT_REWRITE_Q1` | 重启时全局管理器的 P2 不参与 Q1 清单；补核替身仍只收到 P1/Q1 | restart_global=['P2', 'R1'] q1_replay_wire=('P1', 'Q1') |

## 9. 复现方式

```bash
# 端到端替身核验并重新生成本表
.venv/bin/python scripts/verify_bookmark_acceptance.py

# 单元测试（每条规则都有对应断言）
.venv/bin/python -m pytest tests/unit/sync/test_archive_bookmarks.py -q
.venv/bin/python -m pytest tests/unit/async_/test_archive_bookmarks_async.py -q

# 既有 bookmark manager 接口回归（不启用任务筛选时行为不变）
.venv/bin/python -m pytest tests/unit/sync/test_bookmark_manager.py -q
```

产物：`archive/bookmark_table.json`、`archive/bookmark_table.md`、`archive/commit_log.jsonl`、`archive/commit_log.attempts.jsonl`、`archive/receipts.jsonl`。

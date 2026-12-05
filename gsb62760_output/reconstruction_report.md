# GSB1109-PERSONAL-62760 仓名查询时序复盘报告

- 复盘工具：仓库自带 `pypinyin 0.55.0`（Python 3.12.13），原词库 `pypinyin/phrases_dict.json`（47111 条）
- 输入：`gsb62760_case.json`（从题面复原的原词库、获准装入/下架单、两台索引刷新锚点与原查询签条）
- 回放方式：每个刷新时点把 pypinyin 全局词库整体切换为该时点生效快照并重训最大匹配分词，再以 `Style.NORMAL` 查询；两台机器各自只读自己那次刷新已生效的字典。

## 最终答案：最少实际票据链（4 单）

能解释全部签条与撤后状态的最少实际装入/下架单为 **3 张装入单 + 1 张下架单，共 4 单**，按当时签过、且被刷新时点锚定的次序：

- T-IA 装入 A（重行=zhong xing）
- R-G1 分组索引刷新① → S1 只见 A：zhong xing
- T-IB 装入 B（重行=chong hang，同键覆盖 A）
- R-G2 分组索引刷新② → S2 读 B：chong hang
- T-IC 装入 C（重行库=zhong hang ku，独立整词键）
- R-W1 整名索引刷新 → S3 整名交库命中 C：zhong hang ku
- T-RB 下架 B（只撤 B 这张单）
- R-G3 分组端复盘 → 仍有效的 A 回归：zhong xing（S4）
- R-W2 整名端复盘 → C 长词仍在：zhong hang ku（S5）

- 仅解释三张历史签条 S1–S3（不含“撤 B”这一实际下架事件）的最小子集是 **3 张装入单 `T-IA → T-IB → T-IC`**；但本题要求复盘撤后回归，`T-RB` 是题面明示的实际下架单且决定 S4，故完整答案为 4 单。
- 主线 **不含 `T-RA`（撤 A）**：题面明确撤 B 后是“没撤的 A”回归；若把撤 A 单纳入主线，S4 将露底本，与证据矛盾。

## 逐签条 pypinyin 回放（主线）

| 签条 | 刷新/机器 | 查询 | 时点活跃补丁(签入序) | pypinyin 分词 | pypinyin 输出 | 签条观测 | 结果 | 词条解释 |
|---|---|---|---|---|---|---|---|---|
| S1 | R-G1/group | `重行` | A | 重行 | `zhong xing` | `zhong xing` | ✅ | 由补丁A当时生效的词条解释 |
| S2 | R-G2/group | `重行` | A+B | 重行 | `chong hang` | `chong hang` | ✅ | 由补丁B当时生效的词条解释 |
| S3 | R-W1/whole | `重行库` | A+B+C | 重行库 | `zhong hang ku` | `zhong hang ku` | ✅ | 由补丁C当时生效的词条解释 |
| S4 | R-G3/group | `重行` | A+C | 重行 | `zhong xing` | `zhong xing` | ✅ | 由补丁A当时生效的词条解释 |
| S5 | R-W2/whole | `重行库` | A+C | 重行库 | `zhong hang ku` | `zhong hang ku` | ✅ | 由补丁C当时生效的词条解释 |

关键对照（撤 B 后的同一快照，两台机器合同不同）：

- 分组端按原合同拆词 `重行库 → [重行, 库]`，词组 `重行` 命中仍有效的 A → `zhong xing`（+ `ku`）。
- 整名端整串 `重行库` 交库，pypinyin 最大匹配命中 C 的整词键 → `zhong hang ku`。

## 条件分支：若 A 此前已被撤（T-RA 在先）

- T-IA → T-IB → T-IC → T-RA（先撤 A）
- R-B1：B 仍为同键后装生效者，重行仍 chong hang（不立即变）
- T-RB（再撤 B）
- R-B2：活跃补丁清空，露底本 chong xing
- R-B3：C 不受影响，重行库仍 zhong hang ku
- S1 曾见 A 只是 R-G1 历史快照，不构成重新装入 A 的理由

| 核验点 | 查询 | 活跃补丁 | pypinyin 输出 | 期望 | 结果 |
|---|---|---|---|---|---|
| B1 | `重行` | B+C | `chong hang` | `chong hang` | ✅ |
| B2 | `重行` | C | `chong xing` | `chong xing` | ✅ |
| B3 | `重行库` | C | `zhong hang ku` | `zhong hang ku` | ✅ |

这证明：下架是**补丁级**操作，有效词库始终由活跃补丁按签入次序重建；S1 历史上见过 A 只属于 R-G1 快照，不能据此在撤 B 后“复活”A。

## 最小性枚举证明

### full_case_main_search

- 时间线：`main_timeline`；候选票据 4 张，共枚举 16 个子集（每个子集都按签过次序过滤时间线并逐刷新调用 pypinyin）。
- 必过签条：`ALL`；最小票据数：**4**；最小获胜子集：`[['T-IA', 'T-IB', 'T-IC', 'T-RB']]`。

### historical_slips_only_search

- 时间线：`main_timeline`；候选票据 4 张，共枚举 16 个子集（每个子集都按签过次序过滤时间线并逐刷新调用 pypinyin）。
- 必过签条：`['S1', 'S2', 'S3']`；最小票据数：**3**；最小获胜子集：`[['T-IA', 'T-IB', 'T-IC']]`。

### extended_catalog_with_RA_search

- 时间线：`extended_search_timeline`；候选票据 5 张，共枚举 32 个子集（每个子集都按签过次序过滤时间线并逐刷新调用 pypinyin）。
- 必过签条：`ALL`；最小票据数：**4**；最小获胜子集：`[['T-IA', 'T-IB', 'T-IC', 'T-RB']]`。

失败原因链（为何少一单都不行）：

- 缺 `T-IA`：R-G1 时 `重行` 只有底本 → `chong xing`，S1 看不到 A。
- 缺 `T-IB`：R-G2 时 `重行` 仍是 A → `zhong xing`，S2 读不到 B 的 `chong hang`。
- 缺 `T-IC`：R-W1 整名端无长词键，`重行库` 被拆成 `重行+库` 读 `chong hang ku`，解释不了 C 的 `zhong hang ku`。
- 缺 `T-RB`：撤后 R-G3 仍被后装的 B 覆盖 → `chong hang`，“撤 B 后 A 回归”不成立。
- 纳入 `T-RA`：撤 B 后 A 也已下架，R-G3 只能露底本 `chong xing`，与主线 S4 的 `zhong xing` 矛盾。

## 错误做法对照（根因）

### C2-naive-key-revert-base

- 撤 B 后把‘重行’键直接回滚为底本（错误：A 仍有效）
- 错误回放 `重行` 输出 `chong xing`（分词 `重行`）；正确应为 `zhong xing`。缺陷复现：是。
- 同快照整名 `重行库` 输出 `zhong hang ku`（分词 `重行库`）。

### C4-cascade-removal-same-key

- 撤 A 时连坐移除同键后装补丁 B（错误：B 应继续生效）
- 错误回放 `重行` 在撤 A 后输出 `chong xing`（分词 `重行`）；B 仍有效时正确应为 `chong hang`。缺陷复现：是。

## 复现

```bash
cd <workspace>
.venv/bin/python reconstruct_gsb62760.py
.venv/bin/python -m pytest tests/test_gsb62760_reconstruction.py -o addopts='' -v
```

机器校验总结果 `checks_passed = true`。

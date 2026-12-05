# GSB1109-PERSONAL-62760 复盘答案

用仓库自带 `pypinyin 0.55.0` 对“重行 / 重行库”仓名查询做时点回放后的结论。
完整证据见 `gsb62760_output/reconstruction_report.md`、`gsb62760_output/reconstruction_report.json`、
`gsb62760_output/replay_table.csv`；可执行复盘见 `reconstruct_gsb62760.py`，验收测试见
`tests/test_gsb62760_reconstruction.py`（14 项全过）。

## 最少实际票据链：4 单（3 装 + 1 撤），次序照签

1. `T-IA` 装入补丁 A：底本 `重行=chong xing` 被改写为 `重行=zhong xing`（`zhòng xíng`，先装）。
2. `R-G1` 分组索引第一次刷新 → 第一张分组签条 `S1`：分组端按合同查词组 `重行`，快照只含 A → `zhong xing`，与“只看到 A”吻合。
3. `T-IB` 装入补丁 B：同键 `重行` 后装覆盖 A，写 `chong hang`（`chóng háng`）。
4. `R-G2` 分组索引第二次刷新 → 第二张分组签条 `S2`：快照中 B 生效 → `chong hang`，与“读 B”吻合；只留 B 无法解释 S1。
5. `T-IC` 装入补丁 C：独立整词键 `重行库=zhong hang ku`（`zhòng háng kù`），不写 `重行` 键。
6. `R-W1` 整名索引刷新 → 整名端把全名 `重行库` 整串交 pypinyin，最大匹配命中 C 长词 → `zhong hang ku`。
7. `T-RB` 下架补丁 B：下架单只撤销 B 这张补丁；有效词库按“底本 + 仍有效补丁签入次序”重建，A 从未被撤、仍在。
8. `R-G3` 撤后分组端复盘 `S4`：`重行` 回到 A → `zhong xing`（“没撤的 A 回到分组端”）。
9. `R-W2` 撤后整名端复盘 `S5`：B 下架与 C 无关，`重行库` 仍走 C → `zhong hang ku`（“整条端已采用 C 仍用长词”）。

主线候选票据目录 `{T-IA, T-IB, T-IC, T-RB}` 的 16 个子集被逐一枚举并逐刷新用 pypinyin 回放，
满足 S1–S5 的最小子集唯一为 `{T-IA, T-IB, T-IC, T-RB}`（4 单）。
若只要求解释三张历史签条 S1–S3，最小子集是 `{T-IA, T-IB, T-IC}`（3 张装入），
但题面要求复盘“撤 B”这一实际下架单及其后撤状态，故完整答案含 `T-RB`。
把条件分支里的 `T-RA`（先撤 A）纳入 5 票目录做 32 子集枚举，含 `T-RA` 的子集无一能过主线 S4，
最小获胜仍是同一 4 单链。

## 两台机器的合同差异（撤 B 后同一快照）

- 分组端（拆词合同）：`重行库 → [重行, 库]`；词组 `重行` 命中仍有效的 A → `zhong xing`，拼 `ku`。
- 整名端（整名交库）：`重行库` 整串查询，命中 C 的整词词条 → `zhong hang ku`。
- 两台索引各自只能读自己那次刷新已冻结的字典；脚本为每个刷新时点整体切换 pypinyin 词库快照并重训分词后查询。

## 条件分支语义（题面警告，已用 pypinyin 验证）

若实际次序是 `T-IA → T-IB → T-IC → T-RA（先撤 A）→ T-RB（再撤 B）`：

- 撤 A 时 B 是同键后装且仍有效 → 分组端 `重行` 不变，仍 `chong hang`（B 不立即变）；
- 再撤 B → 活跃补丁清空 → 露底本 `chong xing`；
- C 的 `重行库=zhong hang ku` 全程不受影响；
- S1 曾见 A 只是 `R-G1` 的历史快照，不能据此重新装入 A（不复活）。

错误做法对照已在报告中复现：撤 B 时把 `重行` 键直接回滚底本会错得 `chong xing`（丢掉仍有效的 A）；
撤 A 时按同键连坐删掉后装的 B 会在 B 仍应生效时错露底本。

## 复现命令

```bash
cd <workspace>
.venv/bin/python reconstruct_gsb62760.py
.venv/bin/python -m pytest tests/test_gsb62760_reconstruction.py -o addopts='' -v
```

说明：仓库 `pytest.ini` 的默认 `addopts` 含 `--cov-report`，而当前 `.venv` 未装 pytest-cov，
直接 `pytest` 会在参数解析阶段报错（与本次改动无关的既有环境状态）；用上面的 `-o addopts=''` 即可运行，
14 项验收测试全部通过。题目控制目录中的原始输入文件受沙箱策略不可读，本复盘的输入事实全部来自题面，
并固化在 `gsb62760_case.json`；“原词库”直接使用工作区内 pypinyin 0.55.0 自带的
`pypinyin/phrases_dict.json`（已核验底本 `重行 = [['chóng'],['xíng']]`、`重行库` 无整词）。

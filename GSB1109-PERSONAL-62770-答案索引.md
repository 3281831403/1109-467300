# GSB1109-PERSONAL-62770 答案索引：两版分组 × 合法入图量 modularity 核验

完整报告：[`task_62770/核验报告.md`](task_62770/核验报告.md)
逐方案实际边账与复算簿：[`task_62770/output/edge_ledgers.md`](task_62770/output/edge_ledgers.md)
机器可读结果：[`task_62770/output/results.json`](task_62770/output/results.json)
可复算脚本：[`task_62770/modularity_audit.py`](task_62770/modularity_audit.py)
断言测试：[`task_62770/test_audit.py`](task_62770/test_audit.py)

## 一句话结论

用仓库 pin 的 python-louvain 原生 `community.modularity` 对两版固定分组同图出分：

- 首猜账（昨天推荐 V1=`{D1,D2,D3}|{D4,D5,D6}` 的依据，含 2 条自环）：`Q(V1)=0.37289` 对 `Q(V2)=0.05996`，V1 胜出。
- 决定性候选边 `W-X=(D3,D4)` 的待核计数 `x` 被两份晚来单位合计框在 `[12,28]`；精确临界 `x*=18`（`K(x)=2(x-18)(x+138)`，`x=18` 时两版精确平局 `Q=1174/6561`）。区间内两种次序都办得到，必须等 `W-X` 实收补齐才能定。
- 最后到的合计 `x=28` 入图后排名反转：`S5` 账 `Q(V1)=864/8281≈0.10434`、`Q(V2)=242/1183≈0.20456`（`Δ=830/8281≈+0.10023`），V2 胜出；站规改认另一张同组候选的 `S6` 账上 V2 仍胜（`Δ≈+0.04500`）。
- 每个翻转/极值（`x=12/17/18/19/28` 及站规备选）都有逐边账、分块 `L_c/D_c` 与原生+`Fraction` 双重可复算分数；朴素增量相加的错误对照见边账簿第四节（错根 ≈15.06 vs 真根 18）。

## 复现命令

```bash
.venv/bin/python task_62770/modularity_audit.py
.venv/bin/pytest task_62770/test_audit.py -q   # 21 passed
```

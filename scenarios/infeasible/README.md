# 不可行场景：东支跨版断流（给测绘员的卡住清单）

本场景在真实 pysheds 栅格上复现题面的兜底分支：**签单关系在两版河网无法同时成立时，
输出卡住的关系和其中一季的实际流向**。

## 事实

- 第一季 `data/dir.asc`：东主干从过渡带 `R035C352` 经 `R036C353` 沿第 36 行东行，
  经 `R037C364 → R038C365 → R039C366` 在东界出境（主干汇水约 7.7 万格）。
- 第二季 `reports/grids/season2_pysheds_d8.asc`：同一走廊在 `R036C353–C361`、
  `R037C364` 一带出现 pysheds 坑点码 `-1`（边界另有 1448 个 `0` 码），D8 行走在
  `R036C353` 终止，东支到出境断面的关系不再存在。

## 名册与诊断结果

- `EU`（东支上游）5 个候选、`ED`（东支下游出境）5 个候选，共 25 对。
- 25 对在 **season1 全部连通**（7–29 步）；在 **season2 全部失败**，失败点均为
  `(row=36, col=353)` 的 `-1` 无效 D8 码；跨版双约束下可行对数 = 0，
  卡住关系 `signed_east_branch_both_seasons`。
- 完整 25 对核验表与 season2 实际流向码窗口图（`A/a`、`B/b` 标记候选格，
  `-1` 坑点群清晰可见）见 `../../reports/infeasible/report.md` 与
  `../../reports/infeasible/assignment.json`。

这正是题面要求的交付：凑不齐时把卡住的关系和其中一季（这里选 season2）的实际流向列给测绘员，
由测绘员核查第二季 DEM  Conditioning / 河支清理后的流向产品（例如改用带掩膜的填洼、
D∞ 或重新刻划河网）。

复算：

```bash
.venv/bin/python -m probe_placement.cli diagnose \
  --roster scenarios/infeasible/roster.json
.venv/bin/python -m probe_placement.cli solve \
  --roster scenarios/infeasible/roster.json --outdir reports/infeasible
# solve 对不可行名册以退出码 2 返回，但仍写出完整诊断报告
```

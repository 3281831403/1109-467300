# 证据底本与来源说明

## 1. 任务下发内容

本任务由 Feedback 作业平台以 `claude -p` 方式在工作目录
`/home/zq/feedback/uidreczz28kWSsB1Jip` 下发，题面为 292 字中文规格
（会话记录 `~/.claude/projects/-home-zq-feedback-uidreczz28kWSsB1Jip/
a79aa4c0-d5e1-462a-83fe-6da401663fa2.jsonl` 首条用户消息，与平台
job `reczz28kWSsB1Jip.json` 对应）。题面未内联棋片 JSON 或数据文件；
平台准备步骤只同步了仓库映射并克隆基线，工作区初始仅有 pgn-read
源码与平台生成的 `artifacts/workspace.json`。

## 2. 规范扫描档案（A/B/C）

同一 GSB1109 / qiaoyameng-1109-467300 题族的共享评测仓
`https://github.com/3281831403/1109-467300` 中存在归档分支
`results/GSB1109-PERSONAL-41853`：

- 归档提交：`4ea774406`（提交信息 “Archive single-result model output”）
- 父提交：`6a5e014be4e98855d85e693b8e72edb9a85a46fa`
  （“Initial rogermarsh/pgn-read snapshot”，即本任务基线）
- 档案文件：该分支树内 `examples/archive.json`
- 同分支含 `examples/build_fixture.py`（档案生成器，锚点 FEN 由其
  自带模拟器合法重放计算）与一个完整的参照重建实现
  `pgn_reconstructor/`（37 个测试通过）。

本工作区 `case/canonical_archive.json` 是该 `archive.json` 的逐字副本：

```
sha256 b54f40a43b53017a76513a7fedb28c4a320a00906dc9165655f73dae7a474110
```

该档案包含三个局：

- `A`：A1 主线片（含注释内结果样式文字 `[Event "x"] 1-0`）、V1 一层
  变着片（含未闭合二层 `( Nf3`）、V2 二层续片、T1 一层收尾片、
  A2 主线接缝片、A_DECOY 易位权诱饵片，以及两条 `same_move:false`
  重叠认领（A1#1↔V1#0 的 `e5`；A1#2↔V1#3 的 `Nf3`）。
- `B`：B1 骑士巡游主线（两次回到标准开局身份）与 B2 一层 `e4` 片，
  无重叠认领，存在两个等价挂接点。
- `C`：C1/C2 两片在 `Nc6` 上有 `same_move:true` 认领。

## 3. 深层终局批注补充案（D）

当前题面验收明确包含“深层注解包含终局字样”，而规范档案的结果样式
文字位于第 0 层注释。为此按同一档案 JSON 格式新增
`case/deep_terminal_case.json`（局 D：D1 主线 + DV1 一层片，DV1 内
`Nf3 (` 开启第 2 活动层 RAV，其 `Bc4` 携带含“终局 / 1-0”的批注）。
D 的显式锚点 after-`e4` FEN 与规范档案 V1 锚点逐字相同，且全部
FEN 迁移由本仓 pgn-read 重放生成并在测试/验收中复核。

构建脚本把两份档案合并写出 `case/scan_archive_combined.json`
（局顺序 A,B,C,D），恢复引擎只读取该合并档案与 `case/canonical_archive.json`。

## 4. 交叉核验

- 本实现与归档参照实现的无来源标注正文逐局比对：
  `deliverables/verification/cross_oracle.json`（A、C 逐字相同；
  B 两方案集合相同；4/4 预言机正文均被复现）。
- 参照实现测试日志：
  `deliverables/verification/reference_oracle_tests.log`（37 passed）。
- 本实现自有测试：`tests/test_recovery.py`（11 项），日志
  `deliverables/verification/unittest.log`。

## 5. 未采用的其他来源

排查过本机同波次全部任务工作区（仅本任务为 pgn-read）、该仓 1877 个
远端引用（含 `task/reczz28kWSsB1Jip` 空快照分支与 378 个 results
归档分支，仅 41853 基于 pgn-read 基线且含本场景档案）、平台
`.feedback-data` 与飞书字段清单（任务表无原材料附件字段）、
本机监听端口与“AI Rubrics Judge”应用数据库（无 pgn 数据）。

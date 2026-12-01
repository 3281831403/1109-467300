# AASM 规则兼容性检查

升级收件规则时，旧档案里会保留旧状态和已经领走的临时名额。本目录提供一套可以
反复套在任意两版规则上的兼容性检查：从给定的旧档起点出发，按明确列出的事件和
输入参数组合，逐次真实调用 AASM，比较两版在四个维度上的表现。

运行（仓库根目录）：

```bash
BUNDLE_GEMFILE=.gsb/Gemfile bundle exec ruby compatibility_check/run_check.rb
```

退出码为 0 表示全部断言通过；出现不兼容或检查器自身错误时退出码非零。

## 每一步比较的四个维度

由真实 AASM 事件方法（`whiny_transitions: false`）取证，见
`lib/compatibility_check/runner.rb`：

- 是否接件：事件方法的布尔返回值，拒收返回 `false`
- 定到哪个状态：`aasm.current_state`
- 产生哪种收件回执：转移 `after` 回调写入的 `receipts`
- 尚剩几个名额：回调执行后的 `slots_left`

拒收的事件不会触发任何转移回调，因此状态、名额、回执都按真实未领用状态继续，
检查里对零名额 `register` 和非优先级 `approve` 都有取证断言。

## 规则版本

`lib/compatibility_check/intake_rules.rb` 用真实 `aasm do ... end` DSL 构造三个版本，
都含 `received / pending / accepted / held` 四状态、相同的转移和条件：

- `register`（`received → pending`）：`slot_available?` 通过时领走一个名额
- `approve`（`pending` 上两条转移，仅定义顺序不同）：
  - `→ accepted`，guard `priority_with_room?`（priority 且至少剩 1 个名额），
    回执 `acceptance`，再领一个名额
  - `→ held`，guard `priority_on_last_slot?`（priority 且只剩 ≤1 个名额），
    回执 `hold_notice`，不领名额
- `v1_accepted_first` 与 `v2_held_first` 只有这两条转移的先后对调。AASM 按定义
  顺序选择第一个 guard 通过的转移，所以当 priority 且只剩 1 个名额、两个 guard
  同时成立时，两版会走到不同状态、出两种回执、剩余名额也不同
- `v3_unreachable_state` 与 v1 转移顺序相同，额外声明 `quarantined` 状态和
  `dismiss` 事件，但该状态从任何旧档起点都不可达

## 有限、显式的检查范围

- 起点：四个状态 × 名额 `0..2`（上限 `IntakeRules::QUOTA_CAP`），共 12 个旧档起点
- 输入：`register()`、`approve(priority: false)`、`approve(priority: true)`，
  以及 v3 的 `dismiss()`；配对检查只使用两版共同定义的事件，版本独有事件交由
  可达性分析。未登记的事件会在 `IntakeRules.alphabet_for` 直接抛
  `ArgumentError`，不会被静默跳过

## 两种结论如何核对

最短反例（v1 vs v2）：

- `PairExplorer` 对两版做同步 BFS，每条边成本都是一个动作，第一个分歧即全局
  最短反例；所有起点同时入队，不依赖起点枚举顺序
- `run_check.rb` 另用一套独立的暴力枚举 `verify_no_shorter`，确认不存在更短序列，
  最短性结论被两种实现交叉验证
- 输出给出可直接重放的操作序列和每步两版的完整观察；从旧档 `pending/1` 出发
  最短是单个 `approve(priority: true)`，从全新 `received/2` 出发则是
  `register()` 后 `approve(priority: true)` 两步

完全没有反例（v1 vs v3）：

- `Reachability` 在有限起点和输入上穷举 v3 可达状态，证明 `quarantined` 不可达
- 配对 BFS 穷举共享输入后返回 `nil`，并打印实际探测过的配对转移数，确认是
  “范围内无反例”而不是没跑到

## 扩展方式

- 新版规则：在 `IntakeRules.build` 增加版本键和转移定义，在 `APPROVE_ORDER`
  登记顺序
- 新事件或新参数组合：在 `IntakeRules.alphabet_for` 的 `case` 中登记，遗漏会
  显式报错
- 新起点或新名额上限：调整 `start_points` 与 `QUOTA_CAP`

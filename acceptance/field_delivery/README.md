# 现场 CSV 双 Rake 工单小样（GSB1109-PERSONAL-59328）

同一份现场表 `data/现场.csv` 被两个工单共用，演示 Rake 的**可选内容判定**与**整份出件凭据**：

- `review`（复核工单）：只读取具名列 `票号`、`备注`，出 `out/复核单.txt`。
- `inventory`（清点工单）：只读取具名列 `票号`、`箱数`，整组出两件——`out/清点汇总.csv`（汇总）与 `out/原单核对页.md`（原单核对页），两件按同一份列投影指纹在 `.state/store.json` 登记整组凭据。
- `mtime_demo`：未使用内容判定的普通 `FileTask`，仍只按修改时间工作，与上面这套并排存在。

内容指纹对工单声明的具名列做**原行序、含重复出现**的长度分帧 SHA-256 投影：未声明列的变化（如复核改备注而清点只看票号/箱数）、单纯 `touch` 改文件时间都不会触发对应工单重做；交换两笔重复票号 `Q-003` 的箱数次序会改变清点指纹并出新单。

## 一键验收（推荐）

```sh
sh acceptance/field_delivery/run_acceptance.sh
# 或
ruby acceptance/field_delivery/run_acceptance.rb
```

驱动会自动重置小样，按任务叙述完整重放四个阶段（初始双签 → 只改备注并恢复旧 mtime → 换重复票号箱数次序并注入核对页故障 → 清障后下次入口补齐 → 纯 mtime 与普通任务对照），执行 69 项断言，并生成：

- `验收记录.md`：实际运行过的任务（取自 `rake --trace`）、两份生成内容全文与差异、各次确实使用的输入列、凭据生命周期、mtime 对照。
- `.state/evidence.json`：结构化证据（断言、步骤、trace 摘要、各阶段件快照、注册表快照、diff）。
- `.state/logs/*.log`：每次 rake 调用的完整命令与输出。
- `.state/snapshots/<阶段>/`：各阶段 `现场.csv` 与三件产物快照。
- `.state/store.json`：内容戳（stamps）、整组凭据当前值（sets）、回执历史（receipts）、运行台账（runs）。

驱动使用工作区源码中的 Rake（`ruby -I<repo>/lib <repo>/exe/rake`），不依赖已安装的 rake gem；也可以用环境里的 `bundle exec rake -f acceptance/field_delivery/Rakefile <task>`（Rakefile 会自行 `chdir` 到本目录）。

## 手动分步

```sh
cd acceptance/field_delivery
rake -T                 # 查看任务与说明
rake review             # 复核工单（内容判定：票号+备注）
rake inventory          # 清点整组（汇总+核对页，整组凭据签收）
rake mtime_demo         # 普通 mtime FileTask 对照
GSB_CHECKPAGE_FAIL=1 rake inventory   # 注入核对页故障：汇总成功、核对页报错、不登记整组凭据
rake inventory          # 清除注入后再次入口：按同一输入补齐两件并签收
```

## 新增的 Rake 库能力

均为 additive 新类/DSL，不修改普通 `Rake::FileTask` 的 mtime 行为：

- `Rake::ContentFingerprint.for_columns(csv_path, columns)`：具名列有序投影与指纹；`Rake::CsvReader` 是无依赖的最小 CSV 解析器（引号、转义、CRLF、BOM）。
- DSL `content_file` → `Rake::ContentFileTask < FileTask`：`task.watch_columns(source, %w[票号 箱数])` 声明列契约后，`needed?` 只认「当前列投影指纹 + 输出摘要 + 本地戳记」；动作成功后自动写戳，失败不写。未声明列契约时完全回退普通 mtime 判定。
- DSL `delivery_set` → `Rake::DeliverySetTask < Task`：`watches(source, columns:)` 声明共享输入，`member(role, path)` 登记成员；仅当 `.state/store.json` 中存在绑定当前输入指纹且所有成员摘要一致的有效凭据时整组跳过；动作全部成功后才 `register_set!`（原子写），任一成员/前置失败都不会产生新凭据。
- `Rake::ContentStore`：本机小档 JSON 注册表（stamps / sets / receipts / runs），支持 `set_valid?`、`register_set!`、`stamp_for`、`receipts_for`、`record_run!`；默认路径可用 `RAKE_CONTENT_STORE` 覆盖。

库侧测试：`test/test_rake_content_fingerprint.rb`、`test/test_rake_content_file_task.rb`、`test/test_rake_delivery_set_task.rb`、`test/test_rake_content_delivery_functional.rb`（含真实 `exe/rake` 子进程场景）。

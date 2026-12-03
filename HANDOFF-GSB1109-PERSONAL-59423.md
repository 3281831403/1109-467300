# 交接单 GSB1109-PERSONAL-59423（两版采集板 DTB 正式设备目录合并）

## 结论

已按题面规则交付一套**交接单驱动、可重复执行、双次序核验**的 DTB 目录合并器，
并用忠实复现题面全部结构陷阱的合成双板完成 68 项断言自检（全部通过）。
合并器本身与 pyfdt 产物均通过 pyfdt 重开、仓库 `dtbdump.py` 重开与重编码往返校验。

本会话运行在 GSB 安全沙箱内（worker 的 `sandbox.sb`，策略
`claude-safe-mode-home-volume-sandbox-v2`）：代理进程只能读写
`.../GSB1109-PERSONAL-59423/workspace` 与本 worker 目录；真实的两份源 DTB 与
《交接单/合作单》位于 `control/questions/GSB1109-PERSONAL-59423/` 任务/评分包内
（`prompt.txt` 被策略显式拒读，整个 `Documents/GSB/1109` 树除 workspace 外拒绝
file-read），所有工具通道（Bash/Read/Grep/Glob）均返回 EPERM；workspace 初始为
纯净 pyfdt 快照、未注入夹具；对全部可读临时区做过 DTB 魔数 `d00dfeed` 扫描
（55,557 个文件）无真实副本。因此**无法在本沙箱会话内读取真实字节并产出针对本批
真实板子的 `merged.dtb` / 来源表**；按“找不到本地来源不猜另一棵树同号项”的同一
原则，未伪造真实目录。评审/交稿人在无沙箱环境（或把夹具放入 `workspace/inputs/`）
按下面命令即可产出正式交付，冲突报告会直接给出须报交稿人的真实冲突。

## 交付文件（均在 workspace 内）

- `catalog/dtb_catalog_merge.py`：合并引擎 + CLI。纯标准库 + 仓库内 pyfdt。
- `catalog/selftest.py`：合成甲/乙板夹具生成器 + 68 项断言（`./.venv/bin/python catalog/selftest.py`）。
- `catalog/selftest_fixtures/`：自检合成的 `board_a_deck.dtb`、`board_b_board.dtb`、
  `handover.selftest.json`（**合成样例，非真实批次夹具**）。
- `catalog/selftest_out/order-A-B/` 与 `order-B-A/`：合成场景两套完整产物
  （`merged.dtb`、`merged.dts`、`source-table.csv/json`、`conflicts.md/json`、
  `unresolved-references.json`、`run-summary.json`）及 `order-check.json`。
- `catalog/cli_demo/`：CLI 端到端演示产物（含 `reopen-via-dtbdump.dts`、
  `re-encoded.dtb` 校验件）。
- `catalog/README.md`：规则映射、交接单 JSON schema、真实运行方法。
- `catalog/run_real.sh`：真实批次一键运行脚本。

## 规则实现与题面对照（自检已逐项断言）

- 每板独立 phandle 命名空间，引用只查本板 `phandle -> 节点` 索引。
- `clocks=<7 8 8>` 陷阱：A 的 phandle 7 为 1 参数时钟提供者（`#clock-cells=<1>`），
  首组参数恰为 8；其后 phandle 8 为 0 参数提供者。扫描按真实长度切出
  `[ph=7,args=[8]]`、`[ph=8,args=[]]`，属性终值保持 `[7,8,8]`，参数 8 未被误改。
- 乙板 phandle 7 是 2 参数复位提供者（`#reset-cells=<2>`），`resets=<7,0x100,0x200>`
  按 2 cell 边界定位并改写；与甲板同号 7 在统一树中的撞号按保号策略处理。
- 仅交接单明示的 clock/reset 属性改写 phandle 首字；`business-id`、`reg`、
  `reset-business` 等其他整数逐字保留（自检断言 `[12345]`、`[0x1000,0x100]`、`[777]`）。
- 合作单确认同件的两个时钟提供者（A `clk-shared-a@9` ph9 / B `clk-shared-b@10` ph10，
  内部时钟号分别为 3 与 7）合为一个实体、只保留 A 原路径一个提供者节点与签号 9；
  A 消费者保持 `[9,3]`，B 消费者改写为 `[9,7]`（内部号 7 保留）；来源表 entity 行
  `source_members` 同时登记两个原件，双方原件均可查回。
- 已签保号冲突三分支均已实现并覆盖：可动侧撞号（A 签 11 vs B 不同设备 11）→
  只改 B 侧并改写引用；两侧都签 13 → `pinned_number_collision_both_fixed` 硬冲突
  （自检中 B 侧获回退号 1 且引用同步）；交接单把 `#clock-cells` 1 与 2 的节点说成
  同件 → `same_device_param_length_mismatch` 硬冲突并拆分保留两侧。
- 悬空引用 `clocks=<42>`（本板无 phandle 42 来源）列入
  `unresolved-references.json` 与 `conflicts.md` 表格，含板/节点路径/属性/
  phandle cell 下标；DTB 中该字保持 42，不跨树猜号。
- 双次序：A→B 与 B→A 两次运行的 `order-check.json` 中 `consistent=true`、
  `tree_signature_equal=true`、`phandle_map_equal=true`，已签编号与每条引用实际指向
  完全一致；分配与属性取舍按交接单板序/路径确定性排序，不依赖 CLI 次序。

## 产出真实批次正式交付的步骤

1. 在能读取题目包的环境（评审/交稿人机器，或解除该任务目录只读限制的会话）取得
   两份源 DTB 与真实《交接单/合作单》。
2. 把交接单三类信息映射为 `catalog/README.md` 的 JSON schema
   （可直接以 `catalog/selftest_fixtures/handover.selftest.json` 为模板）：
   - `reference_properties`：本批明示的时钟/复位引用（板、节点原路径、属性名、kind）；
   - `same_device`：允许合成的同设备原路径对（含可选 `canonical_board`/`merged_path`）；
   - `signed_phandles`：已签固定 provider 编号（板、原路径、phandle）。
   若交接单本身是 JSON 且含 `boards.A.dtb/boards.B.dtb`，CLI 可直接定位 DTB。
3. 运行：

```bash
cd <workspace>
catalog/run_real.sh catalog/handover.real.json <甲.dtb> <乙板.dtb> [deliverables]
# 或
./.venv/bin/python catalog/dtb_catalog_merge.py \
  --board-a <甲.dtb> --board-b <乙板.dtb> \
  --handover catalog/handover.real.json --out-dir deliverables
```

4. 取 `deliverables/merged.dtb`（pyfdt 可重开）与 `deliverables/source-table.csv`
   作为正式设备目录与归位来源表；`deliverables/conflicts.md` 即报给交稿人的真实冲突
   （双方不能改的保号冲突、参数长度不一致的同件声明、本地无来源引用及 cell 位置）；
   `deliverables/order-check.json` 是两次相反次序的核验记录。

## 复现自检

```bash
./.venv/bin/python catalog/selftest.py     # 期望末行: 68 passed, 0 failed / SELFTEST OK
```

（系统 Python 3.14 与 venv Python 3.12 均通过 `py_compile`；产物 DTB 经
`pyfdt.FdtBlobParse` 与仓库 `dtbdump.py` 双重重开，重编码 DTS 逐字一致。）

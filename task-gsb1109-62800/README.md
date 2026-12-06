# GSB1109-PERSONAL-62800 — 同一列车两次接卸的月底 856 合档与 Stupidedi 父指针复核

本包交付一份把**同一列车 G1109 分车厢两次接卸**串起来的月底 856 合档，以及：

- 两份**各自使用独立 HL 序号**的源 856（旧批 A / 新批 B）；
- 一份全局重编号、但 **HL02 真实父指针可追溯**的合档 856；
- 真正可读的小 856 树与**原标签对照**（Markdown + 纯文本）；
- 用仓库自带 **Stupidedi** 打开合档、沿 HL 父指针逐条核算**已签包装量**的可执行复核（25 项检查全过，退出码 0）；
- 两张上层签认互斥时，按**旧批原段**定位的具体冲突移交单 `reports/conflict-report.md`；
- 同时覆盖“**能换父的袋**”与“**编号相同却明确不准挪的袋**”双锚点，以及同显示码不得合并为共用件的硬约束。

## 一键复跑

```bash
bash task-gsb1109-62800/scripts/run_all.sh
```

脚本依次执行：构建三份 EDI → Stupidedi 25 项复核 → 渲染可读对照 → 用仓库 `bin/edi-pp` 打开合档并做 X12 回写。日志在 `logs/`，机器结果在 `logs/audit-result.json`。

单独运行复核（环境与 `.gsb-runtime.json` 一致）：

```bash
export GEM_HOME="$PWD/.gems/ruby/4.0.0"
export GEM_PATH="$PWD/.gems/ruby/4.0.0:$("$HOME/.local/share/mise/installs/ruby/4.0.5/bin/ruby" -e 'print Gem.default_dir')"
ruby task-gsb1109-62800/scripts/verify_with_stupidedi.rb
```

> 复核脚本通过 `$LOAD_PATH` 直接加载本仓库 `lib/stupidedi`，解析配置为
> `Stupidedi::Config.contrib(Stupidedi::Config.default)`（与 `bin/edi-pp` 相同，
> 注册 `004010 / SH / 856` 的 Standards 文法）。三份 EDI 均为 **0 无效段**。

## 目录

```
task-gsb1109-62800/
├── README.md                         本说明
├── evidence/                         现场记录（复核的事实源）
│   ├── unloading-list.csv            逐件卸车单（23 件，每件一行，箱底同算依据）
│   ├── labels.json                   托盘/箱/袋原标签与部分已核状态、标签载荷
│   ├── seals.json                    4 条封签：挂载节点、覆盖范围(总量/指定件)、签量
│   ├── handover-identity.json        两个交接批的明示同一关系（含禁止外推说明）
│   ├── outbound-config.json          出库验收配置：各包装层能否换父 + 允许/锁定实例
│   ├── signoffs.json                 两张上层签认与预期冲突 CF-62800-01
│   └── shipment-plan.json            三份 856 的 HL 树计划（序号/父指针/REF 载荷字典）
├── edi/
│   ├── asn-batch-a-old.856.edi       旧批 A（C07，2026-11-28）源单，HL 1..8 自有序号
│   ├── asn-batch-b-new.856.edi       新批 B（C09，2026-11-30）源单，HL 1..5 自有序号
│   ├── combined-month-end.856.edi    月底合档，HL C01..C14 全局唯一 + 真实父指针
│   └── hl-id-map.json                生成器产出的 HL 映射/段行号
├── scripts/
│   ├── edi_model.rb                  Stupidedi 解析与 HL 块/父链提取共享库
│   ├── build_package.rb              由 shipment-plan.json 生成三份 EDI 与定位表
│   ├── verify_with_stupidedi.rb      25 项验收复核，产出 audit-report/conflict-report/JSON
│   ├── render_comparison.rb          生成可读 856 树与 856↔原标签对照
│   └── run_all.sh                    端到端流水线
├── reports/
│   ├── combined-856-readable.txt     真正可读的小 856（按父指针缩进的中文树）
│   ├── 856-vs-labels.md              可读 856 与原标签逐条对照 + 双袋并排复核
│   ├── audit-report.md               25 项检查结果、封签台账、箱底同算、双袋结论
│   └── conflict-report.md            冲突移交单（旧批原段 `asn-batch-a-old.856.edi:18`）
└── logs/
    ├── build.log / render.log / verify.log
    ├── audit-result.json             机器可读全部检查与封签/箱算/冲突定位
    ├── hl-locators.json              每个 HL 的文件/行号/原文
    ├── edi-pp-tree.log               仓库 bin/edi-pp 树视图输出
    └── edi-pp-roundtrip.edi          bin/edi-pp 的 X12 回写结果
```

## 业务数据与关键数字（自洽闭环）

| 批次 | 交接批/车厢 | 源 856 控制 | 托盘 | 箱（箱码/箱底） | 袋（子号/件数） |
| --- | --- | --- | --- | --- | --- |
| 旧批 A | `HB-20261128-A` / C07 | ST `000001` | `PAL-1109-A1` | `BOX-A-204` `BX-A204-7710` **10**；`BOX-A-205` `BX-A205-7711` **8** | `BAG-A204-01` `SUB-07` 4（已核）；`BAG-A204-02` `SUB-07` 6（未核）；`BAG-A205-01` `SUB-11` 5；`BAG-A205-02` `SUB-12` 3 |
| 新批 B | `HB-20261130-B` / C09 | ST `000002` | `PAL-1109-B2` | `BOX-B-310` `BX-B310-8820` **5**（**多出的正式上级**） | `BAG-B310-01` `SUB-21` 3；`BAG-B310-02` `SUB-22` 2 |
| 合档 | 月底 `SHP-M-2611` | ST `000003` | 两托盘分支保留 | 三箱均保留到件箱底 | 6 个袋实例为 6 个独立 HL |

逐件卸车单共 23 行：`BOX-A-204=10`（4+6）、`BOX-A-205=8`（5+3）、`BOX-B-310=5`（3+2），
与源 856 箱 HL 的 `TD1*BOX*n`、原标签 `printed_bottom_qty` 三方同算一致（检查 B1/B2）。

## 封签按实际包装节点签量（沿合档 HL 父指针复核）

| 封签 | 挂载节点（合档 HL） | 覆盖 | Stupidedi 复算签量 | 父指针链要点 |
| --- | --- | --- | --- | --- |
| `SEAL-A-9001` | `BOX-A-205`（C06） | 节点总量 | **8**（5+3） | C01>C02(旧批A)>C03(PAL-A1)>C06 |
| `SEAL-A-9002` | `BOX-A-204`（C04，签在箱节点） | **只签箱内 `PC-A204-0203` 一件** | **1**（不是箱底 10） | 覆盖件在锁定袋 C05 下，仍属原箱 C04 |
| `SEAL-A-9003` | `BAG-A204-01`（C14，袋节点总量） | 整袋 | **4** | 换父后链为 C01>C09(新批B)>C10(PAL-B2)>C11(BOX-B310)>**C14** |
| `SEAL-B-9101` | `BOX-B-310`（C11，新正式箱） | 节点总量 | **5**（3+2） | C01>C09>C10>C11 |

## 双锚点复核（同一显示子号 `SUB-07`）

- **能换父的袋**：`BAG-A204-01`（原标签 `LBL-BAG-A204-01` 已核，4 件，封签 `SEAL-A-9003`）。
  出库配置 `move_allowlist` + 现场明示同一关系 `REL-XFER-01` 授权；合档中其 HL=`C14`，
  **HL02 真实父指针 = `C11`（新批多出的正式上级 `BOX-B-310`）**，带 `PARENT-POLICY=MOVED-FORMAL`、
  `MOVE-FROM=C04`、`MOVE-REL=REL-XFER-01`。封签覆盖的 4 件随袋走、不换箱。
- **编号相同却明确不准挪的袋**：`BAG-A204-02`（原标签 `LBL-BAG-A204-02` 污损未核，6 件）。
  它与上一袋**显示子号相同但袋实例码/标签码/件号集合/封签均不同**；配置 `locked_instances`
  显式 `EXPLICIT_DENY_MOVE`，合档 HL=`C05` 的 **HL02 仍 = `C04`（旧批原箱 `BOX-A-204`）**，
  不在 C11 父链下；部分封签 `SEAL-A-9002` 锚定其袋内一件。
- 复核脚本显式否决“按显示码 `SUB-07` 合并成一条 10 件共用记录”的朴素做法：
  合档中 `SUB-07` 对应 **C05、C14 两个独立 HL、两个 SE 袋码、4+6 两套件数**（检查 M3）。

## 箱底账与换父调整（不被父指针重排改写）

合档允许上级内部序号/父指针按配置重排，但到件箱底是事实账：

- `C04 BOX-A-204`：合档当前子树仅剩锁定袋 C05=6；获准移出 C14=4（`MOVE-FROM=C04`）；
  **6 + 4 = 10 = 逐件卸车单 = 源 TD1 = 原标签箱底**（检查 B3）。
- `C06 BOX-A-205`：子树 5+3=8，无移动（B4）。
- `C11 BOX-B-310`：原生子树 C12=3+C13=2=5 = 箱底/卸车单；另接纳换入 C14=4，
  合并视图子树为 9，但 `TD1*BOX*5` 与 `BOTTOM-AS-RECV=5` 保持原生箱底不变（B5）。

## 冲突 CF-62800-01（两张上层签认不能同时兑现）

- `SIG-NEW-B`（新批正式上级箱 `BOX-B-310` 段，`asn-batch-b-new.856.edi:18`）按**显示子号**
  `SUB-07` 要求“把两袋都归到本正式箱”；
- `SIG-OLD-A`（旧批箱 `BOX-A-204` 段）与出库配置锁定要求 `BAG-A204-02` 维持原父，
  且部分封签覆盖件 `PC-A204-0203` 锚定该旧段。
- 同一 HL 只能有一个 HL02 父指针，二者在 `BAG-A204-02` 上互斥。
- 按题面要求，冲突以**旧批原段**定位并移交：
  **`task-gsb1109-62800/edi/asn-batch-a-old.856.edi:18`，原文 `HL*3*2*P*1~`**
  （Stupidedi 解析行号与磁盘原文双重确认；同段挂 `TD1*BOX*10`、`REF*SN*SEAL-A-9002`、
  `REF*ZZ*SIG=SIG-OLD-A`、`REF*ZZ*CF=CF-62800-01`）。
- 合档不静默选边：按配置执行可执行的分化处置（C14 换父、C05 锁定），并在 C04/C05/C11
  写入 `CF=CF-62800-01` 标记；完整冲突单见 `reports/conflict-report.md`。

## EDI 编码约定

- 版本：ISA12 `00401`、GS08 `004010`；分隔符 `*`（元素）、`:`（组件，仅 ISA 尾）、
  `~`（段终止），每段一行。三份文件均为纯 ASCII（X12 数据元素不嵌中文；中文释义在可读报告中联接）。
- 标准限定符：`7W` 列车、`BM` 运单、`SS` 分批、`SI` 源 ASN、`08` 托盘/箱包装码、
  `LS` 原标签码、`SE` 袋实例码、`SN` 封签号。
- 互定义扩展统一用 `REF*ZZ*<KEY>=<值>`，多级用 `/`（如 `COV=PIECE/PC-A204-0203`、
  `MAP=A/3`）；**不使用** `:` `*` `~` `^` 作为载荷字符，避免与 X12 分隔符冲突。
- HL03 使用标准码 `S`（发货根）、`O`（交接批分支）、`P`（包装节点）；HL04 按是否有下属取 `1/0`。
- 源单 A/B 的 HL 序号各自从 `1` 开始（两文件都有 `HL*3*2*P*1~`，但实物不同）；
  合档重编号为 `C01..C14`，每条映射用 `ZZ=MAP=<A|B>/<源HL>` 回溯，T3 检查要求双方共享
  托盘/箱/袋/标签/交接批权威码（显示子号不参与身份）。

## 数据说明

题目运行环境的沙箱仅开放本仓库工作区，题目目录中的随题附件（若有）不可读；本包按题面给出的
全部业务规则与必须出现的关系（两批独立 HL、托盘/箱/标签码、两个交接批明示同一关系、
总量/部分封签、额外正式上级、同子号双袋、出库换父配置、箱底同算、双上层签认冲突）
构建了一套数字完全闭合、可被 Stupidedi 独立复算的现场记录数据集；所有结论均由
`scripts/verify_with_stupidedi.rb` 从 EDI 解析结果与 `evidence/` 记录交叉验证，
可重复执行、可审计。

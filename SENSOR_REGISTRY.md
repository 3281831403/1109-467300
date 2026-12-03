# 旧传感器 BER 条目重新登记工具（GSB1109-PERSONAL-59430）

本目录在 python-asn1 3.3.0 快照上新增了一个**边界保持、单遍顺读、按签证裁定**的
BER 重新登记器 `sensor_registry/`，以及一套把题面全部边界情形固化下来的 canonical
柜包 `examples/sensor-cabinet/`（含原卷 `cabinet.ber`、交接单 `HANDOVER.md`、
板版规格 `boards/`、机器清单 `package.json`、出件 `report.md` / `report.json`）。

## 运行

```bash
# 1) 构建 canonical 柜包并生成出件（写入 examples/sensor-cabinet/）
.venv/bin/python -m sensor_registry demo

# 2) 分析任意交接包目录（含 package.json 与原卷），产出 report.json / report.md
.venv/bin/python -m sensor_registry analyze examples/sensor-cabinet

# 3) 只打印 python-asn1 原读取边界树（核对标签窗口/ EOC 位置）
.venv/bin/python -m sensor_registry inspect examples/sensor-cabinet/cabinet.ber

# 4) 测试（215 项全绿，其中本任务新增 16 项）
.venv/bin/python -m pytest tests/test_sensor_registry.py -q
.venv/bin/python -m pytest tests -q
```

也可用根目录启动器：`.venv/bin/python reregister_sensors.py demo`。

## 出件结论（canonical 柜，与题面逐条对应）

| 箱 | 交接单允许版 | 裁定 | 关键原标签窗口（原卷绝对偏移 `[start,end)`） | 该版对象号 → 登记项 |
|---|---|---|---|---|
| `BOX-A-SIGNED-SECOND` | OID / INTEGER | **采用 `OID_IMPLICIT`**：箱尾版控只签 seq=2=`1.3.6.11`，与第二条 `87 03 2b 06 0b` 的 OID 解释逐弧相等；一箱同版，传播到第一条 | seq1 `[9,14)`=`87032b0601`；seq2 `[33,38)`=`87032b060b`；签证值 `[61,66)`=`06032b060b`；内层 EOC `[52,54)`，箱尾 EOC `[66,68)` | seq1 `1.3.6.1` → `REG-OLD-SENSOR-1.3.6.1`（最长前缀，覆盖较短的 `1.3.6`）；seq2 `1.3.6.11` → `REG-OLD-SENSOR-1.3.6.11` |
| `BOX-B-UNSIGNED-DUAL` | OID / INTEGER | **箱版待证**：无该签证，两版都仍可读；**不按登记命中数选版**，两条各保留两种真实解释 | seq1 `[77,82)`=`87032b0601`；seq2 `[101,106)`=`87032b060b` | OID：`1.3.6.1`→`REG-OLD-SENSOR-1.3.6.1`、`1.3.6.11`→`REG-OLD-SENSOR-1.3.6.11`；整数：`2819585`/`2819595` → `REG-INT-LEGACY-28195`（十进制号段前缀 `28195`）。状态均为 `pending_dual_interpretation` |
| `BOX-C-CONFLICT-VISA` | OID / INTEGER | 明确版控仍确定箱版为 `OID_IMPLICIT`；但追加 `[13]` 签证与末尾明确版控在 seq=2 上冲突，该条登记**挂起**；seq=1 正常登记 | 争议原标签真实范围 seq2 `[157,162)`=`87032b060b`；明确版控来源 `context:12` 值窗口 `[195,200)`=`06032b060b`（签 `1.3.6.11`，容器 `[178,200)`）；追加签证来源 `context:13` 值窗口 `[207,212)`=`06032b0663`（签 `1.3.6.99`，容器 `[200,212)`） | seq1 `1.3.6.1` → 已登记；seq2 报告两个候选与冲突来源，状态 `conflict_held` |
| `BOX-D-MULTIBYTE-OID` | OID / INTEGER | **采用 `OID_IMPLICIT`**：尾版控（不定长 `[12]`）签同一多字节首弧 OID | 共享窗口 `[223,229)` 负载 `81280601`；签证值 `[252,258)`=`060481280601` | 真弧序列 `2.88.6.1`（首两弧 2·88 合成 168，base-128 头 `81 28`，由 python-asn1 OID 解码器得出）→ 最长前缀 `REG-LONGARC-2.88.6.1`（压过 `2.88.6`） |
| `BOX-E-PLAIN-INTEGER` | OID / INTEGER | **采用 `INTEGER`**：箱尾以通用 INTEGER 签 seq=1=`42`，与 `87 01 2a` 的整数解释相等（同一窗口 OID 解释为 `1.2`，但签证类型不符） | 共享窗口 `[271,274)`=`87012a`；签证值 `[297,300)`=`02012a` | 整数对象号 `42` → `REG-INT-0042`（精确数值）；OID 备选 `1.2` 无模板前缀命中 |

汇总：5 箱（确认 4 / 待证 1），8 条记录（已登记 5 / 待核 2 / 冲突挂起 1），冲突签证 1 组，异常 0。
每个记录的正文窗口（`04` OCTET STRING，如 `BODY-A1-0001` … `BODY-E1-0030`）
都由纯结构遍历保留，早期猜错板版不会丢正文或丢兄弟记录。

## 题面要求 → 实现与验证

- **用 python-asn1 原读取边界核登记/待证**：`sensor_registry/boundary.py` 的
  `BoundaryWalker` 直接驱动 `asn1.core.Decoder._decode_tag/_decode_length/_read_bytes`，
  记录 tag/length/content/TLV/EOC 的绝对半开区间；`tests/test_sensor_registry.py`
  的 `test_walker_reuses_python_asn1_tag_boundaries`、
  `test_boundary_tree_matches_python_asn1_full_decode` 核对与库自身解码一致、
  每个共享窗口都能被 `Decoder.read()` 解出 `context:7`。
- **同一自有/上下文标签两种语义**：`sensor_registry/analyzer.py` 对同一原始内容窗口
  并行做 OID 弧序列（`oidcodec.decode_oid_arcs` 复用
  `Decoder._decode_object_identifier`）与 BER 整数（`asn1.core.to_int_2c`）解释，
  两套结果都进 `readings`。
- **一箱同版、交接单限定候选**：`manifest.py` 的 `boxes[].allowed_versions` 与
  `board_versions` 驱动；签证命中某版即整箱采用并传播到全部记录
  （`test_box_a_second_signature_adjudicates_whole_box_as_oid`）。
- **版控只覆盖部分序号、按已签条件裁定**：`analyzer._extract_attestations` 解析
  箱尾 `[12]`/`[13]` 签证 `SEQUENCE{seq, OID|INTEGER}`；A 箱只签第二条即定全箱。
- **无签证不得自选**：B 箱两解并存；
  `test_engine_never_selects_version_by_registration_hit_count` 专门构造
  OID 命中远多于整数的包，断言仍为 `version_ambiguous_pending`。
- **登记前缀模板生效、最长弧前缀居先**：`_match_registration` 只查所采用版本
  `template` 的表，`longest_oid_prefix` 取最长覆盖前缀
  （`test_longest_valid_arc_prefix_wins_and_is_template_scoped`、D 箱断言选
  `2.88.6.1` 而非 `2.88.6`）。
- **冲突签证三要素**：`ConflictReport` 带 `original_seq`、争议原标签
  `disputed_tag_window`（真实字节范围，测试断言 `[157,162)` 切片为 `87032b060b`）、
  以及每个来源的 role/source_path/容器与值窗口/原始 hex
  （`test_box_c_conflict_reports_original_seq_true_range_sources`）；
  邻箱 A/D/E 与 C 的 seq1 照常登记（`test_neighbour_boxes_continue_to_register_despite_conflict`）。
- **未知长度外层 + 版控位置**：walker 递归处理 indefinite 与 EOC，报告记录
  内层 EOC 之后、箱尾 EOC 之前到达的版控窗口（A 箱 `[52,54)` 内层 EOC →
  VC `[54,66)` → 外层 EOC `[66,68)`；D 箱版控自身也是不定长）。
- **多字节首弧 OID 与普通数值、正文不丢**：D/E 箱测试 +
  `test_all_record_bodies_survive`。
- **交接器只从头顺取一次、不重写 BER**：`test_reader_consumes_roll_once_sequentially_without_seek`
  用计数流断言 `seek` 0 次且读取字节数恰为整卷；分析路径只对原卷做一次
  `read_bytes` + 一遍遍历；双重解释只在内存里对内容窗口调用库解码器，
  从不编码/改写原卷（`builder.py` 的编码仅用于生成 canonical 夹具）。
- **出件字段齐全、可缓留待核**：`report.json`/`report.md` 逐箱给出裁定版、
  每个 `context:7` 原标签窗口、该版对象号、登记项与状态；`pending_dual_interpretation`、
  `conflict_held`、`registered_prefix_missing` 显式留待核。

## 接入真实交接包

真实题包（原卷、交接单、板版说明、前缀登记册）位于本题控制目录、不在本代理
沙箱可读范围内；工具按数据驱动设计，接入时只需在任意目录放一个 `package.json`
（schema 见 `examples/sensor-cabinet/package.json`，字段说明见
`sensor_registry/manifest.py` 顶部 docstring）：

1. 用 `.venv/bin/python -m sensor_registry inspect <原卷.ber>` 看真实标签窗口，
   把箱外层、内层记录容器、记录 SEQUENCE、序号字段、共享标签、正文字段、
   版控/签证标签的 `class/number/constructed` 填入 `grammar`；
2. 在 `board_versions` 登记交接单列出的两（几）个板版：共享标签选择器、
   `content_kind`（`oid`/`integer`）、登记模板名、版控签证值类型、
   `spec_path`（各板版路径）；
3. 在 `boxes` 按原卷顺序列出每箱 `box_id` 与 `allowed_versions`；
4. 在 `registration` 按模板写入弧前缀（`prefix`）或数值登记
   （`numeric_exact` / `decimal_prefix`）；
5. 运行 `.venv/bin/python -m sensor_registry analyze <包目录> --out <出件目录>`，
   得到与 canonical 同构的 `report.json` / `report.md`；冲突会进入顶层
   `conflicts`，清单不一致等进入 `anomalies`（CLI 以退出码 2 提示清单问题）。

也可把 `sensor_registry.analyze_roll(roll_bytes, package)` 作为库直接调用，
或用 `BoundaryWalker` 自行驱动边界树做更细的核对。

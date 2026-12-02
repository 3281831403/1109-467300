# 温度卡随单导出（TTP temperature-card export）

本目录实现题目要求的「一次导出」：从 TTP 验收大模板 `master/root_acceptance.txt` 中
选出温度卡组 `temperature_card`，把它真正依赖的静态 `<vars>` 与 `<lookup>` 展开成
**一个无外部目录依赖、可被外包厂用本机相同 TTP 普通 `parse` 独立解析**的模板；
导出前按 `approval_list.json` 逐条核对获准声明，缺许可即明确拒绝并报告温度卡内的
具体使用位置；遇到无法随模板文本交付的外部自定义宏时，指出精确位置与缺口。

本工具只使用 Python 标准库（`exporter.py`），不修改 `ttp/` 包任何源码；
正确性由 `verify_delivery.py` 与 `test/pytest/test_temperature_card_export.py`
用真实 TTP 运行结果做等价性证明。

## 结论速览

- 可转交交件：`delivery/standalone/temperature_card_export.txt`
  （放在与原模板目录 `master/` 完全分离的 `delivery/standalone/` 下，
  同目录 `originals/` 放两种探头的新到原件副本）。
- 两种探头（编码 `1`=PT100、编码 `2`=K 型热电偶）用普通 `ttp(...).parse()`
  解析导出件的结果，与原大模板读取 `temperature_card_sub` 命名空间的结果
  **逐字段相等**，证据见 `reports/parity_results.json`。
- 从获准表删掉仍被温度卡正式引用的 `master/temperature_card_sub.txt#lookup[map]`
  后，导出返回 `rejected_unapproved`（CLI 退出码 2），报告给出使用行：
  组 `temperature_card` 行 `探头编码 {{ probe_code | lookup("map", add_field="probe_model") }}`；
  证据 `reports/rejection_lookup_report.json`、`reports/approval_without_lookup.json`。
  删掉 vars 声明同样被拒，见 `reports/rejection_vars_report.json`。
- 外部自定义宏 `probe_decoder` 用例被拦为 `blocked_external_dependency`，
  定位到 `macro_case/root_external_macro.txt` 温度卡组的
  `探头解码 {{ decoded_code | probe_decoder }}`，见 `reports/macro_report.json`。
- 端到端自检：`reports/verification_summary.json`（13/13 通过）；
  pytest：`test/pytest/test_temperature_card_export.py`（9 项通过）。

## 目录结构

```
temperature_card_export/
├── exporter.py                 # 导出工具：展开 extend、闭包分析、许可门禁、生成自包含模板、CLI
├── verify_delivery.py          # 端到端验收：等价比对 + 拒绝演示 + 宏限制 + 两个错误反例
├── factory_parse.py            # 外包厂侧示例：用普通 TTP 解析新到原件
├── approval_list.json          # 随单获准表（5 条温度卡必需声明）
├── README.md
├── master/                     # 现场验收大模板树（原目录，不随单发）
│   ├── root_acceptance.txt     # 根模板：root_meta vars + 两个具名子模板 extend
│   ├── temperature_card_sub.txt# 温度子模板：vars[temperature_card_meta]、lookup map（探头编码）、
│   │                            #   group temperature_card（内含嵌套 extend 引入 probe_calibration）
│   ├── cabinet_archive_sub.txt # 机柜子模板：同名 lookup map（机柜归档柜位），仅供机柜卡
│   └── probe_parts.txt         # 嵌套 extend 目标：probe_calibration（被 groups 选中）
│                               #   与 probe_accessory（未被选中，不得进入交件）
├── originals/                  # 新到原件：两种探头 + 机柜样例
│   ├── probe_type_1_pt100.txt
│   ├── probe_type_2_ktype.txt
│   └── cabinet_archive.txt
├── macro_case/                 # 外部自定义宏依赖演示件
│   ├── root_external_macro.txt
│   ├── macro_probe_sample.txt
│   └── approval_macro.json     # 静态声明全放行（["*"]），用于证明拦截原因是宏而非许可
├── delivery/standalone/        # ★ 可转交位置：只有导出模板 + 两份探头原件副本，没有 master/
│   ├── temperature_card_export.txt
│   └── originals/
└── reports/                    # 所有机器生成的报告与反例产物
```

## 场景中的关键陷阱（已被工具处理并由反例复现）

1. **两个子模板各有一个叫 `map` 的 lookup，含义不同。**
   原大模板通过两个**具名 `<template name="...">` 子文档**导入，TTP 为每个具名模板
   建立独立模板对象与 `lookups` 命名空间：温度命名空间的 `map` 是
   `{"1": "PT100 铂电阻(A级)", "2": "K型热电偶", ...}`，机柜命名空间的 `map` 是
   `{"1": "ARCHIVE-RACK-01", "2": "ARCHIVE-RACK-02", ...}`。
   若导出方按裸名字把两张表当成同一张表（或把两份 `<lookup name="map">` 平铺进
   同一模板，后声明覆盖先声明），温度卡仍能跑，但编码 `1/2` 会被认成
   `ARCHIVE-RACK-01/02`。反例产物 `reports/trap_demo/naive_name_collision.txt`
   与 `reports/trap_demo/trap_name_collision.json` 复现了这一错误结果。
   正确导出只取温度命名空间解析到的那张 `map`，并在交件中改名为
   `temperature_card_map`、同步改写组内行引用，从产物层面彻底消除同名冲突
   （报告 `same_name_tables` 记录了两张同名表的来源与裁决）。
2. **根上一整份 vars 不能全发。** 根模板的 `<vars name="root_meta">` 含
   `site_name / acceptance_batch / outsource_contact / internal_ticket`，
   温度卡并不引用它们；整包发送会把不在批准名单的字段随结果带出。
   反例 `reports/trap_demo/naive_all_root_vars.txt` 解析结果含完整 `root_meta`
   （见 `trap_root_vars_leak.json`）；正式交件只含温度卡实际引用的
   `<vars name="temperature_card_meta">`，导出结果顶层只有
   `temperature_card` 与 `temperature_card_meta` 两个段。
3. **嵌套 extend 只引入允许放在组下的子组。** 温度组内
   `<extend template="./probe_parts.txt" groups="probe_calibration"/>`
   按 TTP 嵌套规则只装入 `probe_calibration`；同文件的 `probe_accessory`
   被 `groups` 名过滤排除，导出文本与解析结果中均不出现。

## 声明 ID 与获准表

工具为每个进入交件闭包的声明生成稳定 ID（路径相对 `--base-dir`，默认是本目录）：

- 组段：`master/temperature_card_sub.txt#group[temperature_card]`、
  `...#group[probe_detail]`、`master/probe_parts.txt#group[probe_calibration]`
- 静态变量块：`master/temperature_card_sub.txt#vars[temperature_card_meta]`
- lookup 表：`master/temperature_card_sub.txt#lookup[map]`
  （ID 带源文件，因此两个同名 `map` 不会混淆）

`approval_list.json` 的 `granted` 列出全部 5 条；匹配支持精确 ID 与
`fnmatch` 通配（例如 `master/probe_parts.txt#group[*]` 或 `"*"`）。
闭包分析覆盖：模板行 `{{ ... }}` 管道链中的 `lookup/rlookup/gpvlookup`
（取首参表名，支持点路径首段）、`set("var_key")` 与 `chain("var")`/组
`chain="..."` 对 `<vars>` 键的引用并递归展开链内容、未知组属性函数、
`<extend macro="...">` 与管道中的自定义函数名（对照 TTP 内置注册表与
字符串方法集合）。每条引用都记录 `UsageSite`：所属组路径、原始模板行、
表达式、引用名与源文件。

## 运行方式

在仓库根目录使用项目虚拟环境：

```bash
# 1) 一键端到端验收（重新生成交件、报告、拒绝演示、宏演示、反例）
.venv/bin/python temperature_card_export/verify_delivery.py

# 2) 只跑 pytest 覆盖
.venv/bin/python -m pytest test/pytest/test_temperature_card_export.py -v

# 3) 单独执行导出 CLI
.venv/bin/python temperature_card_export/exporter.py export \
  --root temperature_card_export/master/root_acceptance.txt \
  --group temperature_card \
  --approval temperature_card_export/approval_list.json \
  --out temperature_card_export/delivery/standalone/temperature_card_export.txt \
  --report temperature_card_export/reports/export_report.json \
  --base-dir temperature_card_export
# 成功退出码 0；许可/选择/外部依赖拒绝退出码 2，并在报告 JSON 中给出 status 与明细

# 4) 外包厂侧普通解析（只需安装相同版本 TTP）
.venv/bin/python temperature_card_export/factory_parse.py \
  --template temperature_card_export/delivery/standalone/temperature_card_export.txt \
  --data temperature_card_export/delivery/standalone/originals/probe_type_1_pt100.txt
```

作为库调用：

```python
import sys
sys.path.insert(0, "temperature_card_export")
import exporter
report = exporter.run_export(
    root_template="temperature_card_export/master/root_acceptance.txt",
    group_name="temperature_card",
    approval_path="temperature_card_export/approval_list.json",
    out_path="temperature_card_export/delivery/standalone/temperature_card_export.txt",
    report_path="temperature_card_export/reports/export_report.json",
    base_dir="temperature_card_export",
)
print(report["status"], report["summary_zh"])
```

## 拒绝与无法独立交付的情形

- `rejected_unapproved`：闭包所需声明不在获准表。报告 `rejections[].usage_sites`
  逐项给出温度卡何处（组 + 行 + 表达式）正式引用它；此时不写交件文件。
  演示：删除 lookup 授权（`reports/approval_without_lookup.json`）或
  vars 授权（`reports/approval_without_vars.json`）后重跑，均被拒绝。
- `blocked_unselectable`：目标组不存在、extend 目标整段加载失败或过滤后
  无可用段；报告列出当前所有可用组。
- `blocked_external_dependency`：温度卡依赖 TTP 内置之外的自定义 match/group
  函数、外部注册宏或运行时注入的 lookup/vars。这类依赖是现场 Python 代码
  （例如 `macro_case` 的 `probe_decoder`，需
  `ttp().add_function(probe_decoder, scope="match", name="probe_decoder")`
  先注册再载模板，`reports/macro_registered_result.json` 证明注册后才能得到
  `decoded_code=DECODED-1`），**不属于模板文本，无法用本导出办法随单独立交**；
  需要把函数源码与注册方式作为单独代码件交付，或把模板改写为仅用 TTP 内置函数。
  模板内联 `<macro>` 块定义的宏属于模板内容，工具会把它作为 `macro` 声明纳入
  闭包与许可门禁并随交件展开。

## 等价性验证方法

`verify_delivery.py` 对每个探头做两路比对：

- 原模板路：`cwd=master/` 下 `ttp(template="root_acceptance.txt", data=<原件文本>)`，
  取命名空间对象 `temperature_card_sub` 的 `results[0]`（这就是「原模板读取该组」）。
- 交件路：在 `delivery/standalone/` 干净位置用
  `ttp(template=<绝对路径导出件>, data=<同目录原件副本绝对路径>)` 普通解析，
  取唯一模板对象的 `results[0]`。

两路结果字典完全相等（含 `temperature_card` 嵌套 `probe_detail.probe_calibration`、
lookup 附加字段 `probe_model`、`set` 注入字段与 `temperature_card_meta` 结果段），
两种探头分别得到 `PT100 铂电阻(A级)` 与 `K型热电偶`。

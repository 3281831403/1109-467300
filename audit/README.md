# 合成研究采集稽核底账（Collection Audit）

本目录是一个**只读**的 ODM 研究数据稽核工具，回答一个具体问题：

> 某张表/某个栏在**当时采集**时到底能不能填？在所有补更都回放完的**当前预览**里再打开又会怎样？

它不修改任何来源 ODM 文件；所有结论都来自 odmlib 加载后的研究数据对象
（`StudyEventData`/`FormData`/`ItemGroupData`/`ItemData`、`AuditRecord`、
`Signature`）与元数据（`ConditionDef`、`CollectionExceptionConditionOID`）。

## 模块结构

- `audit/engine.py` — 回放引擎。按 `PriorFileOID` 链（无链则按
  `CreationDateTime`）排序 ODM 记录，重放 `Insert/Update/Upsert/Remove/Context`
  事务，维护访视/表/组/栏的当前状态与完整历史台账，并产出双视角判断。
- `audit/fixture.py` — 确定性的合成研究，生成一份 Snapshot + 四份
  Transactional ODM（共五份，均通过 ODM 1.3.2 官方 XSD 校验）。
- `audit/report.py` — 把 `Reconstruction` 渲染成 CSV 底账与中文 Markdown。
- `scripts/collection_audit.py` — 命令行入口。
- `tests/test_collection_audit.py` — 18 项单元/场景测试。

## 两个视角与证据

每条 `AuditFinding` 同时给出：

- `as_entered_status`：以表/访视的签名或关闭时间为参照时点，用当时的控制值
  回算 `ConditionDef` 的结果（true 表示按 `CollectionExceptionConditionOID`
  跳过，即不显示）。
- `current_status`：用回放完整条链后的当前控制值回算，等于现在重新打开会看到的状态。
- `evidence`：每个判断都附带
  - `definition`：条件 OID、名称与 `FormalExpression` 的两次求值；
  - `action`：控制栏与目标栏的 `ItemData` 增改、`AuditRecord`（含
    `ReasonForChange`）、表存在性、访视签名/关闭动作；
  - `publication`：每份已发布 ODM 记录在其发布时点对该条件的回算结果。

无法求值的表达式方言或缺失的控制值一律标记为 `unprovable`，引擎不会猜测。

## 合成研究的三个场景

1. **YES 打开第二张表 → 关闭 → 前置更正为 NO**
   - 当时：`IT.PREQUYN='YES'`，条件为 false，第二张表与已填栏判定为
     `displayable`，已填项合格；
   - 当前：控制值变为 `NO`，预览为 `hidden`；关闭后的补写值在目标栏的
     动作台账里以 `Update` 留痕，但不会让它在当前预览中重新出现。
2. **先关访视并签署中止决定，状态行晚到**
   - 该访视从未出现过第二张表的 `FormData` 节点；晚到的 `YES` 让当前条件
     成立，但回看时该表进入 `unprovable` 行，**不允许凭空生成**。
   - 中止决定的 `Signature` 锚定参照时点；无法证明表逐份发布记录列出条件回算。
3. **另一回访视复用相同表号与组重复键**
   - 以 `(SubjectKey, StudyEventOID, StudyEventRepeatKey, FormOID,
     FormRepeatKey, ...)` 全路径区分访视，第三回访视的条目与第一回互不串账。

## 用法

合成演示（生成 ODM 链并出底账）：

```bash
python scripts/collection_audit.py --build-synthetic --output-dir audit_out
```

对真实 ODM 1.3.2 XML 链做只读稽核（顺序由 `PriorFileOID` 自动校正）：

```bash
python scripts/collection_audit.py --odm f1.xml f2.xml f3.xml --output-dir audit_out
```

输出：

- `odm/*.xml`（仅 `--build-synthetic`）— 合成研究的五份 ODM；
- `ledgers/collection_audit_findings.csv` — 双视角稽核明细；
- `ledgers/collection_audit_unprovable.csv` — 无法证明是否显示过的表；
- `ledgers/collection_audit_unprovable_by_publication.csv` — 无法证明表在每份
  已发布状态下对实际访视的条件回算；
- `ledgers/collection_audit_published_states.csv` — 发布记录链；
- `collection_audit_report.md` — 中文汇总报告。

## 支持的条件方言

`FormalExpression` 支持扁平的 `IT.OID == 'literal'`、`!= 'literal'`，以及单层
`and`/`or` 连接。超出该方言（混合优先级、其他运算符等）返回 `unprovable`，
避免对未实现的语义下结论。

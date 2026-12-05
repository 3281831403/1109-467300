# 跨版本交割字段索引（settlement_index）

旧索引把重复组的**数组下标**当成柜/批的身份，供应商调整成员顺序后，柜 A 的
交割被错误指到柜 B。本包用 `pyfixmsg` 解析真实重复组关系，按**内容身份**
（柜号、证书、批码等语义标签）重建索引，并在严格审批约束下求解两笔交割共用的
跨版本查询。

## 题面术语到实现的映射

| 题面术语 | 实现 |
| --- | --- |
| 纸带（FIX 报文） | `scenario.build_wire_lines()`，经 `Codec.serialise` 生成、`CanonicalTape` 再解析 |
| 实组关系 | `pyfixmsg` 展开的 `RepeatingGroup`，见 `tape.py` 的柜/LOT 嵌套 |
| 正式原路径 / 待核候选 | `Approval(status=official/candidate)` |
| 当前 / 父组 / 同外层关联组读取 | `SCOPE_SELF / SCOPE_PARENT / SCOPE_RELATED` |
| 批准标签的等值合取 | `Predicate` + `Query`，仅 `=`、仅 AND |
| 工单有限值 | `WorkOrder`，条件取值必须在有限集合内 |
| 禁用条件（版本号/物理组号/下标/当前顺序） | `tags.py` 中 `queryable=False`，由 `validate_predicate` 拒绝 |
| 关联组同成员满足 | `query._related_matches`，整组谓词落在同一实际成员 |
| 所有版本共用同一组条件 | 一个 `Query` 对该笔的全部版本重放；新标签不得锚定跨版查询 |
| 每版并行唯一查回 | `evaluate` 要求每个版本恰好命中目标一条物理明细 |
| 密封标签解封一次、两查询共用只付一次 | 计价按原始标签去重，见 `PriceList.recompute` |
| 共同总价最低、同价比限定数 | `Planner.plan` 以 `(总价, 限定数)` 联合排序 |
| 证据争用 / 授权不足 | `EVIDENCE_CONTENTION / AUTHORIZATION_GAP`，附误抓的合法交割路径 |

## 场景与最优解

- D1（official，柜 A，两条 LOT）、D2（candidate，柜 B，含 LOT）。
- 旧版各按一种批码（X1 / X2）解释；新版补证只有 C-A1 与 C-B1 共享父证 P-COM。
- 新版供应商交换柜顺序，正是旧下标索引误抓的根因。
- 便宜单条件 `BatchCode=X2` 在新版同时命中 C-B1/C-B2；单 `LotSeal=zcommon`
  跨两笔撞同一条；柜封条路线要额外开 S-A、S-B 两个原标签。
- 最优联合查询（总价 16，限定数 4）：
  - D1：`BatchCode(self)=X1 AND LotSeal(self)=zcommon`
  - D2：`BatchCode(self)=X2 AND LotSeal(self)=zcommon`
  - 共享密封原标签 `Z-common` 只解封、计费一次（8）。

## 运行

```bash
.venv/bin/python run_solution.py
.venv/bin/pytest tests/test_settlement_index.py -q
```

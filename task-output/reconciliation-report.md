# 标识编号 APISpec 合同对账报告

- 题目：GSB1109-PERSONAL-59508
- 生成时间（UTC）：2026-12-04T20:17:47.838665+00:00
- 处理范围：工单明确给出的无标志 ASCII 字母、数字、短横字符集正则；其余构造单列待核
- 原入口语义：Marshmallow `Regexp` 使用 `re.match`（串首匹配，尾部是否受限看每条表达式自身锚点）；`Length` 做长度判断；实单上限 80 字节（本字符集下字符数=字节数）
- 外地合同语义：单个 `pattern` 整串匹配，仅用字符类、分支、分组、普通次数；不使用前后查找、反向引用、allOf

## 结论摘要

| 列 | 合并后的整串 pattern | minLength | maxLength | 逐条对账 | 互斥/待核 |
|---|---|---|---|---|---|
| `ticket_identifier_ab_cd` | `AB[13579][0-9]` | — | 80 | 一致 ✅ | 无 |
| `suffix_prefix_pair_alpha` | `[A-Z]{2}[0-9]{3}.*` | — | 80 | 一致 ✅ | 无 |
| `suffix_prefix_pair_hyphen` | `AB-[0-9]{4}.*` | — | 80 | 一致 ✅ | 无 |
| `conflict_demo_mutually_exclusive` | `（未产出 pattern）` | — | 80 | 无解（互斥） | 互斥 |
| `review_demo_unsupported_lookahead` | `AB[0-9].*` | — | 80 | 子集一致，待核 | 待核 1 项 |

## 列 `ticket_identifier_ab_cd` (work_order_verbatim)

工单明示列：两条 Regexp 与长度范围

原表达式：
- #1 `AB[0-9]{1,3}`
- #2 `A[BCD][13579][0-9]$`
长度范围：min=未声明, max=80（字节上限 80）

生成的 APISpec 属性：

```json
{
  "type": "string",
  "maxLength": 80,
  "pattern": "AB[13579][0-9]"
}
```

工单向量逐条对账（原入口 = 全部 Regexp + Length；合同 = 整串 pattern + 长度关键字）：

| 号码 | 每条原表达式命中 | 原入口总判定 | 新合同整串判定 | 预期 | 结果 |
|---|---|---|---|---|---|
| `AB10` | `AB[0-9]{1,3}`✓<br>`A[BCD][13579][0-9]$`✓ | 过 | 收 | 过 | ✅ |
| `AB20` | `AB[0-9]{1,3}`✓<br>`A[BCD][13579][0-9]$`✗ | 拒 | 拒 | 拒 | ✅ |
| `AC14` | `AB[0-9]{1,3}`✗<br>`A[BCD][13579][0-9]$`✓ | 拒 | 拒 | 拒 | ✅ |
| `AB14` | `AB[0-9]{1,3}`✓<br>`A[BCD][13579][0-9]$`✓ | 过 | 收 | 过 | ✅ |
| `AB30` | `AB[0-9]{1,3}`✓<br>`A[BCD][13579][0-9]$`✓ | 过 | 收 | 过 | ✅ |
| `AB00` | `AB[0-9]{1,3}`✓<br>`A[BCD][13579][0-9]$`✗ | 拒 | 拒 | 拒 | ✅ |

> 说明：`AB20` 只命中第一条 `AB[0-9]{1,3}`，`AC14` 只命中第二条 `A[BCD][13579][0-9]$`；原入口为合取，二者整体都应被拒，新合同 `AB[13579][0-9]` 同样拒绝。`AB10` 两条均命中，新合同收。

全量差分核对：语料 54486 条（工单向量 + 字母数字短横字母表长度 0–4 穷尽 + 随机至 80 字节 + 81 字节边界），实际比对 54486 条；真正的合并不一致 0 条。

反枚举检查：合并 pattern 长度 14 字符，含顶层分支=False；未把号码枚举成一串合同。

80 字节上限检查：`maxLength=80` ≤ 80 → 通过。

对账结论：原入口的各条 Regexp 校验与长度判断，和新合同的整串 pattern + 长度关键字逐条一致。

## 列 `suffix_prefix_pair_alpha` (suffix_self_check)

同型自检：两条均从头命中且允许后缀（字母+数字前缀）

原表达式：
- #1 `[A-Z]{2}[0-9]{3}`
- #2 `[A-Z]{2}[0-9]{2}`
长度范围：min=未声明, max=80（字节上限 80）

生成的 APISpec 属性：

```json
{
  "type": "string",
  "maxLength": 80,
  "pattern": "[A-Z]{2}[0-9]{3}.*"
}
```

工单向量逐条对账（原入口 = 全部 Regexp + Length；合同 = 整串 pattern + 长度关键字）：

| 号码 | 每条原表达式命中 | 原入口总判定 | 新合同整串判定 | 预期 | 结果 |
|---|---|---|---|---|---|
| `AB123` | `[A-Z]{2}[0-9]{3}`✓<br>`[A-Z]{2}[0-9]{2}`✓ | 过 | 收 | 过 | ✅ |
| `AB123-BATCH7` | `[A-Z]{2}[0-9]{3}`✓<br>`[A-Z]{2}[0-9]{2}`✓ | 过 | 收 | 过 | ✅ |
| `AB123456` | `[A-Z]{2}[0-9]{3}`✓<br>`[A-Z]{2}[0-9]{2}`✓ | 过 | 收 | 过 | ✅ |
| `AB12` | `[A-Z]{2}[0-9]{3}`✗<br>`[A-Z]{2}[0-9]{2}`✓ | 拒 | 拒 | 拒 | ✅ |

全量差分核对：语料 54489 条（工单向量 + 字母数字短横字母表长度 0–4 穷尽 + 随机至 80 字节 + 81 字节边界），实际比对 54489 条；真正的合并不一致 0 条。

反枚举检查：合并 pattern 长度 18 字符，含顶层分支=False；未把号码枚举成一串合同。

80 字节上限检查：`maxLength=80` ≤ 80 → 通过。

对账结论：原入口的各条 Regexp 校验与长度判断，和新合同的整串 pattern + 长度关键字逐条一致。

## 列 `suffix_prefix_pair_hyphen` (suffix_self_check)

同型自检：两条均从头命中且允许后缀（短横前缀）

原表达式：
- #1 `AB-[0-9]{4}`
- #2 `[A-Z]{2}-[0-9]{4}`
长度范围：min=未声明, max=80（字节上限 80）

生成的 APISpec 属性：

```json
{
  "type": "string",
  "maxLength": 80,
  "pattern": "AB-[0-9]{4}.*"
}
```

工单向量逐条对账（原入口 = 全部 Regexp + Length；合同 = 整串 pattern + 长度关键字）：

| 号码 | 每条原表达式命中 | 原入口总判定 | 新合同整串判定 | 预期 | 结果 |
|---|---|---|---|---|---|
| `AB-1234` | `AB-[0-9]{4}`✓<br>`[A-Z]{2}-[0-9]{4}`✓ | 过 | 收 | 过 | ✅ |
| `AB-1234-X2026` | `AB-[0-9]{4}`✓<br>`[A-Z]{2}-[0-9]{4}`✓ | 过 | 收 | 过 | ✅ |
| `AB-9999-extra` | `AB-[0-9]{4}`✓<br>`[A-Z]{2}-[0-9]{4}`✓ | 过 | 收 | 过 | ✅ |
| `AC-1234` | `AB-[0-9]{4}`✗<br>`[A-Z]{2}-[0-9]{4}`✓ | 拒 | 拒 | 拒 | ✅ |

全量差分核对：语料 54490 条（工单向量 + 字母数字短横字母表长度 0–4 穷尽 + 随机至 80 字节 + 81 字节边界），实际比对 54490 条；真正的合并不一致 0 条。

反枚举检查：合并 pattern 长度 13 字符，含顶层分支=False；未把号码枚举成一串合同。

80 字节上限检查：`maxLength=80` ≤ 80 → 通过。

对账结论：原入口的各条 Regexp 校验与长度判断，和新合同的整串 pattern + 长度关键字逐条一致。

## 列 `conflict_demo_mutually_exclusive` (diagnostic_conflict)

机制演示：两条定长、字符集互斥的表达式

原表达式：
- #1 `[0-9]{3}$`
- #2 `[A-Z]{3}$`
长度范围：min=未声明, max=80（字节上限 80）

生成的 APISpec 属性：

```json
{
  "type": "string",
  "maxLength": 80
}
```

全量差分核对：语料 54486 条（工单向量 + 字母数字短横字母表长度 0–4 穷尽 + 随机至 80 字节 + 81 字节边界），实际比对 0 条；真正的合并不一致 0 条。

80 字节上限检查：`maxLength=80` ≤ 80 → 通过。

**互斥限制（组合无解）：**
- 表达式索引 [0, 1]：`[0-9]{3}$`、`[A-Z]{3}$` —— the two expressions cannot match the same string under the original start-anchored entry
- 表达式索引 [0, 1]：`[0-9]{3}$`、`[A-Z]{3}$` —— the full combination is unsatisfiable; the pairwise conflicts above identify the incompatible constraints

生成器告警：
- `UserWarning`: The regex validators on String are mutually exclusive: no string satisfies the combined checks (validators [0, 1]: [0-9]{3}$, [A-Z]{3}$; validators [0, 1]: [0-9]{3}$, [A-Z]{3}$). No 'pattern' is emitted in the spec; resolve the conflicting constraints or review the combination manually.

对账结论：组合无解：已标清互斥的真实限制，合同不产出 pattern，需业务侧裁决或改写表达式。

## 列 `review_demo_unsupported_lookahead` (diagnostic_review)

机制演示：含设备不支持的前后查找，需单列待核

原表达式：
- #1 `AB(?=1)[0-9]`
- #2 `AB[0-9]`
长度范围：min=未声明, max=80（字节上限 80）

生成的 APISpec 属性：

```json
{
  "type": "string",
  "maxLength": 80,
  "pattern": "AB[0-9].*"
}
```

全量差分核对：语料 54486 条（工单向量 + 字母数字短横字母表长度 0–4 穷尽 + 随机至 80 字节 + 81 字节边界），实际比对 54486 条；真正的合并不一致 0 条。

部分合同覆盖缺口：50 条号码会被已并入的子集合同收下、却被未并入的待核表达式拒绝（示例：`AB0`、`AB2`、`AB3`、`AB4`、`AB5`）。这正是待核表达式必须先人工核实、不能直接交付的原因。

反枚举检查：合并 pattern 长度 9 字符，含顶层分支=False；未把号码枚举成一串合同。

80 字节上限检查：`maxLength=80` ≤ 80 → 通过。

**待核清单（不在双方支持范围内，未自动并入合同）：**
- 索引 0：`AB(?=1)[0-9]` —— look-around assertion is not supported by the device

生成器告警：
- `UserWarning`: Regexp validator #1 on String (AB(?=1)[0-9]) uses syntax outside the single-pattern, whole-string device contract: look-around assertion is not supported by the device. It is listed for manual review and was not folded into the generated pattern.

对账结论：可自动合并的支持子集与原规则逐条一致；但存在 1 项不在双方支持范围的表达式（见待核清单与覆盖缺口），核实前不应把该合同当作完整合同交付外地设备。

## 复现方式

```bash
.venv/bin/python -m pytest tests/test_regex_merge.py tests/test_ext_marshmallow_field.py -q
.venv/bin/python tools/reconcile_identifier_contract.py
# 接入真实的另外两条后缀列（先复制模板并填入真实表达式）：
cp task-output/identifier-columns.example.json task-output/identifier-columns.json
.venv/bin/python tools/reconcile_identifier_contract.py --columns task-output/identifier-columns.json
```

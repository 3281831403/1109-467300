# 内部接收规则技术方案：基于 tools-python 许可表达式与包关系模型

范围说明：本方案只按本工单给出的业务规则做闭合推导，不构成任何外部许可合规意见。
模型锚点全部指向初始仓库快照（`d7ac1c5`）中的字段，便于逐条复核。

## 1. 模型锚点

**许可表达式（SPDX 2.x 侧）**
- `Package.license_concluded` / `Package.license_declared`，类型为
  `Union[LicenseExpression, SpdxNoAssertion, SpdxNone]`，见
  `src/spdx_tools/spdx/model/package.py:86` 与 `src/spdx_tools/spdx/model/package.py:88`。
- 解析入口为单例 `spdx_licensing`（`src/spdx_tools/common/spdx_licensing.py:7`），
  来自 `license_expression` 库的 `get_spdx_licensing()`。
- `OR` 表达式的各个析取项可直接从 `expression.args` 取得；`L2 WITH E` 解析为
  `LicenseWithExceptionSymbol`（仓库内在 `src/spdx_tools/spdx/writer/rdf/license_expression_writer.py:6`
  与 `src/spdx_tools/spdx3/bump_from_spdx2/license_expression.py:5` 引用），其
  `license_symbol` / `exception_symbol` 分别给出 L2 与 E，因此"要求某许可自带 WITH 例外"
  可以直接落到字段比较，不需要字符串匹配。

**包关系（SPDX 2.x 侧）**
- `Relationship(spdx_element_id, relationship_type, related_spdx_element_id)`，见
  `src/spdx_tools/spdx/model/relationship.py:62`。
- `RelationshipType` 枚举（`src/spdx_tools/spdx/model/relationship.py:13-58`）中有
  `DEPENDS_ON`、`HAS_PREREQUISITE`、`OPTIONAL_DEPENDENCY_OF`、`VARIANT_OF` 等，
  **没有** `EXCLUDES` 与"替代"类型。因此：
  - `requires` → 用 `DEPENDS_ON`（或 `HAS_PREREQUISITE`）边表示；SPDX 3 侧对应
    `SoftwareDependencyRelationship` 且 `conditionality=REQUIRED`
    （`src/spdx_tools/spdx3/model/software/software_dependency_relationship.py:30`）。
  - `excludes` → 建内部约束表，键为**实际源身份对**，值为三态：
    `已断言排除` / `未核` / `确认无排除`。不要塞进每张报告的 SPDXRef 级注释。
  - "候选间明确替代、构建者选一次" → 内部选择组（choice group），基数 = 1；
    组内候选可用 `OPTIONAL_DEPENDENCY_OF` 边挂到输出上作线索，但选择语义由内部约束承载。

**NONE 与 NOASSERTION**
- `SpdxNone`（`src/spdx_tools/spdx/model/spdx_none.py:8`）：肯定断言"没有"。
- `SpdxNoAssertion`（`src/spdx_tools/spdx/model/spdx_no_assertion.py:8`）：未作断言。
- SPDX 3 侧对应 `none_license.py` / `no_assertion_license.py`
  （`src/spdx_tools/spdx3/model/licensing/`），关系完整性另有
  `RelationshipCompleteness.NOASSERTION`（`src/spdx_tools/spdx3/model/relationship.py:80`）。

**实际源身份**：同一源在不同报告中会有不同 `spdx_id`（SPDXRef），身份键必须落在
`Package` 的稳定字段上：优先 `external_references` 中
`category=PACKAGE_MANAGER, reference_type="purl"` 的 `locator`
（`src/spdx_tools/spdx/model/package.py:56-69`），否则用
`(name, version, download_location)` 三元组。requires/excludes 一律按此身份键判定，
绝不按单张报告的 SPDXRef 判定。

## 2. 业务规则的形式化

- **R1 单分支**：每个实际源身份在一次构建中只定一份合法表达式分支。
  身份的归并表达式 = 各报告写法取 OR 后化简；合法分支集 = 化简结果的各析取项。
- **R2 分支一致**：两个输出使用同一源，必须认可同一份分支（分支是身份级属性，不是输出级属性）。
- **R3 一次选择**：选择组基数 = 1，构建者在有明确替代关系的候选间选一次。
- **R4 身份级关系**：requires / excludes 绑定身份键；requires 取传递闭包进入待检集合。
- **R5 接收规则三态**：
  - `allow(L)`：分支化简后等于 L（用 `license_expression` 的等价比较，不做字符串比较）；
  - `require_with(L, E)`：分支为 `LicenseWithExceptionSymbol` 且
    `license_symbol == L`、`exception_symbol == E`；
  - `pending_evidence(对象)`：对象（分支或身份对关系）为 NOASSERTION 时挂起，待补原证据。
- 判定结果三分：**可选成品**（至少一组合法选择）、**退件**（给出最小冲突核）、
  **待补证据**（列出阻断判定的 NOASSERTION 项）。未核项一律不得当作通过。

## 3. 短账的闭合推导

符号化：身份 A、B、C、D；输出 P、Q。

- 归并：`E(A) = L1 OR (L2 WITH E)`，合法分支集 `Br(A) = {α = L1, β = L2 WITH E}`。
- 选择组：`P ∈ {A, B}`（R3，选一次）。
- `requires(Q, A)`，且为同一实际版本 → 合单中 P、Q 共享身份 A（R2 生效）。
- 规则：`rule(P, A) = allow(L1)`；`rule(Q, A) = require_with(L2, E)`；`B` 自身 `L1` 被允许。
- `requires(B, C)`；Q 选自己合法分支的同时使用同一身份的 D；原构建单断言 `excludes(C, D)`。

### 3.1 孤立检（各自有通过的选法）

- **P 单检**：选 `P→A`，A 定分支 α。`allow(L1)` 对 α 成立。
  可选成品 `S_P = { P→A, A@α }`。（`P→B` 亦可，只要 C 的排除不触及 P 清单内身份。）
- **Q 单检**：A 定分支 β，Q 用 D。`require_with(L2, E)` 对 β 成立。
  可选成品 `S_Q = { A@β, D }`。

### 3.2 合单（无可选成品 → 退件）

- 分支 `P→A`：R1+R2 要求 A 只有一份分支且两方认可。需要
  `b ∈ Br(A)` 同时满足 `rule(P,A)`（仅 α）与 `rule(Q,A)`（仅 β）。`{α} ∩ {β} = ∅`，
  该分支不可行。
- 分支 `P→B`：B 自身合规，但 R4 的 requires 闭包把 C 拉进待检集合；
  `excludes(C, D)` 是身份级断言，Q 侧已选定 D → 冲突，该分支不可行。
- 选择组已穷尽 → **可选成品为空 → 退件**。

### 3.3 退件理由（最小冲突核，两条都要列）

- **核 1（分支冲突）**：`{R1, R2, rule(P,A)=allow(L1) ⇒ A@α, rule(Q,A)=require_with(L2,E) ⇒ A@β}`。
  同一身份 A 在一次构建中无法同时定 α 与 β。
- **核 2（身份级排除冲突）**：`{P→B ⇒ requires(B,C), excludes(C,D), Q 使用 D}`。
  排除按实际源身份生效，与 C、D 各自出现在哪张报告、哪个 SPDXRef 无关。

两个核各自独立使合单无解；只消除其中一个仍然退件，所以退件单必须同时列出，
否则补完一处复跑仍拒，浪费一轮。

### 3.4 变体：`excludes(C,D)` 改为"C 与 D 的关系未核"

- 未核（NOASSERTION）既不是"确认排除"也不是"确认无排除"。结论从**拒收**变为
  **待补证据**，**不能无条件通过**。
- **最少须补的原证据**：一条落在身份对 `(C, D)` 上的关系申明，由构建方出具，
  二选一：
  1. `excludes(C, D)` 确认 → 回到 3.2，核 2 成立，退件；
  2. `(C, D)` 确认无排除（可共存）→ 复跑后 `P→B + C` 与 `Q(A@β, D)` 同单成立，
     核 1 因 P 不选 A 而消解，合单通过。
- 模型落点：SPDX 2.x 侧该申明的 `related_spdx_element_id` 不得为 `SpdxNoAssertion`；
  SPDX 3 侧 `Relationship.completeness` 不得为 `RelationshipCompleteness.NOASSERTION`。
  申明必须挂在身份对 `(C, D)` 上，挂在某张报告的 SPDXRef 上视为未补。

## 4. 同类对照（实际可交样例）

把抽象符号落成真实 SPDX 标识：`L1 = Apache-2.0`，`L2 = GPL-2.0-only`，
`E = Classpath-exception-2.0`。

场景：产品 R 在 `{A2, B2}` 中选一次；产品 S `requires` 同一实际版本的 A2；
R 选 A2；A2 的两份报告写法归并为
`Apache-2.0 OR (GPL-2.0-only WITH Classpath-exception-2.0)`；
`rule(R, A2) = allow(Apache-2.0)`，`rule(S, A2) = allow(Apache-2.0)`；
S 使用 D2；B2 requires C2；`(C2, D2)` 关系已核为无排除（或 C2 根本不在本单，
因为 R 未选 B2）。

推导：R 与 S 对 A2 认可同一分支 `Apache-2.0`（R1、R2 满足）；R 未选 B2，C2 不进入
待检集合；S 的 D2 无身份级排除冲突。→ 可选成品
`{ R→A2, A2@Apache-2.0, S→A2, S→D2 }`，可交。

**字段追溯表**（每条规则怎样直接追到模型字段）：

| 业务事实 | 模型字段 |
| --- | --- |
| A2 的实际身份（跨报告归并） | `Package.external_references` 中 purl 的 `locator`，或 `(name, version, download_location)`（`package.py:94,77,76`） |
| A2 的归并表达式 | 各报告 `Package.license_concluded`（`package.py:86`）取 OR 化简 |
| 合法分支 `Apache-2.0` | 归并式 `expression.args` 中的 `LicenseSymbol` |
| 合法分支 `GPL-2.0-only WITH Classpath-exception-2.0` | `expression.args` 中的 `LicenseWithExceptionSymbol`，`license_symbol` / `exception_symbol` 分别比对 |
| S requires A2 | `Relationship(relationship_type=DEPENDS_ON, spdx_element_id=S, related_spdx_element_id=A2)`（`relationship.py:62`） |
| R 在 {A2, B2} 选一次 | 内部选择组（基数 1）；候选边可用 `OPTIONAL_DEPENDENCY_OF` 挂 R |
| B2 requires C2 | `Relationship(DEPENDS_ON, B2, C2)`，进入 requires 闭包 |
| (C2, D2) 已核无排除 | 内部 excludes 表身份对取值 `确认无排除`（NONE 语义） |
| 许可字段未填/未核 | `SpdxNoAssertion`（`spdx_no_assertion.py:8`）→ 触发待补证据 |
| 许可字段确定为无 | `SpdxNone`（`spdx_none.py:8`）→ 确定值，参与规则匹配 |

## 5. 一般清单的闭合推导流程

输入：若干 SPDX 文档（各输出/构建单）+ 内部规则库（接收规则、选择组、excludes 表）。

1. **解析**：`parse_document` 得 `Document`，收集 `packages` 与 `relationships`。
2. **身份归并**：按第 1 节身份键把多报告的包折叠为身份节点；每身份汇总各报告的
   `license_concluded` / `license_declared`。
3. **表达式归并**：每身份的写法取 OR，经 `license_expression` 化简；
   合法分支集 = 化简结果的析取项。写法中出现 `SpdxNoAssertion` → 该身份记
   `pending_evidence`；`SpdxNone` 作为确定写法参与归并。
4. **约束装配**：选择组（R3）、requires 边（`DEPENDS_ON` / `HAS_PREREQUISITE`）、
   excludes 三态表、各输出对各身份的接收规则（R5）。
5. **求解**：回溯搜索——每个选择组取一个候选、每身份取一个分支；选定候选后沿
   requires 取闭包并入待检集合；对闭包内全部身份对查 excludes 表；对每个
   (输出, 身份) 应用接收规则。分支选择是身份级的，天然满足 R1/R2。
6. **结果三分**：
   - 找到解 → 输出全部可选成品（每组合法选择及其分支指派）；
   - 无解 → 输出最小冲突核集合作为退件理由（核 = 使子问题无解的最小约束子集，
     按"身份 + 规则/关系"逐条列出，可回查模型字段）；
   - 求解路径上遇到 NOASSERTION → 不定通过也不定拒收，输出待补证据清单。

## 6. 冲突时的复跑核对

- **版本化**：规则库、excludes 表、证据（补交的申明）各自带版本；每次判定记录
  `(规则版本, 证据版本, 输入文档哈希)`，保证可复现。
- **冲突核落账**：退件时把每个核涉及的身份键、分支、关系类型、规则编号写入退件单，
  作为复跑种子。
- **增量复跑**：补证据或改规则后，以冲突核涉及的身份为种子，沿 requires/excludes
  邻边扩展出受影响子图，只对子图重跑第 5.5–5.6 步；身份归并表达式按身份键缓存，
  未受影响部分直接复用。
- **复跑结论对照**：新结论必须与退件单逐核对应——每个核要么被新证据/新选择消解
  （说明消解路径），要么仍然存在；不允许"整体重跑通过但说不清哪个核被解掉"。

## 7. NOASSERTION 与 NONE 的区分

| 维度 | NONE（`SpdxNone`） | NOASSERTION（`SpdxNoAssertion`） |
| --- | --- | --- |
| 语义 | 肯定断言"没有" | 未作任何断言 |
| 许可字段 | 确定值，参与规则匹配；是否可收由规则显式决定 | 不参与匹配；触发 `pending_evidence` |
| 关系/排除 | 确定"无此关系"，该条核查直接通过 | 关系未核：既不通过也不拒收，列入待补证据 |
| 判定影响 | 可据此出"可选成品"或"退件" | 阻断判定，只能出"待补证据" |
| 常见误用 | 把 NONE 当"未知"而挂起 | 把 NOASSERTION 当 NONE 放行（本方案明令禁止） |

一句话：NONE 是答案，NOASSERTION 是没有答案；前者进入推导，后者进入补证清单。

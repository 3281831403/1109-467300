# 离线 STOMP 头部副本脱敏

把离线捕获的 STOMP 帧加工成可公开给两个排查程序的头部副本。整个包独立于
stomp.py 的普通读取路径（`stomp.utils.parse_frame` / `parse_headers` 不做任何改动），
只在物理头行层面操作，以便在字典塌缩重复头和反转义键的同时保持物理位置。

## 两个读端

- 新读端 `new_reader(frame)`：走 stomp.py 解析后的头字典，同一逻辑键**第一个物理值**
  生效（依据 `stomp/utils.py` 的 `if key not in headers` 先到先得逻辑）。
- 旧读端 `old_reader(frame, literal_key, n)`：按**原拼写**查第 N 次物理出现，
  供仍依赖具体物理字面和位置的旧端点使用。

## 最少编辑方案（以本仓演示帧为例）

物理序号从 0 开始，三个 `x-client` 分别位于序号 0/1/2（帧行号 2/3/4）：

| 序号 | 原物理头 | 批准动作 | 发布后 |
| --- | --- | --- | --- |
| 0 | `x-client:SECRET-ALPHA` | `replace` 为已批准文字 | `x-client:endpoint-new` |
| 1 | `x-client:SECRET-BETA` | `placeholder` 占位（仅可占原槽位） | `x-client:REDACTED` |
| 2 | `x-client:legacy-registered` | `keep` | 原样保留，仍是第 3 次出现 |
| 5 | `token:a\b` | `replace` 为已批准文字 | `token:token-public` |

要点：

- 序号 1 **不能直接删**。硬删后，序号 2 的登记值会从第 3 次出现上移为第 2 次，
  旧读端按“第 3 次出现”读取即失败。用明确的无敏感占位值占住原物理槽位，文字可消失、
  位置不变，这是同时满足两张票的唯一最少编辑做法（共 3 处物理编辑）。
- 占位只能落在**原物理位置**：规则按原序号寻址，越界序号一律拒收，禁止新增槽位，
  也禁止把已禁内容换一种转义形态放行。
- 两个字面不同的键 `x-cl\ient` 与 `x-cl\\ient` 经 STOMP 1.2 反转义后塌缩成同一字典键
  `x-cl\ient`：新读端只拿到第一个物理值；旧读端仍可按原字面 `x-cl\\ient` 读到第二个。
- 公开范围审计同时检查禁用值的字面形态和线上转义形态（如 `:` → `\c`、`\` → `\\`），
  副本任何位置命中即整帧拒收。
- 回执 `ReceiptLine` 只含**原帧行号 + 原因码**，不含任何键名或值。

## 签单不足以维持位置时

若签单不允许占位（`allow_placeholder=False`）而第二个 `x-client` 又只准删，
`redact_frame` 不产出副本（`published is None`），整帧退回，并在
`conflicting_tickets` 中点名不能并存的两张检查票：

- `CHK-DEL-01`（第二个 `x-client` 只准删）
- `CHK-OLD-01`（登记值必须仍是原拼写的第 3 次出现）

## 运行

```
.venv/bin/python -m offline_redaction.demo
.venv/bin/pytest tests/test_offline_redaction.py -q
```

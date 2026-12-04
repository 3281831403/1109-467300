# GSB1109-PERSONAL-59491 — Thrift 双连接回执归属

## 方法（thriftpy2）

- `thriftpy2.load('collect.thrift')` 读取服务定义：`StationTable`（抄录标签「站表」）与 `TableCode`（「表码」）都声明 `fetch`；`StationTable.notify` 为 `oneway`。
- 每条时序行都编码为真实 Thrift binary 消息（`TBinaryProtocol` + `TMemoryBuffer`），再用服务生成的 `*_args`/`*_result`/`TApplicationException` 解码；头部分别读出方法名、消息类型（CALL=1/REPLY=2/EXCEPTION=3/ONEWAY=4）与序号。
- 多路复用命名规则（thriftpy2 自身实现）：请求头为 `服务:方法`，而 REPLY/EXCEPTION 头只写裸方法名——所以第 4 行的裸 `fetch` 同时匹配两个服务的 `fetch`。
- 归属用约束搜索枚举全部全局一致匹配：请求来源已知、行序可信、回复只能回答更早的相容请求、每请求至多一次答复、每连接同时至多一个待答 CALL、ONEWAY 不占回复栏、EXCEPTION 也算一次答复。每个截档独立计算。

## 完整时序行（fixture，含线协议解码）

| 行 | 连接 | 抄录方法名 | 消息类型 | 序号 | 线协议头解码 | 载荷摘要 |
|---:|:---:|---|:---:|---:|---|---|
| 1 | A | `站表:fetch` | CALL | 0 | 站表:fetch / CALL / seq=0 | StationTable:fetch；args=fetch_args()<br>A 调「站表:fetch」，序号 0，需回复 |
| 2 | B | `表码:fetch` | CALL | 0 | 表码:fetch / CALL / seq=0 | TableCode:fetch；args=fetch_args()<br>B 调「表码:fetch」，序号 0，需回复 |
| 3 | A | `站表:notify` | ONEWAY | 0 | 站表:notify / ONEWAY / seq=0 | StationTable:notify [oneway]；args=notify_args(event='collector-notice')<br>A 的序号 0 单向通知（题面未给方法名，以 notify 代表） |
| 4 | 缺失 | `fetch` | REPLY | 0 | fetch / REPLY / seq=0 | StationTable:fetch -> success=FetchData(lines=['line-1', 'line-2'])；TableCode:fetch -> success=FetchData(lines=['line-1', 'line-2'])<br>无连接号回复，只写方法名 fetch，带原有返回值 |
| 5 | B | `fetch` | EXCEPTION | 0 | fetch / EXCEPTION / seq=0 | TApplicationException(INTERNAL_ERROR=6, message='fetch failed')<br>确定来自 B 的 fetch 异常回执（仅截档二包含） |

## S0 — 截档一：时序表止于第 4 行（无连接号 fetch 回复）

截档说明：基础截档，无第 5 行异常回执；可见原始行：[1, 2, 3, 4]。

### 回执 → 采集请求的归属

| 回执行 | 连接 | 方法 | 类型 | 仍相容的请求来源 | 唯一归属 |
|---:|:---:|---|:---:|---|---|
| 4 | 缺失 | `fetch` | REPLY | 第 1 行、第 2 行 | 不能唯一确定 |

全局一致匹配数：2；匹配集合：回执4→请求1, 回执4→请求2

### 每个原请求的当前可确认结果

| 原始请求行 | 来源 | 方法 | 判定 | 对应原始行与结果 |
|---:|:---:|---|---|---|
| 1 | A | `站表:fetch` | 归属不唯一：需列全部相容归属 | 第 4 行（成功回复：`success=FetchData(lines=['line-1', 'line-2'])`）；本截档内无回执 → 未答（截档截断，仍可能在后续行到达） |
| 2 | B | `表码:fetch` | 归属不唯一：需列全部相容归属 | 第 4 行（成功回复：`success=FetchData(lines=['line-1', 'line-2'])`）；本截档内无回执 → 未答（截档截断，仍可能在后续行到达） |
| 3 | A | `站表:notify` | 无需回复 | —（协议上无回执栏） |

## S1 — 截档二：追加第 5 行——确定来自 B 的 fetch 异常回执

截档说明：在 S0 后追加 B 的异常回执，且此前无 B 的新 fetch；可见原始行：[1, 2, 3, 4, 5]。

### 回执 → 采集请求的归属

| 回执行 | 连接 | 方法 | 类型 | 仍相容的请求来源 | 唯一归属 |
|---:|:---:|---|:---:|---|---|
| 4 | 缺失 | `fetch` | REPLY | 第 1 行 | 第 1 行 |
| 5 | B | `fetch` | EXCEPTION | 第 2 行 | 第 2 行 |

全局一致匹配数：1；匹配集合：回执4→请求1, 回执5→请求2

### 每个原请求的当前可确认结果

| 原始请求行 | 来源 | 方法 | 判定 | 对应原始行与结果 |
|---:|:---:|---|---|---|
| 1 | A | `站表:fetch` | 已确认：成功回复（第 4 行） | 第 4 行，成功回复：`success=FetchData(lines=['line-1', 'line-2'])` |
| 2 | B | `表码:fetch` | 已确认：异常答复（第 5 行） | 第 5 行，异常答复：`TApplicationException(INTERNAL_ERROR=6, message='fetch failed')` |
| 3 | A | `站表:notify` | 无需回复 | —（协议上无回执栏） |

## S2 — 截档三：删去第 5 行异常回执后独立重算（回到前 4 行）

截档说明：删除最后一行异常回执；禁止沿用 S1 的匹配；可见原始行：[1, 2, 3, 4]。

### 回执 → 采集请求的归属

| 回执行 | 连接 | 方法 | 类型 | 仍相容的请求来源 | 唯一归属 |
|---:|:---:|---|:---:|---|---|
| 4 | 缺失 | `fetch` | REPLY | 第 1 行、第 2 行 | 不能唯一确定 |

全局一致匹配数：2；匹配集合：回执4→请求1, 回执4→请求2

### 每个原请求的当前可确认结果

| 原始请求行 | 来源 | 方法 | 判定 | 对应原始行与结果 |
|---:|:---:|---|---|---|
| 1 | A | `站表:fetch` | 归属不唯一：需列全部相容归属 | 第 4 行（成功回复：`success=FetchData(lines=['line-1', 'line-2'])`）；本截档内无回执 → 未答（截档截断，仍可能在后续行到达） |
| 2 | B | `表码:fetch` | 归属不唯一：需列全部相容归属 | 第 4 行（成功回复：`success=FetchData(lines=['line-1', 'line-2'])`）；本截档内无回执 → 未答（截档截断，仍可能在后续行到达） |
| 3 | A | `站表:notify` | 无需回复 | —（协议上无回执栏） |

## 结论

- **S0（止于第 4 行）**：第 4 行裸 `fetch` 回复有两个仍相容来源——第 1 行 A「站表:fetch」与第 2 行 B「表码:fetch」（均 seq 0、均为各自连接唯一待答 CALL、裸方法名同时匹配两个服务）。两个全局一致匹配为 `4→1` 与 `4→2`；因此第 1、2 行的结果都不能唯一确认，未被选中的那个 fetch 在本截档内处于未答（截档）状态。第 3 行 A 的单向通知按 oneway 定义列为「无需回复」，始终没有回复栏。
- **S1（追加第 5 行 B 的 fetch 异常回执）**：第 5 行来源确定为 B，且此前 B 没有新的 fetch，按「异常回执也占该请求的一次答复」，第 5 行只能答复第 2 行 B「表码:fetch」（异常）。第 2 行的答复槽位由此占用，第 4 行不能再归 B；约束搜索得到唯一匹配 `4→1`（成功回复，返回值按 StationTable.fetch_result 协议读出）与 `5→2`（TApplicationException 异常）。第 3 行仍为无需回复。
- **S2（删去第 5 行后重算）**：输入回到前 4 行，分析是独立纯计算，不读取 S1 的结论；结果与 S0 完全相同——第 4 行在 `4→1` / `4→2` 间仍不可唯一归属，不能沿用上一次 `4→A` 的匹配。
- **失败类别不混记**：oneway 是「无需回复」（协议类别，不是失败）；EXCEPTION 回执是「已答复但异常」（占一次答复）；截档内无相容回执的 CALL 才记「未答（截档）」；证据不足的回复记「归属多解」并列出全部相容归属。

复现：`.venv/bin/python task_59491/reconcile.py`（写出 `task_59491/out/result.json` 与 `task_59491/out/REPORT.md`）；校验：`.venv/bin/python -m pytest task_59491/ -v`。

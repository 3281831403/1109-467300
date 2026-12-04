# GSB1109-PERSONAL-59491 — Thrift 双连接回执归属

题面要求：把 A（「站表:fetch」，`StationTable.fetch`）与 B（「表码:fetch」，
`TableCode.fetch`）两条采集连接合并时序表中、漏抄连接号的裸方法名回复
`fetch` 归回原始采集请求，并按三个截档分别给出可确认结果。

## 文件

- `collect.thrift` — 两个服务的最小 Thrift 定义（题面未随附 IDL/原始字节，
  这里只固定归属依赖的协议事实：两个 `fetch` 同名且线兼容；
  `StationTable.notify` 为 `oneway`，代表 A 的序号 0 单向通知）。
- `reconcile.py` — 用工作区内的 thriftpy2 完成：
  - `thriftpy2.load` 读服务定义与 oneway/结果类元数据；
  - `TBinaryProtocol` + `TMemoryBuffer` 把题面描述的全部时序行（基础 4 行，
    外加截档二追加的第 5 行异常回执）编码为真实 Thrift binary 帧并回读
    （方法名、CALL/REPLY/EXCEPTION/ONEWAY 类型、seqid、成功返回值、
    `TApplicationException`）；
  - 约束搜索枚举每个截档前缀下全部全局一致的「回执→请求」匹配；
  - 输出 `out/result.json` 与 `out/REPORT.md`。
- `test_reconcile.py` — 七个断言，锁定 S0 歧义、S1 唯一归属、S2 独立重算
  不沿用、以及「截档未答」类别。
- `out/REPORT.md` — 生成的中文归属报告（三张截档表 + 结论）。
- `out/result.json` — 同一份结构化结果。

## 运行

```sh
.venv/bin/python task_59491/reconcile.py
.venv/bin/python -m pytest task_59491/ -v
```

## 核心结论

- 截档一（止于第 4 行裸 `fetch` 回复）：第 4 行相容来源为第 1 行 A 与
  第 2 行 B，匹配集合 `{4→1, 4→2}`，不可唯一归属；第 3 行单向通知
  列为「无需回复」。
- 截档二（追加第 5 行确定来自 B 的 fetch 异常回执，且 B 无新 fetch）：
  第 5 行只能答复第 2 行（异常占一次答复），唯一匹配
  `{4→1, 5→2}`：第一条回复确给 A，第 2 行结果为异常。
- 截档三（删去第 5 行重算）：回到 `{4→1, 4→2}` 歧义，不沿用上一次匹配。
- 类别区分：oneway＝无需回复；EXCEPTION＝已答复但异常；
  截档内无相容回执的 CALL＝未答（截档）；证据不足＝归属多解并列全部候选。

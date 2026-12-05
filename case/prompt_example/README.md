# 题面原案 `prompt_example`（A / B / O / P / C）

本目录把任务说明中给出的完整示例固化为可执行、可断言的验收案例。题面原文要点：

> A、B 各一单位在第 2 分钟到 O，A 优先。O 收一单位，走余水到 P 需要一分钟。
> 原报 O 收 A、P 收 B。更正说 A 没有入雨；就算只给 A 的更正页，也要在新版查到
> B 改由 O 签，而旧报中它确在第 3 分钟到 P。没接触过这一分支的 C 按旧回条交。

## 图与参数（`incoming/graph.json`，本期冻结不改）

| 节点 | 类型 | 参数 |
| --- | --- | --- |
| A / B / C | 原入雨源 | 值班序 1 / 2 / 3；原量各 1，第 0 分钟入源（`rain_pages/*.json`） |
| O | 监测口 | 每分钟限定总量 1 |
| P | 监测口 | 容量 1 |
| Q | 监测口 | 容量 1（C 的不相交分支） |

| 原边 | 走向 | 分钟耗时 | D-infinity 比例 |
| --- | --- | --- | --- |
| e_AO | A→O | 2 | 1.0（唯一出边） |
| e_BO | B→O | 2 | 1.0 |
| e_OP | O→P | 1 | 1.0 |
| e_CQ | C→Q | 3 | 1.0 |

时间约定：第 0 分钟入源，边耗时 m 后在第 m 分钟到达；同一分钟先交付到达、
再做端口限量签收、余水当分钟沿出边出发。因此 A/B 均在**第 2 分钟**到 O，
O 的余水经 e_OP 在**第 3 分钟**到 P。

## 手算 oracle（测试 `rainreplay/tests/test_prompt_oracle.py` 逐条断言）

**V1 原签发**（`runs/prompt_example/v1/`）

| 原源 | 首次签收口 | 签收分钟 | 量 | 凭证 lineage |
| --- | --- | --- | --- | --- |
| A | O | 2 | 1 | e_AO（O 第2分钟批次容量 1 被值班序 1 的 A 占满） |
| B | P | 3 | 1 | e_BO>e_OP（B 在 O@2 未获签收，余水 1 走 e_OP，第2分钟分流、第3分钟到 P） |
| C | Q | 3 | 1 | e_CQ（独立分支） |

关键回条：`e_OP` 交接 1 单位，`depart_minute=2, travel_minutes=1, arrive_minute=3, source_id=B`。

**更正页** `corrections/corr_A_no_rain.json`：`CORR-A-01`，A `old_amount=1 → new_amount=0`。

**V2 更正签发**（`runs/prompt_example/v2/`，仅读 V1 回条 + 更正页）

| 原源 | 新版去向 | 与 V1 对照 |
| --- | --- | --- |
| A | 无签发（新量 0） | `removed`；V1 的 O@2/A 记录封存于旧回条 |
| B | **O 口第 2 分钟首收 1** | `changed` + `propagated`：A 消失后 O@2 容量归 B，不再产生 e_OP 交接 |
| C | Q 口第 3 分钟首收 1 | `unchanged`，与旧回条逐字段一致（影响闭包仅 {A,B}，C 在闭包外） |

**沿原边交接量 V1 → V2**（`runs/prompt_example/v2/diff/edge_handover_diff.csv`）

| 原边 | 原源 | 分流分钟 | V1 | V2 | Δ |
| --- | --- | --- | --- | --- | --- |
| e_AO | A | 0 | 1 | 0 | -1 |
| e_OP | B | 2 | 1 | 0 | -1 |
| e_BO | B | 0 | 1 | 1 | 0 |
| e_CQ | C | 0 | 1 | 1 | 0 |

## 复现

```bash
.venv/bin/python -m rainreplay.cli first --bundle case/prompt_example/incoming \
  --out runs/prompt_example/v1
.venv/bin/python -m rainreplay.cli correct --previous runs/prompt_example/v1 \
  --corrections case/prompt_example/corrections/corr_A_no_rain.json \
  --out runs/prompt_example/v2 --combined-db runs/prompt_example/attachments.sqlite
.venv/bin/python -m pytest rainreplay/tests/test_prompt_oracle.py -q
```

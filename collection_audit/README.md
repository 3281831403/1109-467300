# collection_audit

离线核对**保存的 Crossref `works` 应答**：判断同一作品“第一次可见的出版”发生在政策生效日当天或以后、之前，还是现有日期不足以判断，并产出含三类名单、每类总数与支持判定的原日期表达的报告（JSON + 中文 Markdown）。

纯 Python 标准库实现，不依赖 habanero 或网络；Python ≥ 3.10。

## 判定规则

- 只认 Crossref 的两类版型日期字段：
  - `published-online` → 在线版 `online`
  - `published-print` → 印版 `print`
  - 两类都声明时取更早一次首发；**未声明的版型不当成另一次首发**。`issued`、`published` 等字段不作为版型首发证据。
- 日期粒度按 Crossref `date-parts` 解释为区间：
  - `[2026, 5, 9]` → 精确到日：`2026-05-09`（区间当天）
  - `[2026, 5]` → 整月中某一天：`2026-05-01` ~ `2026-05-31`
  - `[2026]` → 全年中某一天：`2026-01-01` ~ `2026-12-31`
- 设生效日为 `E`（精确到日，**生效当天算生效一侧**），每个版型日期给出区间 `[lo, hi]`；作品首发区间为 `[min lo, min hi]`：
  - `min hi < E` → **必在生效日前**（存在一个确定早于 E 的版型，更早首发必在日前）
  - `min lo >= E` → **必在生效日当天或以后**（所有版型都不可能早于 E）
  - 其余（粗粒度区间跨越 E，或没有任何版型日期）→ **待核**
- 版本与证据合并：
  - 同一 DOI 的多份应答按 `message.deposited.timestamp`（毫秒；缺省回退 `deposited.date-time` / `date-parts`）从旧到新应用；较新 deposit 中明确给出的日期修订该版型证据。
  - 局部 `select` 应答（请求元数据里声明了 `select`）若未请求 `published-online`/`published-print`，缺失字段**沿用原证据**，并在报告中标注 `inherited_from_prior_evidence`。
  - 应答中出现明确撤回声明（消息/束级 `withdrawal` 对象、`withdrawn: true` 等）时，该作品移出三类名单，在报告“已明确声明撤回”附录单列备查。

## 输入格式

`--inputs` 接受一个或多个 JSON 文件/目录（目录递归收集 `*.json`），每份文件可以是：

1. 原始 Crossref 单作品信封：`{"status":"ok","message":{"DOI":..., "published-online":..., "deposited":...}}`
2. Crossref 列表信封：`message.items` 为作品数组（如 `/works?select=...` 的保存应答）
3. 保存应答束：`{"request":{"select":["DOI","published-online",...]},"response":<Crossref 信封>,"withdrawal":{...}}`
4. 裸作品消息（含 `DOI` 的对象）

请求元数据也可用旁路文件 `<应答文件>.meta.json` 或 `<stem>.request.json` 提供（含 `select`）。旁路文件不会被当作应答加载。

## 命令行

```bash
# 只看判定结果（TSV：DOI / 类别 / 原日期表达）
python -m collection_audit classify \
  --effective-date 2026-05-15 \
  --inputs audit_data/scenario/batch-1

# 生成报告（同时写出 <prefix>.json 与 <prefix>.md）
python -m collection_audit report \
  --effective-date 2026-05-15 \
  --inputs audit_data/scenario/batch-1 \
  --label scenario-v1 \
  --title "年度馆藏生效日核对报告（第一版）" \
  --report-date 2026-05-16 \
  --out-prefix audit_data/reports/scenario-report-v1

# 第二版：加入补充应答，并把上一版报告的待核状态带入回查段
python -m collection_audit report \
  --effective-date 2026-05-15 \
  --inputs audit_data/scenario/batch-1 audit_data/scenario/batch-2 \
  --label scenario-v2 \
  --title "年度馆藏生效日核对报告（第二版，含乙的补充应答）" \
  --report-date 2026-05-25 \
  --previous audit_data/reports/scenario-report-v1.json \
  --out-prefix audit_data/reports/scenario-report-v2
```

`report` 会在 stdout 打印每类总数与逐条原日期表达；JSON 报告含 `counts`、`lists.{effective,before,pending}`、`withdrawn`、`carry_forward`（与上一版的逐作品状态对照和修订明细）、`ingest_errors`。

## 作为库使用

```python
from datetime import date
from collection_audit import load_corpus, classify_work, build_report, write_report

corpus = load_corpus(["audit_data/scenario/batch-1", "audit_data/scenario/batch-2"])
classifications = [classify_work(state, date(2026, 5, 15))
                   for state in corpus.states.values()]
report = build_report(
    label="my-audit", title="...", effective_date="2026-05-15",
    classifications=classifications, input_paths=[...],
    source_count=len(corpus.sources), errors=corpus.errors,
)
write_report(report, "report.json", "report.md")
```

## 模块

- `dates.py`：Crossref `date-parts` 解析、粒度区间、生效日与 deposit 时间。
- `classify.py`：证据模型与三分类规则（含中文判定依据生成）。
- `ingest.py`：应答文件/信封/束加载、DOI 归并、deposit 版本排序、select 沿用与撤回识别。
- `report.py`：报告结构、JSON/Markdown 渲染、跨版本 `carry_forward` 回查。
- `cli.py` / `__main__.py`：`python -m collection_audit` 入口。

## 测试

```bash
python -m pytest test/test_collection_audit.py -q
```

测试覆盖题面甲乙丙两版叙事、生效日边界、年月/年份区间、deposit 版本排序、select 沿用、撤回、列表信封、CLI 端到端与已归档报告内容。

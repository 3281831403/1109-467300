# 历史用量可信均值与缺记录核对（GSB1109-PERSONAL-59498）

本目录在 graphite `whisper` 时序库之上增加了一层**来源可核（provenance-aware）的
用量对账与可信均值报告**。入口模块是 `usage_reconcile.py`，命令行是
`bin/whisper-usage-report.py`，完整规格化测试是 `test_usage_reconcile.py`
（27 个用例，`python test_usage_reconcile.py` 或 `pytest test_usage_reconcile.py`）。

## 要解决的问题

旧粗层 Whisper 归档（如 1800s/3600s 档，聚合方法 `average`）只保存桶平均值，
样本计数在平均过程中丢失：两个半小时桶均值 10 与 4 被小时档再平均成 7，
但按有效样本加权的真实均值是 `(60+12)/(6+3)=72/9=8`。因此精确均值必须回到
**登记了有效样本数 `count` 与和数 `sum` 的签过桶旁证**，并与仍存的细层实测、
更正说明、独立归属签单一起对账。

## 证据模型（全部带签名与版本）

- `Sample`：细层原始发生，字段为 `label`（原记录标签）、`source_file`（同一原文件）、
  `timestamp`（秒粒度 epoch）、`value`。可来自内存登记，也可由 `WhisperFineSource`
  通过普通 `whisper.fetch` 从真实 `.wsp` 读回。
- `BucketAttestation`：签过的桶旁证，按
  `(source_file, seconds_per_point, bucket_start)` 登记 `count`（有效样本数）与
  `total`（与数）。`bucket_start` 一律用 Whisper 写入时的实际对齐口径
  `timestamp - timestamp % seconds_per_point`（见 `align_bucket`），不是 fetch
  返回网格平移后的标签。签名为规范 JSON 的 HMAC-SHA256（`sign`/`verify`），
  篡改任一字段或用错密钥都会在 `EvidenceLedger.add_*` 时抛 `InvalidSignature`。
- `Correction`：更正说明，必须用 `base_attestation_id` 指名它修订的那份签证书证；
  故事中 `CORR-B1-10-TO-8` 把前桶一笔 `10` 改为 `8`（`delta=-2`），
  前桶由 `60/6` 修订为 `58/6`，计数不变。
- `AttributionCertificate`：独立签单，证明某个同标签晚到原发生在底账中
  `base_ledger_counted=False`（原未计）且时间落在指定前桶；验证通过后才把该细层读数
  加入对应桶并 `count += 1`。若证明“已计过”，则走去重路径，绝不重复加。
- `LostFineBlock`：佚失细记录块登记（如前半小时秒级记录佚失，应有 6 条，
  由 `EVID-B1-SIGNED-60-6` 旁证），既是“缺的原记录”清单，也是细层完整性信号。
- `EvidenceLedger`：只追加的事件日志，每条证据带整数 `revision`（归档版本）。
  `ledger.view(revision)` 可钉在任意归档版本查任意时间窗；未钉版本取最新。

## 覆盖率与“禁止比例截取”

`Reconciler.report(start, end, tier=..., revision=...)` 按选定档
（`tier` 即强制选档时原 `archiveToSelect` 命中归档的 `secondsPerPoint`；
缺省取证据中最细桶步长）把窗口切成档网格：

- 窗口**完整包含**某个已签桶 → 采用该桶解析后的精确批次（底证 + 更正链 + 已准入签单），
  产出 `PreciseSegment(kind="signed_bucket_batch")`。
- 无桶旁证、细层记录完整的桶 → 直接对细层实测求和/计数
  （`kind="fine_records"`；窗口只切到桶的一部分且细层完整时为
  `fine_records_subwindow`，按真实记录而不是桶均值截取）。
- 窗口**切穿**一个只有整桶旁证的桶（例如 `00:00–00:17` 落在 `[00:00,00:30)`），
  而子窗内没有秒级原记录 → 该段进入 `UncoveredSegment`，原因明确写
  “不能按桶均值/比例截取”，整桶 `60/6`（均值 10）只作为 `coarse_reference`
  上下文输出，**不参与合计**。报告因此 `total_sum=None`、`fully_precise=False`，
  同时给出按时间的 `coverage_fraction`、可核部分合计、未精确覆盖段与缺记录清单。

报告对象 `UsageReport` 提供：`totals_text()`（如 `72/9`）、`total_sum`、
`total_count`、`mean`、`precise_segments`、`uncovered_segments`、
`missing_records`、`pending_attributions`、`corrections_applied`
（每次更正采用哪份证据、前后值、delta、修订后桶结果）、`evidence_used`、
`overlaps`、`version_warnings`、`cross_checks`、`to_dict()` 与中文
`format_text()`。

## 跨档重叠与版本混用

更粗的小时旁证（`3600s`，如 `EVID-HOUR-SIGNED-72-9=72/9`）与两个半小时档
合成在时间上重叠。引擎把非主档的已解析批次全部作为**交叉核对**而非相加项：

- 记录 `overlaps`（粗档区间与主档段的相交关系），粗档永远不进入合计，杜绝重复计数。
- 用粗档证据自己的 `revision` 重建当时的主档合成，与粗档 `count/sum` 核对
  （`cross_checks[].matches_at_its_revision`）。`EVID-HOUR-SIGNED-72-9` 在
  revision=1 与当时合成 `72/9` 完全一致——它只对修订前成立。
- 当粗档版本早于重叠主档链的最新 revision（更正 `C1` 之后为 rev-2，
  准入签单之后为 rev-4），产生 `version_warnings[type="mixed_versions"]`，
  明确提示“修订前旁证不得与修订后半小时统计相加或混用”，并标记
  `stale_against_current`。若后来有修订后的小时签单（如 `EH2=70/9@rev-2`），
  它会在对应版本上与新合成一致。

## Whisper 档位口径

- 普通读取走 `whisper.fetch(path, from, until, now=...)` 不传 `archiveToSelect`，
  保留 Whisper 按 `retention >= now - fromTime` 自动选最细覆盖档的原用法。
- 强制选档时，粒度用 `usage_reconcile.parse_granularity` 解析，它直接复用
  `whisper.parseRetentionDef(str(archiveToSelect) + ":1")[0]`
  （`1800`、`"30m"` 都得到 1800），并要求存在 `secondsPerPoint` 精确匹配的归档，
  否则与 `whisper.file_fetch` 一样抛 `ValueError("Invalid granularity: ...")`。
- `WhisperFineSource` 用返回的 `timeInfo=(grid_start, grid_end, step)`
  把非空槽位映射回实际存储桶键 `grid_start + index*step`；为避免该版本 fetch
  网格相对对齐起点整体平移一个 step 而漏掉窗口左边界上的点，读取时向左多取一个
  step，再按请求窗口半开区间 `[start, end)` 过滤。读取结果按窗口缓存并计数
  （`fetch_calls`/`cache_hits`）；更正、签单等新证据只进账本，报告合成不再重读
  未受影响的归档窗口。

## 叙事场景的预期结果（`demo` 一键复现）

固定时钟为 UTC+8 的 `2026-12-01 00:00`（epoch 由代码按固定时区构造，
与运行机器时区无关）；晚到标签读数取默认 `--late-value 6`：

| 阶段 | 版本 | 窗口/动作 | 报告 |
| --- | --- | --- | --- |
| 1 | rev-1 | 整点 `[00:00,01:00)`：前桶签证 `60/6` + 后半小时三条细记录 `12/3` | `72/9`，均值 8.0 |
| 2 | rev-1 | 结束挪到 `00:17` 的子窗 | 无可信精确均值；唯一未覆盖段 `[00:00,00:17)`，保留整桶 `60/6` 参考，不比例截取 |
| 3 | rev-2 | 更正 `10→8`，采用底证 `EVID-B1-SIGNED-60-6` | `70/9`；更正审计显示前桶 `58/6`；小时旧旁证被标版本混用 |
| 4 | rev-3 | 同标签 `LABEL-DUP-59498` 已入细层但归属未证 | 仍 `70/9`；该标签进 `pending_attributions`（缺归属），不加新读数、不扣旧桶 |
| 5 | rev-4 | 独立签单证明底账原未计且时间在前桶 | `76/10`（前桶 `64/7` + 后桶 `12/3`）；缺归属清空 |

`bin/whisper-usage-report.py demo` 会物化真实的 `usage_fine.wsp`
（归档 `1s:86400, 1800s:168, 3600s:720`）与 `usage_coarse.wsp`
（`1800s:168, 3600s:720`），跑完五个阶段并执行 17 项核对，全部通过时退出码 0；
`--json` 输出全部核对项与各阶段 `UsageReport.to_dict()`。

粗层演示同时证明了动机：对 `usage_coarse.wsp` 强制 1800s 档只读到桶均值
`[10, 4]`（计数 6/3 丢失），强制 3600s 档读到无权重再平均 `7`，
都不能替代签证登记的 `72/9=8`。

## 用法

```bash
# 端到端叙事 + 17 项断言（物化真实 whisper 文件到临时目录）
.venv/bin/python bin/whisper-usage-report.py demo
.venv/bin/python bin/whisper-usage-report.py demo --late-value 7 --json

# 用自己的证据清单（EvidenceLedger.manifest() 格式）查任意窗口
.venv/bin/python bin/whisper-usage-report.py report \
    --manifest evidence.json --start <epoch> --end <epoch> \
    --tier 1800 --revision 2
```

程序化入口：

```python
import usage_reconcile as ur

ledger = ur.EvidenceLedger(signing_key="...")
ledger.add_attestation(ur.make_attestation(..., key="..."))
ledger.add_correction(ur.make_correction(..., key="..."))
ledger.add_certificate(ur.make_certificate(..., key="..."))
report = ur.Reconciler(ledger=ledger, source_file="station/usage.wsp").report(
    start, end, tier=1800, revision=2)
print(report.format_text())
```

测试：

```bash
.venv/bin/python test_usage_reconcile.py
python3 -m pytest test_usage_reconcile.py -p no:rerunfailures
```

（系统 pytest 全局插件 `pytest-rerunfailures` 在本沙箱内绑定本地 socket 被拒，
故加 `-p no:rerunfailures`；直接运行 unittest 不受影响。）

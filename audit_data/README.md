# audit_data — 保存的 Crossref `works` 应答与核对报告

本题（GSB1109-PERSONAL-59367）的离线核对数据集。所有应答都是按 Crossref
`/works` 真实信封结构编写的保存应答夹具（离线、无网络请求），日期字段使用
Crossref 的 `date-parts` 表达，版本用每条 `message.deposited.timestamp`
（毫秒）比对。

政策生效日统一为 **2026-05-15**，生效当天算生效一侧。

## 目录

```
audit_data/
├── scenario/                     # 题面主场景：甲/乙/丙，两批应答
│   ├── manifest.json             # 场景说明、预期判定与复现命令
│   ├── batch-1/                  # 第一版报告使用的第一批应答（3 份）
│   │   ├── 10.59367-gsb1109-59367-jia.json       # 甲：online 仅 2026-05；print 2026-05-09
│   │   ├── 10.59367-gsb1109-59367-yi-v1.json    # 乙 v1：print 2026-06-01；online 仅 2026-05
│   │   └── 10.59367-gsb1109-59367-bing.json     # 丙：仅 print 2026-05-15
│   └── batch-2/                  # 几天后的补充应答（1 份，deposit 更新）
│       └── 10.59367-gsb1109-59367-yi-supplement.json
│                                                   # 乙：online 修订为 2026-05-23；print 仍 2026-06-01
├── mechanics/responses/          # 规则机制样本（10 份）
│   ├── ding-v1-full.json + ding-v2-select.json   # 局部 select 未请求日期 → 沿用原证据
│   ├── wu-v1-full.json + wu-v2-withdrawn.json    # 明确声明撤回 → 移出三类名单
│   ├── ji-year-crosses.json      # 仅年份 2026，区间跨越生效日 → 待核
│   ├── geng-month-before.json    # 仅年月 2026-04 → 必在日前
│   ├── xin-month-after.json       # 仅年月 2026-06 → 必在生效后
│   ├── ren-exact-effective-day.json  # 精确 2026-05-15 → 生效名单（边界）
│   ├── gui-year-before.json      # 仅年份 2025 → 必在日前
│   └── zi-year-after.json       # 仅年份 2027 → 必在生效后
└── reports/                     # 生成的报告（JSON 机读 + Markdown 人读）
    ├── scenario-report-v1.json/.md    # 第一版：生效 1（丙）、日前 1（甲）、待核 1（乙）
    ├── scenario-report-v2.json/.md    # 第二版：生效 2（丙、乙）、日前 1（甲）、待核 0；
    │                                  #   含“版本回查”段，原样保留乙在 v1 的待核状态与原表达
    └── mechanics-report.json/.md      # 机制样本：生效 3、日前 3、待核 1、撤回单列 1
```

## 题面三作的预期结果（与报告一致）

| 作品 | 原日期表达 | 第一版（batch-1） | 第二版（含 batch-2） |
|---|---|---|---|
| 甲 `10.59367/gsb1109-59367-jia` | online `2026-05`（整月区间 05-01~05-31）；print `2026-05-09` | **必在日前**：印版 05-09 精确早于 05-15，更早首发由印版确定 | 不变，**必在日前** |
| 乙 `10.59367/gsb1109-59367-yi` | v1：online `2026-05`（跨越 05-15）；print `2026-06-01`；v2：online 修订 `2026-05-23` | **待核**：在线版只给年月，可能在生效日前或后，应等补证 | **必在生效日或以后**：更新 deposit（2026-05-24T09:30:00Z）的应答把在线修订为 05-23，早于印版 06-01 且不早于生效日；v1 待核状态在 v1 报告与 v2 回查段保留 |
| 丙 `10.59367/gsb1109-59367-bing` | 仅 print `2026-05-15` | **必在生效日或以后**：生效当天算生效一侧 | 不变，**生效名单** |

第一版总数：生效 **1**、日前 **1**、待核 **1**（合计 3）。
第二版总数：生效 **2**、日前 **1**、待核 **0**（合计 3）。

## 复现命令

在仓库根目录执行（使用仓库自带 `.venv` 或任意已安装 Python 3.10+）：

```bash
python -m collection_audit report \
  --effective-date 2026-05-15 \
  --inputs audit_data/scenario/batch-1 \
  --label scenario-v1 \
  --title "年度馆藏生效日核对报告（第一版）" \
  --report-date 2026-05-16 \
  --out-prefix audit_data/reports/scenario-report-v1

python -m collection_audit report \
  --effective-date 2026-05-15 \
  --inputs audit_data/scenario/batch-1 audit_data/scenario/batch-2 \
  --label scenario-v2 \
  --title "年度馆藏生效日核对报告（第二版，含乙的补充应答）" \
  --report-date 2026-05-25 \
  --previous audit_data/reports/scenario-report-v1.json \
  --out-prefix audit_data/reports/scenario-report-v2

python -m collection_audit report \
  --effective-date 2026-05-15 \
  --inputs audit_data/mechanics/responses \
  --label mechanics-demo \
  --title "机制样本报告：select 沿用、撤回与年月/年份粒度边界" \
  --report-date 2026-05-25 \
  --out-prefix audit_data/reports/mechanics-report
```

报告文件已随交付归档；上述命令可从原始应答重新生成（`generated_at` 为运行时间，
计数、名单、原日期表达与回查内容确定性一致）。自动化校验：

```bash
python -m pytest test/test_collection_audit.py -q
```

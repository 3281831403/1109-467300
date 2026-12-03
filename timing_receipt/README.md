# timing_receipt — 旧机台批次用时重建（GSB1109-PERSONAL-59426）

离线回执工具：用仓库内 pygcode 0.2.1 读取保留的 G-code 行，结合外部已算好的
真实进给长度与随单停表/进场候选，按车间原规则逐行计算停留与进给时长。
不重建几何，不向设备发指令；全部秒数用 `Fraction` 精确计算。

## 运行

在仓库根目录（`workspace/`）下：

```bash
# 42 条精确断言（验词 10/30/1 秒、单位切换、G0、联单两版证据）
.venv/bin/python timing_receipt/verify_exact.py

# 生成 output/ 下的台账 Markdown/CSV 与 batch_solution.json
.venv/bin/python timing_receipt/receipt.py
```

预期：`ALL 42 EXACT CHECKS PASSED`。

## 目录

- `receipt.py`：pygcode 读行 + 模态状态机（G20/G21 物理速率绑定、G94 进入武装、
  G93 行内 F=1/F 分、G4 P 秒、G0 另签度量、空行保态）+ 联单候选求解。
- `verify_exact.py`：题目验收小例与谜题两版证据的精确断言。
- `data/`：pygcode 可读行（`*.nc`）、外部区间长度与停表（`intervals.json`）、
  批准进场候选与证据（`batch_evidence.json`）。
- `output/`：生成的逐行回执与求解结果。
- `RECEIPT_REPORT.md`：中文正式回执结论（含逐行采用进场记录与待签清单）。

## 核心结论速览

- 验词：`G21/G94/F60` + 10 mm → 10 s；`G93` 本行 `F2` → 30 s；独立 `G4 P1` → 1 s。
- G93 无本行 F 的移动、切回 G94 后无新 F 的移动均判待核，不借旧 F。
- `G20 F10` 绑定 254 mm/min，切 `G21` 后物理速率不变（25.4 mm 区间仍为 6 s，
  错误重解释会得 152.4 s）。
- 批次原始证据 (左10s, 右5s) 对候选 {60,120} 联单无解（左→E60、右→E120 分裂同一界）；
  总时间倒推 80 mm/min 非批准候选，禁止采用。
- 右段更正为 10 s 后唯一相容解释为 E60（同一物理速率 60 mm/min），两行各 10 s，合计 20 s。

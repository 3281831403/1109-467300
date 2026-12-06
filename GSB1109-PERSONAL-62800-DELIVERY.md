# GSB1109-PERSONAL-62800 交付指引

本任务的全部交付物在 `task-gsb1109-62800/`（含中文 README）。

一键复跑（构建三份 856 → Stupidedi 25 项 HL 父指针复核 → 可读对照 → `bin/edi-pp` 验证）：

```bash
bash task-gsb1109-62800/scripts/run_all.sh
```

核心结论：

- 月底合档 `task-gsb1109-62800/edi/combined-month-end.856.edi`（HL `C01..C14`，Stupidedi 解析 0 无效段）把旧批 A（`asn-batch-a-old.856.edi`，HL 1..8）与新批 B（`asn-batch-b-new.856.edi`，HL 1..5）串起，两份源单保留各自 HL 序号。
- 四条封签沿合档 HL02 真实父指针核算签量：`SEAL-A-9001=8`（箱总量）、`SEAL-A-9002=1`（箱内单件，非箱底 10）、`SEAL-A-9003=4`（随可换父袋 C14 到新正式父 C11）、`SEAL-B-9101=5`。
- 双锚点：`BAG-A204-01`（同子号 `SUB-07`，已核）按配置换父至 `C11`；`BAG-A204-02`（同子号 `SUB-07`，未核）明确锁定在原父 `C04`，两袋独立登记不合并。
- 两张上层签认冲突 `CF-62800-01` 按旧批原段定位：`task-gsb1109-62800/edi/asn-batch-a-old.856.edi:18`（`HL*3*2*P*1~`），详见 `task-gsb1109-62800/reports/conflict-report.md`。
- 复核结果：`task-gsb1109-62800/logs/verify.log` 与 `task-gsb1109-62800/logs/audit-result.json`（25/25 通过，退出码 0）；可读对照见 `task-gsb1109-62800/reports/856-vs-labels.md` 与 `task-gsb1109-62800/reports/combined-856-readable.txt`。

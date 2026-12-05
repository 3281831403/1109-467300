# GSB1109-PERSONAL-62748 交付答复（入口）

完整中文论证与逐笔边际账：[`task_62748/ANSWER.md`](task_62748/ANSWER.md)
运行手册与产物地图：[`task_62748/README.md`](task_62748/README.md)

## 一句话答案

- **最少要带 8 份附件**：`ATT-A, ATT-B, ATT-C, ATT-D, ATT-G, ATT-M1, ATT-M2, ATT-O`
  （穷举最小集，唯一；见 `task_62748/deliverables/reports/min_attachments.md`）。
- 只带批准候选定标是 **7 份**；保住 SEG-05 线性读端被改成既有斜率 `ATT-D` 的旧临界查验 ⇒ **+1 份 `ATT-D`（7→8）**。
- SEG-06/SEG-07 共用负码 `[-4,-3,-2,-1]` 上 `ATT-M1`/`ATT-M2` 读数逐码不同，不能共用；保住任一段负码旧查验 ⇒ 合并设想 1 份拆为 2 份（**+1**）。
- SEG-03 序列标签旧签 `OLD-SIGN-7` 强制 `ATT-O`，禁止新建附件改读他参。
- 20 笔不能共同办理的原码×读端逐笔注明旧查验与边际：`task_62748/deliverables/reports/conflict_ledger.md`。

## 交付物

- 真实可打开的测量小卷：`task_62748/deliverables/volumes/SEG-01..SEG-07/`（12 个标准 Part-10 DICOM，pydicom 严格重开通过；原像素未改）。
- 核准绑定：`task_62748/deliverables/bindings/approved_binding.json`（HMAC 签名固定引用 + SHA-256 + 携带闭包）。
- 8 份签名定标附件：`task_62748/deliverables/attachments/ATT-*.json`。
- 归档码域/双边已通过读数/批准候选：`task_62748/deliverables/archive/`。
- 两家重开核验：47 临界码 × 2 读端 = 94 次全部通过，逐笔读数与参数出处见 `task_62748/deliverables/reports/reopen_verification.md`。

## 独立复验命令

```bash
bash GSB1109-PERSONAL-62748-VERIFY.sh        # 等价于 bash task_62748/run_all.sh
# 或单看事件组两家读数：
.venv/bin/python task_62748/reviewers.py both task_62748/deliverables/volumes/SEG-05/S05-G.dcm
```

最近一次完整运行：build/solve/verify 退出码 0，`pytest task_62748/tests -q` → `15 passed`。

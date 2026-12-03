# 正式交付目录（GSB1109-PERSONAL-59423）

本目录由 `catalog/dtb_catalog_merge.py` 对**真实两版采集板 DTB + 交接单**运行后生成：

```bash
catalog/run_real.sh catalog/handover.real.json <甲.dtb> <乙板.dtb> deliverables
```

预期产物：`merged.dtb`（pyfdt 可重开）、`source-table.csv` / `source-table.json`
（最终实际归位来源表）、`conflicts.md` / `conflicts.json`（报交稿人的真实冲突）、
`unresolved-references.json`（无本地来源引用的属性与 cell 位置）、`order-check.json`
（A→B / B→A 双次序核验）。

本代理会话处于 GSB 安全沙箱内，真实夹具与交接单位于被策略拒读的题目/评分包树中、
且未注入 workspace，故未能在本会话生成针对真实字节的产物；完整说明见仓库根
`HANDOFF-GSB1109-PERSONAL-59423.md`。合并器已用复现题面全部陷阱的合成双板通过
68 项断言，证据在 `catalog/selftest_out/` 与 `catalog/cli_demo/`。

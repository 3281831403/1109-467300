# Datatest 争议包 · 交付入口（reczz28k65fJbR75）

**复跑命令（仓库根目录，约数秒，仅需 Python 3 标准库 + 本仓库 datatest 源码）：**

```bash
bash dispute_pack/run_all.sh
```

该命令运行 `dispute_pack/recheck.py`，33 项硬门全部通过时退出码 0，并重新生成正式出件：

- 正式最小披露：[`artifacts/disclosure/DISCLOSURE.md`](artifacts/disclosure/DISCLOSURE.md)
- 出件清单与不可变项核对：[`artifacts/disclosure/disclosure-manifest.json`](artifacts/disclosure/disclosure-manifest.json)
- 全量实测事实：[`artifacts/evidence.json`](artifacts/evidence.json) / [`artifacts/disclosure/evidence-facts.json`](artifacts/disclosure/evidence-facts.json)
- 复跑汇总：[`artifacts/rerun/SUMMARY.txt`](artifacts/rerun/SUMMARY.txt)
- 验签原始输出：[`artifacts/provenance/signature_verify.log`](artifacts/provenance/signature_verify.log)

实现与需求逐条对照见 [`dispute_pack/README.md`](dispute_pack/README.md)。

核心结论：目标重复告警经真实 datatest 正常验收入口**唯一**复现（恰好 1 条
`Extra('attachments/shared-evidence.txt')`），最小材料为 2 条真实记录
（`dispute_pack/data/records.csv` 源行 2/3）+ 1 项两条记录共享的物理附件
（797 字节 / 16 行 / SHA-256 `7ef0d23a…7999`）；真实上游 GPG 签名提交
`bf136eab…` 的树与任务基线树同为 `5a4ae658…`；四个短案（附件复用、规则不可缩小、
明确撤销配套许可、同体积组合）与 16 MiB 无关大档的 load-once 内存对照全部通过；
无权限/已撤销原件字节经哈希扫描确认未进入任何出件。

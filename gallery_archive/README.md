# gallery_archive — GSB1109-PERSONAL-59429 图库 XMP 父稿核对

针对“图库归档为每个收到的 PDF 登记 XMP 保存记录”的场景，基于 **pypdf 7.1.1 的 XMP 读口**
做实际父稿核对。核心立场：

- `xmpMM:DocumentID` 是同一份材料的**系列号**；`xmpMM:InstanceID` 才是某次**实存**。
- 父稿只接受原包 XMP 里主 `rdf:Description` 的 `xmpMM:DerivedFrom` **结构化原值**
  （`stRef:documentID` / `stRef:instanceID`），以及入仓方已验的**文件指纹**（SHA-256）。
- 沿 XMP 日期排序认新版本不成立；日期只展示，不参与推断。
- 嵌入资源自带命名空间声明的同名 `InstanceID` 是干扰项，主账仍以 pypdf 普通属性读到的主实例号为准。
- 同实例号多指纹冲突时链接**待核**，列出全部候选，不猜选第一份；互指循环判冲突并隔离，
  同系列其他分支仍按各自实证单独裁定。

## 目录

- `auditkit/xmp_evidence.py` — 用 `PdfReader.xmp_metadata` 普通属性读主 DocumentID/InstanceID/日期；
  从同一个 pypdf 解析的 RDF DOM 枚举全部同名 ID 声明与 `DerivedFrom` ResourceRef，
  每条带 PDF 对象号、XPath、XMP 流字节区间、scope（main-document / embedded-resource）与原文片段。
- `auditkit/reconcile.py` — 入仓 manifest 校验、SHA-256 指纹分组（同物理实例送件号）、
  实例号→指纹组索引、DerivedFrom 链接裁定（exact / series-only / pending-ambiguous / absent）、
  互指循环检测、自动核对项。
- `auditkit/render.py` — 生成每包 `LEDGER.md`、`ledger.json` 与汇总 `REPORT.md`。
- `auditkit/cli.py` — 命令行入口。
- `build_packs.py` — 生成三份场景包（含全部陷阱 XMP）与入仓 manifest（指纹由构建时计算并登记为已验值）。
- `tests/test_auditkit.py` — 8 条规则级测试（pytest）。
- `packs/series_d/` — 主案例：系列 D 原件 A/B/C + 同指纹 A 补送件 `RCV-D-004`。
- `packs/series_d_fp_mismatch/` — 异指纹分支：补来的 A 声明件指纹不同，B→A 待核。
- `packs/series_e_conflict/` — 系列 E：P↔Q 互指循环冲突，R→Q 分支单独实证。
- `REPORT.md` — 三案例包汇总总报告（含题目要求的四列主账表）。

## 复现

在工作区根目录（仓库自带 `.venv`，pypdf 7.1.1 可编辑安装）：

```bash
# 1. 重新生成场景 PDF 与入仓 manifest（会覆盖 packs/ 下生成物）
.venv/bin/python -m gallery_archive.build_packs

# 2. 审计全部包，写出每包 LEDGER.md / ledger.json 与 gallery_archive/REPORT.md
.venv/bin/python -m gallery_archive.auditkit.cli all gallery_archive/packs

# 3. 规则测试
PYTHONPATH=. .venv/bin/python -m pytest gallery_archive/tests -q
```

只审一个包：

```bash
.venv/bin/python -m gallery_archive.auditkit.cli audit gallery_archive/packs/series_d
```

审计任意新包时，只需提供一个 `manifest.json`：

```json
{
  "case_id": "my_pack",
  "title": "我的原包",
  "fingerprint_algorithm": "sha256-of-pdf-bytes",
  "receipts": [
    {"receipt_id": "RCV-001", "path": "pdfs/a.pdf", "intake_sha256": "<入仓方已验 sha256>", "role": "..."}
  ]
}
```

## 主案例结论（series_d）

| 主稿（送件号） | 系列 → 主实例（pypdf 普通读法） | 确切父稿或未证项 | 原 XMP 声明位置 | 同物理实例送件号 |
| --- | --- | --- | --- | --- |
| `RCV-D-001` `pdfs/series-D/D-A.pdf` | `D` → `A` | 系列 D 根稿/原件，无 DerivedFrom | `/Root/Metadata` 对象 `5 0 R`；`/x:xmpmeta[1]/rdf:RDF[1]/rdf:Description[1]/xmpMM:InstanceID[1]`（XMP 字节 794–832） | `RCV-D-001`, `RCV-D-004`（同 sha256 `27a56251…077af`） |
| `RCV-D-002` `pdfs/series-D/D-B.pdf` | `D` → `B` | **确切父稿 A**：DerivedFrom 结构化原值 `{stRef:documentID=D, stRef:instanceID=A}`，锚到已验指纹 A 组 `RCV-D-001/004`（sha256 `27a56251…077af`） | 主 InstanceID `…/xmpMM:InstanceID[1]`（字节 794–832）；DerivedFrom `…/xmpMM:DerivedFrom[1]`（字节 839–1061），其 `stRef:instanceID` 在字节 969–1007 | `RCV-D-002`（sha256 `13341bdd…321dda`） |
| `RCV-D-003` `pdfs/series-D/D-C.pdf` | `D` → `C` | **未证（仅系列）**：DerivedFrom 只写 `documentID=D`、无 `instanceID`；保存日期 2026-03-20 最晚也不得认 B 为父稿 | 主 InstanceID `…/xmpMM:InstanceID[1]`（字节 794–832）；DerivedFrom `…/xmpMM:DerivedFrom[1]`（字节 839–1012），仅含 `stRef:documentID`（字节 920–958） | `RCV-D-003`（sha256 `cbaa55eb…fd9d7c66`） |
| `RCV-D-004` `pdfs/series-D/D-A-resend-same-fingerprint.pdf` | `D` → `A` | 与 `RCV-D-001` 同物理实例的补送件（字节完全相同） | 同 `RCV-D-001` | `RCV-D-001`, `RCV-D-004` |

B 文件中的陷阱证据：主 Description 内 `gal:EmbeddedFragment[1]/rdf:Description[1]`
（`rdf:about="urn:gsb:embedded:series-D-instance-C"`，自带 `xmlns:xmpMM` 声明）里有
`xmpMM:InstanceID=C`（XMP 字节 1325–1363）。pypdf 普通属性 `xmp.xmpmm_instance_id` 按文档序
取主声明，返回 `B`；该嵌入 C 只在台账明细中留位，不进主账、不产生父稿边。

## 另外两个分支

- `series_d_fp_mismatch`：补来的 `RCV-FP-004` 声明实例 A，但指纹 `51f2a313…7c7cf3` 与原 A
  `27a56251…077af` 不同 → 实例 A 有两个指纹组；`RCV-FP-002`（B）的 `DerivedFrom={D,A}`
  判 **待核（pending-ambiguous）**，报告列出两组全部送件与指纹，不猜第一份。
- `series_e_conflict`：`RCV-E-001`(P) 的 DerivedFrom→Q 与 `RCV-E-002`(Q) 的 DerivedFrom→P
  构成 `P→Q→P` 循环，两边标 `cycle-conflict`，不排版本先后；`RCV-E-003`(R) 的
  `DerivedFrom={E,Q}` 仍**确切锚定** `RCV-E-002`（Q，sha256 `9b56d618…b2eba`），
  R→Q 上游与 Q 的下游 R 在“上下游索引”中独立成立。

完整定位（含每条声明的对象号/XPath/字节区间/原文片段）见各包 `LEDGER.md` 与 `ledger.json`，
三包汇总见 `REPORT.md`。

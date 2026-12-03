# 图库 XMP 父稿核对台账 — 系列 D 异指纹分支：A 声明冲突下 B→A 链接待核

- 案例包：`series_d_fp_mismatch`（`/Users/guo/Documents/GSB/1109/batches/personal-116-20261204/control/questions/GSB1109-PERSONAL-59429/workspace/gallery_archive/packs/series_d_fp_mismatch`）
- 生成时间（UTC）：2026-12-03T20:56:03Z
- 文件指纹算法：`sha256-of-pdf-bytes`

## 裁定规则

- 主稿身份以原 PDF 经 pypdf `PdfReader.xmp_metadata` 的普通属性 `xmpmm_document_id` / `xmpmm_instance_id` 为准（DocumentID=系列号，InstanceID=某次实存）。
- 父稿只接受原包 XMP 中主 `rdf:Description` 的 `xmpMM:DerivedFrom` 结构化原值（`stRef:documentID` / `stRef:instanceID`），不使用日期先后或全局 XML 扫描猜测。
- 物理实例以入仓方已验文件指纹（重算 SHA-256 与入仓 manifest 一致）锚定；同指纹文件的不同送件号归为同一物理实例。
- 同一 InstanceID 被多个不同指纹的物理送件声明时，相关父稿链接判为待核，列出全部候选，绝不猜选第一份。
- XMP 保存/修改日期仅作展示与排序参考；日期更晚不构成父稿证据。
- 主 Description 内嵌入资源自带命名空间声明的同名 InstanceID 只作位置留证，不覆盖主文档实例号。
- 实例互指构成循环冲突时该对关系隔离；同系列其他分支按各自 DerivedFrom + 指纹证据单独裁定上下游。

## 主账：主稿 / 确切父稿或未证项 / 原 XMP 声明位置 / 同物理实例送件号

| 主稿（送件号 · 文件） | 系列 DocumentID → 主实例 InstanceID（pypdf 普通读法） | XMP 最后保存日期 | 确切父稿或未证项 | 原 XMP 声明位置 | 同物理实例的送件号 | 指纹核验 |
| --- | --- | --- | --- | --- | --- | --- |
| `RCV-FP-001`<br>pdfs/series-D-fp/D-A.pdf | `D` → `A` | `2026-01-05T08:00:00` | 主稿 A（系列 D）无 DerivedFrom 父稿声明，按系列原件/根稿登记 | **主 InstanceID**：`PDF object 5 0 R (/Root/Metadata)` · XPath `/x:xmpmeta[1]/rdf:RDF[1]/rdf:Description[1]/xmpMM:InstanceID[1]` · XMP 字节 794–832 · scope=`main-document` | `RCV-FP-001` | ✅ `27a562515761` |
| `RCV-FP-002`<br>pdfs/series-D-fp/D-B.pdf | `D` → `B` | `2026-02-11T09:30:00` | 待核：DerivedFrom 指向实例 'A'，但该实例号被 2 个不同指纹的物理送件组同时声明（指纹组 FP-27a562515761（sha256:27a562515761…，送件 RCV-FP-001）；指纹组 FP-51f2a313749e（sha256:51f2a313749e…，送件 RCV-FP-004））；指纹冲突未排除前不得锚定父稿，解析器不猜测、不取看到的第一份 | **主 InstanceID**：`PDF object 5 0 R (/Root/Metadata)` · XPath `/x:xmpmeta[1]/rdf:RDF[1]/rdf:Description[1]/xmpMM:InstanceID[1]` · XMP 字节 794–832 · scope=`main-document`<br>**DerivedFrom(documentID='D', instanceID='A')**：`PDF object 5 0 R (/Root/Metadata)` · XPath `/x:xmpmeta[1]/rdf:RDF[1]/rdf:Description[1]/xmpMM:DerivedFrom[1]` · XMP 字节 839–1061 · scope=`main-document` | `RCV-FP-002` | ✅ `13341bfddc90` |
| `RCV-FP-003`<br>pdfs/series-D-fp/D-C.pdf | `D` → `C` | `2026-03-20T16:40:00` | 未证项：DerivedFrom 结构化原值只写系列 DocumentID='D'，没有 stRef:instanceID；只能确定同系列，不能落到任何确切实存父稿 | **主 InstanceID**：`PDF object 5 0 R (/Root/Metadata)` · XPath `/x:xmpmeta[1]/rdf:RDF[1]/rdf:Description[1]/xmpMM:InstanceID[1]` · XMP 字节 794–832 · scope=`main-document`<br>**DerivedFrom(documentID='D')**：`PDF object 5 0 R (/Root/Metadata)` · XPath `/x:xmpmeta[1]/rdf:RDF[1]/rdf:Description[1]/xmpMM:DerivedFrom[1]` · XMP 字节 839–1012 · scope=`main-document` | `RCV-FP-003` | ✅ `cbaa55eb6fd4` |
| `RCV-FP-004`<br>pdfs/series-D-fp/D-A-declaring-different-fingerprint.pdf | `D` → `A` | `2026-05-02T11:00:00` | 主稿 A（系列 D）无 DerivedFrom 父稿声明，按系列原件/根稿登记 | **主 InstanceID**：`PDF object 6 0 R (/Root/Metadata)` · XPath `/x:xmpmeta[1]/rdf:RDF[1]/rdf:Description[1]/xmpMM:InstanceID[1]` · XMP 字节 794–832 · scope=`main-document` | `RCV-FP-004` | ✅ `51f2a313749e` |

## 入仓指纹与同物理实例分组

| 物理指纹组 | SHA-256 | 组内送件号 | 组内文件 | XMP 主实例号 |
| --- | --- | --- | --- | --- |
| `FP-13341bfddc90` | `13341bfddc90afd775eae0382d40982e366765328bf8f0b4c1db787290321dda` | `RCV-FP-002` | pdfs/series-D-fp/D-B.pdf | `B` |
| `FP-27a562515761` | `27a562515761ff98e0b4b8866444d9844de0424da5759c93f8b4a4a1582077af` | `RCV-FP-001` | pdfs/series-D-fp/D-A.pdf | `A` |
| `FP-51f2a313749e` | `51f2a313749eabdca4c8da5b94b9935300540d038b275d4125cc3ccb079c7cf3` | `RCV-FP-004` | pdfs/series-D-fp/D-A-declaring-different-fingerprint.pdf | `A` |
| `FP-cbaa55eb6fd4` | `cbaa55eb6fd4a398af7ee1a076941feec72a34d34a5d2018798a6244fd9d7c66` | `RCV-FP-003` | pdfs/series-D-fp/D-C.pdf | `C` |

## 实例关系冲突与分支核对

本包未检测到实例互指循环。

逐条父稿链接裁定：

| 子稿送件 | 子实例 | DerivedFrom 结构化原值 | 解析状态 | 图状态 | 裁定 |
| --- | --- | --- | --- | --- | --- |
| `RCV-FP-002` | `B` | doc=D, inst=A | pending-ambiguous | ok | 待核：DerivedFrom 指向实例 'A'，但该实例号被 2 个不同指纹的物理送件组同时声明（指纹组 FP-27a562515761（sha256:27a562515761…，送件 RCV-FP-001）；指纹组 FP-51f2a313749e（sha256:51f2a313749e…，送件 RCV-FP-004））；指纹冲突未排除前不得锚定父稿，解析器不猜测、不取看到的第一份 |
| `RCV-FP-003` | `C` | doc=D | series-only | ok | 未证项：DerivedFrom 结构化原值只写系列 DocumentID='D'，没有 stRef:instanceID；只能确定同系列，不能落到任何确切实存父稿 |

## 上下游索引（按 DerivedFrom 实证边反查）

上游（每份主稿声明的父稿指向）：

- 送件 `RCV-FP-002`（主实例 `B`） → 父稿实例 `A`：解析 `pending-ambiguous` / 图状态 `ok`

下游（按被引用的父稿实例反查同系列分支）：

| 父稿实例 | 下游送件号 | 下游主实例 | 链接解析 | 图状态 |
| --- | --- | --- | --- | --- |
| `A` | `RCV-FP-002` | `B` | pending-ambiguous | ok |

## 原 XMP 声明位置明细（pypdf RDF DOM 枚举）

### 送件 `RCV-FP-001` — `pdfs/series-D-fp/D-A.pdf`

- pypdf 普通读法：`xmpmm_document_id='D'`，`xmpmm_instance_id='A'`；`xmp_modify_date='2026-01-05T08:00:00'`；Metadata 对象：PDF object 5 0 R (/Root/Metadata)
- 整份 XMP 流 SHA-256：`013482ee431a63e31f12ba00013056ef218ad3a3a5990557859e1bff3e6e8250`

同名 ID 声明（含嵌入资源）：

  - `xmpMM:DocumentID = 'D'` — scope `main-document`；`PDF object 5 0 R (/Root/Metadata)` · XPath `/x:xmpmeta[1]/rdf:RDF[1]/rdf:Description[1]/xmpMM:DocumentID[1]` · XMP 字节 749–787 · scope=`main-document`
    - 原文片段：`<xmpMM:DocumentID>D</xmpMM:DocumentID>`
  - `xmpMM:InstanceID = 'A'` — scope `main-document`；`PDF object 5 0 R (/Root/Metadata)` · XPath `/x:xmpmeta[1]/rdf:RDF[1]/rdf:Description[1]/xmpMM:InstanceID[1]` · XMP 字节 794–832 · scope=`main-document`
    - 原文片段：`<xmpMM:InstanceID>A</xmpMM:InstanceID>`

### 送件 `RCV-FP-002` — `pdfs/series-D-fp/D-B.pdf`

- pypdf 普通读法：`xmpmm_document_id='D'`，`xmpmm_instance_id='B'`；`xmp_modify_date='2026-02-11T09:30:00'`；Metadata 对象：PDF object 5 0 R (/Root/Metadata)
- 整份 XMP 流 SHA-256：`1be4b04a5c2303be460fefdb28f044bdc8939c3f1af5d2edf3dd4750b613e729`

同名 ID 声明（含嵌入资源）：

  - `xmpMM:DocumentID = 'D'` — scope `main-document`；`PDF object 5 0 R (/Root/Metadata)` · XPath `/x:xmpmeta[1]/rdf:RDF[1]/rdf:Description[1]/xmpMM:DocumentID[1]` · XMP 字节 749–787 · scope=`main-document`
    - 原文片段：`<xmpMM:DocumentID>D</xmpMM:DocumentID>`
  - `xmpMM:DocumentID = 'D'` — scope `embedded-resource:urn:gsb:embedded:series-D-instance-C`；`PDF object 5 0 R (/Root/Metadata)` · XPath `/x:xmpmeta[1]/rdf:RDF[1]/rdf:Description[1]/gal:EmbeddedFragment[1]/rdf:Description[1]/xmpMM:DocumentID[1]` · XMP 字节 1276–1314 · scope=`embedded-resource:urn:gsb:embedded:series-D-instance-C`
    - 该嵌入资源自带命名空间声明：xmlns:xmpMM=http://ns.adobe.com/xap/1.0/mm/
    - 原文片段：`<xmpMM:DocumentID>D</xmpMM:DocumentID>`
  - `xmpMM:InstanceID = 'B'` — scope `main-document`；`PDF object 5 0 R (/Root/Metadata)` · XPath `/x:xmpmeta[1]/rdf:RDF[1]/rdf:Description[1]/xmpMM:InstanceID[1]` · XMP 字节 794–832 · scope=`main-document`
    - 原文片段：`<xmpMM:InstanceID>B</xmpMM:InstanceID>`
  - `xmpMM:InstanceID = 'C'` — scope `embedded-resource:urn:gsb:embedded:series-D-instance-C`；`PDF object 5 0 R (/Root/Metadata)` · XPath `/x:xmpmeta[1]/rdf:RDF[1]/rdf:Description[1]/gal:EmbeddedFragment[1]/rdf:Description[1]/xmpMM:InstanceID[1]` · XMP 字节 1325–1363 · scope=`embedded-resource:urn:gsb:embedded:series-D-instance-C`
    - 该嵌入资源自带命名空间声明：xmlns:xmpMM=http://ns.adobe.com/xap/1.0/mm/
    - 原文片段：`<xmpMM:InstanceID>C</xmpMM:InstanceID>`

`xmpMM:DerivedFrom` 结构化原值：

  - DerivedFrom scope=`main-document`；`PDF object 5 0 R (/Root/Metadata)` · XPath `/x:xmpmeta[1]/rdf:RDF[1]/rdf:Description[1]/xmpMM:DerivedFrom[1]` · XMP 字节 839–1061 · scope=`main-document`
    - ResourceRef 原值：`stRef:documentID='D'`，`stRef:instanceID='A'`
      - documentID 位置：`PDF object 5 0 R (/Root/Metadata)` · XPath `/x:xmpmeta[1]/rdf:RDF[1]/rdf:Description[1]/xmpMM:DerivedFrom[1]/rdf:Description[1]/stRef:documentID[1]` · XMP 字节 920–958 · scope=`main-document`
      - instanceID 位置：`PDF object 5 0 R (/Root/Metadata)` · XPath `/x:xmpmeta[1]/rdf:RDF[1]/rdf:Description[1]/xmpMM:DerivedFrom[1]/rdf:Description[1]/stRef:instanceID[1]` · XMP 字节 969–1007 · scope=`main-document`
    - 结构化 XML：`<xmpMM:DerivedFrom>
        <rdf:Description rdf:parseType="Resource">
          <stRef:documentID>D</stRef:documentID>
          <stRef:instanceID>A</stRef:instanceID>
        </rdf:Description>
      </xmpMM:DerivedFrom>`

### 送件 `RCV-FP-003` — `pdfs/series-D-fp/D-C.pdf`

- pypdf 普通读法：`xmpmm_document_id='D'`，`xmpmm_instance_id='C'`；`xmp_modify_date='2026-03-20T16:40:00'`；Metadata 对象：PDF object 5 0 R (/Root/Metadata)
- 整份 XMP 流 SHA-256：`f4eefe94f70bc81ec685fb7b678d6701a462916280fcfa8c427c01282d80ff3c`

同名 ID 声明（含嵌入资源）：

  - `xmpMM:DocumentID = 'D'` — scope `main-document`；`PDF object 5 0 R (/Root/Metadata)` · XPath `/x:xmpmeta[1]/rdf:RDF[1]/rdf:Description[1]/xmpMM:DocumentID[1]` · XMP 字节 749–787 · scope=`main-document`
    - 原文片段：`<xmpMM:DocumentID>D</xmpMM:DocumentID>`
  - `xmpMM:InstanceID = 'C'` — scope `main-document`；`PDF object 5 0 R (/Root/Metadata)` · XPath `/x:xmpmeta[1]/rdf:RDF[1]/rdf:Description[1]/xmpMM:InstanceID[1]` · XMP 字节 794–832 · scope=`main-document`
    - 原文片段：`<xmpMM:InstanceID>C</xmpMM:InstanceID>`

`xmpMM:DerivedFrom` 结构化原值：

  - DerivedFrom scope=`main-document`；`PDF object 5 0 R (/Root/Metadata)` · XPath `/x:xmpmeta[1]/rdf:RDF[1]/rdf:Description[1]/xmpMM:DerivedFrom[1]` · XMP 字节 839–1012 · scope=`main-document`
    - ResourceRef 原值：`stRef:documentID='D'`，`stRef:instanceID=（未写）`
      - documentID 位置：`PDF object 5 0 R (/Root/Metadata)` · XPath `/x:xmpmeta[1]/rdf:RDF[1]/rdf:Description[1]/xmpMM:DerivedFrom[1]/rdf:Description[1]/stRef:documentID[1]` · XMP 字节 920–958 · scope=`main-document`
    - 结构化 XML：`<xmpMM:DerivedFrom>
        <rdf:Description rdf:parseType="Resource">
          <stRef:documentID>D</stRef:documentID>
        </rdf:Description>
      </xmpMM:DerivedFrom>`

### 送件 `RCV-FP-004` — `pdfs/series-D-fp/D-A-declaring-different-fingerprint.pdf`

- pypdf 普通读法：`xmpmm_document_id='D'`，`xmpmm_instance_id='A'`；`xmp_modify_date='2026-05-02T11:00:00'`；Metadata 对象：PDF object 6 0 R (/Root/Metadata)
- 整份 XMP 流 SHA-256：`f4a76112d42826b39532da11ff1ef4b443bbdca2fbedf9daa9bec07250f2ad05`

同名 ID 声明（含嵌入资源）：

  - `xmpMM:DocumentID = 'D'` — scope `main-document`；`PDF object 6 0 R (/Root/Metadata)` · XPath `/x:xmpmeta[1]/rdf:RDF[1]/rdf:Description[1]/xmpMM:DocumentID[1]` · XMP 字节 749–787 · scope=`main-document`
    - 原文片段：`<xmpMM:DocumentID>D</xmpMM:DocumentID>`
  - `xmpMM:InstanceID = 'A'` — scope `main-document`；`PDF object 6 0 R (/Root/Metadata)` · XPath `/x:xmpmeta[1]/rdf:RDF[1]/rdf:Description[1]/xmpMM:InstanceID[1]` · XMP 字节 794–832 · scope=`main-document`
    - 原文片段：`<xmpMM:InstanceID>A</xmpMM:InstanceID>`

## 自动核对项

- ✅ **C1-pypdf-xmp-read-port**：主/实例号一律经 pypdf PdfReader.xmp_metadata 普通属性读取 — 每个送件都成功通过 pypdf XmpInformation 读取 xmpmm_document_id/xmpmm_instance_id
- ✅ **C2-intake-fingerprint-verified**：只接受入仓方已验文件指纹（重算 SHA-256 与 manifest 一致） — 全部送件指纹核验通过
- ✅ **C3-derivedfrom-structured-only**：父稿只取自原包 main Description 的 DerivedFrom 结构化原值 — 所有进入裁定的父稿链接均带 DerivedFrom XPath 与结构化 stRef 原值
- ✅ **C4-embedded-resource-not-identity**：嵌入资源自带命名空间的同名 InstanceID 不得覆盖主文档实例号 — pypdf 普通读法返回的主实例号与 main-document 声明一致；嵌入资源声明仅作位置留证
- ✅ **C5-no-first-selection-on-ambiguity**：同实例号多指纹冲突时链接待核，不猜选第一份 — 1 条链接进入待核并列出全部候选指纹组
- ✅ **C6-date-never-parent-evidence**：XMP 保存日期只排序展示，不参与父稿推断 — reconcile 解析函数不接收日期字段；C 的日期最晚仍只按 DerivedFrom 系列原值裁定
- ✅ **C7-cycle-isolation-and-branch-evidence**：互指循环判冲突，同系列其他分支仍按各自实证单独裁定 — 本包无互指循环

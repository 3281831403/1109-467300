# 图库 XMP 父稿核对台账 — 系列 E：P↔Q 互指冲突，R 分支上下游单独实证

- 案例包：`series_e_conflict`（`/Users/guo/Documents/GSB/1109/batches/personal-116-20261204/control/questions/GSB1109-PERSONAL-59429/workspace/gallery_archive/packs/series_e_conflict`）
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
| `RCV-E-001`<br>pdfs/series-E/E-P.pdf | `E` → `P` | `2026-04-01T09:00:00` | 冲突：P -> Q 的实例关系与反向声明构成互指循环 （循环成员 P, Q），该对关系不能用于排版本先后 | **主 InstanceID**：`PDF object 5 0 R (/Root/Metadata)` · XPath `/x:xmpmeta[1]/rdf:RDF[1]/rdf:Description[1]/xmpMM:InstanceID[1]` · XMP 字节 794–832 · scope=`main-document`<br>**DerivedFrom(documentID='E', instanceID='Q')**：`PDF object 5 0 R (/Root/Metadata)` · XPath `/x:xmpmeta[1]/rdf:RDF[1]/rdf:Description[1]/xmpMM:DerivedFrom[1]` · XMP 字节 839–1061 · scope=`main-document` | `RCV-E-001` | ✅ `7b79bf10920f` |
| `RCV-E-002`<br>pdfs/series-E/E-Q.pdf | `E` → `Q` | `2026-04-05T09:00:00` | 冲突：Q -> P 的实例关系与反向声明构成互指循环 （循环成员 P, Q），该对关系不能用于排版本先后 | **主 InstanceID**：`PDF object 5 0 R (/Root/Metadata)` · XPath `/x:xmpmeta[1]/rdf:RDF[1]/rdf:Description[1]/xmpMM:InstanceID[1]` · XMP 字节 794–832 · scope=`main-document`<br>**DerivedFrom(documentID='E', instanceID='P')**：`PDF object 5 0 R (/Root/Metadata)` · XPath `/x:xmpmeta[1]/rdf:RDF[1]/rdf:Description[1]/xmpMM:DerivedFrom[1]` · XMP 字节 839–1061 · scope=`main-document` | `RCV-E-002` | ✅ `9b56d6189dac` |
| `RCV-E-003`<br>pdfs/series-E/E-R.pdf | `E` → `R` | `2026-04-10T09:00:00` | 确切父稿：实例 Q（系列 E） = 同物理实例送件 RCV-E-002；入仓指纹 sha256:9b56d6189dac… 已核验；链接依据为本 PDF 原 XMP 中 main rdf:Description 的 xmpMM:DerivedFrom 结构化原值 | **主 InstanceID**：`PDF object 5 0 R (/Root/Metadata)` · XPath `/x:xmpmeta[1]/rdf:RDF[1]/rdf:Description[1]/xmpMM:InstanceID[1]` · XMP 字节 794–832 · scope=`main-document`<br>**DerivedFrom(documentID='E', instanceID='Q')**：`PDF object 5 0 R (/Root/Metadata)` · XPath `/x:xmpmeta[1]/rdf:RDF[1]/rdf:Description[1]/xmpMM:DerivedFrom[1]` · XMP 字节 839–1061 · scope=`main-document` | `RCV-E-003` | ✅ `28bc6dda2488` |

## 入仓指纹与同物理实例分组

| 物理指纹组 | SHA-256 | 组内送件号 | 组内文件 | XMP 主实例号 |
| --- | --- | --- | --- | --- |
| `FP-28bc6dda2488` | `28bc6dda2488c8aa64ab6c9097ab95de7452074af670e5bf02b5259760542c03` | `RCV-E-003` | pdfs/series-E/E-R.pdf | `R` |
| `FP-7b79bf10920f` | `7b79bf10920f5c26a61d0a8b883c97afae23ecf97b9318b604e1b19b300e979a` | `RCV-E-001` | pdfs/series-E/E-P.pdf | `P` |
| `FP-9b56d6189dac` | `9b56d6189daca3a92441e9bccfdd72fb5f60e64cc0b63638bb248181475b2eba` | `RCV-E-002` | pdfs/series-E/E-Q.pdf | `Q` |

## 实例关系冲突与分支核对

检测到明确互指的实例循环（冲突对，不排版本先后）：

- 循环：`P` → `Q` → `P`

逐条父稿链接裁定：

| 子稿送件 | 子实例 | DerivedFrom 结构化原值 | 解析状态 | 图状态 | 裁定 |
| --- | --- | --- | --- | --- | --- |
| `RCV-E-001` | `P` | doc=E, inst=Q | exact | cycle-conflict | 冲突：P -> Q 的实例关系与反向声明构成互指循环 （循环成员 P, Q），该对关系不能用于排版本先后 |
| `RCV-E-002` | `Q` | doc=E, inst=P | exact | cycle-conflict | 冲突：Q -> P 的实例关系与反向声明构成互指循环 （循环成员 P, Q），该对关系不能用于排版本先后 |
| `RCV-E-003` | `R` | doc=E, inst=Q | exact | ok | 确切父稿：实例 Q（系列 E） = 同物理实例送件 RCV-E-002；入仓指纹 sha256:9b56d6189dac… 已核验；链接依据为本 PDF 原 XMP 中 main rdf:Description 的 xmpMM:DerivedFrom 结构化原值 |

## 上下游索引（按 DerivedFrom 实证边反查）

上游（每份主稿声明的父稿指向）：

- 送件 `RCV-E-001`（主实例 `P`） → 父稿实例 `Q`：解析 `exact` / 图状态 `cycle-conflict`
- 送件 `RCV-E-002`（主实例 `Q`） → 父稿实例 `P`：解析 `exact` / 图状态 `cycle-conflict`
- 送件 `RCV-E-003`（主实例 `R`） → 父稿实例 `Q`：解析 `exact` / 图状态 `ok`

下游（按被引用的父稿实例反查同系列分支）：

| 父稿实例 | 下游送件号 | 下游主实例 | 链接解析 | 图状态 |
| --- | --- | --- | --- | --- |
| `P` | `RCV-E-002` | `Q` | exact | cycle-conflict |
| `Q` | `RCV-E-001` | `P` | exact | cycle-conflict |
| `Q` | `RCV-E-003` | `R` | exact | ok |

## 原 XMP 声明位置明细（pypdf RDF DOM 枚举）

### 送件 `RCV-E-001` — `pdfs/series-E/E-P.pdf`

- pypdf 普通读法：`xmpmm_document_id='E'`，`xmpmm_instance_id='P'`；`xmp_modify_date='2026-04-01T09:00:00'`；Metadata 对象：PDF object 5 0 R (/Root/Metadata)
- 整份 XMP 流 SHA-256：`14e9d396cb55e71fa849a2d384b0f38675cd9b3f6e66016ffb1a73ddbac94923`

同名 ID 声明（含嵌入资源）：

  - `xmpMM:DocumentID = 'E'` — scope `main-document`；`PDF object 5 0 R (/Root/Metadata)` · XPath `/x:xmpmeta[1]/rdf:RDF[1]/rdf:Description[1]/xmpMM:DocumentID[1]` · XMP 字节 749–787 · scope=`main-document`
    - 原文片段：`<xmpMM:DocumentID>E</xmpMM:DocumentID>`
  - `xmpMM:InstanceID = 'P'` — scope `main-document`；`PDF object 5 0 R (/Root/Metadata)` · XPath `/x:xmpmeta[1]/rdf:RDF[1]/rdf:Description[1]/xmpMM:InstanceID[1]` · XMP 字节 794–832 · scope=`main-document`
    - 原文片段：`<xmpMM:InstanceID>P</xmpMM:InstanceID>`

`xmpMM:DerivedFrom` 结构化原值：

  - DerivedFrom scope=`main-document`；`PDF object 5 0 R (/Root/Metadata)` · XPath `/x:xmpmeta[1]/rdf:RDF[1]/rdf:Description[1]/xmpMM:DerivedFrom[1]` · XMP 字节 839–1061 · scope=`main-document`
    - ResourceRef 原值：`stRef:documentID='E'`，`stRef:instanceID='Q'`
      - documentID 位置：`PDF object 5 0 R (/Root/Metadata)` · XPath `/x:xmpmeta[1]/rdf:RDF[1]/rdf:Description[1]/xmpMM:DerivedFrom[1]/rdf:Description[1]/stRef:documentID[1]` · XMP 字节 920–958 · scope=`main-document`
      - instanceID 位置：`PDF object 5 0 R (/Root/Metadata)` · XPath `/x:xmpmeta[1]/rdf:RDF[1]/rdf:Description[1]/xmpMM:DerivedFrom[1]/rdf:Description[1]/stRef:instanceID[1]` · XMP 字节 969–1007 · scope=`main-document`
    - 结构化 XML：`<xmpMM:DerivedFrom>
        <rdf:Description rdf:parseType="Resource">
          <stRef:documentID>E</stRef:documentID>
          <stRef:instanceID>Q</stRef:instanceID>
        </rdf:Description>
      </xmpMM:DerivedFrom>`

### 送件 `RCV-E-002` — `pdfs/series-E/E-Q.pdf`

- pypdf 普通读法：`xmpmm_document_id='E'`，`xmpmm_instance_id='Q'`；`xmp_modify_date='2026-04-05T09:00:00'`；Metadata 对象：PDF object 5 0 R (/Root/Metadata)
- 整份 XMP 流 SHA-256：`3e90c15a88f0b6ee8745620d842bf74196fe84a000a1611b151941cb2d1f43ee`

同名 ID 声明（含嵌入资源）：

  - `xmpMM:DocumentID = 'E'` — scope `main-document`；`PDF object 5 0 R (/Root/Metadata)` · XPath `/x:xmpmeta[1]/rdf:RDF[1]/rdf:Description[1]/xmpMM:DocumentID[1]` · XMP 字节 749–787 · scope=`main-document`
    - 原文片段：`<xmpMM:DocumentID>E</xmpMM:DocumentID>`
  - `xmpMM:InstanceID = 'Q'` — scope `main-document`；`PDF object 5 0 R (/Root/Metadata)` · XPath `/x:xmpmeta[1]/rdf:RDF[1]/rdf:Description[1]/xmpMM:InstanceID[1]` · XMP 字节 794–832 · scope=`main-document`
    - 原文片段：`<xmpMM:InstanceID>Q</xmpMM:InstanceID>`

`xmpMM:DerivedFrom` 结构化原值：

  - DerivedFrom scope=`main-document`；`PDF object 5 0 R (/Root/Metadata)` · XPath `/x:xmpmeta[1]/rdf:RDF[1]/rdf:Description[1]/xmpMM:DerivedFrom[1]` · XMP 字节 839–1061 · scope=`main-document`
    - ResourceRef 原值：`stRef:documentID='E'`，`stRef:instanceID='P'`
      - documentID 位置：`PDF object 5 0 R (/Root/Metadata)` · XPath `/x:xmpmeta[1]/rdf:RDF[1]/rdf:Description[1]/xmpMM:DerivedFrom[1]/rdf:Description[1]/stRef:documentID[1]` · XMP 字节 920–958 · scope=`main-document`
      - instanceID 位置：`PDF object 5 0 R (/Root/Metadata)` · XPath `/x:xmpmeta[1]/rdf:RDF[1]/rdf:Description[1]/xmpMM:DerivedFrom[1]/rdf:Description[1]/stRef:instanceID[1]` · XMP 字节 969–1007 · scope=`main-document`
    - 结构化 XML：`<xmpMM:DerivedFrom>
        <rdf:Description rdf:parseType="Resource">
          <stRef:documentID>E</stRef:documentID>
          <stRef:instanceID>P</stRef:instanceID>
        </rdf:Description>
      </xmpMM:DerivedFrom>`

### 送件 `RCV-E-003` — `pdfs/series-E/E-R.pdf`

- pypdf 普通读法：`xmpmm_document_id='E'`，`xmpmm_instance_id='R'`；`xmp_modify_date='2026-04-10T09:00:00'`；Metadata 对象：PDF object 5 0 R (/Root/Metadata)
- 整份 XMP 流 SHA-256：`631d3a780bfd736c728ddb067bd36e9b7df05f3db17f3264108e6535433beeb9`

同名 ID 声明（含嵌入资源）：

  - `xmpMM:DocumentID = 'E'` — scope `main-document`；`PDF object 5 0 R (/Root/Metadata)` · XPath `/x:xmpmeta[1]/rdf:RDF[1]/rdf:Description[1]/xmpMM:DocumentID[1]` · XMP 字节 749–787 · scope=`main-document`
    - 原文片段：`<xmpMM:DocumentID>E</xmpMM:DocumentID>`
  - `xmpMM:InstanceID = 'R'` — scope `main-document`；`PDF object 5 0 R (/Root/Metadata)` · XPath `/x:xmpmeta[1]/rdf:RDF[1]/rdf:Description[1]/xmpMM:InstanceID[1]` · XMP 字节 794–832 · scope=`main-document`
    - 原文片段：`<xmpMM:InstanceID>R</xmpMM:InstanceID>`

`xmpMM:DerivedFrom` 结构化原值：

  - DerivedFrom scope=`main-document`；`PDF object 5 0 R (/Root/Metadata)` · XPath `/x:xmpmeta[1]/rdf:RDF[1]/rdf:Description[1]/xmpMM:DerivedFrom[1]` · XMP 字节 839–1061 · scope=`main-document`
    - ResourceRef 原值：`stRef:documentID='E'`，`stRef:instanceID='Q'`
      - documentID 位置：`PDF object 5 0 R (/Root/Metadata)` · XPath `/x:xmpmeta[1]/rdf:RDF[1]/rdf:Description[1]/xmpMM:DerivedFrom[1]/rdf:Description[1]/stRef:documentID[1]` · XMP 字节 920–958 · scope=`main-document`
      - instanceID 位置：`PDF object 5 0 R (/Root/Metadata)` · XPath `/x:xmpmeta[1]/rdf:RDF[1]/rdf:Description[1]/xmpMM:DerivedFrom[1]/rdf:Description[1]/stRef:instanceID[1]` · XMP 字节 969–1007 · scope=`main-document`
    - 结构化 XML：`<xmpMM:DerivedFrom>
        <rdf:Description rdf:parseType="Resource">
          <stRef:documentID>E</stRef:documentID>
          <stRef:instanceID>Q</stRef:instanceID>
        </rdf:Description>
      </xmpMM:DerivedFrom>`

## 自动核对项

- ✅ **C1-pypdf-xmp-read-port**：主/实例号一律经 pypdf PdfReader.xmp_metadata 普通属性读取 — 每个送件都成功通过 pypdf XmpInformation 读取 xmpmm_document_id/xmpmm_instance_id
- ✅ **C2-intake-fingerprint-verified**：只接受入仓方已验文件指纹（重算 SHA-256 与 manifest 一致） — 全部送件指纹核验通过
- ✅ **C3-derivedfrom-structured-only**：父稿只取自原包 main Description 的 DerivedFrom 结构化原值 — 所有进入裁定的父稿链接均带 DerivedFrom XPath 与结构化 stRef 原值
- ✅ **C4-embedded-resource-not-identity**：嵌入资源自带命名空间的同名 InstanceID 不得覆盖主文档实例号 — pypdf 普通读法返回的主实例号与 main-document 声明一致；嵌入资源声明仅作位置留证
- ✅ **C5-no-first-selection-on-ambiguity**：同实例号多指纹冲突时链接待核，不猜选第一份 — 本包无实例号多指纹冲突
- ✅ **C6-date-never-parent-evidence**：XMP 保存日期只排序展示，不参与父稿推断 — reconcile 解析函数不接收日期字段；C 的日期最晚仍只按 DerivedFrom 系列原值裁定
- ✅ **C7-cycle-isolation-and-branch-evidence**：互指循环判冲突，同系列其他分支仍按各自实证单独裁定 — 检测到循环 [['P', 'Q']]；循环边标记 cycle-conflict，其余边保持 exact 裁定

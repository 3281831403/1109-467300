# GSB1109-PERSONAL-59429 图库 XMP 父稿核对总报告

本报告由 `gallery_archive` 审计包基于 **pypdf 7.1.1 的 XMP 读口** 生成：主稿身份使用 `PdfReader.xmp_metadata` 的普通属性读法，父稿只采用原包 `xmpMM:DerivedFrom` 结构化原值与入仓方已验 SHA-256 指纹。日期不参与父稿推断。

## 一、裁定规则

- 主稿身份以原 PDF 经 pypdf `PdfReader.xmp_metadata` 的普通属性 `xmpmm_document_id` / `xmpmm_instance_id` 为准（DocumentID=系列号，InstanceID=某次实存）。
- 父稿只接受原包 XMP 中主 `rdf:Description` 的 `xmpMM:DerivedFrom` 结构化原值（`stRef:documentID` / `stRef:instanceID`），不使用日期先后或全局 XML 扫描猜测。
- 物理实例以入仓方已验文件指纹（重算 SHA-256 与入仓 manifest 一致）锚定；同指纹文件的不同送件号归为同一物理实例。
- 同一 InstanceID 被多个不同指纹的物理送件声明时，相关父稿链接判为待核，列出全部候选，绝不猜选第一份。
- XMP 保存/修改日期仅作展示与排序参考；日期更晚不构成父稿证据。
- 主 Description 内嵌入资源自带命名空间声明的同名 InstanceID 只作位置留证，不覆盖主文档实例号。
- 实例互指构成循环冲突时该对关系隔离；同系列其他分支按各自 DerivedFrom + 指纹证据单独裁定上下游。

## 二、各案例包主账汇总

### 案例包 `series_d` — 系列 D：原件 A/B/C 与同指纹 A 补送件（主案例）

| 主稿（送件号） | 系列 → 主实例 | 确切父稿或未证项 | 原 XMP 声明位置（关键） | 同物理实例送件号 |
| --- | --- | --- | --- | --- |
| `RCV-D-001` | `D` → `A` | 主稿 A（系列 D）无 DerivedFrom 父稿声明，按系列原件/根稿登记；同物理实例送件号 RCV-D-001, RCV-D-004 | 主InstanceID `PDF object 5 0 R (/Root/Metadata)` · XPath `/x:xmpmeta[1]/rdf:RDF[1]/rdf:Description[1]/xmpMM:InstanceID[1]` · XMP 字节 794–832 · scope=`main-document` | `RCV-D-001`, `RCV-D-004` |
| `RCV-D-002` | `D` → `B` | 确切父稿：实例 A（系列 D） = 同物理实例送件 RCV-D-001, RCV-D-004；入仓指纹 sha256:27a562515761… 已核验；链接依据为本 PDF 原 XMP 中 main rdf:Description 的 xmpMM:DerivedFrom 结构化原值 | 主InstanceID `PDF object 5 0 R (/Root/Metadata)` · XPath `/x:xmpmeta[1]/rdf:RDF[1]/rdf:Description[1]/xmpMM:InstanceID[1]` · XMP 字节 794–832 · scope=`main-document`<br>DerivedFrom `PDF object 5 0 R (/Root/Metadata)` · XPath `/x:xmpmeta[1]/rdf:RDF[1]/rdf:Description[1]/xmpMM:DerivedFrom[1]` · XMP 字节 839–1061 · scope=`main-document` | `RCV-D-002` |
| `RCV-D-003` | `D` → `C` | 未证项：DerivedFrom 结构化原值只写系列 DocumentID='D'，没有 stRef:instanceID；只能确定同系列，不能落到任何确切实存父稿 | 主InstanceID `PDF object 5 0 R (/Root/Metadata)` · XPath `/x:xmpmeta[1]/rdf:RDF[1]/rdf:Description[1]/xmpMM:InstanceID[1]` · XMP 字节 794–832 · scope=`main-document`<br>DerivedFrom `PDF object 5 0 R (/Root/Metadata)` · XPath `/x:xmpmeta[1]/rdf:RDF[1]/rdf:Description[1]/xmpMM:DerivedFrom[1]` · XMP 字节 839–1012 · scope=`main-document` | `RCV-D-003` |
| `RCV-D-004` | `D` → `A` | 主稿 A（系列 D）无 DerivedFrom 父稿声明，按系列原件/根稿登记；同物理实例送件号 RCV-D-001, RCV-D-004 | 主InstanceID `PDF object 5 0 R (/Root/Metadata)` · XPath `/x:xmpmeta[1]/rdf:RDF[1]/rdf:Description[1]/xmpMM:InstanceID[1]` · XMP 字节 794–832 · scope=`main-document` | `RCV-D-001`, `RCV-D-004` |

详细台账见 `series_d/LEDGER.md` 与 `series_d/ledger.json`。

### 案例包 `series_d_fp_mismatch` — 系列 D 异指纹分支：A 声明冲突下 B→A 链接待核

| 主稿（送件号） | 系列 → 主实例 | 确切父稿或未证项 | 原 XMP 声明位置（关键） | 同物理实例送件号 |
| --- | --- | --- | --- | --- |
| `RCV-FP-001` | `D` → `A` | 主稿 A（系列 D）无 DerivedFrom 父稿声明，按系列原件/根稿登记 | 主InstanceID `PDF object 5 0 R (/Root/Metadata)` · XPath `/x:xmpmeta[1]/rdf:RDF[1]/rdf:Description[1]/xmpMM:InstanceID[1]` · XMP 字节 794–832 · scope=`main-document` | `RCV-FP-001` |
| `RCV-FP-002` | `D` → `B` | 待核：DerivedFrom 指向实例 'A'，但该实例号被 2 个不同指纹的物理送件组同时声明（指纹组 FP-27a562515761（sha256:27a562515761…，送件 RCV-FP-001）；指纹组 FP-51f2a313749e（sha256:51f2a313749e…，送件 RCV-FP-004））；指纹冲突未排除前不得锚定父稿，解析器不猜测、不取看到的第一份 | 主InstanceID `PDF object 5 0 R (/Root/Metadata)` · XPath `/x:xmpmeta[1]/rdf:RDF[1]/rdf:Description[1]/xmpMM:InstanceID[1]` · XMP 字节 794–832 · scope=`main-document`<br>DerivedFrom `PDF object 5 0 R (/Root/Metadata)` · XPath `/x:xmpmeta[1]/rdf:RDF[1]/rdf:Description[1]/xmpMM:DerivedFrom[1]` · XMP 字节 839–1061 · scope=`main-document` | `RCV-FP-002` |
| `RCV-FP-003` | `D` → `C` | 未证项：DerivedFrom 结构化原值只写系列 DocumentID='D'，没有 stRef:instanceID；只能确定同系列，不能落到任何确切实存父稿 | 主InstanceID `PDF object 5 0 R (/Root/Metadata)` · XPath `/x:xmpmeta[1]/rdf:RDF[1]/rdf:Description[1]/xmpMM:InstanceID[1]` · XMP 字节 794–832 · scope=`main-document`<br>DerivedFrom `PDF object 5 0 R (/Root/Metadata)` · XPath `/x:xmpmeta[1]/rdf:RDF[1]/rdf:Description[1]/xmpMM:DerivedFrom[1]` · XMP 字节 839–1012 · scope=`main-document` | `RCV-FP-003` |
| `RCV-FP-004` | `D` → `A` | 主稿 A（系列 D）无 DerivedFrom 父稿声明，按系列原件/根稿登记 | 主InstanceID `PDF object 6 0 R (/Root/Metadata)` · XPath `/x:xmpmeta[1]/rdf:RDF[1]/rdf:Description[1]/xmpMM:InstanceID[1]` · XMP 字节 794–832 · scope=`main-document` | `RCV-FP-004` |

详细台账见 `series_d_fp_mismatch/LEDGER.md` 与 `series_d_fp_mismatch/ledger.json`。

### 案例包 `series_e_conflict` — 系列 E：P↔Q 互指冲突，R 分支上下游单独实证

| 主稿（送件号） | 系列 → 主实例 | 确切父稿或未证项 | 原 XMP 声明位置（关键） | 同物理实例送件号 |
| --- | --- | --- | --- | --- |
| `RCV-E-001` | `E` → `P` | 冲突：P -> Q 的实例关系与反向声明构成互指循环 （循环成员 P, Q），该对关系不能用于排版本先后 | 主InstanceID `PDF object 5 0 R (/Root/Metadata)` · XPath `/x:xmpmeta[1]/rdf:RDF[1]/rdf:Description[1]/xmpMM:InstanceID[1]` · XMP 字节 794–832 · scope=`main-document`<br>DerivedFrom `PDF object 5 0 R (/Root/Metadata)` · XPath `/x:xmpmeta[1]/rdf:RDF[1]/rdf:Description[1]/xmpMM:DerivedFrom[1]` · XMP 字节 839–1061 · scope=`main-document` | `RCV-E-001` |
| `RCV-E-002` | `E` → `Q` | 冲突：Q -> P 的实例关系与反向声明构成互指循环 （循环成员 P, Q），该对关系不能用于排版本先后 | 主InstanceID `PDF object 5 0 R (/Root/Metadata)` · XPath `/x:xmpmeta[1]/rdf:RDF[1]/rdf:Description[1]/xmpMM:InstanceID[1]` · XMP 字节 794–832 · scope=`main-document`<br>DerivedFrom `PDF object 5 0 R (/Root/Metadata)` · XPath `/x:xmpmeta[1]/rdf:RDF[1]/rdf:Description[1]/xmpMM:DerivedFrom[1]` · XMP 字节 839–1061 · scope=`main-document` | `RCV-E-002` |
| `RCV-E-003` | `E` → `R` | 确切父稿：实例 Q（系列 E） = 同物理实例送件 RCV-E-002；入仓指纹 sha256:9b56d6189dac… 已核验；链接依据为本 PDF 原 XMP 中 main rdf:Description 的 xmpMM:DerivedFrom 结构化原值 | 主InstanceID `PDF object 5 0 R (/Root/Metadata)` · XPath `/x:xmpmeta[1]/rdf:RDF[1]/rdf:Description[1]/xmpMM:InstanceID[1]` · XMP 字节 794–832 · scope=`main-document`<br>DerivedFrom `PDF object 5 0 R (/Root/Metadata)` · XPath `/x:xmpmeta[1]/rdf:RDF[1]/rdf:Description[1]/xmpMM:DerivedFrom[1]` · XMP 字节 839–1061 · scope=`main-document` | `RCV-E-003` |

详细台账见 `series_e_conflict/LEDGER.md` 与 `series_e_conflict/ledger.json`。

互指循环：
- `P` → `Q` → `P`

## 三、结论对照题目场景

1. **系列 D 原件 A/B/C**：`RCV-D-001/004` 为同指纹 A 的两次送件；B 的主实例经 pypdf 普通读法确认为 `B`（其 XMP 内嵌资源自带命名空间声明的 `InstanceID=C` 仅为嵌入声明，不改变主账），其 `DerivedFrom` 结构化原值 `{DocumentID:D, InstanceID:A}` 把 B 的确切父稿锚到已验指纹的物理 A 组。
2. **C 只写系列 D**：`DerivedFrom` 仅有 `DocumentID=D`、无实例号；C 的保存日期最晚（2026-03-20）也不把 B 推成父稿，裁定为**未证（仅系列）**。
3. **补来的 A 声明件**：同指纹分支中 `RCV-D-004` 与 `RCV-D-001` 字节相同，归为 A 的同一物理实例的另一个送件号；异指纹分支（`series_d_fp_mismatch`）中两份不同指纹文件同声明实例 A，B→A 链接判**待核**并列出全部候选，不猜选第一份。
4. **系列 E 互指冲突组**：P↔Q 的 DerivedFrom 互相指向，判循环冲突并隔离；同系列分支 R 的 `DerivedFrom={E,Q}` 仍单独锚定到 `RCV-E-002`（Q，指纹已验），R→Q 上游与 Q→R 下游均可独立核对。

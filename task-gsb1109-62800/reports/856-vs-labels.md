# 可读小 856 × 现场原标签 对照（GSB1109-PERSONAL-62800）

本对照由 `scripts/render_comparison.rb` 用 **Stupidedi** 打开 `edi/combined-month-end.856.edi` 后生成；
HL 序号、HL02 父指针、TD1/REF 均取自 Stupidedi 解析树，标签字段取自 `evidence/labels.json`，逐件数取自 `evidence/unloading-list.csv`。
纯文本可读树另见 `reports/combined-856-readable.txt`；机器复核见 `reports/audit-report.md`。

## 一、合档 856 可读树（Stupidedi 解析，按 HL 真实父指针缩进）

```text
GSB1109-PERSONAL-62800  月底合档 856 —— Stupidedi 解析后的可读视图（小 856）
文件: task-gsb1109-62800/edi/combined-month-end.856.edi
解析: Stupidedi Config.contrib(Config.default) / X12 004010 SH856；14 个 HL，0 无效段
信封: ISA 控制 000000003 | GS=SH 组控制 000000003 | ST=856 控制 000003 | BSN 00 SHP-M-2611 20261207/1800
读法: HL 行首为合档全局序号；“父→”即 HL02 真实父指针；缩进按父链深度；TD1 为包装层签量；REF 为码/封签/关系/映射。

■ HL C01 〔S 发货根〕  (EDI 第 6 行)  父→—(根)
  原段: HL*C01**S*1~
  · [7W 列车识别] G1109   〔Same train 同一列车〕
  · [BM 运单号] WB-G1109-2611   〔Same waybill 同一运单〕
  · 明示同一关系: REL-TRAIN-G1109   〔Explicit same-train relation 两交接批明示同一列车关系〕
  · 文档: COMBINED-856-62800   〔Month-end combined 月底合档〕
  · 合并托运: CONS-G1109   〔Consignment 列车交接合并〕
  · 月份: 2026-11   〔Accounting month 2026-11〕
  · 来源文件: EDI-A+EDI-B   〔Merged from two standalone 两份单用〕

  ■ HL C02 〔O 交接批分支〕  节点=HB-A  (EDI 第 14 行)  父→C01
    原段: HL*C02*C01*O*1~
    · 节点: HB-A   〔Old batch branch 旧批分支〕
    · 交接批: HB-20261128-A   〔Handover batch A 旧批 C07〕
    · [SI 源 ASN/发货号] ASN-A-261128   〔Source ASN A 旧单〕
    · [SS 分车厢分批号] G1109-SPLIT-1OF2   〔Split 1 of 2〕
    · 来源文件: A-OLD   〔Source file asn-batch-a-old.856.edi〕
    · 源HL映射: A / 1   〔Renumbered from source A HL 1〕

    ■ HL C03 〔P 包装节点〕  节点=PAL-A-01  (EDI 第 21 行)  父→C02  TD1=PLT(托盘)×1
      原段: HL*C03*C02*P*1~
      · 节点: PAL-A-01   〔Pallet node 托盘节点〕
      · [08 托盘/箱包装码] PAL-1109-A1   〔Pallet code 托盘码〕
      · 包装层: PALLET   〔Layer 托盘〕
      · [LS 原标签条码码] LBL-PAL-A01   〔Verified pallet label 已核〕
      · 源HL映射: A / 2   〔From A HL 2〕

      ■ HL C04 〔P 包装节点〕  节点=BOX-A-204  (EDI 第 28 行)  父→C03  TD1=BOX(箱)×10
        原段: HL*C04*C03*P*1~
        · 节点: BOX-A-204   〔Original box node 原箱节点〕
        · [08 托盘/箱包装码] BX-A204-7710   〔Box code 箱码〕
        · 包装层: BOX   〔Layer 原箱〕
        · [LS 原标签条码码] LBL-BX-A204-7710   〔Verified box label 已核 箱底10〕
        · 到件箱底: 10   〔As-received bottom 到件箱底=10〕
        · [SN 封签号] SEAL-A-9002   〔Partial seal 部分封签〕
        · 封签覆盖: PIECE / PC-A204-0203   〔Covers one piece only 只签一件〕
        · 已签包装量: 1   〔Signed qty 已签=1〕
        · 上层签认: SIG-OLD-A   〔Old sign-off 旧批签认〕
        · 冲突标记: CF-62800-01   〔Conflict anchored at old segment 旧批原段冲突〕
        · 源HL映射: A / 3   〔From A HL 3〕

        ■ HL C05 〔P 包装节点〕  节点=BAG-A204-02  (EDI 第 41 行)  父→C04  TD1=BAG(袋)×6
          原段: HL*C05*C04*P*0~
          · 节点: BAG-A204-02   〔Locked same-sub-number bag 同号锁定袋〕
          · [SE 袋实例序列号] BAG-A204-02   〔Bag instance 独立袋码〕
          · [LS 原标签条码码] LBL-BAG-A204-02   〔Unverified label 原标签未核〕
          · 显示子号: SUB-07   〔Same display sub-number 编号相同〕
          · 原标签核验: 0   〔Not verified 未核〕
          · 换父策略: LOCK-ORIGINAL   〔Explicit deny move 明确不准挪 父=C04〕
          · 冲突标记: CF-62800-01   〔Conflict collision node 冲突点〕
          · 源HL映射: A / 5   〔From A HL 5〕

      ■ HL C06 〔P 包装节点〕  节点=BOX-A-205  (EDI 第 51 行)  父→C03  TD1=BOX(箱)×8
        原段: HL*C06*C03*P*1~
        · 节点: BOX-A-205   〔Box node 箱节点〕
        · [08 托盘/箱包装码] BX-A205-7711   〔Box code 箱码〕
        · 包装层: BOX   〔Layer 箱〕
        · [LS 原标签条码码] LBL-BX-A205-7711   〔Verified label 已核 箱底8〕
        · 箱底数: 8   〔Box bottom 箱底=8〕
        · [SN 封签号] SEAL-A-9001   〔Whole-box seal 整箱封签〕
        · 封签覆盖: TOTAL   〔Total coverage 签总量〕
        · 已签包装量: 8   〔Signed qty 已签=8〕
        · 源HL映射: A / 6   〔From A HL 6〕

        ■ HL C07 〔P 包装节点〕  节点=BAG-A205-01  (EDI 第 62 行)  父→C06  TD1=BAG(袋)×5
          原段: HL*C07*C06*P*0~
          · 节点: BAG-A205-01   〔Bag node 袋节点〕
          · [SE 袋实例序列号] BAG-A205-01   〔Bag code 袋码〕
          · [LS 原标签条码码] LBL-BAG-A205-01   〔Verified label 已核〕
          · 显示子号: SUB-11   〔Sub-number 子号〕
          · 原标签核验: 1   〔Verified 已核〕
          · 源HL映射: A / 7   〔From A HL 7〕

        ■ HL C08 〔P 包装节点〕  节点=BAG-A205-02  (EDI 第 70 行)  父→C06  TD1=BAG(袋)×3
          原段: HL*C08*C06*P*0~
          · 节点: BAG-A205-02   〔Bag node 袋节点〕
          · [SE 袋实例序列号] BAG-A205-02   〔Bag code 袋码〕
          · [LS 原标签条码码] LBL-BAG-A205-02   〔Unverified label 未核〕
          · 显示子号: SUB-12   〔Sub-number 子号〕
          · 原标签核验: 0   〔Not verified 未核〕
          · 源HL映射: A / 8   〔From A HL 8〕

  ■ HL C09 〔O 交接批分支〕  节点=HB-B  (EDI 第 78 行)  父→C01
    原段: HL*C09*C01*O*1~
    · 节点: HB-B   〔New batch branch 新批分支〕
    · 交接批: HB-20261130-B   〔Handover batch B 新批 C09〕
    · [SI 源 ASN/发货号] ASN-B-261130   〔Source ASN B 新单〕
    · [SS 分车厢分批号] G1109-SPLIT-2OF2   〔Split 2 of 2〕
    · 来源文件: B-NEW   〔Source file asn-batch-b-new.856.edi〕
    · 源HL映射: B / 1   〔Renumbered from source B HL 1〕

    ■ HL C10 〔P 包装节点〕  节点=PAL-B-02  (EDI 第 85 行)  父→C09  TD1=PLT(托盘)×1
      原段: HL*C10*C09*P*1~
      · 节点: PAL-B-02   〔Pallet node 托盘节点〕
      · [08 托盘/箱包装码] PAL-1109-B2   〔Pallet code 托盘码〕
      · 包装层: PALLET   〔Layer 托盘〕
      · [LS 原标签条码码] LBL-PAL-B02   〔Verified pallet label 已核〕
      · 源HL映射: B / 2   〔From B HL 2〕

      ■ HL C11 〔P 包装节点〕  节点=BOX-B-310  (EDI 第 92 行)  父→C10  TD1=BOX(箱)×5
        原段: HL*C11*C10*P*1~
        · 节点: BOX-B-310   〔Extra formal parent 正式上级箱〕
        · [08 托盘/箱包装码] BX-B310-8820   〔Formal box code 箱码〕
        · 包装层: FORMAL-BOX   〔New formal parent layer 新正式父层〕
        · [LS 原标签条码码] LBL-BX-B310-8820   〔Verified label 已核 原生箱底5〕
        · 到件箱底: 5   〔Native bottom 原生箱底=5〕
        · [SN 封签号] SEAL-B-9101   〔Whole-box seal 整箱封签〕
        · 封签覆盖: TOTAL   〔Total coverage 签总量〕
        · 已签包装量: 5   〔Signed qty 已签=5〕
        · 上层签认: SIG-NEW-B   〔New sign-off 新批签认〕
        · 冲突标记: CF-62800-01   〔Conflict new side 冲突新批侧〕
        · 节点角色: NEW-FORMAL-PARENT   〔Designated move target 换父目标〕
        · 源HL映射: B / 3   〔From B HL 3〕

        ■ HL C12 〔P 包装节点〕  节点=BAG-B310-01  (EDI 第 106 行)  父→C11  TD1=BAG(袋)×3
          原段: HL*C12*C11*P*0~
          · 节点: BAG-B310-01   〔Bag node 袋节点〕
          · [SE 袋实例序列号] BAG-B310-01   〔Bag code 袋码〕
          · [LS 原标签条码码] LBL-BAG-B310-01   〔Verified label 已核〕
          · 显示子号: SUB-21   〔Sub-number 子号〕
          · 原标签核验: 1   〔Verified 已核〕
          · 源HL映射: B / 4   〔From B HL 4〕

        ■ HL C13 〔P 包装节点〕  节点=BAG-B310-02  (EDI 第 114 行)  父→C11  TD1=BAG(袋)×2
          原段: HL*C13*C11*P*0~
          · 节点: BAG-B310-02   〔Bag node 袋节点〕
          · [SE 袋实例序列号] BAG-B310-02   〔Bag code 袋码〕
          · [LS 原标签条码码] LBL-BAG-B310-02   〔Verified label 已核〕
          · 显示子号: SUB-22   〔Sub-number 子号〕
          · 原标签核验: 1   〔Verified 已核〕
          · 源HL映射: B / 5   〔From B HL 5〕

        ■ HL C14 〔P 包装节点〕  节点=BAG-A204-01  (EDI 第 122 行)  父→C11  TD1=BAG(袋)×4
          原段: HL*C14*C11*P*0~
          · 节点: BAG-A204-01   〔Movable same-sub bag 可换父同号袋〕
          · [SE 袋实例序列号] BAG-A204-01   〔Bag instance 独立袋码〕
          · [LS 原标签条码码] LBL-BAG-A204-01   〔Verified original label 已核原标签〕
          · 显示子号: SUB-07   〔Same display sub-number 编号相同〕
          · 原标签核验: 1   〔Verified 已核〕
          · [SN 封签号] SEAL-A-9003   〔Bag-total seal follows bag 封签随袋〕
          · 封签覆盖: TOTAL   〔Total coverage 签总量〕
          · 已签包装量: 4   〔Signed qty 已签=4〕
          · 换父策略: MOVED-FORMAL   〔Moved per config 按配置换父〕
          · 换父前合档HL: C04   〔Original combined parent 原父=C04〕
          · 换父授权关系: REL-XFER-01   〔Explicit handover identity 明示同一关系〕
          · 源HL映射: A / 4   〔From A HL 4〕
```

## 二、包装节点 ↔ 原标签逐条对照

| 包装层 | 合档 HL（行） | HL02 父指针 | TD1 签量 | 856 包装码(08/SE) | 原标签码 | 标签种类 | 标签印刷关键内容 | 原标签核验 | 逐件卸车单数 | 源单原段定位 | 对照结论 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 托盘标签 | `C03`（L21） | `C02` | PLT×1 | PAL-1109-A1 | `LBL-PAL-A01` | 托盘标签 | PALLET / CODE=PAL-1109-A1 / TRAIN=G1109 / CAR=C07 / HB=HB-20261128-A / WH=DC-GSB-HD-01 | ✅ 已核 | — | `asn-batch-a-old.856.edi:13` HL2 | 码/标签/数量一致，可按配置参与合档 |
| 托盘标签 | `C10`（L85） | `C09` | PLT×1 | PAL-1109-B2 | `LBL-PAL-B02` | 托盘标签 | PALLET / CODE=PAL-1109-B2 / TRAIN=G1109 / CAR=C09 / HB=HB-20261130-B / WH=DC-GSB-HD-01 | ✅ 已核 | — | `asn-batch-b-new.856.edi:13` HL2 | 码/标签/数量一致，可按配置参与合档 |
| 箱标签 | `C04`（L28） | `C03` | BOX×10 | BX-A204-7710 | `LBL-BX-A204-7710` | 箱标签 | BOX / CODE=BX-A204-7710 / NODE=BOX-A-204 / TRAIN=G1109 / CAR=C07 / BOTTOM_QTY=10PCS / BAGS=BAG-A… | ✅ 已核 | 10 | `asn-batch-a-old.856.edi:18` HL3 | 码/标签/数量一致，可按配置参与合档 |
| 箱标签 | `C06`（L51） | `C03` | BOX×8 | BX-A205-7711 | `LBL-BX-A205-7711` | 箱标签 | BOX / CODE=BX-A205-7711 / NODE=BOX-A-205 / TRAIN=G1109 / CAR=C07 / BOTTOM_QTY=8PCS / BAGS=BAG-A2… | ✅ 已核 | 8 | `asn-batch-a-old.856.edi:47` HL6 | 码/标签/数量一致，可按配置参与合档 |
| 正式上级箱标签 | `C11`（L92） | `C10` | BOX×5 | BX-B310-8820 | `LBL-BX-B310-8820` | 正式上级箱标签 | FORMAL_BOX / CODE=BX-B310-8820 / NODE=BOX-B-310 / TRAIN=G1109 / CAR=C09 / BOTTOM_QTY=5PCS / BAGS… | ✅ 已核 | 5 | `asn-batch-b-new.856.edi:18` HL3 | 码/标签/数量一致，可按配置参与合档 |
| 袋标签 | `C14`（L122） | `C11` | BAG×4 | BAG-A204-01 | `LBL-BAG-A204-01` | 袋标签 | BAG / INSTANCE=BAG-A204-01 / SUB_NO=SUB-07 / SKU=GSB-1109-A / QTY=4PCS / BOX=BX-A204-7710 / ORIG… | ✅ 已核 | 4 | `asn-batch-a-old.856.edi:29` HL4 | 码/标签/数量一致，可按配置参与合档 |
| 袋标签 | `C05`（L41） | `C04` | BAG×6 | BAG-A204-02 | `LBL-BAG-A204-02` | 袋标签 | BAG / INSTANCE=BAG-A204-02 / SUB_NO=SUB-07 / SKU=GSB-1109-A / QTY=6PCS / BOX=BX-A204-7710 / ORIG… | ⚠️ 未核/污损 | 6 | `asn-batch-a-old.856.edi:39` HL5 | 显示码可用但原标签未完成核验，按实例单独管控 |
| 袋标签 | `C07`（L62） | `C06` | BAG×5 | BAG-A205-01 | `LBL-BAG-A205-01` | 袋标签 | BAG / INSTANCE=BAG-A205-01 / SUB_NO=SUB-11 / SKU=GSB-1109-B / QTY=5PCS / BOX=BX-A205-7711 / ORIG… | ✅ 已核 | 5 | `asn-batch-a-old.856.edi:56` HL7 | 码/标签/数量一致，可按配置参与合档 |
| 袋标签 | `C08`（L70） | `C06` | BAG×3 | BAG-A205-02 | `LBL-BAG-A205-02` | 袋标签 | BAG / INSTANCE=BAG-A205-02 / SUB_NO=SUB-12 / SKU=GSB-1109-B / QTY=3PCS / BOX=BX-A205-7711 / ORIG… | ⚠️ 未核/污损 | 3 | `asn-batch-a-old.856.edi:62` HL8 | 显示码可用但原标签未完成核验，按实例单独管控 |
| 袋标签 | `C12`（L106） | `C11` | BAG×3 | BAG-B310-01 | `LBL-BAG-B310-01` | 袋标签 | BAG / INSTANCE=BAG-B310-01 / SUB_NO=SUB-21 / SKU=GSB-1109-C / QTY=3PCS / FORMAL_BOX=BX-B310-8820… | ✅ 已核 | 3 | `asn-batch-b-new.856.edi:29` HL4 | 码/标签/数量一致，可按配置参与合档 |
| 袋标签 | `C13`（L114） | `C11` | BAG×2 | BAG-B310-02 | `LBL-BAG-B310-02` | 袋标签 | BAG / INSTANCE=BAG-B310-02 / SUB_NO=SUB-22 / SKU=GSB-1109-C / QTY=2PCS / FORMAL_BOX=BX-B310-8820… | ✅ 已核 | 2 | `asn-batch-b-new.856.edi:35` HL5 | 码/标签/数量一致，可按配置参与合档 |

## 三、两个同显示子号 `SUB-07` 的袋并排复核（本次复核的双锚点）

| 维度 | 能换父的袋 | 编号相同却明确不准挪的袋 |
| --- | --- | --- |
| 袋实例码（SE） | `BAG-A204-01` | `BAG-A204-02` |
| 原标签码（LS） | `LBL-BAG-A204-01`（✅ 已核） | `LBL-BAG-A204-02`（⚠️ 污损未核） |
| 标签印刷显示子号 | SUB-07 | SUB-07 |
| 标签印刷数量 | 4 PCS | 6 PCS |
| 逐件卸车单件数 | 4 | 6 |
| 合档 HL / 行 | `C14`（L122） | `C05`（L41） |
| 合档 HL02 真实父指针 | `C11` = BOX-B-310（新批多出的正式上级 C11） | `C04` = BOX-A-204（旧批原箱 C04） |
| 父指针链 | C01 > C09 > C10 > C11 > C14 | C01 > C02 > C03 > C04 > C05 |
| 配置处置 | allowlist：凭 REL-XFER-01 + 标签已核 → MOVE | locked_instances：EXPLICIT_DENY_MOVE → 留在原父 |
| 封签覆盖 | `SEAL-A-9003` 签该袋总量 4 件，随袋换到新父链 | 箱节点 `SEAL-A-9002` 仅签其袋内 `PC-A204-0203` 1 件，封签锚定旧批原段 |
| 登记结论 | 独立件 1（C14），换父后数量 4 不变 | 独立件 2（C05），同码不合并、不挪父；冲突 CF-62800-01 已移交 |

## 四、两份源单用各自 HL 序号（互不沿用）

| 源单 | 文件 | ST 控制 | HL 序号（各自从 1 开始） | 节点数 |
| --- | --- | --- | --- | --- |
| 旧批 A（车厢 C07，2026-11-28） | `edi/asn-batch-a-old.856.edi` | `000001` | 1、2、3、4、5、6、7、8 | 8 |
| 新批 B（车厢 C09，2026-11-30） | `edi/asn-batch-b-new.856.edi` | `000002` | 1、2、3、4、5 | 5 |
| 月底合档 | `edi/combined-month-end.856.edi` | `000003` | C01、C02、C03、C04、C05、C06、C07、C08、C09、C10、C11、C12、C13、C14（全局重编号，HL02 重指合档父） | 14 |

源单中 A、B 都存在 `HL*3*2*P*1~`（各自第 18 行），但分属不同文件、不同实物（A=BOX-A-204，B=BOX-B-310）；
合档通过 `ZZ=MAP=A/3`、`ZZ=MAP=B/3` 与共享权威码把二者分别回溯，绝不按相同 HL 号或相同显示码合并。


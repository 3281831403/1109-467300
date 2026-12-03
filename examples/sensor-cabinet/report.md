# 旧传感器 BER 条目重新登记报告

- 柜号：`GSB1109-PERSONAL-59430-EXAMPLE-CABINET`
- 原卷：`examples/sensor-cabinet/cabinet.ber`（302 字节，sha256 `8a103131013deb151a8f98eef3b62e7eed36b17f4eca99a1d646af36b42bea6a`）
- 读取方式：交接器自卷首顺取一次（read_passes=1），边界取自 python-asn1 `Decoder._decode_tag/_decode_length` 原读取边界，未重写 BER。
- 工具：sensor_registry + python-asn1 3.3.0 boundary decoder
- 汇总：箱 5（确认 4 / 待证 1 / 跨版争议 0）；记录 8（已登记 5 / 待核 2 / 冲突挂起 1）；冲突签证 1 组。

**板版规格（路径 / 私有标签用途 / 已签版控条件）：**

- `OID_IMPLICIT` 一代记录板：同一自有标签 [7] 下写隐式对象号（OID 内容字节）；共享标签 `context:7/P`；负载解释=`oid`；登记模板=`sensor-oid-v1`；版控签证值=`oid`；规格路径=`boards/oid-implicit-board.md`。
- `INTEGER` 二代记录板：同一自有标签 [7] 下写整数（INTEGER 内容字节）；共享标签 `context:7/P`；负载解释=`integer`；登记模板=`sensor-int-v2`；版控签证值=`integer`；规格路径=`boards/integer-board.md`。

## BOX-A-SIGNED-SECOND · 尾签只核第二条 1.3.6.11

> 情形：前两条同标签负载 2b0601/2b060b；版控仅签 seq=2 的 OID 1.3.6.11；整箱同版，两条都采对象号版。

- 交接单允许板版：`OID_IMPLICIT`、`INTEGER`
- 外层原标签窗口：`[0,68) tag=e1·不定长`
- 内层记录容器窗口：`[2,54) tag=a2·不定长`
- 裁定：**采用版：OID_IMPLICIT**（签名确认，整箱同版传播）
  - 裁定依据：seq=2 的已签对象号 `1.3.6.11`（explicit_version_control，来源 `BOX-A-SIGNED-SECOND/explicit_version_control tag=context:12#1/entry#1(seq=2)`，签证值窗口 `[61,66) tag=06`）

| seq | 记录状态 | 原标签窗口（[start,end) / tag） | 负载 hex | 采用版对象号 | 登记项 | 正文窗口 |
|---|---|---|---|---|---|---|
| 1 | 已登记 | `[9,14) 87` | `2b0601` | `1.3.6.1` | REG-OLD-SENSOR-1.3.6.1 一代板·旧传感器对象弧 1.3.6.1 登记项（longest_arc_prefix, 前缀 1/3/6/1） | `[14,28] 424f44592d41312d30303031` |
| 2 | 已登记 | `[33,38) 87` | `2b060b` | `1.3.6.11` | REG-OLD-SENSOR-1.3.6.11 一代板·1.3.6.11 登记项（longest_arc_prefix, 前缀 1/3/6/11） | `[38,52] 424f44592d41322d30303032` |

<details><summary>箱尾版控签证明细（1 条）</summary>

- seq=2 oid 签 `1.3.6.11`；来源 `BOX-A-SIGNED-SECOND/explicit_version_control tag=context:12#1/entry#1(seq=2)`；值窗口 `[61,66) tag=06`

</details>

## BOX-B-UNSIGNED-DUAL · 缺第二条签证，两解并存

> 情形：与 A 相同的两个标签窗口但无版控签证；两版都可读时不得按登记命中数替整箱选版，保留两种真实解释待证。

- 交接单允许板版：`OID_IMPLICIT`、`INTEGER`
- 外层原标签窗口：`[68,124) tag=e1·不定长`
- 内层记录容器窗口：`[70,122) tag=a2·不定长`
- 裁定：**箱版待证**：无有效签证，两版仍都可读，保留两种真实解释

| seq | 记录状态 | 原标签窗口（[start,end) / tag） | 负载 hex | 采用版对象号 | 登记项 | 正文窗口 |
|---|---|---|---|---|---|---|
| 1 | 待证·两解并存 | `[77,82) 87` | `2b0601` | `—` | （待证，见两解） | `[82,96] 424f44592d42312d30303033` |
| 2 | 待证·两解并存 | `[101,106) 87` | `2b060b` | `—` | （待证，见两解） | `[106,120] 424f44592d42322d30303034` |

**该标签的两种真实解释（不按登记命中数选版）：**

- seq=1，原窗口 `[77,82) tag=87`，负载 `2b0601`：
  - `OID_IMPLICIT`（一代记录板：同一自有标签 [7] 下写隐式对象号（OID 内容字节））：对象号 `1.3.6.1`；登记项：REG-OLD-SENSOR-1.3.6.1 一代板·旧传感器对象弧 1.3.6.1 登记项（longest_arc_prefix, 前缀 1/3/6/1）
  - `INTEGER`（二代记录板：同一自有标签 [7] 下写整数（INTEGER 内容字节））：对象号 `2819585`；登记项：REG-INT-LEGACY-28195 二代板·旧整数号段 28195xx（longest_decimal_prefix, 前缀 28195）
- seq=2，原窗口 `[101,106) tag=87`，负载 `2b060b`：
  - `OID_IMPLICIT`（一代记录板：同一自有标签 [7] 下写隐式对象号（OID 内容字节））：对象号 `1.3.6.11`；登记项：REG-OLD-SENSOR-1.3.6.11 一代板·1.3.6.11 登记项（longest_arc_prefix, 前缀 1/3/6/11）
  - `INTEGER`（二代记录板：同一自有标签 [7] 下写整数（INTEGER 内容字节））：对象号 `2819595`；登记项：REG-INT-LEGACY-28195 二代板·旧整数号段 28195xx（longest_decimal_prefix, 前缀 28195）

## BOX-C-CONFLICT-VISA · 明确版控与追加签证冲突

> 情形：末尾明确版控签 seq=2=1.3.6.11；追加 [13] 签证签 seq=2=1.3.6.99；报原号、真实字节范围与冲突来源；邻箱继续可登。

- 交接单允许板版：`OID_IMPLICIT`、`INTEGER`
- 外层原标签窗口：`[124,214) tag=e1·不定长`
- 内层记录容器窗口：`[126,178) tag=a2·不定长`
- 裁定：**采用版：OID_IMPLICIT**（签名确认，整箱同版传播）
  - 裁定依据：seq=1 的已签对象号 `1.3.6.1`（explicit_version_control，来源 `BOX-C-CONFLICT-VISA/explicit_version_control tag=context:12#1/entry#1(seq=1)`，签证值窗口 `[185,190) tag=06`）
  - 裁定依据：seq=2 的已签对象号 `1.3.6.11`（explicit_version_control，来源 `BOX-C-CONFLICT-VISA/explicit_version_control tag=context:12#1/entry#2(seq=2)`，签证值窗口 `[195,200) tag=06`）

| seq | 记录状态 | 原标签窗口（[start,end) / tag） | 负载 hex | 采用版对象号 | 登记项 | 正文窗口 |
|---|---|---|---|---|---|---|
| 1 | 已登记 | `[133,138) 87` | `2b0601` | `1.3.6.1` | REG-OLD-SENSOR-1.3.6.1 一代板·旧传感器对象弧 1.3.6.1 登记项（longest_arc_prefix, 前缀 1/3/6/1） | `[138,152] 424f44592d43312d30303130` |
| 2 | 冲突挂起 | `[157,162) 87` | `2b060b` | `1.3.6.11` | REG-OLD-SENSOR-1.3.6.11 一代板·1.3.6.11 登记项（longest_arc_prefix, 前缀 1/3/6/11） | `[162,176] 424f44592d43322d30303131` |

**本箱冲突签证：**

- 冲突序号（原号）：seq=2；争议原标签真实字节范围：`[157,162) tag=87`；负载 `2b060b`。
  - 来源 `BOX-C-CONFLICT-VISA/explicit_version_control tag=context:12#1/entry#2(seq=2)`（explicit_version_control）：签 `1.3.6.11`，签证 TLV `06032b060b`，值窗口 `[195,200) tag=06`，容器窗口 `[178,200) tag=ac`
  - 来源 `BOX-C-CONFLICT-VISA/extra_attestation_visa tag=context:13#1/entry#1(seq=2)`（extra_attestation_visa）：签 `1.3.6.99`，签证 TLV `06032b0663`，值窗口 `[207,212) tag=06`，容器窗口 `[200,212) tag=ad`

## BOX-D-MULTIBYTE-OID · 首两弧合成值过一字节

> 情形：共享负载 81 28 06 01 = OID 2.88.6.1（首两弧合成 168，多字节 base-128）；尾版控（不定长）同签。

- 交接单允许板版：`OID_IMPLICIT`、`INTEGER`
- 外层原标签窗口：`[214,262) tag=e1·不定长`
- 内层记录容器窗口：`[216,245) tag=a2·不定长`
- 裁定：**采用版：OID_IMPLICIT**（签名确认，整箱同版传播）
  - 裁定依据：seq=1 的已签对象号 `2.88.6.1`（explicit_version_control，来源 `BOX-D-MULTIBYTE-OID/explicit_version_control tag=context:12#1/entry#1(seq=1)`，签证值窗口 `[252,258) tag=06`）

| seq | 记录状态 | 原标签窗口（[start,end) / tag） | 负载 hex | 采用版对象号 | 登记项 | 正文窗口 |
|---|---|---|---|---|---|---|
| 1 | 已登记 | `[223,229) 87` | `81280601` | `2.88.6.1` | REG-LONGARC-2.88.6.1 多字节首弧·2.88.6.1 型号登记项（longest_arc_prefix, 前缀 2/88/6/1） | `[229,243] 424f44592d44312d30303230` |

<details><summary>箱尾版控签证明细（1 条）</summary>

- seq=1 oid 签 `2.88.6.1`；来源 `BOX-D-MULTIBYTE-OID/explicit_version_control tag=context:12#1/entry#1(seq=1)`；值窗口 `[252,258) tag=06`

</details>

## BOX-E-PLAIN-INTEGER · 普通数值与正文保留

> 情形：共享负载 2a 按整数为 42（按 OID 为 1.2）；版控以 INTEGER 42 签证选定整数版；记录正文不得因早期误猜板版丢失。

- 交接单允许板版：`OID_IMPLICIT`、`INTEGER`
- 外层原标签窗口：`[262,302) tag=e1·不定长`
- 内层记录容器窗口：`[264,290) tag=a2·不定长`
- 裁定：**采用版：INTEGER**（签名确认，整箱同版传播）
  - 裁定依据：seq=1 的已签对象号 `42`（explicit_version_control，来源 `BOX-E-PLAIN-INTEGER/explicit_version_control tag=context:12#1/entry#1(seq=1)`，签证值窗口 `[297,300) tag=02`）

| seq | 记录状态 | 原标签窗口（[start,end) / tag） | 负载 hex | 采用版对象号 | 登记项 | 正文窗口 |
|---|---|---|---|---|---|---|
| 1 | 已登记 | `[271,274) 87` | `2a` | `42` | REG-INT-0042 二代板·普通数值 42 登记项（numeric_exact, 前缀 42） | `[274,288] 424f44592d45312d30303330` |

<details><summary>箱尾版控签证明细（1 条）</summary>

- seq=1 integer 签 `42`；来源 `BOX-E-PLAIN-INTEGER/explicit_version_control tag=context:12#1/entry#1(seq=1)`；值窗口 `[297,300) tag=02`

</details>

## 冲突汇总（需人工裁定，邻箱不受影响）

- 箱 `BOX-C-CONFLICT-VISA` 原号 seq=2：争议窗口 `[157,162) tag=87`（负载 `2b060b`）；候选：oid=1.3.6.11(explicit_version_control)；oid=1.3.6.99(extra_attestation_visa)

## 待核字段说明

- `pending_dual_interpretation`：箱级无有效签证，同一原标签窗口的 OID 与整数两种
  解释都成立；报告并列保留，不替整箱选版。
- `conflict_held`：箱版已由明确版控确定，但该序号存在互相冲突的追加签证，
  对象号登记挂起，需按冲突来源人工核验原卷字节。
- `registered_prefix_missing`：对象号已由签证确定，但当前模板前缀表无最长命中，
  登记项字段缓留待核。

# 答复：封存 DICOM 测量的两家复核、最少附件数与边际账

题目编号：`GSB1109-PERSONAL-62748`
交付包：`task_62748/deliverables/`（真实 DICOM 小卷 + 8 份签名定标附件 + 核准绑定 + 机器核验报告）
一键复验：`bash task_62748/run_all.sh`（重建 → 求解 → 两家重开核验 → 15 条 pytest，当前全绿）

---

## 一、结论（先给答案）

1. **附件容量受限时，最少要带 8 份附件**，唯一最省携带集为
   `ATT-A、ATT-B、ATT-C、ATT-D、ATT-G、ATT-M1、ATT-M2、ATT-O`。
   求解方式是对 8 份附件宇宙做穷举子集集合覆盖，并叠加核准绑定的签名固定引用闭包；最小集唯一（见 `deliverables/reports/min_attachments.json`）。
2. 若只带**每段一份的批准候选定标**并最大限度共享，反事实最省为 **7 份**
   `{A,B,C,G,M1,M2,O}`；唯一缺口是 `ATT-D`——SEG-05 线性读端在“参数被改成既有斜率”后已通过的那批旧临界查验。**保住这笔旧临界查验，最省方案由 7 增到 8，即增加 1 份 `ATT-D`。**
3. SEG-06/SEG-07 两段中段 LUT 定标 `ATT-M1`/`ATT-M2` 不能共用：批准补验共用的负码段
   `[-4,-3,-2,-1]` 上两边读数逐码不同（380/385/390/395 对 322/329/336/343）。
   相对“两段共用一份 `ATT-MID-SHARED`”的设想，保住任一段在该负码段上的旧临界查验都迫使 MID 对拆成 **2 份（+1）**。
4. SEG-03 只有序列标签旧签 `GSB62748-OLD-SIGN-7|ref=ATT-O|...`，按题面禁令不得为建新附件而令其改读另一套参数；`ATT-O` 是强制成员，不参与削减。
5. 两家实际重开结果：12 个 Part-10 DICOM 实例全部可被 `pydicom.dcmread`（非 force）打开；
   47 个临界码 × 2 个读端 = **94 次核验全部通过**，每笔都记录了读数与算出它的附件身份（指纹匹配）；
   绑定 HMAC、帧引用签名、附件参数哈希、DICOM 文件哈希全部有效。

---

## 二、我把题面实例化成了什么（全部可运行、可复验）

题面没有附带可读数据（工作区只有 pydicom 快照，题目目录的输入/评分侧在沙箱中不可读），
因此我按题面每一句关系构造了一个**确定性、自洽、可独立重验**的封存实例，并用 pydicom 真实写出 DICOM。
实例权威定义在 `task_62748/scenario.py`，构建器 `build_package.py` 只负责落盘；核验器只读产物、不读 scenario。

**7 个封存段 / 12 个 DICOM 帧实例**（每帧一个单帧 int16 小卷，`PixelRepresentation=1`，负码为真实有符号像素；原像素写出后不再被任何步骤修改，哈希与像素位置双重校验）：

| 段 | 帧（DICOM 文件） | 角色 | 绑定附件 | 定标映射 `读数=s·码+i`（LUT 同源一致） |
|---|---|---|---|---|
| SEG-01（序1） | S01-F1/F2 | 与不连续的 SEG-04 共用 | `ATT-A` | `c+20`；LUT 24 项 `first=-8` |
| SEG-02（序2） | S02-F1/F2 | 段内帧固定引用 | `ATT-B` | `2c+50`；LUT 20 项 `first=-6` |
| SEG-02 | S02-F3 | 段内第 3 帧取自己参数 | `ATT-C` | `4c+80`；LUT 16 项 `first=-5` |
| SEG-03（序3） | S03-F1/F2 | 仅序列标签旧签 OLD-SIGN-7 | `ATT-O` | `c+100`；线性时代无 LUT（pydicom 回退 Rescale） |
| SEG-04（序4） | S04-F1/F2 | 与 SEG-01 不连续共用 | `ATT-A` | 同 `ATT-A` |
| SEG-05（序5） | S05-G | 斜率改写事件组 | 线性字段=`ATT-D`；留存 LUT/批准候选=`ATT-G` | 字段被改成 `2c+200`（D）；卷内 LUT 仍是 `3c+300`（G，32 项 `first=-10`） |
| SEG-06（序6） | S06-M1 | 实测只在 LUT 中段 | `ATT-M1` | `5c+400`；LUT 32 项 `first=-8` |
| SEG-07（序7） | S07-M2 | 实测只在 LUT 中段 | `ATT-M2` | `7c+350`；LUT 32 项 `first=-8` |

归档三件套（题面要求的码域 / 每边已通过读数 / 一份批准候选定标）：

- `deliverables/archive/code_domains.json`：每帧临界码、在像素数组中的 flat 位置、scope、旧查验 ID、完整存储码集；
- `deliverables/archive/passed_readings.json`：线性读端与 pydicom LUT 读端各自的已通过读数与出处；
- `deliverables/archive/candidates.json`：每段（SEG-02 到帧）的批准候选 `ATT-*`；
- `deliverables/bindings/approved_binding.json`：核准绑定——每条帧固定引用含 SOP UID、DICOM 与附件 SHA-256、HMAC-SHA256 签名；绑定整体另有密封签名；`carry_plan` 给出 8 份闭包。

两家读端严格按题面与 pydicom 语义实现（`task_62748/reviewers.py`）：

- **线性家**：只取 `(0028,1053) RescaleSlope` 与 `(0028,1052) RescaleIntercept`，不看 LUT；
- **pydicom 家**：直接调用 `pydicom.pixels.apply_modality_lut`——有 `ModalityLUTSequence` 时 LUT 优先（按 `LUTDescriptor` 的条目数/首码/位深与 `first_map` 裁剪），无 LUT 时回退线性字段。

---

## 三、两家重开核验：每组临界码与“由哪一份参数算出”

`verify_reopen.py` 对 12 个文件逐一 `pydicom.dcmread`（严格、非 force）、`ds.pixel_array` 取原始码、
跑两个读端、在记录的像素位置取临界读数，并做三重比对：
**重开读数 == 归档的该边已通过读数 == 所绑定附件映射在该码上的值**；
出处则用“内嵌线性对指纹 / 内嵌 LUT 条目指纹”对 8 份附件文档精确匹配。
结果：`reports/reopen_verification.json`（机器）与 `reports/reopen_verification.md`（47 行逐码表），
总体 `all_passed=true`，进程退出码 0。代表性证据：

- 共用 `ATT-A`：SEG-01/S01-F2 边界码 `-8 → 12`、`15 → 35`；SEG-04/S04-F2 `-7 → 13`、`14 → 34`——两个不连续段、4 个实例的线性与 LUT 指纹都解析到同一份 `ATT-A`。
- 段内分参：SEG-02/S02-F1 的码 `5 → 60` 与 S02-F3 的码 `6 → 104` 分别由 `ATT-B`、`ATT-C` 算出，绑定引用与指纹一致。
- 旧签段：SEG-03 两文件无 `ModalityLUTSequence`，pydicom 走 `rescale_fallback`，两读端在 `-4 → 96`、`-8 → 92` 等码上都解析到 `ATT-O`；序列标签旧签与绑定 `legacy_label_pin` 完全一致，且绑定带 `no_rebind_to_new_attachment=true`。
- 事件组 SEG-05/S05-G（同一文件、同一批原码，两个读端各取一套参数）：

| 原码 | 线性读端（只读字段，字段=ATT-D `2c+200`） | 出处 | pydicom 读端（仍存在的 LUT=ATT-G `3c+300`） | 出处 |
|---:|---:|---|---:|---|
| -6 | 188（旧台值相符） | `ATT-D` | 282（另一结果） | `ATT-G` |
| -2 | 196 | `ATT-D` | 294 | `ATT-G` |
| 0 | 200 | `ATT-D` | 300 | `ATT-G` |
| 4 | 208 | `ATT-D` | 312 | `ATT-G` |

  独立 CLI 复现：`.venv/bin/python task_62748/reviewers.py both task_62748/deliverables/volumes/SEG-05/S05-G.dcm`
  输出 `provenance attachment: ATT-D` 与 `ATT-G` 两行及上述数组。

- 中段对与负码见证（SEG-06 的中段实测码 `[2,5,9,12] → [410,425,445,460]`；SEG-07 的 `[3,6,10,14] → [371,392,420,448]`，均落在各自 32 项 LUT 的中段索引区）：

| 共用负码 | SEG-06/ATT-M1 `5c+400` | SEG-07/ATT-M2 `7c+350` | 同一份共享附件能否同时满足 |
|---:|---:|---:|:---:|
| -4 | 380 | 322 | 否 |
| -3 | 385 | 329 | 否 |
| -2 | 390 | 336 | 否 |
| -1 | 395 | 343 | 否 |

---

## 四、“最少带多少份”的求解与下界

把每份附件视为一个可携带的参数身份；每个临界查验 `(帧, 码, 读端)` 必须由某份在集附件的映射复现其归档读数，
核准绑定图中被签名引用/旧签钉绑/视源/候选指向的附件必须在集内。`solve.py` 在 8 个身份上枚举全部子集
（`reports/min_attachments.json`）：

- 全量 94 个读端查验 + 绑定闭包：**唯一最小集大小 8**，即上面的携带集。
- 下界论证（每条身份都不可被其余身份替代）：在全包 21 个不同临界码上，任意两份附件的映射都至少在若干码上不同
  （`attachment_equivalence_on_full_code_domain` 28 对全部 `mergeable=false`）；其中 8 个身份各有“独占”的强制查验：
  - `ATT-A`：SEG-01/SEG-04 四处固定引用（不连续共用只把 4 次引用坍缩为 1 份，若不共用需 2 份）；
  - `ATT-B`/`ATT-C`：SEG-02 帧级原签分别指向，映射不同不可合并；
  - `ATT-O`：SEG-03 旧签唯一钉绑，且题面禁止新建替换；
  - `ATT-D`：SEG-05 线性端 4 笔归档读数只被 `2c+200` 复现（穷举匹配 `possible_origins` 唯一）；
  - `ATT-G`：SEG-05 pydicom 端 4 笔读数与该段批准候选，只被 `3c+300` 复现；
  - `ATT-M1`/`ATT-M2`：各自段的中段查验 + 负码对照，且负码上互不等价，合并尝试被证伪。
- 共享的收益已计入：`ATT-A` 一份服务 4 个帧引用、跨 SEG-01/SEG-04 两个不连续段（`reference_sharing` 可查）；
  没有任何“不同身份但映射等价”的可合并项。

**容量口径说明**：这里的“附件份数”指核准绑定闭包内必须随包携带、供两家重开时做出处核对的签名定标文档数。
SEG-05 线性字段里虽内嵌了 `ATT-D` 的线性参数，但题目最后一问明确把“保住某个旧临界查验”计为“最省方案增加一份附件”——
即被改写斜率对应的既有参数身份 `ATT-D` 必须作为受签附件在闭包内可核对，不能因为字段恰好写在 DICOM 里就从携带清单剔除；
这正是 7（候选闭包）→ 8（全量旧查验）的 +1。

---

## 五、每笔不能共同办理的原码 × 读端，以及保住哪笔旧查验会 +1

完整机读清册：`deliverables/reports/conflict_ledger.json`（24 条）、`conflict_ledger.csv`（24 行）、
`conflict_ledger.md`。其中 **20 笔**为 `non_joint_code_endpoint`（不能用同一份参数共同办理），
每笔都带 `marginal_attachment_cost`（被保住的旧查验 ID、增加的附件、计数变化、理由）。汇总：

**边际账 A — 斜率改写组 CG-SLOPE-REWRITE（4 笔，全部是 SEG-05 线性读端）**

| 原码 | 读端 | 归档读数/参数 | 对应的旧临界查验 | 保住它的边际 |
|---:|---|---:|---|---|
| -6 | linear | 188 / `ATT-D` | `OLDCHK-S05-G-00-c-6` | 候选 7 份 → 全量 8 份，**+1 `ATT-D`** |
| -2 | linear | 196 / `ATT-D` | `OLDCHK-S05-G-01-c-2` | 同上，**+1 `ATT-D`** |
| 0 | linear | 200 / `ATT-D` | `OLDCHK-S05-G-02-c+0` | 同上，**+1 `ATT-D`** |
| 4 | linear | 208 / `ATT-D` | `OLDCHK-S05-G-03-c+4` | 同上，**+1 `ATT-D`** |

机制：该组线性字段曾被改成库内既有斜率附件 `ATT-D` 的线性对，旧台（线性家）按新字段复现了已通过读数“值相符”；
但文件里 `ATT-G` 的 Modality LUT 未删除，pydicom 家仍按 LUT 取 `ATT-G` 的另一结果。同码的 4 笔 pydicom 读端记录
（282/294/300/312，`ATT-G`，即批准候选通道）作为对照保留在清册中，标记为批准候选侧、无额外份；
两读端在同一原码上的结果不可由单一定标共同办理。**若归档不保留这批线性旧查验（题面要求保留事后重验，故实际保留），
候选闭包只需 7 份；保留任一笔都强制 `ATT-D` 在集——整类 4 笔共同强制同一份新增附件。**

**边际账 B — 共用负码组 CG-NEG-SHARED（16 笔 = 2 段 × 4 负码 × 2 读端）**

| 原码 | 段/读端 | 归档读数/参数 | 旧临界查验 | 保住它的边际 |
|---:|---|---:|---|---|
| -4 | SEG-06 线性/pydicom | 380 / `ATT-M1` | `OLDCHK-S06-M1-04-c-4` | 合并设想 1 份 → 可行拆分 2 份，**+1 `ATT-M1`** |
| -3 | SEG-06 | 385 / `ATT-M1` | `OLDCHK-S06-M1-05-c-3` | 同上 **+1 `ATT-M1`** |
| -2 | SEG-06 | 390 / `ATT-M1` | `OLDCHK-S06-M1-06-c-2` | 同上 **+1 `ATT-M1`** |
| -1 | SEG-06 | 395 / `ATT-M1` | `OLDCHK-S06-M1-07-c-1` | 同上 **+1 `ATT-M1`** |
| -4 | SEG-07 线性/pydicom | 322 / `ATT-M2` | `OLDCHK-S07-M2-04-c-4` | 合并设想 1 份 → 可行拆分 2 份，**+1 `ATT-M2`** |
| -3 | SEG-07 | 329 / `ATT-M2` | `OLDCHK-S07-M2-05-c-3` | 同上 **+1 `ATT-M2`** |
| -2 | SEG-07 | 336 / `ATT-M2` | `OLDCHK-S07-M2-06-c-2` | 同上 **+1 `ATT-M2`** |
| -1 | SEG-07 | 343 / `ATT-M2` | `OLDCHK-S07-M2-07-c-1` | 同上 **+1 `ATT-M2`** |

（上表每行在 CSV/JSON 中各按 `linear` 与 `pydicom_lut` 拆成两笔，共 16 笔；同一码两端读数在各自段内一致，
因每份附件的线性对与 LUT 同源。）机制：两段实测码只落在各自 LUT 中段、各有不同定标；批准补验把同一段负码 N
同时纳入两段的重验域，而 N 上两表逐码分叉，证明“共用一段负码”恰是“不能共用附件”的见证。
**保住 SEG-07 任一笔负码旧查验就必须保留 `ATT-M2`（相对共用方案 +1）；对称地保住 SEG-06 则保留 `ATT-M1`。**
在最终 8 份方案里 M1/M2 本就作为两段的批准候选计入，故该边际体现为“拒绝 1 份合并、坚持 2 份拆分”。

**旧签强制项（不是冲突笔，但对应题目另一条 +1/不可削减约束）**：SEG-03 的两处帧仅靠序列标签
`OLD-SIGN-7` 钉到 `ATT-O`；若允许“建新附件并把标签改指新参数”，表面可重组，但题面明文禁止，
核验测试 `test_legacy_series_label_pin_forces_att_o_no_rebind` 锁定 `immutable/no_rebind`，
故 `ATT-O` 永远在最省集内。

---

## 六、验证与测试证据（均可重跑）

- `bash task_62748/run_all.sh`：重建 12 DICOM + 8 附件 → 求解（8/7/合并不可行/24 笔清册）→
  重开核验（94/94 通过、密封全有效）→ `pytest tests -q`：**15 passed**，退出码 0。
- 测试覆盖：12 个 Part-10 文件与 DICM 前导、严格重开、负码像素位置不变、94 次端到端比对、
  HMAC/哈希、CLI 子进程、8 份唯一最小集、7 份候选反事实与 `ATT-D` 边际、负码见证数值、
  ATT-A 跨不连续段共享、SEG-02 帧级分参、SEG-03 旧签回退、清册 20 笔边际字段、
  任意两附件不可合并、重建字节确定性。
- 关键产物路径：
  - 小卷：`task_62748/deliverables/volumes/SEG-0{1..7}/*.dcm`
  - 核准绑定：`task_62748/deliverables/bindings/approved_binding.json`
  - 附件：`task_62748/deliverables/attachments/ATT-*.json`
  - 报告：`task_62748/deliverables/reports/{min_attachments,conflict_ledger,reopen_verification}.{json,md,csv}`
  - 代码：`task_62748/{scenario,build_package,reviewers,solve,verify_reopen}.py` 与 `task_62748/tests/test_package.py`

## 七、建模边界说明

- 题目未提供原始封存数据文件，本交付按题面叙述构造了满足全部关系的最小确定性实例（数值均为整数、可精确核验），
  并把“题面每一句关键事实”固化为 `scenario.py` 数据与 pytest 断言；评分方可用同一命令独立复跑，或用
  `reviewers.py` 对任意产物 DICOM 自行重开。
- HMAC 密封钥是本地模拟归档钥（记录在 `archive/SEAL.json` 与 `gsbcommon.py`），作用是让“核准绑定/固定引用”
  具备可重算的完整性与出处绑定；不涉及真实密钥或外部服务。
- 全部产物仅依赖工作区 `.venv` 的 pydicom 3.1-dev 与 numpy；构建器对 pydicom 3.x 用 `enforce_file_format`、
  对旧版回退 `write_like_original=False`，写出的文件均为标准 Part-10。

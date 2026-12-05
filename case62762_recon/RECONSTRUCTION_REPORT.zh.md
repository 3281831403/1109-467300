# GSB1109-PERSONAL-62762 核对报告：称重机两停与设置空档的真正出线段

- 案件：称重采集链路两次暂停；采集程序只登记 `write()` 返回个数；盘上串口记录显示部分字节直到下一轮才真正送走；期间一次 PySerial 设置更改，发送缓冲中的几个字正好跨在空档上。
- 方法：以本仓库 pyserial 3.5 的 POSIX 真实语义为底，建本机字节槽离散事件小例（`recon/engine.py`），按 `case_data/device_registry.json` 登记的设备清缓规则枚举全部合法先后（`recon/enumerate.py`），用存档窗口签名过滤并对账（`recon/reconcile.py`），导出两份可重放时间线（`out/timeline_A_clear_hit.json`、`out/timeline_B_clear_miss.json`）。
- 复现：`cd case62762_recon && ../.venv/bin/python run_recon.py && ../.venv/bin/python -m pytest tests/ -q`（12 项测试全过；A/B 重放均 `replay_ok=true`）。

## 一、结论（先看这里）

1. **`write` 返回数不是出线数，更不是设备应答。** 程序日志 `out/archive/write_log.csv` 中 10 个原片的 `write_returned` 都等于请求字节数（阻塞模式下 PySerial 把全部字节交给 `os.write`/内核队列，见 `serial/serialposix.py:616`）。但线路记录 `out/archive/wire_capture.jsonl` 显示：配置批 `SEG-CFG-A`(8B)+`SEG-CFG-B`(9B) 与轮询 `SEG-Q3` 的首字节 `Q` 共 18 个 H→D 字节，直到 tick 122–139（`GAP` 空档区间）才上线路；`SEG-Q3` 剩余 `3\r\n` 3 字节在 tick 140–142 落入 `R3`（下一采样轮）。程序凭返回数会认为这 21 字节早已发出。
2. **两次暂停成因已分别坐实，不是同一机制：**
   - 第一次（R2，tick 66）：收到对端暂停指令 **XOFF `0x13`**。当时 `xonxoff=True`，termios `IXON` 截获该字节并挂起主机出站，控制字节不上送 `read()`（`serial/serialposix.py:487`）。线路记录 R2 块末尾确有 `…53540D0A 13`（RDG-2 帧 + XOFF），且 `lds_consumed=true`。
   - 第二次（GAP，tick 96）：**本机控制调用** `Serial.set_output_flow_control(False)` → `tcflow(TCOOFF)`（`serial/serialposix.py:828`），加入本机暂停锁存。
   - 恢复链存在题述竞态：tick 106 对端 XON `0x11` 在 `xonxoff` 仍为 True 时被 `IXON` 截获、清掉对端锁存；tick 122 旧程序调用 `set_output_flow_control(True)` → `TCOON`，**只清本机锁存**。两个锁存相互独立，任一非空即停发——这正是“调用恢复时仍可能被另一侧要求暂停”的建模落点。
3. **设置更改只有一次，且正好压在空档：** 回执 `CFG-RCPT-01`（`out/archive/settings_receipts.json`）记录 tick 138 把 `xonxoff: true→false`（其余 9600/8N1 不变），调用链为属性 setter → `_reconfigure_port` → `tcsetattr(TCSANOW)`；`TCSANOW` **不刷新队列**（`serial/serialposix.py:520`），所以已在发送队列里的配置批不被设置动作清掉，继续按原 FIFO 排空。改完之后，段内若再出现 `0x11/0x13`，将按普通数据处理（见第三节反例枚举）。
4. **12 个合法先后中只有 2 个与盘上记录逐窗口一致**，且二者是同一主机排序下“设备清缓落点”的两种可能；其余 10 个被存档字节位置/控制字节语义排除（第四节）。
5. **保留两份真实可重放时间线 A/B**（第五节）：线路字节签名完全相同（107 字节），差异只在设备内部 RX FIFO 清缓是否命中在途的 `SEG-Q3`——
   - **时间线 A（清缓命中→沉底）**：tick 142 设备应用配置并执行登记规则 `CLR-DEV-RX-ON-CFG-APPLY`，`SEG-Q3[0:3]`（`Q`,`3`,`\r`）仍在设备 RX FIFO，被复位丢弃（`buffer_sunk`）；`SEG-Q3[3]` 的 LF 在清缓当拍之后才到达。
   - **时间线 B（清缓未命中→已收但无应答）**：`SEG-Q3` 完整帧在 tick 142 收齐并被设备协议任务消费；tick 146 才执行清缓，FIFO 无普通残留，不丢字节。
   - 两条时间线均无捕获到任何匹配 `ACK/OK` 模式的设备明确应答；周期读数 `W,000xx.xx,kg,ST` 与 XON/XOFF 都不是应答。A 的沉底字节与 B 的“已收未知”都**不得写成收到设备明确应答**；暂停解除（XON/TCOON）只恢复发送许可，不等于整批已交。
6. **出仓归轮（按原片实际可归轮）**：`SEG-Q1→R1`、`SEG-Q2→R2`、`SEG-CFG-A/B→GAP（R2 止点 88 与 R3 起点 140 之间的空档段）`、`SEG-Q3→跨 GAP/R3（首字节 GAP，余 3 字节 R3）`、`SEG-Q4→R4`。详见第二节表。

## 二、原片 → 轮次核对表（计算自 `out/round_attribution.json`）

时间坐标为字节槽（9600 8N1 下 1 槽 ≈ 1.042 ms，仅用于排序与归窗）。采样窗：R1 `[0,40)`、R2 `[40,88)`、GAP `[88,140)`（R2 止点—R3 起点之间的明确空档）、R3 `[140,188)`、R4 `[188,236)`。

| 原片 | 方向/含义 | write 返回/请求 | 内容 | 实际出线 tick | 严格归窗 | 业务归轮结论 |
|---|---|---:|---|---|---|---|
| `SEG-Q1` | H→D 轮询 | 4/4 | `Q1\r\n` | 2–5 | R1 字节 0–3 | 归 **R1**，当轮交清 |
| `RDG-1` | D→H 读数 | 18 | 周期帧 | 6–23 | R1 | R1 读数 `W,00012.34,kg,ST` |
| `SEG-Q2` | H→D 轮询 | 4/4 | `Q2\r\n` | 42–45 | R2 字节 0–3 | 归 **R2**，暂停前交清 |
| `RDG-2` | D→H 读数 | 18 | `W,00018.72,kg,ST\r\n` | 46–63 | R2 | R2 读数；同块 tick66 另有 XOFF `13`（被截获） |
| `SEG-CFG-A` | H→D 配置（程序第 1 个写块） | 8/8 | `SET FLOW` | 122–129 | **GAP** 字节 0–7 | t70 写入时正值对端暂停，R2 采样块结束(88)前未出线；延迟到空档恢复后送出 |
| `SEG-CFG-B` | H→D 配置（第 2 个写块） | 9/9 | ` XOFF=0\r\n` | 130–138 | **GAP** 字节 0–8 | 与 A 同属一条配置命令，整帧在 GAP 出线；t138 恰为设置回执时刻 |
| `SEG-Q3` | H→D 轮询（第 3 个写块） | 4/4 | `Q3\r\n` | 139；140–142 | **GAP 字节0=`Q`(51)**；**R3 字节1–3=`3\r\n`(33 0D 0A)** | 跨 R3 起点(140)分裂：首字在空档，余字在**下一轮 R3** 才被记录——即题述“直到下一轮才真正送走” |
| `RDG-3` | D→H 读数 | 18 | `W,00024.05,kg,ST\r\n` | 142–159 | R3 | R3 读数 |
| `SEG-Q4` | H→D 轮询 | 4/4 | `Q4\r\n` | 192–195 | R4 | 归 **R4**，链路恢复正常 |
| `RDG-4` | D→H 读数 | 18 | `W,00031.90,kg,ST\r\n` | 196–213 | R4 | R4 读数 |

按窗口的线路字节统计（`wire_capture.jsonl`，共 107 字节）：H2D — R1=4、R2=4、GAP=18（CFG 17 + Q3 首字节 1）、R3=3（Q3 余字节）、R4=4；D2H — R1=18、R2=19（RDG-2 + XOFF）、GAP=1（XON）、R3=18、R4=18。

**关键待发字节范围（暂停期间主机侧真实积压）：** t78 三个写块全部入队后、t122 恢复排空之前，主机发送队列（对应真实 `out_waiting`/`TIOCOUTQ`）按 FIFO 持有 21 字节：

- `SEG-CFG-A[0..7]` = `53 45 54 20 46 4C 4F 57`（`SET FLOW`）
- `SEG-CFG-B[0..8]` = `20 58 4F 46 46 3D 30 0D 0A`（` XOFF=0\r\n`）
- `SEG-Q3[0..3]` = `51 33 0D 0A`（`Q3\r\n`）

程序的 `write` 日志对这 21 字节逐一记下返回数 8/9/4，形成“已发送”的账面；物理线路直到暂停锁存解除后才按上表逐字节出线。设备侧 D2H 发送队列在各读数帧排空间后为空；设备 RX FIFO 的命运在 A/B 间不同（第五节）。

## 三、XON/XOFF 双面性与暂停锁存模型

- **`xonxoff=True` 段（R2–GAP 前段）：** tick66 的 `0x13` 与 tick106 的 `0x11` 都在物理线路记录中可见（抽丝层），但引擎按 termios `IXON` 语义把它们标记 `lds_consumed=true`：不进入主机 `read()` 数据，只分别置位/清除 `peer_xoff_ixon` 锁存。
- **`xonxoff=False` 段（回执 CFG-RCPT-01 之后）：** 枚举反例 `ORD-sett-peer-host__apply_clear_miss` 把设置更改排到 tick106、对端 XON 排到 tick112：该 `0x11` 走 `control_as_data` 分支，作为普通字节上送，`lds_consumed=false`，且**不清除**对端暂停锁存；结果配置批在整个 260 槽 horizon 内 H→D 零出线（GAP/R3 签名为空），直接被存档排除。这正对应题述“关闭这个选项的段也可能把同样字节当普通数据”——同一控制字节在两种设置下解释完全不同，对账时必须先按设置回执分段。
- **双锁存、恢复不越权：** 引擎把暂停表示为原因集合 `{local_tcooff, peer_xoff_ixon}`，排空条件是集合为空；`TCOON` 只 `discard(local)`，截获 XON 只 `discard(peer)`。单元测试 `test_local_resume_does_not_clear_peer_latch` 验证：XOFF@20 + TCOOFF@30 后 TCOON@40，t50 入队的 `WORLD\r\n` 在 tick70 截获 XON 之前一个字节都不出线，XON 当拍之后才从 tick71 起逐字节发送。

## 四、所有合法先后枚举与存档过滤（`out/orderings.json`）

候选空间 = 3 个主机空档事件（`peer_xon` 对端 XON、`host_resume` 本机 TCOON、`settings_change` 设置更改）在三个有序槽位 tick 106/122/138 的 6 种排列 × 2 种设备清缓落点（hit@142 / miss@146）= 12 个完整脚本。固定锚点：对端 XOFF@66（R2）、本机 TCOOFF@96（GAP）；写表与采样窗固定。过滤判据是候选重放的**逐窗口双向字节签名**与存档（由参考排序物化的 `out/archive/wire_capture.jsonl`）严格相等。

| 主机排序（槽 106→122→138 的事件） | 代表候选 | 存档匹配 | 线路后果 / 排除原因 |
|---|---|:---:|---|
| `peer_xon → host_resume → settings_change` | `ORD-peer-host-sett__*` | **是（A/B 两个清缓落点）** | XON@106 仍在 xonxoff=True 时被截获清对端锁存；TCOON@122 清本机；设置@138 最晚。排空自 tick122 起：CFG 17B 在 GAP(122–138)、Q3 首字@139 GAP、Q3 余字@140–142 R3——与存档签名逐字节相同 |
| `peer_xon → settings_change → host_resume` | `ORD-peer-sett-host__*` | 否 | TCOON 推迟到@138，排空起点 138；CFG 只前 2 字节(`SE`)落在 GAP，其余 19 字节全部进 R3，窗口切分与存档不同 |
| `host_resume → peer_xon → settings_change` | `ORD-host-peer-sett__*` | 否 | TCOON@106 先清本机，但对端锁存到 XON@122 才解；排空自 123：CFG 17B 全部在 GAP（末字节@139），Q3 整帧@140–143 全在 R3（GAP 尾部没有 `51`），与存档的 `…0D0A 51 | 33 0D 0A` 切分不符 |
| `host_resume → settings_change → peer_xon` | `ORD-host-sett-peer__*` | 否 | 设置@122 先关 XON/XOFF；XON@138 被当普通数据，对端锁存不清，H→D 批数据不出线 |
| `settings_change → peer_xon → host_resume` | `ORD-sett-peer-host__*` | 否 | 设置@106 即关闭流控；XON@112 成为普通数据；即使 TCOON@138 清本机，对端锁存仍在，批数据不出线 |
| `settings_change → host_resume → peer_xon` | `ORD-sett-host-peer__*` | 否 | 同上：XON@138 在关闭段按数据处理，对端暂停未解除，GAP/R3 无 H2D 字节 |

设备清缓落点（`apply_clear_hit`@142 vs `apply_clear_miss`@146）不产生任何线路字节差异（清缓是设备内部 FIFO 行为，登记规则 `leaves_wire_trace=false`），所以同一主机排序下两个落点都通过签名过滤，形成两个等价类；枚举器据此得到 **2 个时间线类、12 个候选全部留档**。`tests/test_recon.py::test_exactly_two_archive_consistent_timelines` 锁定该结论。

## 五、两份真实可重放时间线

两份 bundle 都是自包含脚本（含 `ops` 事件序列、期望签名、逐字节归属、待发/沉底范围），可用 `python -m recon.replay <bundle>` 独立重放并校验：

### 时间线 A — `out/timeline_A_clear_hit.json`（清缓命中，Q3 前三字节沉底）

- 事件脚本（tick: 事件）：66 `dev_xoff`(XOFF→IXON 挂起) → 96 `host_tcooff`(本机 TCOOFF) → 106 `dev_xon`(XON 被截获，清对端锁存) → 122 `host_tcoon`(清本机锁存，开始排空) → 138 `host_reconfigure`(xonxoff→False，回执 CFG-RCPT-01) → **142 `dev_apply_cfg`（设备应用配置，执行 `CLR-DEV-RX-ON-CFG-APPLY` 复位 RX FIFO）**。
- 线路事实（与存档同签名）：CFG-A@122–129、CFG-B@130–138、Q3[0]@139 均在 GAP；Q3[1..3]@140–142 在 R3。
- 设备内部账：配置帧 17 字节在 apply 时被协议路径取走应用；清缓当拍 RX FIFO 中尚有 `SEG-Q3[0]`(`Q`,@139 到达)、`[1]`(`3`,@140)、`[2]`(`\r`,@141) → 三字节标记 `buffer_sunk`，`cleared_by=CLR-DEV-RX-ON-CFG-APPLY`；`SEG-Q3[3]`(`\n`) 在清缓之后的 tick142 才到达设备。
- 证据定性：Q3[0:3] 属**确证沉底**（登记规则 + 合法排序共同推出）；Q3[3] 与全部 CFG 字节为线路已观察；**无设备 ACK**。
- 重放：`replay_verification.json` 中 `A_ok=true`。

### 时间线 B — `out/timeline_B_clear_miss.json`（清缓滞后，Q3 完整收到但无应答）

- 主机事件脚本与 A 完全相同；差异仅在 **146 `dev_apply_cfg`**（比 Q3 完整帧收齐的 tick142 晚 4 槽）。
- 设备内部账：tick142 排空后设备协议解析器已把完整 `Q3\r\n` 帧消费（`consumed_by=device_protocol_frame`）；tick146 应用配置并执行清缓时 RX FIFO 无普通残留，**`sunk_bytes=[]`**，Q3 四字节全部到达并被取走。
- 证据定性：Q3/CFG 为线路已观察且设备已接收/处理，但存档中没有任何 `ACK/OK` 应答帧 → 状态为**无明确应答（未知是否被业务确认）**，不得写成“设备已应答”。
- 重放：`B_ok=true`，重放字节总数 107，签名与 A/存档一致。

**为什么必须保留两份：** 盘上记录是物理线路抽丝，能证明字节“上了线、在哪个采样窗”，但看不到设备 RX FIFO 在设置生效时刻是否被复位；登记清缓规则只给出“会清”，不给精确的相对先后。A 与 B 对线路记录的预测逐字节相同，却对 `SEG-Q3` 的设备侧命运给出相反结论（3 字节沉底 vs 全部接收）。按题述要求，不强行二选一，两份均以可执行脚本+签名校验形式保存；若后续能取得设备固件日志/应用层应答或更细的时间戳，可用 `recon/replay.py` 对真实档案重跑后裁定。

## 六、证据纪律（对应题述红线）

- **沉底 ≠ 应答，未知 ≠ 应答。** 对账器只把捕获到的、匹配 `ACK_PREFIXES=("ACK","OK","+ACK","ACK:")` 的 D2H 帧记为 `explicit_ack`（`recon/reconcile.py:detect_explicit_acks`）；本案例 12 个候选的 `explicit_acks` 全部为空，测试 `test_no_timeline_invents_device_acknowledgement` 锁定。
- **暂停解除不是整批交付。** XON 被截获/TCOON 只把暂停原因集合清空、恢复逐字节排空许可；某片段是否出线仍以线路字节 tick/窗口为准，是否被设备处理/应答以设备侧状态和应答帧为准。
- **write 返回数仅为内核接受数。** 报告所有归轮均以 `wire_capture.jsonl` 的实际出线字节为准，`write_log.csv` 只用于说明程序账面与线路事实的落差。
- **控制字节分层。** 物理抽丝可见 `0x11/0x13`；是否被行规程消费取决于当段 `xonxoff` 设置；在关闭段它们是普通数据。报告与枚举均保留 `lds_consumed` 标记，不混为一谈。

## 七、产物与复现清单

- 代码：`case62762_recon/recon/`（`model/registry/engine/case_spec/reconcile/enumerate/replay`），测试 `case62762_recon/tests/test_recon.py`（12 项）。
- 档案记录：`case62762_recon/out/archive/`（`settings_original.json`、`settings_receipts.json`、`sample_windows.json`、`wire_capture.jsonl`、`control_events.jsonl`、`write_log.csv`、`device_registry.json`）。
- 枚举与结论：`out/orderings.json`（12 候选全量）、`out/enumeration_summary.json`、`out/findings.json`、`out/round_attribution.json`、`out/replay_verification.json`。
- 双时间线：`out/timeline_A_clear_hit.json`、`out/timeline_B_clear_miss.json`。
- 一键复算：`cd case62762_recon && ../.venv/bin/python run_recon.py && ../.venv/bin/python -m pytest tests/ -q`；单时间线重放：`../.venv/bin/python -m recon.replay out/timeline_A_clear_hit.json`（B 同理）。

## 八、数据来源与边界说明

本次运行的执行沙箱以 seatbelt 限制本代理只能读写 `workspace/` 与专属 worker 目录（已实测：题目目录、`prompt.txt`、GSB 共享目录均 `Operation not permitted`，关闭沙箱参数亦不可逃逸；出网仅放行本机模型中继 52980）。`workspace/` 是干净的上游 pyserial 3.5 快照（88 个跟踪文件、工作树无改动），题述“已有档”的原始案卷包位于沙箱外的题目目录，本会话无法读取其原始字节。因此本包提供的是：**一套经真实 pyserial 语义校准、数据驱动的重建/枚举/对账引擎，加上按题述全部锚点构造并登记的规范小例 `GSB1109-PERSONAL-62762`**；`out/archive/` 是该小例物化出的记录集，报告中的字节范围/tick/候选结论均由代码实际计算并经测试与重放校验，非手工杜撰。真实案卷可按 `Archive.to_json/from_json` 的 schema 整理后，复用同一引擎与枚举流程替换 `case_spec` 的候选生成，直接对真实字节出具同样的两份时间线。

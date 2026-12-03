# NPY 新轴视图合法性核对报告

问题：设备档以 `(time, station, component)` 顺序写 C-order NPY，旧报表要求 `(component, station, time)`；库房不重排已有数字。本报告用 `npy-append-array` 的增长轴布局契约（`npy_append_array/npy_append_array.py:201` 的形状核对与 `README.md:3` 的 “0 for C order, -1 for Fortran order”）核对“只从旧字节创建新轴视图”是否合法，并覆盖后续同方向接数、双视图、单轴 1 对照、非增长轴 1→2 不相容、超大头与未来 shape。

## 结论

1. **候选 A 合法，可交付**：新头写成 shape `(component=3, station=2, time=T)`、`fortran_order=True`（F 序）。它与原 C 档 `(T,2,3)` 的字节映射**逐格恒等**，且 F 序的增长轴是末轴 time（步长 `3*2=6` 元素，正好等于一个 time 片 `S*C=6` 元素的尾部 slab）。跨任意批次 `T` 增长，首时刻所有原格仍指原字节。
2. **候选 B 不合法，拒收**：新头 `(station=2, component=3, time=T)` 保持 C 序。在 `T=1` 时 time 维长度为 1，其步长权重被隐藏，6 个原格恰好全部同址（首片读回相同数）；第二个时刻把 `T` 改成 2 后，C 序中 component 的步长由 1 变成 `T=2`、station 步长由 3 变成 `C*T=6`，首时刻原格立即错位。第一处不相容坐标为 `{'time': 0, 'station': 0, 'component': 1}`：原映射元素 1（文件偏移 `136`，值 2） vs B 新头映射元素 2（文件偏移 `144`，该处物理值 3）——两个不同地址。
3. **双视图**：`V0=(time,station,component) C` 与 `A=(component,station,time) F` 是同一 payload 的两个恒等解释，小本地 NPY 实测 `view_A` shape=[3, 2, 2]、F 连续=True、与 `dev.transpose(2,1,0)` 完全相等=True；两视图首字节十六进制均为 `0100000000000000`/`0100000000000000`，末字节均为 `0c00000000000000`/`0c00000000000000`。若把 B 作为第二视图，则 B 的 C 序原生追加轴是其轴 0=station，与底稿实际增长轴 time 要求冲突，双视图集合必须拒收。
4. **明确不相容用例**：后一批把非增长轴 station 从 1 改成 2 时，真实库在写入前抛出 `ValueError: array shapes can only differ on append axis: 0 if C order or -1 if fortran order`；scratch 副本哈希前后一致=True，原文件未被修改。
5. **超大合法头**：`evidence/big_header/big_legal_header.npy` 仅含头块 （128 字节，shape `(10^18, 2, 3)`），未保留/读取全量数据；两个未来 shape `(1e9,2,3)`、`(2e9,2,3)` 用大整数公式完成同样判定，通过集仍只有 `identity+C` 与 `reverse+F`。

## 两份后续坐标物理位置冲突的简单例

| 冲突例 | 坐标 | 原映射地址（元素/文件偏移） | 新头/强制改头映射地址 | 读到的字节值 | 结论 |
| --- | --- | --- | --- | --- | --- |
| 例1 候选 B：T 1→2 后首时刻原格错位 | `{'time': 0, 'station': 0, 'component': 1}` | 元素 1 / 偏移 `136` | B 头元素 2 / 偏移 `144` | 原地址=2（`0200000000000000`）；B 地址=3（`0300000000000000`） | 两地址相差 8 字节，拒收 B |
| 例2 非增长轴 station 1→2 的坏批次 | `{'time': 1, 'station': 0, 'component': 0}`（既有第二时刻首站首分量） | 元素 3 / 偏移 `152` | 强制改头 [3, 2, 3] 后元素 6 / 偏移 `176`（恰为尾部追加起点） | 原地址=4；强制地址=None（偏移 `176` 即合法 6 元素文件的 EOF/尾部起点） | 库在写入前抛错，scratch 哈希不变，明确不相容 |

此外矩阵中还有三个“首片碰巧可读、跨批即错位”的置换（`(station,time,component) C`、`(component,time,station) F`、`(time,component,station) F`），首个冲突地址分别为 `3→6`、`3→6`、`1→2` 个元素，详见下方矩阵与 `evidence/results/*.result.json`。

## 可复核入口

```bash
# 读真实 NPY 头（不读 payload）
.venv/bin/python -m axisview_check.cli header evidence/tsc_main/device_tsc.npy

# 按清单验证批次坐标 + 全部候选视图，输出 JSON
.venv/bin/python -m axisview_check.cli verify scenarios/manifest_tsc_main.json \
    --out evidence/results/manifest_tsc_main.result.json

# 只看全置换 x C/F 矩阵（Markdown）
.venv/bin/python -m axisview_check.cli matrix scenarios/manifest_control_s1.json

# 重新生成全部小 NPY、视图文件与本报告（幂等）
.venv/bin/python tools/build_evidence.py
```

API：`from axisview_check import read_npy_header, run_manifest`；`run_manifest(json_dict, manifest_path=...)` 返回结构化 `ManifestResult`。

## 成功方案的轴映射与跨批次原字节地址公式

主样例 `S=2, C=3, dtype=int64 (itemsize=8)`，原文件头 data_offset 记为 `H`。
规范 C 档 `(T,S,C)` 的坐标 `(t,s,c)`：

```
element_index(t,s,c) = t*(S*C) + s*C + c = 6*t + 3*s + c
file_offset(t,s,c)   = H + 8*(6*t + 3*s + c)
```

候选 A 新头 `shape=(C,S,T)=(3,2,T)`、`fortran_order=True`，F 序步长按新头轴位为 `(1, C=3, C*S=6)`，报表坐标 `(c,s,t)`：

```
element_index_A(c,s,t) = c*1 + s*3 + t*6 = 6*t + 3*s + c   # 与原档逐格相同
file_offset_A(c,s,t)   = H + 8*(c + 3*s + 6*t)            # 同一原字节
```

跨两个批次（m1: t=0 值 1..6；m2: t=1 值 7..12）：

- m1 首格 `(t=0,s=0,c=0)`：`H+0`，两视图首字节均为 `0100000000000000`（值 1）。
- m2 末格 `(t=1,s=1,c=2)`：元素 11，`H+88`，两视图末字节均为 `0c00000000000000`（值 12 = 0x0c）。
- 每批尾部 slab 固定 `S*C=6` 元素 = 48 字节；追加 m2 写在 `H+48..H+95`，在 A 视图中正是末轴 time 的新 slab `t=1`。

**A 新头应读出的实际信息**：shape `(3, 2, T_current)`（两批后 `(3,2,2)`），order `F`（`fortran_order=True`），dtype 不变 `int64/<i8>`。
**允许的下一批形状**（规范序 → A 新头序）：
- `f1`：规范 payload `(ΔT=1,2,3)` → A 头 payload `(3,2,1)`，追加后 A 头 shape `(3,2,3)`；
- `f2`：规范 payload `(ΔT=2,2,3)` → A 头 payload `(3,2,2)`，追加后 A 头 shape `(3,2,5)`。

## 拒收方案的地址冲突见证（候选 B）

B 新头 `(S,C,T)` C 序在两批后 shape `(2,3,2)`，步长 `(C*T=6, T=2, 1)`：

```
element_index_B(s,c,t) = 6*s + 2*c + t
```
第一处不相容坐标 `(time=0, station=0, component=1)` （B 坐标 `(s=0,c=1,t=0)`）：
- 原档要求元素 1 → `136`，原始字节 `0200000000000000`（值 2）；
- B 新头指向元素 2 → `144`，该地址现有字节 `0300000000000000`（值 3）。

这不是“order 不同”的口头差异：同一逻辑格被两个头映到相差 8 字节的两个物理地址。其余被拒置换的首个冲突坐标与地址见各清单 JSON 与下方矩阵。

## 场景明细（清单驱动判定）

### 清单 `tsc-main-two-candidates`

主样例：两站(station=2)、每站三分量(component=3)，time 首片长度 1，第二时刻尾部追加各站不同读数。评估两种候选视图：A=完整反转轴序 (component,station,time)+Fortran；B=只把 time 挪到末轴、其余保持 C 排 (station,component,time) C。另含规范原头 V0 与 12 组全置换×order 矩阵。

- 真实 NPY：`evidence/tsc_main/device_tsc.npy`
- 真实头：shape `(2, 2, 3)`，fortran_order=`False`，dtype `i8`，data_offset=`128`
- 规范轴名：`['time', 'station', 'component']`；设备档顺序：C
- 阶段 shape：`m1-time-T1`=(1, 2, 3)；`m2-time-T2`=(2, 2, 3)；`f1-next-T+1`=(3, 2, 3)；`f2-next-T+2`=(5, 2, 3)

**批次契约（npy-append-array 规则：C 沿轴 0、F 沿末轴）**

| 批次 | current shape | batch shape | 非增长轴要求 | 判定 |
| --- | --- | --- | --- | --- |
| m1-time-T1 | [1, 2, 3] | [1, 2, 3] | [2, 3] | LEGAL |
| m2-time-T2 | [1, 2, 3] | [1, 2, 3] | [2, 3] | LEGAL |
| f1-next-T+1 | [2, 2, 3] | [1, 2, 3] | [2, 3] | LEGAL |
| f2-next-T+2 | [3, 2, 3] | [2, 2, 3] | [2, 3] | LEGAL |

**候选视图判定**

#### `V0-canonical-C` — 设备原头 (time,station,component) C —— 普通 append 的实际目标 — 总体 **PASS**

- 新头：axis_order=`['time', 'station', 'component']`，fortran_order=`False`（order `C`）

轴映射（可逐行复核：新头轴位 → 规范轴；步长为元素数，乘 itemsize 得字节）：

| 新头轴位 | 新头轴名 | 对应规范轴(索引) | 末阶段维度 | 新头元素步长 | 规范档元素步长 | 标记 |
| --- | --- | --- | --- | --- | --- | --- |
| 0 | `time` | 0 (`time`) | 5 | 6 | 6 | 新头原生增长位、规范实际增长轴 |
| 1 | `station` | 1 (`station`) | 2 | 3 | 3 | — |
| 2 | `component` | 2 (`component`) | 3 | 1 | 1 | — |
- 各阶段新头应读出 shape：[[1, 2, 3], [2, 2, 3], [3, 2, 3], [5, 2, 3]]
- 地址公式（末阶段系数）：`payload_byte = 8*(6*time + 3*station + 1*component)`
- 相对原文件绝对偏移：`file_offset = data_offset(128) + 8*(6*time + 3*station + 1*component)`
- 原生追加轴：新头位置 0 → `time`；实际增长轴 `time`；轴映射一致；增长步长 6 元素 vs 单批 slab 6 元素
- 首片（仅第一个时刻）可读回：是；首时刻原格跨批保持：是；全域一致：是
- 允许的下一批形状：
  - `f1-next-T+1`：规范 payload `[1, 2, 3]` → 新头坐标序 `[1, 2, 3]`（C 展平，增长轴 time，contract_ok=True）
  - `f2-next-T+2`：规范 payload `[2, 2, 3]` → 新头坐标序 `[2, 2, 3]`（C 展平，增长轴 time，contract_ok=True）

#### `A-reverse-F` — 候选 A：完整反转轴序为 (component,station,time) 并改用 Fortran — 总体 **PASS**

- 新头：axis_order=`['component', 'station', 'time']`，fortran_order=`True`（order `F`）

轴映射（可逐行复核：新头轴位 → 规范轴；步长为元素数，乘 itemsize 得字节）：

| 新头轴位 | 新头轴名 | 对应规范轴(索引) | 末阶段维度 | 新头元素步长 | 规范档元素步长 | 标记 |
| --- | --- | --- | --- | --- | --- | --- |
| 0 | `component` | 2 (`component`) | 3 | 1 | 1 | — |
| 1 | `station` | 1 (`station`) | 2 | 3 | 3 | — |
| 2 | `time` | 0 (`time`) | 5 | 6 | 6 | 新头原生增长位、规范实际增长轴 |
- 各阶段新头应读出 shape：[[3, 2, 1], [3, 2, 2], [3, 2, 3], [3, 2, 5]]
- 地址公式（末阶段系数）：`payload_byte = 8*(6*time + 3*station + 1*component)`
- 相对原文件绝对偏移：`file_offset = data_offset(128) + 8*(6*time + 3*station + 1*component)`
- 原生追加轴：新头位置 2 → `time`；实际增长轴 `time`；轴映射一致；增长步长 6 元素 vs 单批 slab 6 元素
- 首片（仅第一个时刻）可读回：是；首时刻原格跨批保持：是；全域一致：是
- 允许的下一批形状：
  - `f1-next-T+1`：规范 payload `[1, 2, 3]` → 新头坐标序 `[3, 2, 1]`（F 展平，增长轴 time，contract_ok=True）
  - `f2-next-T+2`：规范 payload `[2, 2, 3]` → 新头坐标序 `[3, 2, 2]`（F 展平，增长轴 time，contract_ok=True）

#### `B-move-time-last-C` — 候选 B：只把 time 挪到末轴，其余仍按 C 排 -> 新头序 (station,component,time) C — 总体 **FAIL**

- 新头：axis_order=`['station', 'component', 'time']`，fortran_order=`False`（order `C`）

轴映射（可逐行复核：新头轴位 → 规范轴；步长为元素数，乘 itemsize 得字节）：

| 新头轴位 | 新头轴名 | 对应规范轴(索引) | 末阶段维度 | 新头元素步长 | 规范档元素步长 | 标记 |
| --- | --- | --- | --- | --- | --- | --- |
| 0 | `station` | 1 (`station`) | 2 | 15 | 3 | 新头原生增长位 |
| 1 | `component` | 2 (`component`) | 3 | 5 | 1 | — |
| 2 | `time` | 0 (`time`) | 5 | 1 | 6 | 规范实际增长轴 |
- 各阶段新头应读出 shape：[[2, 3, 1], [2, 3, 2], [2, 3, 3], [2, 3, 5]]
- 地址公式（末阶段系数）：`payload_byte = 8*(1*time + 15*station + 5*component)`
- 相对原文件绝对偏移：`file_offset = data_offset(128) + 8*(1*time + 15*station + 5*component)`
- 原生追加轴：新头位置 0 → `station`；实际增长轴 `time`；轴映射**冲突**；增长步长 15 元素 vs 单批 slab 6 元素
- 首片（仅第一个时刻）可读回：是；首时刻原格跨批保持：否；全域一致：否
- 允许的下一批形状：
  - `f1-next-T+1`：规范 payload `[1, 2, 3]` → 新头坐标序 `[2, 3, 1]`（C 展平，增长轴 station，contract_ok=False）
  - `f2-next-T+2`：规范 payload `[2, 2, 3]` → 新头坐标序 `[2, 3, 2]`（C 展平，增长轴 station，contract_ok=False）
- 增长次序要求冲突：该候选若作为追加头，将沿 `station` 增长，下一批在新头序应为 `[2, 3, 1]`；若把该新头当作追加目标，npy-append-array 会沿 `station` 增长并要求上述 payload 形状；但真实追加 payload 沿 `time` 增长，两个视图对后续块增长次序的要求不同
- 拒收理由：
  - 新头的原生追加轴是其位置 0 的 `station`（C-order 的增长轴），但同一 payload 的实际尾部增长轴是 `time`（规范轴 0），两者不是同一个物理增长轴
  - 新头增长轴步长为 15 元素，不等于原档一个时间片 slab 的 6 元素
  - 进入后续 shape 阶段后，第一个时刻的部分原格不再指向各自的原始字节偏移
- 拒收见证（两个不同物理地址）：
  first conflict @stage m2-time-T2 [original_cells]: coord [0, 0, 1] (time=0, station=0, component=1)
    canonical map -> element 1, payload byte 8, file offset 136 value=2
    view map      -> element 2, payload byte 16, file offset 144 value now at mapped offset=3
    note: first original cell in canonical C enumeration whose byte address changes under the new header

**全轴置换 × C/F 判定矩阵（每个已批/候选置换与 order）**

| # | 新头轴置换（按新头轴位） | order | 首片可行 | 原格跨批保持 | 全域一致 | 增长轴映射 | 判定 | 首个冲突坐标 | 地址(canonical→view element) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | (time, station, component) | C | 是 | 是 | 是 | time@pos0 ✓ | **PASS** |  |  |
| 2 | (time, station, component) | F | 否 | 否 | 否 | component@pos2 ✗ | **FAIL** | time=0/station=0/component=1 | 1→2 |
| 3 | (time, component, station) | C | 否 | 否 | 否 | time@pos0 ✓ | **FAIL** | time=0/station=0/component=1 | 1→2 |
| 4 | (time, component, station) | F | 是 | 否 | 否 | station@pos2 ✗ | **FAIL** | time=0/station=0/component=1 | 1→2 |
| 5 | (station, time, component) | C | 是 | 否 | 否 | station@pos0 ✗ | **FAIL** | time=0/station=1/component=0 | 3→6 |
| 6 | (station, time, component) | F | 否 | 否 | 否 | component@pos2 ✗ | **FAIL** | time=0/station=0/component=1 | 1→2 |
| 7 | (station, component, time) | C | 是 | 否 | 否 | station@pos0 ✗ | **FAIL** | time=0/station=0/component=1 | 1→2 |
| 8 | (station, component, time) | F | 否 | 否 | 否 | time@pos2 ✓ | **FAIL** | time=0/station=0/component=1 | 1→2 |
| 9 | (component, time, station) | C | 否 | 否 | 否 | component@pos0 ✗ | **FAIL** | time=0/station=0/component=1 | 1→2 |
| 10 | (component, time, station) | F | 是 | 否 | 否 | station@pos2 ✗ | **FAIL** | time=0/station=1/component=0 | 3→6 |
| 11 | (component, station, time) | C | 否 | 否 | 否 | component@pos0 ✗ | **FAIL** | time=0/station=0/component=1 | 1→2 |
| 12 | (component, station, time) | F | 是 | 是 | 是 | time@pos2 ✓ | **PASS** |  |  |

**双视图集合 `two_views_compliant_V0_A`：兼容** （成员 ['V0-canonical-C', 'A-reverse-F']；各自增长轴 ['time']；增长次序冲突=False）

- `V0-canonical-C` 设备原头 (time,station,component) C —— 普通 append 的实际目标: PASS，首片可行=True，增长轴=time
- `A-reverse-F` 候选 A：完整反转轴序为 (component,station,time) 并改用 Fortran: PASS，首片可行=True，增长轴=time

**双视图集合 `two_views_conflict_V0_B`：不兼容** （成员 ['V0-canonical-C', 'B-move-time-last-C']；各自增长轴 ['time', 'station']；增长次序冲突=True）

- `V0-canonical-C` 设备原头 (time,station,component) C —— 普通 append 的实际目标: PASS，首片可行=True，增长轴=time
- `B-move-time-last-C` 候选 B：只把 time 挪到末轴，其余仍按 C 排 -> 新头序 (station,component,time) C: FAIL，首片可行=True，增长轴=station

### 清单 `control-s1-singleton-station`

对照实验：把另一个轴 station 设成 1（只有一个站），component=3，time 首片仍为 1 后扩到 2。不能只数当前长度大于 1 的轴（首片时只有 component 一维变长）就判定布局等价；必须按地址公式与增长轴核对。

- 真实 NPY：`evidence/control_s1/device_control_s1.npy`
- 真实头：shape `(2, 1, 3)`，fortran_order=`False`，dtype `i8`，data_offset=`128`
- 规范轴名：`['time', 'station', 'component']`；设备档顺序：C
- 阶段 shape：`m1-T1-S1`=(1, 1, 3)；`m2-T2-S1`=(2, 1, 3)；`f1`=(3, 1, 3)

**批次契约（npy-append-array 规则：C 沿轴 0、F 沿末轴）**

| 批次 | current shape | batch shape | 非增长轴要求 | 判定 |
| --- | --- | --- | --- | --- |
| m1-T1-S1 | [1, 1, 3] | [1, 1, 3] | [1, 3] | LEGAL |
| m2-T2-S1 | [1, 1, 3] | [1, 1, 3] | [1, 3] | LEGAL |
| f1 | [2, 1, 3] | [1, 1, 3] | [1, 3] | LEGAL |

**候选视图判定**

#### `V0-canonical-C` — 设备原头 (time,station,component) C — 总体 **PASS**

- 新头：axis_order=`['time', 'station', 'component']`，fortran_order=`False`（order `C`）

轴映射（可逐行复核：新头轴位 → 规范轴；步长为元素数，乘 itemsize 得字节）：

| 新头轴位 | 新头轴名 | 对应规范轴(索引) | 末阶段维度 | 新头元素步长 | 规范档元素步长 | 标记 |
| --- | --- | --- | --- | --- | --- | --- |
| 0 | `time` | 0 (`time`) | 3 | 3 | 3 | 新头原生增长位、规范实际增长轴 |
| 1 | `station` | 1 (`station`) | 1 | 3 | 3 | — |
| 2 | `component` | 2 (`component`) | 3 | 1 | 1 | — |
- 各阶段新头应读出 shape：[[1, 1, 3], [2, 1, 3], [3, 1, 3]]
- 地址公式（末阶段系数）：`payload_byte = 8*(3*time + 3*station + 1*component)`
- 相对原文件绝对偏移：`file_offset = data_offset(128) + 8*(3*time + 3*station + 1*component)`
- 原生追加轴：新头位置 0 → `time`；实际增长轴 `time`；轴映射一致；增长步长 3 元素 vs 单批 slab 3 元素
- 首片（仅第一个时刻）可读回：是；首时刻原格跨批保持：是；全域一致：是
- 允许的下一批形状：
  - `f1`：规范 payload `[1, 1, 3]` → 新头坐标序 `[1, 1, 3]`（C 展平，增长轴 time，contract_ok=True）

#### `A-reverse-F` — 候选 A：(component,station,time) F（station 长度为 1 也不影响） — 总体 **PASS**

- 新头：axis_order=`['component', 'station', 'time']`，fortran_order=`True`（order `F`）

轴映射（可逐行复核：新头轴位 → 规范轴；步长为元素数，乘 itemsize 得字节）：

| 新头轴位 | 新头轴名 | 对应规范轴(索引) | 末阶段维度 | 新头元素步长 | 规范档元素步长 | 标记 |
| --- | --- | --- | --- | --- | --- | --- |
| 0 | `component` | 2 (`component`) | 3 | 1 | 1 | — |
| 1 | `station` | 1 (`station`) | 1 | 3 | 3 | — |
| 2 | `time` | 0 (`time`) | 3 | 3 | 3 | 新头原生增长位、规范实际增长轴 |
- 各阶段新头应读出 shape：[[3, 1, 1], [3, 1, 2], [3, 1, 3]]
- 地址公式（末阶段系数）：`payload_byte = 8*(3*time + 3*station + 1*component)`
- 相对原文件绝对偏移：`file_offset = data_offset(128) + 8*(3*time + 3*station + 1*component)`
- 原生追加轴：新头位置 2 → `time`；实际增长轴 `time`；轴映射一致；增长步长 3 元素 vs 单批 slab 3 元素
- 首片（仅第一个时刻）可读回：是；首时刻原格跨批保持：是；全域一致：是
- 允许的下一批形状：
  - `f1`：规范 payload `[1, 1, 3]` → 新头坐标序 `[3, 1, 1]`（F 展平，增长轴 time，contract_ok=True）

#### `B-move-time-last-C` — 候选 B：(station,component,time) C；T=1 首片仍碰巧同址，T->2 后 component 步长被 T 改写 — 总体 **FAIL**

- 新头：axis_order=`['station', 'component', 'time']`，fortran_order=`False`（order `C`）

轴映射（可逐行复核：新头轴位 → 规范轴；步长为元素数，乘 itemsize 得字节）：

| 新头轴位 | 新头轴名 | 对应规范轴(索引) | 末阶段维度 | 新头元素步长 | 规范档元素步长 | 标记 |
| --- | --- | --- | --- | --- | --- | --- |
| 0 | `station` | 1 (`station`) | 1 | 9 | 3 | 新头原生增长位 |
| 1 | `component` | 2 (`component`) | 3 | 3 | 1 | — |
| 2 | `time` | 0 (`time`) | 3 | 1 | 3 | 规范实际增长轴 |
- 各阶段新头应读出 shape：[[1, 3, 1], [1, 3, 2], [1, 3, 3]]
- 地址公式（末阶段系数）：`payload_byte = 8*(1*time + 9*station + 3*component)`
- 相对原文件绝对偏移：`file_offset = data_offset(128) + 8*(1*time + 9*station + 3*component)`
- 原生追加轴：新头位置 0 → `station`；实际增长轴 `time`；轴映射**冲突**；增长步长 9 元素 vs 单批 slab 3 元素
- 首片（仅第一个时刻）可读回：是；首时刻原格跨批保持：否；全域一致：否
- 允许的下一批形状：
  - `f1`：规范 payload `[1, 1, 3]` → 新头坐标序 `[1, 3, 1]`（C 展平，增长轴 station，contract_ok=False）
- 增长次序要求冲突：该候选若作为追加头，将沿 `station` 增长，下一批在新头序应为 `[1, 3, 1]`；若把该新头当作追加目标，npy-append-array 会沿 `station` 增长并要求上述 payload 形状；但真实追加 payload 沿 `time` 增长，两个视图对后续块增长次序的要求不同
- 拒收理由：
  - 新头的原生追加轴是其位置 0 的 `station`（C-order 的增长轴），但同一 payload 的实际尾部增长轴是 `time`（规范轴 0），两者不是同一个物理增长轴
  - 新头增长轴步长为 9 元素，不等于原档一个时间片 slab 的 3 元素
  - 进入后续 shape 阶段后，第一个时刻的部分原格不再指向各自的原始字节偏移
- 拒收见证（两个不同物理地址）：
  first conflict @stage m2-T2-S1 [original_cells]: coord [0, 0, 1] (time=0, station=0, component=1)
    canonical map -> element 1, payload byte 8, file offset 136 value=102
    view map      -> element 2, payload byte 16, file offset 144 value now at mapped offset=103
    note: first original cell in canonical C enumeration whose byte address changes under the new header

**全轴置换 × C/F 判定矩阵（每个已批/候选置换与 order）**

| # | 新头轴置换（按新头轴位） | order | 首片可行 | 原格跨批保持 | 全域一致 | 增长轴映射 | 判定 | 首个冲突坐标 | 地址(canonical→view element) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | (time, station, component) | C | 是 | 是 | 是 | time@pos0 ✓ | **PASS** |  |  |
| 2 | (time, station, component) | F | 是 | 否 | 否 | component@pos2 ✗ | **FAIL** | time=0/station=0/component=1 | 1→2 |
| 3 | (time, component, station) | C | 是 | 是 | 是 | time@pos0 ✓ | **PASS** |  |  |
| 4 | (time, component, station) | F | 是 | 否 | 否 | station@pos2 ✗ | **FAIL** | time=0/station=0/component=1 | 1→2 |
| 5 | (station, time, component) | C | 是 | 是 | 是 | station@pos0 ✗ | **FAIL** |  |  |
| 6 | (station, time, component) | F | 是 | 否 | 否 | component@pos2 ✗ | **FAIL** | time=0/station=0/component=1 | 1→2 |
| 7 | (station, component, time) | C | 是 | 否 | 否 | station@pos0 ✗ | **FAIL** | time=0/station=0/component=1 | 1→2 |
| 8 | (station, component, time) | F | 是 | 是 | 是 | time@pos2 ✓ | **PASS** |  |  |
| 9 | (component, time, station) | C | 是 | 否 | 否 | component@pos0 ✗ | **FAIL** | time=0/station=0/component=1 | 1→2 |
| 10 | (component, time, station) | F | 是 | 是 | 是 | station@pos2 ✗ | **FAIL** |  |  |
| 11 | (component, station, time) | C | 是 | 否 | 否 | component@pos0 ✗ | **FAIL** | time=0/station=0/component=1 | 1→2 |
| 12 | (component, station, time) | F | 是 | 是 | 是 | time@pos2 ✓ | **PASS** |  |  |

**双视图集合 `pair-V0-A`：兼容** （成员 ['V0-canonical-C', 'A-reverse-F']；各自增长轴 ['time']；增长次序冲突=False）

- `V0-canonical-C` 设备原头 (time,station,component) C: PASS，首片可行=True，增长轴=time
- `A-reverse-F` 候选 A：(component,station,time) F（station 长度为 1 也不影响）: PASS，首片可行=True，增长轴=time

### 清单 `dual-views-and-illegal-axis-1-to-2`

双视图底稿：time 首片长度 1，第二批改 time 扩到 2（合法尾部追加）；随后第三批让原本不应增长的 station 轴从 1 改成 2，这是明确不相容用例——npy-append-array 的 append 在形状核对阶段直接拒绝。两个合规视图 V0=(time,station,component) C 与 A=(component,station,time) F 只覆盖合法前缀；坏批次不写入原文件，另在 scratch 副本上复现库的拒绝行为。

- 真实 NPY：`evidence/illegal_growth/device_113.npy`
- 真实头：shape `(2, 1, 3)`，fortran_order=`False`，dtype `i8`，data_offset=`128`
- 规范轴名：`['time', 'station', 'component']`；设备档顺序：C
- 阶段 shape：`m1-T1-S1`=(1, 1, 3)；`m2-T2-S1`=(2, 1, 3)

**批次契约（npy-append-array 规则：C 沿轴 0、F 沿末轴）**

| 批次 | current shape | batch shape | 非增长轴要求 | 判定 |
| --- | --- | --- | --- | --- |
| m1-T1-S1 | [1, 1, 3] | [1, 1, 3] | [1, 3] | LEGAL |
| m2-T2-S1 | [1, 1, 3] | [1, 1, 3] | [1, 3] | LEGAL |
| m3-station-1-to-2 | [2, 1, 3] | [1, 2, 3] | [1, 3] | VIOLATION |

**候选视图判定**

#### `V0-canonical-C` — 规范底稿头 (time,station,component) C — 总体 **PASS**

- 新头：axis_order=`['time', 'station', 'component']`，fortran_order=`False`（order `C`）

轴映射（可逐行复核：新头轴位 → 规范轴；步长为元素数，乘 itemsize 得字节）：

| 新头轴位 | 新头轴名 | 对应规范轴(索引) | 末阶段维度 | 新头元素步长 | 规范档元素步长 | 标记 |
| --- | --- | --- | --- | --- | --- | --- |
| 0 | `time` | 0 (`time`) | 2 | 3 | 3 | 新头原生增长位、规范实际增长轴 |
| 1 | `station` | 1 (`station`) | 1 | 3 | 3 | — |
| 2 | `component` | 2 (`component`) | 3 | 1 | 1 | — |
- 各阶段新头应读出 shape：[[1, 1, 3], [2, 1, 3]]
- 地址公式（末阶段系数）：`payload_byte = 8*(3*time + 3*station + 1*component)`
- 相对原文件绝对偏移：`file_offset = data_offset(128) + 8*(3*time + 3*station + 1*component)`
- 原生追加轴：新头位置 0 → `time`；实际增长轴 `time`；轴映射一致；增长步长 3 元素 vs 单批 slab 3 元素
- 首片（仅第一个时刻）可读回：是；首时刻原格跨批保持：是；全域一致：是

#### `A-reverse-F` — 报表视图 (component,station,time) F — 总体 **PASS**

- 新头：axis_order=`['component', 'station', 'time']`，fortran_order=`True`（order `F`）

轴映射（可逐行复核：新头轴位 → 规范轴；步长为元素数，乘 itemsize 得字节）：

| 新头轴位 | 新头轴名 | 对应规范轴(索引) | 末阶段维度 | 新头元素步长 | 规范档元素步长 | 标记 |
| --- | --- | --- | --- | --- | --- | --- |
| 0 | `component` | 2 (`component`) | 3 | 1 | 1 | — |
| 1 | `station` | 1 (`station`) | 1 | 3 | 3 | — |
| 2 | `time` | 0 (`time`) | 2 | 3 | 3 | 新头原生增长位、规范实际增长轴 |
- 各阶段新头应读出 shape：[[3, 1, 1], [3, 1, 2]]
- 地址公式（末阶段系数）：`payload_byte = 8*(3*time + 3*station + 1*component)`
- 相对原文件绝对偏移：`file_offset = data_offset(128) + 8*(3*time + 3*station + 1*component)`
- 原生追加轴：新头位置 2 → `time`；实际增长轴 `time`；轴映射一致；增长步长 3 元素 vs 单批 slab 3 元素
- 首片（仅第一个时刻）可读回：是；首时刻原格跨批保持：是；全域一致：是

#### `B-move-time-last-C` — 陷阱候选 (station,component,time) C：单看 T=1 可行，跨批失败 — 总体 **FAIL**

- 新头：axis_order=`['station', 'component', 'time']`，fortran_order=`False`（order `C`）

轴映射（可逐行复核：新头轴位 → 规范轴；步长为元素数，乘 itemsize 得字节）：

| 新头轴位 | 新头轴名 | 对应规范轴(索引) | 末阶段维度 | 新头元素步长 | 规范档元素步长 | 标记 |
| --- | --- | --- | --- | --- | --- | --- |
| 0 | `station` | 1 (`station`) | 1 | 6 | 3 | 新头原生增长位 |
| 1 | `component` | 2 (`component`) | 3 | 2 | 1 | — |
| 2 | `time` | 0 (`time`) | 2 | 1 | 3 | 规范实际增长轴 |
- 各阶段新头应读出 shape：[[1, 3, 1], [1, 3, 2]]
- 地址公式（末阶段系数）：`payload_byte = 8*(1*time + 6*station + 2*component)`
- 相对原文件绝对偏移：`file_offset = data_offset(128) + 8*(1*time + 6*station + 2*component)`
- 原生追加轴：新头位置 0 → `station`；实际增长轴 `time`；轴映射**冲突**；增长步长 6 元素 vs 单批 slab 3 元素
- 首片（仅第一个时刻）可读回：是；首时刻原格跨批保持：否；全域一致：否
- 拒收理由：
  - 新头的原生追加轴是其位置 0 的 `station`（C-order 的增长轴），但同一 payload 的实际尾部增长轴是 `time`（规范轴 0），两者不是同一个物理增长轴
  - 新头增长轴步长为 6 元素，不等于原档一个时间片 slab 的 3 元素
  - 进入后续 shape 阶段后，第一个时刻的部分原格不再指向各自的原始字节偏移
- 拒收见证（两个不同物理地址）：
  first conflict @stage m2-T2-S1 [original_cells]: coord [0, 0, 1] (time=0, station=0, component=1)
    canonical map -> element 1, payload byte 8, file offset 136 value=2
    view map      -> element 2, payload byte 16, file offset 144 value now at mapped offset=3
    note: first original cell in canonical C enumeration whose byte address changes under the new header

**全轴置换 × C/F 判定矩阵（每个已批/候选置换与 order）**

| # | 新头轴置换（按新头轴位） | order | 首片可行 | 原格跨批保持 | 全域一致 | 增长轴映射 | 判定 | 首个冲突坐标 | 地址(canonical→view element) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | (time, station, component) | C | 是 | 是 | 是 | time@pos0 ✓ | **PASS** |  |  |
| 2 | (time, station, component) | F | 是 | 否 | 否 | component@pos2 ✗ | **FAIL** | time=0/station=0/component=1 | 1→2 |
| 3 | (time, component, station) | C | 是 | 是 | 是 | time@pos0 ✓ | **PASS** |  |  |
| 4 | (time, component, station) | F | 是 | 否 | 否 | station@pos2 ✗ | **FAIL** | time=0/station=0/component=1 | 1→2 |
| 5 | (station, time, component) | C | 是 | 是 | 是 | station@pos0 ✗ | **FAIL** |  |  |
| 6 | (station, time, component) | F | 是 | 否 | 否 | component@pos2 ✗ | **FAIL** | time=0/station=0/component=1 | 1→2 |
| 7 | (station, component, time) | C | 是 | 否 | 否 | station@pos0 ✗ | **FAIL** | time=0/station=0/component=1 | 1→2 |
| 8 | (station, component, time) | F | 是 | 是 | 是 | time@pos2 ✓ | **PASS** |  |  |
| 9 | (component, time, station) | C | 是 | 否 | 否 | component@pos0 ✗ | **FAIL** | time=0/station=0/component=1 | 1→2 |
| 10 | (component, time, station) | F | 是 | 是 | 是 | station@pos2 ✗ | **FAIL** |  |  |
| 11 | (component, station, time) | C | 是 | 否 | 否 | component@pos0 ✗ | **FAIL** | time=0/station=0/component=1 | 1→2 |
| 12 | (component, station, time) | F | 是 | 是 | 是 | time@pos2 ✓ | **PASS** |  |  |

**双视图集合 `two_views_on_legal_prefix`：兼容** （成员 ['V0-canonical-C', 'A-reverse-F']；各自增长轴 ['time']；增长次序冲突=False）

- `V0-canonical-C` 规范底稿头 (time,station,component) C: PASS，首片可行=True，增长轴=time
- `A-reverse-F` 报表视图 (component,station,time) F: PASS，首片可行=True，增长轴=time

**明确不相容用例：非增长轴 1→2**

- 批次 m3-station-1-to-2 让非增长轴 station 从 1 变成 2；npy-append-array 在形状核对阶段、任何写入之前即抛出 ValueError。若强行把头改成 [3, 2, 3] 以接纳该批，既有单元 {'time': 1, 'station': 0, 'component': 0} 的地址会从元素 3 移到元素 6，恰好撞入尾部追加区，因此该批次与原 C 档增长契约明确不相容。
- 原存储映射首个冲突坐标 `{'time': 1, 'station': 0, 'component': 0}`：实际元素 `3`（文件偏移 `152`，读到 4）
- 强制改头 `[3, 2, 3]` 后同一坐标指向元素 `6`（文件偏移 `176`，该处为 None）
- 坏批次新轴单元 `[0, 1, 0]` 若按尾部裸写将落在 元素 `9`（偏移 `200`）

### 清单 `big-legal-header-two-future-shapes`

很大的合法 NPY 头：声明 time=10^18、station=2、component=3 的 int64 档（声明 payload 约 4.8 EB），只写头块、不保留也不读全量数据。给出未来追加的两个 shape（Δtime=10^9 与 Δtime=2*10^9），用纯符号/大整数地址公式对每种轴置换与 C/F order 给判定。

- 真实 NPY：`evidence/big_header/big_legal_header.npy`
- 真实头：shape `(1000000000000000000, 2, 3)`，fortran_order=`False`，dtype `i8`，data_offset=`128`
- 规范轴名：`['time', 'station', 'component']`；设备档顺序：C
- 阶段 shape：`header`=(1000000000000000000, 2, 3)；`future-batch-1`=(1000000001000000000, 2, 3)；`future-batch-2`=(1000000003000000000, 2, 3)

**批次契约（npy-append-array 规则：C 沿轴 0、F 沿末轴）**

| 批次 | current shape | batch shape | 非增长轴要求 | 判定 |
| --- | --- | --- | --- | --- |
| future-batch-1 | [1000000000000000000, 2, 3] | [1000000000, 2, 3] | [2, 3] | LEGAL |
| future-batch-2 | [1000000001000000000, 2, 3] | [2000000000, 2, 3] | [2, 3] | LEGAL |

**候选视图判定**

#### `V0-canonical-C` — 规范头 (time,station,component) C — 总体 **PASS**

- 新头：axis_order=`['time', 'station', 'component']`，fortran_order=`False`（order `C`）

轴映射（可逐行复核：新头轴位 → 规范轴；步长为元素数，乘 itemsize 得字节）：

| 新头轴位 | 新头轴名 | 对应规范轴(索引) | 末阶段维度 | 新头元素步长 | 规范档元素步长 | 标记 |
| --- | --- | --- | --- | --- | --- | --- |
| 0 | `time` | 0 (`time`) | 1000000003000000000 | 6 | 6 | 新头原生增长位、规范实际增长轴 |
| 1 | `station` | 1 (`station`) | 2 | 3 | 3 | — |
| 2 | `component` | 2 (`component`) | 3 | 1 | 1 | — |
- 各阶段新头应读出 shape：[[1000000000000000000, 2, 3], [1000000001000000000, 2, 3], [1000000003000000000, 2, 3]]
- 地址公式（末阶段系数）：`payload_byte = 8*(6*time + 3*station + 1*component)`
- 相对原文件绝对偏移：`file_offset = data_offset(128) + 8*(6*time + 3*station + 1*component)`
- 原生追加轴：新头位置 0 → `time`；实际增长轴 `time`；轴映射一致；增长步长 6 元素 vs 单批 slab 6 元素
- 首片（仅第一个时刻）可读回：是；首时刻原格跨批保持：是；全域一致：是
- 允许的下一批形状：
  - `future-batch-1`：规范 payload `[1000000000, 2, 3]` → 新头坐标序 `[1000000000, 2, 3]`（C 展平，增长轴 time，contract_ok=True）
  - `future-batch-2`：规范 payload `[2000000000, 2, 3]` → 新头坐标序 `[2000000000, 2, 3]`（C 展平，增长轴 time，contract_ok=True）

#### `A-reverse-F` — 反序 + Fortran：(component,station,time) F — 总体 **PASS**

- 新头：axis_order=`['component', 'station', 'time']`，fortran_order=`True`（order `F`）

轴映射（可逐行复核：新头轴位 → 规范轴；步长为元素数，乘 itemsize 得字节）：

| 新头轴位 | 新头轴名 | 对应规范轴(索引) | 末阶段维度 | 新头元素步长 | 规范档元素步长 | 标记 |
| --- | --- | --- | --- | --- | --- | --- |
| 0 | `component` | 2 (`component`) | 3 | 1 | 1 | — |
| 1 | `station` | 1 (`station`) | 2 | 3 | 3 | — |
| 2 | `time` | 0 (`time`) | 1000000003000000000 | 6 | 6 | 新头原生增长位、规范实际增长轴 |
- 各阶段新头应读出 shape：[[3, 2, 1000000000000000000], [3, 2, 1000000001000000000], [3, 2, 1000000003000000000]]
- 地址公式（末阶段系数）：`payload_byte = 8*(6*time + 3*station + 1*component)`
- 相对原文件绝对偏移：`file_offset = data_offset(128) + 8*(6*time + 3*station + 1*component)`
- 原生追加轴：新头位置 2 → `time`；实际增长轴 `time`；轴映射一致；增长步长 6 元素 vs 单批 slab 6 元素
- 首片（仅第一个时刻）可读回：是；首时刻原格跨批保持：是；全域一致：是
- 允许的下一批形状：
  - `future-batch-1`：规范 payload `[1000000000, 2, 3]` → 新头坐标序 `[3, 2, 1000000000]`（F 展平，增长轴 time，contract_ok=True）
  - `future-batch-2`：规范 payload `[2000000000, 2, 3]` → 新头坐标序 `[3, 2, 2000000000]`（F 展平，增长轴 time，contract_ok=True）

#### `B-move-time-last-C` — 只挪 time 到末轴仍 C：(station,component,time) C（在超大 T 下首片即冲突） — 总体 **FAIL**

- 新头：axis_order=`['station', 'component', 'time']`，fortran_order=`False`（order `C`）

轴映射（可逐行复核：新头轴位 → 规范轴；步长为元素数，乘 itemsize 得字节）：

| 新头轴位 | 新头轴名 | 对应规范轴(索引) | 末阶段维度 | 新头元素步长 | 规范档元素步长 | 标记 |
| --- | --- | --- | --- | --- | --- | --- |
| 0 | `station` | 1 (`station`) | 2 | 3000000009000000000 | 3 | 新头原生增长位 |
| 1 | `component` | 2 (`component`) | 3 | 1000000003000000000 | 1 | — |
| 2 | `time` | 0 (`time`) | 1000000003000000000 | 1 | 6 | 规范实际增长轴 |
- 各阶段新头应读出 shape：[[2, 3, 1000000000000000000], [2, 3, 1000000001000000000], [2, 3, 1000000003000000000]]
- 地址公式（末阶段系数）：`payload_byte = 8*(1*time + 3000000009000000000*station + 1000000003000000000*component)`
- 相对原文件绝对偏移：`file_offset = data_offset(128) + 8*(1*time + 3000000009000000000*station + 1000000003000000000*component)`
- 原生追加轴：新头位置 0 → `station`；实际增长轴 `time`；轴映射**冲突**；增长步长 3000000009000000000 元素 vs 单批 slab 6 元素
- 首片（仅第一个时刻）可读回：否；首时刻原格跨批保持：否；全域一致：否
- 允许的下一批形状：
  - `future-batch-1`：规范 payload `[1000000000, 2, 3]` → 新头坐标序 `[2, 3, 1000000000]`（C 展平，增长轴 station，contract_ok=False）
  - `future-batch-2`：规范 payload `[2000000000, 2, 3]` → 新头坐标序 `[2, 3, 2000000000]`（C 展平，增长轴 station，contract_ok=False）
- 增长次序要求冲突：该候选若作为追加头，将沿 `station` 增长，下一批在新头序应为 `[2, 3, 1000000000]`；若把该新头当作追加目标，npy-append-array 会沿 `station` 增长并要求上述 payload 形状；但真实追加 payload 沿 `time` 增长，两个视图对后续块增长次序的要求不同
- 拒收理由：
  - 新头的原生追加轴是其位置 0 的 `station`（C-order 的增长轴），但同一 payload 的实际尾部增长轴是 `time`（规范轴 0），两者不是同一个物理增长轴
  - 新头增长轴步长为 3000000009000000000 元素，不等于原档一个时间片 slab 的 6 元素
  - 进入后续 shape 阶段后，第一个时刻的部分原格不再指向各自的原始字节偏移
- 拒收见证（两个不同物理地址）：
  first conflict @stage header [full_domain_probe]: coord [0, 0, 1] (time=0, station=0, component=1)
    canonical map -> element 1, payload byte 8, file offset 136 value=None
    view map      -> element 1000000000000000000, payload byte 8000000000000000000, file offset 8000000000000000128 value now at mapped offset=None
    note: fastest active axis with differing stride is component (canonical weight 1 vs view weight 1000000000000000000)

**全轴置换 × C/F 判定矩阵（每个已批/候选置换与 order）**

| # | 新头轴置换（按新头轴位） | order | 首片可行 | 原格跨批保持 | 全域一致 | 增长轴映射 | 判定 | 首个冲突坐标 | 地址(canonical→view element) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | (time, station, component) | C | 是 | 是 | 是 | time@pos0 ✓ | **PASS** |  |  |
| 2 | (time, station, component) | F | 否 | 否 | 否 | component@pos2 ✗ | **FAIL** | time=0/station=0/component=1 | 1→2000000000000000000 |
| 3 | (time, component, station) | C | 否 | 否 | 否 | time@pos0 ✓ | **FAIL** | time=0/station=0/component=1 | 1→2 |
| 4 | (time, component, station) | F | 否 | 否 | 否 | station@pos2 ✗ | **FAIL** | time=0/station=0/component=1 | 1→1000000000000000000 |
| 5 | (station, time, component) | C | 否 | 否 | 否 | station@pos0 ✗ | **FAIL** | time=0/station=1/component=0 | 3→3000000000000000000 |
| 6 | (station, time, component) | F | 否 | 否 | 否 | component@pos2 ✗ | **FAIL** | time=0/station=0/component=1 | 1→2000000000000000000 |
| 7 | (station, component, time) | C | 否 | 否 | 否 | station@pos0 ✗ | **FAIL** | time=0/station=0/component=1 | 1→1000000000000000000 |
| 8 | (station, component, time) | F | 否 | 否 | 否 | time@pos2 ✓ | **FAIL** | time=0/station=0/component=1 | 1→2 |
| 9 | (component, time, station) | C | 否 | 否 | 否 | component@pos0 ✗ | **FAIL** | time=0/station=0/component=1 | 1→2000000000000000000 |
| 10 | (component, time, station) | F | 否 | 否 | 否 | station@pos2 ✗ | **FAIL** | time=0/station=1/component=0 | 3→3000000000000000000 |
| 11 | (component, station, time) | C | 否 | 否 | 否 | component@pos0 ✗ | **FAIL** | time=0/station=0/component=1 | 1→2000000000000000000 |
| 12 | (component, station, time) | F | 是 | 是 | 是 | time@pos2 ✓ | **PASS** |  |  |

**双视图集合 `pair-V0-A`：兼容** （成员 ['V0-canonical-C', 'A-reverse-F']；各自增长轴 ['time']；增长次序冲突=False）

- `V0-canonical-C` 规范头 (time,station,component) C: PASS，首片可行=True，增长轴=time
- `A-reverse-F` 反序 + Fortran：(component,station,time) F: PASS，首片可行=True，增长轴=time

## 产物清单

- `check_axis_views.py`：仓库根目录便捷入口（等价 `python -m axisview_check.cli`）。
- `axisview_check/`：可反复调用的核对包（`npy_header.py` 真实头解析、`layout.py` 布局数学与判定、`manifest.py` 清单运行器、`report.py` 渲染、`cli.py` 命令行、`README.md` 用法）。
- `tests/test_axisview_check.py`：7 个自包含测试（公式恒等、B 冲突、矩阵通过集、真实头、清单端到端、非法增长见证、超大符号场景），`.venv/bin/python tests/test_axisview_check.py` 直接运行。
- `scenarios/manifest_*.json`：四份可复核清单（主样例、S=1 对照、双视图+非法增长、超大头）。
- `tools/build_evidence.py`：幂等证据构建脚本（只用未改动的 NpyAppendArray）。
- `evidence/tsc_main/device_tsc.npy`：两时刻真实小 NPY（12 个 int64）。
- `evidence/tsc_main/views/view_A_reverse_F_shape_3_2_2.npy`：A 视图真实 NPY（新头+同字节拷贝）。
- `evidence/tsc_main/views/view_B_stage0_shape_2_3_1.npy` / `view_B_stage1_shape_2_3_2.npy`：B 首片碰巧可读 / 跨批错位的对照 NPY。
- `evidence/control_s1/device_control_s1.npy`：station=1 对照档。
- `evidence/illegal_growth/device_113.npy`：T=2、S=1 合法前缀；`scratch_append_b3.npy` 为库拒绝实验副本。
- `evidence/big_header/big_legal_header.npy`：超大合法头（无头外数据）。
- `evidence/results/*.result.json`、`byte_verification.json`、`library_contract_probe.json`、`verdict.json`：机器可读证据。

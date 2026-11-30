# 可变字体命名表合并 —— 交接报告

## 1. 范围与建模

沙箱内只有 fontTools 快照，没有随附字体或交接单，因此本方案按题述规则把场景实例化为三个登记在册的可变字体源文件，全部产物与验证均用常规 fontTools（4.68.1.dev0）重开得出。

- 源文件：`task_work/fonts/source1.ttf`、`source2.ttf`、`source3.ttf`
- 登记与核准数据：`task_work/scripts/registry.json`
- 准许的自定义名称号（少量白名单）：**256、257、258**

读端（机台）与登记的平台/编码/语言查找顺序（取第一条存在的记录）：

| 机台 | 查找顺序 |
|---|---|
| `M_WIN_EN` Windows 英文 | `(3,1,1033)` |
| `M_WIN_FR` Windows 法文 | `(3,1,1036)` → `(3,1,1033)` 回退 |
| `M_MAC_EN` Mac Roman 英文 | `(1,0,0)` |

识别器模拟与整数引用解析见 `task_work/scripts/recognizer.py`，与 fontTools 的 `name.getName` 同一“按序取第一条”语义。

## 2. 各读端在原件上逐项试出的真实记录

| 字段 | 源 / 身份 | 源 nameID | `M_WIN_EN` | `M_WIN_FR` | `M_MAC_EN` |
|---|---|---|---|---|---|
| `W` fvar 轴 `wdth`（旧窗固化） | source1 | 256 | `(3,1,1033) Width` | `(3,1,1033) Width`（英文回退） | — |
| `ST` STAT 轴名+轴值 | source1 | 256 | `(3,1,1033) Width` | — | — |
| `I` 命名实例 `wdth=125` | source1 | 258 | `(3,1,1033) Width` | `(3,1,1036) Largeur`（先法文） | — |
| `C` fvar 轴 `cntr` | source2 | 256 | `(3,1,1033) Width` | — | — |
| `W2` fvar 轴 `opsz`（真同义轴） | source2 | 257 | `(3,1,1033) Width` | — | — |
| `SI` 命名实例 `cntr=100` | source2 | 258 | `(3,1,1033) Wide` | `(3,1,1036) Largeur` | — |
| `B` fvar 轴 `wght`（含 Mac 行） | source3 | 258 | `(3,1,1033) Width` | — | `(1,0,0) Width` |
| `S` fvar 轴 `slnt` | source3 | 259 | `(3,1,1033) Width` | — | — |

机器明细 JSON：`task_work/out/analysis.json` 的 `source_reads`。

## 3. 成品槽位分配（自定义名称号最少）

穷举 729 种白名单分配（`task_work/scripts/prove_minimality.py`），可行解 32 个，**最少必须 3 个槽**，2 个槽无解；平手时按交接单优先序 `W → I → ST → C → W2 → SI → B → S` 取解。

| 成品槽 | 记录集合 | 共用该槽的字段 |
|---|---|---|
| **256** | `(3,1,1033) Width`；另在 source3 成品含 `(1,0,0) Width` | `W`（固化留槽）、`ST`、`C`、`W2`、`B`、`S` |
| **257** | `(3,1,1033) Width` + `(3,1,1036) Largeur` | `I`（批准改指，独立槽） |
| **258** | `(3,1,1033) Wide` + `(3,1,1036) Largeur` | `SI` |

成品文件（每个只含自身字段实际引用的槽与记录）：

- `task_work/out/source1-product.ttf`：引用 256、257；`wdth` 轴与 STAT 留 256，实例改指 257
- `task_work/out/source2-product.ttf`：引用 256、258；`cntr`/`opsz` 并入 256，实例留 258
- `task_work/out/source3-product.ttf`：仅引用 256；`wght`、`slnt` 全部改指 256（Mac 行随 `B` 带入）

## 4. 实际无法同用的槽、平台与语种

- **`I` 不能并入 256（核心冲突）**：256 被固化轴 `W` 占用且只许英文。若实例共用 256 并追加 `(3,1,1036) Largeur`，`M_WIN_FR` 查轴会先命中法文，实际记录从核准的 `(3,1,1033) Width` 变成 `(3,1,1036) Largeur`，丧失英文回退。反证见 `task_work/out/counterfactual.json`（回归可复现）。给实例另开获准槽 257 后两边口径各自保留。
- **`SI` 不能用 256 也不能用 257**：
  - 对 256：同一 `(3,1,1033)` 上槽内是 `Width`、字段要求 `Wide`，记录直接冲突；且加入法文行会同时破坏 `W/ST/C/W2` 的英文读取。
  - 对 257：同一 `(3,1,1033)` 上槽内 `Width` ≠ `Wide`，并使 `I` 在 `M_WIN_EN` 改读 `Wide`。法文 `Largeur` 同字不等于可借用——借用前提是所有申请机台重开后都拿到各自核准的实际名字，英文行不满足。
- **256 跨源编号（source1/source2）**：两边都只有 `(3,1,1033) Width`，逐机台核对一致，**核准按编号合并**，字段身份（轴/STAT/实例）在 fvar/STAT 整数引用上原样保留。
- **258 跨源编号（source2/source3）禁止按编号合并**：source2 的 258 是 `Wide/Largeur`，source3 的 258 是 Windows+Mac 的 `Width`；编号相同但记录未核对一致，不合表，`B` 批准改指 256。
- **语种行保护**：未批准改变的机台继续取同一语言行；标签相同不自动允许换语种。该不变量由求解器对槽内所有在册字段逐机台校验“合并后首条命中 = 核准命中”来强制（见 `compatibility_blockers`）。

## 5. fontTools 重开验证

`task_work/scripts/verify.py`（结果 `task_work/out/verification.json`，0 失败）：

- 每个 fvar 轴、命名实例、STAT 项的整数 nameID 都在白名单内且无悬空引用；各机台重开后实际命中记录与核准记录逐条相等。
- `glyf/loca/gvar/cmap/hmtx/hhea/maxp/post/OS/2` 等表字节级一致；表目录除 `name/fvar/STAT/head` 外无变化。字形轮廓、gvar 坐标增量、轴范围、实例坐标、STAT 结构与全部 `<256` 标准名称记录原样保留（“未交割的非名称资料沿用原件”）。
- 三个成品均通过 `ttx` 反编译再编译（`*-roundtrip.ttf`），重开后各机台读取与 fvar 引用完全一致。

## 6. 复现方式

```bash
.venv/bin/python task_work/scripts/run_all.py
```

产物清单：源字体 `task_work/fonts/`，成品与全部 JSON 证据 `task_work/out/`，脚本与登记 `task_work/scripts/`。

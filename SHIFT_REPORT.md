# GSB1109-PERSONAL-62708 离线班报：按进档机会加权的紧范围核查

## 结论（先给答案）

对题目给出的三班根实例（$r_1,r_2,r_3$，边际各 $1/2$，每对两两同档 $1/4$，三根同档另有签收上限 $1/5$；笔 E1 实测 12、任一入档即收；笔 E2 实测 3、恰好两根入档才收；两笔共用同一份抽样分布），整班加权总工时

$$
W=\frac{12}{P(\text{任一入档})}+\frac{3}{P(\text{恰好两根入档})}
$$

在**同一份**抽样分布、且全部留存统计同时成立的条件下，紧范围为

$$
\boxed{\,W\in[\,13+4\sqrt3,\ \tfrac{620}{19}\,]\approx[\,19.9282032303,\ 32.6315789474\,]\,}
$$

两个端点都由一份完整的 8 结局抽样分布取得（见下表），任一端点分布都可单独重算整张班报的两笔加权值。求解与复算由 `shift_report/` 包完成（纯标准库、有理数精确 LP + 一维凸优化），机器可读结果见 `shift_report/results/shift_62708_result.json`，12 条回归测试见 `shift_report/tests/test_shift_report_62708.py`。

- 下端点（最小 $W$）：内部驻点分布，参数 $a^\*=(15-8\sqrt3)/44\approx0.0259907623$，$W_{\min}=13+4\sqrt3\approx19.92820323$。
- 上端点（最大 $W$）：三根同档上限 $a=1/5$ 处的有理顶点分布，$W_{\max}=620/19\approx32.63157895$。
- 若错误地把两笔当作独立范围分别取最有利概率，会得到松区间 $[316/19,36]\approx[16.6316,36]$；该区间的两个端点要求两份互不一致的分布，题目明确要求核整班之和，故正确区间是上面的联合紧范围。

---

## 1. 模型：根子集上的同一份抽样分布

设一次抽样后真正入档（进档）的根集合为 $S\subseteq\{r_1,r_2,r_3\}$，记

$$
x_S=P(S\text{ 恰好是入档根集合}),\qquad x_S\ge 0,\qquad \sum_{S}x_S=1.
$$

8 个结局按位掩码编号（bit $i$ 对应 $r_{i+1}$）。留存表给出的约束是线性约束：

| 编号 | 留存统计 | 约束 |
|---|---|---|
| C0 | 归一化 | $\sum_S x_S=1$ |
| C1–C3 | 每个 root 自己被选的概率（上一口径的独立留档率） | $P(r_i\in S)=1/2,\ i=1,2,3$ |
| C4–C6 | 两两都入档的比例（新留表） | $P(r_i,r_j\in S)=1/4$，三对 |
| C7 | 三根一起的签收上限 | $P(r_1,r_2,r_3\in S)=x_{123}\le 1/5$ |

“独立留档约束”在此指上一口径中**每个 root 各自的留档边际率**（C1–C3），它与两两统计 C4–C6 必须同时成立；它**不是**“三根抽样相互独立”的假设——抽样联动代码已遗失，若直接假定独立就等于替记录选定了联动方式，违背“让证据决定还能取什么联合比例”。事实上独立均匀分布（8 个结局各 $1/8$，对应下文 $a=1/8$）只是可行族中的一个点，此时 $W=152/7\approx21.7143$，落在紧区间内部。

### 消元：可行分布只剩一个自由参数

令 $a=x_{\{r_1r_2r_3\}}$（三根同档质量）。

- 对任意一对 $\{i,j\}$，$P(r_i,r_j\text{ 同档})=x_{\{ij\}}+x_{123}=1/4$，故三个“恰好两根”结局的质量相等：
  $$x_{\{r_1r_2\}}=x_{\{r_1r_3\}}=x_{\{r_2r_3\}}=\tfrac14-a.$$
- 对 root $r_1$ 的边际：$P(r_1)=x_{123}+x_{12}+x_{13}+x_{\{r_1\}}=\frac12$，代入得
  $$x_{\{r_1\}}=\tfrac12-a-2(\tfrac14-a)=a,$$
  三个“恰好一根”结局质量均为 $a$。
- 归一化给出空集质量：
  $$x_\varnothing=1-a-3(\tfrac14-a)-3a=\tfrac14-a.$$

非负要求 $0\le a\le 1/4$；签收上限更紧：$a\le 1/5$。因此**全部满足 C0–C7 的分布恰为一维线段** $a\in[0,1/5]$：

| 结局 $S$ | 概率 $x_S$ |
|---|---|
| $\varnothing$ | $\tfrac14-a$ |
| $\{r_1\},\{r_2\},\{r_3\}$ | $a$（各） |
| $\{r_1r_2\},\{r_1r_3\},\{r_2r_3\}$ | $\tfrac14-a$（各） |
| $\{r_1r_2r_3\}$ | $a$ |

（对称数字把所有同类结局强制相等；这不是额外对称性假设，而是等式约束的直接推论，求解器的有理数 RREF 参数化也独立得到同一结论，自由维数 $d=1$。）

## 2. 两笔的真实入档概率（同一 $a$）

- 笔 E1（12h，任一入档就收）：事件 $A_1=\{S\ne\varnothing\}$，
  $$p_1(a)=1-x_\varnothing=\tfrac34+a,\qquad p_1\in[\tfrac34,\tfrac{19}{20}].$$
- 笔 E2（3h，恰好两根入档才收）：事件 $A_2=\{|S|=2\}$，
  $$p_2(a)=3(\tfrac14-a)=\tfrac34-3a,\qquad p_2\in[\tfrac{3}{20},\tfrac34].$$

整班目标函数（两笔共用 $a$）：

$$
W(a)=\frac{12}{\frac34+a}+\frac{3}{\frac34-3a},\qquad a\in[0,\tfrac15].
$$

## 3. 紧范围的极值

二阶导

$$W''(a)=\frac{24}{(\frac34+a)^3}+\frac{54}{(\frac34-3a)^3}>0,$$

故 $W$ 严格凸：最大值在区间端点，最小值在唯一驻点或端点。

**上端点（最大）**：

$$W(0)=16+4=20,\qquad
W(\tfrac15)=\frac{12}{19/20}+\frac{3}{3/20}=\frac{240}{19}+20=\frac{620}{19}\approx32.6316.$$

$620/19>20$，故 $W_{\max}=620/19$，在签收上限 $a=1/5$ 处取得（上限约束是紧的）。

**下端点（最小）**：令 $W'(a)=0$：

$$-\frac{12}{(\frac34+a)^2}+\frac{9}{(\frac34-3a)^2}=0
\;\Longrightarrow\;
\sqrt3\bigl(\tfrac34+a\bigr)=2\bigl(\tfrac34-3a\bigr),$$

解得

$$a^\*=\frac{15-8\sqrt3}{44}\approx0.0259907623\in[0,\tfrac15].$$

代回得

$$p_1^\*=\frac{12-2\sqrt3}{11},\qquad p_2^\*=\frac{3(2\sqrt3-1)}{11},$$

$$W_{\min}=\frac{12}{p_1^\*}+\frac{3}{p_2^\*}
=(12+2\sqrt3)+(1+2\sqrt3)=13+4\sqrt3\approx19.92820323.$$

因 $W$ 在闭区间连续，$[W_{\min},W_{\max}]$ 中每个值都可由某个 $a$ 取得，所以这是**可达到的紧范围**，不只是上下界估计。

## 4. 两个端点的同一份抽样分布（可重算整张班报）

### 4.1 下端点分布 $D_{\min}$（$a=a^\*$，最小加权总工时）

记 $a^\*=\dfrac{15-8\sqrt3}{44}\approx0.0259907623$，$b^\*=\dfrac{2\sqrt3-1}{11}\approx0.2240092377$（注意 $\frac14-a^\*=b^\*$）。

| 结局 | 概率（精确） | 概率（十进制） |
|---|---|---|
| $\varnothing$ | $b^\*=(2\sqrt3-1)/11$ | 0.2240092377 |
| $\{r_1\}$ | $a^\*=(15-8\sqrt3)/44$ | 0.0259907623 |
| $\{r_2\}$ | $a^\*$ | 0.0259907623 |
| $\{r_3\}$ | $a^\*$ | 0.0259907623 |
| $\{r_1,r_2\}$ | $b^\*=(2\sqrt3-1)/11$ | 0.2240092377 |
| $\{r_1,r_3\}$ | $b^\*$ | 0.2240092377 |
| $\{r_2,r_3\}$ | $b^\*$ | 0.2240092377 |
| $\{r_1,r_2,r_3\}$ | $a^\*$ | 0.0259907623 |

校验：$4a^\*+4b^\*=1$；三条边际均为 $a^\*+2b^\*+a^\*=\frac12$；三对同档均为 $b^\*+a^\*=\frac14$；三根同档 $a^\*\approx0.0260\le\frac15$。

用这一份分布重算：

- E1：$p_1=1-b^\*=\dfrac{12-2\sqrt3}{11}\approx0.7759907623$，贡献 $\dfrac{12}{p_1}=12+2\sqrt3\approx15.46410162$；
- E2：$p_2=3b^\*=\dfrac{3(2\sqrt3-1)}{11}\approx0.6720277132$，贡献 $\dfrac{3}{p_2}=1+2\sqrt3\approx4.46410162$；
- 合计 $W=13+4\sqrt3\approx19.92820323$。

### 4.2 上端点分布 $D_{\max}$（$a=1/5$，最大加权总工时）

| 结局 | 概率（精确） | 概率（十进制） |
|---|---|---|
| $\varnothing$ | $1/20$ | 0.05 |
| $\{r_1\}$ | $1/5$ | 0.20 |
| $\{r_2\}$ | $1/5$ | 0.20 |
| $\{r_3\}$ | $1/5$ | 0.20 |
| $\{r_1,r_2\}$ | $1/20$ | 0.05 |
| $\{r_1,r_3\}$ | $1/20$ | 0.05 |
| $\{r_2,r_3\}$ | $1/20$ | 0.05 |
| $\{r_1,r_2,r_3\}$ | $1/5$ | 0.20 |

校验：和为 $\frac1{20}+\frac35+\frac3{20}+\frac15=1$；边际各 $\frac15+2\cdot\frac1{20}+\frac15=\frac12$；每对同档 $\frac1{20}+\frac15=\frac14$；三根同档恰为签收上限 $\frac15$（紧约束）。

用这一份分布重算：

- E1：$p_1=P(\ne\varnothing)=\frac{19}{20}=0.95$，贡献 $\dfrac{12}{19/20}=\dfrac{240}{19}\approx12.63157895$；
- E2：$p_2=P(\text{恰两根})=3\cdot\frac1{20}=\frac{3}{20}=0.15$，贡献 $\dfrac{3}{3/20}=20$；
- 合计 $W=\dfrac{240}{19}+20=\dfrac{620}{19}\approx32.63157895$。

`shift_report/results/shift_62708_result.json` 中两个端点的 `distribution` 给出了同样的 8 行概率（下端点为 15 位以上十进制，精确根式见本表），并附每笔的 `inclusion_probability` 与 `contribution`；用 JSON 内分布独立重算两笔之和与端点权重完全一致（测试 `test_either_endpoint_recomputes_whole_report` 断言误差 $<10^{-12}$）。

## 5. 为什么必须是“整班同分布”，而不是两个项目的独立范围

两笔的入档概率通过同一个参数 $a$ 耦合，且方向相反：$a$ 增大时 $p_1$ 增大（E1 权重下降），但 $p_2$ 减小（E2 权重急剧上升）。

- 若对 E1 单独取最有利比例：$p_1^{\max}=19/20$（要求 $a=1/5$），此时 E2 恰在最差的 $p_2=3/20$；
- 若对 E2 单独取最有利比例：$p_2^{\max}=3/4$（要求 $a=0$），此时 E1 只有 $p_1=3/4$。

按记录各挑一个最有利比例会得到 $[12/(19/20)+3/(3/4),\ 12/(3/4)+3/(3/20)]=[316/19,36]\approx[16.6316,36]$，但这个区间的下端点需要 $a=1/5$ 与 $a=0$ 同时成立，不可能由同一份班报抽样分布实现。联合优化把范围收紧到 $[19.9282,32.6316]$，这正是题目要求核验的“整班之和”。

## 6. 不相容与下限冲突：精确定位是哪几条留存统计

引擎把每条留存统计编译为 $2^n$ 个结局变量上的线性行，用**有理数两阶段单纯形**（`shift_report/lp.py`，`Fraction` 精确运算 + Bland 防循环）判定可行性与线性极值，并按以下规则出具冲突：

1. **公开数不相容**：全套统计（加归一化、$x_S\ge0$）LP 不可行时，对带标签的统计做逐条删除（greedy deletion），得到一个最小不可行子集（IIS），报告逐条列出冲突统计的原文与数值。
   - 已验证例：两根根若公布边际 $P(r_1)=P(r_2)=0.9$ 而两两同档 $P(r_1r_2)=0.1$，违反 Fréchet 下界 $P(r_1r_2)\ge0.9+0.9-1=0.8$；IIS 恰好点名这三条统计（测试 `test_incompatible_statistics_name_the_conflicting_rows`）。
2. **入档机会达不到记录下限**：工单可对每笔记录 `min_probability`；引擎用精确 LP 求该笔事件概率在全部统计下的最大值。若最大值低于下限，就把“下限行”加入约束集再求 IIS，点名是哪几条留存统计把机会压到下限以下。
   - 已验证例：在本班实例上若另要求“三根全入档的笔 E3 入档机会 $\ge3/10$”，而签收上限是 $1/5$，则最大可达 $P(123)=1/5<3/10$；冲突子集为 `签收上限 P(r1∩r2∩r3) <= 1/5` 与 `工单下限 E3: P(全部入档) >= 3/10`（测试 `test_unreachable_entry_floor_points_at_cap_statistic`）。
3. **边界退化**：若去掉三根上限（$a\in[0,1/4]$），则在 $a=1/4$ 处“恰好两根”概率降为 0，而 E2 是已收工时笔，其加权项发散；引擎把上端点标为 `unbounded`（$W\to\infty$）并返回该边界分布与说明，而不是静默给出有限范围。

此外，每笔事件概率的**精确单事件可达区间**也由 LP 直接给出（不依赖一维化简），本班为 E1 $[3/4,19/20]$、E2 $[3/20,3/4]$，与解析消元一致。

## 7. 接到 Elastic APM 的 traceparent / tracestate / links

数量模型的根池身份由离线 APM 记录的 trace 上下文辨认，接线代码在 `shift_report/trace_link.py`，字段语义与仓库内 agent 实现保持一致：

- `elasticapm/utils/disttracing.py` 的 `TraceParent.from_string` 解析 `version-trace_id(32hex)-span_id(16hex)-flags(2hex)`，flags 最低位是 sampled/recorded；`_parse_tracestate` 解析 `es=k:v;...`（agent 把根采样率放在 `s` 键）。
- `elasticapm/traces.py` 中 `Tracer.begin_transaction` 对续接的 traceparent 直接取 `is_sampled = bool(trace_parent.trace_options.recorded)`、采样率取 `tracestate_dict["s"]`；根事务则按 `transaction_sample_rate > random.random()` 做头抽样并把决定写进 traceparent 标志位。
- 同一 `trace_id` 的父子/子任务行 = **真继承同次根抽样**，算那次根发生；`links` 在 agent 中序列化为 `{"trace_id":..., "span_id":...}`（`BaseSpan.add_link`），只保留因果行关系；当 `trace_continuation_strategy="restart"` 时旧 traceparent 被追加进 `links` 并另起新 `trace_id`（`elasticapm/traces.py:963` 附近），这种行是**纯 link**，不得并入旧根的抽样 occurrence。

`shift_report/data/records_62708.jsonl` 是配套的离线记录夹具（9 行），`shift_report/data/shift_62708.json` 用 `root_trace_map` 把池标签 `r1/r2/r3` 绑到三个根 trace id。运行 `python -m shift_report trace shift_report/data/records_62708.jsonl` 的辨认结果：

- `r1`（trace `4bf92f35…4736`，`es=s:0.5`，flags `01`）：`R1-root`、`R1-subtask-a`、`R1-subtask-b` 同 trace_id 继承，合为 r1 一次根抽样；
- `r2`（`a1b2c3d4…8f90`）：根 + 1 个继承子任务；
- `r3`（`f0e1d2c3…1e0f`，flags `00`）：根与子任务同 trace_id 继承“未抽中”决定；
- `LINK-restart-1` 是 restart 后的新 trace（`9c8d7e6f…`），其 `links` 指向 r1 根 traceparent——只保留行关系，root 仍是新根；
- `LINK-cross-trace-2` 用 traceparent 字符串形式的 link 指向 r2 根，同样不合并根。

解析结果随报告 JSON 的 `pools[0].trace_resolution` 输出 `row_root`、`inheritance_groups`、`link_relations`、`link_only_rows`。注意：trace 记录解决的是“行→哪个根/是否同一次抽样”的身份问题；各根的边际与两两联合比例仍以班报留存统计表（spec 的 `constraints`）为准，两者通过 `root_trace_map`  join。

## 8. 复现与扩展

```sh
# 运行内置 GSB-62708 班报（默认命令，纯标准库）
.venv/bin/python -m shift_report

# 指定 spec 并写出机器可读结果
.venv/bin/python -m shift_report report shift_report/data/shift_62708.json \
  -o shift_report/results/shift_62708_result.json

# 只做 trace 根辨认
.venv/bin/python -m shift_report trace shift_report/data/records_62708.jsonl

# 回归测试（本快照 .venv 未装 pytest-random-order，需清空 addopts 里的 --random-order）
.venv/bin/python -m pytest shift_report/tests/test_shift_report_62708.py -o addopts="" -q
# 12 passed
```

自定义班报只需写一个 JSON spec：`pools[].roots` 列根标签；`constraints[]` 用 `{"kind":"marginal","root":...,"value":"1/2"}`、`{"kind":"joint","roots":[...],"op":"eq","value":"1/4"}` 或通用 `{"event":{"type":"all|any|exactly","roots":[...],"k":...},"op":"eq|le|ge","value":...}`；`entries[]` 给 `id`、`hours`（支持 `"1/3"` 分数字符串）、`condition`，可选 `min_probability`。多个池时各池独立求紧区间后汇总整班总和，每个端点仍返回该池一份完整分布。

代码入口：

- `shift_report/model.py`：spec/条件/约束编译为结局向量，分数解析；
- `shift_report/lp.py`：精确有理数两阶段单纯形（可行性、线性极值）；
- `shift_report/bounds.py`：RREF 参数化、一维凸优化求联合 $W$ 端点、IIS 冲突诊断、文本/JSON 报告；
- `shift_report/trace_link.py`：traceparent/tracestate/links 解析与根身份解析；
- `shift_report/cli.py`、`shift_report/__main__.py`：命令行；
- `shift_report/data/shift_62708.json`、`shift_report/data/records_62708.jsonl`：本题实例与 trace 夹具；
- `shift_report/results/shift_62708_result.json`：端点分布与数值结果；
- `shift_report/tests/test_shift_report_62708.py`：12 条回归测试。

## 9. 口径边界与诚实声明

- 留存的“比例”按记录值作为**精确约束**（等式或上限/下限）处理；若它们本身是抽样估计而非确定值，需要另加置信区间层，当前证据未提供误差模型。
- 引擎对自由维数 $d=1$（本题 $n=3$ 的情形）给出解析级精确端点；$d\ge2$ 时最大值用精确顶点枚举、最小值用带约束的 Nelder-Mead 数值搜索并在 `method` 字段标注 `numerical_multidim`；可行性与所有单事件概率极值始终是精确 LP。
- 本次未改动 `elasticapm/` 下任何 agent 源码；新增能力全部位于独立的 `shift_report/` 包及其测试、数据与本报告。

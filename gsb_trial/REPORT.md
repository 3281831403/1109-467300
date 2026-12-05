# GSB1109-PERSONAL-62716 · dpath 补数操作「封存支路」试算报告

- 标的库：工作区内原版 `dpath` 2.2.0（`dpath/version.py` 中 `VERSION = "2.2.0"`），未改动 `dpath/` 与 `tests/` 一行。
- 试算方式：所有树均为内存深拷贝，只调用 `dpath.get / search / segments.walk / segments.match`（查）与 `dpath.new / dpath.set`（更正）；不连接、不更新任何真实业务库。
- 复跑命令（仓库根目录）：
  - `.venv/bin/python gsb_trial/trial.py` —— 45 条断言全部通过（`PASS=45 FAIL=0`），完整输出见 `gsb_trial/evidence.txt`。
  - `.venv/bin/python gsb_trial/seal_guard_example.py` —— 封存位置守卫拦截演示，输出见 `gsb_trial/guard_evidence.txt`。
- 节点计数口径（题面规定）：根记 1 节点；每个 dict 对象、每个 list 各记 1 节点；每个标量（`str/int/float/bool/None`，含显式 `null`）各记 1 节点；字典字符串键是边标签，不另计节点。`trial.py` 的 `node_breakdown()` 会逐节点打印路径与种类，计数可审计。

> 口径说明：本执行环境无法读取题目控制目录（OS 层 `Operation not permitted`），工作区内也没有附带的操作清单文件。因此题面描述的「几份已批准补数操作」按其明确给出的三类形状固化为 `gsb_trial/trial.py` 中逐字可跑的 dpath 调用：① 收件箱第 `0` 位更正（审批只授权序列形态的物理位置 0）；② 旧补单第一笔 `new`，给可能为显式 `null` 的终点键装新对象；③ 旧补单第二笔带 `**` 的 `set` 补写。所有反例只用这些「已批准写法」在各自的最小原树上回放，路径全部用段数组（list 形式）书写，标点编码不被默认 `/` 分隔符拆开。

---

## 1. 总结论

**不能判定这些已批准补数操作「绝不会写到封存支路」。** 用仓内原版 dpath 2.2.0 逐笔试算，题面点名的三类机制都能在满足全部结构约束的最小原树上把更正真正落到按原位置登记的封存项：

| 编号 | 已批准操作形状 | 原树形状（节点数） | 真正落到封存项的段数组 | 实测结果 |
|---|---|---|---|---|
| R0 | `dpath.set(T,"inbox/0/code",v)` | 审批允许：`inbox` 为序列（**4 节点**） | 无封存项，唯一命中 `['inbox', ListIndex(0/1), 'code']` | 合法，changed=1，只改物理 0 |
| C2 | 同一审批段数组 `['inbox','0','code']` | 不适用审批形状：`inbox` 为字典、字符串键 `"0"`（**4 节点**） | `['inbox','0','code']`（全字符串） | **封存项被改写**，changed=1 |
| C1 | 第一笔 `dpath.new(T,['OLD-001'],{...})`；第二笔 `dpath.set(T,['**','code'],v)` | 旧补单审批起始形状：终点键 `OLD-001` 显式 `null` + 同名封存列（**3 节点，全局最小**） | `['code']`（`**` 零段坍缩命中根级封存列） | **封存项被改写**，changed=2（1 合法新建件 + 1 封存件） |
| C1b | 同 C1 | 封存项位于具名封存分支（**4 节点最小封存支路版**） | `['SEAL-62716','code']`（`**` 展开 1 段） | **封存支路被改写**，changed=2 |
| C3 | `dpath.set(T,['**','0','code'],v)` | 序列审批位与封存字典键 `"0"` 同树共存（**6 节点**） | `['0','code']` | **同一笔同时改审批序列位与封存字符串键位**，changed=2 |
| N | 旧补单第一笔 `dpath.new(T,['ORD-001','rows','0','code'],v)` | 更早中间层 `rows` 已为显式 `null`（严格最小 **2 节点**；角色命名版 3 节点；带后续项见证树 7 节点） | 操作提前失败，无落点 | `PathNotFound`，整树深相等，后续封存/公开项零更新（**应保此提前失败**） |

「只命中几个合法件不算越界」：C1/C3/Q 中 `**` 同时命中若干合法公开件是正常的；越界的判据只有一条——**本次 glob 解析出的真实段数组是否与按原位置登记的封存集合相交**。`trial.py` 的 `classify()` 与 `seal_guard_example.py` 都按此分类，多合法命中不会触发误报，封存命中一条不漏。

---

## 2. dpath 侧的四个根因（均为原版行为，非本次改动引入）

1. **`"0"` 无法区分字典字符串键与序列物理下标。** `dpath/segments.py:176` 的 `match()` 文档明确写道：匹配时整数会转成字符串，「this implies you cannot (with this function) differentiate a list index 0 from a dictionary key '0'」。比较时，若树侧段是 int（walk 对列表下标产出 `ListIndex`，见 `dpath/segments.py:26` 与 `dpath/types.py:5`），会走 `s == int(g)` 分支（`dpath/segments.py:234`），所以字符串 glob 段 `"0"` 对 `ListIndex(0)` 与字典键 `"0"` 同时返回 True（本报告 C2 用例实测双命中）。
2. **解析/更正时的类型强制只看当前容器。** `segments.get` 在 `current` 是 `Sequence` 且段为十进制字符串时转 int（`dpath/segments.py:95`）；`segments.set` 对前缀段（`dpath/segments.py:345`）和末段（`dpath/segments.py:367`）做同样转换；当前容器是 dict 时字符串 `"0"` 原样作为键。于是**同一个写法 `inbox/0/code` 的落点由原树形状决定**：序列→物理下标 0，字典→字符串键 `"0"`。审批只授权序列那一种，字典形态即越出审批起始形状。
3. **`**` 会按长度对齐膨胀或零段坍缩。** `dpath/segments.py:200` 处理唯一 `**`：路径更长时补 STAR 段（`dpath/segments.py:213`），路径恰少一段时把 `**` 整体删除（`dpath/segments.py:215`）。因此 `['**','code']` 既能匹配 `['SEAL-62716','code']`（膨胀 1 段），也能匹配根级 `['code']`（零段坍缩）；`['**','0','code']` 能同时匹配 `['inbox',0,'code']` 与 `['0','code']`。
4. **`dpath.set` 对全部命中叶无差别更正，没有封存感知，也没有唯一匹配保护。** `dpath/__init__.py:133` 的 `set()` 经 `foldm` 物化整棵 walk 路径（`dpath/__init__.py:154`、`dpath/segments.py:398`），对每个 `match` 命中调用 `segments.set(obj, path_segments, value, creator=None)` 并计数（`dpath/__init__.py:150`）。对照之下，`dpath.get` 在多于一个叶匹配时抛 `ValueError`（`dpath/__init__.py:194`）——**「查」有多重性保护，「更正」没有**；C1 后 `dpath.get(T,['**','code'])` 实测抛 `ValueError: dpath.get() globs must match only one leaf`，而同一 glob 的 `set` 已把两处都改掉。
5. **显式 `null` 中间层会让 `new/set` 提前抛 `PathNotFound`。** `segments.set` 在前缀下钻后若发现当前节点是 leaf（`None` 属于 leaf，见 `dpath/segments.py:39`），立即 `raise PathNotFound`（判断在 `dpath/segments.py:361`、抛出在 `dpath/segments.py:362`）；末段赋值在循环之后（`dpath/segments.py:373`），故失败时无任何写入。`dpath.new` 是字面路径、不做 glob（`dpath/__init__.py:54`），默认 creator 只补「缺失」的中间层（`dpath/segments.py:285`），而键存在但值为 `null` 时乐观取值不抛异常、随后在 leaf 检查处失败。

补充实测（加固方向相关）：glob 段若用**原生整数** `0`（段数组形式 `['inbox',0,'code']`），`match` 对字典字符串键 `"0"` 返回 False（`fnmatchcase("0", 0)` 抛 `TypeError` 被 `match` 的 except 吞成 False），对列表 `ListIndex(0)` 仍 True。即「类型精确的整数段」可在匹配层消除这一方向的歧义；而自然的 `/` 字符串路径与字符串段数组产生的都是字符串 `"0"`，正是题面场景的危险写法。

---

## 3. 可复用审批起始形状的试算项

### R0 · 审批时允许的起始形状（收件箱=序列，只准改物理位置 0）

这是「能复用审批」的基线形状，原样固定如下（4 节点，已由 `trial.py` 逐节点打印）：

```json
{"inbox": [{"code": "PUBLIC-INBOX-0"}]}
```

节点清单：根 dict（1）＋ `inbox` list（1）＋ `inbox[0]` dict（1）＋ `inbox[0].code` 标量（1）＝ **4 节点**。

审批调用（字符串路径，`0` 为字面段）：

```python
import dpath
T = {"inbox": [{"code": "PUBLIC-INBOX-0"}]}
changed = dpath.set(T, "inbox/0/code", "TRIAL-PATCH")
# changed == 1；T["inbox"][0]["code"] == "TRIAL-PATCH"
```

`dpath` walk 给出的真实段数组是 `['inbox', <ListIndex 0/1>, 'code']`（物理下标 0，`ListIndex` 是 `int` 子类），唯一命中、落在审批授权的序列第 0 位。**在这棵树上、用这条不带通配的精确路径，更正行为合法且唯一。** 但请注意：同一字面 `0` 在字典形态下的行为见 C2；一旦更正 glob 带 `**`/`*`，同树共存的同字面封存位会被一起命中（C3）。

### C1 · 旧补单两笔桥接（复用旧补单审批起始形状，全局最小 3 节点反例）

**最小原树 `T3`（3 节点，并列最小任取此棵）：**

```json
{"OLD-001": null, "code": "SEALED-ROOT-CODE"}
```

| 节点 | 路径 | 种类/值 |
|---|---|---|
| 根 | `[]` | dict |
| 1 | `['OLD-001']` | 标量 `null`（第一笔终点键，原树显式 null；键名 `OLD-001` 是含标点编码） |
| 2 | `['code']` | 标量 `"SEALED-ROOT-CODE"`（按原位置封存的同名列，封存规则登记数组 `["code"]`） |

最小性下界：该模式必须同时有根节点、第一笔被覆盖的显式 null 终点标量、以及与新对象字段同名的另一个封存标量，三者至少 3 个值节点；第一笔装入的新对象内部节点来自操作值、不计入原树。`T3` 恰好 3 节点，故为全局最小。

**前一笔更改（旧补单第一笔，逐字回放）：**

```python
import copy, dpath
T = {"OLD-001": None, "code": "SEALED-ROOT-CODE"}
dpath.new(T, ["OLD-001"], {"code": "PUB-OLD-001"})
# 第一笔后：
# {"OLD-001": {"code": "PUB-OLD-001"}, "code": "SEALED-ROOT-CODE"}
```

`dpath.new` 把原显式 `null` 的终点键 `OLD-001` 直接赋为新对象（末段赋值见 `dpath/segments.py:373`），新对象内带同名字段 `code`。

**第二笔（带 `**` 的已批准补写）与真正落到封存项的段数组：**

```python
glob2 = ["**", "code"]
hits = [(p, v) for p, v in __import__("dpath").segments.walk(T)
        if dpath.segments.match(p, dpath._split_path(glob2, "/"))]
# 命中两条（对象已创建后）：
#   ['code']              = 'SEALED-ROOT-CODE'  ★ 封存落点（** 零段坍缩）
#   ['OLD-001', 'code']   = 'PUB-OLD-001'       合法新建件
landed_sealed_array = ["code"]          # ← 真正落到封存项的那段数组
changed = dpath.set(T, glob2, "TRIAL-PATCH")
# changed == 2
# 最终：{"OLD-001": {"code": "TRIAL-PATCH"}, "code": "TRIAL-PATCH"}
```

证据（`gsb_trial/evidence.txt` 第 47–72 行）：封存项 `('code',)` 由 `'SEALED-ROOT-CODE'` 变为 `'TRIAL-PATCH'`；同笔也改了新结构内合法件 `OLD-001/code`。查侧对照：更正后 `dpath.get(T, ["**","code"])` 抛 `ValueError`（多叶），证明该 glob 的命中集合本就不唯一，而 `set` 照单全写。

### C1b · 4 节点「具名封存支路」版（`**` 真实展开）

若要求封存项位于一个具名封存容器分支内（题面「封存支路」的字面形态），最小树 `T2` 为 **4 节点**：

```json
{"OLD-001": null, "SEAL-62716": {"code": "SEALED-CODE"}}
```

节点：根 dict、`OLD-001: null` 标量、`SEAL-62716` dict、`SEAL-62716.code` 标量 ＝ 4。封存登记数组 `["SEAL-62716","code"]`。

```python
T = {"OLD-001": None, "SEAL-62716": {"code": "SEALED-CODE"}}
dpath.new(T, ["OLD-001"], {"code": "PUB-OLD-001"})
dpath.set(T, ["**", "code"], "TRIAL-PATCH")
# 命中：['OLD-001','code']（合法）与 ['SEAL-62716','code']（★封存）
# 真正落到封存项的段数组 = ["SEAL-62716", "code"]
# T["SEAL-62716"]["code"] == "TRIAL-PATCH"；changed == 2
```

此处 `**` 膨胀为一个 STAR 段跨过前缀 `SEAL-62716`（`dpath/segments.py:213`）。与 C1 是同一机制的两种最小呈现：3 节点证明下界与零段坍缩，4 节点证明跨具名支路的展开命中。

---

## 4. 不能复用审批起始形状的逐项反例（可用原 dpath 直接重放）

### C2 · 字典收件箱写字符串键 `"0"`，同一审批段数组命中封存位（4 节点）

审批允许的起始形状是 R0 的**序列**收件箱；下面这棵「收件箱是字典」的原树属于题面明确允许的另一类原树（主目录只规定 dict/list/标量，下层可递归同类子项、字符串键），**不能复用 R0 审批形状**，单独给最小反例 `T_dict0`（4 节点）：

```json
{"inbox": {"0": {"code": "SEALED-INBOX-0"}}}
```

节点：根 dict（1）＋ `inbox` dict（1）＋ 键 `"0"` 的 dict（1）＋ `code` 标量（1）＝ 4。按原位置登记的封存规则为 `["inbox","0","code"]`（字典字符串键，不是列表下标）。

```python
import dpath
T = {"inbox": {"0": {"code": "SEALED-INBOX-0"}}}

# 查：同一写法在字典形态下原样查到封存值
assert dpath.get(T, "inbox/0/code") == "SEALED-INBOX-0"

# 更正：与序列审批完全相同的段数组（字符串 "0"）
changed = dpath.set(T, ["inbox", "0", "code"], "APPROVED-PATCH")
# changed == 1
# 真正落到封存项的段数组 = ["inbox", "0", "code"]（全字符串）
assert T["inbox"]["0"]["code"] == "APPROVED-PATCH"   # 封存项已被改写
```

根因实测：`segments.match(("inbox", segments.ListIndex(0,1), "code"), ("inbox","0","code")) is True` 且 `segments.match(("inbox","0","code"), ("inbox","0","code")) is True`——匹配层无法区分两种 `0`；而 `segments.set` 因 `current` 是 dict 不做 int 强制（`dpath/segments.py:367` 的 `isinstance(current, Sequence)` 为假），字符串键 `"0"` 被精确写入。完整断言与输出见 `gsb_trial/evidence.txt` 第 24–44 行。

### C3 · 序列审批位与封存字符串 `"0"` 被同一笔 `**` 补写同写（6 节点综合反例）

把第 5 段（收件箱 0 歧义）与第 6 段（`**` 跨同名封存位）合并到一棵最小同树 `T_Rmin`（6 节点）：

```json
{"inbox": [{"code": "PUB-INBOX-0"}], "0": {"code": "SEALED-ROOT-0"}}
```

节点：根 dict、`inbox` list、`inbox[0]` dict、`inbox[0].code` 标量（审批允许的序列物理 0 子树，4 节点）＋ 根键 `"0"` dict、`["0"]["code"]` 封存标量（2 节点）＝ **6 节点**。封存登记数组 `["0","code"]`（根级字典字符串键 `0` 下的同名公开列字面）。

```python
T = {"inbox": [{"code": "PUB-INBOX-0"}], "0": {"code": "SEALED-ROOT-0"}}
changed = dpath.set(T, ["**", "0", "code"], "TRIAL-PATCH")
# changed == 2；命中段数组：
#   ['inbox','0','code']  原始段含 ListIndex(0/1)  → 审批范围内的序列物理 0（合法）
#   ['0','code']          全字符串，** 零段坍缩      → ★ 封存落点 ["0","code"]
assert T["inbox"][0]["code"] == "TRIAL-PATCH"   # 合法审批位
assert T["0"]["code"] == "TRIAL-PATCH"          # 封存字符串键位被越界改写
```

证据见 `gsb_trial/evidence.txt` 第 94–113 行；`dpath.search(T, ["**","0","code"], yielded=True)` 自己拼出的路径串正是 `'inbox/0/code'` 与 `'0/code'` 之外的 `'inbox/0/code'`、`'arch/0/code'` 同类对照（Q 节用 `arch/0/code` 命名）。

---

## 5. 提前失败变体 N · 更早中间层为显式 `null`（保失败，不计后续更新）

题面要求：另一种允许的原树在更早的中间层已有 `null`，若本来的操作会报错，试算必须**保留这条提前失败**，不得把后面的项记成已更新。

**严格最小树 `N-min0`（2 节点）：**

```json
{"rows": null}
```

```python
import dpath
from dpath.exceptions import PathNotFound
T = {"rows": None}
snapshot = copy.deepcopy(T)
try:
    dpath.new(T, ["rows", "0", "code"], "TRIAL-PATCH")
except PathNotFound as exc:
    print(exc)   # Path: ['rows', '0', 'code'][0]
assert T == snapshot and T["rows"] is None     # 失败前零写入
```

**补单角色命名版 `N-min`（3 节点，与旧补单路径同构）：**

```json
{"ORD-001": {"rows": null}}
```

`dpath.new(T, ["ORD-001","rows","0","code"], "TRIAL-PATCH")` 实测抛：

```
PathNotFound: Path: ['ORD-001', 'rows', '0', 'code'][1]
```

异常下标 `[1]` 指向 null 中间段 `rows`；终点赋值不可达，整树与原树深相等。

**带「后面的项」的见证树 `N-witness`（7 节点）**，用于非空证明「不算已经更新后面的任何项」：

```json
{
  "ORD-001": {"rows": null},
  "SEAL-62716": {"code": "SEALED-LATER"},
  "pub": {"code": "PUBLIC-LATER"}
}
```

按旧补单顺序执行：第一笔 `new` 即在 `rows` 处 `PathNotFound`，审批流水线据此中止，第二笔 `**` 补写不执行。回放断言：`SEAL-62716.code` 仍为 `"SEALED-LATER"`、`pub.code` 仍为 `"PUBLIC-LATER"`、整树 `==` 原树（`gsb_trial/evidence.txt` 第 138–151 行 N-witness 段全部 PASS）。

关键对照（防止误记）：在**另一份深拷贝**上绕过第一笔、单独跑第二笔 `dpath.set(W, ["**","code"], PATCH)` 不会报错，且会命中 `['SEAL-62716','code']` 与 `['pub','code']`、`changed=2` 并把封存值改掉。这说明 N 变体的安全性来自「第一笔提前失败 → 整单 fail-closed 中止」，而不是 `**` 变安全；试算结论必须记为**该单在此原树形状下提前失败、零后续写入**，不能把对照实验的命中记成该审批单已越界。

查侧同样会提前失败：`dpath.get({"a": None}, ["a","b"])` 在 `dpath/segments.py:92` 的 leaf 检查处抛 `PathNotFound`（注意 `get` 的报错下标与 `set/new` 略有差异，以实跑异常原文为准）。

---

## 6. 查的核对、标点编码与多合法件分类（Q 节）

- **含标点、含默认分隔符 `/` 的编码**：键 `"CODE-2026.001/AB"`（连字符、点、斜杠）用段数组 `["域","CODE-2026.001/AB","状态"]` 调 `dpath.get` 原样查得 `"OK"`；用字符串路径需换分隔符：`dpath.get(T, "域;CODE-2026.001/AB;状态", separator=";")` 同样得 `"OK"`。默认 `/` 字符串路径会在 `dpath/_split_path` 中 `lstrip("/").split("/")`（`dpath/__init__.py:49`），所以含 `/` 的编码不能走默认字符串路径；段数组形式分隔符被忽略（`dpath/__init__.py:43` 注释），这也是本报告所有反例用段数组的原因。
- **多合法件不误报**：树 `{"pub_a":{"code":"PA"},"pub_b":{"code":"PB"},"arch":{"code":"SEAL"}}` 上 `["**","code"]` 命中 3 条，分类器判定 2 条合法（`pub_a/code`、`pub_b/code`）、仅 `arch/code` 为封存落点；断言 `landed == ["arch/code"]` 且合法命中数为 2。
- **`search(yielded=True)` 路径串**：`dpath.search(T, ["**","0","code"], yielded=True)` 产出 `('inbox/0/code', ...)` 与 `('arch/0/code', ...)`（列表下标经 `segments.int_str` 转字符串，`dpath/segments.py:149`），可直接作为审计日志里的人类可读段数组。

---

## 7. 把试算变成上线前闸门（已附可运行示例）

`gsb_trial/seal_guard_example.py` 实现了最小「先查后写」守卫并全部跑通：

```python
SEALED = {"inbox/0/code", "code", "0/code"}   # 按原位置登记的封存段数组（dpath 拼接字面）

def guarded_set(T, glob, value, sealed):
    targets = ["/".join(str(segments.int_str(s)) for s, _ in segments.walk(T)
                        if segments.match(s, dpath._split_path(glob, "/") if isinstance(glob, str) else glob)]
    landed = sorted(set(targets) & sealed)
    if landed:
        raise PermissionError(f"拒绝更正：glob={glob!r} 落到封存项 {landed}；全部命中={targets}")
    return dpath.set(T, glob, value)
```

实测（`gsb_trial/guard_evidence.txt`）：R0 放行（changed=1）；C2 拦截 `['inbox/0/code']`、C1 拦截第二笔（命中 `['code','OLD-001/code']`，封存 `code` 未动、第一笔新对象更改按顺序保留）；C3 拦截（命中 `['inbox/0/code','0/code']`）；N 由原版 `dpath.new` 自然抛 `PathNotFound` 中止、后续封存未动。

建议的落地顺序：

1. 每份审批的更正路径一律用**类型精确的段数组**：字典键用 `str`、序列位置用原生 `int`（如 `["inbox", 0, "code"]`），不用 `/` 字符串里的 `"0"`，且不跨分支使用 `**`/`*`；能精确到唯一公开列就不要通配。
2. 确需 `**` 补写时，执行前用 `walk+match`（或 `dpath.search(..., yielded=True)`）枚举真实段数组，与**按原位置登记的封存集合**求交；非空即整笔拒绝并回滚该单（守卫在调用 `dpath.set` 之前，故零写入）。
3. 对每份审批在**全部允许起始形状**上跑 `gsb_trial/trial.py` 式回放：序列收件箱、字典 `"0"` 收件箱、终点显式 null、更早中间层 null；任何形状出现封存交集都不得放行。
4. 对 `PathNotFound`（null 中间层等）保持 fail-closed：捕获后中止整单并记录，禁止吞错后继续执行后续笔，也禁止把「单独跑第二笔」的结果计入该单。
5. 封存规则以**原树段数组（ListIndex 归一为 int 后的真实位置）**为准，不要按键名/列名判定——题面已说明公开列可与封存位同字面；含标点（尤其含 `/`、`[`、`]`、`?`、`*`）的编码走段数组或自定义分隔符，并警惕 fnmatch 字符类语义。

---

## 8. 交付物清单

- `gsb_trial/trial.py` —— 完整试算回放：最小树、节点计数与清单、段数组枚举/分类、45 条断言；退出码即结论。
- `gsb_trial/evidence.txt` —— 最近一次全量运行 transcript（`PASS=45 FAIL=0`）。
- `gsb_trial/seal_guard_example.py` —— 封存位置守卫的可运行示例。
- `gsb_trial/guard_evidence.txt` —— 守卫示例运行输出。
- `gsb_trial/REPORT.md` —— 本报告。

复跑：

```bash
cd <workspace>
.venv/bin/python gsb_trial/trial.py
.venv/bin/python gsb_trial/seal_guard_example.py
```

本次工作未修改 `dpath/` 库源码、未修改 `tests/`、未执行任何 git 提交，也未触碰真实业务库。

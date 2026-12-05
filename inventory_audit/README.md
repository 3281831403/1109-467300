# 两库实物库存审计（two-station physical inventory audit）

同一份旧书目 `fixtures/old_bibliography.edn` 由两个采购站（甲库 `jia`、乙库
`yi`）分别读取。普通 `edn_format` 读口把 EDN 读成 Python 值，而 Python 中
`True == 1` 且 `hash(True) == hash(1)`，所以 `frozenset` 和 `dict` 会把
`true` 与整数 `1` 折叠成一个槽位。本包在普通读口之外保留一层**实物层**，
专门回答“源文件里到底写了几次、分别在哪个括号里、各站规则下应算什么成员”。

## 场景与规则

- 标签规则全部是无副作用的纯声明（`inventory_audit/values.py`
  `EquivalenceRule`）：只记录标签、站点、替换值、作用域（祖先 map 键路径）
  和接件批次，不改写库的全局标签表；普通读口临时安装的处理器在退出时还原。
- 接件 1：`#stock/flag` 在甲库与字面整数 `1` 真等价，在乙库与码表值
  `:code/flag-007` 一致。
- 接件 2：新增 `#stock/mark` 声明，作用域仅限
  `[:biblio/stacks :stacks/intake-two]` 这一层；其他层的同名标签不被该规则
  命中，仍按原标签保留。
- 准出单只批准只含一个标签的父结构
  `[:biblio/stacks :stacks/export-approved :hold/single-tag-set]` 移卷。

## 模块

- `inventory_audit/physical.py`：基于库的 PLY lexer 做物理解析，每个标量是一个
  带出现编号、偏移、行列、括号跨度、结构路径和 map 键路径的 `PhysicalValue`，
  解析过程不构造 `frozenset`/`dict`，因此不会发生任何成员折叠；`#_` 弃读项
  仍登记但标记 `discarded`。
- `inventory_audit/stations.py`：按站点规则把实物读数物化为严格集合/映射记录。
  严格身份带类型前缀（`bool` 与 `int` 各自独立），另附
  `python-projection` 展示普通读口会留下的普通 Python 值。
- `inventory_audit/transfer.py`：准出单与甲→乙移卷。真重复组（多重性 > 1）
  无依据跟随，留在甲库；未准出层不移动；卷侧账只登记正式可见的 Python 等值
  碰撞身份（`true`/`1`、bool 键/int 键），不夹带 9、10 这类无碰撞原值。
- `inventory_audit/review.py`：双向复查。正向核对每个物理出现都有且仅有一个
  物化叶子、每个上报身份都能对上其出现编号；反向按括号偏移从原文重新切出
  EDN 再物理解析，确认物理计数一致。`locate_bracket` 可凭出现编号回到当时
  那个括号原文。

普通 EDN 报告中的身份说明使用 `identity/*`、`reading/*`、`bracket/*` 等
关键字内联，完整读数只在递归树里出现一次，其余字段只用出现编号引用，避免
共享对象在 `dumps` 时被重复展开。

## 运行

```sh
.venv/bin/python run_audit.py        # 生成 fixtures/output/*.edn
.venv/bin/python verify_scenario.py  # 26 条场景断言，全部 PASS
.venv/bin/python -m unittest tests   # 原库 39 条测试不受影响
```

普通读口（乙库继续接收普通 Python 值）有一个库层面的固有限制：标签处理器
只收到被标注的元素、收不到括号路径，因此全局规则可由临时处理器应用，而
分层规则在普通读口里只能保留原标签；分层规则在严格物化视图中按键路径完整
生效。该限制写在 `fixtures/output/yi-plain-python-view.edn` 的 `:plain/note`。

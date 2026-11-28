# 同进程重载收料插件：处理类取用与入仓重查核对

两个可重放脚本，只依赖仓库自身的 attrs（Python 3.12 venv 与系统 3.14 均已验证）：

```
.venv/bin/python reload_repro/scenario.py      # 端到端：两次装载、排队/入仓、两条历史、断言
.venv/bin/python reload_repro/observations.py  # 值班员观测探针与判定规则
```

脚本运行时会在本目录生成 `wms_*_base.py` / `sz_plugin.py` 等模块，可删除后重跑。

## 1. 根因：slots 路径下一个插件名对应两个类对象

`attrs.define(slots=False)` 直接装饰原类；默认 `attrs.define`（slots=True）走
`_create_slots_class()`，attrs 会：

1. 先执行类体，Python 造出**原始类（dummy）**——此时 `__init_subclass__` 已经触发；
2. attrs 再以原始类为基类 `type(...)` 造出**带 `__slots__` 的克隆类（clone）**——
   克隆类创建时 `__init_subclass__` **再触发一次**；
3. 模块名最终只绑定 clone，并给原始类打上 `__attrs_base_of_slotted__` 弱引用标记。

源码位置：`src/attr/_make.py:800`（`build_class` 分支）、`src/attr/_make.py:859`
（`_create_slots_class`）、`src/attr/_make.py:809`（dummy 标记）、
`src/attr/_make.py:973`（仅重写 clone 自身方法的 `__class__` cell）、
`src/attr/_make.py:813`（`__attrs_init_subclass__` 只在成品类上、且仅本层未声明时调用）。

关键后果：

- dummy 只继承基类的 `__attrs_attrs__`，所以它的列只有 `cases`，没有 `zone`；
  但 `attrs.has(dummy)` 为 **True**（`src/attr/_funcs.py:352` 只看 `__attrs_attrs__`
  是否存在，继承来的也算）。
- dummy 没有生成的 `__init__`，`dummy(cases=7, zone="SZ-A3")` 直接
  `TypeError: Base.__init__() got an unexpected keyword argument 'zone'`。
- 插件自己的无参 `super()` 类方法，其 `__class__` cell 在 dummy 上指向 dummy 自身；
  clone 上的同名方法 cell 被 attrs 改写指向 clone。dummy 的 MRO 里没有自己
  （`super(dummy, dummy)` 第一参数不是第二参数的子类），于是
  `dummy.pieces(7)` 抛 `TypeError: super(type, obj): obj must be an instance
  or subtype of type`。这就是"同名处理类、同一换算方法、装载完成后调用却报错"。

## 2. 一次重载前后，每种任务拿到哪份处理类

| 任务形态 | 取用时刻 | 拿到的类 | 可见列 | 7 箱换算 |
|---|---|---|---|---|
| 第一批，装载期保存类 | load 1（slots=False） | v1 dict 原类 | cases, zone | **84** |
| 第一批，执行时查注册表 | load 2 完成后 | 注册表当前值（见 §4） | 取决于注册表 | 84 或报错 |
| 第二批，第一次钩子事件保存 | load 2 造 dummy 时 | **dummy** | 仅 cases | **TypeError** |
| 第二批，第二次钩子事件/绑定扫描 | load 2 造 clone 后 | clone | cases, zone | **84** |
| 第二批，执行时查注册表 | load 2 完成后 | 注册表当前值 | 取决于注册表 | 84 或报错 |
| 只入仓不换算、手里是 dummy | 任意时刻 | dummy | 仅 cases | 不抛错，**静默丢 zone** |

手里已保存的类不受模块绑定更新影响：v1 dict 类在重载后依然算出 84；dummy 被保存后
永远是 dummy，绑定换成 clone 也救不回来。`scenario.py` 的 LOAD 段还打印了钩子触发
瞬间的模块绑定——两次事件发生时绑定都还是 `None`，说明**装载期从钩子取类与
"装载后从模块绑定取类"是两条互不可替代的路径**。

## 3. 对照组的登记机会（`observations.py` 规则 4，实测）

- 普通（未装饰）中间子类：只有 Python `__init_subclass__` 一次机会；slots 装载也不会
  出现双类（它本身不被 attrs 克隆）。
- 本层声明 `__attrs_init_subclass__` 的插件：slots 装载时先在 dummy 上收到 Python 钩子，
  attrs 收尾时再在成品 clone 上收到 attrs 钩子；dict 装载两者各一次、类相同。
- 仅继承该钩子的已装饰子类：Python 钩子照常（slots 装载两次：dummy + clone）；attrs 钩子
  因"本层 `__dict__` 未声明"条件（`_make.py:815-819`）仍会在成品类上触发一次。

## 4. 两条历史日志相同、重跑范围不同（scenario.py 的 History A/B/C）

注册表按 `模块名.限定名` 登记，同名插件两次装载产生同名 key：

- **History A（last-wins，装载后绑定扫描覆盖）**：注册表最终指向 clone，只有装载期
  抓到 dummy 的任务受害，重跑范围 = `SZ-2001, SZ-2004`。
- **History B（first-wins，首次登记拒绝覆盖）**：注册表卡在 dummy，所有执行时才查注册表
  的任务一起受害，重跑范围 = `SZ-1002, SZ-2001, SZ-2003, SZ-2004`。
- History C 进一步证明：当任务全部在装载期保存处理类时，两种注册策略产生**逐字节相同
  的历史日志**；但现在重跑失败单（改为注册表取用）时，A 恢复成 84，B 再次报同样的
  TypeError。历史只存插件全名、`attrs.has`、结果、列，无法区分这两条历史。

## 5. 何时可认定旧任务版本正确，何时必须回查原单

只凭单号日志：

- 结果 = 84 **且**已保存列含 `zone`：必为真正的 dict/clone 类（dummy 不可能有 zone，
  也不可能换算成功），可认定版本正确，无需回查。
- 结果是无参 `super()` 的 TypeError，**或**已保存列缺少 `zone`：必为 dummy，源单上的
  `SZ-A3` 已被丢弃，必须回查原单补库位后重跑；`attrs.has=True` 不能作为反证。
- 只入仓、未换算且列含 zone：可认定；未换算且列缺 zone：同样必须回查（静默丢失，
  日志里没有任何异常）。
- 仅凭日志无法判断注册表策略是否中毒：需要 §6 的装载期观测配合，才能确定"执行时查注册表"
  那批任务的重跑范围（History A 与 B 的差异点）。

## 6. 下次重载的值班观测（observations.py 探针表）

按限定名同时记录两类事实，把"登记成功"和"任务取到"分开：

1. 每个限定名的 `__init_subclass__` 事件数与类身份：dict 装载 1 次；slots 装载 2 次
   （dummy 带 `__attrs_base_of_slotted__`，clone 带 `__slots__`）。
2. 装载完成后模块绑定 `is` 哪一个类：健康时绑定应等于 clone，且注册表解析结果与之一致；
   first-wins 注册表会停在 dummy。
3. 对登记到的类当场跑探针：`"__slots__" in cls.__dict__`、
   `hasattr(cls, "__attrs_base_of_slotted__")`、`cls.__attrs_attrs__` 列名、
   `"__init__" in cls.__dict__`、`sys.modules[cls.__module__].<name> is cls`、
   带 `zone=` 的构造与 `pieces(7)`。dummy 在这组探针上与 clone 处处不同，
   唯独 `attrs.has` 同为 True。
4. 排队任务记录取类时刻（钩子事件序号 / 绑定扫描 / 执行时查询）与类 id，入仓日志补上
   类 id 或上述探针摘要，历史即可区分本文件中的两条装载历史。

库与插件的生产实现无需改动；以上全部为观测与核对手段。

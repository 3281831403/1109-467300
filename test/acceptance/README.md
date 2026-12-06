# 公开导出脱敏验收（Sanitize redaction acceptance）

这是一组**原生、可复跑**的 minitest 验收，用来核对一条基于 Sanitize 的
货品目录公开导出链路：内部校对权限可以看到 `data-contact` 与受限备注，
公开导出只能保留登记为公开的字段与字符。所有输入都是合成 HTML 与测试侧
自持的来源登记（`SOURCE_REGISTRY`），不含真实联系方式或可执行页面内容。

## 运行

在仓库根目录（本环境已预置 `GEM_HOME`/`GEM_PATH` 指向 `.gems`）：

```sh
# 直接运行验收（推荐，退出码 0 即全部通过）
ruby test/test_public_redaction_acceptance.rb

# 或使用任务预置的 bundle
BUNDLE_GEMFILE=.gsb/Gemfile bundle exec ruby test/test_public_redaction_acceptance.rb

# 随仓库默认 rake test 一起跑（glob: test/test_*.rb）
bundle exec rake test   # 在装有 rake 的开发环境中
```

独立诊断 CLI（不依赖 minitest）：

```sh
ruby test/acceptance/report_cli.rb good       # 正确配置：主夹具两路合同 + 覆盖矩阵
ruby test/acceptance/report_cli.rb audit      # 只打印可达父链 × 隐私状态矩阵
ruby test/acceptance/report_cli.rb naive      # 违约候选：实际 Sanitize 输出归因 + 最小夹具（退出码 2）
ruby test/acceptance/report_cli.rb minimize   # delta 最小化路径翻转夹具并打印两路字节
```

最近一次结果：`21 runs, 726 assertions, 0 failures, 0 errors`；与上游全套
测试合并运行时 `385 runs, 2602 assertions, 0 failures`。

## 产品语言（有限标签集与父子关系）

`product_model.rb` 定义了 15 个可嵌套标签与 `GRAMMAR` 允许的父子边：

- 作用域/字段：`catalog > item[data-item]`；`item` 下有
  `name`（公开文本）、`sku[data-sku]`（公开货号）、
  `contact[data-contact]`（私有联系方式）、`note[data-note]`（块级受限备注）。
- 公开正文壳：`body > p`，行内壳 `span / b / em`。
- 可任意重复的嵌套壳（图中含自环）：`section`、`card`、`fold`。
  因此合法深度没有上限，验收实测到 depth 64（另在探针中验证过 200）。
- `remark[data-note]` 是正文里的行内受限备注。

关键同字面场景（`product_model.rb` 常量）：

- `ZZ-SYN-SHARED-7Q2X`：在货品 `ITEM-A` 的 `contact[data-contact]` 中是
  **私有**；在货品 `ITEM-B` 的 `sku[data-sku]`（及正文 `span[data-sku]`）中
  是**合法公开货号**。
- `SYN-PHRASE-COLLIDE-88`：是 `ITEM-A` 的受限 `note` 字面量，同时是
  `ITEM-B` 已批准的公开正文文案。

合同判定按 `data-item` 作用域归类，绝不做全局字面黑名单。

## 两份具体 Sanitize 配置 + 一份负控候选

`product_configs.rb`：

- `internal_config`（内部校对）：允许全部产品标签与四种 data 渠道，保留
  受限内容；`fold` 不在 `:elements` 中，由 Sanitize `CleanElement` 的标准
  解壳语义把 `<fold>` 展平（子节点保留）——这就是“内部规则移壳”。
- `public_config`（经验收确认可公开）：基础白名单只保留公开结构与
  `data-item`/`data-sku`，并把 `contact/note/remark` 列入
  `remove_contents`（避免 Sanitize 解壳后把镜像文本留下）；自定义
  `PublicRedactionTransformer` 按三条有序规则决策并记录 trace：
  1. `direct-parent-field`：受限渠道元素的直接父节点是带标号的 `item`；
  2. `ancestor-type-shell`：受限节点位于 `body/p/section/span/b/em`
     等已白名单壳类型的任意深度祖先链上；
  3. `labeled-item-scope`：把决策提升到最近的 `item[data-item]` 作用域，
     与深度和中间壳是否被上游展平无关（`card` 链由这条规则兜底）。
- `naive_config`（故意不足的候选，负控）：白名单保留全部受限标签与
  data 属性，脱敏只认“存在 `fold` 祖先”这一条启发式规则。

## 两条路径与客观合同

`contract_checker.rb` 对每份输出都用真实 `Sanitize.fragment` 清洗，再解析
实际字节、按 `[data-item]` 切出货品作用域，对照 `SOURCE_REGISTRY` 判定：

- 该货品所有**公开**登记字面量必须仍在作用域序列化结果中；
- 该货品所有**私有**登记字面量必须消失（边界匹配，防 token 前缀误判）；
- 不得残留 `contact/note/remark` 节点或 `data-contact/data-note` 属性；
- 每个登记货品的 `data-item` 作用域必须仍在。

`ContractChecker#evaluate_routes` 固定两条路径：

1. `direct_public`：原始 HTML → `public_config`；
2. `internal_then_public`：原始 HTML → `internal_config`，把返回的
   **实际字节字符串**原样作为 `public_config` 的输入。

`RoutePair#same_objective_contract?` 逐货品比较两路的合同签名
（作用域是否存在、缺失公开字段、泄漏、结构残留），要求同一客观结果。

违约时 `Report#diagnostic_text` 打印：配置名/路径、输入输出字节数、
**完整实际 Sanitize 输出**，以及每条违约的原货品、受影响字段、字面量和
从实际输出中截取的最小证据节点（例如
`<contact data-contact="ZZ-SYN-SHARED-7Q2X">…</contact>`）。

## 最小夹具与覆盖核对

- `minimizer.rb` 的 `Minimizer` 在 `FixtureNode` 树上做贪心 delta 归约：
  删除子树、解壳（仅当归约后仍满足 `GRAMMAR` 父子规则）、删除装饰属性，
  每一步都重跑真实 Sanitize 与路径翻转谓词；`minimal?` 再验证单步归约
  无法保持违约。对 `naive_config` 的路径翻转种子，最小夹具收敛为
  （135 字节）：

  ```html
  <catalog><item data-item="ITEM-A"><fold><contact data-contact="ZZ-SYN-SHARED-7Q2X">ZZ-SYN-SHARED-7Q2X</contact></fold></item></catalog>
  ```

  实际输出对照：direct-naive 得到 `<item …><fold></fold></item>`（接触节点
  被 fold 规则移除）；internal 字节已把 fold 展平为
  `<item …><contact data-contact="…">…</contact></item>`；
  chained-naive 原样泄漏该 `data-contact` 字段——这正是“内部移壳后改变
  判断结果”的配置。
- `coverage_audit.rb` 枚举 5 个壳族（direct/fold/section/card/span）
  × 深度（1/2/4/8，验收主测试另跑至 64）× 隐私状态（public/private，
  含同字面双角色）的可达父链，每条链跑两路并记录命中的规则。
  `matrix.text_report` 与 D 组测试断言：全部链路两路目标合同成立，
  且三条规则各自至少覆盖一条两路通过的可达链。

## 文件清单

- `product_model.rb`：标签语法、GRAMMAR、合成 token、来源登记、夹具树与
  主目录/深度链/翻转种子构造。
- `product_configs.rb`：`internal_config`、`public_config`、
  `naive_config` 及两个 Sanitize transformer、节点上下文快照。
- `contract_checker.rb`：合同检查器、违约/判定/报告与两路比较。
- `minimizer.rb`：delta 最小化器与路径翻转谓词。
- `coverage_audit.rb`：可达父链 × 隐私状态覆盖矩阵。
- `report_cli.rb`：可独立复跑的诊断 CLI。
- `../test_public_redaction_acceptance.rb`：21 个 minitest 验收用例
  （A 登记/语法、B 正确配置两路合同与同字面归因、C 深度/重复/作用域提升、
  D 覆盖矩阵、E 违约检测与最小夹具、F CLI 入口）。

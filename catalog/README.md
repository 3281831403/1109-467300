# 交接单驱动的双板 DTB 目录合并工具

`dtb_catalog_merge.py` 把两版采集板的 DTB 摘录（甲/甲板 A、乙板 B）按交接单
（合作单）合并成一棵正式设备目录树，产出：

- `merged.dtb`：用 pyfdt 序列化、可被 pyfdt 重新打开的合并 DTB（另附 `merged.dts`）。
- `source-table.csv` / `source-table.json`：**最终实际归位的来源表**。每个合并实体、
  每个源节点映射、每条时钟/复位引用都给出 源板/原路径/原 phandle/cell 位置 →
  合并后路径/最终 phandle/改写前后字组。
- `conflicts.json` / `conflicts.md`：真实冲突与处理记录（双方保号撞号、交接单把
  参数长度不同的节点说成同一件、未声明同路径消歧、属性合并分歧）。
- `unresolved-references.json`：在本板自己树里找不到 phandle 来源的引用，含实际
  属性路径与 cell 下标；绝不拿另一棵树的同号项猜测。
- `order-check.json`：A→B 与 B→A 两次相反次序的签名比对（已签编号、phandle 映射、
  每条引用的实际指向、整树规范化签名）。
- `run-summary.json`：计数与状态。

## 规则落点（对应题面）

- 每个源 DTB 独立 phandle 命名空间：`load_board` 分别建 `phandle -> 节点路径` 索引，
  引用解析只查本板索引。
- 引用边界按**原板真实提供者长度**定位：`scan_property` 用被引用节点的
  `#clock-cells`（clock）或 `#reset-cells`（reset）长度，从 phandle 首字起顺序消费
  `1 + ncells` 个 cell。题面 `clocks = <7 8 8>`（A 的 phandle 7 是 1 参数时钟提供者，
  其参数恰为 8；其后 phandle 8 是 0 参数提供者）被正确切成
  `[ph=7, args=[8]]` 与 `[ph=8, args=[]]`，参数 8 不会被当成待改 phandle。
- 只有交接单 `reference_properties` / `reference_property_names` 明示的时钟、复位
  属性会改写 phandle 首字；参数 cell 与其他所有整数属性（如 `business-id`、`reg`）
  原样复制。
- `same_device` 声明的同设备原路径对合成一个实体/一个输出节点；合作单确认同件的
  两个时钟提供者（内部时钟号不同）只保一个实际提供者，两个原件都作为
  `source_members` 留在来源表。
- `signed_phandles` 固定已签编号：先落 pinned，再分配可动实体的偏好号；撞号时
  只改可动侧（`renumbered_movable` 并改写其全部已登记引用）；两侧都 pinned →
  `pinned_number_collision_both_fixed` 硬性冲突；`same_device` 组内
  `#clock-cells`/`#reset-cells` 长度不一致 → `same_device_param_length_mismatch`
  硬性冲突并拆分保留两侧。
- 分配与属性取舍按交接单板序/路径确定性排序，与 CLI 输入次序无关；`--verify-orders`
  双跑比对。

## 交接单 JSON schema

```json
{
  "batch": "GSB1109-PERSONAL-59423",
  "board_order": ["A", "B"],
  "reference_properties": [
    {"board": "A", "path": "/soc/xxx-consumer", "property": "clocks", "kind": "clock"}
  ],
  "reference_property_names": {"clock": ["clocks"], "reset": ["resets"]},
  "same_device": [
    {"id": "shared-clk", "canonical_board": "A",
     "merged_path": "/soc/canonical-provider",
     "members": [
       {"board": "A", "path": "/soc/provider-a"},
       {"board": "B", "path": "/soc/provider-b"}
     ]}
  ],
  "signed_phandles": [
    {"board": "A", "path": "/soc/provider-a", "phandle": 7, "pinned": true}
  ]
}
```

- `reference_properties` 是“本批明示为时钟/复位引用的属性”的权威清单；`kind` 可省略，
  由属性名推断（`clocks`→clock、`resets`→reset）。
- `reference_property_names` 是批次级按属性名的明示（可选）；不提供时不会把
  任意 `clocks`/`resets` 自动纳入改写。
- `same_device[].merged_path` 可省略，默认取 `canonical_board`（或板序优先）成员路径。
- `signed_phandles[].path` 可省略，改用 `(board, phandle)` 在源树索引中定位。

完整可运行样例见 `selftest_fixtures/handover.selftest.json`（由 `selftest.py`
生成两板 DTB 并断言全部题面陷阱）。

## 自检

```bash
./.venv/bin/python catalog/selftest.py
```

生成 `catalog/selftest_fixtures/`（合成甲/乙 DTB + 交接单）与
`catalog/selftest_out/`（A→B、B→A 两套产物与 `order-check.json`），
当前 68 项断言全部通过，覆盖：`[7,8,8]` 边界、1 参数时钟 vs 2 参数复位同号 7、
0 参数 phandle 8、同件时钟提供者去重且保留双原件与不同内部时钟号、可动侧撞号改号、
双方保号硬冲突、交接单参数长度不一致冲突、悬空引用 cell 定位、业务整数不变、
双次序签名一致、pyfdt/`dtbdump` 重开与重编码往返。

## 对真实批次运行

```bash
./.venv/bin/python catalog/dtb_catalog_merge.py \
  --board-a <甲板.dtb> --board-b <乙板.dtb> \
  --handover catalog/handover.real.json \
  --out-dir deliverables
```

或用环境变量 `GSB_BOARD_A_DTB` / `GSB_BOARD_B_DTB` / `GSB_HANDOVER`。
省略参数时 `--discover` 会在 `./inputs`、`../result/verify/tests/fixtures`
等常见位置查找 DTB 与交接单候选（无权限目录会跳过）。

真实《交接单/合作单》若为 Markdown/表格，需把其中三类信息映射到上述 schema：
明示的时钟/复位引用属性（板+节点路径+属性名+类型）、允许合成的同设备原路径对、
已签固定 provider 编号（板+路径+号）。映射后运行即可在 `deliverables/` 得到正式
DTB 与来源表；`conflicts.md` 即交稿人需要的真实冲突清单。

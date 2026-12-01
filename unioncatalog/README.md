# 联合检索目录（unioncatalog）

两套 SKOS 主题词表（液压馆、安全馆）经 Skosify 标签核验后，按同屏配置
合并为联合检索目录，处理 zh 偏好词撞名。另含档案馆词表，用于演示
“不共屏的同名不强制改”。

## 规则

- 只在同一屏（`screens.cfg [screens]`）内比较 `skos:prefLabel`；不同屏的同名不改。
- 检索同名判定见 `normalize.search_key`：Unicode NFKC（全角→半角）→
  局部繁→简对照表 → `casefold` → 去空白。故 `閥（Ａ）` 与 `阀(A)` 同键。
- 钉死的显示词（`uc:frozen true`）不能改，同屏其余概念必须避让。
- 限定词只能取本概念所属词表内沿 `skos:broader` 真实可追到的上位概念，
  新偏好词 = 上位偏好词 + 原偏好词（如 `设备` + `泵` → `设备泵`）。
- 同一上位 URI 经多条路径可达时只算一个限定值；路径全部写入溯源，
  不额外生成搜索词。
- 新偏好词的检索键不得与同屏任何现行偏好词（含他项改名结果）相撞。
- 优化顺序：先最小化被改名概念数，再最小化新增字符总数，最后字典序兜底。
- 原正词不删除：改名后降级为 `skos:altLabel`，作为已查旧名继续可检索。
- 馆内无上位路径、或全部候选键均被占用时，碰撞记入报告的“无法解除”列，
  不强行改名。

## 目录结构

- `vocab/*.ttl`：三套样例词表（含 `uc:frozen` 钉死标记与繁简/全角标签）。
- `screens.cfg`：机构、概念方案 URI 与同屏划分。
- `normalize.py`：检索键归一化。
- `gate.py`：Skosify 核验闸门（S13/S14）与概念装载。
- `catalog.py`：同屏聚类、上位路径枚举、回溯求最优消歧方案、落图。
- `build.py`：构建入口，产出 `out/` 下三份交付物。

## 运行

```console
python -m unioncatalog.build
pytest test/test_unioncatalog.py -o addopts=""
```

## 交付物（`out/`）

- `unioncatalog.ttl`：联合目录；改名项带 `uc:disambiguatedBy`、
  `uc:qualifierPath`、`uc:changeNote`，旧正词在 `skos:altLabel`。
- `change-report.csv`：每列实际改名的理由、限定上位与馆内溯源路径，
  以及无法解除的碰撞及原因。
- `search-preflabels.csv`：新增的检索偏好词表，含检索键与已查旧名。

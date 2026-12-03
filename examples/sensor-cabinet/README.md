# sensor-cabinet 示例交接包

这是题面 `GSB1109-PERSONAL-59430` 所述旧传感器柜的 **canonical 可复现包**，
由 `sensor_registry.builder` 确定性生成，覆盖题面全部边界情形。

- `cabinet.ber`：原卷（5 箱顺序拼接；每箱 `[PRIVATE 1] CONSTRUCTED` 不定长
  外层，内含 `[CONTEXT 2]` 不定长记录容器 + 箱尾 `[CONTEXT 12]` 版控，
  C 箱另有 `[CONTEXT 13]` 冲突签证；版控位于内层 EOC 与箱尾 EOC 之间）。
- `package.json`：交接单（每箱允许板版）、板版定义（共享标签/负载语义/
  签证类型/规格路径）、BER 语法选择器、模板化最长前缀登记册。
- `HANDOVER.md`：交接单文字说明。
- `boards/oid-implicit-board.md`、`boards/integer-board.md`：两板版路径、
  私有标签用途与已签版控条件。
- `report.json` / `report.md`：对本包运行
  `python -m sensor_registry analyze examples/sensor-cabinet` 的出件。

重新生成并分析：

```bash
.venv/bin/python -m sensor_registry demo
.venv/bin/python -m pytest tests/test_sensor_registry.py -q
```

真实题包接入方式见仓库根 `SENSOR_REGISTRY.md`「接入真实交接包」。

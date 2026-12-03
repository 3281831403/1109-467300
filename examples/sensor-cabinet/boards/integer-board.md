# 板版 INTEGER（二代·整数）

- 路径：`boards/integer-board.md`（机器可读描述见 `../package.json`）。
- 私有标签用途：同一 `[7]`（`87 <len>`）下写 BER INTEGER 内容字节
  （两补码），例如 `2a` -> 42；`2b 06 01` -> 2819585，
  `2b 06 0b` -> 2819595。
- 已签版控条件：箱尾版控中的签证值为通用 INTEGER TLV（`02`）；当
  `(seq, signedInteger)` 与该 seq 记录 `[7]` 负载的整数解释相等时，该箱
  判定为本版并传播全箱。
- 登记：仅在模板 `sensor-int-v2` 的数值登记（精确值/十进制号段前缀）中
  匹配。

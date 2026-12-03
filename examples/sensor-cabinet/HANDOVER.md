# 交接单（canonical 示例柜 GSB1109-PERSONAL-59430-EXAMPLE-CABINET）

- 原卷：`cabinet.ber`，从头顺取一次，不重写 BER。
- 柜内共 5 箱，按原卷顺序排列；每箱外层为未知长度（indefinite）私有容器
  `[PRIVATE 1] CONSTRUCTED`（首字节 `e1 80`，箱尾 `00 00`）。
- 每箱实际板版只可能是下列两代之一，且**一箱内部同版**；开箱时不预设：
  - `OID_IMPLICIT`：一代板，共用自有/上下文标签 `[CONTEXT 7]`（`87`），
    标签负载是**隐式对象号**的 OID 内容字节（真正弧序列）。
  - `INTEGER`：二代板，同一标签 `[CONTEXT 7]`（`87`），负载是 BER **整数**
    的内容字节。
- 箱内结构：内层记录容器 `[CONTEXT 2]`（`a2 80`，自带内层 EOC），其后为
  箱尾版控记录 `[CONTEXT 12]`（`ac`，明确版控）与（仅 C 箱）追加签证
  `[CONTEXT 13]`（`ad`）；它们位于内层 EOC 之后、箱尾外层 EOC 之前。
- 版控记录只覆盖部分前面序号；每条签证为
  `SEQUENCE { seq INTEGER, signed OID | signed INTEGER }`。
- 各箱允许版本与情形见 `package.json` 的 `boxes`；板版路径、标签用途与
  已签版控条件见 `boards/oid-implicit-board.md` 与
  `boards/integer-board.md`。
- 登记前缀按记录模板生效，最长有效弧前缀居先；不得按某种解释的登记命中
  数替整箱选版。

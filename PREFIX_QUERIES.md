# Hashids 标签前缀查询

按“原打印字符串”对单个非负整数单号的 Hashids 标签做前缀检索：报命中数量、
最早单号，并可选出第 k 个命中。匹配前不会删除任何看起来像补齐的字符，守卫
(guard) 与补齐 (padding) 字符都参与比较。

## 核心结构（单号）

单号 `n` 在一组固定参数（字符表、salt、最短长度）下：

- `values_hash = n % 100`，所以 `lottery` 字符和工作字符表只取决于 `n % 100`，
  整体以 100 为周期。
- 去掉末尾分隔符后，标签主体是 `lottery + base_b(n)`，其中 `base_b` 是在该
  余数类的工作字符表上做普通 b 进制编码，`b` 为工作字符表大小。
- 仅当主体短于 `min_length` 时才加守卫/补齐；这部分只覆盖整数的一个有界前缀
  `n < b^(min_length-2)`，用精确标签逐号核对，其余号码都是纯主体。

因此不需要逐号生成标签：

- 按 `n % 100` 的余数类筛掉首字符不等于前缀首字符的类（周期剪枝）。
- 主体前缀在 b 进制下对应若干数值区间 `[value·b^e, (value+1)·b^e)`，区间内
  再按余数类计数。数量、最早、第 k 个都由区间与余数计数的二分得到。
- 守卫/补齐区有界且独立精确处理；守卫字符与主体字符表不相交，落在守卫字符上
  的前缀只会命中补齐标签。

## API

`hashid_prefix.py`

- `BatchRule(salt, min_length, alphabet)`：一组可复用的打印规则，预计算 100 个
  余数类的 `lottery` 与工作字符表。
  - `count(low, high, prefix)`：半开区间 `[low, high)` 的命中数。
  - `earliest(low, high, prefix)` / `kth(low, high, prefix, k)`：最早/第 k 个
    命中单号（按数字单号排序），无命中返回 `None`。
  - `list_hits(low, high, prefix, limit=None)`：小窗口或稀疏命中时落地单号。
  - `label(n)` 与 `native_label(n)`：本引擎标签与库 `Hashids.encode(n)`。
- `Warehouse`：跨班次合并。同一组参数（salt、最短长度、字符表）下重叠区间对
  同一张实际入仓票只算一次；不同打印参数即使号码相同也另算一份来件。
  `add_batch / count / list_hits / kth`。
- `native_window_audit(rule, low, high)`：用本地原生 encode 对窗口逐号验收。
- `brute_force_hits(rule, low, high, prefix)`：独立暴力对照。

## 规模

十亿个连续编号只做余数与 b 进制区间运算，不生成标签、不需要原运单或网络；
`count/earliest/kth` 在 `[0, 10^9)` 上为亚毫秒级（见 `demo.py` 第 6 节）。
小窗口用原生 encode 直接验收。

## 运行

```
.venv/bin/python demo.py
.venv/bin/python -m pytest -q
```

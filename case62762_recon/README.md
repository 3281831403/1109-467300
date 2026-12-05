# GSB1109-PERSONAL-62762 — 称重机串口两停/设置空档出线核对

自包含的串口取证重建工具包。它用一个本机离散事件小例，忠实模拟 PySerial 3.5
（本仓库快照）在 POSIX 后端的真实语义：`write()` 返回数、内核发送队列
（`TIOCOUTQ`）、`tcflush` 清缓、`tcflow(TCOOFF/TCOON)` 本机暂停调用、
XON/XOFF（`IXON/IXOFF`）截获与关闭后按普通数据处理、`tcsetattr(TCSANOW)`
改设置不清队列；并按 `case_data/device_registry.json` 中**已登记的设备清缓规则**
枚举所有合法先后，把每个原片（每次 `write` 的字节块）归到实际出线的采样轮，
最后保留两份与线路记录完全一致、可独立重放的时间线。

纯标准库实现（测试用 pytest），不依赖 pyserial 运行时也能跑；仓库自带
`.venv`（Python 3.12 + pyserial 3.5 + pytest 9）。

## 运行

```bash
cd case62762_recon
../.venv/bin/python run_recon.py            # 生成 out/ 全部记录与两份时间线
../.venv/bin/python -m pytest tests/ -q      # 12 项不变量测试
../.venv/bin/python -m recon.replay out/timeline_A_clear_hit.json
../.venv/bin/python -m recon.replay out/timeline_B_clear_miss.json
```

系统 `python3`（3.14）亦可运行 `run_recon.py`（仅用标准库）。

## 目录

- `recon/model.py` — 证据数据模型：`Settings`/`SettingsReceipt`/`SampleWindow`/
  `Fragment`/`WireByte`/`ByteTag`/`Archive`（含 `Archive.from_json` 存档加载）。
- `recon/registry.py` + `case_data/device_registry.json` — 登记设备 `WS-720`
  及其 4 条清缓规则（主机 `TCOFLUSH/TCIFLUSH`、设备应用配置时复位 RX FIFO、
  设备发 XOFF 时的发送队列规则）。
- `recon/engine.py` — 字节槽离散事件引擎：队列、双暂停锁存、XON/XOFF 行规程、
  设置回执、逐字节生命周期与清缓标记。
- `recon/case_spec.py` — 本编号的规范小例：采样窗、原片字节表、固定锚点、
  12 个合法候选排序（6 种主机空档排序 × 2 种设备清缓落点）。
- `recon/reconcile.py` — 存档签名、原片→轮次归属、待发字节范围、沉底分类、
  明确 ACK 检测（只认捕获到的 ACK 模式帧；XON/XOFF 与暂停解除不算应答）。
- `recon/enumerate.py` — 全量枚举、按存档窗口签名过滤、等价时间线分组。
- `recon/replay.py` — 时间线包重放并校验签名一致。
- `tests/test_recon.py` — 语义与结论不变量（12 项）。
- `out/` — 运行产物：
  - `archive/` — 物化的“已有档”：原设置、采样窗、设置回执、`wire_capture.jsonl`
    （双向实际字节+轮次）、`control_events.jsonl`、`write_log.csv`（write 返回数）、
    `device_registry.json`。
  - `orderings.json` — 全部 12 个合法先后的完整结果与是否匹配存档。
  - `enumeration_summary.json` / `findings.json` / `round_attribution.json`。
  - `timeline_A_clear_hit.json` / `timeline_B_clear_miss.json` — 两份可重放时间线
    （含完整 `ops` 脚本、签名、逐字节归属、待发/沉底范围）。
  - `replay_verification.json` — A/B 重放校验结果。
- `RECONSTRUCTION_REPORT.zh.md` — 完整中文核对报告（结论、证据、枚举表、
  两份时间线字节范围、证据纪律、复现说明）。

## 替换为真实案卷记录

本运行环境的沙箱只允许读写仓库 `workspace/`，题目目录下的原始案卷包
（prompt 同级的档案）对本代理不可读；因此本包内置的是**按题述全部锚点构造的
登记规范小例**，并由流水线把它的记录物化为 `out/archive/`。引擎与对账逻辑是
数据驱动的：把真实档案整理成 `Archive.to_json` 的 schema（或直接调用
`Archive.from_json`），并像 `case_spec.candidate_schedules()` 那样给出候选
先后脚本，即可对真实字节重跑同一套枚举/过滤/双时间线流程；
`recon/replay.py` 与 `tests/` 可直接复用。

## 关键语义依据（本仓库 pyserial 3.5 源码）

- `serial/serialposix.py:616` `write()`：`os.write` 循环，返回写入内核队列的
  字节数；非阻塞 `write_timeout=0` 时返回首次 `os.write` 的 `n`。
- `serial/serialposix.py:799` `out_waiting` = `TIOCOUTQ`（发送缓冲存量）。
- `serial/serialposix.py:727`/`:733` `reset_input_buffer/reset_output_buffer`
  → `tcflush(TCIFLUSH/TCOFLUSH)`。
- `serial/serialposix.py:828` `set_output_flow_control` → `tcflow(TCOON/TCOOFF)`
  （本机暂停/恢复控制调用）；`:815` 为 `TCION/TCIOFF`。
- `serial/serialposix.py:487` 开启 `xonxoff` 时置 `IXON|IXOFF`，关闭时清除；
  收到的 0x13/0x11 由行规程截获。
- `serial/serialposix.py:520` 改设置以 `tcsetattr(TCSANOW)` 生效，不清队列；
  属性 setter 在端口打开时调用 `_reconfigure_port`（如 `serial/serialutil.py:413`）。
- `serial/urlhandler/protocol_spy.py:128` 为带时间戳/十六进制的串口记录样式参照。

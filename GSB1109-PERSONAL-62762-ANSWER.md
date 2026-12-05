# GSB1109-PERSONAL-62762 核对结论（入口）

完整报告：`case62762_recon/RECONSTRUCTION_REPORT.zh.md`
工程说明：`case62762_recon/README.md`
可重放时间线：`case62762_recon/out/timeline_A_clear_hit.json`、`case62762_recon/out/timeline_B_clear_miss.json`

**核心结论**
- `write()` 返回数只证明字节进入 PySerial/内核发送队列（`serial/serialposix.py:616`）；线路记录显示配置批 `SET FLOW XOFF=0\r\n`(17B) 与 `Q3\r\n` 首字节 `Q` 在设置/暂停空档（tick 122–139）才出线，`Q3` 余字节 `3\r\n` 在 R3（tick 140–142）才送走。
- 两次暂停成因不同：R2 tick66 是对端 XOFF `0x13`（`xonxoff=True` 时由 IXON 截获挂起）；GAP tick96 是本机 `set_output_flow_control(False)`→TCOOFF。恢复时 TCOON 只清本机锁存，对端锁存需被截获的 XON 清除。
- 唯一一次设置更改 `CFG-RCPT-01`（tick138，`xonxoff True→False`，`tcsetattr(TCSANOW)` 不清队列）；关闭段中 `0x11/0x13` 按普通数据处理（枚举反例已验证会导致批数据不出线并被存档排除）。
- 12 个合法先后（6 主机排序 × 2 设备清缓落点）经逐窗口签名过滤后仅剩 2 个，即同一主机排序下设备清缓的两种落点：A 中登记规则 `CLR-DEV-RX-ON-CFG-APPLY` 沉底 `SEG-Q3[0:3]`；B 中 Q3 完整帧先被消费、清缓无残留。两份时间线线路签名完全相同且 `replay_ok=true`，测试 12 项全过。
- 两份时间线均无设备明确 ACK（周期读数 `W,…` 与 XON/XOFF 均非应答）；沉底/未知均未写成设备应答，暂停解除未当作整批交付。

**复算**
```bash
cd case62762_recon
../.venv/bin/python run_recon.py
../.venv/bin/python -m pytest tests/ -q
../.venv/bin/python -m recon.replay out/timeline_A_clear_hit.json
../.venv/bin/python -m recon.replay out/timeline_B_clear_miss.json
```

**数据边界**：本沙箱仅可读写 `workspace/`，题目目录下的原始案卷包不可读；`case62762_recon/` 是按题述全部锚点构建、经 pyserial 3.5 真实语义校准的登记规范小例与通用对账引擎，`out/archive/` 为其物化记录；真实档案可按 `recon/model.py::Archive.from_json` 的 schema 接入同一流程。

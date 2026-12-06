# GSB1109-PERSONAL-62785 — Fluentd 两层历史清洗能否收敛为一层

## 结论

**可以只留一层**，交付配置为 [`config/one_layer.conf`](config/one_layer.conf)。

在本机用仓库内真实 Fluentd 1.20.1 的配置解析器与真实插件（`RecordTransformerFilter`、`StdoutOutput` + `inject`）驱动同一条链路复验，两道门全部通过：

- `replay.rb`：旧两层链路 vs 候选一层，× `shared_aux` / `independent_aux` 两种 aux 对象拓扑 + 朴素合并反面控制，**81/81 项核对通过**，两种拓扑下最终报表记录与旧链路 **deep-equal**。
- `run_local_streams.rb`：本机两条流（`hist.relay.stream-a`、`hist.relay.stream-b`）配对记录导出，**28/28 项通过**（含两种拓扑下交来原对象的回放后指纹不变核对）。
- `run.sh` 一键复现，退出码 0。

交付的一层配置只使用 Fluentd 现有占位与选项（`record_transformer` 的 `renew_time_key` / `remove_keys` / `${tag_parts[-1]}` / `${record["aux"]}` 与默认 `auto_typecast`，输出端 `stdout` 的 `<inject>` / `<format> json`），未新增插件、未改核心代码。

## 旧两层链路的复原（复验基线）

[`config/old_two_layer.conf`](config/old_two_layer.conf) 按题述行为复原：

1. **第一层** `old_layer1_hist_clean`（`record_transformer`）：
   - `relay ${tag_parts[-1]}`：取 tag 最后一段；
   - `renew_time_key seconds`：用原记录带来的秒数（题例 20）重设事件时间（输入事件时间为 10）；
   - `remove_keys seconds,$.aux.signature`：时间重设后删掉原秒数，并删 `aux` 下的 `signature`；
   - `<record> out ${record["aux"]} </record>`：以自动类型完整占位把**同一个 aux 对象引用**放进 `out`；
2. **第二层** `old_layer2_report`（第二个 `record_transformer`）：`<record> report_time ${time} </record>` 消费第一层发出的“当前事件 time”（已重设为 20），`relay` 随记录透传，最终从 `out` 出件到 `stdout` JSON。

题例数据固定为：输入事件时间 `10`、原秒数 `seconds=20`、诱饵栏 `clock_note = Time.at(20).to_s`（本机即 `"1970-01-01 08:00:20 +0800"`，与重设后 `${time}` 的显示字样完全相同）、`aux.signature = "SIG-62785-original-signature"`。

## 两个“容易读错的原件”与源码级机制

### 1. 时间来源：同一 transformer 内 `${time}` 看到的是重设前时间

`lib/fluent/plugin/filter_record_transformer.rb:97` 起的 `filter_stream` 顺序是：

- `lib/fluent/plugin/filter_record_transformer.rb:99`：先把 `placeholder_values['time']` 设为**当前（旧）事件时间**的字符串（非 Ruby 展开器 `time_value` 即 `Time.at(time).to_s`，见 `lib/fluent/plugin/filter_record_transformer.rb:189`）；
- `lib/fluent/plugin/filter_record_transformer.rb:102`：`reform` 展开 `<record>` 占位；
- `lib/fluent/plugin/filter_record_transformer.rb:103`：之后才按 `renew_time_key` 重设 `time = EventTime.from_time(Time.at(...))`；
- `lib/fluent/plugin/filter_record_transformer.rb:106`：最后才执行 `remove_keys`。

所以把 `report_time ${time}` 并进第一层会得到 **10 的字样**，尽管发出的事件信封时间已是 20。[`config/naive_merge.conf`](config/naive_merge.conf) 就是这个朴素合并，复验证据（`replay_evidence.json` 中 `naive_merge_*`）显示其 `report_time_epoch=10`，被门 `naive_merge_exhibits_pre_renew_time` / `naive_merge_landing_wrong_source` 判定为**不等价的反面控制**，不作为交付件。

旧链路靠“独立的第二层 filter”看到重设后的时间（证据：旧链路第二层 `consumed_event_time_from_layer1=20`、`report_time_epoch=20`）。一层配置的正确收敛方式是把时间落栏移到**最终输出端的 `inject` 选项**：输出插件收到的 `time` 已是第一层 renew 之后的事件时间，`<inject><time_key>report_time</time_key><time_type>string</time_type><time_format>%Y-%m-%d %H:%M:%S %z</time_format></inject>`（实现见 `lib/fluent/plugin_helper/inject.rb:25` 与 `lib/fluent/plugin_helper/inject.rb:137`；`out_stdout` 在 `lib/fluent/plugin/out_stdout.rb:64` 调用注入）。复验中该注入字符串与旧第二层 `${time}` 逐字相同，两种拓扑的最终报表 deep-equal。

诱饵栏 `clock_note` 的数值/字样与正确结果相同，但来源判定走**层边界捕获的事件时间**（第一层发出 time=20 → 第二层/输出消费 20），而不是那一栏；证据里保留 `report_time_equals_decoy_text=true` 与 `decoy_same_text_*` 核对，明确“同值不同源仍按真实链路判断”。

### 2. aux → out 的完整占位是同一引用；嵌套删键靠 `$.` 路径

- `auto_typecast` 默认为 `true`（`lib/fluent/plugin/filter_record_transformer.rb:44`）。当记录值整串就是一个占位（如 `out ${record["aux"]}`）时，展开器在 `lib/fluent/plugin/filter_record_transformer.rb:224` 的单占位正则分支里**直接返回占位对应的原始对象**（`placeholders[...]`），不做字符串插值。因此 `out` 与 `aux` 是同一个 Hash（证据 `out_is_aux_same_object=true`，并有 `object_id` 比对）。若误读成“把 aux 字符串化复制一份”，就会漏掉下面的别名与时序效应。
- `remove_keys` 的嵌套键必须用 record_accessor 的 `$.` 点路径：`remove_keys $.aux.signature` 走 `delete_nest`（`lib/fluent/plugin_helper/record_accessor.rb:68`、解析见 `lib/fluent/plugin_helper/record_accessor.rb:92` 与 `:102`）。写成裸 `aux.signature` 会被当成字面顶层键（`lib/fluent/plugin_helper/record_accessor.rb:97`），删除静默无效。上游测试也覆盖了 `remove_keys $.nest.k1`（`test/plugin/test_filter_record_transformer.rb:87`）与 `renew_time_key + remove_keys`（`test/plugin/test_filter_record_transformer.rb:120`）。
- `reform` 在 `renew_record=false`（默认）时执行 `record.dup`（`lib/fluent/plugin/filter_record_transformer.rb:132`），**浅拷贝共享嵌套对象**；随后嵌套删除直接改到那个共享 aux。于是两条来件若真的共用同一个 aux 对象，第一条在第一层删 `signature` 会立刻作用于第二条将进入的同一对象。

### 3. 两条记录的共用 / 同值拓扑与时序保护

复验不做“每条复制后单独重跑”（那种跑法每条都从带签名的副本开始，天然看不出跨记录影响），而是：

- 构造“交来的原对象”图；用 `Marshal` 对整张图做保持引用身份的深拷贝得到回放图（`shared_aux` 下断言 `replay[0].aux.equal?(replay[1].aux)==true`，`independent_aux` 下为 `false` 但内容相同）；链路只跑在回放图上。
- 在**同一个第一层驱动实例的同一个 `run` 块**里先喂 r1，立刻探针共享 aux 状态（此时 r2 尚未 `feed`），再喂 r2。检查点 `after_r1_layer1__before_r2_enters_layer1` 如实记录：
  - `shared_aux`（旧链路与一层配置一致）：r1 清洗后 `r1_aux_signature_present=false`，且 `r2_aux_signature_present_before_layer1=false`——第二条进第一层前签名已因共用对象被第一条删掉；
  - `independent_aux`：r1 只删掉自己 aux 的签名（`r1_aux_signature_present=false`），`r2_aux_signature_present_before_layer1=true`——独立 Hash 的第二条进第一层前仍有原签名。
- 每条记录在入仓探针 `arrival` 中都记录 `signature_provided_at_arrival=true` 与签名值；回放结束后对“交来的原对象”做 JSON 指纹 + 签名存在性核对（`pristine_*` 全过）：原对象不被修改，且绝不会把它提供过的签名报成“入仓前缺失”。

## 产物与复现

```bash
# 在仓库根目录（环境已配好 BUNDLE_GEMFILE=.gsb/Gemfile、BUNDLE_PATH=.gems）
bash gsb1109-62785/run.sh
# 或分步：
BUNDLE_GEMFILE=.gsb/Gemfile bundle exec ruby gsb1109-62785/replay.rb
BUNDLE_GEMFILE=.gsb/Gemfile bundle exec ruby gsb1109-62785/run_local_streams.rb
```

- `config/one_layer.conf` —— **交付的一层配置**（HTTP source 仅为可独立启动；复验抽取其 filter/match 元素驱动）。
- `config/old_two_layer.conf` —— 旧两层基线。
- `config/naive_merge.conf` —— 反面控制（朴素合并，时间错在 10），不是交付件。
- `replay_lib.rb` —— 共用真实插件驱动回放库；`replay.rb` —— 81 项等价门；`run_local_streams.rb` —— 两条流配对记录导出（26 项）。
- `evidence/replay_evidence.json` —— 全部链路 × 拓扑的到达探针、删键检查点、层边界时间、对象身份、最终报表与门结果。
- `evidence/replay_summary.txt` —— 人读 PASS/FAIL 清单。
- `evidence/local_two_streams.jsonl` —— 4 行配对记录（2 流 × 2 拓扑），每行含 `input.original_record`（原字段含签名）、`arrival_probe`、`rewritten_by_layer1`（事件时间 20/relay/删键/同引用）、`final_report`。
- `evidence/live_streams.json` —— 两条流配对记录与 28 项核对（含原对象指纹）。
- `evidence/run_sh.log` —— 一键脚本完整输出。

## 环境限制的诚实说明

本执行沙箱禁止一切 socket 创建（实测 `TCPServer`/`TCPSocket` 对 `127.0.0.1` 与 `AF_UNIX` 均返回 `EPERM`，`/tmp` 建符号链接也被拒）；真实 `fluentd` 进程即使 `--no-supervisor` 也会在 `Fluent::Supervisor#create_socket_manager`（`lib/fluent/supervisor.rb:956`）创建 ServerEngine 的 UNIX socket manager 而启动失败。因此复验采用 Fluentd 官方测试驱动 `Fluent::Test::Driver::Filter/Output`（也是 `AGENTS.md` 指定的单插件验证方式）：配置经 `Fluent::Config.parse` 真实解析，Element 交给仓库内真实插件类 `configure`/`filter_stream`/输出 `format`，对象引用与删键时序与独立进程同一条代码路径。三个配置的全部元素（含 `in_http` source）另经驱动/插件配置校验通过。若在有网络权限的机器上，可直接 `bundle exec ruby bin/fluentd -c gsb1109-62785/config/one_layer.conf` 并用两条 HTTP/文件流复现端到端运行。

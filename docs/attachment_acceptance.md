# 单附件验收入口（Attachment Acceptance）

`Net::IMAP::AttachmentAcceptance` 是放在 `Net::IMAP` 读取结果旁边的**单附件验收台账**，
面向“邮件附件仓已经存下同一封信的一批 IMAP FETCH 回包”这一场景。它不联网：
输入是已存的 FETCH 回包（原始响应文本、`Net::IMAP::FetchData`、或 JSON 批次），
输出是一张**按解码偏移可核**的覆盖记录、冲突清单和确已能入仓的片段。

实现：`lib/net/imap/attachment_acceptance.rb`
场景小样：`lib/net/imap/attachment_acceptance/scenario.rb`
测试：`test/net/imap/test_attachment_acceptance.rb`
命令行：`bin/attachment-acceptance`

## 偏移域

- `BODY[part]<offset>` 的偏移是**带折行的 Base64 原字节**偏移：`QUJD`、CRLF、`REVG`
  中 CRLF 占两个原字节位置（`Q U J D \r \n R E V G` = raw 0..9）。
- `BINARY[part]<offset>` 的偏移是**解码后正文**偏移（RFC 3516 语义）：
  `CDE` 从解码偏移 2 开始，覆盖 decoded 2..4。
- `BINARY.SIZE[part]` 只给出解码长度元数据，**不是字节证据**；`SIZE=6` 不代表 6 个字节都已读满。

## 来源四元组与隔离

每条证据的来源固定记录四项：

1. 邮箱 `mailbox`（SELECT 上下文，不在 FETCH 属性里）
2. `UIDVALIDITY`（SELECT 上下文）
3. `UID`（FETCH 的 `UID` 属性 / `UIDFetchData#uid`）
4. 实际部件路径 `part`（属性键 `BODY[..]` / `BINARY[..]` 方括号内的 section，如 `"2"`、`"1.2"`）

台账以四元组为 scope key，**只在四项完全相同的范围内拼接证据**。
相同 UID 与部件号、但 `UIDVALIDITY` 不同的回包进入另一个 scope，
绝不会填补前一封信的未证区域。

## Base64 锚点与切开的组

调用方为部件登记“已确认的 Base64 四字符起点”：

```ruby
acceptor.add_anchor(raw_offset: 0, decoded_offset: 0) # QUJD -> ABC @ decoded 0..2
acceptor.add_anchor(raw_offset: 6, decoded_offset: 3) # REVG -> DEF @ decoded 3..5
```

锚点窗口是 `raw_offset..raw_offset+3` 四个连续 Base64 字符（折行只出现在组间）。
窗口内每个字符可以来自不同回包的不同分片——例如第一份 BODY 只到 `QUJ`
（raw 0..2），后续分片 `BODY[2]<3>` 给 `D\r\n`（raw 3..5），
台账用相邻段证据把 `QUJ`+`D` 接成完整的 `QUJD` 量子并解码出 `ABC`。
四个字符未全部到位的量子不产生任何解码字节；**没有证据的偏移一律 `missing`，绝不拿零填充**。

## 覆盖状态、冲突与入仓片段

每个解码偏移的状态：

- `verified`：所有见证字节一致；记录全部证据与原始位置。
- `conflict`：同一偏移出现不同字节值（如重叠回包 `CDE` 与 `XDE` 在偏移 2 给出 `C`/`X`）。
  冲突记录保留每个候选值的全部 `Locator`：`packet_id`、`attribute`、
  `segment_offset`、`literal index`、`raw_offset`/`decoded_offset`、字节值与原文摘录，
  因此能回到仓里两份回包的原位置。
- `missing`：无证据。

`fragments` 是连续 `verified` 偏移构成的极大段；冲突与缺失都会切段。
每个片段带 `data`、`data_hex`、`sha256`、证据类型（`binary` / `body-base64`）
和涉及的 `packet_ids`，只有这些片段“确已能入仓”。

## 用法

命令行（离线小样，内含题目全部情节）：

```sh
bundle exec ruby bin/attachment-acceptance demo
# 文本记录打印到 stdout，JSON 记录写入 tmp/attachment_acceptance_coverage.json
bundle exec ruby bin/attachment-acceptance demo --json reports/coverage.json --format json
```

消费仓库存包 JSON（schema 见 `test/net/fixtures/attachment_acceptance/batch.json`，
每个 packet 用 `raw_response` 放原始 FETCH 线包，或用 `attrs` 放属性哈希）：

```sh
bundle exec ruby bin/attachment-acceptance ingest batch.json --format text
bundle exec ruby bin/attachment-acceptance ingest batch.json --out coverage.json
```

Ruby API（直接接 Net::IMAP 读取结果）：

```ruby
ledger = Net::IMAP::AttachmentAcceptance::Ledger.new
ledger.ingest_fetch_results(imap.fetch(uid, ["UID", "BODY[2]", "BINARY[2]", "BINARY.SIZE[2]"]),
                            mailbox: "INBOX", uidvalidity: 17)
# 或喂原始回包文本 / 批次哈希：
ledger.ingest_response_text(raw_fetch_response, mailbox: "INBOX", uidvalidity: 17,
                            packet_id: "p1", anchors: [{ raw_offset: 0, decoded_offset: 0 }])
ledger.ingest_batch_file("batch.json")

ledger.reports.each { |report| puts report.to_json }
report = ledger.report_for(mailbox: "INBOX", uidvalidity: 17, uid: 42, part: "2")
report.coverage(2).status   # :verified / :conflict / :missing
report.conflicts            # 冲突及两份回包的定位
report.fragments.map(&:data)
```

## 小样验收结论（`ABCDEF`）

scope `INBOX / UIDVALIDITY=17 / UID=42 / part=2` 的最终记录：

- decoded 0..1 = `AB`：由 `QUJD` 量子跨 `body-quj`(`QUJ`) 与 `body-d-fold`(`D\r\n`) 接齐后解码。
- decoded 2 = **冲突**：`C`（`binary-cde` 的 `CDE` 与 BODY `QUJD` 两边证据一致）
  对 `X`（重叠回包 `binary-xde-conflict` 的 `XDE`）；两份 BINARY 回包原位置均在冲突记录中。
- decoded 3..4 = `DE`：两份重叠 BINARY 回包一致见证。
- decoded 5 = `MISSING`：scope 17 内第二个编码组 `REVG` 未收齐；`BINARY.SIZE=6` 不补该字节。
- 可入仓片段：`[0..1] "AB"` 与 `[3..4] "DE"`。

scope `INBOX / UIDVALIDITY=73 / UID=42 / part=2`（另一条 UIDVALIDITY 的 `foreign-revg`
`BODY[2]<6> REVG`）独立得到 `[3..5] "DEF"`，不影响 scope 17 的缺失 F。

# 手册换版链接索引重索引判定报告

- 已上架管线：`index-pipeline-v1`（过滤时点 2026-11-30T09:30:00Z）
- 复跑管线：`index-pipeline-v2`（过滤时点 2026-12-07T00:40:00Z）
- 处理范围：仅 `reindex/config/selection.json` 中真实选中的 14 个文档节点（其中目录复制件 4 个归并到正文规范来源，不单独入仓）；本机 html-pipeline 过滤器复跑。

## 需要重索引的来源（3 条）

| 来源节点 | 手册 | 机制 | v1 生成链接 | v2 入仓链接 | 批准依据 |
| --- | --- | --- | --- | --- | --- |
| `kap-body-migrate` | `kap-deploy` | context-base-url | https://manual.gsb-example.test/kappa/editions/2025q4/deploy.html#migrate-base | https://manual.gsb-example.test/kappa/editions/2026q4/deploy.html#migrate-base | CTX-KAP-BASE-2026-001 |
| `kap-annot-fork` | `kap-deploy` | context-annotation-targets, annotation-fork | https://annot.gsb-example.test/kappa/fork-alpha.html | https://annot.gsb-example.test/kappa/fork-alpha.html<br>https://annot.gsb-example.test/kappa/fork-beta.html | CTX-KAP-ANNOT-TARGETS-2026-002, EDIT-KAP-FORK-2026-12-05 |
| `lam-shared-quorum` | `lam-runbook` | source-href-edit | https://shared.gsb-example.test/refs/quorum.html#status | https://manual.gsb-example.test/lambda/current/runbook.html#quorum-local | EDIT-LAM-SHARED-2026-12-05 |

## 判定为不变、无需重索引的来源（7 条）

- `kap-body-install`（`kap-deploy`，body-canonical）：`#install`
- `kap-body-restart`（`kap-deploy`，body-canonical）：`#restart`
- `kap-body-overview`（`kap-deploy`，body-canonical）：`#overview`
- `kap-shared-quorum`（`kap-deploy`，body-anchor）：`https://shared.gsb-example.test/refs/quorum.html#status`
- `kap-body-ports`（`kap-deploy`，body-anchor）：`https://ports.gsb-example.test/table`
- `lam-body-restart`（`lam-runbook`，body-canonical）：`#restart`
- `lam-body-health`（`lam-runbook`，body-anchor）：`https://manual.gsb-example.test/lambda/current/health.html#check`

## 真实同源双现：目录复制件归并

- 正文规范来源 `kap-body-install`（`kap-deploy`）归并目录复制件 `kap-toc-install`；目录址 `https://manual.gsb-example.test/kappa/editions/2025q4/deploy.html#install` 仅作出现记录，不单独入仓。
- 正文规范来源 `kap-body-migrate`（`kap-deploy`）归并目录复制件 `kap-toc-migrate`；目录址 `https://manual.gsb-example.test/kappa/editions/2025q4/deploy.html#migrate-base` 仅作出现记录，不单独入仓。
- 正文规范来源 `kap-body-restart`（`kap-deploy`）归并目录复制件 `kap-toc-restart`；目录址 `https://manual.gsb-example.test/kappa/editions/2025q4/deploy.html#restart` 仅作出现记录，不单独入仓。
- 正文规范来源 `lam-body-restart`（`lam-runbook`）归并目录复制件 `lam-toc-restart`；目录址 `https://manual.gsb-example.test/lambda/current/runbook.html#restart` 仅作出现记录，不单独入仓。

## 同 href 的不同来源：分别签收，不按 href 合并

v1 已上架索引中的同 href 签名组（按 href 字符串分组，记录各自来源签名，绝不按 href 合并记录）：
- `#restart`（文档内片段址，跨文档同串但目标随所属手册隔离） ← `kap-body-restart`@`kap-deploy`/`rcpt-v1-kap-body-restart-0`；`lam-body-restart`@`lam-runbook`/`rcpt-v1-lam-body-restart-0`
- `https://shared.gsb-example.test/refs/quorum.html#status`（绝对址同值，指向同一目标的两条不同来源） ← `kap-shared-quorum`@`kap-deploy`/`rcpt-v1-kap-shared-quorum-0`；`lam-shared-quorum`@`lam-runbook`/`rcpt-v1-lam-shared-quorum-0`

v2 复跑后的同 href 签名组：
- `#restart`（跨文档片段同名，仍分别签收） ← `kap-body-restart`@`kap-deploy`；`lam-body-restart`@`lam-runbook`

样例结论：`kap-shared-quorum` 与 `lam-shared-quorum` 是两条不同来源、各自持有回执；初始 href 相同只是碰撞。换版只改了 Lambda 一篇（`EDIT-LAM-SHARED-2026-12-05`），故只有 `lam-shared-quorum` 进入重索引，`kap-shared-quorum` 原回执继续有效。

## 跨文档同名显式 id

- 片段 `#restart` 在 2 篇文档出现：`kap-deploy`（kap-body-restart）、`lam-runbook`（lam-body-restart）；索引键含 `manual_id`，互不覆盖。

## 回条保真

- v1 回执台账 `state/receipts_v1.json` 与 `state/published_index.json` 为原过滤时点（2026-11-30T09:30:00Z）由 `index-pipeline-v1` 复跑产出的冻结记录，本次 v2 复跑不改写。
- 每条旧回执都带 `manual_id`、`doc_id`、`pipeline_id`、`html_pipeline_gem` 与 `filter_run_at`，仍可指回生成它的原手册与原过滤时点。
- 重索引来源的新回执（`out/receipts_v2.json`）通过同 `source_signature`/`receipt_id` 序号与旧回执衔接，旧回执保留为历史回条。

## 台账一致性

- 无批准依据的输出漂移：无
- 已批准但输出无差异：无

## 复跑方式

```bash
BUNDLE_GEMFILE=.gsb/Gemfile bundle exec ruby reindex/bin/reindex all
BUNDLE_GEMFILE=.gsb/Gemfile bundle exec ruby reindex/test/reindex_scenario_test.rb
```

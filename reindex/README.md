# 手册换版链接索引重索引（GSB1109-PERSONAL-62787）

搜索仓在手册换版后重做链接索引的可复现方案。所有链接都由工作区里的**真实本机 Ruby HTMLPipeline 3.2.4**（Selma 过滤器框架）复跑源 HTML 产生，再从管线输出中抽取入仓；不手算链接、不使用网络。

## 结论：需要重索引的来源（恰好 3 条）

| 来源节点 | 所属手册/档案 | 触发机制 | 重索引前 → 复跑后链接 | 批准依据 |
| --- | --- | --- | --- | --- |
| `kap-body-migrate` | `kap-deploy`（Kappa 部署档案） | 已批准正文基准切换，正文相对址重新解析；目录里过去复制的旧绝对址留旧并被归并 | `…/kappa/editions/2025q4/deploy.html#migrate-base` → `…/kappa/editions/2026q4/deploy.html#migrate-base` | `CTX-KAP-BASE-2026-001` |
| `kap-annot-fork` | `kap-deploy`（Kappa 部署档案） | 源编辑让同一内嵌标注来源沿分叉生成两条真实链接（原先是普通文本，经 `InlineAnnotationFilter` 才成链） | 1 条 `…/kappa/fork-alpha.html` → 2 条 `fork-alpha` + `fork-beta` | `EDIT-KAP-FORK-2026-12-05`、`CTX-KAP-ANNOT-TARGETS-2026-002` |
| `lam-shared-quorum` | `lam-runbook`（Lambda 运维档案） | 同 href 样例中只改 Lambda 这一篇：跨手册同值 href 改为本手册相对锚点 | `https://shared.gsb-example.test/refs/quorum.html#status` → `…/lambda/current/runbook.html#quorum-local` | `EDIT-LAM-SHARED-2026-12-05` |

其余 7 个正文选中来源输出指纹不变（含 `kap-shared-quorum`——它与 `lam-shared-quorum` 初始同 href，但本次未改，旧回执继续有效）；4 个目录复制节点（`kap-toc-install`、`kap-toc-migrate`、`kap-toc-restart`、`lam-toc-restart`）按“搜索仓只认原正文那笔”归并到正文规范节点，不单独入仓。

判定明细见 `out/reindex_plan.json`，中文报告见 `out/reindex_report.md`。

## 关键区分（题目要求的三个陷阱）

- **真实同源双现**：`nav.toc` 里的复制锚与正文规范锚按“同文档 + 目标身份（档案内路径 + fragment）”归并。即使目录复制件固化的是旧版绝对址（`2025q4`）而正文相对址已按新基准解析到 `2026q4`（`kap-toc-migrate` ↔ `kap-body-migrate`），仍判为同一来源的两次出现，只入正文那笔。
- **同 href 的不同来源**：`kap-shared-quorum` 与 `lam-shared-quorum` 在 v1 索引里 href 完全相同，但 `source_signature`/回执各自独立（`sig:kap-deploy:kap-shared-quorum:0` 与 `sig:lam-runbook:lam-shared-quorum:0`）。索引键是来源签名而非 href；换版只改 Lambda 一篇后，共享 href 只剩 Kappa 一笔签收，两条记录从未被合并。
- **跨文档同名显式 id**：两篇文档都有 `id="restart"`（`kap-body-restart` / `lam-body-restart`），索引键带 `manual_id`（`doc-kap-deploy` vs `doc-lam-runbook`），互不覆盖；`#restart` 同串在 v2 仍形成两个独立签名组。

## 回条保真

`state/published_index.json` 与 `state/receipts_v1.json` 是用 `index-pipeline-v1` 在固定原过滤时点 `2026-11-30T09:30:00Z` 复跑 `sources/v1` 的冻结台账；每条回执都带 `manual_id`、`doc_id`、`pipeline_id`、`html_pipeline_gem`、过滤器链与 `filter_run_at`，可指回生成它的原手册和原过滤时点。v2 复跑只写 `out/receipts_v2.json` 与新索引，不改写 v1 台账；v1 复跑是确定性的（测试会两次复跑比对一致）。

## 目录结构

- `config/archives.json`：两个档案的实际基准 URL（v1/v2）、手册与标注目标表。
- `config/selection.json`：本次真实选中的 14 个文档节点（4 个目录复制件 + 10 个正文/标注节点）；清单外锚点（页脚、未登记的 `kap-body-install-inline`）一律不入仓。
- `config/changes.json`：已批准上下文变化与源编辑台账。
- `config/pipelines.json`：两版管线画像（`index-pipeline-v1` 上架原管线 / `index-pipeline-v2` 换版复跑管线），过滤器链相同：仓库自带 `TableOfContentsFilter` + 本机 `LinkBaseFilter`（镜像 `AbsoluteSourceFilter` 的基准解析规则，只重写相对址、保留绝对/片段址）+ 本机 `InlineAnnotationFilter`（普通文本标注 → 1..N 条链接）。
- `sources/v1|v2/<archive>/*.html`：原过滤时点与换版后的源 HTML 快照；v1→v2 只有台账登记的两处编辑（Kappa 标注分叉、Lambda 同 href 改址），其余字节一致。
- `lib/reindex/`：配置、管线复跑、DOM 抽取与目标归并、索引/回执构建、差异规划与报告。
- `test/reindex_scenario_test.rb`：10 个测试 / 212 条断言，覆盖上述全部行为。
- `state/`：v1 冻结已上架索引与回执；`out/`：v2 真正入仓的 `link_index.json`、`receipts_v2.json`、`reindex_plan.json`、`reindex_report.md` 与两版管线输出 HTML。

## 复跑与验证

```bash
# 从工作区根目录（html-pipeline 仓库根）执行
BUNDLE_GEMFILE=.gsb/Gemfile bundle exec ruby reindex/bin/reindex all

# 场景断言（不依赖网络）
BUNDLE_GEMFILE=.gsb/Gemfile bundle exec ruby reindex/test/reindex_scenario_test.rb
```

环境使用 `.gsb/Gemfile`（`html-pipeline` 以 `path: ..` 指向本工作区快照，依赖装在 `.gems`）。

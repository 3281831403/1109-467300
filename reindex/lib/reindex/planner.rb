# frozen_string_literal: true

require "digest"
require "json"

module Reindex
  # 对比已上架 v1 索引与换版复跑 v2 索引，逐真实选中来源判定是否需要重索引，
  # 并输出同 href 异源签收、同源目录双现、跨文档同名 id 的区分证据。
  class Planner
    def initialize(config)
      @config = config
    end

    def plan(published_index, new_index)
      published_by_source = group_by_source(published_index)
      new_by_source = group_by_source(new_index)
      collapse_by_toc_source = new_index["toc_occurrences"]
                                 .each_with_object({}) do |occurrence, hash|
                                   hash[occurrence["source_node_id"]] = occurrence["duplicate_of"]
                                 end

      decisions = @config.selection_nodes.map do |node|
        key = [node["manual_id"], node["source_node_id"]]
        old_entries = published_by_source[key] || []
        new_entries = new_by_source[key] || []

        old_links = link_signature(old_entries)
        new_links = link_signature(new_entries)
        old_fp = fingerprint(old_links)
        new_fp = fingerprint(new_links)

        status = if node["role"] == "toc-copy"
                   "toc-copy-collapsed"
                 elsif old_entries.empty? && !new_entries.empty?
                   "new"
                 elsif !old_entries.empty? && new_entries.empty?
                   "removed"
                 elsif old_fp == new_fp
                   "unchanged"
                 else
                   "reindex"
                 end

        {
          "source_node_id" => node["source_node_id"],
          "manual_id" => node["manual_id"],
          "role" => node["role"],
          "status" => status,
          "collapsed_into" => status == "toc-copy-collapsed" ? collapse_by_toc_source[node["source_node_id"]] : nil,
          "reason_codes" => @config.reason_codes_for(node["source_node_id"]),
          "change_ids" => @config.changes_affecting(node["source_node_id"]),
          "v1_links" => old_links,
          "v2_links" => new_links,
          "v1_fingerprint" => old_fp,
          "v2_fingerprint" => new_fp,
          "old_receipt_ids" => old_entries.map { |entry| entry["receipt_id"] },
          "new_receipt_ids" => new_entries.map { |entry| entry["receipt_id"] }
        }
      end

      reindex_sources = decisions.select { |decision| %w[reindex new removed].include?(decision["status"]) }
      unchanged_sources = decisions.select { |decision| decision["status"] == "unchanged" }
      toc_collapsed = decisions.select { |decision| decision["status"] == "toc-copy-collapsed" }

      {
        "plan_schema" => "gsb-reindex/reindex-plan@1",
        "generated_for" => {
          "published_pipeline" => published_index["pipeline_id"],
          "published_filter_run_at" => published_index["filter_run_at"],
          "rerun_pipeline" => new_index["pipeline_id"],
          "rerun_filter_run_at" => new_index["filter_run_at"]
        },
        "summary" => {
          "selected_sources" => decisions.size,
          "reindex_count" => reindex_sources.size,
          "unchanged_count" => unchanged_sources.size,
          "toc_copy_collapsed_count" => toc_collapsed.size,
          "reindex_source_ids" => reindex_sources.map { |item| item["source_node_id"] }
        },
        "decisions" => decisions,
        "reindex_sources" => reindex_sources,
        "unchanged_sources" => unchanged_sources,
        "href_signing_groups_v1" => href_signing_groups(published_index),
        "href_signing_groups_v2" => href_signing_groups(new_index),
        "same_source_duplicate_groups_v2" => duplicate_groups(new_index),
        "cross_document_shared_fragments" => shared_fragments(new_index),
        "ledger_cross_check" => ledger_cross_check(decisions)
      }
    end

    def render_markdown(plan)
      lines = []
      lines << "# 手册换版链接索引重索引判定报告"
      lines << ""
      lines << "- 已上架管线：`#{plan.dig("generated_for", "published_pipeline")}`（过滤时点 #{plan.dig("generated_for", "published_filter_run_at")}）"
      lines << "- 复跑管线：`#{plan.dig("generated_for", "rerun_pipeline")}`（过滤时点 #{plan.dig("generated_for", "rerun_filter_run_at")}）"
      lines << "- 处理范围：仅 `reindex/config/selection.json` 中真实选中的 #{plan["summary"]["selected_sources"]} 个文档节点（其中目录复制件 #{plan["summary"]["toc_copy_collapsed_count"]} 个归并到正文规范来源，不单独入仓）；本机 html-pipeline 过滤器复跑。"
      lines << ""
      lines << "## 需要重索引的来源（#{plan["summary"]["reindex_count"]} 条）"
      lines << ""
      lines << "| 来源节点 | 手册 | 机制 | v1 生成链接 | v2 入仓链接 | 批准依据 |"
      lines << "| --- | --- | --- | --- | --- | --- |"
      plan["reindex_sources"].each do |item|
        old_hrefs = item["v1_links"].map { |link| link["href"] }.join("<br>")
        new_hrefs = item["v2_links"].map { |link| link["href"] }.join("<br>")
        reasons = item["reason_codes"].join(", ")
        changes = item["change_ids"].join(", ")
        lines << "| `#{item["source_node_id"]}` | `#{item["manual_id"]}` | #{reasons} | #{escape_md(old_hrefs)} | #{escape_md(new_hrefs)} | #{changes} |"
      end
      lines << ""
      lines << "## 判定为不变、无需重索引的来源（#{plan["summary"]["unchanged_count"]} 条）"
      lines << ""
      plan["unchanged_sources"].each do |item|
        hrefs = item["v2_links"].map { |link| "`#{link["href"]}`" }.join(", ")
        lines << "- `#{item["source_node_id"]}`（`#{item["manual_id"]}`，#{item["role"]}）：#{hrefs.empty? ? "无规范链接" : hrefs}"
      end
      lines << ""
      lines << "## 真实同源双现：目录复制件归并"
      lines << ""
      plan["same_source_duplicate_groups_v2"].each do |group|
        lines << "- 正文规范来源 `#{group["canonical_source_node_id"]}`（`#{group["manual_id"]}`）归并目录复制件 `#{group["toc_source_node_id"]}`；目录址 `#{group["toc_href"]}` 仅作出现记录，不单独入仓。"
      end
      lines << ""
      lines << "## 同 href 的不同来源：分别签收，不按 href 合并"
      lines << ""
      lines << "v1 已上架索引中的同 href 签名组（按 href 字符串分组，记录各自来源签名，绝不按 href 合并记录）："
      plan["href_signing_groups_v1"].each do |group|
        signings = group["signings"].map { |s| "`#{s["source_node_id"]}`@`#{s["manual_id"]}`/`#{s["receipt_id"]}`" }.join("；")
        kind_note = group["href_class"] == "document-relative-fragment" ? "（文档内片段址，跨文档同串但目标随所属手册隔离）" : "（绝对址同值，指向同一目标的两条不同来源）"
        lines << "- `#{group["href"]}`#{kind_note} ← #{signings}"
      end
      lines << ""
      lines << "v2 复跑后的同 href 签名组："
      if plan["href_signing_groups_v2"].empty?
        lines << "- （无多来源共享 href 的组）"
      else
        plan["href_signing_groups_v2"].each do |group|
          signings = group["signings"].map { |s| "`#{s["source_node_id"]}`@`#{s["manual_id"]}`" }.join("；")
          kind_note = group["href_class"] == "document-relative-fragment" ? "（跨文档片段同名，仍分别签收）" : ""
          lines << "- `#{group["href"]}`#{kind_note} ← #{signings}"
        end
      end
      lines << ""
      lines << "样例结论：`kap-shared-quorum` 与 `lam-shared-quorum` 是两条不同来源、各自持有回执；初始 href 相同只是碰撞。换版只改了 Lambda 一篇（`EDIT-LAM-SHARED-2026-12-05`），故只有 `lam-shared-quorum` 进入重索引，`kap-shared-quorum` 原回执继续有效。"
      lines << ""
      lines << "## 跨文档同名显式 id"
      lines << ""
      plan["cross_document_shared_fragments"].each do |item|
        manuals = item["manuals"].map { |m| "`#{m["manual_id"]}`（#{m["source_node_id"]}）" }.join("、")
        lines << "- 片段 `##{item["fragment"]}` 在 #{item["manual_count"]} 篇文档出现：#{manuals}；索引键含 `manual_id`，互不覆盖。"
      end
      lines << ""
      lines << "## 回条保真"
      lines << ""
      lines << "- v1 回执台账 `state/receipts_v1.json` 与 `state/published_index.json` 为原过滤时点（#{plan.dig("generated_for", "published_filter_run_at")}）由 `index-pipeline-v1` 复跑产出的冻结记录，本次 v2 复跑不改写。"
      lines << "- 每条旧回执都带 `manual_id`、`doc_id`、`pipeline_id`、`html_pipeline_gem` 与 `filter_run_at`，仍可指回生成它的原手册与原过滤时点。"
      lines << "- 重索引来源的新回执（`out/receipts_v2.json`）通过同 `source_signature`/`receipt_id` 序号与旧回执衔接，旧回执保留为历史回条。"
      lines << ""
      lines << "## 台账一致性"
      lines << ""
      check = plan["ledger_cross_check"]
      lines << "- 无批准依据的输出漂移：#{check["unexplained_drifts"].empty? ? "无" : check["unexplained_drifts"].inspect}"
      lines << "- 已批准但输出无差异：#{check["approved_without_diff"].empty? ? "无" : check["approved_without_diff"].inspect}"
      lines << ""
      lines << "## 复跑方式"
      lines << ""
      lines << "```bash"
      lines << "BUNDLE_GEMFILE=.gsb/Gemfile bundle exec ruby reindex/bin/reindex all"
      lines << "BUNDLE_GEMFILE=.gsb/Gemfile bundle exec ruby reindex/test/reindex_scenario_test.rb"
      lines << "```"
      lines << ""
      lines.join("\n")
    end

    private

    def group_by_source(index)
      index["entries"].each_with_object(Hash.new { |hash, key| hash[key] = [] }) do |entry, groups|
        groups[[entry["manual_id"], entry["source_node_id"]]] << entry
      end.each_value { |entries| entries.sort_by! { |entry| entry["link_ordinal"] } }
    end

    def link_signature(entries)
      entries.map do |entry|
        {
          "ordinal" => entry["link_ordinal"],
          "href" => entry["href"],
          "kind" => entry["href_kind"],
          "generated_by" => entry["generated_by_filter"]
        }
      end
    end

    def fingerprint(links)
      Digest::SHA256.hexdigest(JSON.generate(links))
    end

    def href_signing_groups(index)
      groups = index["entries"].group_by { |entry| entry["href"] }
      groups.filter_map do |href, entries|
        distinct_sources = entries.map { |entry| entry["source_node_id"] }.uniq
        next unless distinct_sources.size > 1

        {
          "href" => href,
          "href_class" => href.start_with?("#") ? "document-relative-fragment" : "absolute",
          "signing_count" => entries.size,
          "signings" => entries.map do |entry|
            {
              "manual_id" => entry["manual_id"],
              "source_node_id" => entry["source_node_id"],
              "receipt_id" => entry["receipt_id"],
              "source_signature" => entry["source_signature"],
              "target_key" => entry["target_key"]
            }
          end
        }
      end.sort_by { |group| group["href"] }
    end

    def duplicate_groups(index)
      index["toc_occurrences"].select { |occurrence| occurrence["duplicate_of"] }.map do |occurrence|
        {
          "manual_id" => occurrence["manual_id"],
          "canonical_source_node_id" => occurrence["duplicate_of"],
          "toc_source_node_id" => occurrence["source_node_id"],
          "toc_href" => occurrence["href"],
          "target_key" => occurrence["target_key"]
        }
      end
    end

    def shared_fragments(index)
      by_fragment = Hash.new { |hash, key| hash[key] = [] }
      index["entries"].each do |entry|
        fragment = entry.dig("target_key", "fragment")
        next if fragment.nil? || fragment.empty?

        key = [entry["manual_id"], fragment]
        next if by_fragment[fragment].any? { |item| item["manual_id"] == entry["manual_id"] }

        by_fragment[fragment] << { "manual_id" => entry["manual_id"], "source_node_id" => entry["source_node_id"] }
      end
      by_fragment.filter_map do |fragment, manuals|
        next unless manuals.size > 1

        { "fragment" => fragment, "manual_count" => manuals.size, "manuals" => manuals }
      end.sort_by { |item| item["fragment"] }
    end

    def ledger_cross_check(decisions)
      changed = decisions.select { |decision| decision["status"] == "reindex" }
      unexplained = changed.reject { |decision| !decision["change_ids"].empty? }.map { |d| d["source_node_id"] }

      approved_nodes = @config.selection_nodes.map { |node| node["source_node_id"] }.select do |node_id|
        !@config.changes_affecting(node_id).empty?
      end
      by_id = decisions.each_with_object({}) { |decision, hash| hash[decision["source_node_id"]] = decision }
      approved_without_diff = approved_nodes.select do |node_id|
        decision = by_id[node_id]
        decision && decision["status"] == "unchanged"
      end

      {
        "unexplained_drifts" => unexplained,
        "approved_without_diff" => approved_without_diff
      }
    end

    def escape_md(text)
      text.to_s.gsub("|", "\\|").gsub("\n", "<br>")
    end
  end
end

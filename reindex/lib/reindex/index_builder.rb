# frozen_string_literal: true

require "digest"
require "html_pipeline"

module Reindex
  # 把一次管线复跑的所有 ProcessedDocument 汇总成“真正会入仓”的链接索引，
  # 并为每条规范链接签发带回执（receipt）：回执永久记录生成它的原手册、
  # 管线版本、过滤时点与过滤器链。
  class IndexBuilder
    def self.gem_version
      HTMLPipeline::VERSION
    rescue NameError
      "3.2.4"
    end

    def initialize(config)
      @config = config
    end

    def build(profile, processed_documents)
      entries = []
      toc_occurrences = []

      processed_documents.each do |doc|
        doc.entries.each { |record| entries << build_entry(profile, record) }
        doc.toc_occurrences.each { |occurrence| toc_occurrences << stringify_occurrence(occurrence) }
      end

      {
        "index_schema" => "gsb-reindex/link-index@1",
        "repo" => "search-link-index",
        "pipeline_id" => profile["pipeline_id"],
        "pipeline_kind" => profile["kind"],
        "filter_run_at" => profile["filter_run_at"],
        "html_pipeline_gem" => "html-pipeline #{self.class.gem_version}",
        "entries" => entries,
        "toc_occurrences" => toc_occurrences
      }
    end

    def receipts(index)
      index["entries"].map { |entry| entry["receipt"] }
    end

    private

    def build_entry(profile, record)
      source_node_id = record[:source_node_id]
      ordinal = record[:link_ordinal]
      receipt_id = "rcpt-#{profile["pipeline_id"].sub("index-pipeline-", "")}-#{source_node_id}-#{ordinal}"
      signature = "sig:#{record[:manual_id]}:#{source_node_id}:#{ordinal}"

      receipt = {
        "receipt_id" => receipt_id,
        "source_signature" => signature,
        "archive_id" => record[:archive_id],
        "manual_id" => record[:manual_id],
        "doc_id" => record[:doc_id],
        "source_node_id" => source_node_id,
        "link_ordinal" => ordinal,
        "href" => record[:href],
        "issued_at" => profile["filter_run_at"],
        "filter_pipeline" => {
          "pipeline_id" => profile["pipeline_id"],
          "pipeline_kind" => profile["kind"],
          "html_pipeline_gem" => "html-pipeline #{self.class.gem_version}",
          "filters" => profile["filters"].map { |filter| filter["class"] },
          "filter_run_at" => profile["filter_run_at"]
        }
      }

      {
        "entry_id" => "idx-#{profile["pipeline_id"].sub("index-pipeline-", "")}-#{source_node_id}-#{ordinal}",
        "receipt_id" => receipt_id,
        "source_signature" => signature,
        "archive_id" => record[:archive_id],
        "manual_id" => record[:manual_id],
        "doc_id" => record[:doc_id],
        "source_node_id" => source_node_id,
        "source_role" => record[:selection_role],
        "link_ordinal" => ordinal,
        "href" => record[:href],
        "href_kind" => record[:href_kind],
        "generated_by_filter" => record[:generated_by_filter],
        "target_key" => stringify_target(record[:target_key]),
        "receipt" => receipt
      }
    end

    def stringify_target(target_key)
      target_key.transform_keys(&:to_s)
    end

    def stringify_occurrence(occurrence)
      occurrence.transform_keys(&:to_s).tap do |hash|
        hash["target_key"] = stringify_target(hash["target_key"] || {})
      end
    end
  end
end

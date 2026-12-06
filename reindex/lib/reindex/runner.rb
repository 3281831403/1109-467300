# frozen_string_literal: true

require "fileutils"
require "json"

require_relative "config"
require_relative "document_processor"
require_relative "index_builder"
require_relative "planner"

module Reindex
  # 编排两版管线复跑：
  #   reproduce —— 用 index-pipeline-v1 复跑 sources/v1，冻结已上架索引与回执；
  #   rerun     —— 用 index-pipeline-v2 复跑 sources/v2，产出真正入仓的新索引；
  #   plan      —— 对比两版，产出重索引计划与中文报告。
  class Runner
    ARTIFACTS = {
      published_index: "state/published_index.json",
      receipts_v1: "state/receipts_v1.json",
      link_index: "out/link_index.json",
      receipts_v2: "out/receipts_v2.json",
      plan: "out/reindex_plan.json",
      report: "out/reindex_report.md"
    }.freeze

    def initialize(root = nil)
      @config = Config.new(root)
      @processor = DocumentProcessor.new(@config)
      @builder = IndexBuilder.new(@config)
      @planner = Planner.new(@config)
    end

    attr_reader :config

    # 只计算不落盘，供测试与外部调用使用。
    def build_all
      v1_profile = @config.pipeline("index-pipeline-v1")
      v2_profile = @config.pipeline("index-pipeline-v2")

      v1_docs = run_documents(v1_profile)
      v2_docs = run_documents(v2_profile)

      published_index = @builder.build(v1_profile, v1_docs)
      new_index = @builder.build(v2_profile, v2_docs)
      plan = @planner.plan(published_index, new_index)
      report = @planner.render_markdown(plan)

      {
        v1_profile: v1_profile,
        v2_profile: v2_profile,
        v1_documents: v1_docs,
        v2_documents: v2_docs,
        published_index: published_index,
        new_index: new_index,
        plan: plan,
        report: report
      }
    end

    # 复跑 + 落盘全部产物。
    def run!
      result = build_all

      write_json(@config.state_dir.join("published_index.json"), result[:published_index])
      write_json(@config.state_dir.join("receipts_v1.json"), @builder.receipts(result[:published_index]))

      write_json(@config.out_dir.join("link_index.json"), result[:new_index])
      write_json(@config.out_dir.join("receipts_v2.json"), @builder.receipts(result[:new_index]))
      write_json(@config.out_dir.join("reindex_plan.json"), result[:plan])
      File.write(@config.out_dir.join("reindex_report.md"), result[:report])

      write_pipeline_html(result[:v1_documents], "v1")
      write_pipeline_html(result[:v2_documents], "v2")

      result
    end

    def artifact_path(key)
      @config.root.join(ARTIFACTS.fetch(key))
    end

    private

    def run_documents(profile)
      @config.selection_doc["selected_manuals"].map do |manual_id|
        @processor.process(manual_id, profile)
      end
    end

    def write_json(path, payload)
      FileUtils.mkdir_p(path.parent)
      File.write(path, JSON.pretty_generate(payload) + "\n")
    end

    def write_pipeline_html(documents, version)
      dir = @config.pipeline_html_dir(version)
      FileUtils.mkdir_p(dir)
      documents.each do |doc|
        File.write(dir.join("#{doc.manual_id}.html"), doc.output_html)
      end
    end
  end
end

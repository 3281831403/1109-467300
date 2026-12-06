# frozen_string_literal: true

require "json"
require "pathname"

module Reindex
  # 装载 reindex/config 下的全部场景输入：管线画像、档案基准、选中节点与变化台账。
  class Config
    SCHEMA_DIR = "config"

    def initialize(root = nil)
      @root = Pathname.new(root || File.expand_path("../..", __dir__))
      @config_dir = @root.join(SCHEMA_DIR)
      @archives_doc = load_json("archives.json")
      @selection_doc = load_json("selection.json")
      @changes_doc = load_json("changes.json")
      @pipelines_doc = load_json("pipelines.json")
    end

    attr_reader :root, :config_dir, :archives_doc, :selection_doc, :changes_doc, :pipelines_doc

    def workspace_root
      @root.parent
    end

    def archives
      @archives_doc["archives"]
    end

    def archive(archive_id)
      archives.find { |item| item["archive_id"] == archive_id } ||
        raise("unknown archive #{archive_id.inspect}")
    end

    # 返回 [archive, manual]
    def manual(manual_id)
      archives.each do |archive|
        manual = archive["manuals"].find { |item| item["manual_id"] == manual_id }
        return [archive, manual] if manual
      end
      raise("unknown manual #{manual_id.inspect}")
    end

    def pipeline(profile_id)
      pipelines_doc["pipelines"].find { |item| item["pipeline_id"] == profile_id } ||
        raise("unknown pipeline #{profile_id.inspect}")
    end

    def selection_nodes
      selection_doc["nodes"]
    end

    def selection_node(source_node_id)
      selection_nodes.find { |node| node["source_node_id"] == source_node_id }
    end

    def selected?(manual_id, source_node_id)
      node = selection_node(source_node_id)
      !node.nil? && node["manual_id"] == manual_id
    end

    def selected_node_ids(manual_id)
      selection_nodes.select { |node| node["manual_id"] == manual_id }.map { |node| node["source_node_id"] }
    end

    def context_changes
      changes_doc["approved_context_changes"]
    end

    def source_edits
      changes_doc["approved_source_edits"]
    end

    def changes_affecting(source_node_id)
      ids = []
      context_changes.each do |change|
        ids << change["change_id"] if Array(change["affected_sources"]).include?(source_node_id)
      end
      source_edits.each do |edit|
        ids << edit["edit_id"] if edit["source_node_id"] == source_node_id
      end
      ids
    end

    def reason_codes_for(source_node_id)
      codes = []
      context_changes.each do |change|
        next unless Array(change["affected_sources"]).include?(source_node_id)

        codes << case change["kind"]
                 when "context-base-url" then "context-base-url"
                 when "context-annotation-targets" then "context-annotation-targets"
                 else change["kind"]
                 end
      end
      source_edits.each do |edit|
        codes << edit["reindex_reason"] if edit["source_node_id"] == source_node_id
      end
      codes.uniq
    end

    def source_path(manual, version)
      rel = version == "v1" ? manual["source_rel_v1"] : manual["source_rel_v2"]
      @root.join(rel)
    end

    def state_dir
      @root.join("state")
    end

    def out_dir
      @root.join("out")
    end

    def pipeline_html_dir(version)
      out_dir.join("pipeline_html", version)
    end

    private

    def load_json(name)
      JSON.parse(@config_dir.join(name).read)
    end
  end
end

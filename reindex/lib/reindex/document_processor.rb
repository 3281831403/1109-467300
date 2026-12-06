# frozen_string_literal: true

require "digest"
require "uri"
require "nokogiri"
require "html_pipeline"
require "html_pipeline/node_filter/table_of_contents_filter"

require_relative "filters/link_base_filter"
require_relative "filters/inline_annotation_filter"

module Reindex
  # 对单篇手册用指定管线画像复跑真实 Ruby HTMLPipeline，
  # 并从“管线输出 HTML”中抽取链接记录、归并目录复制件。
  class DocumentProcessor
    FILTER_CLASSES = {
      "HTMLPipeline::NodeFilter::TableOfContentsFilter" => HTMLPipeline::NodeFilter::TableOfContentsFilter,
      "Reindex::Filters::LinkBaseFilter" => Reindex::Filters::LinkBaseFilter,
      "Reindex::Filters::InlineAnnotationFilter" => Reindex::Filters::InlineAnnotationFilter
    }.freeze

    ProcessedDocument = Struct.new(
      :manual_id, :doc_id, :archive_id, :pipeline_id, :filter_run_at,
      :output_html, :toc_result, :records, :entries, :toc_occurrences,
      :duplicate_groups, keyword_init: true
    )

    def initialize(config)
      @config = config
    end

    def process(manual_id, profile)
      archive, manual = @config.manual(manual_id)
      version = profile["context_version"]
      source_path = @config.source_path(manual, version)
      source_html = source_path.read

      pipeline = build_pipeline(profile)
      context = build_context(archive, manual, version)
      result = pipeline.call(source_html, context: context)
      output_html = result[:output].to_s

      records = extract_records(output_html, manual, archive, version)
      entries, toc_occurrences, duplicate_groups = canonicalize(records, manual)

      ProcessedDocument.new(
        manual_id: manual["manual_id"],
        doc_id: manual["doc_id"],
        archive_id: archive["archive_id"],
        pipeline_id: profile["pipeline_id"],
        filter_run_at: profile["filter_run_at"],
        output_html: output_html,
        toc_result: result[:toc] || [],
        records: records,
        entries: entries,
        toc_occurrences: toc_occurrences,
        duplicate_groups: duplicate_groups
      )
    end

    private

    def build_pipeline(profile)
      filters = profile["filters"].map do |spec|
        klass = FILTER_CLASSES.fetch(spec["class"]) do
          raise("unknown filter class #{spec["class"]} in #{profile["pipeline_id"]}")
        end
        klass.new(context: (spec["options"] || {}).transform_keys(&:to_sym))
      end
      HTMLPipeline.new(sanitization_config: nil, node_filters: filters)
    end

    def build_context(archive, manual, version)
      bases = archive["context_versions"].fetch(version)
      targets = archive["annotation_targets"].fetch(version, {})
      {
        archive_id: archive["archive_id"],
        manual_id: manual["manual_id"],
        doc_id: manual["doc_id"],
        context_version: version,
        link_base_url: bases["link_base_url"],
        link_subpage_url: bases["link_subpage_url"],
        annotation_targets: targets
      }
    end

    def extract_records(output_html, manual, archive, version)
      document = Nokogiri::HTML(output_html)
      records = []

      document.css("a[href]").each do |anchor|
        provenance = anchor["data-index-source"] || anchor["data-source-id"] ||
                     ancestor_source_id(anchor)
        next if provenance.nil?

        next unless @config.selected?(manual["manual_id"], provenance)

        selection_node = @config.selection_node(provenance)
        role = if anchor["data-role"] == "toc-copy" || selection_node["role"] == "toc-copy"
                 "toc-copy"
               else
                 "body"
               end

        href = anchor["href"].to_s
        ordinal = (anchor["data-link-ordinal"] || "0").to_i
        generated_by = anchor["class"].to_s.include?("inline-annotation-link") ?
                       "Reindex::Filters::InlineAnnotationFilter" : nil

        records << {
          manual_id: manual["manual_id"],
          doc_id: manual["doc_id"],
          archive_id: archive["archive_id"],
          source_node_id: provenance,
          selection_role: selection_node["role"],
          occurrence_role: role,
          link_ordinal: ordinal,
          href: href,
          href_kind: href_kind(href, generated_by),
          generated_by_filter: generated_by,
          target_key: target_key(href, manual, archive, version)
        }
      end

      records
    end

    def ancestor_source_id(anchor)
      ancestor = anchor.ancestors.find { |node| node.respond_to?(:[]) && node["data-source-id"] }
      ancestor&.[]("data-source-id")
    end

    def href_kind(href, generated_by)
      return "generated" if generated_by
      return "fragment" if href.start_with?("#")
      return "absolute" if href.start_with?("http://", "https://")
      "relative"
    end

    # 把管线输出里的 href 归一成跨版本可比较的目标身份：
    # { manual_id, path(档案内相对路径或 URI path), fragment }。
    # 档案各版本的基准前缀（含旧版绝对址里固化的旧前缀）都用于剥离，
    # 这样目录复制的旧绝对址仍能与正文相对址解析出的新址认作同一目标。
    def target_key(href, manual, archive, version)
      manual_id = manual["manual_id"]
      return { manual_id: manual_id, path: manual["canonical_path"], fragment: href[1..] } if href.start_with?("#")

      uri = URI.parse(href)
      fragment = uri.fragment

      if uri.scheme.nil?
        resolved = URI.join(archive["context_versions"][version]["link_subpage_url"], href).to_s
        uri = URI.parse(resolved)
      end

      path = strip_known_base_prefix(uri, archive) || uri.path.to_s
      { manual_id: manual_id, path: path, fragment: fragment }
    rescue URI::InvalidURIError
      { manual_id: manual_id, path: href, fragment: nil }
    end

    def strip_known_base_prefix(uri, archive)
      prefixes = archive["context_versions"].values
                   .flat_map { |bases| [bases["link_base_url"], bases["link_subpage_url"]] }
                   .compact.uniq
                   .sort_by(&:length).reverse
      absolute = uri.to_s
      prefixes.find do |prefix|
        next false unless absolute.start_with?(prefix)

        remainder = absolute[prefix.length..].to_s
        path_part = remainder.split("#", 2).first.to_s
        break path_part unless path_part.empty?
      end
    end

    # 目录复制件按目标身份归并到同文档正文规范节点；
    # 正文记录成为入仓条目（同一标注来源的多条生成链接各成一条）。
    def canonicalize(records, manual)
      groups = records.group_by { |record| record[:target_key] }

      canonical_source_by_key = {}
      groups.each_value do |group_records|
        body_record = group_records.find { |record| record[:occurrence_role] == "body" }
        canonical_source_by_key[group_records.first[:target_key]] = body_record&.dig(:source_node_id)
      end

      entries = []
      toc_occurrences = []
      duplicate_groups = []

      records.each do |record|
        if record[:occurrence_role] == "toc-copy"
          canonical_source = canonical_source_by_key[record[:target_key]]
          occurrence = record.merge(duplicate_of: canonical_source)
          toc_occurrences << occurrence
          duplicate_groups << {
            manual_id: record[:manual_id],
            canonical_source_node_id: canonical_source,
            toc_source_node_id: record[:source_node_id],
            toc_href: record[:href],
            target_key: record[:target_key]
          }
        else
          entries << record
        end
      end

      [entries, toc_occurrences, duplicate_groups]
    end
  end
end

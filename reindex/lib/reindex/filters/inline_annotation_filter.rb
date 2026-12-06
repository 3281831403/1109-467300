# frozen_string_literal: true

require "html_pipeline"

module Reindex
  module Filters
    # 本机内嵌标注过滤器：源 HTML 里的 <span data-inline-annotation
    # data-targets="key-a|key-b">〔标注：...〕</span> 原本只是普通文本说明，
    # 经本过滤器（运行在真实 Ruby HTMLPipeline + Selma 上）才生成一条或多条
    # 实际 <a> 链接。
    #
    # 一个标注节点可以携带多个 target key（换版编辑让同一来源分叉），
    # 生成的每条链接都回标 data-index-source，使索引层能把多条链接
    # 归因到同一个真实选中的文档节点。
    class InlineAnnotationFilter < HTMLPipeline::NodeFilter
      SELECTOR = Selma::Selector.new(match_element: "span[data-inline-annotation]")

      def selector
        SELECTOR
      end

      def handle_element(element)
        source_node_id = element["data-source-id"]
        target_keys = element["data-targets"].to_s.split("|").map(&:strip).reject(&:empty?)
        targets = context[:annotation_targets] || {}

        links_html = target_keys.filter_map.with_index do |key, ordinal|
          target = targets[key]
          next unless target

          href = target[:href] || target["href"]
          label = target[:label_zh] || target["label_zh"] || key
          origin_attr = source_node_id ? " data-index-source=\"#{source_node_id}\"" : ""
          %(<a class="inline-annotation-link" href="#{href}" data-link-ordinal="#{ordinal}"#{origin_attr}>#{label}</a>)
        end

        element.set_inner_content(links_html.join(' <span class="annotation-fork-sep">|</span> '), as: :html)
        result[:annotation_links] ||= []
        target_keys.each do |key|
          result[:annotation_links] << { source_node_id: source_node_id, target_key: key }
        end
      end
    end
  end
end

# frozen_string_literal: true

require "uri"
require "html_pipeline"

module Reindex
  module Filters
    # 本机链接基准过滤器：把正文里的相对 <a href> 按档案实际基准解析成绝对 URL。
    # 行为与仓库自带的 HTMLPipeline::NodeFilter::AbsoluteSourceFilter 对齐：
    #   - 已经是 http(s)/协议相对/片段/mailto 的地址原样保留（目录里过去复制的
    #     绝对址因此留旧，纯片段锚也不被改写）；
    #   - 以 "/" 开头的根相对址使用 context[:link_base_url]；
    #   - 其余相对址使用 context[:link_subpage_url]（正文所在页基准）。
    class LinkBaseFilter < HTMLPipeline::NodeFilter
      SELECTOR = Selma::Selector.new(match_element: "a[href]")

      def selector
        SELECTOR
      end

      def handle_element(element)
        href = element["href"]
        return if href.nil? || href.to_s.strip.empty?

        href = href.to_s.strip
        return if absolute_or_special?(href)

        base = if href.start_with?("/")
          link_base_url
        else
          link_subpage_url
        end

        element["href"] = URI.join(base, href).to_s
      end

      private

      def absolute_or_special?(href)
        href.start_with?("http://", "https://", "//", "#", "mailto:", "tel:", "data:")
      end

      def link_base_url
        context[:link_base_url] || raise("Missing context :link_base_url for #{self.class.name}")
      end

      def link_subpage_url
        context[:link_subpage_url] || raise("Missing context :link_subpage_url for #{self.class.name}")
      end
    end
  end
end

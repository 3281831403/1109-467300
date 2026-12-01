module Roo
  module Xls
    # The archive intake gateway (入仓口).
    #
    # Responsibilities:
    # * register source originals (源原件号 -> one physical .xls workbook),
    # * register and switch versioned char tables (字表换版),
    # * resolve display names against the CURRENT table and report every
    #   candidate's real physical page number when names collide,
    # * issue SheetReferences that permanently pin
    #   (source original, physical page, char-table version).
    #
    # Switching the current table never rewrites already issued references.
    class Intake
      attr_reader :sources, :char_tables, :current_table, :references

      def initialize(char_tables: [], current_table: nil)
        @sources = {}
        @char_tables = {}
        @references = []
        @reference_sequence = 0

        Array(char_tables).each { |table| register_char_table(table) }
        switch_table(current_table) if current_table
      end

      # Registers a source original workbook. +workbook+ is a .xls path or an
      # already open Roo::Excel instance.
      def register_source(source_id, workbook, options = {})
        source = Source.new(source_id, workbook, options)
        @sources[source.source_id] = source
        source
      end
      alias add_source register_source
      alias register_workbook register_source
      alias register_original register_source

      def source(source_id)
        @sources.fetch(source_id.to_s) { raise SourceNotFound, source_id }
      end
      alias source_original source

      def sources_list
        @sources.values
      end
      alias originals sources_list

      # Registers an immutable char-table version. The first registered table
      # becomes the current table unless another is selected explicitly.
      def register_char_table(table)
        table = coerce_char_table(table)
        if @char_tables.key?(table.version)
          raise DuplicateCharTable.new(table.version)
        end

        @char_tables[table.version] = table
        @current_table ||= table
        table
      end
      alias add_char_table register_char_table
      alias register_table register_char_table
      alias add_table register_char_table

      def char_table(version)
        @char_tables.fetch(version.to_s) do
          raise UnknownCharTable.new(version, @char_tables.keys)
        end
      end
      alias table char_table
      alias character_table char_table

      # Switches the active char-table version; only future claims are affected.
      def switch_table(version)
        @current_table = char_table(version)
        @current_table
      end
      alias use_char_table switch_table
      alias use_table switch_table
      alias activate_table switch_table

      def current_table=(version)
        switch_table(version)
      end

      def current_table_version
        @current_table&.version
      end
      alias current_version current_table_version

      # All catalog pages in source registration order and physical page order.
      def pages
        @sources.values.flat_map do |source|
          1.upto(source.page_count).map do |page_no|
            Page.new(
              source_id: source.source_id,
              page_no: page_no,
              raw_name: source.raw_name_at(page_no)
            )
          end
        end
      end

      # Returns every page whose display name under +table+ equals +name+.
      # Each candidate carries its actual physical page number.
      def candidates(name, table: @current_table)
        raise ArchiveError, '入仓口尚未登记任何字表' if table.nil?

        wanted = name.to_s
        pages.map { |page| page.candidate(table) }
             .select { |candidate| candidate.display_name == wanted }
      end
      alias resolve_candidates candidates
      alias pages_by_display_name candidates
      alias find_candidates candidates

      # Resolves a display name to exactly one candidate.
      # * no match  -> PageNotFound
      # * several   -> AmbiguousPageName with all candidates and page numbers
      def resolve(name, source_id: nil, table: @current_table)
        matches = candidates(name, table: table)
        matches = matches.select { |candidate| candidate.source_id == source_id.to_s } if source_id

        return matches.first if matches.size == 1

        if matches.empty?
          raise PageNotFound.new(name, table.version)
        end

        raise AmbiguousPageName.new(name, table.version, matches)
      end

      # Claims a page and returns a pinned SheetReference.
      #
      # Accepted forms:
      #   claim('Z表')                              # by current display name
      #   claim('Z表', source_id: 'YJ-1')           # name within one source
      #   claim(2)                                  # bare integer = 1-based physical page
      #   claim(page_candidate)                     # a candidate from candidates/resolve
      #   claim(source_id: 'YJ-1', page_no: 2)      # by physical page number
      #   claim(source_id: 'YJ-1', index: 1)        # by 0-based physical index
      def claim(query = nil, source_id: nil, page_no: nil,
                physical_page: nil, index: nil, table: nil)
        active_table = table || @current_table
        raise ArchiveError, '入仓口尚未登记字表，无法领取页' if active_table.nil?

        reference =
          case query
          when Page, PageCandidate
            issue_candidate(query, active_table)
          when String
            issue_by_name(query, source_id, active_table)
          when Integer
            issue_physical(source_id, page_no || query, physical_page, index, active_table)
          when nil
            issue_physical(source_id, page_no, physical_page, index, active_table)
          else
            raise ArgumentError,
                  "无法识别的领取请求 #{query.inspect}：请使用显示名、" \
                  '页候选或物理页号'
          end

        @references << reference
        reference
      end

      # Claims by display name under the current (or given) table version.
      def claim_by_name(name, source_id: nil, table: nil)
        claim(name, source_id: source_id, table: table)
      end

      # Claims by the 1-based physical page number registered in the workbook.
      def claim_physical(source_id: nil, page_no: nil, physical_page: nil, index: nil, table: nil)
        claim(nil, source_id: source_id, page_no: page_no,
              physical_page: physical_page, index: index, table: table)
      end

      # Claims a specific candidate (typically chosen from an ambiguity list).
      def claim_candidate(candidate, table: nil)
        claim(candidate, table: table)
      end

      def references_list
        @references.dup
      end
      alias claims references_list

      private

      def coerce_char_table(spec)
        return spec if spec.is_a?(CharTable)

        if spec.is_a?(Hash)
          version = spec[:version] || spec[:id] || spec['version'] || spec['id']
          raise ArgumentError, '字表 Hash 规格必须包含 :version' unless version

          mappings = spec[:mappings] || spec[:mapping] || spec['mappings'] || {}
          return CharTable.new(
            version,
            mappings,
            interpreter: spec[:interpreter],
            drop_unmapped: spec.fetch(:drop_unmapped, false),
            label: spec[:label]
          )
        end

        raise ArgumentError, "不支持的字表规格：#{spec.inspect}"
      end

      def issue_by_name(name, source_id, table)
        candidate = resolve(name, source_id: source_id, table: table)
        issue_candidate(candidate, table)
      end

      def issue_candidate(candidate, table)
        issue_page(candidate.source_id, candidate.page_no, table)
      end

      def issue_physical(source_id, page_no, physical_page, index, table)
        resolved_page_no = resolve_page_no(page_no || physical_page, index)
        resolved_source = resolve_source(source_id)
        issue_page(resolved_source.source_id, resolved_page_no, table)
      end

      def resolve_page_no(page_no, index)
        if !page_no.nil?
          number = Integer(page_no)
          raise ArgumentError, '物理页号必须从 1 开始' if number < 1

          number
        elsif !index.nil?
          number = Integer(index)
          raise ArgumentError, '0 基页索引不能为负数' if number.negative?

          number + 1
        else
          raise ArgumentError,
                '领取物理页需要 page_no（1 基物理序号）或 index（0 基索引）'
        end
      end

      def resolve_source(source_id)
        return @sources.values.first if source_id.nil?

        source(source_id)
      end

      def issue_page(source_id, page_no, table)
        source = source(source_id)
        unless source.valid_page_no?(page_no)
          raise ArgumentError,
                "源原件 #{source_id} 按原工作簿登记了 #{source.page_count} 页，" \
                "物理第 #{page_no} 页不存在"
        end

        @reference_sequence += 1
        SheetReference.new(
          source: source,
          page_no: page_no,
          char_table: table,
          reference_id: format('REF-%04d', @reference_sequence)
        )
      end
    end

    # Domain-friendly aliases for the intake gateway.
    ArchiveIntake = Intake
    SheetRegistry = Intake
  end
end

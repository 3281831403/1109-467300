module Roo
  module Xls
    # A registered source original (源原件号): one physical .xls workbook.
    #
    # The raw workbook is parsed once through a single Roo::Excel instance and
    # shared by every reference claimed from this source. Character-table
    # versioning is a thin interpretation layer over the raw values, so there is
    # no need to keep a separate parsed workbook per char-table version.
    #
    # Roo caches sheet names in +@sheets+ and buckets read cells by the sheet
    # query key passed to +cell+. Its integer sheet path is also inconsistent
    # (validation is 0-based while +sheet_no+ subtracts one). Therefore this
    # class always queries Roo with the canonical raw worksheet name, which
    # +sheet_no+ resolves by exact name match, and never passes a display name
    # or an integer page index.
    class Source
      attr_reader :source_id, :path, :options

      # @param source_id [String] the archive's source original number (源原件号)
      # @param workbook [String, Roo::Excel] .xls path, or an open Roo::Excel
      # @param options [Hash] options forwarded to Roo::Excel.new for path inputs
      def initialize(source_id, workbook, options = {})
        @source_id = source_id.to_s
        @options = options.dup
        if workbook.respond_to?(:sheets) && workbook.respond_to?(:cell)
          @roo = workbook
          @path = nil
        else
          @path = workbook.to_s
          @roo = nil
        end
      end

      def roo
        @roo ||= ::Roo::Excel.new(@path, @options)
      end

      # Raw worksheet names in physical workbook order (Roo's cached originals).
      def raw_sheet_names
        roo.sheets
      end

      def page_count
        raw_sheet_names.size
      end

      def valid_page_no?(page_no)
        page_no.is_a?(Integer) && page_no >= 1 && page_no <= page_count
      end

      # Canonical raw sheet name for the 1-based physical page number.
      def raw_name_at(page_no)
        raw_sheet_names.fetch(page_no - 1) do
          raise ArgumentError,
                "源原件 #{source_id} 按原工作簿登记了 #{page_count} 页，" \
                "物理第 #{page_no} 页不存在"
        end
      end

      # Reads the raw cell value at the original logical coordinate. Numeric
      # cells stay numeric; string cells keep their raw text for the pinned
      # CharTable to interpret.
      def raw_cell(page_no, row, column)
        roo.cell(row, column, raw_name_at(page_no))
      end

      def close
        roo.close if @roo.respond_to?(:close)
        @roo = nil
        nil
      end
    end
  end
end

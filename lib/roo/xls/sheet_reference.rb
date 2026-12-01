module Roo
  module Xls
    # A data-fetching reference (取数引用) issued by the Intake when a page is
    # claimed. The claim fixes three things together for the lifetime of the
    # reference:
    #
    # * the source original number (源原件号),
    # * the 1-based physical page sequence in that workbook (物理页),
    # * the char-table version active at claim time (字表版).
    #
    # A later char-table switch only affects newly claimed references. Every
    # cell read through this reference -- including cells never read before
    # the switch -- is interpreted with the pinned table, while numeric values
    # and original logical coordinates pass through unchanged.
    class SheetReference
      attr_reader :reference_id, :source, :page_no, :char_table, :issued_at

      def initialize(source:, page_no:, char_table:, reference_id: nil, issued_at: nil)
        unless source.respond_to?(:valid_page_no?) && source.valid_page_no?(page_no)
          raise ArgumentError,
                "物理页号 #{page_no.inspect} 不在源原件 #{source.source_id.inspect} 中"
        end

        @reference_id = reference_id
        @source = source
        @page_no = page_no.to_i
        @char_table = char_table
        @issued_at = issued_at
      end

      def source_id
        source.source_id
      end

      # 1-based physical sequence registered by the original workbook.
      def physical_page
        page_no
      end
      alias page_number physical_page

      # 0-based index into the workbook's worksheet array.
      def physical_index
        page_no - 1
      end

      def table_version
        char_table.version
      end
      alias char_table_version table_version

      # The fixed triple: 物理页 + 字表版 + 源原件号.
      def binding
        {
          source_id: source_id,
          physical_page: page_no,
          char_table_version: table_version
        }
      end
      alias fixed_binding binding
      alias registration binding

      # Raw worksheet name as stored in the original workbook.
      def raw_name
        source.raw_name_at(page_no)
      end
      alias raw_sheet_name raw_name

      # Display name under the pinned char-table version (a stable snapshot,
      # since registered tables are immutable).
      def display_name
        char_table.interpret(raw_name)
      end
      alias sheet_name display_name

      # Reads a cell at its original logical coordinate and interprets string
      # values with the pinned char table.
      #
      # Accepts +cell("B2")+, +cell("B", 2)+, +cell(2, "B")+ or +cell(2, 2)+.
      def cell(*arguments)
        row, column = Coordinates.normalize_arguments(arguments)
        interpret_value(source.raw_cell(page_no, row, column))
      end

      alias [] cell
      alias read cell
      alias at cell

      # Reads the raw cell value without char-table interpretation.
      def raw_cell(*arguments)
        row, column = Coordinates.normalize_arguments(arguments)
        source.raw_cell(page_no, row, column)
      end

      # Applies the pinned table to a raw value; numbers, dates and other
      # non-string values are returned untouched.
      def interpret_value(value)
        value.is_a?(String) ? char_table.interpret(value) : value
      end

      def to_h
        {
          reference_id: reference_id,
          **binding,
          raw_name: raw_name,
          display_name: display_name
        }
      end

      def inspect
        triples = binding.map { |key, value| "#{key}=#{value.inspect}" }.join(' ')
        "#<Roo::Xls::SheetReference #{triples} display_name=#{display_name.inspect}>"
      end
    end

    # Backwards-friendly alias for callers that prefer the domain term.
    PageReference = SheetReference
    DataReference = SheetReference
  end
end

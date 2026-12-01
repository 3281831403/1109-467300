module Roo
  module Xls
    # Immutable catalog entry for one physical page of one source original.
    # +page_no+ is the 1-based physical sequence registered in the original
    # workbook (the order of worksheets in the .xls), independent of any
    # character-table display name.
    Page = Struct.new(:source_id, :page_no, :raw_name, keyword_init: true) do
      def physical_index
        page_no - 1
      end

      def display_name(char_table)
        char_table.interpret(raw_name)
      end

      def candidate(char_table)
        PageCandidate.new(
          source_id: source_id,
          page_no: page_no,
          physical_index: physical_index,
          raw_name: raw_name,
          display_name: display_name(char_table),
          table_version: char_table.version
        )
      end
    end

    # A display-name match annotated with the real physical page number and the
    # char-table version under which the display name was computed.
    PageCandidate = Struct.new(
      :source_id,
      :page_no,
      :physical_index,
      :raw_name,
      :display_name,
      :table_version,
      keyword_init: true
    ) do
      def choice_label
        "源原件 #{source_id} / 物理第 #{page_no} 页"
      end

      def inspect
        "#<Roo::Xls::PageCandidate #{choice_label} " \
          "display_name=#{display_name.inspect} table=#{table_version.inspect}>"
      end
    end
  end
end

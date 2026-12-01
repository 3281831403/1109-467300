# frozen_string_literal: true

require 'nokogiri'

module Creek
  class CacheAudit
    # Read-only picture of every formula cell and stored cell value in a
    # workbook. It parses the worksheet XML directly through Creek's zip
    # access, so no spreadsheet application is involved.
    class Snapshot
      Cell = Struct.new(:ref, :type, :value, :formula, :formula_kind,
                        :shared_si, keyword_init: true) do
        def formula?
          !formula_kind.nil?
        end
      end

      attr_reader :book, :sheet_names

      def initialize(book)
        @book = book
        @cells_by_sheet = {}
        @sheet_names = book.sheets.map(&:name)
        book.sheets.each { |sheet| load_sheet(sheet) }
      end

      def cells(sheet_name)
        @cells_by_sheet.fetch(sheet_name, {})
      end

      def cell(sheet_name, ref)
        cells(sheet_name)[ref]
      end

      def sheet_exists?(sheet_name)
        @cells_by_sheet.key?(sheet_name)
      end

      private

      def load_sheet(sheet)
        path = worksheet_path(sheet)
        @cells_by_sheet[sheet.name] = {}
        return unless @book.files.file.exist?(path)

        document = Nokogiri::XML::Document.parse(@book.files.file.open(path))
        document.remove_namespaces!
        shared_masters = {}

        document.css('sheetData > row > c').each do |node|
          cell = build_cell(node, shared_masters)
          @cells_by_sheet[sheet.name][cell.ref] = cell if cell
        end
      end

      def worksheet_path(sheet)
        target = sheet.sheetfile
        if target.start_with?('/xl/', 'xl/')
          target.delete_prefix('/')
        else
          "xl/#{target}"
        end
      end

      def build_cell(node, shared_masters)
        ref = node.attribute('r')&.value
        return unless ref

        formula_node = node.css('f').first
        kind, formula, shared_si =
          formula_attributes(formula_node, ref, shared_masters)

        Cell.new(
          ref: ref,
          type: node.attribute('t')&.value,
          value: stored_value(node),
          formula: formula,
          formula_kind: kind,
          shared_si: shared_si
        )
      end

      def formula_attributes(node, ref, shared_masters)
        return [nil, nil, nil] if node.nil?

        formula_type = node.attribute('t')&.value
        shared_si = node.attribute('si')&.value
        text = node.text&.strip

        case formula_type
        when 'shared'
          shared_formula_attributes(text, ref, shared_si, shared_masters)
        when 'array'
          [:array, text, shared_si]
        when 'dataTable'
          [:data_table, text, shared_si]
        else
          [:normal, text, shared_si]
        end
      end

      def shared_formula_attributes(text, ref, shared_si, shared_masters)
        if text && !text.empty?
          shared_masters[shared_si] = { formula: text, ref: ref }
          [:shared_master, text, shared_si]
        else
          master = shared_masters[shared_si]
          return [:shared_member, nil, shared_si] unless master

          translated = Creek::Formula::Translator.translate(
            master[:formula],
            column_delta(master[:ref], ref),
            row_delta(master[:ref], ref)
          )
          [:shared_member, translated, shared_si]
        end
      rescue Creek::Formula::Parser::UnsupportedFormula
        [:shared_member, nil, shared_si]
      end

      def stored_value(node)
        value_node = node.css('v').first
        value_node&.text
      end

      def column_delta(master_ref, member_ref)
        Creek::Formula::Translator.column_index(column_of(member_ref)) -
          Creek::Formula::Translator.column_index(column_of(master_ref))
      end

      def row_delta(master_ref, member_ref)
        row_of(member_ref) - row_of(master_ref)
      end

      def column_of(ref)
        ref[/[A-Za-z]+/].upcase
      end

      def row_of(ref)
        ref[/[0-9]+/].to_i
      end
    end
  end
end

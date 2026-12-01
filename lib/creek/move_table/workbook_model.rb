# frozen_string_literal: true

require 'nokogiri'
require_relative 'cell_ref'
require_relative 'validation_rule'

module Creek
  module MoveTable
    DefinedName = Struct.new(:name, :formula, :scope_sheet, :scope_index, keyword_init: true) do
      def local?
        !scope_sheet.nil?
      end
    end

    # Read-only view of the original XLSX: sheet values come from Creek (the
    # streaming parser), while defined names and data-validation rules are
    # read from the OOXML parts Creek does not model. The file is never
    # opened for writing.
    class WorkbookModel
      attr_reader :path, :book, :sheet_entries, :defined_names, :rules, :values

      def self.open(path)
        book = Creek::Book.new(path)
        new(path, book)
      rescue StandardError
        book&.close
        raise
      end

      def initialize(path, book)
        @path = path
        @book = book
        @sheet_entries = parse_sheet_entries
        @defined_names = parse_defined_names
        @rules = parse_validations
        @values = load_creek_values
      end

      def close
        @book.close
      rescue StandardError
        nil
      end

      def sheet_names
        @sheet_entries.map { |entry| entry[:name] }
      end

      def sheet_index(name)
        @sheet_entries.index { |entry| entry[:name] == name }
      end

      # Sheet-scoped (表内) names shadow workbook-global names on the sheet
      # whose validation is being evaluated.
      def defined_name(name, context_sheet = nil)
        if context_sheet
          local = @defined_names.find { |dn| dn.name == name && dn.scope_sheet == context_sheet }
          return local if local
        end
        @defined_names.find { |dn| dn.name == name && dn.scope_sheet.nil? }
      end

      def rules_for(sheet_name)
        @rules.select { |rule| rule.sheet_name == sheet_name }
      end

      def all_rule_cells
        @rules.flat_map { |rule| rule.target_cells.map { |ref| [rule.sheet_name, ref] } }
      end

      # Original stored value of a cell, keyed by sheet name and A1 ref.
      def value(sheet_name, ref)
        reference = ref.is_a?(CellRef::Reference) ? ref : CellRef.parse_reference(ref.to_s)
        key = reference ? reference.key : ref.to_s
        @values.dig(sheet_name, key)
      end

      private

      def read_xml(entry)
        Nokogiri::XML::Document.parse(@book.files.read(entry))
      rescue Zip::Error, Errno::ENOENT
        nil
      end

      def parse_sheet_entries
        workbook_xml = read_xml('xl/workbook.xml')
        rels_xml = read_xml('xl/_rels/workbook.xml.rels')
        rid_targets = {}
        rels_xml&.css('Relationship')&.each do |rel|
          rid_targets[rel['Id']] = rel['Target']
        end

        entries = []
        workbook_xml&.css('sheet')&.each_with_index do |sheet_node, index|
          rid = sheet_node['r:id']
          target = rid_targets[rid]
          entries << {
            name: sheet_node['name'],
            rid: rid,
            target: target,
            path: resolve_part_path(target),
            index: index
          }
        end
        entries
      end

      def resolve_part_path(target)
        return nil if target.nil?
        if target.start_with?('/')
          target.delete_prefix('/')
        elsif target.start_with?('xl/')
          target
        else
          "xl/#{target}"
        end
      end

      def parse_defined_names
        workbook_xml = read_xml('xl/workbook.xml')
        names = []
        workbook_xml&.css('definedName')&.each do |node|
          local_index = node['localSheetId']
          scope_sheet = if local_index.nil?
                          nil
                        else
                          entry = @sheet_entries[local_index.to_i]
                          entry ? entry[:name] : nil
                        end
          names << DefinedName.new(
            name: node['name'],
            formula: node.text.to_s.strip,
            scope_sheet: scope_sheet,
            scope_index: local_index&.to_i
          )
        end
        names
      end

      def parse_validations
        rules = []
        @sheet_entries.each do |entry|
          next if entry[:path].nil?
          xml = read_xml(entry[:path])
          next unless xml

          xml.xpath('//*[local-name()="dataValidation"]').each do |node|
            next unless node['type'].nil? || node['type'] == 'list'

            formula_node = node.xpath('*[local-name()="formula1"]').first
            formula = formula_node ? formula_node.text.to_s : ''
            next if formula.strip.empty?

            rules << ValidationRule.new(
              sheet_name: entry[:name],
              sqref: node['sqref'] || '',
              formula1: formula
            )
          end
        end
        rules
      end

      def load_creek_values
        matrix = Hash.new { |hash, key| hash[key] = {} }
        @book.sheets.each do |sheet|
          sheet.rows.each do |row|
            row.each do |cell_id, cell_value|
              next if cell_id.nil?
              matrix[sheet.name][cell_id.to_s] = cell_value
            end
          end
        end
        matrix
      end
    end
  end
end

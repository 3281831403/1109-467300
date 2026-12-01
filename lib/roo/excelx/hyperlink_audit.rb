# frozen_string_literal: true

require 'roo/excelx/cell_range'
require 'roo/excelx/hyperlink_declaration'
require 'roo/excelx/hyperlink_window'

module Roo
  class Excelx
    # Audits the range hyperlink declarations of one worksheet.
    #
    # The audit keeps every <hyperlink> declaration with its original document
    # position and resolves r:id values only against that worksheet's own
    # relationship file. It answers:
    #
    #   * which declaration actually governs a cell (last resolvable covering
    #     declaration, matching Roo's historical single-cell read);
    #   * every declaration passing through a cell (the provenance trail);
    #   * how many cells each declaration actually covers inside a window
    #     (net of later overrides);
    #   * which declarations have expired/missing relationships and must be
    #     reported separately rather than treated as coverage.
    class HyperlinkAudit
      attr_reader :sheet_name, :declarations

      def initialize(source = nil, sheet = nil, sheet_name: nil, **options)
        if source.is_a?(::Array)
          @sheet_name = sheet_name || (sheet if sheet.is_a?(::String))
          @declarations = normalize_declarations(source, @sheet_name)
        elsif source.is_a?(::String)
          workbook = Roo::Excelx.new(source, **options)
          setup_from_sheet(workbook.sheet_for(sheet))
        elsif source.respond_to?(:sheet_for)
          setup_from_sheet(source.sheet_for(sheet))
        elsif source.respond_to?(:hyperlink_declarations)
          setup_from_sheet(source)
        else
          raise ArgumentError,
                'HyperlinkAudit requires a Roo::Excelx workbook, a Sheet, a path or an array of declarations'
        end
      end

      # Builds an audit from a Roo::Excelx workbook and a sheet name/index.
      def self.for_workbook(workbook, sheet = nil)
        new(workbook, sheet)
      end

      private

      def setup_from_sheet(sheet_object)
        @sheet_name = sheet_object.name
        @declarations = sheet_object.hyperlink_declarations
      end

      def normalize_declarations(declarations, sheet_name)
        declarations.each_with_index.map do |declaration, position|
          if declaration.is_a?(HyperlinkDeclaration)
            declaration
          else
            attributes = declaration.respond_to?(:to_h) ? declaration.to_h : declaration
            HyperlinkDeclaration.new(
              index: attributes[:index] || attributes['index'] || position + 1,
              ref: attributes[:ref] || attributes['ref'],
              rid: attributes[:rid] || attributes['rid'] || attributes[:id] || attributes['id'],
              location: attributes[:location] || attributes['location'],
              display: attributes[:display] || attributes['display'],
              relationship: attributes[:relationship] || attributes['relationship'],
              sheet_name: sheet_name || attributes[:sheet] || attributes['sheet_name']
            )
          end
        end
      end

      public

      def valid_declarations
        @valid_declarations ||= @declarations.select(&:resolved?)
      end

      # Declarations whose relationship cannot be found in this sheet's rels.
      # They retain their original index/ref/rid and are never valid coverage.
      def broken_declarations
        @broken_declarations ||= @declarations.reject(&:resolved?)
      end

      alias unresolved_declarations broken_declarations
      alias expired_declarations broken_declarations
      alias missing_relationship_declarations broken_declarations

      def declaration_at_position(index)
        @declarations[index - 1]
      end

      # Audits the given window. Accepts an A1-style string ("A1:D3"), a
      # CellRange or a [row, column, row, column] style array.
      def window(window_reference)
        HyperlinkWindow.new(self, CellRangeParser.parse(window_reference))
      end

      # Convenience: coverage entries for a window.
      def coverage(window_reference)
        window(window_reference).coverage
      end

      def counts(window_reference)
        window(window_reference).counts
      end

      # The declaration that actually supplies the link at a coordinate: the
      # last declaration in document order that both resolves and covers it.
      # This is the same precedence as Roo's original single-cell read.
      def effective_declaration_at(row, column)
        valid_declarations.reverse.find { |declaration| declaration.covers?(row, column) }
      end

      # Point lookup accepting "B2", a Coordinate, or (row, column) arguments.
      def at(*coordinate)
        row, column = coordinate_pair(coordinate)
        effective_declaration_at(row, column)
      end

      alias cell at
      alias effective_at at
      alias effective_declaration_at_string at

      # All declarations whose ranges contain the coordinate, in document order,
      # including unresolved ones (see HyperlinkDeclaration#resolved?).
      def declarations_at(*coordinate)
        row, column = coordinate_pair(coordinate)
        @declarations.select { |declaration| declaration.covers?(row, column) }
      end

      alias passing_through declarations_at
      alias declarations_through declarations_at

      # Full provenance for a cell: the effective declaration plus every
      # declaration passing through it.
      def trace(*coordinate)
        row, column = coordinate_pair(coordinate)
        passing = declarations_at(row, column)
        {
          sheet: @sheet_name,
          coordinate: Roo::Utils.number_to_letter(column) + row.to_s,
          effective: effective_declaration_at(row, column),
          declarations: passing
        }
      end

      # A plain-data report for the whole audit plus one optional window.
      def report(window_reference = nil)
        result = {
          sheet: @sheet_name,
          declarations: @declarations.map(&:to_h),
          valid_declaration_count: valid_declarations.size,
          broken_declarations: broken_declarations.map(&:to_h)
        }
        result[:window] = window(window_reference).to_h if window_reference
        result
      end

      def to_h
        report
      end

      def to_json(*args)
        require 'json'
        to_h.to_json(*args)
      end

      private

      def coordinate_pair(coordinate)
        case coordinate.size
        when 0
          raise ArgumentError, 'a coordinate is required'
        when 1
          value = coordinate.first
          if value.is_a?(Roo::Excelx::Coordinate)
            [value.row, value.column]
          elsif value.respond_to?(:row) && value.respond_to?(:column)
            [value.row, value.column]
          else
            parsed = Roo::Utils.extract_coordinate(value.to_s)
            [parsed.row, parsed.column]
          end
        when 2
          row, column = coordinate
          column = Roo::Utils.letter_to_number(column) if column.is_a?(::String)
          [row.to_i, column.to_i]
        else
          raise ArgumentError, 'expected a coordinate as "B2", Coordinate or (row, column)'
        end
      end

      # Accepts "A1:D3", "A1", CellRange, Coordinate or [r1, c1, r2, c2].
      class CellRangeParser
        def self.parse(reference)
          case reference
          when CellRange
            reference
          when Roo::Excelx::Coordinate
            CellRange.new(reference.row, reference.row,
                          reference.column, reference.column)
          when ::Array
            if reference.size == 4
              CellRange.new(reference[0], reference[2], reference[1], reference[3])
            elsif reference.size == 2
              first, last = reference
              parse(first.is_a?(::String) ? first : range_from_coordinates(first, last))
            else
              raise ArgumentError, "unsupported window: #{reference.inspect}"
            end
          when ::String
            CellRange.parse(reference)
          else
            raise ArgumentError, "unsupported window reference: #{reference.inspect}"
          end
        end

        def self.range_from_coordinates(first, last)
          first_coordinate = coordinate_of(first)
          last_coordinate = coordinate_of(last)
          "#{Roo::Utils.number_to_letter(first_coordinate.column)}#{first_coordinate.row}:" \
            "#{Roo::Utils.number_to_letter(last_coordinate.column)}#{last_coordinate.row}"
        end

        def self.coordinate_of(value)
          return value if value.is_a?(Roo::Excelx::Coordinate)
          Roo::Utils.extract_coordinate(value.to_s)
        end
      end
      private_constant :CellRangeParser
    end
  end
end

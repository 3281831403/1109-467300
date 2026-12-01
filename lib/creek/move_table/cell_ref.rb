# frozen_string_literal: true

module Creek
  module MoveTable
    # A1-style cell reference parsing, absolute/relative flags and the
    # anchor-based shifting used when one validation rule covers several
    # sqref fragments (for example sqref="G6 G20" with formula
    # INDIRECT(F6) applies INDIRECT(F20) to G20).
    module CellRef
      COLUMN_LETTERS = ('A'..'Z').to_a.freeze

      REFERENCE_SCAN = /
        (?:
          '(?<quoted_sheet>[^']+)'!
          |(?<sheet>[A-Za-z0-9_一-鿿]+)!
        )?
        (?<column>\$?[A-Za-z]{1,3})
        (?<row>\$?[0-9]+)
      /x.freeze

      RANGE_SCAN = /
        \A
        (?:
          '(?<quoted_sheet>[^']+)'!
          |(?<sheet>[A-Za-z0-9_一-鿿]+)!
        )?
        (?<start_col>\$?[A-Za-z]{1,3})
        (?<start_row>\$?[0-9]+)
        (?:
          :
          (?:
            '(?<end_quoted_sheet>[^']+)'!
            |(?<end_sheet>[A-Za-z0-9_一-鿿]+)!
          )?
          (?<end_col>\$?[A-Za-z]{1,3})
          (?<end_row>\$?[0-9]+)
        )?
        \z
      /x.freeze

      class Reference
        attr_reader :sheet, :column, :row, :column_absolute, :row_absolute, :raw

        def initialize(column:, row:, column_absolute: false, row_absolute: false, sheet: nil, raw: nil)
          @column = column.to_s.upcase
          @row = row.to_i
          @column_absolute = column_absolute
          @row_absolute = row_absolute
          @sheet = sheet
          @raw = raw || to_formula
        end

        def column_index
          CellRef.column_letters_to_index(@column)
        end

        def key
          "#{@column}#{@row}"
        end

        def qualified_key(default_sheet = nil)
          sheet_name = @sheet || default_sheet
          sheet_name ? "#{sheet_name}!#{key}" : key
        end

        def absolute?
          @column_absolute && @row_absolute
        end

        def to_formula
          col = "#{'$' if @column_absolute}#{@column}"
          rw = "#{'$' if @row_absolute}#{@row}"
          prefix = @sheet ? "#{quote_sheet(@sheet)}!" : ''
          "#{prefix}#{col}#{rw}"
        end

        def shift(column_delta, row_delta)
          new_column = if @column_absolute
                         @column
                       else
                         CellRef.column_index_to_letters(column_index + column_delta)
                       end
          new_row = @row_absolute ? @row : @row + row_delta
          self.class.new(
            column: new_column,
            row: new_row,
            column_absolute: @column_absolute,
            row_absolute: @row_absolute,
            sheet: @sheet,
            raw: nil
          )
        end

        def eql?(other)
          other.is_a?(Reference) &&
            @column == other.column && @row == other.row &&
            @column_absolute == other.column_absolute &&
            @row_absolute == other.row_absolute && @sheet == other.sheet
        end
        alias == eql?

        def hash
          [@column, @row, @column_absolute, @row_absolute, @sheet].hash
        end

        private

        def quote_sheet(name)
          name =~ /\A[A-Za-z0-9_一-鿿]+\z/ ? name : "'#{name.gsub("'", "''")}'"
        end
      end

      class ScanToken
        attr_reader :reference, :begin_index, :end_index, :text

        def initialize(reference, begin_index, end_index, text)
          @reference = reference
          @begin_index = begin_index
          @end_index = end_index
          @text = text
        end
      end

      module_function

      def column_letters_to_index(letters)
        value = 0
        letters.to_s.upcase.each_char do |char|
          value = value * 26 + (char.ord - 'A'.ord + 1)
        end
        value
      end

      def column_index_to_letters(index)
        result = ''
        while index.positive?
          remainder = (index - 1) % 26
          result = (COLUMN_LETTERS[remainder] || 'A') + result
          index = (index - 1) / 26
        end
        result
      end

      def parse_reference(text)
        match = text.to_s.strip.match(/\A#{REFERENCE_SCAN}\z/)
        return nil unless match

        build_reference(match, match[0])
      end

      def references_in(formula)
        tokens = []
        formula.to_s.scan(REFERENCE_SCAN) do |_match|
          match = Regexp.last_match
          reference = build_reference(match, match[0])
          tokens << ScanToken.new(reference, match.begin(0), match.end(0), match[0])
        end
        tokens
      end

      def parse_range(expression, default_sheet = nil)
        match = expression.to_s.strip.match(RANGE_SCAN)
        return nil unless match

        sheet = match[:quoted_sheet] || match[:sheet] || default_sheet
        start_ref = Reference.new(
          column: match[:start_col].delete('$'),
          row: match[:start_row].delete('$'),
          column_absolute: match[:start_col].start_with?('$'),
          row_absolute: match[:start_row].start_with?('$'),
          sheet: sheet
        )
        if match[:end_col]
          end_sheet = match[:end_quoted_sheet] || match[:end_sheet] || sheet
          end_ref = Reference.new(
            column: match[:end_col].delete('$'),
            row: match[:end_row].delete('$'),
            column_absolute: match[:end_col].start_with?('$'),
            row_absolute: match[:end_row].start_with?('$'),
            sheet: end_sheet
          )
        else
          end_ref = start_ref
        end
        [start_ref, end_ref]
      end

      def expand_range(expression, default_sheet = nil)
        range = parse_range(expression, default_sheet)
        return [] unless range

        start_ref, end_ref = range
        cells = []
        col_start = [start_ref.column_index, end_ref.column_index].min
        col_end = [start_ref.column_index, end_ref.column_index].max
        row_start = [start_ref.row, end_ref.row].min
        row_end = [start_ref.row, end_ref.row].max
        sheet = start_ref.sheet || default_sheet
        (row_start..row_end).each do |row|
          (col_start..col_end).each do |col_index|
            column = column_index_to_letters(col_index)
            cells << Reference.new(column: column, row: row, sheet: sheet)
          end
        end
        cells
      end

      def split_top_level_commas(expression)
        parts = []
        current = +''
        depth_paren = 0
        in_quote = false
        expression.to_s.each_char do |char|
          if char == '"'
            in_quote = !in_quote
            current << char
          elsif !in_quote && char == '('
            depth_paren += 1
            current << char
          elsif !in_quote && char == ')'
            depth_paren -= 1
            current << char
          elsif char == ',' && depth_paren.zero? && !in_quote
            parts << current.strip
            current = +''
          else
            current << char
          end
        end
        parts << current.strip unless current.strip.empty?
        parts
      end

      def split_sqref_fragments(sqref)
        sqref.to_s.split(/\s+/).reject(&:empty?)
      end

      def build_reference(match, raw)
        sheet = match[:quoted_sheet] || match[:sheet]
        column_token = match[:column]
        row_token = match[:row]
        Reference.new(
          column: column_token.delete('$'),
          row: row_token.delete('$'),
          column_absolute: column_token.start_with?('$'),
          row_absolute: row_token.start_with?('$'),
          sheet: sheet,
          raw: raw
        )
      end
    end
  end
end

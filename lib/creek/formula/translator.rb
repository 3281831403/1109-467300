# frozen_string_literal: true

require 'strscan'

module Creek
  class Formula
    # Rewrites a shared master formula for a member cell. Relative column
    # and row parts move by the member's offset from the master cell;
    # absolute parts (the $ markers) stay fixed.
    class Translator
      class << self
        def translate(formula, column_delta, row_delta)
          new(formula, column_delta, row_delta).translate
        end

        def column_index(letters)
          letters.each_char.reduce(0) do |index, char|
            index * 26 + (char.ord - 'A'.ord + 1)
          end
        end

        def column_letters(index)
          raise UnsupportedFormula, 'column index out of range' if index < 1

          letters = +''
          while index.positive?
            index -= 1
            letters.prepend(('A'.ord + (index % 26)).chr)
            index /= 26
          end
          letters
        end
      end

      def initialize(formula, column_delta, row_delta)
        @scanner = StringScanner.new(formula.to_s.sub(/\A=/, ''))
        @column_delta = column_delta
        @row_delta = row_delta
        @output = +''
      end

      def translate
        until @scanner.eos?
          if (prefix = @scanner.scan(Parser::SHEET_PREFIX_PATTERN))
            @output << prefix
            @output << translated_reference(pop_reference!)
          elsif (reference = scan_guarded_reference)
            @output << translated_reference(reference)
          elsif (token = @scanner.scan(Parser::NUMBER_PATTERN) ||
                         @scanner.scan(Parser::OPERATOR_PATTERN) ||
                         @scanner.scan(/[()]/) ||
                         @scanner.scan(Parser::SPACE_PATTERN))
            @output << token
          else
            raise Parser::UnsupportedFormula,
                  "unsupported token #{@scanner.rest.inspect}"
          end
        end
        @output
      end

      def scan_guarded_reference
        reference = @scanner.scan(Parser::CELL_REF_PATTERN)
        return nil unless reference
        # Function calls such as LOG10( only look like cell references.
        raise Parser::UnsupportedFormula, 'function calls are not supported' if @scanner.peek(1) == '('

        reference
      end

      private

      def pop_reference!
        reference = @scanner.scan(Parser::CELL_REF_PATTERN)
        unless reference
          raise Parser::UnsupportedFormula,
                'only single-cell sheet references are supported'
        end
        reference
      end

      def translated_reference(reference)
        match = reference.match(/\A(\$?)([A-Za-z]{1,3})(\$?)([0-9]+)\z/)
        absolute_column, column, absolute_row, row = match.captures
        column = shift_column(column, absolute_column)
        row = shift_row(row, absolute_row)
        "#{absolute_column}#{column}#{absolute_row}#{row}"
      end

      def shift_column(letters, absolute_marker)
        return "#{letters.upcase}" if absolute_marker == '$'

        self.class.column_letters(
          self.class.column_index(letters.upcase) + @column_delta
        )
      end

      def shift_row(row_text, absolute_marker)
        return row_text if absolute_marker == '$'

        shifted = row_text.to_i + @row_delta
        raise Parser::UnsupportedFormula, 'row index out of range' if shifted < 1

        shifted.to_s
      end
    end
  end
end

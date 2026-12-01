# frozen_string_literal: true

require 'strscan'

module Creek
  class Formula
    # Reads the small subset of spreadsheet formulas that the cache audit
    # is allowed to verify: numeric constants, arithmetic operators
    # (+ - * / ^), parentheses and single-cell references. References may
    # be sheet-qualified and use absolute ($A$1), mixed (A$1, $A1) or
    # relative (A1) coordinates. Anything outside the subset raises
    # UnsupportedFormula so the caller can report the cell instead of
    # guessing.
    class Parser
      UnsupportedFormula = Class.new(StandardError)

      CELL_REF_PATTERN = /\$?[A-Za-z]{1,3}\$?[0-9]+/.freeze
      SHEET_PREFIX_PATTERN = /(?:'.*?'|[A-Za-z_][A-Za-z0-9_.]*)!/.freeze
      NUMBER_PATTERN = /(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?/.freeze
      OPERATOR_PATTERN = %r{[+\-*/^]}.freeze
      SPACE_PATTERN = /[[:space:]]+/.freeze

      # Returns an array of references, each one a pair
      # [sheet_name, [column, row, absolute_column, absolute_row]]
      # where sheet_name is nil for references local to the sheet.
      def self.references(formula)
        new(formula).references
      end

      def initialize(formula)
        text = formula.to_s.sub(/\A=/, '')
        @scanner = StringScanner.new(text)
        @references = []
      end

      def references
        parse_expression
        skip_spaces
        unless @scanner.eos?
          raise UnsupportedFormula, "unexpected token #{@scanner.rest.inspect}"
        end

        @references
      end

      private

      def parse_expression
        parse_unary
        skip_spaces
        while @scanner.match?(OPERATOR_PATTERN)
          @scanner.get_byte
          parse_unary
          skip_spaces
        end
      end

      def parse_unary
        skip_spaces
        while @scanner.match?(/[+-]/)
          @scanner.get_byte
          skip_spaces
        end
        parse_primary
      end

      def parse_primary
        skip_spaces
        if @scanner.match?(/\(/)
          parse_parenthesized
        elsif (sheet_name = scan_sheet_prefix)
          consume_referenced_cell(sheet_name)
        elsif (reference = scan_cell_reference)
          @references << [nil, reference]
        elsif @scanner.scan(NUMBER_PATTERN)
          # Numeric constant, nothing to track.
        elsif @scanner.match?(/"/)
          raise UnsupportedFormula, 'string literals are not supported'
        else
          raise UnsupportedFormula, "unsupported token #{@scanner.rest.inspect}"
        end
      end

      def parse_parenthesized
        @scanner.get_byte
        parse_expression
        skip_spaces
        unless @scanner.scan(/\)/)
          raise UnsupportedFormula, 'missing closing parenthesis'
        end
      end

      def consume_referenced_cell(sheet_name)
        reference = scan_cell_reference
        unless reference
          raise UnsupportedFormula, 'only single-cell sheet references are supported'
        end

        @references << [sheet_name, reference]
      end

      def scan_sheet_prefix
        matched = @scanner.scan(SHEET_PREFIX_PATTERN)
        return nil unless matched

        name = matched.delete_suffix('!')
        name.start_with?("'") ? name[1...-1] : name
      end

      def scan_cell_reference
        matched = @scanner.scan(CELL_REF_PATTERN)
        return nil unless matched

        # A token such as LOG10( looks like a cell reference but is a
        # function call, which is outside the supported subset.
        return nil if @scanner.peek(1) == '('

        match = matched.match(/\A(\$?)([A-Za-z]{1,3})(\$?)([0-9]+)\z/)
        [
          match[2].upcase,
          match[4].to_i,
          match[1] == '$',
          match[3] == '$'
        ]
      end

      def skip_spaces
        @scanner.scan(SPACE_PATTERN)
      end
    end
  end
end

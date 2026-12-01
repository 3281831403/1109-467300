# frozen_string_literal: true

require_relative 'cell_ref'

module Creek
  module MoveTable
    # A single list data-validation (<dataValidation type="list">) and the
    # list-source expression stored in its <formula1>.
    class ValidationRule
      attr_reader :sheet_name, :sqref, :formula1, :anchor

      def initialize(sheet_name:, sqref:, formula1:)
        @sheet_name = sheet_name
        @sqref = sqref.to_s
        @formula1 = formula1.to_s.strip.sub(/\A=+/, '').strip
        fragments = CellRef.split_sqref_fragments(@sqref)
        first_fragment = fragments.first
        range = CellRef.parse_range(first_fragment, sheet_name)
        @anchor = range ? range.first : nil
      end

      def target_cells
        @target_cells ||= CellRef.split_sqref_fragments(@sqref).flat_map do |fragment|
          CellRef.expand_range(fragment, @sheet_name)
        end
      end

      # The formula as Excel would evaluate it for +target+: relative
      # references are moved by the same delta that separates +target+ from
      # the origin (anchor) the original definition was entered at.
      def effective_formula(target)
        return @formula1 if anchor.nil?

        column_delta = target.column_index - anchor.column_index
        row_delta = target.row - anchor.row
        rewritten = @formula1.dup
        CellRef.references_in(@formula1).reverse_each do |token|
          ref = token.reference
          next unless shifts_with_rule?(ref)

          shifted = ref.shift(column_delta, row_delta)
          rewritten[token.begin_index...token.end_index] = shifted.to_formula
        end
        rewritten
      end

      def source_for(target)
        ListSource.classify(effective_formula(target), context_sheet: @sheet_name)
      end

      def inspect
        "#<Creek::MoveTable::ValidationRule #{@sheet_name}!#{@sqref} formula=#{@formula1.inspect}>"
      end

      private

      def shifts_with_rule?(reference)
        reference.sheet.nil? || reference.sheet == @sheet_name
      end
    end

    # List-source expressions supported by the reviewer.
    module ListSource
      Direct = Struct.new(:expression, :values, keyword_init: true)
      Range = Struct.new(:expression, keyword_init: true)
      Name = Struct.new(:name, keyword_init: true)
      Indirect = Struct.new(:argument, :argument_is_literal, keyword_init: true)

      module_function

      def classify(formula, context_sheet: nil)
        expression = formula.to_s.strip
        return Direct.new(expression: expression, values: parse_direct(expression)) if direct_expression?(expression)

        if (match = expression.match(/\AINDIRECT\s*\((?<argument>.*)\)\z/i))
          argument = match[:argument].strip
          literal = argument.start_with?('"') && argument.end_with?('"') && argument.length >= 2
          return Indirect.new(argument: argument, argument_is_literal: literal)
        end

        references = CellRef.references_in(expression)
        return Range.new(expression: expression) unless references.empty?

        Name.new(name: expression)
      end

      def direct_expression?(expression)
        return true if expression.start_with?('"')
        return false if expression =~ /[()]/
        return false if CellRef.references_in(expression).any?

        expression.include?(',')
      end

      def parse_direct(expression)
        text = expression
        if text.start_with?('"')
          text = text[1..-2] if text.end_with?('"')
          text = text.gsub('""', '"')
        end
        text.split(',').map(&:strip).reject(&:empty?)
      end
    end
  end
end

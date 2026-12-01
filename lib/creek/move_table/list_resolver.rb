# frozen_string_literal: true

require_relative 'cell_ref'
require_relative 'validation_rule'

module Creek
  module MoveTable
    class ResolutionError < StandardError; end

    # A name chain that resolves back to the same defined name. Cell-to-cell
    # reads between two rows are *not* cycles: they are evaluated against the
    # single shared draft assignment. Only the name resolution graph can loop.
    class NameCycleError < ResolutionError
      attr_reader :chain

      def initialize(chain)
        @chain = chain
        super("名字解析回到自身形成循环: #{chain.join(' -> ')}")
      end
    end

    # The one shared draft state every checked cell is evaluated against.
    # Keys are fully qualified "Sheet!F6" and bare "F6" within a sheet.
    class Assignment
      def initialize(model, overrides = {})
        @model = model
        @overrides = normalize(overrides || {})
      end

      def value(sheet_name, ref)
        reference = ref.is_a?(CellRef::Reference) ? ref : CellRef.parse_reference(ref.to_s)
        key = reference ? reference.key : ref.to_s
        qualified = "#{sheet_name}!#{key}"
        return @overrides[qualified] if @overrides.key?(qualified)
        return @overrides[key] if @overrides.key?(key) && reference && reference.sheet.nil?
        @model.value(sheet_name, key)
      end

      def to_h
        @overrides.dup
      end

      private

      def normalize(overrides)
        normalized = {}
        overrides.each do |cell, value|
          cell = cell.to_s
          if cell.include?('!')
            sheet, ref = cell.split('!', 2)
            reference = CellRef.parse_reference(ref)
            normalized["#{sheet}!#{reference ? reference.key : ref}"] = value
          else
            reference = CellRef.parse_reference(cell)
            normalized[reference ? reference.key : cell] = value
          end
        end
        normalized
      end
    end

    # Resolves a ListSource into concrete allowed values, recording every
    # cell read, name lookup and range location actually touched.
    class ListResolver
      def initialize(model, assignment)
        @model = model
        @assignment = assignment
      end

      def resolve(source, context_sheet, trace = [])
        case source
        when ListSource::Direct
          trace << { 'kind' => 'direct', 'expression' => source.expression, 'values' => source.values }
          source.values
        when ListSource::Range
          resolve_range_expression(source.expression, context_sheet, trace)
        when ListSource::Name
          resolve_name(source.name, context_sheet, trace, [])
        when ListSource::Indirect
          resolve_indirect(source, context_sheet, trace)
        else
          raise ResolutionError, "不支持的名单来源: #{source.inspect}"
        end
      end

      def resolve_indirect(source, context_sheet, trace)
        argument = source.argument
        if source.argument_is_literal
          text = argument[1..-2].gsub('""', '"')
          trace << { 'kind' => 'indirect_literal', 'expression' => "INDIRECT(#{argument})", 'text' => text }
        elsif (reference = CellRef.parse_reference(argument))
          value = @assignment.value(context_sheet, reference)
          trace << {
            'kind' => 'cell_read',
            'via' => "INDIRECT(#{argument})",
            'sheet' => context_sheet,
            'cell' => reference.key,
            'qualified_cell' => "#{context_sheet}!#{reference.key}",
            'value' => value
          }
          if value.nil? || value.to_s.empty?
            raise ResolutionError, "INDIRECT(#{argument}) 读取的 #{context_sheet}!#{reference.key} 当前没有值"
          end
          text = value.to_s
        else
          raise ResolutionError, "INDIRECT 的参数无法识别为同格引用或文本: #{argument}"
        end
        resolve_text_as_list(text, context_sheet, trace)
      end

      def resolve_text_as_list(text, context_sheet, trace)
        trimmed = text.to_s.strip
        # The referenced cell carries the name the dropdown should use
        # ("G6 选的名字"); a matching sheet-local/global defined name wins even
        # when the text itself looks like an A1 reference.
        if @model.defined_name(trimmed, context_sheet)
          return resolve_name(trimmed, context_sheet, trace, [])
        end
        if CellRef.parse_range(trimmed, context_sheet)
          trace << { 'kind' => 'indirect_reference', 'text' => trimmed }
          return resolve_range_expression(trimmed, context_sheet, trace)
        end
        resolve_name(trimmed, context_sheet, trace, [])
      end

      def resolve_name(name, context_sheet, trace, stack)
        defined = @model.defined_name(name, context_sheet)
        if defined.nil?
          raise ResolutionError, "名字 #{name} 在工作表 #{context_sheet} 的表内名字和全局名字中都不存在"
        end

        scope_label = defined.local? ? "表内(#{defined.scope_sheet})" : '全局'
        trace << {
          'kind' => 'name_lookup',
          'name' => name,
          'scope' => scope_label,
          'scope_sheet' => defined.scope_sheet,
          'refers_to' => defined.formula
        }

        cycle_key = "#{defined.scope_sheet || '*'}!#{name}"
        if stack.include?(cycle_key)
          chain = stack.map { |key| key.split('!', 2).last } + [name]
          raise NameCycleError, chain
        end
        next_stack = stack + [cycle_key]

        formula = defined.formula.to_s.strip
        base_sheet = defined.scope_sheet || context_sheet

        if formula.start_with?('"')
          values = ListSource.parse_direct(formula)
          trace << { 'kind' => 'name_constant_list', 'name' => name, 'values' => values }
          return values
        end

        if CellRef.references_in(formula).any? || CellRef.parse_range(formula, base_sheet)
          return resolve_range_expression(formula, base_sheet, trace, name)
        end

        if formula =~ /\A[A-Za-z0-9_一-鿿][A-Za-z0-9_一-鿿.]*\z/
          return resolve_name(formula, context_sheet, trace, next_stack)
        end

        raise ResolutionError, "名字 #{name} 的定义无法解析为名单: #{formula}"
      end

      def resolve_range_expression(expression, default_sheet, trace, via_name = nil)
        values = []
        locations = []
        CellRef.split_top_level_commas(expression).each do |area|
          range = CellRef.parse_range(area, default_sheet)
          unless range
            raise ResolutionError, "静态范围无法解析: #{area}"
          end
          start_ref, end_ref = range
          sheet_name = start_ref.sheet || default_sheet
          area_values = []
          CellRef.expand_range(area, default_sheet).each do |reference|
            cell_value = @model.value(sheet_name, reference.key)
            locations << "#{sheet_name}!#{reference.key}"
            area_values << cell_value
            values << cell_value unless cell_value.nil? || cell_value.to_s.empty?
          end
          trace << {
            'kind' => 'range_read',
            'via_name' => via_name,
            'expression' => area,
            'sheet' => sheet_name,
            'range' => "#{start_ref.key}:#{end_ref.key}",
            'locations' => locations.last(area_values.size),
            'values' => area_values.compact
          }
        end
        values.map(&:to_s)
      end
    end
  end
end

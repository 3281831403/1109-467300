# frozen_string_literal: true

require 'json'
require_relative 'cell_ref'
require_relative 'workbook_model'
require_relative 'list_resolver'

module Creek
  module MoveTable
    # Supplier-provided finite candidates, change costs and mandatory changes
    # for one same-batch correction review.
    class BatchSpec
      attr_reader :path, :data

      def self.load(path)
        new(path, JSON.parse(File.read(path)))
      end

      def initialize(path, data)
        @path = path
        @data = data
      end

      def title
        @data['title'] || File.basename(@path)
      end

      def xlsx_path
        raw = @data['xlsx']
        return nil if raw.nil? || raw.to_s.empty?
        path = Pathname.new(raw)
        return path if path.absolute? || File.exist?(raw)

        File.expand_path(raw, File.dirname(@path))
      end

      def sheet
        @data['sheet']
      end

      def check_mode
        @data['check'] || 'all_validations'
      end

      def check_sheets
        @data['check_sheets']
      end

      def overrides
        @data['overrides'] || {}
      end

      # Ordered map of bare cell ref (relative to #sheet) to variable spec.
      def variables
        @variables ||= (@data['variables'] || {}).map do |cell, spec|
          [cell.to_s, {
            'original' => spec['original']&.to_s,
            'candidates' => (spec['candidates'] || []).map do |candidate|
              { 'value' => candidate['value'].to_s, 'cost' => candidate['cost'].to_i, 'label' => candidate['label'] }
            end
          }]
        end.to_h
      end

      def mandatory
        @mandatory ||= (@data['must'] || []).map { |entry| { 'cell' => entry['cell'].to_s, 'value' => entry['value']&.to_s, 'note' => entry['note'] } }
      end

      def must_change_cells
        @must_change ||= (@data['must_change'] || []).map(&:to_s)
      end
    end

    CheckResult = Struct.new(:sheet, :cell, :rule, :target, :effective_formula,
                             :assigned_value, :list_values, :trace, :error, keyword_init: true) do
      def passed?
        error.nil? && !assigned_value.nil? && list_values.include?(assigned_value.to_s)
      end

      def failure_reason
        return error['message'] if error
        if assigned_value.nil?
          '受核格在拟稿中没有取值'
        else
          "值 #{assigned_value.inspect} 不在拟稿名单 #{list_values.inspect} 内"
        end
      end

      def consulted_cells
        trace.select { |step| step['kind'] == 'cell_read' }.map do |step|
          { 'cell' => step['qualified_cell'], 'value' => step['value'], 'via' => step['via'] }
        end
      end

      def consulted_names
        trace.select { |step| step['kind'] == 'name_lookup' }.map do |step|
          { 'name' => step['name'], 'scope' => step['scope'], 'scope_sheet' => step['scope_sheet'], 'refers_to' => step['refers_to'] }
        end
      end

      def consulted_ranges
        trace.select { |step| step['kind'] == 'range_read' }.map do |step|
          { 'sheet' => step['sheet'], 'range' => step['range'], 'locations' => step['locations'], 'values' => step['values'] }
        end
      end

      def to_h
        {
          'sheet' => sheet,
          'cell' => cell,
          'rule_sqref' => rule&.sqref,
          'rule_formula1' => rule&.formula1,
          'anchor' => rule&.anchor&.qualified_key(sheet),
          'effective_formula' => effective_formula,
          'assigned_value' => assigned_value,
          'list_values' => list_values,
          'verdict' => passed? ? 'pass' : 'fail',
          'failure_reason' => passed? ? nil : failure_reason,
          'error' => error,
          'consulted_cells' => consulted_cells,
          'consulted_names' => consulted_names,
          'consulted_ranges' => consulted_ranges,
          'trace' => trace
        }
      end
    end

    ComboResult = Struct.new(:choices, :assignment_overrides, :cost, :checks,
                             :mandatory_results, :mandatory_satisfied, :must_change_satisfied,
                             keyword_init: true) do
      def feasible?
        checks.all?(&:passed?)
      end

      def acceptable?
        feasible? && mandatory_satisfied && must_change_satisfied
      end

      def changed_count
        choices.count { |_cell, choice| choice['changed'] }
      end

      def signature
        choices.sort_by { |cell, _| cell }.map { |cell, choice| "#{cell}=#{choice['value']}" }.join('|')
      end

      def failure_summary
        checks.reject(&:passed?).map do |check|
          entry = { 'cell' => check.cell, 'reason' => check.failure_reason }
          entry['list_values'] = check.list_values unless check.list_values.empty?
          entry['cycle_chain'] = check.error['chain'] if check.error && check.error['kind'] == 'name_cycle'
          entry
        end
      end

      def summary_h
        {
          'assignment' => choices.transform_values { |choice| choice['value'] },
          'cost' => cost,
          'changed_cells' => changed_count,
          'mandatory_satisfied' => mandatory_satisfied,
          'must_change_satisfied' => must_change_satisfied,
          'feasible' => feasible?,
          'acceptable' => acceptable?,
          'failures' => failure_summary
        }
      end
    end

    # Runs the joint review and produces a CorrectionOrder.
    class Review
      def initialize(model, spec)
        @model = model
        @spec = spec
      end

      def solve
        combo_results = enumerate_combos.map { |choices| evaluate_combo(choices) }
        acceptable = combo_results.select(&:acceptable?)
        chosen = pick_minimum_cost(acceptable)

        if chosen
          CorrectionOrder.new(@spec, @model, combo_results, chosen, nil, chosen)
        else
          blocked, diagnostic = build_blocked_diagnosis(combo_results)
          CorrectionOrder.new(@spec, @model, combo_results, nil, blocked, diagnostic)
        end
      end

      private

      def qualified_cell(cell)
        cell = cell.to_s
        return cell if cell.include?('!')
        "#{@spec.sheet}!#{cell}"
      end

      def enumerate_combos
        variables = @spec.variables
        keys = variables.keys
        candidate_lists = keys.map { |key| variables[key]['candidates'] }
        return [{}] if keys.empty?

        combinations = candidate_lists.first.product(*candidate_lists.drop(1))
        combinations.map do |candidates|
          choices = {}
          keys.zip(candidates).each do |bare_cell, candidate|
            qualified = qualified_cell(bare_cell)
            variable = variables[bare_cell]
            choices[qualified] = {
              'cell' => qualified,
              'bare' => bare_cell,
              'value' => candidate['value'],
              'cost' => candidate['cost'],
              'label' => candidate['label'],
              'original' => variable['original'],
              'changed' => !variable['original'].nil? && candidate['value'] != variable['original']
            }
          end
          choices
        end
      end

      def evaluate_combo(choices)
        overrides = @spec.overrides.dup
        choices.each_value { |choice| overrides[choice['cell']] = choice['value'] }
        assignment = Assignment.new(@model, overrides)

        checks = check_all_rules(assignment)
        mandatory_results = evaluate_mandatory(assignment)
        mandatory_satisfied = mandatory_results.all? { |entry| entry['satisfied'] }
        must_change_results = evaluate_must_change(assignment)
        must_change_satisfied = must_change_results.all? { |entry| entry['satisfied'] }

        cost = choices.values.sum { |choice| choice['cost'] }
        ComboResult.new(
          choices: choices,
          assignment_overrides: overrides,
          cost: cost,
          checks: checks,
          mandatory_results: mandatory_results,
          mandatory_satisfied: mandatory_satisfied,
          must_change_satisfied: must_change_satisfied
        )
      end

      def check_all_rules(assignment)
        rules = selected_rules
        checks = []
        rules.each do |rule|
          rule.target_cells.each do |target|
            target_sheet = target.sheet || rule.sheet_name
            checks << check_cell(rule, target, target_sheet, assignment)
          end
        end
        checks.sort_by { |check| [@model.sheet_index(check.sheet) || 999, check.cell] }
      end

      def selected_rules
        sheets = if @spec.check_sheets && !@spec.check_sheets.empty?
                   @spec.check_sheets
                 elsif @spec.check_mode == 'sheet'
                   [@spec.sheet]
                 else
                   @model.sheet_names
                 end
        sheets.flat_map { |sheet_name| @model.rules_for(sheet_name) }
      end

      def check_cell(rule, target, target_sheet, assignment)
        effective_formula = rule.effective_formula(target)
        source = ListSource.classify(effective_formula, context_sheet: rule.sheet_name)
        resolver = ListResolver.new(@model, assignment)
        trace = []
        error = nil
        list_values = []
        begin
          list_values = Array(resolver.resolve(source, rule.sheet_name, trace))
        rescue NameCycleError => e
          error = { 'kind' => 'name_cycle', 'message' => e.message, 'chain' => e.chain }
        rescue ResolutionError => e
          error = { 'kind' => 'resolution', 'message' => e.message }
        end

        assigned_value = assignment.value(rule.sheet_name, target.key)
        CheckResult.new(
          sheet: target_sheet,
          cell: "#{target_sheet}!#{target.key}",
          rule: rule,
          target: target,
          effective_formula: effective_formula,
          assigned_value: assigned_value,
          list_values: list_values,
          trace: trace,
          error: error
        )
      end

      def evaluate_mandatory(assignment)
        @spec.mandatory.map do |entry|
          qualified = qualified_cell(entry['cell'])
          sheet_name, ref_text = qualified.split('!', 2)
          reference = CellRef.parse_reference(ref_text)
          actual = assignment.value(sheet_name, reference || ref_text)
          satisfied = !entry['value'].nil? && actual.to_s == entry['value'].to_s
          { 'cell' => qualified, 'required' => entry['value'], 'actual' => actual, 'satisfied' => satisfied, 'note' => entry['note'] }
        end
      end

      def evaluate_must_change(assignment)
        @spec.must_change_cells.map do |cell|
          qualified = qualified_cell(cell)
          sheet_name, ref_text = qualified.split('!', 2)
          reference = CellRef.parse_reference(ref_text)
          current = assignment.value(sheet_name, reference || ref_text)
          original = @model.value(sheet_name, reference || ref_text)
          { 'cell' => qualified, 'original' => original, 'current' => current, 'satisfied' => !current.nil? && current.to_s != original.to_s }
        end
      end

      def pick_minimum_cost(results)
        results.min_by { |result| [result.cost, result.changed_count, result.signature] }
      end

      def build_blocked_diagnosis(results)
        mandatory_combos = results.select(&:mandatory_satisfied)
        diagnostic = pick_minimum_cost(mandatory_combos.empty? ? results : mandatory_combos)
        stuck = diagnostic.checks.reject(&:passed?)
        blocked = {
          'reason' => mandatory_combos.empty? ? 'mandatory_unreachable' : 'no_jointly_legal_combination',
          'diagnostic_combo' => diagnostic.summary_h,
          'stuck_cells' => stuck.map(&:cell).uniq,
          'lists' => stuck.map do |check|
            {
              'cell' => check.cell,
              'assigned_value' => check.assigned_value,
              'effective_formula' => check.effective_formula,
              'list_values' => check.list_values,
              'error' => check.error,
              'consulted_cells' => check.consulted_cells,
              'consulted_names' => check.consulted_names,
              'consulted_ranges' => check.consulted_ranges
            }
          end,
          'mandatory_results' => diagnostic.mandatory_results
        }
        [blocked, diagnostic]
      end
    end

    # The 更正单: immutable result bundle rendered as JSON or Markdown.
    class CorrectionOrder
      attr_reader :spec, :model, :combo_results, :chosen, :blocked, :diagnostic_result, :generated_at

      def initialize(spec, model, combo_results, chosen, blocked, diagnostic_result = nil)
        @spec = spec
        @model = model
        @combo_results = combo_results
        @chosen = chosen
        @blocked = blocked
        @diagnostic_result = diagnostic_result
        @generated_at = Time.now.utc.iso8601
      end

      def status
        @chosen ? 'accepted' : 'no_legal_combination'
      end

      def order_checks
        (@chosen || @diagnostic_result)&.checks || []
      end

      def to_h
        {
          'tool' => 'creek-move-table-review',
          'question' => 'GSB1109-PERSONAL-41889',
          'generated_at' => @generated_at,
          'status' => status,
          'spec_title' => @spec.title,
          'xlsx' => @model.path,
          'draft' => @spec.path,
          'sheet' => @spec.sheet,
          'summary' => summary_h,
          'mandatory' => mandatory_h,
          'chosen' => chosen_h,
          'checks' => order_checks.map(&:to_h),
          'combinations' => @combo_results.map(&:summary_h),
          'blocked' => @blocked
        }
      end

      def to_json(*args)
        JSON.pretty_generate(to_h, *args)
      end

      def write_json(path)
        File.write(path, to_json)
      end

      private

      def summary_h
        {
          'combinations_evaluated' => @combo_results.size,
          'acceptable_combinations' => @combo_results.count(&:acceptable?),
          'total_cost' => @chosen&.cost,
          'changed_cells' => @chosen&.changed_count,
          'checked_cell_count' => order_checks.size
        }
      end

      def mandatory_h
        return [] unless @chosen
        @chosen.mandatory_results.map do |entry|
          entry.slice('cell', 'required', 'actual', 'satisfied', 'note')
        end
      end

      def chosen_h
        return nil unless @chosen
        @chosen.choices.values.sort_by { |choice| choice['cell'] }.map do |choice|
          {
            'cell' => choice['cell'],
            'original' => choice['original'],
            'proposed' => choice['value'],
            'candidate_label' => choice['label'],
            'candidate_cost' => choice['cost'],
            'changed' => choice['changed']
          }
        end
      end
    end
  end
end

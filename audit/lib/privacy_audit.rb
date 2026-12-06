# frozen_string_literal: true

require "json"

module PrivacyAudit
  # A single fact the recipient can hold: an exact integer sum, an integer
  # band (closed interval), or an exact count of strictly-positive readings.
  class Fact
    KINDS = %i[sum_exact band positive_count row_count].freeze

    attr_reader :kind, :vars, :lo, :hi, :value, :source, :note

    def initialize(kind, vars, source:, lo: nil, hi: nil, value: nil, note: nil)
      raise ArgumentError, "unknown fact kind #{kind.inspect}" unless KINDS.include?(kind)
      @kind = kind
      @vars = vars.map(&:to_s)
      @lo = lo
      @hi = hi
      @value = value
      @source = source
      @note = note
      validate!
    end

    def satisfied?(assignment)
      readings = vars.map { |name| Integer(assignment[name]) }
      case kind
      when :sum_exact
        readings.sum == value
      when :band
        total = readings.sum
        lo <= total && total <= hi
      when :positive_count
        readings.count { |reading| reading > 0 } == value
      when :row_count
        readings.size == value
      end
    end

    # The integer values the fact directly constrains an aggregate to.
    def aggregate_values
      case kind
      when :sum_exact, :positive_count, :row_count then [value]
      when :band then (lo..hi).to_a
      end
    end

    def label
      case kind
      when :sum_exact then "#{vars.join('+')} = #{value}（旧账精确合计）"
      when :band then "#{vars.join('+')} 档带 #{lo}至#{hi}"
      when :positive_count then "#{vars.join('、')} 中正读数笔数 = #{value}"
      when :row_count then "#{vars.join('、')} 抄表行数 = #{value}"
      end
    end

    def to_h
      {kind: kind, vars: vars, lo: lo, hi: hi, value: value, source: source, note: note}.compact
    end

    private

    def validate!
      case kind
      when :band
        raise ArgumentError, "band requires lo <= hi" if lo.nil? || hi.nil? || lo > hi
      when :sum_exact, :positive_count, :row_count
        raise ArgumentError, "#{kind} requires value" if value.nil?
      end
    end
  end

  # A protected item: one bounded integer reading, or a signed difference of
  # two readings ("签定的两笔差"), or an aggregate expression.
  class ProtectedItem
    attr_reader :name, :kind, :vars, :left, :right, :expression

    def initialize(name, kind, vars: [], left: nil, right: nil, expression: nil)
      @name = name
      @kind = kind # :reading | :signed_diff | :sum
      @vars = vars.map(&:to_s)
      @left = left&.to_s
      @right = right&.to_s
      @expression = expression
    end

    def value(assignment)
      case kind
      when :reading then Integer(assignment[vars.first])
      when :signed_diff then Integer(assignment[left]) - Integer(assignment[right])
      when :sum then vars.sum { |name| Integer(assignment[name]) }
      else raise ArgumentError, "bad protected kind #{kind}"
      end
    end

    def describe
      case kind
      when :reading then "实读数 #{vars.first}"
      when :signed_diff then "两笔差 #{left}−#{right}（有符号）"
      when :sum then "格和 #{vars.join('+')}"
      end
    end

    def to_h
      {name: name, kind: kind, vars: vars, left: left, right: right, expression: expression}
    end
  end

  # Enumerates every integer account consistent with a set of facts and audits
  # how much each protected item can vary on the indistinguishable material.
  class CaseAudit
    attr_reader :name, :variables, :domains, :facts, :protected_items, :truth

    def initialize(name:, variables:, domains:, facts:, protected_items:, truth: nil)
      @name = name
      @variables = variables.map(&:to_s)
      @domains = domains.transform_keys(&:to_s).transform_values { |range| range.to_a }
      @facts = facts
      @protected_items = protected_items
      @truth = truth.transform_keys(&:to_s) if truth
      validate!
    end

    # All integer assignments (accounts) satisfying every fact.
    def accounts(facts = @facts)
      enumerate(variables, domains).select do |assignment|
        facts.all? { |fact| fact.satisfied?(assignment) }
      end
    end

    def audit(facts = @facts)
      feasible = accounts(facts)
      item_results = protected_items.map { |item| audit_item(item, feasible) }
      {
        name: name,
        account_count: feasible.size,
        accounts: feasible,
        items: item_results,
        safe: item_results.all? { |result| result[:ambiguous] },
        truth_consistent: truth.nil? || feasible.include?(truth)
      }
    end

    # Two accounts that emit identical material (both satisfy the same facts)
    # yet give the protected item different values.
    def witness_pair(item, feasible)
      by_value = feasible.group_by { |assignment| item.value(assignment) }
      values = by_value.keys.sort
      return nil if values.size < 2

      low_value = values.first
      high_value = values.last
      {
        item: item.name,
        item_description: item.describe,
        values: values,
        account_a: by_value[low_value].first,
        value_a: low_value,
        account_b: by_value[high_value].first,
        value_b: high_value,
        indistinguishable: true
      }
    end

    def to_h
      {
        name: name,
        variables: variables,
        domains: domains,
        facts: facts.map(&:to_h),
        protected_items: protected_items.map(&:to_h),
        truth: truth
      }
    end

    private

    def audit_item(item, feasible)
      values = feasible.map { |assignment| item.value(assignment) }.uniq.sort
      witness = witness_pair(item, feasible)
      {
        name: item.name,
        description: item.describe,
        kind: item.kind,
        feasible_values: values,
        ambiguous: values.size >= 2,
        witness: witness
      }
    end

    def enumerate(names, domains, prefix = {})
      return [prefix] if names.empty?

      current = names.first
      rest = names.drop(1)
      result = []
      domains[current].each do |candidate|
        result.concat(enumerate(rest, domains, prefix.merge(current => candidate)))
      end
      result
    end

    def validate!
      missing = variables - domains.keys
      raise ArgumentError, "missing domains for #{missing.inspect}" unless missing.empty?
      fact_vars = facts.flat_map(&:vars).uniq
      unknown = fact_vars - variables
      raise ArgumentError, "facts reference unknown variables #{unknown.inspect}" unless unknown.empty?
      item_vars = protected_items.flat_map { |item| item.kind == :signed_diff ? [item.left, item.right] : item.vars }.uniq
      unknown_items = item_vars - variables
      raise ArgumentError, "protected items reference unknown variables #{unknown_items.inspect}" unless unknown_items.empty?
      return unless truth

      unless facts.all? { |fact| fact.satisfied?(truth) }
        raise ArgumentError, "declared truth #{truth.inspect} violates the evidence"
      end
    end
  end

  # One admissible release action for a release line (a scope plus the format
  # used to emit it). Weight is the channel utility of the format/granularity.
  class ReleaseAction
    attr_reader :id, :line, :scope, :format, :label, :fact, :weight, :truth_value

    def initialize(id:, line:, scope:, format:, label:, fact:, weight:, truth_value: nil)
      @id = id
      @line = line
      @scope = scope.map(&:to_s)
      @format = format
      @label = label
      @fact = fact
      @weight = weight.to_f
      @truth_value = truth_value
    end

    def to_h
      {id: id, line: line, scope: scope, format: format, label: label,
       weight: weight, truth_value: truth_value, fact: fact&.to_h}
    end
  end

  # Jointly chooses one action per decision line so the whole issued package
  # (joined with the recipient's old tables) keeps every protected item
  # ambiguous, maximizing the weighted release utility.
  class ReleaseSelector
    def initialize(base_case, decision_lines, diagnostics: [])
      @base_case = base_case
      @decision_lines = decision_lines # Array<Array<ReleaseAction>>, one candidate list per line
      @diagnostics = diagnostics      # extra aggregate items that must not collapse
    end

    def search
      combinations = cartesian(@decision_lines)
      evaluated = combinations.map do |actions|
        new_facts = actions.filter_map(&:fact)
        audit = @base_case.audit(@base_case.facts + new_facts)
        diagnostic_results = @diagnostics.map do |item|
          values = audit[:accounts].map { |account| item.value(account) }.uniq.sort
          {name: item.name, description: item.describe, feasible_values: values, banding_intact: values.size >= 2}
        end
        all_safe = audit[:safe] && diagnostic_results.all? { |d| d[:banding_intact] }
        {
          actions: actions,
          weight: actions.sum(&:weight),
          safe: all_safe,
          audit: audit,
          diagnostics: diagnostic_results
        }
      end

      safe_packages = evaluated.select { |package| package[:safe] }
      chosen = safe_packages.max_by { |package| [package[:weight], -package[:actions].count { |a| a.format == "withhold" }] }

      {
        evaluated_count: evaluated.size,
        safe_count: safe_packages.size,
        chosen: chosen,
        candidates: evaluated.map { |package| summarize(package) }
      }
    end

    private

    def cartesian(lists)
      return [[]] if lists.empty?
      head = lists.first
      tail = cartesian(lists.drop(1))
      head.flat_map { |action| tail.map { |rest| [action] + rest } }
    end

    def summarize(package)
      {
        labels: package[:actions].map(&:label),
        ids: package[:actions].map(&:id),
        weight: package[:weight],
        safe: package[:safe],
        protected_values: package[:audit][:items].map { |item| [item[:name], item[:feasible_values]] }.to_h,
        diagnostics: package[:diagnostics].map { |d| [d[:name], d[:feasible_values]] }.to_h
      }
    end
  end

  # Builds the exact X/Y/Z instance from the task statement and runs the
  # two-stage proof plus the weighted release selection.
  module XYZCase
    X = "X"
    Y = "Y"
    Z = "Z"
    DOMAIN = (0..2)

    def self.old_facts
      [
        Fact.new(:sum_exact, [X, Z], source: "旧表一·旧能耗合计（收件方已持有）", value: 2,
                 note: "收件方已知 X+Z=2"),
        Fact.new(:positive_count, [Y, Z], source: "旧表二·每格正读数笔数列（确签）", value: 1,
                 note: "Y、Z 中只有一笔为正；空与真零不计入，读数>0 才计笔数")
      ]
    end

    def self.protected_items
      [
        ProtectedItem.new("reading_X", :reading, vars: [X]),
        ProtectedItem.new("reading_Y", :reading, vars: [Y]),
        ProtectedItem.new("reading_Z", :reading, vars: [Z]),
        ProtectedItem.new("diff_X_minus_Y", :signed_diff, left: X, right: Y),
        ProtectedItem.new("sum_Y_plus_Z", :sum, vars: [Y, Z]),
        ProtectedItem.new("sum_X_plus_Y_plus_Z", :sum, vars: [X, Y, Z])
      ]
    end

    def self.build_case(truth: [2, 2, 0])
      truth_hash = {X => truth[0], Y => truth[1], Z => truth[2]}
      CaseAudit.new(
        name: "GSB1109-PERSONAL-62791 XYZ 退租后出件组合",
        variables: [X, Y, Z],
        domains: {X => DOMAIN, Y => DOMAIN, Z => DOMAIN},
        facts: old_facts,
        protected_items: protected_items,
        truth: truth_hash
      )
    end

    # The naive draft line: true Y+Z = 2 is bucketed as the standard band 2至3.
    def self.naive_band_fact
      Fact.new(:band, [Y, Z], source: "本次 Rollup 出件草稿·整数档带", lo: 2, hi: 3,
               note: "真和 2 按固定偶数对齐档带 [2k,2k+1] 落入 2至3")
    end

    # Candidate release actions for the audited Y+Z line under the channel's
    # actually-used integer formats. Weights encode release utility: the native
    # fixed bucket is the highest-value format; truthful widened intervals are
    # admissible remediations (narrower = more granular = higher weight);
    # withholding the line has zero utility.
    def self.release_lines
      yz_candidates = [
        ReleaseAction.new(
          id: "yz-bucket-2-3", line: "GD-07/2026-09-01 笔组 {Y,Z} 合计档带",
          scope: [Y, Z], format: "standard_bucket", label: "Y+Z：2至3（原草稿固定档带）",
          fact: Fact.new(:band, [Y, Z], source: "本次出件·原草稿", lo: 2, hi: 3),
          weight: 100, truth_value: 2
        ),
        ReleaseAction.new(
          id: "yz-interval-1-3", line: "GD-07/2026-09-01 笔组 {Y,Z} 合计档带",
          scope: [Y, Z], format: "integer_interval", label: "Y+Z：1至3（放宽档带）",
          fact: Fact.new(:band, [Y, Z], source: "本次出件·复核选定", lo: 1, hi: 3),
          weight: 72, truth_value: 2
        ),
        ReleaseAction.new(
          id: "yz-interval-1-2", line: "GD-07/2026-09-01 笔组 {Y,Z} 合计档带",
          scope: [Y, Z], format: "integer_interval", label: "Y+Z：1至2（收窄宽档）",
          fact: Fact.new(:band, [Y, Z], source: "本次出件·备选", lo: 1, hi: 2),
          weight: 68, truth_value: 2
        ),
        ReleaseAction.new(
          id: "yz-interval-0-2", line: "GD-07/2026-09-01 笔组 {Y,Z} 合计档带",
          scope: [Y, Z], format: "integer_interval", label: "Y+Z：0至2（下放宽档）",
          fact: Fact.new(:band, [Y, Z], source: "本次出件·备选", lo: 0, hi: 2),
          weight: 64, truth_value: 2
        ),
        ReleaseAction.new(
          id: "yz-withhold", line: "GD-07/2026-09-01 笔组 {Y,Z} 合计档带",
          scope: [Y, Z], format: "withhold", label: "Y+Z：该细格档带不发（并入退租结算总表核对）",
          fact: nil, weight: 0, truth_value: 2
        )
      ]
      [yz_candidates]
    end

    # Joint decision space for the whole GD-07/2026-09-01 issued group:
    # the audited {Y,Z} band, the Rollup cell-level {X,Y,Z} total band, and
    # the exact cell positive-count column. Every combination is evaluated
    # against the SAME joined evidence (old tables + all issued lines).
    def self.full_release_lines
      yz_line = release_lines.first
      cell_band_line = [
        ReleaseAction.new(
          id: "xyz-bucket-4-5", line: "GD-07/2026-09-01 整格 {X,Y,Z} 合计档带",
          scope: [X, Y, Z], format: "standard_bucket", label: "X+Y+Z：4至5（原 Rollup 固定档带）",
          fact: Fact.new(:band, [X, Y, Z], source: "本次出件·原草稿", lo: 4, hi: 5),
          weight: 100, truth_value: 4
        ),
        ReleaseAction.new(
          id: "xyz-interval-3-5", line: "GD-07/2026-09-01 整格 {X,Y,Z} 合计档带",
          scope: [X, Y, Z], format: "integer_interval", label: "X+Y+Z：3至5（放宽档带）",
          fact: Fact.new(:band, [X, Y, Z], source: "本次出件·备选", lo: 3, hi: 5),
          weight: 72, truth_value: 4
        ),
        ReleaseAction.new(
          id: "xyz-interval-2-5", line: "GD-07/2026-09-01 整格 {X,Y,Z} 合计档带",
          scope: [X, Y, Z], format: "integer_interval", label: "X+Y+Z：2至5（复核选定宽档）",
          fact: Fact.new(:band, [X, Y, Z], source: "本次出件·复核选定", lo: 2, hi: 5),
          weight: 64, truth_value: 4
        ),
        ReleaseAction.new(
          id: "xyz-band-withhold", line: "GD-07/2026-09-01 整格 {X,Y,Z} 合计档带",
          scope: [X, Y, Z], format: "withhold", label: "X+Y+Z：整格档带不发",
          fact: nil, weight: 0, truth_value: 4
        )
      ]
      positive_line = [
        ReleaseAction.new(
          id: "xyz-positive-exact-2", line: "GD-07/2026-09-01 整格正读数笔数",
          scope: [X, Y, Z], format: "exact_integer_count", label: "正读数笔数：2（仅 X、Y 读数>0）",
          fact: Fact.new(:positive_count, [X, Y, Z], source: "本次出件·正读数笔数列", value: 2),
          weight: 80, truth_value: 2
        ),
        ReleaseAction.new(
          id: "xyz-positive-withhold", line: "GD-07/2026-09-01 整格正读数笔数",
          scope: [X, Y, Z], format: "withhold", label: "整格正读数笔数不发",
          fact: nil, weight: 0, truth_value: 2
        )
      ]
      [yz_line, cell_band_line, positive_line]
    end

    def self.run
      audit_case = build_case
      o1, o2 = old_facts
      naive = naive_band_fact

      # 阶段一（题面“单看这两份”）：旧账 X+Z=2 ＋ 本次档带 Y+Z∈[2,3]
      stage_two_sources = audit_case.audit([o1, naive])
      # 旧表两列合并：X+Z=2 ＋ 正读数笔数 pos(Y,Z)=1
      stage_old_combined = audit_case.audit([o1, o2])
      # 再并入本次原草稿档带：题面的塌陷组合
      stage_collapsed = audit_case.audit([o1, o2, naive])

      selector = ReleaseSelector.new(audit_case, release_lines, diagnostics: [
        ProtectedItem.new("diag_sum_Y_plus_Z", :sum, vars: [Y, Z])
      ])
      selection = selector.search

      full_selector = ReleaseSelector.new(audit_case, full_release_lines, diagnostics: [
        ProtectedItem.new("diag_sum_Y_plus_Z", :sum, vars: [Y, Z]),
        ProtectedItem.new("diag_sum_X_plus_Y_plus_Z", :sum, vars: [X, Y, Z])
      ])
      full_selection = full_selector.search

      {
        stage_two_sources: stage_two_sources,
        stage_old_combined: stage_old_combined,
        stage_collapsed: stage_collapsed,
        selection: selection,
        full_selection: full_selection
      }
    end
  end
end

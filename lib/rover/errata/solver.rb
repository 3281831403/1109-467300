# frozen_string_literal: true

require "set"

require_relative "cell_ref"
require_relative "exact_value"
require_relative "shard"
require_relative "window"
require_relative "work_order"
require_relative "issue"
require_relative "result"

module Rover
  module Errata
    # Builds the exact constraint graph for one work order, propagates values
    # through difference equations, checks declared-type representability and
    # classifies each connected segment as solved / under-anchored / invalid.
    #
    # The reconciler is fully dry-run: it never writes to a shard. All hard
    # problems are collected before any result is returned so callers can
    # report every involved window, cell and reason.
    class Reconciler
      Equation = Struct.new(:left, :right, :delta, :windows, :entries, :index, keyword_init: true)

      def initialize(volume, order)
        @volume = volume
        @order = WorkOrder.coerce(order)
        @issues = []
        @segments = []
        @readings = {}
        @fixed = {} # CellRef => [Rational, source_description]
        @adjacency = Hash.new { |h, k| h[k] = [] }
        @ref_windows = Hash.new { |h, k| h[k] = Set.new }
        @issue_keys = Set.new
      end

      def run
        equations = build_equations
        collect_cell_health(equations)
        build_graph(equations)
        components = connected_components

        components.each do |refs|
          solve_component(refs)
        end

        status =
          if @issues.any?
            :rejected
          elsif @segments.any?
            :pending
          else
            :accepted
          end

        writes = build_writes

        ReconciliationResult.new(
          status: status,
          volume: @volume,
          order: @order,
          issues: @issues,
          segments: @segments,
          writes: writes,
          assignments: @assignments || {}
        )
      end

      private

      def build_equations
        equations = []
        @order.corrections.each do |correction|
          if correction.is_a?(LineDifferenceCorrection)
            begin
              correction = correction.resolved(@volume)
            rescue ErrataError => e
              add_issue(:unknown_window_or_entry,
                        "Line-referenced correction could not be resolved: #{e.message}",
                        windows: [correction.window].compact,
                        cells: [],
                        details: {entry: correction.entry_id, delta: correction.delta.inspect})
              next
            end
          end

          case correction
          when AbsoluteCorrection
            value = correction.exact_value
            if value.nil?
              add_issue(:invalid_directive,
                        "Absolute correction on #{correction.cell} has a non-numeric/non-finite value: #{correction.value.inspect}",
                        windows: correction.window ? [correction.window] : [],
                        cells: [correction.cell],
                        details: {correction_index: correction.index})
            else
              add_fixed(correction.cell, value, "absolute correction ##{correction.index}")
            end
          when DifferenceCorrection
            delta = correction.exact_delta
            if delta.nil?
              add_issue(:invalid_directive,
                        "Difference correction #{correction.left} - #{correction.right} has an invalid exact delta: #{correction.delta.inspect}",
                        windows: correction.window ? [correction.window] : [],
                        cells: [correction.left, correction.right],
                        details: {correction_index: correction.index})
              next
            end
            windows = correction.window ? [correction.window] : []
            entries = correction.entry_id ? [{window: correction.window, entry: correction.entry_id}] : []
            equations << Equation.new(
              left: correction.left, right: correction.right, delta: delta,
              windows: windows, entries: entries, index: correction.index
            )
          end
        end

        @order.sealed.each do |ref|
          reading = read_cell_safe(ref)
          if reading&.numeric?
            add_fixed(ref, reading.exact, "sealed value")
          elsif reading&.null? || reading&.nan? || reading&.state == :non_finite
            # A sealed unreadable cell is reported when it also participates
            # in a difference equation during health collection.
            @sealed_unreadable ||= []
            @sealed_unreadable << reading
          end
        end

        equations
      end

      def add_fixed(ref, value, source)
        existing = @fixed[ref]
        if existing && existing.first != value
          add_issue(:contradictory_constraint,
                    "Cell #{ref} is fixed to #{existing.first.inspect} (#{existing.last}) " \
                    "and also to #{value.inspect} (#{source})",
                    cells: [ref], details: {existing: existing.first.to_s, conflicting: value.to_s})
          return
        end
        @fixed[ref] = [value, source]
      end

      def collect_cell_health(equations)
        equation_refs = Set.new
        equations.each do |eq|
          equation_refs << eq.left << eq.right
          eq.windows.each { |w| @ref_windows[eq.left] << w; @ref_windows[eq.right] << w }
        end

        all_refs = equation_refs.to_a | @fixed.keys | @order.sealed
        all_refs.each do |ref|
          shard = @volume.shard(ref.shard)
          if shard.nil?
            add_issue(:missing_shard, "No original shard registered as #{ref.shard.inspect} for cell #{ref}",
                     windows: @ref_windows[ref].to_a, cells: [ref])
            next
          end
          unless shard.column?(ref.column)
            add_issue(:missing_column,
                      "Shard #{ref.shard} has no column #{ref.column.inspect} referenced by #{ref}",
                      windows: @ref_windows[ref].to_a, cells: [ref],
                      details: {shard: ref.shard, column: ref.column, available_columns: shard.frame.keys})
            next
          end
          if ref.row.negative? || ref.row >= shard.row_count
            add_issue(:row_out_of_range,
                      "Cell #{ref} row #{ref.row} is outside shard #{ref.shard} (#{shard.row_count} rows)",
                      windows: @ref_windows[ref].to_a, cells: [ref])
            next
          end

          reading = shard.read(ref)
          @readings[ref] = reading
          next unless equation_refs.include?(ref)

          code = reading.problem_code
          next unless code

          reason =
            case reading.state
            when :null then "original cell is empty (null)"
            when :nan then "original float64 cell is NaN"
            when :non_finite then "original cell is non-finite (#{reading.raw.inspect})"
            when :non_numeric then "original cell is not numeric (#{reading.raw.inspect})"
            end
          add_issue(code,
                    "Difference correction touches #{ref}, whose original reading #{reason}; " \
                    "an exact difference cannot be signed through this cell",
                    windows: @ref_windows[ref].to_a, cells: [ref],
                    details: {state: reading.state, raw: reading.raw.inspect, type: reading.type})
        end
      end

      def read_cell_safe(ref)
        shard = @volume.shard(ref.shard)
        return nil unless shard && shard.column?(ref.column) && ref.row < shard.row_count
        shard.read(ref)
      rescue StandardError
        nil
      end

      def build_graph(equations)
        equations.each do |eq|
          # left - right = delta  =>  v(right) = v(left) - delta
          @adjacency[eq.left] << [eq.right, -eq.delta, eq]
          #                         v(left) = v(right) + delta
          @adjacency[eq.right] << [eq.left, eq.delta, eq]
        end
      end

      def connected_components
        seen = Set.new
        components = []
        nodes = @adjacency.keys.to_a | @fixed.keys
        nodes.each do |start|
          next if seen.include?(start)
          component = []
          queue = [start]
          seen << start
          until queue.empty?
            node = queue.shift
            component << node
            @adjacency[node].each do |neighbor, _offset, _eq|
              next if seen.include?(neighbor)
              seen << neighbor
              queue << neighbor
            end
          end
          components << component
        end
        components
      end

      def solve_component(refs)
        fixed_here = refs.select { |ref| @fixed.key?(ref) }

        if fixed_here.any?
          solve_anchored_component(refs, fixed_here)
        else
          solve_under_anchored_component(refs)
        end
      end

      def solve_anchored_component(refs, fixed_refs)
        values = {}
        queue = []
        fixed_refs.each do |ref|
          values[ref] = @fixed[ref].first
          queue << ref
        end

        until queue.empty?
          node = queue.shift
          known = values[node]
          @adjacency[node].each do |neighbor, offset, eq|
            expected = known + offset
            if values.key?(neighbor)
              if values[neighbor] != expected
                report_contradiction(eq, node, neighbor, values[neighbor], expected)
              end
            else
              values[neighbor] = expected
              queue << neighbor
            end
          end
        end

        @assignments ||= {}
        values.each { |ref, value| @assignments[ref] = value }
        validate_representability(values)
      end

      def solve_under_anchored_component(refs)
        root = refs.first
        offsets = {root => Rational(0)}
        queue = [root]

        until queue.empty?
          node = queue.shift
          base = offsets[node]
          @adjacency[node].each do |neighbor, offset, eq|
            expected_offset = base + offset
            if offsets.key?(neighbor)
              if offsets[neighbor] != expected_offset
                report_contradiction(eq, node, neighbor, offsets[neighbor], expected_offset)
              end
            else
              offsets[neighbor] = expected_offset
              queue << neighbor
            end
          end
        end

        analysis = AnchorAnalysis.analyze(refs, offsets, @volume, @readings)

        case analysis[:kind]
        when :unique
          assignment = analysis[:assignment]
          @assignments ||= {}
          assignment.each { |ref, value| @assignments[ref] = value }
          validate_representability(assignment)
        when :ambiguous
          segment = PendingSegment.new(
            id: "segment-#{@segments.size + 1}",
            reason: :under_anchored,
            cells: refs,
            windows: refs.flat_map { |ref| @ref_windows[ref].to_a }.uniq,
            equations: equation_descriptions(refs),
            candidate_assignments: analysis[:candidates].first(2),
            details: {
              distinct_legal_assignments: analysis[:candidates].size,
              offsets: offsets.transform_keys(&:to_s).transform_values(&:to_s),
              note: "segment has no sealed cell or absolute anchor and more than one legal original value satisfies the exact differences"
            }
          )
          @segments << segment
        when :infeasible
          add_issue(:no_legal_assignment,
                    "Segment #{refs.map(&:to_s).join(", ")} has difference constraints that no declared-type " \
                    "original values can satisfy",
                    windows: refs.flat_map { |ref| @ref_windows[ref].to_a }.uniq,
                    cells: refs,
                    details: {offsets: offsets.transform_keys(&:to_s).transform_values(&:to_s)})
        else
          segment = PendingSegment.new(
            id: "segment-#{@segments.size + 1}",
            reason: :insufficient_anchors,
            cells: refs,
            windows: refs.flat_map { |ref| @ref_windows[ref].to_a }.uniq,
            equations: equation_descriptions(refs),
            details: {offsets: offsets.transform_keys(&:to_s).transform_values(&:to_s)}
          )
          @segments << segment
        end
      end

      def validate_representability(values)
        values.each do |ref, value|
          shard = @volume.shard(ref.shard)
          next unless shard && shard.column?(ref.column)
          type = shard.type_of(ref.column)
          next if Exact.representable?(type, value)

          if Exact::INTEGER_TYPES.include?(type) && value.denominator != 1
            code = :unrepresentable_value
            reason = "solved value #{value.inspect} is not an integer for #{type} cell"
          elsif Exact::INTEGER_TYPES.include?(type)
            code = :value_out_of_range
            low, high = Exact::INTEGER_TYPE_RANGES[type]
            reason = "solved value #{value.numerator} is outside #{type} range [#{low}, #{high}]"
          else
            code = :unrepresentable_value
            preview = Exact.encoded_preview(type, value)
            reason = "solved exact value #{value.inspect} is not exactly representable as #{type}; " \
                     "encoding would reopen as #{preview[:encoded].inspect} (exact #{preview[:exact_rational].inspect})"
          end

          add_issue(code, "Cell #{ref} cannot receive the required correction: #{reason}",
                    windows: @ref_windows[ref].to_a, cells: [ref],
                    details: {
                      type: type,
                      solved_exact: value.to_s,
                      encoded_preview: Exact.encoded_preview(type, value)
                    })
        end
      end

      def build_writes
        @assignments ||= {}
        @assignments.filter_map do |ref, value|
          reading = @readings[ref]
          old = reading&.numeric? ? reading.exact : nil
          next if old == value

          shard = @volume.shard(ref.shard)
          type = shard&.type_of(ref.column) || reading&.type
          Write.new(ref: ref, value: value, old_value: old, type: type)
        end.sort_by { |write| [write.ref.shard, write.ref.column, write.ref.row] }
      end

      def report_contradiction(eq, node, neighbor, existing, expected)
        windows = eq.windows
        cells = [eq.left, eq.right]
        add_issue(:contradictory_constraint,
                  "Corrections cannot hold together: #{eq.left} - #{eq.right} = #{eq.delta.inspect} " \
                  "conflicts with the other constraints (computed #{neighbor} = #{expected.inspect}, " \
                  "already fixed/derived as #{existing.inspect})",
                  windows: windows, cells: cells,
                  details: {correction_index: eq.index, delta: eq.delta.to_s})
      end

      def equation_descriptions(refs)
        ref_set = Set.new(refs)
        seen = Set.new
        @adjacency.each_value do |edges|
          edges.each do |_neighbor, _offset, eq|
            next if seen.include?(eq)
            seen << eq
            next unless ref_set.include?(eq.left) || ref_set.include?(eq.right)
            {left: eq.left.to_s, right: eq.right.to_s, delta: eq.delta.to_s, windows: eq.windows}
          end
        end
      end

      def add_issue(code, message, windows: [], cells: [], details: {})
        issue = Issue.new(code, message, windows: windows, cells: cells, details: details)
        key = [issue.code, issue.cells.map(&:key).sort, issue.windows.sort, issue.message]
        return if @issue_keys.include?(key)
        @issue_keys << key
        @issues << issue
      end
    end

    # Finds legal assignments for a component with no fixed anchor.
    # All-integer components with integral offsets are solved by exact interval
    # intersection; mixed/float components use targeted candidate roots.
    module AnchorAnalysis
      module_function

      def analyze(refs, offsets, volume, readings)
        integerish = refs.all? do |ref|
          shard = volume.shard(ref.shard)
          type = shard&.type_of(ref.column)
          Exact::INTEGER_TYPES.include?(type)
        end
        integral_offsets = offsets.values.all? { |offset| offset.denominator == 1 }

        if integerish && integral_offsets
          analyze_integer_interval(refs, offsets, volume)
        else
          analyze_candidates(refs, offsets, volume, readings)
        end
      end

      def analyze_integer_interval(refs, offsets, volume)
        lower = -Float::INFINITY
        upper = Float::INFINITY
        refs.each do |ref|
          type = volume.shard(ref.shard).type_of(ref.column)
          low, high = Exact::INTEGER_TYPE_RANGES[type]
          offset = offsets[ref]
          # low <= root + offset <= high  (root is the value of refs.first,
          # whose own offset is 0 and whose type is an integer too)
          lower = [lower, Rational(low) - offset].max
          upper = [upper, Rational(high) - offset].min
        end

        if lower > upper
          {kind: :infeasible}
        elsif lower == upper
          root_value = lower
          assignment = refs.to_h { |ref| [ref, root_value + offsets[ref]] }
          {kind: :unique, assignment: assignment}
        else
          candidates = [lower, lower + 1].map do |root_value|
            refs.to_h { |ref| [ref, root_value + offsets[ref]] }
          end
          {kind: :ambiguous, candidates: candidates}
        end
      end

      def analyze_candidates(refs, offsets, volume, readings)
        root = refs.first
        candidates_roots = []
        push_root = lambda do |value|
          rational = value.is_a?(Rational) ? value : Exact.rational(value)
          candidates_roots << rational
        rescue ArgumentError
          nil
        end

        push_root.(readings[root]&.exact) if readings[root]&.numeric?
        push_root.(Rational(0))
        push_root.(Rational(1))
        push_root.(Rational(-1))

        refs.each do |ref|
          reading = readings[ref]
          push_root.(reading.exact - offsets[ref]) if reading&.numeric?
          shard = volume.shard(ref.shard)
          type = shard&.type_of(ref.column)
          if Exact::INTEGER_TYPES.include?(type)
            low, high = Exact::INTEGER_TYPE_RANGES[type]
            push_root.(Rational(low) - offsets[ref])
            push_root.(Rational(high) - offsets[ref])
          end
        end

        legal = []
        seen_assignments = Set.new
        candidates_roots.uniq.each do |root_value|
          assignment = refs.to_h { |ref| [ref, root_value + offsets[ref]] }
          next unless assignment_legal?(assignment, volume)
          key = assignment.map { |ref, value| [ref.key, value.to_s] }.sort
          next if seen_assignments.include?(key)
          seen_assignments << key
          legal << assignment
        end

        if legal.size >= 2
          {kind: :ambiguous, candidates: legal}
        elsif legal.size == 1
          {kind: :unique, assignment: legal.first}
        else
          {kind: :unknown}
        end
      end

      def assignment_legal?(assignment, volume)
        assignment.all? do |ref, value|
          shard = volume.shard(ref.shard)
          next false unless shard
          type = shard.type_of(ref.column)
          Exact.representable?(type, value)
        end
      end
    end
  end
end

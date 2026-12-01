require 'date'

module EDTF
  module Almanac

    # Raised when a submitted count vector cannot be produced by one almanac.
    class Inconsistent < ArgumentError
      attr_reader :explanation

      def initialize(explanation)
        @explanation = explanation
        super(explanation.summary)
      end
    end

    # One stretch of the calendar on which nothing changes: every day lies in
    # the same windows, none of it is a fixed day, and the same orders can
    # choose it.  Keeping atoms instead of days is what lets a closed range
    # over thousands of years pass through the solver.
    class Atom
      attr_reader :index, :from, :to, :mask, :choices, :length

      def initialize(index:, from:, to:, mask:, choices:)
        @index = index
        @from = from
        @to = to
        @mask = mask
        @choices = choices.freeze
        @length = to - from + 1
        freeze
      end

      def window?(index)
        mask.anybits?(1 << index)
      end

      def window_indexes
        result = []
        value = mask
        bit = 0
        while value.positive?
          result << bit if value.odd?
          value >>= 1
          bit += 1
        end
        result
      end

      # At most one distinct day per reaching order can be used here.
      def capacity
        [length, choices.length].min
      end

    end

    # The solver behind a settlement.
    #
    # Model
    # -----
    # Each original order with bracketed records contributes exactly one
    # chosen day, taken from the intersection of its records.  Braced records
    # contribute every day they list.  A window's count is the number of
    # distinct days on which anything happened inside that window.
    #
    # Windows only count: a choice may be placed on a fixed day or outside
    # every window and then adds nothing; different orders may also share a
    # day.  Neither is forbidden.
    #
    # Candidate days are cut into atoms along every window and record
    # boundary.  The search chooses, for each atom, how many distinct days
    # are used there.  The number is bounded by the atom length and by the
    # number of orders that can reach it, never by the length of a range.
    # Window equations are sums over the atoms inside that window.  Once the
    # per-atom day counts are fixed, a bipartite matching decides which
    # orders supply those distinct days; orders left over may share a used
    # day, sit on a fixed day, or stay outside the windows.
    class Solver
      attr_reader :records, :windows, :choices, :fixed_days, :atoms

      def initialize(records, windows, diagnose: true)
        @records = records
        @windows = windows
        @diagnose = diagnose

        @fixed_days = DaySet.new(
          records.select(&:fixed?).flat_map { |record| record.days.intervals }
        )
        @choices = build_choices(records)
        @atoms = build_atoms
        link_choices
      end

      # Returns a Solution, or raises Inconsistent with an Explanation.
      def solve
        if @windows.any? { |window| window.expected.nil? }
          raise ArgumentError, 'every window needs an expected count'
        end

        @needs = @windows.map { |window|
          window.expected - fixed_in(window)
        }

        precheck!
        selected = nil
        found = search(0, @needs.dup, Array.new(@atoms.length, 0)) do |candidate|
          selected = try_assign(candidate)
          !selected.nil?
        end
        raise failure unless found

        verify!(selected)

        Solution.new(
          choices: @choices,
          selected: selected,
          atoms: @atoms,
          windows: @windows,
          fixed_days: @fixed_days,
          records: @records
        )
      end

      # Solves a subset of windows.  Returns nil when that subset alone
      # cannot be satisfied; used to find a small conflicting core.
      def solve_subset(indexes)
        subset = indexes.map { |index| @windows[index] }
        Solver.new(@records, subset, diagnose: false).solve
      rescue Inconsistent
        nil
      end

      private

      # -- building ---------------------------------------------------------

      def build_choices(records)
        groups = {}
        solo = 0

        records.select(&:choice?).each do |record|
          key =
            if record.order
              "order:#{record.order}"
            else
              solo += 1
              "record:#{record.index}"
            end
          (groups[key] ||= []) << record
        end

        groups.map do |key, group|
          days = group.map(&:days).reduce { |memo, set| memo.intersection(set) }

          Choice.new(
            key: key.delete_prefix('order:'),
            orders: group.map(&:index),
            records: group,
            days: days,
            options: [],
            zero_days: DaySet.new
          )
        end
      end

      def build_atoms
        points = @windows.flat_map { |window| [window.from, window.to + 1] }
        @records.each do |record|
          record.days.intervals.each do |first, last|
            points << first << (last + 1)
          end
        end
        points = points.sort.uniq

        atoms = []
        points.each_cons(2) do |first, stop|
          from = first
          to = stop - 1
          next if to < from

          # Atoms hold only days that are not already fixed; a fixed day adds
          # nothing to a count, so it is handled as a zero option.
          next if DaySet.range(from, to).intersect?(@fixed_days)

          mask = 0
          @windows.each_with_index do |window, index|
            mask |= (1 << index) if window.from <= from && to <= window.to
          end
          next if mask.zero?

          available = @choices.select { |choice| choice.days.include?(from) }
          next if available.empty?

          atoms << Atom.new(
            index: atoms.length,
            from: from,
            to: to,
            mask: mask,
            choices: available
          )
        end

        atoms
      end

      def link_choices
        window_days = DaySet.new(
          @windows.map { |window| [window.from, window.to] }
        )

        @choices.each do |choice|
          choice.zero_days =
            choice.days.intersection(@fixed_days)
              .union(choice.days.difference(window_days))
          choice.options = @atoms.select { |atom| atom.choices.include?(choice) }
        end
      end

      # -- necessary conditions --------------------------------------------

      def precheck!
        @choices.each do |choice|
          next unless choice.days.empty?

          raise Inconsistent.new(
            Explanation.new(
              kind: :empty_candidate,
              summary: "order #{choice.key} has no candidate day",
              details: [
                "order #{choice.key}: its bracketed records " \
                  "#{choice.records.map(&:edtf).join(', ')} do not overlap"
              ],
              orders: [order_diagnostic(choice)]
            )
          )
        end

        @choices.each do |choice|
          next unless choice.options.empty? && choice.zero_days.empty?

          raise Inconsistent.new(
            Explanation.new(
              kind: :empty_candidate,
              summary: "order #{choice.key} has no usable candidate day",
              details: ["order #{choice.key}: no candidate day can be used"],
              orders: [order_diagnostic(choice)]
            )
          )
        end

        @windows.each_with_index do |window, index|
          fixed = fixed_in(window)

          if fixed > window.expected
            raise Inconsistent.new(
              Explanation.new(
                kind: :fixed_exceeds,
                summary: "window #{window.name} already has too many fixed days",
                details: [
                  "window #{window.name} (#{window.edtf}): expected " \
                    "#{window.expected}, fixed days already supply #{fixed}"
                ],
                windows: [window_diagnostic(index, [index])],
                conflict: [window.name]
              )
            )
          end

          maximum = maximum_additions(index)
          next unless fixed + maximum < window.expected

          raise Inconsistent.new(
            Explanation.new(
              kind: :too_few_candidates,
              summary: "window #{window.name} cannot reach its count",
              details: [
                "window #{window.name} (#{window.edtf}): expected " \
                  "#{window.expected}, fixed #{fixed}, at most #{maximum} " \
                  'more distinct day(s) can be added by the orders',
                *candidate_lines(index, [index])
              ],
              windows: [window_diagnostic(index, [index])],
              orders: diagnostic_orders([index]),
              conflict: [window.name]
            )
          )
        end
      end

      # The number of distinct days the window can gain: no order can add
      # more than one day there, and only its non-fixed candidate days count.
      def maximum_additions(index)
        window = @windows[index]
        range = DaySet.range(window.from, window.to)
        addable = DaySet.new(
          @choices.flat_map { |choice|
            choice.days.difference(@fixed_days).intersection(range).intervals
          }
        )
        contributors = @choices.count { |choice|
          choice.days.difference(@fixed_days).intersect?(range)
        }

        [addable.size, contributors].min
      end

      # -- search over per-atom distinct-day counts -------------------------

      # Depth-first search for x, where x[k] is the number of distinct days
      # used in atom k.  Every window must receive exactly its remaining need.
      # A candidate is handed to the block, which either accepts it (and
      # returns true) or rejects it, so the search can back out of a count
      # vector that no matching of orders can realise.
      def search(index, remaining, chosen, &check)
        if index == @atoms.length
          return remaining.all?(&:zero?) && yield(chosen.dup) ? chosen : nil
        end

        return nil if remaining.any?(&:negative?)
        return nil unless suffix_possible?(index, remaining)

        atom = @atoms[index]
        high = atom.capacity
        atom.window_indexes.each { |window_index| high = [high, remaining[window_index]].min }

        high.downto(0) do |count|
          reduced = remaining.dup
          atom.window_indexes.each { |window_index| reduced[window_index] -= count }
          next if reduced.any?(&:negative?)
          next unless suffix_possible?(index + 1, reduced)

          chosen[index] = count
          result = search(index + 1, reduced, chosen, &check)
          return result if result

          chosen[index] = 0
        end

        nil
      end

      def suffix_possible?(index, remaining)
        @suffix ||= {}
        @suffix[index] ||= begin
          sums = Array.new(@windows.length, 0)
          @atoms[index..].each do |atom|
            atom.window_indexes.each { |window_index| sums[window_index] += atom.capacity }
          end
          sums
        end

        @suffix[index].each_with_index.all? { |maximum, window_index|
          remaining[window_index] <= maximum
        }
      end

      # -- assigning orders to days ----------------------------------------

      # x[k] distinct days are used in atom k.  A matching picks distinct
      # orders to occupy them; any other order may share one of those days,
      # take a fixed day, or stay outside the windows.  Returns nil when no
      # such placement exists, so the count search can try another vector.
      def try_assign(x)
        positive = @atoms.each_index.select { |index| x[index].positive? }
        tokens = positive.sum { |index| x[index] }

        matched = match_orders(positive, x)
        return nil unless matched && matched.length == tokens

        used_days = positive.to_h do |atom_index|
          atom = @atoms[atom_index]
          [atom_index, (atom.from...(atom.from + x[atom_index])).to_a]
        end

        selected = {}
        offsets = Hash.new(0)

        matched.each do |(atom_index, choice)|
          selected[choice] = used_days[atom_index][offsets[atom_index]]
          offsets[atom_index] += 1
        end

        @choices.each do |choice|
          next if selected.key?(choice)

          if choice.zero_days.any?
            selected[choice] = choice.zero_days.first
            next
          end

          atom_index = positive.find { |index| @atoms[index].choices.include?(choice) }
          return nil unless atom_index

          selected[choice] = used_days[atom_index].first
        end

        selected
      end

      # Maximum bipartite matching between positive atoms (with x[k] token
      # copies) and the orders that can reach them.  Returns [[atom, choice]]
      # pairs or nil.
      def match_orders(positive, x)
        choice_index = @choices.each_with_index.to_h
        adjacency = positive.to_h do |atom_index|
          [atom_index, @atoms[atom_index].choices.map { |choice|
            [choice_index.fetch(choice), choice]
          }]
        end

        position = {} # choice index -> atom index

        positive.each do |atom_index|
          x[atom_index].times do
            visited = {}
            return nil unless augment(atom_index, adjacency, position, visited)
          end
        end

        position.map { |index, atom_index|
          [atom_index, @choices[index]]
        }
      end

      def augment(atom_index, adjacency, position, visited)
        adjacency[atom_index].each do |(index, _choice)|
          next if visited[index]

          visited[index] = true
          previous = position[index]
          if previous.nil? || augment(previous, adjacency, position, visited)
            position[index] = atom_index
            return true
          end
        end

        false
      end

      def verify!(selected)
        chosen_days = DaySet.new(
          selected.values.map { |day| [day, day] }
        )
        all_days = chosen_days.union(@fixed_days)

        @windows.each do |window|
          count = all_days.count_in(window.from, window.to)
          next if count == window.expected

          raise "internal error: window #{window.name} has #{count} days, " \
            "expected #{window.expected}"
        end
      end

      # -- failures ---------------------------------------------------------

      def failure
        return Inconsistent.new(
          Explanation.new(
            kind: :counts_inconsistent,
            summary: 'the submitted counts cannot come from one almanac',
            details: ['the windows do not admit one consistent assignment']
          )
        ) unless @diagnose

        core = conflicting_core
        full = core || (0...@windows.length).to_a
        shown = full.first(12)

        details = []
        if full.length > 1
          details << "windows #{full.map { |index| @windows[index].name }.join(', ')} " \
            'cannot hold together'
        end

        shown.each do |index|
          window = @windows[index]
          fixed = fixed_in(window)
          needed = window.expected - fixed
          details << "window #{window.name} (#{window.edtf}): expected " \
            "#{window.expected}, fixed #{fixed}, needs #{needed} more " \
            'distinct day(s)'
          details.concat(candidate_lines(index, full))
        end

        if shown.length < full.length
          details << "... #{full.length - shown.length} further window(s) " \
            'omitted from this report'
        end

        Inconsistent.new(
          Explanation.new(
            kind: :counts_inconsistent,
            summary: 'the submitted counts cannot come from one almanac',
            details: details,
            windows: shown.map { |index| window_diagnostic(index, full) },
            orders: diagnostic_orders(full),
            conflict: full.map { |index| @windows[index].name }
          )
        )
      end

      # The smallest conflicting set of windows is useful to a reader, but an
      # exhaustive search over all subsets is exponential.  One window first,
      # then two bounded greedy deletion passes.  When a single order is what
      # pins two windows together, deletion leaves exactly those windows.
      CORE_BUDGET = 64
      CORE_WINDOWS = 24

      def conflicting_core
        return [0] if @windows.length == 1

        (0...@windows.length).each do |index|
          return [index] if solve_subset([index]).nil?
        end

        # With many windows, deletion is quadratic and the conflict is often
        # the whole set (a chain of orders and windows).  Report the whole set
        # then; it is still known to be inconsistent.
        return (0...@windows.length).to_a if @windows.length > CORE_WINDOWS

        @core_budget = CORE_BUDGET
        forward = delete_greedily((0...@windows.length).to_a)
        @core_budget = CORE_BUDGET
        backward = delete_greedily((0...@windows.length).to_a.reverse)
        [forward, backward].min_by { |core| [core.length, core] }
      end

      def delete_greedily(core)
        stable = false

        until stable || @core_budget <= 0
          stable = true
          core.each do |index|
            break if @core_budget <= 0

            trial = core - [index]
            next if trial.empty? || !solve_subset(trial).nil?

            @core_budget -= 1
            core = trial
            stable = false
            break
          end
        end

        core
      end

      # Lines describing the orders that can add a day to a window, and where
      # else their one chosen day could fall.  This is what lets a reader see
      # two windows fighting over one order.  The report only names orders
      # that are pinned to a single day in some window; open-ended overlap is
      # summarised instead of listing every order.
      def candidate_lines(index, core)
        range = DaySet.range(@windows[index].from, @windows[index].to)
        lines = []

        @choices.each do |choice|
          addable = choice.days.difference(@fixed_days).intersection(range)
          next if addable.empty?

          others = core.reject { |other| other == index }.filter_map do |other|
            window = @windows[other]
            days = choice.days.difference(@fixed_days)
              .intersection(DaySet.range(window.from, window.to))
            "#{format_days(days)} in #{window.name}" if days.size == 1
          end
          next unless others.length == 1

          lines << "order #{choice.key} can add #{format_days(addable)} to " \
            "#{@windows[index].name}, but its one day can instead be " \
            "#{others.first}"
        end

        return lines if lines.length <= 20

        lines.first(20) + ["... and #{lines.length - 20} more orders"]
      end

      # Keep JSON reports bounded: only orders with candidates in the core
      # windows are listed, and no more than 200 of them.
      def diagnostic_orders(indexes)
        ranges = indexes.map { |index|
          DaySet.range(@windows[index].from, @windows[index].to)
        }

        selected = @choices.select do |choice|
          ranges.any? { |range| choice.days.intersect?(range) }
        end

        selected = selected.sort_by(&:key).first(200)
        selected.map { |choice| order_diagnostic(choice, indexes) }
      end

      def fixed_in(window)
        @fixed_days.count_in(window.from, window.to)
      end

      def window_diagnostic(index, core)
        window = @windows[index]
        {
          'name' => window.name,
          'edtf' => window.edtf,
          'from' => window.from_date,
          'to' => window.to_date,
          'expected' => window.expected,
          'fixed' => fixed_in(window),
          'needed' => window.expected - fixed_in(window),
          'candidates' => window_candidates(window, core)
        }
      end

      def window_candidates(window, core)
        @choices.filter_map { |choice|
          days = choice.days.difference(@fixed_days)
            .intersection(DaySet.range(window.from, window.to))
          next if days.empty?

          {
            'order' => choice.key,
            'edtf' => choice.records.map(&:edtf),
            'days' => format_days(days),
            'also_in' => core.filter_map { |other|
              other_window = @windows[other]
              next if other_window.equal?(window)

              other_days = choice.days.difference(@fixed_days)
                .intersection(DaySet.range(other_window.from, other_window.to))
              other_window.name unless other_days.empty?
            }
          }
        }.first(200)
      end

      def order_diagnostic(choice, core = nil)
        hash = {
          'order' => choice.key,
          'edtf' => choice.records.map(&:edtf),
          'sources' => choice.records.map(&:source).compact,
          'records' => choice.orders,
          'candidates' => format_days(choice.days),
          'fixed_or_outside' => format_days(choice.zero_days)
        }

        if core
          hash['windows'] = core.to_h do |index|
            window = @windows[index]
            days = choice.days.difference(@fixed_days)
              .intersection(DaySet.range(window.from, window.to))
            [window.name, format_days(days)]
          end
        end

        hash
      end

      def format_days(days)
        return '' if days.empty?

        days.intervals.map do |first, last|
          if first == last
            Almanac.format_day(first)
          else
            "#{Almanac.format_day(first)}..#{Almanac.format_day(last)} " \
              "(#{last - first + 1} days)"
          end
        end.join(', ')
      end
    end

  end
end

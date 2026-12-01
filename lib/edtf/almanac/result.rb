require 'date'

module EDTF
  module Almanac

    # A successful settlement.
    class Success
      attr_reader :solution, :warnings

      def initialize(solution, warnings: [])
        @solution = solution
        @warnings = warnings.freeze
        freeze
      end

      def consistent?
        true
      end

      def inconsistent?
        false
      end

      def explanation
        nil
      end

      def to_h
        @solution.to_h.merge('status' => 'consistent', 'warnings' => @warnings)
      end

      def to_json(*args)
        require 'json'
        to_h.to_json(*args)
      end

      def to_s
        lines = []
        lines << 'Chosen days:'
        if @solution.assignments.empty?
          lines << '  (no orders with a bracketed record)'
        else
          @solution.assignments.each do |(choice, day)|
            lines << "  order #{choice.key}: #{Almanac.format_day(day)}" \
              "  from #{choice.records.map(&:edtf).join(', ')}"
          end
        end

        lines << ''
        lines << 'Windows:'
        @solution.windows.each do |window|
          set = @solution.window_days_set(window)
          lines << "  #{window.name} (#{window.edtf}) " \
            "#{window.from_date}..#{window.to_date}: " \
            "#{set.size} day(s), expected #{window.expected}"

          if set.empty?
            lines << '    (none)'
            next
          end

          lines << "    ranges: #{@solution.ranges(set).join(', ')}" if set.size > 20

          @solution.chosen_facts(window).each do |fact|
            lines << "    #{fact['day']}  orders: #{fact['orders'].join(', ')}"
          end

          @solution.fixed_facts(window).each do |fact|
            lines << "    #{fact['ranges'].join(', ')}  #{fact['record']} " \
              "(#{fact['edtf']})"
          end
        end

        unless @warnings.empty?
          lines << ''
          @warnings.each { |warning| lines << "warning: #{warning}" }
        end

        lines.join("\n")
      end
    end

    # A failed settlement, carrying the Explanation.
    class Failure
      attr_reader :explanation

      def initialize(explanation)
        @explanation = explanation
        freeze
      end

      def consistent?
        false
      end

      def inconsistent?
        true
      end

      def warnings
        []
      end

      def to_h
        @explanation.to_h
      end

      def to_json(*args)
        require 'json'
        to_h.to_json(*args)
      end

      def to_s
        lines = ['Cannot settle these counts.',
                 "Reason: #{@explanation.summary}", '']
        @explanation.details.each { |detail| lines << "- #{detail}" }
        lines.join("\n")
      end
    end

  end
end

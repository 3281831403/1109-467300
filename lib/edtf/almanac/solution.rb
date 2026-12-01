module EDTF
  module Almanac

    # A verified assignment for one settlement: every original order has one
    # chosen day, and every window's distinct-day count matches its expected
    # value.
    class Solution
      attr_reader :choices, :selected, :atoms, :windows, :fixed_days, :records

      # [[choice, day], ...] sorted by chosen day, then order name.
      def assignments
        @choices
          .map { |choice| [choice, @selected.fetch(choice)] }
          .sort_by { |(choice, day)| [day, choice.key] }
      end

      def initialize(choices:, selected:, atoms:, windows:, fixed_days:, records:)
        @choices = choices.freeze
        @selected = selected.freeze
        @atoms = atoms
        @windows = windows
        @fixed_days = fixed_days
        @records = records
        freeze
      end

      # Every day that happened: fixed days and chosen days together.
      def days
        chosen_days.union(@fixed_days)
      end

      def chosen_days
        DaySet.new(@selected.values.map { |day| [day, day] })
      end

      def window_days_set(window)
        days.intersection(DaySet.range(window.from, window.to))
      end

      def window_days(window)
        window_days_set(window).intervals.flat_map do |first, last|
          (first..last).to_a
        end
      end

      def window_count(window)
        window_days_set(window).size
      end

      # The order numbers that can be found on a day: original orders whose
      # choice landed there, and braced records that list it.  A day shared
      # by several orders therefore shows all of them.
      def order_names(day)
        names = @choices.filter_map do |choice|
          choice.key if @selected[choice] == day
        end

        @records.select(&:fixed?).each do |record|
          next unless record.days.include?(day)

          names << (record.order || "record:#{record.index}")
        end

        names.uniq.sort
      end

      def to_h
        {
          'choices' => assignments.map { |(choice, day)|
            {
              'order' => choice.key,
              'day' => Almanac.format_day(day),
              'edtf' => choice.records.map(&:edtf)
            }
          },
          'windows' => @windows.map { |window|
            days = window_days_set(window)
            {
              'name' => window.name,
              'edtf' => window.edtf,
              'from' => window.from_date,
              'to' => window.to_date,
              'expected' => window.expected,
              'count' => days.size,
              'ranges' => ranges(days),
              'choices' => chosen_facts(window),
              'fixed' => fixed_facts(window)
            }
          }
        }
      end

      # The chosen days inside a window, each with every order found there.
      # This list is bounded by the number of orders, not by window length.
      def chosen_facts(window)
        @choices.filter_map do |choice|
          day = @selected[choice]
          next unless day.between?(window.from, window.to)

          { 'day' => Almanac.format_day(day), 'orders' => order_names(day) }
        end.sort_by { |fact| fact['day'] }
      end

      # Braced records inside a window, as ranges with their source.  A large
      # fixed range stays one entry instead of one entry per day.
      def fixed_facts(window)
        @records.select(&:fixed?).filter_map do |record|
          days = record.days.intersection(DaySet.range(window.from, window.to))
          next if days.empty?

          {
            'record' => record.order || "record:#{record.index}",
            'edtf' => record.edtf,
            'ranges' => ranges(days)
          }
        end
      end

      def ranges(days)
        days.intervals.map do |first, last|
          if first == last
            Almanac.format_day(first)
          else
            "#{Almanac.format_day(first)}..#{Almanac.format_day(last)}"
          end
        end
      end
    end

  end
end

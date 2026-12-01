module EDTF
  module Almanac

    # A finite set of calendar days, stored as sorted, disjoint, closed
    # intervals of Julian day numbers.
    #
    # DaySet never expands an interval into one entry per day, so a closed
    # range such as 1000-01-01/9999-12-31 stays two integers long.  All
    # operations needed by the settlement (union, intersection, difference
    # and counting inside a window) work on the interval representation.
    class DaySet
      attr_reader :intervals

      def initialize(intervals = [])
        @intervals = normalize(intervals)
        freeze
      end

      def self.singleton(day)
        new([[day, day]])
      end

      def self.range(first, last)
        new([[first, last]])
      end

      def empty?
        intervals.empty?
      end

      def any?
        !empty?
      end

      def size
        intervals.sum { |first, last| last - first + 1 }
      end
      alias count size

      def first
        intervals.first&.first
      end

      def last
        intervals.last&.last
      end

      def include?(day)
        return false if empty?

        index = intervals.bsearch_index { |(_, last)| last >= day }
        return false unless index

        first, = intervals[index]
        first <= day
      end
      alias cover? include?

      def count_in(first, last)
        return 0 if last < first

        intervals.sum do |lo, hi|
          overlap = [hi, last].min - [lo, first].max + 1
          overlap.positive? ? overlap : 0
        end
      end

      def intersection(other)
        left = intervals
        right = other.intervals
        result = []
        i = j = 0

        while i < left.length && j < right.length
          lo = [left[i][0], right[j][0]].max
          hi = [left[i][1], right[j][1]].min
          result << [lo, hi] if lo <= hi

          if left[i][1] < right[j][1]
            i += 1
          else
            j += 1
          end
        end

        self.class.new(result)
      end
      alias & intersection

      def union(other)
        self.class.new(intervals + other.intervals)
      end
      alias | union
      alias + union

      def difference(other)
        result = intervals

        other.intervals.each do |(lo, hi)|
          result = result.flat_map do |(first, last)|
            if hi < first || lo > last
              [[first, last]]
            else
              pieces = []
              pieces << [first, lo - 1] if first < lo
              pieces << [hi + 1, last] if hi < last
              pieces
            end
          end
        end

        self.class.new(result)
      end

      def intersect?(other)
        !intersection(other).empty?
      end

      def subset?(other)
        difference(other).empty?
      end

      # Yields every day.  Only use this on sets known to be small; the
      # settlement itself never calls it for candidate sets or fixed ranges.
      def each_day
        return to_enum(:each_day) unless block_given?

        intervals.each do |first, last|
          (first..last).each { |day| yield day }
        end
        self
      end

      # The days of this set inside first..last, as intervals.  This is the
      # interval form used in reports; it does not enumerate the days.
      def intervals_in(first, last)
        intersection(self.class.range(first, last)).intervals
      end

      def ==(other)
        other.is_a?(DaySet) && intervals == other.intervals
      end
      alias eql? ==

      def hash
        [DaySet, intervals].hash
      end

      def inspect
        "#<#{self.class} #{intervals.inspect}>"
      end

      private

      def normalize(intervals)
        sorted = intervals
          .select { |first, last| first <= last }
          .map { |first, last| [first, last] }
          .sort_by(&:first)

        merged = []
        sorted.each do |first, last|
          if merged.empty? || first > merged.last[1] + 1
            merged << [first, last]
          else
            merged.last[1] = [merged.last[1], last].max
          end
        end
        merged.each(&:freeze).freeze
      end
    end

  end
end

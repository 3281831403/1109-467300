# frozen_string_literal: true

module Feedjira
  # Exact, rational synthesis of a display chapter table from feed chapters.
  module ChapterTable
    # The synthesized table: visible rows that a display client reopens at
    # integer milliseconds, exact continuous ranges of original chapters that
    # never contain an integer display time, and the ranges with no active
    # track.
    class Result
      attr_reader :range_start, :range_end, :rows, :hidden_ranges,
                  :empty_ranges

      def initialize(range_start:, range_end:, rows:, hidden_ranges:,
                     empty_ranges:)
        @range_start = range_start
        @range_end = range_end
        @rows = rows
        @hidden_ranges = hidden_ranges
        @empty_ranges = empty_ranges
      end

      # Exact semantics of a display query: only integer milliseconds are
      # answered, and a point with no winning chapter returns nil instead of
      # reusing the previous chapter.
      def chapter_at(display_time)
        time = Rational(display_time)
        unless ChapterTable.integral?(time)
          raise ArgumentError, "display queries are integer milliseconds only"
        end
        return nil unless time >= range_start && time < range_end

        row = @rows.find do |candidate|
          time >= candidate.display_start_time &&
            time < candidate.display_end_time
        end
        row
      end
    end
  end
end

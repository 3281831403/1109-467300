# frozen_string_literal: true

module Feedjira
  # Exact, rational synthesis of a display chapter table from feed chapters.
  module ChapterTable
    # A point or an open interval on the new axis with one fixed chapter.
    # A point domain is {time}; an open domain is (start_time, end_time).
    class Domain
      attr_reader :start_time, :end_time, :chapter

      def initialize(start_time:, end_time:, chapter:)
        @start_time = start_time
        @end_time = end_time
        @chapter = chapter
      end

      def point?
        start_time == end_time
      end

      def start_inclusive?
        point?
      end

      def end_inclusive?
        point?
      end

      # Bounds [minimum, maximum] of the integer milliseconds belonging to
      # this exact domain, or nil when it contains none. Only bounds are
      # returned so a production-sized span is never materialized.
      def integer_bounds
        if point?
          return unless ChapterTable.integral?(start_time)

          return [start_time.floor, start_time.floor]
        end

        lower = start_time.floor + 1
        upper = if ChapterTable.integral?(end_time)
                  end_time.floor - 1
                else
                  end_time.floor
                end
        lower <= upper ? [lower, upper] : nil
      end
    end
  end
end

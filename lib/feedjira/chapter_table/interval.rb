# frozen_string_literal: true

module Feedjira
  # Exact, rational synthesis of a display chapter table from feed chapters.
  module ChapterTable
    # A half-open track segment [start_time, end_time) on the new axis.
    #
    # Inside the segment, displayed time t maps to the source timeline with
    #
    #   source(t) = origin + slope * (t - start_time)
    #
    # and the track is displayed with the weight
    #
    #   weight(t) = weight_origin + weight_slope * (t - start_time)
    #
    # All coefficients are rational numbers and slope is required to be
    # positive, so every arithmetic comparison stays exact.
    class Interval
      attr_reader :track_index, :start_time, :end_time,
                  :origin, :slope, :weight_origin, :weight_slope

      def initialize(track_index:, start_time:, end_time:, # rubocop:todo Metrics/ParameterLists
                     origin:, slope:, weight_origin:, weight_slope:)
        @track_index = track_index
        @start_time = Rational(start_time)
        @end_time = Rational(end_time)
        @origin = Rational(origin)
        @slope = Rational(slope)
        @weight_origin = Rational(weight_origin)
        @weight_slope = Rational(weight_slope)

        validate!
      end

      # The interval governing a point is the one whose half-open range
      # contains it, so end_time itself belongs to the next interval.
      def cover?(time)
        time = Rational(time)
        start_time <= time && time < end_time
      end

      def source_at(time)
        origin + slope * (Rational(time) - start_time)
      end

      def weight_at(time)
        weight_origin + weight_slope * (Rational(time) - start_time)
      end

      private

      def validate!
        unless end_time > start_time
          raise ArgumentError, "interval end must be greater than start"
        end

        if slope <= 0
          raise ArgumentError, "slope must be positive"
        end
      end
    end
  end
end

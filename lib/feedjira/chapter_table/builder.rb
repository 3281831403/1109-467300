# frozen_string_literal: true

require_relative "interval"
require_relative "source_chapter"
require_relative "domain"
require_relative "row"
require_relative "result"

module Feedjira
  # Exact, rational synthesis of a display chapter table from feed chapters.
  module ChapterTable
    # Builds a new chapter table from original feeds and an editing work order.
    #
    # The work order describes each track as a finite list of half-open
    # intervals. Inside an interval both the mapping back to the original
    # timeline and the display weight are affine functions of the new time,
    # with rational coefficients. At every point the effective chapter is the
    # one of the active track with the greatest weight; exact ties are broken
    # by work-order track order. A point with no active track is empty rather
    # than a continuation of the previous chapter.
    #
    # All computation is exact (Rational). State changes are found as event
    # points, so production ranges are walked by events, never per
    # millisecond; integer display spans are derived with floor / ceil.
    class Builder # rubocop:todo Metrics/ClassLength
      # @param range [Array(Integer, Integer)] half-open new-axis range in ms
      # @param intervals [Array<Interval>] work-order track segments
      # @param chapters [Array<Array<SourceChapter>>] chapters per source feed
      # Chapters are taken in feed order, as Feedjira yields them: a chapter
      # is effective from its start until the following chapter, so when two
      # share a start time the later one in feed order wins.
      def initialize(range:, intervals:, chapters:)
        @range_start, @range_end = range.map { |bound| Rational(bound) }
        @intervals = intervals
        @chapters = chapters
      end

      def build
        runs = merge_runs(build_domains)
        Result.new(
          range_start: @range_start, range_end: @range_end,
          rows: build_rows(runs),
          hidden_ranges: build_hidden_ranges(runs),
          empty_ranges: build_empty_ranges(runs)
        )
      end

      private

      # Boundaries are exactly the points where the effective chapter can
      # change: interval edges, mapped original chapter starts and weight
      # crossings. Each boundary is evaluated as a point domain and each gap
      # as an open domain, so measure-zero victories at integer milliseconds
      # are preserved instead of being swallowed by a neighboring cell.
      def build_domains
        boundaries = event_boundaries
        domains = []
        boundaries.each do |time|
          next unless inside?(time)

          domains << Domain.new(
            start_time: time, end_time: time, chapter: chapter_at(time)
          )
        end
        boundaries.each_cons(2) do |left, right|
          midpoint = (left + right) / 2
          domains << Domain.new(
            start_time: left, end_time: right, chapter: chapter_at(midpoint)
          )
        end
        domains.sort_by { |domain| [domain.start_time, domain.point? ? 0 : 1] }
      end

      def event_boundaries
        boundaries = [@range_start, @range_end]
        @intervals.each do |interval|
          boundaries << interval.start_time if inside?(interval.start_time)
          boundaries << interval.end_time if inside?(interval.end_time)
          boundaries.concat(chapter_boundaries(interval))
          boundaries.concat(weight_crossings(interval))
        end
        boundaries.uniq.sort
      end

      # Original chapter starts, mapped through this interval onto the new
      # axis, are points where this track's effective chapter can switch.
      def chapter_boundaries(interval)
        track_chapters(interval).filter_map do |chapter|
          next unless chapter.start_time >= interval.origin

          mapped = interval.start_time +
                   (chapter.start_time - interval.origin) / interval.slope
          mapped if inside?(mapped) && interval.cover?(mapped)
        end
      end

      # Writing weight(t) = slope * t + intercept, two affine weights cross at
      # (other_intercept - intercept) / (slope - other_slope). Equal slopes
      # tie either everywhere or nowhere, so they yield no crossing point.
      def weight_crossings(interval)
        @intervals.filter_map do |other|
          next if other.equal?(interval)

          slope_delta = interval.weight_slope - other.weight_slope
          next if slope_delta.zero?

          crossing = (weight_intercept(other) - weight_intercept(interval)) /
                     slope_delta
          next unless inside?(crossing)
          next unless interval.cover?(crossing) && other.cover?(crossing)

          crossing
        end
      end

      def merge_runs(domains)
        runs = []
        domains.each do |domain|
          if runs.any? && adjacent_same_chapter?(runs.last, domain)
            runs.last << domain
          else
            runs << [domain]
          end
        end
        runs
      end

      def adjacent_same_chapter?(run, domain)
        previous = run.last
        return false unless same_chapter?(previous.chapter, domain.chapter)

        previous.end_time == domain.start_time
      end

      def build_rows(runs)
        segment_no = 0
        runs.filter_map do |run|
          chapter = run.first.chapter
          next if chapter.nil?

          bounds = run_integer_bounds(run)
          next if bounds.nil?

          Row.new(
            segment_no: segment_no += 1,
            effective_start_time: run.first.start_time,
            effective_end_time: run.last.end_time,
            effective_start_inclusive: run.first.start_inclusive?,
            effective_end_inclusive: run.last.end_inclusive?,
            display_start_time: bounds.first,
            display_end_time: bounds.last + 1,
            chapter: chapter
          )
        end
      end

      # Chapters genuinely in force on the continuous axis but without a single
      # integer millisecond in their domain are reported with exact bounds.
      def build_hidden_ranges(runs)
        runs.filter_map do |run|
          chapter = run.first.chapter
          next if chapter.nil?
          next unless run_integer_bounds(run).nil?

          {
            effective_start_time: run.first.start_time,
            effective_end_time: run.last.end_time,
            effective_start_inclusive: run.first.start_inclusive?,
            effective_end_inclusive: run.last.end_inclusive?,
            source_index: chapter.source_index,
            chapter_index: chapter.chapter_index,
            source_start_time: chapter.start_time,
            title: chapter.title
          }
        end
      end

      # Continuous runs where no track is active. They are never rows and a
      # display query there returns nil rather than an inherited chapter.
      def build_empty_ranges(runs)
        runs.filter_map do |run|
          next unless run.first.chapter.nil?

          {
            effective_start_time: run.first.start_time,
            effective_end_time: run.last.end_time,
            effective_start_inclusive: run.first.start_inclusive?,
            effective_end_inclusive: run.last.end_inclusive?
          }
        end
      end

      # Smallest and largest integer milliseconds across a merged run. A run
      # is a chain of touching domains, so its integer set is contiguous.
      def run_integer_bounds(run)
        minima = []
        maxima = []
        run.each do |domain|
          bounds = domain.integer_bounds
          next if bounds.nil?

          minima << bounds.first
          maxima << bounds.last
        end
        return nil if minima.empty?

        [minima.min, maxima.max]
      end

      def chapter_at(time)
        active = @intervals.select { |interval| interval.cover?(time) }
        return nil if active.empty?

        winner = active.min_by do |interval|
          [-interval.weight_at(time), interval.track_index]
        end
        chapter_for(winner, winner.source_at(time))
      end

      def chapter_for(interval, source_time)
        track_chapters(interval).reverse.find do |chapter|
          chapter.start_time <= source_time
        end
      end

      def track_chapters(interval)
        @chapters.fetch(interval.track_index, [])
      end

      def same_chapter?(left, right)
        return left.nil? && right.nil? if left.nil? || right.nil?

        left.identity == right.identity
      end

      def weight_intercept(interval)
        interval.weight_origin -
          interval.weight_slope * interval.start_time
      end

      def inside?(time)
        time >= @range_start && time < @range_end
      end
    end

    # Rational#integer? is false even for integral rationals on modern Ruby,
    # so integrality is decided from the denominator.
    def self.integral?(time)
      Rational(time).denominator == 1
    end
  end
end

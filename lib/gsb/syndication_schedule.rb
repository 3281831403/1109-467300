# frozen_string_literal: true

require "date"
require "time"

module GSB
  module SyndicationSchedule
    PERIODS = %w[hourly daily weekly monthly yearly].freeze

    FIXED_PERIOD_SECONDS = {
      "hourly" => 3600,
      "daily" => 86_400,
      "weekly" => 604_800,
    }.freeze

    module_function

    def parse_time(value)
      case value
      when Time
        value.utc.to_r
      when Rational
        value
      when Integer
        value.to_r
      when nil
        raise ArgumentError, "time value is nil"
      else
        text = value.to_s.strip
        if text.match?(/\A-?\d+\z/)
          text.to_i.to_r
        else
          Time.iso8601(text).utc.to_r
        end
      end
    rescue ArgumentError => error
      raise ArgumentError, "cannot parse UTC time #{value.inspect}: #{error.message}"
    end

    def days_in_month(year, month)
      Date.new(year, month, -1).day
    end

    def rational_string(rational)
      rational = Rational(rational)
      rational.denominator == 1 ? rational.numerator.to_s : "#{rational.numerator}/#{rational.denominator}"
    end

    def fractional_digits(fraction, digits = 18)
      numerator = fraction.numerator
      denominator = fraction.denominator
      buffer = +""
      digits.times do
        numerator *= 10
        buffer << (numerator / denominator).to_s
        numerator %= denominator
      end
      buffer
    end

    def format_utc(rational)
      instant = Rational(rational)
      whole = instant.floor
      fraction = instant - whole
      clock = Time.at(whole, in: "UTC").strftime("%Y-%m-%dT%H:%M:%S")
      return "#{clock}Z" if fraction.zero?

      digits = fractional_digits(fraction).sub(/0+\z/, "")
      "#{clock}.#{digits}Z"
    end

    def calendar_parts(rational)
      instant = Rational(rational)
      whole = instant.floor
      clock = Time.at(whole, in: "UTC")
      {
        year: clock.year,
        month: clock.month,
        day: clock.day,
        hour: clock.hour,
        minute: clock.min,
        second: clock.sec,
        fraction: instant - whole,
      }
    end

    class Slot
      attr_reader :at_r, :period_index, :slot_index, :period_start_r, :period_end_r, :period_length_r, :frequency

      def initialize(at_r, period_index, slot_index, period_start_r, period_end_r, period_length_r, frequency)
        @at_r = at_r
        @period_index = period_index
        @slot_index = slot_index
        @period_start_r = period_start_r
        @period_end_r = period_end_r
        @period_length_r = period_length_r
        @frequency = frequency
      end

      def period_number
        period_index + 1
      end

      def slot_number
        slot_index + 1
      end

      def to_report
        {
          "time_utc" => GSB::SyndicationSchedule.format_utc(@at_r),
          "epoch_seconds_exact" => GSB::SyndicationSchedule.rational_string(@at_r),
          "period_index" => @period_index,
          "slot_index" => @slot_index,
          "period_no" => period_number,
          "slot_no" => slot_number,
          "period_start_utc" => GSB::SyndicationSchedule.format_utc(@period_start_r),
          "period_end_utc" => GSB::SyndicationSchedule.format_utc(@period_end_r),
          "period_length_seconds_exact" => GSB::SyndicationSchedule.rational_string(@period_length_r),
          "segment_seconds_exact" => GSB::SyndicationSchedule.rational_string(@period_length_r / @frequency),
        }
      end
    end

    class Schedule
      attr_reader :period, :frequency, :base_r, :anchor

      def initialize(base, period, frequency)
        unless PERIODS.include?(period.to_s)
          raise ArgumentError, "unsupported updatePeriod #{period.inspect}; expected one of #{PERIODS.join(", ")}"
        end

        freq = frequency.is_a?(Integer) ? frequency : frequency.to_s.strip.to_i
        unless freq.positive? && frequency.to_s.strip.match?(/\A\d+\z/)
          raise ArgumentError, "updateFrequency must be a positive integer, got #{frequency.inspect}"
        end

        @period = period.to_s
        @frequency = freq
        @base_r = SyndicationSchedule.parse_time(base)
        parts = SyndicationSchedule.calendar_parts(@base_r)
        @anchor = {
          year: parts[:year],
          month: parts[:month],
          day: parts[:day],
          hour: parts[:hour],
          minute: parts[:minute],
          second: parts[:second],
          fraction: parts[:fraction],
        }
      end

      def boundary_r(index)
        n = index.to_i
        raise ArgumentError, "period index must be non-negative, got #{index.inspect}" if n.negative?

        case @period
        when "hourly", "daily", "weekly"
          @base_r + n * FIXED_PERIOD_SECONDS.fetch(@period).to_r
        when "monthly"
          total_months = @anchor[:year] * 12 + (@anchor[:month] - 1) + n
          year = total_months.div(12)
          month = total_months % 12 + 1
          day = [@anchor[:day], SyndicationSchedule.days_in_month(year, month)].min
          calendar_boundary_r(year, month, day)
        when "yearly"
          year = @anchor[:year] + n
          month = @anchor[:month]
          day = [@anchor[:day], SyndicationSchedule.days_in_month(year, month)].min
          calendar_boundary_r(year, month, day)
        end
      end

      def period_length_r(index)
        boundary_r(index + 1) - boundary_r(index)
      end

      def slot_r(period_index, slot_index)
        n = period_index.to_i
        k = slot_index.to_i
        if n.negative? || k.negative? || k >= @frequency
          raise ArgumentError, "slot coordinates out of range: period=#{n} slot=#{k} frequency=#{@frequency}"
        end

        start = boundary_r(n)
        start + k * period_length_r(n) / @frequency
      end

      def first_slot_at_or_after(time)
        target = SyndicationSchedule.parse_time(time)
        target = @base_r if target < @base_r

        if FIXED_PERIOD_SECONDS.key?(@period)
          length = FIXED_PERIOD_SECONDS.fetch(@period).to_r
          n = ((target - @base_r) / length).floor
          period_start = @base_r + n * length
          period_end = period_start + length
          slot = first_slot_in_period(target, n, period_start, period_end, length)
          return slot
        end

        n = estimate_calendar_period(target)
        period_start = boundary_r(n)
        period_end = boundary_r(n + 1)

        while period_end <= target
          n += 1
          period_start = period_end
          period_end = boundary_r(n + 1)
        end
        while period_start > target
          n -= 1
          period_end = period_start
          period_start = boundary_r(n)
        end

        first_slot_in_period(target, n, period_start, period_end, period_end - period_start)
      end

      private

      def calendar_boundary_r(year, month, day)
        epoch_seconds = Time.utc(
          year, month, day,
          @anchor[:hour], @anchor[:minute], @anchor[:second]
        ).to_i
        epoch_seconds.to_r + @anchor[:fraction]
      end

      def estimate_calendar_period(target)
        parts = SyndicationSchedule.calendar_parts(target)
        case @period
        when "monthly"
          (parts[:year] - @anchor[:year]) * 12 + (parts[:month] - @anchor[:month])
        when "yearly"
          parts[:year] - @anchor[:year]
        else
          0
        end
      end

      def first_slot_in_period(target, period_index, period_start, period_end, length)
        offset = target - period_start
        k = (offset * @frequency / length).ceil
        if k >= @frequency
          next_index = period_index + 1
          next_start = boundary_r(next_index)
          next_end = boundary_r(next_index + 1)
          next_length = next_end - next_start
          return Slot.new(next_start, next_index, 0, next_start, next_end, next_length, @frequency)
        end

        at = period_start + k * length / @frequency
        Slot.new(at, period_index, k, period_start, period_end, length, @frequency)
      end
    end

    def merge_ban_pairs(pairs)
      intervals = pairs.map do |pair|
        start_value, end_value = pair.is_a?(Hash) ? [pair["start"] || pair[:start], pair["end"] || pair[:end] || pair["finish"] || pair[:finish]] : pair
        start_r = parse_time(start_value)
        end_r = parse_time(end_value)
        raise ArgumentError, "ban interval start must be strictly before end: #{start_value.inspect}..#{end_value.inspect}" unless start_r < end_r

        [start_r, end_r]
      end.sort_by(&:first)

      merged = []
      intervals.each do |start_r, end_r|
        if merged.empty? || start_r > merged.last[1]
          merged << [start_r, end_r]
        elsif end_r > merged.last[1]
          merged.last[1] = end_r
        end
      end
      merged
    end

    def containing_ban(merged_bans, instant_r)
      low = 0
      high = merged_bans.size
      while low < high
        mid = (low + high).div(2)
        if merged_bans[mid][0] <= instant_r
          low = mid + 1
        else
          high = mid
        end
      end

      index = low - 1
      return nil if index.negative?

      start_r, end_r = merged_bans[index]
      instant_r < end_r ? [start_r, end_r] : nil
    end

    # Finds the earliest scheduled slot at or after +query_at+ that is not
    # covered by any ban interval. Bans are half-open [start, end): the left
    # endpoint is blocked and the right endpoint is restored. Blocked slots are
    # skipped by jumping straight to the first scheduled slot at/after the ban
    # end; slots are never enumerated, so a ban covering millions of slots is
    # handled in one jump.
    def find_earliest_allowed(schedule, query_at, ban_pairs)
      merged = merge_ban_pairs(ban_pairs)
      cursor = parse_time(query_at)
      jumps = []

      slot = schedule.first_slot_at_or_after(cursor)
      max_jumps = merged.size + 1
      loop do
        ban = containing_ban(merged, slot.at_r)
        break unless ban

        raise RuntimeError, "ban skip loop exceeded #{max_jumps} jumps" if jumps.size >= max_jumps

        ban_start, ban_end = ban
        jumps << {
          "ban_start_utc" => format_utc(ban_start),
          "ban_end_utc" => format_utc(ban_end),
          "blocked_slot" => slot.to_report,
        }
        cursor = ban_end
        slot = schedule.first_slot_at_or_after(cursor)
      end

      {
        "answer" => slot.to_report,
        "jumps" => jumps,
        "merged_bans" => merged.map { |start_r, end_r| { "start_utc" => format_utc(start_r), "end_utc" => format_utc(end_r) } },
      }
    end

    def selftest
      monthly = Schedule.new("2025-01-31T12:00:00Z", "monthly", 2)
      raise "monthly B1" unless format_utc(monthly.boundary_r(1)) == "2025-02-28T12:00:00Z"
      raise "monthly B2 revert" unless format_utc(monthly.boundary_r(2)) == "2025-03-31T12:00:00Z"
      result = find_earliest_allowed(
        monthly,
        "2025-02-28T12:00:00Z",
        [["2025-02-28T12:00:00Z", "2025-03-16T00:00:00Z"]]
      )
      answer = result["answer"]
      raise "canonical answer time: #{answer["time_utc"]}" unless answer["time_utc"] == "2025-03-16T00:00:00Z"
      raise "canonical coords" unless answer["period_index"] == 1 && answer["slot_index"] == 1

      hourly = Schedule.new("2025-01-01T00:00:00Z", "hourly", 7)
      first_fraction = hourly.slot_r(0, 1) - hourly.base_r
      raise "fractional slot exact" unless first_fraction == Rational(3600, 7)
      fraction_text = format_utc(hourly.slot_r(0, 1))
      raise "fractional format: #{fraction_text}" unless fraction_text.start_with?("2025-01-01T00:08:34.285714285714285714")

      far = Schedule.new("2020-01-01T00:00:00Z", "hourly", 24)
      far_result = find_earliest_allowed(
        far,
        "2020-01-01T00:00:00Z",
        [["2020-01-01T00:00:00Z", "2050-01-01T00:00:00Z"]]
      )
      raise "far jumps" unless far_result["jumps"].size == 1
      raise "far answer" unless far_result["answer"]["time_utc"] == "2050-01-01T00:00:00Z"
      raise "far coords" unless far_result["answer"]["period_index"] == 262_992 && far_result["answer"]["slot_index"] == 0

      "selftest OK: canonical monthly case, hourly/7 exact fractions, million-point ban jump"
    end
  end
end

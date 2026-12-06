# frozen_string_literal: true

module Fugit

  # A downtime / stop order is a printed local interval. Around a DST
  # fall-back the printed interval may correspond to two different real
  # intervals.
  #
  #   d = Fugit::Downtime.new(
  #     '02:15', '02:45',
  #     zone: 'Europe/Berlin', date: '2025-10-26', seconds: 30 * 60)
  #
  #   d.candidates
  #     # => [ [ 00:15 UTC, 00:45 UTC ], [ 01:15 UTC, 01:45 UTC ] ]
  #
  #   d.resolve(:first).map(&:to_s)
  #     # => [ '2025-10-26 02:15:00 +0200', '2025-10-26 02:45:00 +0200' ]
  #
  class Downtime

    attr_reader :id, :from, :to, :zone, :seconds, :occurrence, :date

    class << self

      def parse(window, opts={})

        case window
        when self then window
        when Array then new(window[0], window[1], **opts)
        when Hash
          h = opts.merge(window)
          new(h[:from] || h[:start], h[:to] || h[:end], **h)
        when String
          m = window.match(
            /\A(.+?)\s*(?:--|—|~|to)\s*(.+)\z/i)
          m ||= window.match(
            /\A(\d{1,2}:\d{2}(?::\d{1,2})?)\s*-\s*(\d{1,2}:\d{2}(?::\d{1,2})?)\z/)
          unless m
            fail(ArgumentError.new("cannot parse downtime #{window.inspect}"))
          end
          new(m[1].strip, m[2].strip, **opts)
        else
          fail(ArgumentError.new("cannot parse downtime #{window.inspect}"))
        end
      end

      def do_parse(window, opts={})

        parse(window, opts) ||
        fail(ArgumentError.new("cannot parse downtime #{window.inspect}"))
      end

      def candidates(window, opts={})

        parse(window, opts).candidates
      end
    end

    def initialize(
      from=nil, to=nil,
      zone: nil, seconds: nil, occurrence: nil, date: nil, id: nil,
      order: nil, on: nil, start: nil, finish: nil,
      timezone: nil, actual_seconds: nil,
      signed_seconds: nil, length: nil, fold: nil, which: nil,
      **opts
    )

      from ||= opts[:begin] || opts[:start_time] || opts[:from_time] || start
      to ||= finish || opts[:end] || opts[:end_time] || opts[:to_time]

      if to.nil? && from.is_a?(String)

        m = from.match(
          /\A(\d{1,2}:\d{2}(?::\d{1,2})?)\s*-\s*(\d{1,2}:\d{2}(?::\d{1,2})?)\z/)

        from, to = m[1], m[2] if m
      end

      fail(ArgumentError.new('downtime has no start')) if from.nil?
      fail(ArgumentError.new('downtime has no end')) if to.nil?

      @id = id
      @from = from
      @to = to
      @zone = zone || timezone || opts[:tz]
      @seconds = seconds || actual_seconds || signed_seconds || length || opts[:actual]
      @occurrence = occurrence || order || fold || which
      @date = date || on
      @date ||= opts[:day]
      @date ||= opts[:date]

      @candidates = nil
    end

    # Returns all [ start EoTime, end EoTime ] pairs that match the printed
    # window. Around a fall-back this yields two pairs. In a skipped hour
    # this yields none.
    #
    def candidates

      @candidates ||=
        begin
          starts = ZoneTime.parse_times(@from, @zone, @date)
          ends = ZoneTime.parse_times(@to, @zone, @date)

          pairs =
            starts
              .collect_concat { |s| ends.collect { |e| [ s, e ] } }
              .select { |s, e| e.to_f > s.to_f }

          expected = expected_seconds

          if expected
            pairs = pairs.select { |s, e|
              ((e.to_f - s.to_f) - expected.to_f).abs <= 0.000_001 }
          end

          pairs = pairs.uniq { |s, e| [ s.to_f, e.to_f ] }
          pairs.sort_by { |s, e| [ s.to_f, e.to_f ] }
        end
    end

    def intervals; candidates; end

    # The single real interval this downtime denotes, or nil if it is
    # ambiguous or missing.
    #
    def resolve(occurrence=nil)

      occurrence = @occurrence if occurrence.nil?

      chosen =
        occurrence.nil? ? candidates : select_occurrence(occurrence)

      chosen.size == 1 ? chosen.first : nil
    end

    def resolve!(occurrence=nil)

      r = resolve(occurrence)

      return r if r

      fail(ArgumentError.new(
        "downtime #{@id ? "#{@id.inspect}: " : ''}#{printed_window} " +
        "does not resolve to a single real interval"))
    end

    def due?(occurrence=nil); !! resolve(occurrence); end
    def ambiguous?; candidates.size > 1; end
    def missing?; candidates.empty?; end

    def with(occurrence: nil, seconds: :_not_set, id: :_not_set)

      self.class.new(
        @from, @to,
        zone: @zone, date: @date,
        seconds: seconds == :_not_set ? @seconds : seconds,
        occurrence: occurrence || @occurrence,
        id: id == :_not_set ? @id : id)
    end

    def with_zone(zone)

      self.class.new(
        @from, @to,
        zone: zone, date: @date,
        seconds: @seconds, occurrence: @occurrence, id: @id)
    end

    def with_date(date)

      self.class.new(
        @from, @to,
        zone: @zone, date: date,
        seconds: @seconds, occurrence: @occurrence, id: @id)
    end

    def with_id(id)

      self.class.new(
        @from, @to,
        zone: @zone, date: @date,
        seconds: @seconds, occurrence: @occurrence, id: id)
    end

    def printed_window
      "#{@from} - #{@to}"
    end
    alias to_s printed_window

    def key

      @key ||= begin
        k = @id || printed_window
        k.nil? ? nil : k.to_s
      end
    end
    alias stop_id key

    def inspect

      "#<Fugit::Downtime#{@id ? " #{@id.inspect}" : ''} " +
      "#{printed_window.inspect} zone:#{@zone.inspect}>"
    end

    def ==(o)

      o.is_a?(self.class) &&
      o.from == @from && o.to == @to &&
      o.zone == @zone && o.seconds == @seconds
    end

    protected

    def expected_seconds

      return @seconds if @seconds

      fp = ZoneTime.time_parts(@from, @date)
      tp = ZoneTime.time_parts(@to, @date)

      return nil unless fp && tp

      begin
        ::Time.utc(*tp.map(&:to_i)) - ::Time.utc(*fp.map(&:to_i))
      rescue ArgumentError
        nil
      end
    end

    def select_occurrence(o)

      i =
        case o
        when :first, 'first' then 0
        when :second, 'second' then 1
        when :last, 'last' then [ candidates.size - 1, 0 ].max
        when Integer then o
        else nil
        end

      i && candidates[i] ? [ candidates[i] ] : []
    end
  end

  StopOrder = Downtime
end

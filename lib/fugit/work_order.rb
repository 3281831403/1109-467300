# frozen_string_literal: true

module Fugit

  # A work order ("ticket") has a calendar column (years, months, days) and a
  # walk-time column (the seconds that are charged while the meter is running).
  #
  # The calendar part is applied first, on the local calendar of the ticket
  # zone:
  #
  #   * months are added first, clamping to the end of the target month when
  #     the original day-of-month does not exist there,
  #   * days are added next,
  #   * the local hour/minute/second are preserved.
  #
  # The walk seconds then start from that intermediate instant. Downtime
  # intervals are skipped. Overlapping intervals are only deducted once and
  # consecutive intervals keep being skipped.
  #
  # If the intermediate local instant is repeated (DST fall-back), both
  # instants are candidates unless an occurrence order is specified. If it
  # falls into a skipped hour, there is no valid landing.
  #
  class WorkOrder

    attr_reader(
      :id, :zone, :start, :calendar, :walk_seconds,
      :downtime_refs, :expected_due, :landing_occurrence, :due_occurrence,
      :metadata)

    class << self

      def parse(h, opts={})

        return h if h.is_a?(self)

        h = (opts || {}).merge(h) if h.is_a?(Hash)

        return new(**h) if h.is_a?(Hash)

        fail(ArgumentError.new("cannot parse work order #{h.inspect}"))
      end

      def do_parse(h, opts={})

        parse(h, opts)
      end
    end

    def initialize(
      id: nil,
      zone: nil,
      start: nil,
      at: nil,
      opened_at: nil,
      opens_at: nil,
      calendar: nil,
      calendar_years: nil,
      calendar_months: nil,
      calendar_days: nil,
      walk: nil,
      walk_seconds: nil,
      seconds: nil,
      duration: nil,
      downtimes: nil,
      downtime_ids: nil,
      stops: nil,
      outages: nil,
      due: nil,
      expected_due: nil,
      preaudit: nil,
      pre_audit: nil,
      occurrence: nil,
      order: nil,
      landing_occurrence: nil,
      due_occurrence: nil,
      metadata: nil,
      **opts
    )

      @id = id || opts[:ticket] || opts[:no]
      @zone = zone || opts[:timezone] || opts[:tz]
      @start_input = start || at || opened_at || opens_at || opts[:from]
      fail(ArgumentError.new('work order has no start')) if @start_input.nil?

      @calendar_input = calendar
      @calendar_years_extra = calendar_years || opts[:years] || 0
      @calendar_months_extra = calendar_months || opts[:months] || 0
      @calendar_days_extra = calendar_days || opts[:days] || 0

      @walk_seconds =
        walk_seconds || seconds || duration || walk || opts[:elapsed] ||
        opts[:run] || opts[:charge]
      @walk_seconds = parse_walk_seconds(@walk_seconds)
      @walk_seconds ||= 0

      refs =
        downtimes || downtime_ids || stops || outages ||
        opts[:downtime] || opts[:stop] || opts[:outage] || []
      refs = [ refs ] unless refs.is_a?(Array)
      @downtime_refs = refs.compact

      @expected_due =
        due || expected_due || preaudit || pre_audit ||
        opts[:expiry] || opts[:expected] || opts[:preaudit_due]
      @due_occurrence = due_occurrence || opts[:expected_occurrence]

      @landing_occurrence =
        landing_occurrence || occurrence || order || opts[:landing_order]

      @metadata = metadata || opts[:meta]

      @start_times = nil
      @intermediate_times = nil
    end

    # All possible real instants at which the ticket's walk time starts.
    #
    def intermediate_times

      @intermediate_times ||=
        begin
          base =
            if calendar_shift?
              calendar_anchor_times.collect_concat { |t| calendar_after(t) }
            else
              start_times
            end

          if @landing_occurrence

            i = occurrence_index(@landing_occurrence)
            base = i && base[i] ? [ base[i] ] : []
          end

          base.uniq { |t| t.to_f }.sort_by(&:to_f)
        end
    end

    def start_times

      @start_times ||= ZoneTime.parse_times(@start_input, @zone)
    end

    def start_time

      intermediate_times.first
    end

    def landing_missing?

      intermediate_times.empty?
    end

    def candidates(assignment: {}, registry: {})

      return [] if intermediate_times.empty?

      interval_sets = downtime_interval_sets(assignment, registry)

      interval_sets = [ [] ] if interval_sets.empty? && @downtime_refs.empty?
      return [] if interval_sets.empty?

      interval_sets
        .collect_concat { |intervals|
          merged = merge_intervals(intervals)
          intermediate_times.collect { |t|
            walk(t, @walk_seconds, merged) } }
        .uniq { |t| t.to_f }
        .sort_by(&:to_f)
    end
    alias due_times candidates
    alias due_candidates candidates

    def candidates_for(assignment: {}, registry: {})

      candidates(assignment: assignment, registry: registry)
    end

    def expected_due_times

      return [] if @expected_due.nil?

      @expected_due_times ||=
        begin
          times = ZoneTime.parse_times(
            @expected_due, @zone, local_start_date_string)

          if @due_occurrence

            i = occurrence_index(@due_occurrence)
            times = i && times[i] ? [ times[i] ] : []
          end

          times.uniq { |t| t.to_f }.sort_by(&:to_f)
        end
    end

    def matching_candidates(assignment: {}, registry: {})

      cs = candidates(assignment: assignment, registry: registry)
      ex = expected_due_times

      return cs if ex.empty?

      cs.select { |c|
        ex.any? { |e| (c.to_f - e.to_f).abs < 0.000_001 } }
    end

    def deterministic_due(assignment: {}, registry: {})

      ms = matching_candidates(assignment: assignment, registry: registry)

      ms.size == 1 ? ms.first : nil
    end

    def due?(assignment: {}, registry: {})

      !deterministic_due(assignment: assignment, registry: registry).nil?
    end

    def calendar_components

      @calendar_components ||=
        begin
          h = parse_calendar(@calendar_input)

          h[:yea] = (h[:yea] || 0) + @calendar_years_extra.to_i
          h[:mon] = (h[:mon] || 0) + @calendar_months_extra.to_i
          h[:day] = (h[:day] || 0) + @calendar_days_extra.to_i

          h
        end
    end

    def calendar_shift?

      h = calendar_components

      (h[:yea] || 0) != 0 || (h[:mon] || 0) != 0 ||
      (h[:wee] || 0) != 0 || (h[:day] || 0) != 0
    end

    def to_h

      {
        id: @id,
        zone: zone_name,
        intermediate: intermediate_times.map { |t| utc_s(t) },
        candidates: candidates.map { |t| utc_s(t) },
        expected_due: expected_due_times.map { |t| utc_s(t) },
        landing_missing: landing_missing?,
        deterministic_due: deterministic_due && utc_s(deterministic_due)
      }
    end

    def inspect

      "#<Fugit::WorkOrder #{@id.inspect} #{@start_input.inspect} " +
      "zone:#{@zone.inspect}>"
    end

    protected

    def zone_name

      z = @zone || (@start_times && @start_times.first && @start_times.first.zone)
      z.respond_to?(:name) ? z.name : z
    end

    def local_start_date_string

      t = start_times.first
      return nil unless t

      t.strftime('%Y-%m-%d')
    end

    def local_intermediate_date

      if calendar_shift?
        t = start_times.first
        return nil unless t

        date = shift_date(
          ::Date.new(t.year, t.month, t.day),
          calendar_components)

        return date.strftime('%Y-%m-%d')
      end

      local_start_date_string
    end

    def calendar_anchor_times

      return start_times unless start_times.empty?

      []
    end

    def calendar_after(t)

      h = calendar_components

      return [ t ] unless calendar_shift?

      date = shift_date(::Date.new(t.year, t.month, t.day), h)

      ZoneTime.local_candidates(
        @zone || t.zone,
        date.year, date.month, date.day,
        t.hour, t.min, t.sec, t.usec)
    end

    def shift_date(date, h)

      months = (h[:yea] || 0) * 12 + (h[:mon] || 0)
      days = (h[:wee] || 0) * 7 + (h[:day] || 0)

      if months > 0

        target = date >> months
        date =
          if date.day > target.day
            ::Date.new(target.year, target.month, -1)
          else
            target
          end

      elsif months < 0

        y, m = date.year, date.month + months
        y, m = y + (m / 12), m % 12
        y, m = y - 1, m + 12 if m < 1

        date = ::Date.new(y, m, 1) + (date.day - 1)
      end

      date = date + days if days != 0

      date
    end

    def parse_calendar(c)

      return {} if c.nil?

      case c
      when Fugit::Duration then c.h.dup
      when String then (Fugit::Duration.parse(c) || {}).h.dup
      when Hash
        h = {}
        c.each { |k, v| h[calendar_key(k)] = (h[calendar_key(k)] || 0) + v.to_i }
        h
      when Numeric
        { day: c.to_i }
      else
        fail(ArgumentError.new("cannot read calendar #{c.inspect}"))
      end
    end

    def calendar_key(k)

      case k.to_s
      when 'y', 'yea', 'year', 'years' then :yea
      when 'M', 'mon', 'month', 'months' then :mon
      when 'w', 'wee', 'week', 'weeks' then :wee
      when 'd', 'day', 'days' then :day
      else k.to_sym
      end
    end

    def parse_walk_seconds(w)

      case w
      when nil then nil
      when Numeric then w.to_f
      when Fugit::Duration then w.to_sec
      when String
        d = Fugit::Duration.parse(w)
        d ? d.to_sec : Float(w)
      else
        fail(ArgumentError.new("cannot read walk seconds #{w.inspect}"))
      end
    end

    def occurrence_index(o)

      case o
      when :first, 'first', '1', 1 then 0
      when :second, 'second', '2', 2 then 1
      when :last, 'last' then -1
      when Integer then o
      else nil
      end
    end

    def downtime_interval_sets(assignment, registry)

      return [ [] ] if @downtime_refs.empty?

      options = @downtime_refs.collect { |r|
        d = resolve_ref(r, registry)
        next [ nil ] unless d

        d = d.with_date(local_intermediate_date) if d.date.nil?

        key = d.key
        chosen = assignment[key] || (key && assignment[key.to_s])

        cs = d.candidates
        next [ nil ] if cs.empty?
        next [ d.resolve(chosen) ] if chosen && d.resolve(chosen)

        cs
      }

      return [] if options.any? { |os| os.empty? }
      return [] if options.any? { |os| os == [ nil ] }

      product(options)
        .collect { |pairs|
          pairs.compact.collect_concat { |s, e| [ [ s.to_f, e.to_f ] ] } }
    end

    def product(arrays)

      arrays.inject([ [] ]) { |acc, a|
        acc.collect_concat { |prefix| a.collect { |x| prefix + [ x ] } } }
    end

    def resolve_ref(r, registry)

      case r
      when Downtime then r
      when String, Symbol
        registry[r] || registry[r.to_s] || registry[r.to_sym]
      when Hash then Downtime.parse(r)
      when Array
        d = Downtime.parse(r)
        d = d.with_zone(@zone) if d.zone.nil? && @zone
        d
      else
        nil
      end
    end

    def merge_intervals(intervals)

      intervals
        .sort_by(&:first)
        .inject([]) { |a, (s, e)|
          if a.empty? || s > a[-1][1]
            a << [ s, e ]
          else
            a[-1][1] = [ a[-1][1], e ].max
          end
          a }
    end

    def walk(start, seconds, intervals)

      t = start.to_f
      rem = seconds.to_f

      return ::EtOrbi::EoTime.new(t, start.zone) if rem <= 0

      loop do

        covering = intervals.find { |s, e| s <= t && t < e }

        if covering

          t = covering[1]
          next
        end

        next_start = intervals
          .collect(&:first)
          .find { |s| s > t }

        if next_start && (next_start - t) < rem

          rem -= next_start - t
          t = next_start

        else

          t += rem
          rem = 0
        end

        break if rem <= 0
      end

      ::EtOrbi::EoTime.new(t, start.zone)
    end

    def utc_s(t)

      t.utc.strftime('%Y-%m-%d %H:%M:%S UTC')
    end
  end

  Ticket = WorkOrder
end

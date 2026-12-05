unless defined?(Groupdate::Error)
  require_relative "../groupdate"
end

require "set"
require "date"
require "time"

module Groupdate
  module ShiftUsage
    VERSION = "1.0.0"

    class Error < Groupdate::Error; end
    class ConsistencyError < Error; end
    class InvalidPairingError < Error; end

    module TimeCoercion
      module_function

      def utc(value)
        case value
        when nil
          raise ArgumentError, "a time is required"
        when ActiveSupport::TimeWithZone
          value.utc
        when Time
          value.utc
        when DateTime
          value.to_time.utc
        when Date
          value.to_time.utc
        when String
          Time.parse(value).utc
        else
          if value.respond_to?(:to_time)
            value.to_time.utc
          else
            raise ArgumentError, "unrecognized time value: #{value.inspect}"
          end
        end
      end

      def date(value)
        case value
        when nil
          raise ArgumentError, "a date is required"
        when Date
          value
        when String
          Date.parse(value)
        else
          utc(value).to_date
        end
      end

      def symbolized_hash(value)
        return value if value.is_a?(Hash) && value.keys.all? { |key| key.is_a?(Symbol) }
        if value.is_a?(Hash)
          value.transform_keys { |key| key.to_sym }
        else
          raise ArgumentError, "expected a hash or record, got #{value.inspect}"
        end
      end
    end

    class Interval
      include Comparable

      attr_reader :start_at, :end_at

      def initialize(start_at, end_at)
        @start_at = TimeCoercion.utc(start_at)
        @end_at = TimeCoercion.utc(end_at)
        raise ArgumentError, "interval end must be after start" unless @end_at > @start_at
      end

      def seconds
        (@end_at - @start_at).to_f
      end

      def minutes
        seconds / 60.0
      end

      alias duration_seconds seconds
      alias length_minutes minutes

      def contains?(time)
        instant = TimeCoercion.utc(time)
        @start_at <= instant && instant < @end_at
      end

      alias cover? contains?

      def overlaps?(other)
        other = other.is_a?(Interval) ? other : Interval.new(other[:start_at] || other[:start], other[:end_at] || other[:end])
        @start_at < other.end_at && other.start_at < @end_at
      end

      def intersection(other)
        other = other.is_a?(Interval) ? other : Interval.new(other[:start_at] || other[:start], other[:end_at] || other[:end])
        start_at = [@start_at, other.start_at].max
        end_at = [@end_at, other.end_at].min
        start_at < end_at ? Interval.new(start_at, end_at) : nil
      end

      def self.union(intervals)
        intervals = Array(intervals).map do |interval|
          interval.is_a?(Interval) ? interval : Interval.new(interval[:start_at] || interval[:start], interval[:end_at] || interval[:end])
        end
        sorted = intervals.sort_by(&:start_at)
        merged = []
        sorted.each do |interval|
          if merged.empty? || interval.start_at > merged.last.end_at
            merged << interval
          elsif interval.end_at > merged.last.end_at
            merged[-1] = Interval.new(merged.last.start_at, interval.end_at)
          end
        end
        merged
      end

      class << self
        alias merge union
      end

      def <=>(other)
        [@start_at, @end_at] <=> [other.start_at, other.end_at]
      end

      def ==(other)
        other.is_a?(Interval) && @start_at == other.start_at && @end_at == other.end_at
      end

      def to_h
        {start_at: @start_at.iso8601, end_at: @end_at.iso8601, seconds: seconds}
      end

      def inspect
        "#<Groupdate::ShiftUsage::Interval #{@start_at.iso8601}..#{@end_at.iso8601} (#{minutes} min)>"
      end
    end

    class Station
      SHORT_WEEK_START = {
        mon: :monday, tue: :tuesday, wed: :wednesday, thu: :thursday,
        fri: :friday, sat: :saturday, sun: :sunday
      }.freeze

      attr_reader :id, :time_zone, :day_start, :week_start

      def initialize(id:, time_zone: "Etc/UTC", day_start: 0, week_start: :sunday)
        @id = id
        zone = time_zone.is_a?(ActiveSupport::TimeZone) ? time_zone : ActiveSupport::TimeZone[time_zone.to_s]
        raise Error, "Unrecognized time zone: #{time_zone.inspect}" unless zone
        @time_zone = zone
        @day_start = day_start.to_f
        raise ArgumentError, ":day_start must be between 0 and 24" unless (0...24).cover?(@day_start)
        week_key = week_start.to_sym
        week_key = SHORT_WEEK_START.fetch(week_key, week_key) unless Groupdate::Magic::DAYS.include?(week_key)
        raise ArgumentError, "Unrecognized :week_start option: #{week_start.inspect}" unless Groupdate::Magic::DAYS.include?(week_key)
        @week_start = week_key
      end

      def day_start_seconds
        (@day_start * 3600).round
      end

      def in_zone(time)
        TimeCoercion.utc(time).in_time_zone(@time_zone)
      end

      def parse_local(value)
        @time_zone.parse(value.to_s)
      end

      def business_day_key(time)
        Groupdate::SeriesBuilder.round_time(TimeCoercion.utc(time), :day, @time_zone, day_start_seconds, @week_start).to_date
      end

      def business_week_key(time)
        Groupdate::SeriesBuilder.round_time(TimeCoercion.utc(time), :week, @time_zone, day_start_seconds, @week_start).to_date
      end

      def to_h
        {id: @id, time_zone: @time_zone.name, day_start: @day_start, week_start: @week_start}
      end
    end

    class Segment
      attr_reader :id, :station_id, :start_at, :end_at, :kind, :label, :placeholder

      def initialize(station_id: nil, start_at:, end_at:, id: nil, kind: :clip, label: nil, placeholder: false)
        @id = id
        @station_id = station_id
        @start_at = TimeCoercion.utc(start_at)
        @end_at = TimeCoercion.utc(end_at)
        @kind = kind.to_sym
        @label = label
        @placeholder = placeholder
      end

      def interval
        Interval.new(@start_at, @end_at)
      end

      def placeholder?
        @placeholder
      end

      def real?
        !@placeholder
      end

      def to_h
        {
          id: @id, station_id: @station_id,
          start_at: @start_at.iso8601, end_at: @end_at.iso8601,
          kind: @kind, label: @label, placeholder: @placeholder
        }
      end
    end

    CoverageSegment = Segment
    Clip = Segment
    SampleSegment = Segment

    class Event
      attr_reader :id, :station_id, :occurred_at, :units

      def initialize(station_id: nil, occurred_at:, units: 1, id: nil)
        @id = id
        @station_id = station_id
        @occurred_at = TimeCoercion.utc(occurred_at)
        @units = units.to_i
        raise ArgumentError, "units must be nonnegative" if @units.negative?
      end

      alias at occurred_at

      def to_h
        {id: @id, station_id: @station_id, occurred_at: @occurred_at.iso8601, units: @units}
      end
    end

    UsageEvent = Event
    UnitEvent = Event

    class ShiftWindow
      OCCURRENCES = %i[first second only ordinary].freeze

      attr_reader :id, :station_id, :day, :label, :occurrence, :start_at, :end_at, :skipped, :kind

      def initialize(station_id: nil, day: nil, label: "01", occurrence: :only, start_at: nil, end_at: nil, skipped: false, id: nil, kind: nil)
        @id = id
        @station_id = station_id
        @day = day ? TimeCoercion.date(day) : nil
        @label = label.to_s
        @occurrence = occurrence.to_sym
        raise ArgumentError, "unknown occurrence: #{@occurrence.inspect}" unless OCCURRENCES.include?(@occurrence)
        @skipped = skipped
        @kind = kind&.to_sym
        if @skipped
          @start_at = start_at ? TimeCoercion.utc(start_at) : nil
          @end_at = end_at ? TimeCoercion.utc(end_at) : nil
        else
          raise ArgumentError, "a real shift window requires start_at and end_at" if start_at.nil? || end_at.nil?
          @start_at = TimeCoercion.utc(start_at)
          @end_at = TimeCoercion.utc(end_at)
        end
      end

      def interval
        return nil if @skipped || @start_at.nil?
        Interval.new(@start_at, @end_at)
      end

      def real?
        !@skipped
      end

      def skipped?
        @skipped
      end

      def duplicate?
        %i[first second].include?(@occurrence)
      end

      def contains?(time)
        interval&.contains?(time) || false
      end

      def key
        "#{@station_id}@#{@day&.iso8601}##{@label}"
      end

      def to_h
        {
          id: @id, station_id: @station_id, day: @day.iso8601, label: @label,
          occurrence: @occurrence, start_at: @start_at&.iso8601, end_at: @end_at&.iso8601,
          skipped: @skipped, kind: @kind
        }
      end
    end

    class Approval
      CHOICES = %i[first second both].freeze
      STATUSES = %i[pending approved rejected].freeze

      attr_reader :id, :choice, :status, :countersign_by, :submitted_at, :decided_at, :note

      def initialize(choice:, status: :pending, id: nil, countersign_by: nil, submitted_at: nil, decided_at: nil, note: nil)
        @id = id
        @choice = choice.to_sym
        raise ArgumentError, "unknown review choice: #{@choice.inspect}" unless CHOICES.include?(@choice)
        @status = status.to_sym
        raise ArgumentError, "unknown approval status: #{@status.inspect}" unless STATUSES.include?(@status)
        @countersign_by = countersign_by
        @submitted_at = submitted_at ? TimeCoercion.utc(submitted_at) : Time.now.utc
        @decided_at = decided_at ? TimeCoercion.utc(decided_at) : nil
        @note = note
      end

      def approved?
        @status == :approved
      end

      def pending?
        @status == :pending
      end

      def rejected?
        @status == :rejected
      end

      def approve!(countersign_by: "on_site_reviewer", at: Time.now.utc, note: nil)
        @status = :approved
        @countersign_by = countersign_by
        @decided_at = TimeCoercion.utc(at)
        @note = note if note
        self
      end

      def reject!(countersign_by: "on_site_reviewer", at: Time.now.utc, note: nil)
        @status = :rejected
        @countersign_by = countersign_by
        @decided_at = TimeCoercion.utc(at)
        @note = note if note
        self
      end

      def to_h
        {
          id: @id, choice: @choice, status: @status,
          countersign_by: @countersign_by, submitted_at: @submitted_at.iso8601,
          decided_at: @decided_at&.iso8601, note: @note
        }
      end
    end

    ReviewApplication = Approval

    class Stamp
      attr_reader :id, :station_id, :day, :shift_label, :allowed_count, :specified_occurrence, :document_ref, :applications

      def initialize(station_id:, day:, shift_label: "01", allowed_count: 1, specified_occurrence: nil, document_ref: nil, id: nil, applications: [])
        @id = id
        @station_id = station_id
        @day = TimeCoercion.date(day)
        @shift_label = shift_label.to_s
        @allowed_count = allowed_count.to_i
        @specified_occurrence = specified_occurrence&.to_sym
        @document_ref = document_ref
        @applications = Array(applications).map { |application| coerce_approval(application) }
      end

      def key
        "#{@station_id}@#{@day.iso8601}##{@shift_label}"
      end

      def application_for(choice)
        choice = choice.to_sym
        @applications.find { |application| application.choice == choice }
      end

      def ensure_application(choice:, status: :pending, **options)
        application = application_for(choice)
        return application if application
        application = Approval.new(choice: choice, status: status, **options)
        @applications << application
        application
      end

      def add_application(choice:, **options)
        ensure_application(choice: choice, **options)
      end

      def approve_choice!(choice, countersign_by: "on_site_reviewer", at: Time.now.utc, note: nil)
        application = ensure_application(choice: choice)
        application.approve!(countersign_by: countersign_by, at: at, note: note)
        self
      end

      def reject_choice!(choice, **options)
        application = ensure_application(choice: choice)
        application.reject!(**options)
        self
      end

      def approved_choices
        @applications.select(&:approved?).map(&:choice).to_set
      end

      def approved_occurrences
        occurrences = Set.new
        choices = approved_choices
        occurrences.merge(%i[first second]) if choices.include?(:both)
        occurrences << :first if choices.include?(:first)
        occurrences << :second if choices.include?(:second)
        occurrences
      end

      def current_selection
        occurrences = approved_occurrences
        return :both if occurrences == Set[:first, :second]
        return :first if occurrences == Set[:first]
        return :second if occurrences == Set[:second]
        nil
      end

      def open?
        current_selection.nil?
      end

      def selection_permitted?(selection)
        selection = selection.to_sym
        return false unless %i[first second both].include?(selection)
        if @specified_occurrence
          return selection == @specified_occurrence if selection != :both
          return @allowed_count >= 2 || approved_occurrences == Set[:first, :second]
        end
        return true if selection == :first || selection == :second
        approved_occurrences == Set[:first, :second]
      end

      def selection_confirmed?(selection)
        selection = selection.to_sym
        return false unless selection_permitted?(selection)
        if selection == :both
          approved_choices.include?(:both) || approved_occurrences == Set[:first, :second]
        else
          approved_choices.include?(selection) || @specified_occurrence == selection
        end
      end

      def pending_reason_code
        :duplicate_zero_one_unresolved
      end

      def pending_reason_message(selection)
        <<~MESSAGE.strip
          盖章纸只记载换钟当天的 #{@shift_label} 班，明确只准一个发生，却没有写明是哪一次；#{selection} 读法的章面尚未补齐，日报与周报必须按同一次实际发生解释，暂待照签复核。
        MESSAGE
      end

      def to_h
        {
          id: @id, key: key, station_id: @station_id, day: @day.iso8601,
          shift_label: @shift_label, allowed_count: @allowed_count,
          specified_occurrence: @specified_occurrence, document_ref: @document_ref,
          current_selection: current_selection, open: open?,
          applications: @applications.map(&:to_h)
        }
      end

      private

      def coerce_approval(application)
        return application if application.is_a?(Approval)
        Approval.new(**TimeCoercion.symbolized_hash(application))
      end
    end

    class UsageRate
      attr_reader :units, :event_count, :covered_seconds, :counted_intervals, :participating_events,
                  :excluded_events, :ignored_segments, :approved_windows, :coverage_segments,
                  :selection, :status, :notes

      def initialize(units:, covered_seconds:, selection: nil, event_count: nil, counted_intervals: [],
                     participating_events: [], excluded_events: [], ignored_segments: [],
                     approved_windows: [], coverage_segments: [], status: nil, notes: [])
        @units = units.to_i
        @event_count = event_count || participating_events.size
        @covered_seconds = covered_seconds.to_f
        @selection = selection
        @counted_intervals = Array(counted_intervals)
        @participating_events = Array(participating_events)
        @excluded_events = Array(excluded_events)
        @ignored_segments = Array(ignored_segments)
        @approved_windows = Array(approved_windows)
        @coverage_segments = Array(coverage_segments)
        @notes = Array(notes)
        @status = status || (@covered_seconds.positive? ? :measured : :no_coverage)
      end

      def covered_minutes
        @covered_seconds / 60.0
      end

      def denominator_present?
        @covered_seconds.positive?
      end

      def rate_per_minute
        denominator_present? ? @units.to_f / covered_minutes : nil
      end

      alias rate rate_per_minute
      alias usage_rate rate_per_minute
      alias units_per_minute rate_per_minute

      def rate_per_hour
        denominator_present? ? @units.to_f / (@covered_seconds / 3600.0) : nil
      end

      def pairing
        [@units, covered_minutes]
      end

      def exact_ratio
        return nil unless denominator_present?
        Rational(@units, @covered_seconds) * 60
      end

      def to_h
        {
          selection: @selection, status: @status, units: @units, event_count: @event_count,
          covered_seconds: @covered_seconds, covered_minutes: covered_minutes,
          rate_per_minute: rate_per_minute, rate_per_hour: rate_per_hour,
          pairing: pairing, counted_intervals: @counted_intervals.map(&:to_h),
          participating_event_ids: @participating_events.map(&:id),
          excluded_event_ids: @excluded_events.map(&:id),
          coverage_segment_ids: @coverage_segments.map(&:id),
          ignored_segment_ids: @ignored_segments.map(&:id),
          approved_window_ids: @approved_windows.map(&:id), notes: @notes
        }
      end

      def inspect
        "#<Groupdate::ShiftUsage::UsageRate selection=#{@selection.inspect} #{@units}u / #{covered_minutes}min rate=#{rate_per_minute.inspect}/min status=#{@status}>"
      end
    end

    class Calculator
      def calculate(windows:, segments:, events:, selection: nil)
        windows = Array(windows).map { |window| coerce_window(window) }
        segments = Array(segments).map { |segment| coerce_segment(segment) }
        events = Array(events).map { |event| coerce_event(event) }

        real_windows = windows.select(&:real?)
        skipped_windows = windows.reject(&:real?)
        real_segments = segments.select(&:real?)
        ignored_segments = segments.reject(&:real?)

        coverage_union = Interval.union(real_segments.map(&:interval))
        counted_parts = real_windows.flat_map do |window|
          coverage_union.map { |coverage| window.interval.intersection(coverage) }.compact
        end
        counted_intervals = Interval.union(counted_parts)
        covered_seconds = counted_intervals.sum(&:seconds)

        participating = events.select { |event| counted_intervals.any? { |interval| interval.contains?(event.occurred_at) } }
        participating_units = participating.sum { |event| event.units }
        excluded = events - participating

        notes = []
        notes << "skipped_shift_window_without_real_utc_span" if skipped_windows.any?
        notes << "display_placeholder_coverage_ignored" if ignored_segments.any?
        notes << "no_collected_coverage_intersects_approved_windows" if covered_seconds.zero?

        UsageRate.new(
          units: participating_units,
          event_count: participating.size,
          covered_seconds: covered_seconds,
          selection: selection,
          counted_intervals: counted_intervals,
          participating_events: participating,
          excluded_events: excluded,
          ignored_segments: ignored_segments,
          approved_windows: real_windows,
          coverage_segments: real_segments,
          notes: notes
        )
      end

      private

      def coerce_window(value)
        return value if value.is_a?(ShiftWindow)
        attributes = TimeCoercion.symbolized_hash(value)
        attributes[:start_at] ||= attributes.delete(:start) if attributes.key?(:start)
        attributes[:end_at] ||= attributes.delete(:end) if attributes.key?(:end)
        ShiftWindow.new(**attributes)
      end

      def coerce_segment(value)
        return value if value.is_a?(Segment)
        attributes = TimeCoercion.symbolized_hash(value)
        attributes[:start_at] ||= attributes.delete(:start) if attributes.key?(:start)
        attributes[:end_at] ||= attributes.delete(:end) if attributes.key?(:end)
        Segment.new(**attributes)
      end

      def coerce_event(value)
        return value if value.is_a?(Event)
        attributes = TimeCoercion.symbolized_hash(value)
        attributes[:occurred_at] ||= attributes.delete(:at) if attributes.key?(:at)
        Event.new(**attributes)
      end
    end

    def self.calculate(windows:, segments:, events:, selection: nil)
      Calculator.new.calculate(windows: windows, segments: segments, events: events, selection: selection)
    end

    class Report
      attr_reader :id, :kind, :station_id, :period_key, :selection, :version, :status,
                  :units, :covered_seconds, :reason_code, :reason, :evidence,
                  :created_at, :scope_keys, :source

      def initialize(id:, kind:, station_id:, period_key:, selection:, version: 1, status: :pending_review,
                     units: 0, covered_seconds: 0.0, reason_code: nil, reason: nil, evidence: {},
                     created_at: nil, scope_keys: [], source: nil, superseded_by_id: nil)
        @id = id
        @kind = kind.to_sym
        raise ArgumentError, "report kind must be :daily or :weekly" unless %i[daily weekly].include?(@kind)
        @station_id = station_id
        @period_key = TimeCoercion.date(period_key)
        @selection = selection&.to_sym
        @version = version.to_i
        @status = status.to_sym
        @units = units.to_i
        @covered_seconds = covered_seconds.to_f
        @reason_code = reason_code
        @reason = reason
        @evidence = evidence
        @created_at = created_at ? TimeCoercion.utc(created_at) : Time.now.utc
        @scope_keys = Array(scope_keys)
        @source = source
        @superseded_by_id = superseded_by_id
      end

      def covered_minutes
        @covered_seconds / 60.0
      end

      def rate_per_minute
        @covered_seconds.positive? ? @units.to_f / covered_minutes : nil
      end

      alias rate rate_per_minute
      alias usage_rate rate_per_minute

      def pairing
        [@units, covered_minutes]
      end

      def pending_review?
        @status == :pending_review
      end

      def confirmed?
        @status == :confirmed
      end

      def superseded?
        !@superseded_by_id.nil?
      end

      attr_reader :superseded_by_id

      def mark_superseded!(report_id)
        @superseded_by_id = report_id
      end

      def to_h
        {
          id: @id, kind: @kind, station_id: @station_id, period_key: @period_key.iso8601,
          selection: @selection, version: @version, status: @status, units: @units,
          covered_seconds: @covered_seconds, covered_minutes: covered_minutes,
          rate_per_minute: rate_per_minute, pairing: pairing, reason_code: @reason_code,
          reason: @reason, scope_keys: @scope_keys, created_at: @created_at.iso8601,
          superseded_by_id: @superseded_by_id
        }
      end

      def inspect
        "#<Groupdate::ShiftUsage::Report #{@kind} #{@station_id} #{@period_key} v#{@version} selection=#{@selection.inspect} #{@units}u/#{covered_minutes}min #{@status}>"
      end
    end

    class Evidence
      attr_reader :stamp, :selection, :windows, :approved_windows, :clips, :placeholders,
                  :coverage_union, :counted_intervals, :participating_events, :excluded_events,
                  :exclusion_reasons

      def initialize(stamp:, selection:, windows:, approved_windows:, clips:, placeholders:,
                     coverage_union:, counted_intervals:, participating_events:, excluded_events:,
                     exclusion_reasons: {})
        @stamp = stamp
        @selection = selection
        @windows = windows
        @approved_windows = approved_windows
        @clips = clips
        @placeholders = placeholders
        @coverage_union = coverage_union
        @counted_intervals = counted_intervals
        @participating_events = participating_events
        @excluded_events = excluded_events
        @exclusion_reasons = exclusion_reasons
      end

      def permit
        @stamp&.to_h
      end

      def to_h
        {
          stamp_key: @stamp&.key, selection: @selection,
          permit: permit,
          windows: @windows.map(&:to_h),
          approved_window_ids: @approved_windows.map(&:id),
          raw_clips: @clips.map(&:to_h),
          display_placeholders: @placeholders.map(&:to_h),
          merged_coverage: @coverage_union.map(&:to_h),
          counted_intervals: @counted_intervals.map(&:to_h),
          participating_events: @participating_events.map(&:to_h),
          excluded_events: @excluded_events.map { |event| event.to_h.merge(reason: @exclusion_reasons[event.id]) }
        }
      end
    end

    class ReviewedReport
      attr_reader :source_report, :projection

      def initialize(source_report:, projection:)
        @source_report = source_report
        @projection = projection
      end

      def matches_stored?
        return true if @source_report.nil?
        @source_report.selection == @projection.selection &&
          @source_report.units == @projection.units &&
          @source_report.covered_seconds == @projection.covered_seconds
      end

      def to_h
        {
          source_report_id: @source_report&.id,
          stored: @source_report&.to_h,
          projected: @projection.to_h,
          matches_stored: matches_stored?
        }
      end
    end

    class RateSet
      attr_reader :selection, :authorized, :feasible, :reports, :evidence

      def initialize(selection:, authorized:, feasible:, reports:, evidence:)
        @selection = selection
        @authorized = authorized
        @feasible = feasible
        @reports = reports
        @evidence = evidence
      end

      def rates
        @reports.to_h { |reviewed| [reviewed.projection.id, reviewed.projection] }
      end

      def report_for(kind, period_key)
        reviewed = @reports.find do |item|
          projection = item.projection
          projection.kind == kind && projection.period_key == TimeCoercion.date(period_key)
        end
        reviewed&.projection
      end

      def to_h
        {
          selection: @selection, authorized: @authorized, feasible: @feasible,
          reports: @reports.map(&:to_h), evidence: @evidence.map(&:to_h)
        }
      end
    end

    class InvalidReport
      attr_reader :report, :expected_units, :expected_seconds, :actual_units, :actual_seconds

      def initialize(report:, expected_units:, expected_seconds:)
        @report = report
        @expected_units = expected_units
        @expected_seconds = expected_seconds
        @actual_units = report.units
        @actual_seconds = report.covered_seconds
      end

      def pairing_mismatch?
        @actual_units != @expected_units || @actual_seconds != @expected_seconds
      end

      def message
        "report #{@report.id} claims #{@actual_units} units / #{@report.covered_minutes} minutes " \
          "under #{@report.selection.inspect}, but the same real segments and events yield " \
          "#{@expected_units} units / #{(@expected_seconds / 60.0)} minutes"
      end

      def to_h
        {
          report_id: @report.id, kind: @report.kind, period_key: @report.period_key.iso8601,
          selection: @report.selection, actual_units: @actual_units, actual_seconds: @actual_seconds,
          expected_units: @expected_units, expected_seconds: @expected_seconds, message: message
        }
      end
    end

    class ReviewOutcome
      attr_reader :reports, :sets, :invalid_reports, :mixed_picks

      def initialize(reports:, sets:, invalid_reports: [], mixed_picks: [])
        @reports = reports
        @sets = sets
        @invalid_reports = invalid_reports
        @mixed_picks = mixed_picks
      end

      def feasible_sets
        @sets.select(&:feasible)
      end

      def authorized_sets
        @sets.select(&:authorized)
      end

      def set_for(selection)
        @sets.find { |set| set.selection == selection.to_sym }
      end

      def consistent?
        @mixed_picks.empty?
      end

      def valid?
        @invalid_reports.empty?
      end

      def coherent?
        consistent? && valid?
      end

      def bundles_by_selection
        @reports.group_by { |report| report.selection }
      end

      def to_h
        {
          reports: @reports.map(&:to_h),
          feasible_selections: feasible_sets.map(&:selection),
          sets: @sets.map(&:to_h),
          invalid_reports: @invalid_reports.map(&:to_h),
          mixed_picks: @mixed_picks
        }
      end
    end

    class Ledger
      def initialize
        @stations = {}
        @segments = {}
        @events = {}
        @windows = {}
        @stamps = {}
        @reports = []
        @id_counters = Hash.new(0)
      end

      attr_reader :stations, :segments, :events, :windows, :stamps, :reports

      def next_id(prefix)
        @id_counters[prefix] += 1
        "#{prefix}-#{@id_counters[prefix]}"
      end

      def add_station(station)
        station = Station.new(**TimeCoercion.symbolized_hash(station)) if station.is_a?(Hash)
        @stations[station.id] = station
        station
      end

      def create_station(id:, **options)
        add_station(Station.new(id: id, **options))
      end

      def station(station_id)
        @stations.fetch(station_id) do
          raise Error, "unknown station: #{station_id.inspect}"
        end
      end

      def add_segment(value = nil, **attributes)
        segment =
          if value.is_a?(Segment)
            value
          elsif value.is_a?(Hash)
            Segment.new(**with_auto_id(normalize_segment_attributes(value), "seg"))
          else
            Segment.new(**with_auto_id(normalize_segment_attributes(attributes), "seg"))
          end
        @segments[segment.id] = segment
        segment
      end

      def add_event(value = nil, **attributes)
        event =
          if value.is_a?(Event)
            value
          elsif value.is_a?(Hash)
            Event.new(**with_auto_id(normalize_event_attributes(value), "evt"))
          else
            Event.new(**with_auto_id(normalize_event_attributes(attributes), "evt"))
          end
        @events[event.id] = event
        event
      end

      def add_window(value = nil, **attributes)
        window =
          if value.is_a?(ShiftWindow)
            value
          elsif value.is_a?(Hash)
            ShiftWindow.new(**with_auto_id(TimeCoercion.symbolized_hash(value), "win"))
          else
            ShiftWindow.new(**with_auto_id(attributes, "win"))
          end
        @windows[window.id] = window
        window
      end

      def add_stamp(value = nil, **attributes)
        stamp =
          if value.is_a?(Stamp)
            value
          elsif value.is_a?(Hash)
            Stamp.new(**value)
          else
            Stamp.new(**attributes)
          end
        @stamps[stamp.key] = stamp
        stamp
      end

      def stamp_for(station_id, day, shift_label: "01")
        key = "#{station_id}@#{TimeCoercion.date(day).iso8601}##{shift_label}"
        @stamps[key]
      end

      def approve(stamp_or_key, choice, countersign_by: "on_site_reviewer", at: Time.now.utc, note: nil)
        stamp = resolve_stamp(stamp_or_key)
        stamp.approve_choice!(choice, countersign_by: countersign_by, at: at, note: note)
        stamp
      end

      def approve_first_occurrence!(station_id, day, **options)
        approve([station_id, day, "01"], :first, **options)
      end

      def approve_second_occurrence!(station_id, day, **options)
        approve([station_id, day, "01"], :second, **options)
      end

      alias retroactively_approve_second! approve_second_occurrence!
      alias supplementary_approve_second! approve_second_occurrence!

      def segments_for(station_id)
        @segments.values.select { |segment| segment.station_id == station_id }
      end

      def events_for(station_id)
        @events.values.select { |event| event.station_id == station_id }
      end

      def windows_for(station_id)
        @windows.values.select { |window| window.station_id == station_id }
      end

      def calculator
        @calculator ||= Calculator.new
      end

      def select_windows_for_selection(day_windows, selection)
        return day_windows if selection.nil? || selection == :both || selection == :only
        case selection
        when :first
          day_windows.select { |window| %i[first ordinary only].include?(window.occurrence) }
        when :second
          day_windows.select { |window| %i[second ordinary only].include?(window.occurrence) }
        else
          raise Error, "unknown occurrence selection: #{selection.inspect}"
        end
      end

      def windows_for_business_date(station, business_date)
        date = TimeCoercion.date(business_date)
        windows_for(station.id).select do |window|
          window.real? && station.business_day_key(window.start_at) == date
        end
      end

      def daily_totals(station_id, business_date, selection:)
        station = station(station_id)
        date = TimeCoercion.date(business_date)
        day_windows = windows_for_business_date(station, date)
        approved = select_windows_for_selection(day_windows, selection)
        calculator.calculate(
          windows: approved,
          segments: segments_for(station_id),
          events: events_for(station_id),
          selection: selection
        )
      end

      def weekly_dates(week_key)
        start_date = TimeCoercion.date(week_key)
        (0...7).map { |offset| start_date + offset }
      end

      def weekly_totals(station_id, week_key, selection:)
        dates = weekly_dates(week_key)
        daily_rates = dates.map { |date| daily_totals(station_id, date, selection: selection) }
        units = daily_rates.sum(&:units)
        covered_seconds = daily_rates.sum(&:covered_seconds)
        counted_intervals = Interval.union(daily_rates.flat_map(&:counted_intervals))
        participating = daily_rates.flat_map(&:participating_events)
        excluded = daily_rates.flat_map(&:excluded_events)
        ignored = daily_rates.flat_map(&:ignored_segments)
        windows = daily_rates.flat_map(&:approved_windows)
        segments = daily_rates.flat_map(&:coverage_segments)
        notes = daily_rates.flat_map(&:notes).uniq
        UsageRate.new(
          units: units,
          event_count: participating.size,
          covered_seconds: covered_seconds,
          selection: selection,
          counted_intervals: counted_intervals,
          participating_events: participating,
          excluded_events: excluded,
          ignored_segments: ignored,
          approved_windows: windows,
          coverage_segments: segments,
          notes: notes
        )
      end

      def governing_stamps(station_id, kind, period_key)
        station = station(station_id)
        dates = kind == :weekly ? weekly_dates(period_key) : [TimeCoercion.date(period_key)]
        keys = Set.new
        dates.each do |date|
          windows_for_business_date(station, date).each do |window|
            next unless window.duplicate?
            keys << window.key
          end
        end
        keys.filter_map { |key| @stamps[key] }
      end

      def project_report(kind:, station_id:, period_key:, selection:)
        totals =
          if kind == :daily
            daily_totals(station_id, period_key, selection: selection)
          elsif kind == :weekly
            weekly_totals(station_id, period_key, selection: selection)
          else
            raise ArgumentError, "report kind must be :daily or :weekly"
          end

        stamps = governing_stamps(station_id, kind, period_key)
        status, reason_code, reason = report_status(stamps, selection)
        scope_keys = stamps.map(&:key)

        Report.new(
          id: "projection-#{kind}-#{station_id}-#{TimeCoercion.date(period_key).iso8601}-#{selection}",
          kind: kind, station_id: station_id, period_key: period_key, selection: selection,
          version: 0, status: status, units: totals.units, covered_seconds: totals.covered_seconds,
          reason_code: reason_code, reason: reason,
          evidence: totals.to_h, scope_keys: scope_keys
        )
      end

      def issue_daily!(station_id, period_key, selection:, id: nil, created_at: nil)
        issue_report!(:daily, station_id, period_key, selection, id: id, created_at: created_at)
      end

      def issue_weekly!(station_id, period_key, selection:, id: nil, created_at: nil)
        issue_report!(:weekly, station_id, period_key, selection, id: id, created_at: created_at)
      end

      def history(station_id, kind, period_key)
        date = TimeCoercion.date(period_key)
        @reports
          .select { |report| report.station_id == station_id && report.kind == kind && report.period_key == date }
          .sort_by(&:version)
      end

      def latest_report(station_id, kind, period_key)
        history(station_id, kind, period_key).last
      end

      def review(*report_refs)
        reports = resolve_reports(report_refs)
        invalid_reports = reports.filter_map { |report| integrity_check(report) }
        scope_keys = reports.flat_map(&:scope_keys).uniq
        stamps = scope_keys.filter_map { |key| @stamps[key] }.uniq
        mixed_picks = detect_mixed_picks(reports, stamps)
        sets = build_rate_sets(reports, stamps)
        ReviewOutcome.new(reports: reports, sets: sets, invalid_reports: invalid_reports, mixed_picks: mixed_picks)
      end

      def check_consistency!(*report_refs)
        outcome = review(*report_refs)
        return outcome if outcome.consistent?
        details = outcome.mixed_picks.map { |pick| "#{pick[:stamp_key]}: #{pick[:selections].join(" vs ")}" }.join("; ")
        raise ConsistencyError, "daily and weekly reports must explain the same occurrence: #{details}"
      end

      def build_evidence(stamp, selection)
        day_windows = @windows.values.select do |window|
          window.station_id == stamp.station_id && window.day == stamp.day && window.label == stamp.shift_label
        end
        real_windows = day_windows.reject(&:skipped)
        approved = select_windows_for_selection(real_windows, selection)

        clips = []
        placeholders = []
        if real_windows.any?
          span_start = real_windows.map { |window| window.interval.start_at }.min
          span_end = real_windows.map { |window| window.interval.end_at }.max
          day_segments = segments_for(stamp.station_id).select do |segment|
            segment.start_at < span_end && segment.end_at > span_start
          end
          clips = day_segments.select(&:real?)
          placeholders = day_segments.reject(&:real?)
        else
          placeholders = segments_for(stamp.station_id).select(&:placeholder?)
        end

        day_events =
          if real_windows.any?
            span_start = real_windows.map { |window| window.interval.start_at }.min
            span_end = real_windows.map { |window| window.interval.end_at }.max
            events_for(stamp.station_id).select { |event| event.occurred_at >= span_start && event.occurred_at < span_end }
          else
            []
          end

        totals = calculator.calculate(
          windows: approved,
          segments: clips + placeholders,
          events: day_events,
          selection: selection
        )

        exclusion_reasons = {}
        totals.excluded_events.each do |event|
          exclusion_reasons[event.id] = exclusion_reason(event, day_windows, approved, totals.counted_intervals)
        end

        Evidence.new(
          stamp: stamp, selection: selection, windows: day_windows, approved_windows: approved,
          clips: clips, placeholders: placeholders,
          coverage_union: Interval.union(clips.map(&:interval)),
          counted_intervals: totals.counted_intervals,
          participating_events: totals.participating_events,
          excluded_events: totals.excluded_events,
          exclusion_reasons: exclusion_reasons
        )
      end

      private

      def with_auto_id(attributes, prefix)
        normalized = attributes.dup
        normalized[:id] ||= next_id(prefix)
        normalized
      end

      def normalize_segment_attributes(attributes)
        normalized = TimeCoercion.symbolized_hash(attributes)
        normalized[:start_at] ||= normalized.delete(:start) if normalized.key?(:start)
        normalized[:end_at] ||= normalized.delete(:end) if normalized.key?(:end)
        normalized
      end

      def normalize_event_attributes(attributes)
        normalized = TimeCoercion.symbolized_hash(attributes)
        normalized[:occurred_at] ||= normalized.delete(:at) if normalized.key?(:at)
        normalized
      end

      def resolve_stamp(stamp_or_key)
        return stamp_or_key if stamp_or_key.is_a?(Stamp)
        if stamp_or_key.is_a?(Array)
          station_id, day, label = stamp_or_key
          label ||= "01"
          key = "#{station_id}@#{TimeCoercion.date(day).iso8601}##{label}"
          return @stamps.fetch(key) { raise Error, "unknown stamp: #{key}" }
        end
        @stamps.fetch(stamp_or_key) { raise Error, "unknown stamp key: #{stamp_or_key.inspect}" }
      end

      def resolve_reports(report_refs)
        report_refs.flat_map do |reference|
          if reference.is_a?(Report)
            [reference]
          elsif reference.is_a?(Array)
            reference
          else
            found = @reports.find { |report| report.id == reference }
            raise Error, "unknown report: #{reference.inspect}" unless found
            [found]
          end
        end
      end

      def report_status(stamps, selection)
        return [:confirmed, nil, nil] if stamps.empty?
        unresolved = stamps.find { |stamp| !stamp.selection_confirmed?(selection) }
        return [:confirmed, nil, nil] if unresolved.nil?
        [:pending_review, unresolved.pending_reason_code, unresolved.pending_reason_message(selection)]
      end

      def issue_report!(kind, station_id, period_key, selection, id:, created_at:)
        date = TimeCoercion.date(period_key)
        previous = latest_report(station_id, kind, date)
        version = history(station_id, kind, date).size + 1
        report = project_report(kind: kind, station_id: station_id, period_key: date, selection: selection)
        report = Report.new(
          id: id || next_id("rpt"), kind: kind, station_id: station_id, period_key: date,
          selection: selection, version: version, status: report.status, units: report.units,
          covered_seconds: report.covered_seconds, reason_code: report.reason_code, reason: report.reason,
          evidence: report.evidence, created_at: created_at || Time.now.utc, scope_keys: report.scope_keys
        )
        previous&.mark_superseded!(report.id)
        @reports << report
        report
      end

      def integrity_check(report)
        projection = project_report(
          kind: report.kind, station_id: report.station_id,
          period_key: report.period_key, selection: report.selection
        )
        if projection.units != report.units || projection.covered_seconds != report.covered_seconds
          InvalidReport.new(
            report: report, expected_units: projection.units, expected_seconds: projection.covered_seconds
          )
        end
      end

      def detect_mixed_picks(reports, stamps)
        stamps.map do |stamp|
          referencing = reports.select { |report| report.scope_keys.include?(stamp.key) }
          selections = referencing.map(&:selection).uniq
          next unless selections.size > 1
          {
            stamp_key: stamp.key,
            selections: selections,
            reports: referencing.map { |report| {id: report.id, kind: report.kind, period_key: report.period_key.iso8601, selection: report.selection, version: report.version} }
          }
        end.compact
      end

      def build_rate_sets(reports, stamps)
        if stamps.empty?
          selection = reports.map(&:selection).compact.uniq.first || :only
          projection_reports = reports.map { |report| ReviewedReport.new(source_report: report, projection: report) }
          return [RateSet.new(selection: selection, authorized: true, feasible: true, reports: projection_reports, evidence: [])]
        end

        stamp = stamps.first
        worlds = %i[first second both].map do |selection|
          authorized = stamp.selection_permitted?(selection)
          feasible = stamp.open? ? %i[first second].include?(selection) : selection == stamp.current_selection
          {selection: selection, authorized: authorized, feasible: feasible}
        end

        worlds.map do |world|
          selection = world[:selection]
          reviewed = reports.map do |report|
            projection = project_report(
              kind: report.kind, station_id: report.station_id,
              period_key: report.period_key, selection: selection
            )
            ReviewedReport.new(source_report: report, projection: projection)
          end
          evidence = stamps.map { |stamp_record| build_evidence(stamp_record, selection) }
          RateSet.new(
            selection: selection, authorized: world[:authorized], feasible: world[:feasible],
            reports: reviewed, evidence: evidence
          )
        end
      end

      def exclusion_reason(event, day_windows, approved_windows, counted_intervals)
        instant = event.occurred_at
        if approved_windows.none? { |window| window.contains?(instant) }
          return :unapproved_occurrence if day_windows.any? { |window| window.real? && window.contains?(instant) }
          :outside_shift_window
        end
        return :outside_collected_coverage unless counted_intervals.any? { |interval| interval.contains?(instant) }
        :counted
      end
    end
  end
end

unless defined?(::ShiftUsage)
  ::ShiftUsage = Groupdate::ShiftUsage
end

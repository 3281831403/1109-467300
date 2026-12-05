require "minitest/autorun"
require "json"

begin
  require "groupdate"
rescue LoadError
  require_relative "../lib/groupdate"
end

class ShiftUsageScenario
  NY_DAY = Date.new(2026, 11, 1)
  NY_WEEK = Date.new(2026, 11, 1)
  NORMAL_DAY = Date.new(2026, 11, 2)

  def self.build(station_id: "nyc", day_start: 0, include_normal_day: true, applications: true,
                 time_zone: "America/New_York")
    ledger = Groupdate::ShiftUsage::Ledger.new
    station = Groupdate::ShiftUsage::Station.new(
      id: station_id, time_zone: time_zone, day_start: day_start
    )
    ledger.add_station(station)

    ledger.add_window(
      id: "#{station_id}-w-first", station_id: station_id, day: NY_DAY, label: "01",
      occurrence: :first, kind: :fall_back_duplicate,
      start_at: Time.utc(2026, 11, 1, 5, 0), end_at: Time.utc(2026, 11, 1, 6, 0)
    )
    ledger.add_window(
      id: "#{station_id}-w-second", station_id: station_id, day: NY_DAY, label: "01",
      occurrence: :second, kind: :fall_back_duplicate,
      start_at: Time.utc(2026, 11, 1, 6, 0), end_at: Time.utc(2026, 11, 1, 7, 0)
    )

    ledger.add_segment(
      id: "#{station_id}-clip-a", station_id: station_id, kind: :confirmation,
      start_at: Time.utc(2026, 11, 1, 5, 0), end_at: Time.utc(2026, 11, 1, 5, 45)
    )
    ledger.add_segment(
      id: "#{station_id}-clip-b", station_id: station_id, kind: :confirmation,
      start_at: Time.utc(2026, 11, 1, 5, 30), end_at: Time.utc(2026, 11, 1, 6, 0)
    )
    ledger.add_segment(
      id: "#{station_id}-clip-c", station_id: station_id, kind: :raw_capture,
      start_at: Time.utc(2026, 11, 1, 6, 0), end_at: Time.utc(2026, 11, 1, 6, 30)
    )

    [[6, 5], [6, 15], [6, 25]].each_with_index do |(hour, minute), index|
      ledger.add_event(
        id: "#{station_id}-e-#{index}", station_id: station_id, units: 1,
        occurred_at: Time.utc(2026, 11, 1, hour, minute)
      )
    end

    if include_normal_day
      ledger.add_window(
        id: "#{station_id}-w-normal", station_id: station_id, day: NORMAL_DAY, label: "01",
        occurrence: :ordinary, kind: :normal,
        start_at: Time.utc(2026, 11, 2, 6, 0), end_at: Time.utc(2026, 11, 2, 7, 0)
      )
      ledger.add_segment(
        id: "#{station_id}-clip-normal", station_id: station_id, kind: :raw_capture,
        start_at: Time.utc(2026, 11, 2, 6, 0), end_at: Time.utc(2026, 11, 2, 7, 0)
      )
      [[6, 10], [6, 20], [6, 30], [6, 40], [6, 50]].each_with_index do |(hour, minute), index|
        ledger.add_event(
          id: "#{station_id}-e-normal-#{index}", station_id: station_id, units: 1,
          occurred_at: Time.utc(2026, 11, 2, hour, minute)
        )
      end
    end

    stamp = ledger.add_stamp(
      id: "#{station_id}-stamp", station_id: station_id, day: NY_DAY, shift_label: "01",
      allowed_count: 1, specified_occurrence: nil, document_ref: "GZ-#{station_id}-20261101-01"
    )
    if applications
      stamp.add_application(choice: :first)
      stamp.add_application(choice: :second)
      stamp.add_application(choice: :both)
    end

    {ledger: ledger, station: station, stamp: stamp, day: NY_DAY, week: NY_WEEK, normal_day: NORMAL_DAY}
  end
end

class ShiftUsageIntervalTest < Minitest::Test
  SU = Groupdate::ShiftUsage

  def test_union_merges_overlapping_sampling_segments_once
    intervals = [
      SU::Interval.new(Time.utc(2026, 11, 1, 5, 0), Time.utc(2026, 11, 1, 5, 45)),
      SU::Interval.new(Time.utc(2026, 11, 1, 5, 30), Time.utc(2026, 11, 1, 6, 0))
    ]

    merged = SU::Interval.union(intervals)

    assert_equal 1, merged.size
    assert_equal Time.utc(2026, 11, 1, 5, 0), merged.first.start_at
    assert_equal Time.utc(2026, 11, 1, 6, 0), merged.first.end_at
    assert_equal 3600.0, merged.sum(&:seconds)
    assert_equal 4500.0, intervals.sum(&:seconds)
  end

  def test_union_keeps_disjoint_intervals_separate
    merged = SU::Interval.union([
      SU::Interval.new(Time.utc(2026, 11, 1, 5, 0), Time.utc(2026, 11, 1, 5, 30)),
      SU::Interval.new(Time.utc(2026, 11, 1, 6, 0), Time.utc(2026, 11, 1, 6, 30))
    ])

    assert_equal 2, merged.size
    assert_equal 3600.0, merged.sum(&:seconds)
  end

  def test_intersection_is_half_open_and_boundary_belongs_to_later_interval
    first = SU::Interval.new(Time.utc(2026, 11, 1, 5, 0), Time.utc(2026, 11, 1, 6, 0))
    clip = SU::Interval.new(Time.utc(2026, 11, 1, 5, 30), Time.utc(2026, 11, 1, 6, 0))

    overlap = first.intersection(clip)
    assert_equal 1800.0, overlap.seconds
    assert first.contains?(Time.utc(2026, 11, 1, 5, 59, 59))
    refute first.contains?(Time.utc(2026, 11, 1, 6, 0, 0))
    assert clip.contains?(Time.utc(2026, 11, 1, 5, 59, 59))
    refute clip.contains?(Time.utc(2026, 11, 1, 6, 0, 0))

    later = SU::Interval.new(Time.utc(2026, 11, 1, 6, 0), Time.utc(2026, 11, 1, 6, 30))
    assert later.contains?(Time.utc(2026, 11, 1, 6, 0, 0))
    assert_nil first.intersection(SU::Interval.new(Time.utc(2026, 11, 1, 6, 0), Time.utc(2026, 11, 1, 7, 0)))
  end
end

class ShiftUsageCalculatorTest < Minitest::Test
  SU = Groupdate::ShiftUsage
  D = Date.new(2026, 11, 1)

  def nyc_records
    windows = [
      SU::ShiftWindow.new(id: "w1", station_id: "nyc", day: D, occurrence: :first,
                          start_at: Time.utc(2026, 11, 1, 5, 0), end_at: Time.utc(2026, 11, 1, 6, 0)),
      SU::ShiftWindow.new(id: "w2", station_id: "nyc", day: D, occurrence: :second,
                          start_at: Time.utc(2026, 11, 1, 6, 0), end_at: Time.utc(2026, 11, 1, 7, 0))
    ]
    segments = [
      SU::Segment.new(id: "c1", station_id: "nyc",
                      start_at: Time.utc(2026, 11, 1, 5, 0), end_at: Time.utc(2026, 11, 1, 5, 45)),
      SU::Segment.new(id: "c2", station_id: "nyc",
                      start_at: Time.utc(2026, 11, 1, 5, 30), end_at: Time.utc(2026, 11, 1, 6, 0)),
      SU::Segment.new(id: "c3", station_id: "nyc",
                      start_at: Time.utc(2026, 11, 1, 6, 0), end_at: Time.utc(2026, 11, 1, 6, 30))
    ]
    events = [
      SU::Event.new(id: "e1", station_id: "nyc", occurred_at: Time.utc(2026, 11, 1, 6, 5), units: 1),
      SU::Event.new(id: "e2", station_id: "nyc", occurred_at: Time.utc(2026, 11, 1, 6, 15), units: 1),
      SU::Event.new(id: "e3", station_id: "nyc", occurred_at: Time.utc(2026, 11, 1, 6, 25), units: 1)
    ]
    [windows, segments, events]
  end

  def test_first_occurrence_is_zero_units_over_sixty_minutes
    windows, segments, events = nyc_records
    rate = SU::Calculator.new.calculate(windows: [windows.first], segments: segments, events: events, selection: :first)

    assert_equal 0, rate.units
    assert_equal 0, rate.event_count
    assert_equal 60.0, rate.covered_minutes
    assert_equal [0, 60.0], rate.pairing
    assert_equal 0.0, rate.rate_per_minute
    assert_equal %w[], rate.participating_events.map(&:id)
    assert_equal 3, rate.excluded_events.size
  end

  def test_second_occurrence_is_three_units_over_thirty_minutes
    windows, segments, events = nyc_records
    rate = SU::Calculator.new.calculate(windows: [windows.last], segments: segments, events: events, selection: :second)

    assert_equal 3, rate.units
    assert_equal 3, rate.event_count
    assert_equal 30.0, rate.covered_minutes
    assert_equal [3, 30.0], rate.pairing
    assert_in_delta 0.1, rate.rate_per_minute, 1e-12
    assert_equal %w[e1 e2 e3], rate.participating_events.map(&:id)
  end

  def test_both_approved_is_three_units_over_ninety_minutes
    windows, segments, events = nyc_records
    rate = SU::Calculator.new.calculate(windows: windows, segments: segments, events: events, selection: :both)

    assert_equal 3, rate.units
    assert_equal 90.0, rate.covered_minutes
    assert_equal [3, 90.0], rate.pairing
    assert_in_delta(1.0 / 30.0, rate.rate_per_minute, 1e-15)
    assert_equal [Time.utc(2026, 11, 1, 5, 0), Time.utc(2026, 11, 1, 6, 30)],
                 [rate.counted_intervals.first.start_at, rate.counted_intervals.first.end_at]
  end

  def test_three_units_can_never_pair_with_sixty_minutes
    windows, segments, events = nyc_records
    pairings = windows.each_with_object({}) do |window, hash|
      rate = SU::Calculator.new.calculate(windows: [window], segments: segments, events: events)
      hash[window.occurrence] = rate.pairing
    end
    both = SU::Calculator.new.calculate(windows: windows, segments: segments, events: events).pairing

    assert_equal [0, 60.0], pairings[:first]
    assert_equal [3, 30.0], pairings[:second]
    assert_equal [3, 90.0], both
    all_pairings = pairings.values + [both]
    refute_includes all_pairings, [3, 60.0]
  end

  def test_numerator_only_eats_events_inside_the_counted_intersection
    windows, segments, events = nyc_records
    events << SU::Event.new(id: "e-late", station_id: "nyc", units: 2,
                            occurred_at: Time.utc(2026, 11, 1, 6, 45))
    events << SU::Event.new(id: "e-first-hour", station_id: "nyc", units: 7,
                            occurred_at: Time.utc(2026, 11, 1, 5, 10))

    second = SU::Calculator.new.calculate(windows: [windows.last], segments: segments, events: events)
    assert_equal 3, second.units
    assert_equal 30.0, second.covered_minutes

    both = SU::Calculator.new.calculate(windows: windows, segments: segments, events: events)
    assert_equal 10, both.units
    assert_equal 90.0, both.covered_minutes
    assert_equal %w[e-first-hour e1 e2 e3], both.participating_events.map(&:id).sort
  end

  def test_spring_skipped_shift_and_display_placeholder_have_no_denominator
    skipped = SU::ShiftWindow.new(
      id: "skip-02", station_id: "nyc", day: Date.new(2026, 3, 8), label: "02",
      occurrence: :only, skipped: true, kind: :spring_skipped,
      start_at: Time.utc(2026, 3, 8, 7, 0), end_at: Time.utc(2026, 3, 8, 8, 0)
    )
    placeholder = SU::Segment.new(
      id: "placeholder-02", station_id: "nyc", placeholder: true, kind: :display_placeholder,
      start_at: Time.utc(2026, 3, 8, 7, 0), end_at: Time.utc(2026, 3, 8, 8, 0)
    )

    rate = SU::Calculator.new.calculate(
      windows: [skipped], segments: [placeholder], events: [], selection: :only
    )

    assert_equal 0, rate.units
    assert_equal 0.0, rate.covered_seconds
    assert_equal 0.0, rate.covered_minutes
    assert_nil rate.rate_per_minute
    assert_equal :no_coverage, rate.status
    assert_includes rate.notes, "skipped_shift_window_without_real_utc_span"
    assert_includes rate.notes, "display_placeholder_coverage_ignored"
    assert_includes rate.ignored_segments.map(&:id), "placeholder-02"
  end

  def test_plain_hash_inputs_are_accepted
    rate = SU.calculate(
      windows: [{start_at: "2026-11-01T06:00:00Z", end_at: "2026-11-01T07:00:00Z", occurrence: :second}],
      segments: [{start: "2026-11-01T06:00:00Z", end: "2026-11-01T06:30:00Z"}],
      events: [{at: "2026-11-01T06:10:00Z", units: 3}]
    )

    assert_equal 3, rate.units
    assert_equal 30.0, rate.covered_minutes
    assert_in_delta 0.1, rate.rate_per_minute, 1e-12
  end
end

class ShiftUsageLedgerTest < Minitest::Test
  SU = Groupdate::ShiftUsage

  def test_pending_stamp_offers_exactly_two_coherent_rate_sets_for_daily_and_weekly
    ctx = ShiftUsageScenario.build
    ledger = ctx[:ledger]
    sid = "nyc"
    day = ctx[:day]
    week = ctx[:week]

    daily = ledger.issue_daily!(sid, day, selection: :first)
    weekly = ledger.issue_weekly!(sid, week, selection: :first)

    assert daily.pending_review?
    assert weekly.pending_review?
    assert_equal :duplicate_zero_one_unresolved, daily.reason_code

    outcome = ledger.review(daily, weekly)

    assert_equal [:first, :second], outcome.feasible_sets.map(&:selection)
    assert outcome.consistent?
    assert outcome.valid?

    first_set = outcome.set_for(:first)
    second_set = outcome.set_for(:second)
    both_set = outcome.set_for(:both)

    assert_equal [0, 60.0], first_set.report_for(:daily, day).pairing
    assert_equal [5, 120.0], first_set.report_for(:weekly, week).pairing
    assert_equal [3, 30.0], second_set.report_for(:daily, day).pairing
    assert_equal [8, 90.0], second_set.report_for(:weekly, week).pairing
    assert_equal [3, 90.0], both_set.report_for(:daily, day).pairing
    assert_equal [8, 150.0], both_set.report_for(:weekly, week).pairing

    refute both_set.authorized
    refute both_set.feasible
  end

  def test_review_annotates_permit_real_clips_and_participating_events
    ctx = ShiftUsageScenario.build
    ledger = ctx[:ledger]
    daily = ledger.issue_daily!("nyc", ctx[:day], selection: :first)
    weekly = ledger.issue_weekly!("nyc", ctx[:week], selection: :first)
    outcome = ledger.review(daily, weekly)

    second_evidence = outcome.set_for(:second).evidence.first
    assert_equal :second, second_evidence.selection
    assert_equal %w[nyc-e-0 nyc-e-1 nyc-e-2], second_evidence.participating_events.map(&:id)
    assert_equal 1800.0, second_evidence.counted_intervals.sum(&:seconds)
    assert_equal %w[nyc-clip-a nyc-clip-b nyc-clip-c], second_evidence.clips.map(&:id)
    assert_equal 3, second_evidence.permit[:applications].size
    assert_equal %i[pending pending pending], second_evidence.permit[:applications].map { |app| app[:status] }
    assert_equal "GZ-nyc-20261101-01", second_evidence.permit[:document_ref]

    first_evidence = outcome.set_for(:first).evidence.first
    assert_equal 0, first_evidence.participating_events.size
    assert_equal 3, first_evidence.excluded_events.size
    assert_equal :unapproved_occurrence, first_evidence.exclusion_reasons["nyc-e-0"]
    assert_equal 3600.0, first_evidence.counted_intervals.sum(&:seconds)

    serialized = JSON.generate(outcome.to_h)
    parsed = JSON.parse(serialized)
    assert_equal ["first", "second"], parsed["feasible_selections"]
    assert parsed["sets"].any? { |set| set["selection"] == "second" }
  end

  def test_daily_and_weekly_cannot_pick_different_occurrences
    ctx = ShiftUsageScenario.build
    ledger = ctx[:ledger]
    day = ctx[:day]
    week = ctx[:week]

    daily_first = ledger.issue_daily!("nyc", day, selection: :first)
    weekly_first = ledger.issue_weekly!("nyc", week, selection: :first)
    weekly_second = ledger.project_report(kind: :weekly, station_id: "nyc", period_key: week, selection: :second)

    assert ledger.check_consistency!(daily_first, weekly_first)

    outcome = ledger.review(daily_first, weekly_second)
    refute outcome.consistent?
    assert_equal 1, outcome.mixed_picks.size
    assert_equal [:first, :second], outcome.mixed_picks.first[:selections]

    error = assert_raises(SU::ConsistencyError) do
      ledger.check_consistency!(daily_first, weekly_second)
    end
    assert_includes error.message, "same occurrence"
  end

  def test_fabricated_three_units_with_sixty_minutes_is_flagged
    ctx = ShiftUsageScenario.build
    ledger = ctx[:ledger]
    stamp_key = ctx[:stamp].key

    bad_report = SU::Report.new(
      id: "bad-3-units-60-min", kind: :daily, station_id: "nyc", period_key: ctx[:day],
      selection: :second, version: 1, status: :confirmed, units: 3, covered_seconds: 3600.0,
      scope_keys: [stamp_key]
    )

    outcome = ledger.review(bad_report)
    assert_equal 1, outcome.invalid_reports.size
    invalid = outcome.invalid_reports.first
    assert_equal 3, invalid.expected_units
    assert_equal 1800.0, invalid.expected_seconds
    assert invalid.pairing_mismatch?
    assert_includes invalid.message, "3 units / 60.0 minutes"
    assert_includes invalid.message, "3 units / 30.0 minutes"
    refute outcome.valid?
  end

  def test_retroactive_second_approval_allows_reissue_to_three_ninety_and_keeps_old_pending_report
    ctx = ShiftUsageScenario.build
    ledger = ctx[:ledger]
    sid = "nyc"
    day = ctx[:day]
    week = ctx[:week]

    old_daily = ledger.issue_daily!(sid, day, selection: :first, created_at: Time.utc(2026, 11, 1, 20, 0))
    old_weekly = ledger.issue_weekly!(sid, week, selection: :first, created_at: Time.utc(2026, 11, 1, 21, 0))
    assert old_daily.pending_review?
    assert old_weekly.pending_review?

    ledger.approve_first_occurrence!(sid, day, countersign_by: "on-site-reviewer-a",
                                    at: Time.utc(2026, 11, 2, 9, 0))
    confirmed_first_daily = ledger.issue_daily!(sid, day, selection: :first,
                                                created_at: Time.utc(2026, 11, 2, 9, 30))
    assert confirmed_first_daily.confirmed?
    assert_equal [0, 60.0], confirmed_first_daily.pairing

    ledger.approve_second_occurrence!(sid, day, countersign_by: "on-site-reviewer-b",
                                      at: Time.utc(2026, 11, 3, 10, 0))
    assert_equal :both, ctx[:stamp].current_selection
    assert ctx[:stamp].selection_permitted?(:both)

    reissued_daily = ledger.issue_daily!(sid, day, selection: :both,
                                         created_at: Time.utc(2026, 11, 3, 10, 30))
    reissued_weekly = ledger.issue_weekly!(sid, week, selection: :both,
                                           created_at: Time.utc(2026, 11, 3, 10, 45))

    assert reissued_daily.confirmed?
    assert reissued_weekly.confirmed?
    assert_equal [3, 90.0], reissued_daily.pairing
    assert_equal [8, 150.0], reissued_weekly.pairing

    history = ledger.history(sid, :daily, day)
    assert_equal [1, 2, 3], history.map(&:version)
    assert_same old_daily, history.first
    assert old_daily.pending_review?
    assert_equal :duplicate_zero_one_unresolved, old_daily.reason_code
    assert_includes old_daily.reason, "待照签复核"
    assert_equal [0, 60.0], old_daily.pairing
    assert_equal confirmed_first_daily.id, old_daily.superseded_by_id
    assert_equal reissued_daily.id, confirmed_first_daily.superseded_by_id

    settled = ledger.review(reissued_daily, reissued_weekly)
    assert_equal [:both], settled.feasible_sets.map(&:selection)
    assert ledger.check_consistency!(reissued_daily, reissued_weekly)

    assert old_weekly.pending_review?
    assert_includes old_weekly.reason, "同一次实际发生"
  end

  def test_confirming_only_the_second_occurrence_settles_three_thirty_consistently
    ctx = ShiftUsageScenario.build
    ledger = ctx[:ledger]
    sid = "nyc"
    day = ctx[:day]
    week = ctx[:week]

    ledger.approve_second_occurrence!(sid, day, countersign_by: "on-site-reviewer",
                                     at: Time.utc(2026, 11, 2, 11, 0))
    assert_equal :second, ctx[:stamp].current_selection

    daily = ledger.issue_daily!(sid, day, selection: :second)
    weekly = ledger.issue_weekly!(sid, week, selection: :second)

    assert daily.confirmed?
    assert weekly.confirmed?
    assert_equal [3, 30.0], daily.pairing
    assert_equal [8, 90.0], weekly.pairing

    outcome = ledger.review(daily, weekly)
    assert_equal [:second], outcome.feasible_sets.map(&:selection)
    assert ledger.check_consistency!(daily, weekly)
  end

  def test_spring_placeholder_only_day_report_has_no_denominator
    ledger = SU::Ledger.new
    ledger.add_station(SU::Station.new(id: "spring-station", time_zone: "America/New_York"))
    spring_day = Date.new(2026, 3, 8)

    ledger.add_window(
      id: "spring-skip", station_id: "spring-station", day: spring_day, label: "02",
      occurrence: :only, skipped: true, kind: :spring_skipped,
      start_at: Time.utc(2026, 3, 8, 7, 0), end_at: Time.utc(2026, 3, 8, 8, 0)
    )
    ledger.add_segment(
      id: "spring-placeholder", station_id: "spring-station", placeholder: true,
      kind: :display_placeholder,
      start_at: Time.utc(2026, 3, 8, 7, 0), end_at: Time.utc(2026, 3, 8, 8, 0)
    )

    report = ledger.project_report(
      kind: :daily, station_id: "spring-station", period_key: spring_day, selection: :only
    )

    assert_equal 0, report.units
    assert_equal 0.0, report.covered_minutes
    assert_nil report.rate_per_minute
    assert_nil report.reason_code
  end

  def test_day_start_two_station_files_real_intervals_under_its_own_business_day
    ctx = ShiftUsageScenario.build(station_id: "biz", day_start: 2, include_normal_day: false)
    ledger = ctx[:ledger]
    station = ctx[:station]

    assert_equal "America/New_York", station.time_zone.name
    assert_equal 2.0, station.day_start
    assert_equal Date.new(2026, 10, 31), station.business_day_key(Time.utc(2026, 11, 1, 5, 0))
    assert_equal Date.new(2026, 10, 31), station.business_day_key(Time.utc(2026, 11, 1, 6, 30))
    assert_equal Date.new(2026, 10, 25), station.business_week_key(Time.utc(2026, 11, 1, 6, 30))

    first = ledger.daily_totals("biz", Date.new(2026, 10, 31), selection: :first)
    second = ledger.daily_totals("biz", Date.new(2026, 10, 31), selection: :second)
    both = ledger.daily_totals("biz", Date.new(2026, 10, 31), selection: :both)

    assert_equal [0, 60.0], first.pairing
    assert_equal [3, 30.0], second.pairing
    assert_equal [3, 90.0], both.pairing

    report = ledger.issue_daily!("biz", Date.new(2026, 10, 31), selection: :both)
    assert_equal Date.new(2026, 10, 31), report.period_key
    assert_equal [3, 90.0], report.pairing
    assert report.pending_review?
  end

  def test_groupdate_enumerable_buckets_match_station_business_day
    rows = [
      Struct.new(:at).new(Time.utc(2026, 11, 1, 5, 5)),
      Struct.new(:at).new(Time.utc(2026, 11, 1, 6, 20))
    ]

    shifted = rows.group_by_day(time_zone: "America/New_York", day_start: 2) { |row| row.at }
    assert_equal [Date.new(2026, 10, 31)], shifted.keys

    midnight = rows.group_by_day(time_zone: "America/New_York") { |row| row.at }
    assert_equal [Date.new(2026, 11, 1)], midnight.keys
  end

  def test_top_level_shift_usage_alias_and_facade_exist
    assert_equal Groupdate::ShiftUsage, ShiftUsage
    assert_equal "1.0.0", Groupdate::ShiftUsage::VERSION
    ledger = SU::Ledger.new
    assert_kind_of SU::Ledger, ledger
  end
end

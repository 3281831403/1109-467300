require_relative "helper"

class TestDependencyScheduler < Kiba::Test
  Dependency = Kiba::Dependency

  def build_line(a1_requires_tail: false)
    scheduler = Dependency::Scheduler.new
    scheduler.external(:a_range_v2)

    a = scheduler.track(:A)
    a1_requirements = [{external: :a_range_v2}]
    a1_requirements << {item: :b_settlement} if a1_requires_tail
    a.item(:A1,
      requires: a1_requirements,
      outputs: [:calibration],
      value: {factory: :A, reading: :A1})

    b = scheduler.track(:B)
    b.item(:B1, value: {factory: :B, reading: :B1})
    b.item(:B2,
      requires: [{output: :A1, name: :calibration}],
      value: {factory: :B, reading: :B2})
    b.close(expect: [:B1, :B2])
    b.tail(:b_settlement,
      requires: [{item: :B2}],
      value: {factory: :B, settlement: true})

    c = scheduler.track(:C)
    c.item(:C1, value: {factory: :C, reading: :C1})
    c.close
    c.tail(:c_settlement,
      requires: [{item: :C1}],
      value: {factory: :C, settlement: true})

    scheduler
  end

  def delivered(scheduler)
    scheduler.receipt.delivered_keys
  end

  def test_before_range_table_only_legal_items_are_delivered
    scheduler = build_line

    receipt = scheduler.run

    assert_equal [:B1, :C1, :c_settlement], receipt.delivered_keys
    assert_equal [:A1, :B2, :b_settlement], receipt.pending.values.flatten
    refute receipt.blocked?
    assert_equal [], receipt.cycles
  end

  def test_range_table_delivery_releases_a_then_b_and_b_tail
    scheduler = build_line
    scheduler.run

    scheduler.deliver(:a_range_v2, "v2")
    receipt = scheduler.run

    assert_equal [:B1, :C1, :c_settlement, :A1, :B2, :b_settlement], receipt.delivered_keys
    assert_equal({A: [], B: [], C: []}, receipt.pending)
    refute receipt.blocked?
  end

  def test_each_factory_keeps_its_own_receiving_order
    scheduler = Dependency::Scheduler.new
    scheduler.external(:range_v2)

    b = scheduler.track(:B)
    b.item(:B1, requires: [{external: :range_v2}], value: {reading: :B1})
    b.item(:B2, value: {reading: :B2})

    first = scheduler.run
    assert_equal [], first.delivered_keys
    assert_equal [:B1, :B2], first.pending[:B]

    scheduler.deliver(:range_v2, "v2")
    second = scheduler.run
    assert_equal [:B1, :B2], second.delivered_keys
  end

  def test_later_item_never_overtakes_an_earlier_owed_item
    scheduler = Dependency::Scheduler.new
    scheduler.external(:range_v2)

    b = scheduler.track(:B)
    b.item(:B1, requires: [{external: :range_v2}], value: {reading: :B1})
    b.item(:B2, value: {reading: :B2})

    receipt = scheduler.run

    refute_includes receipt.delivered_keys, :B2
    assert_equal :waiting, receipt.status_for(:B2)
    assert_equal :head_of_line, receipt.waiting_on(:B2)[:reason]
  end

  def test_pending_external_never_reports_a_cycle
    scheduler = build_line(a1_requires_tail: true)

    receipt = scheduler.run

    assert_equal [], receipt.cycles
    refute receipt.deadlocked?
    assert_equal :waiting, receipt.status_for(:A1)
    assert_equal :waiting, receipt.status_for(:B2)
  end

  def test_real_cycle_is_reported_after_range_is_decided
    scheduler = build_line(a1_requires_tail: true)
    scheduler.run
    scheduler.deliver(:a_range_v2, "v2")

    receipt = scheduler.run

    assert receipt.deadlocked?
    assert_equal [[:A1, :B2, :b_settlement]].sort, receipt.cycles.map { |c| c[:keys] }.sort
    assert_equal :blocked, receipt.status_for(:A1)
    assert_equal :blocked, receipt.status_for(:B2)
    assert_equal :blocked, receipt.status_for(:b_settlement)
  end

  def test_legally_delivered_items_are_not_failed_by_the_cycle
    scheduler = build_line(a1_requires_tail: true)
    scheduler.run
    scheduler.deliver(:a_range_v2, "v2")

    receipt = scheduler.run

    assert_equal [:B1, :C1, :c_settlement], receipt.delivered_keys
    assert_equal :delivered, receipt.status_for(:B1)
    assert_equal :delivered, receipt.status_for(:C1)
    assert_equal :delivered, receipt.status_for(:c_settlement)
    refute_includes receipt.blocked_keys, :B1
    refute_includes receipt.blocked_keys, :C1
    refute_includes receipt.blocked_keys, :c_settlement
  end

  def test_closing_external_without_delivery_still_reports_the_cycle
    scheduler = build_line(a1_requires_tail: true)
    scheduler.run
    scheduler.close_external(:a_range_v2)

    receipt = scheduler.run

    assert receipt.deadlocked?
    assert_equal [["A1", "B2", "b_settlement"]], receipt.cycles.map { |c| c[:keys].map(&:to_s) }
  end

  def test_independent_factory_finishes_even_when_others_are_cyclic
    scheduler = build_line(a1_requires_tail: true)
    scheduler.run
    scheduler.deliver(:a_range_v2, "v2")

    receipt = scheduler.run

    assert_equal :delivered, receipt.status_for(:C1)
    assert_equal :delivered, receipt.status_for(:c_settlement)
    assert_equal [], receipt.pending[:C]
  end

  def test_receipt_exposes_per_factory_pending_and_allowed_last_item
    scheduler = Dependency::Scheduler.new
    scheduler.external(:range_v2)

    a = scheduler.track(:A)
    a.item(:A1, requires: [{external: :range_v2}], value: {reading: :A1})
    a.close(last: :A3, expect: [:A1, :A2])

    receipt = scheduler.run

    assert_equal [:A1], receipt.pending[:A]
    assert_equal({A: [:A1]}, receipt.pending)
    assert_equal :A3, receipt.track(:A)[:last_allowed]
    assert_equal [:A2], receipt.track(:A)[:missing]
  end

  def test_threshold_count_uses_own_receiving_order
    scheduler = Dependency::Scheduler.new
    a = scheduler.track(:A)
    a.item(:A1, value: 5)
    a.item(:A2, value: 15)
    a.item(:A3, value: 8)
    a.item(:A4, value: 21)
    a.tail(:a_settlement, value: 99)

    scheduler.run

    assert_equal 2, a.crossings(10)
    assert_equal 4, a.crossings(0)
    assert_equal 0, a.crossings(99)
  end

  def test_allowed_last_item_range_is_reported
    scheduler = Dependency::Scheduler.new
    a = scheduler.track(:A)
    a.item(:A1, value: 1)
    a.item(:A2, value: 2)
    a.item(:A3, value: 3)
    a.item(:A4, value: 4)
    a.close(last: :A3, expect: [:A1, :A2, :A3])

    receipt = scheduler.run

    assert_equal :A3, receipt.track(:A)[:last_allowed]
    assert_equal [:A4], receipt.track(:A)[:out_of_range]
    assert_equal [], receipt.track(:A)[:missing]
    refute_includes receipt.delivered_keys, :A4
  end

  def test_expected_item_that_never_arrived_is_reported
    scheduler = Dependency::Scheduler.new
    a = scheduler.track(:A)
    a.item(:A1, value: 1)
    a.close(expect: [:A1, :A2])

    receipt = scheduler.run

    assert_equal [:A2], receipt.track(:A)[:missing]
    assert_equal [], receipt.pending[:A]
    refute receipt.complete?
  end

  def test_dependency_source_only_yields_newly_released_rows
    scheduler = build_line
    source = Dependency::KibaSource.new(scheduler)
    first = []
    source.each { |row| first << row }

    second = []
    source.each { |row| second << row }

    assert_equal [:B1, :C1, :c_settlement].map { |key|
      scheduler.items.fetch(key).value
    }, first
    assert_equal [], second
  end

  def test_ordinary_kiba_line_still_works
    rows = []
    Kiba.run do
      source TestEnumerableSource, [1, 2, 3]
      destination TestArrayDestination, rows
    end

    assert_equal [1, 2, 3], rows
  end

  def test_dependency_source_can_feed_a_normal_kiba_line
    scheduler = build_line
    rows = []

    Kiba.run do
      source Dependency::KibaSource, scheduler
      destination TestArrayDestination, rows
    end

    assert_equal [
      {factory: :B, reading: :B1},
      {factory: :C, reading: :C1},
      {factory: :C, settlement: true}
    ], rows
  end
end

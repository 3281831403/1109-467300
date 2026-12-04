require "minitest/autorun"
require_relative "../lib/repair_dashboard_plan"

class RepairDashboardPlanTest < Minitest::Test
  include RepairDashboard

  def setup
    @baseline = Scenario.baseline_catalog
    @conflict = Scenario.revision_conflict_catalog
    @percent = Scenario.percent_only_late_catalog
  end

  def test_canonical_pairs_and_combined_rate
    assert_equal CountPair.new(3, 20), Scenario::DAY_PAIR
    assert_equal CountPair.new(1, 10), Scenario::LATE_PAIR
    assert_equal CountPair.new(4, 30), Scenario::FULL_PAIR
    assert_in_delta 0.15, Scenario::DAY_PAIR.rate, 1e-12
    assert_in_delta 0.10, Scenario::LATE_PAIR.rate, 1e-12
    assert_in_delta 2.0 / 15.0, Scenario::FULL_PAIR.rate, 1e-12
    assert_equal 13.33, Scenario::FULL_PAIR.rate_percent
  end

  def test_half_open_boundary_entry_from_raw_details
    detail = @baseline.detail

    day = detail.counts_for(Scenario::DAY_WINDOW)
    late = detail.counts_for(Scenario::LATE_WINDOW)
    full = detail.counts_for(Scenario::FULL_WINDOW)

    assert_equal "3/20", day.to_s
    assert_equal "1/10", late.to_s
    assert_equal "4/30", full.to_s

    # 09:00:00 整点到货属于 [9,11) 起点
    assert Scenario::DAY_WINDOW.include?(Scenario::T09)
    # 11:00:00 整点到货归入晚段 [11,13)，不进日班
    assert Scenario::LATE_WINDOW.include?(Scenario::T11)
    refute Scenario::DAY_WINDOW.include?(Scenario::T11)
    # 13:00:00 整点是全班终点，半开排除
    refute Scenario::FULL_WINDOW.include?(Scenario::T13)
    refute Scenario::LATE_WINDOW.include?(Scenario::T13)
    # 08:59:59 在起点之前
    refute Scenario::DAY_WINDOW.include?(Scenario::T085959)
  end

  def test_duplicate_scans_of_same_batch_are_not_double_counted
    detail = @baseline.detail
    correct = detail.counts_for(Scenario::DAY_WINDOW)
    raw_rows = detail.raw_row_counts_for(Scenario::DAY_WINDOW)

    # 两行重复扫描使朴素行计数变成 4/22；按 batch_id 去重后必须回到存桶对 3/20
    assert_equal "4/22", raw_rows.to_s
    assert_equal "3/20", correct.to_s
    assert_equal 22, detail.events_in(Scenario::DAY_WINDOW).length
    assert_equal 20, detail.events_in(Scenario::DAY_WINDOW).map(&:batch_id).uniq.length
  end

  def test_inclusive_boundary_calibers_produce_wrong_counts
    detail = @baseline.detail

    day_inclusive_end = Window.new("日班闭右端", Scenario::T09, Scenario::T11 + 1)
    full_inclusive_end = Window.new("全班闭右端", Scenario::T09, Scenario::T13 + 1)

    # 把 11:00 整点的 3 个晚段批次（含 1 返修）误并入日班 -> 4/23
    assert_equal "4/23", detail.counts_for(day_inclusive_end).to_s
    # 把 13:00 整点的 2 个窗外批次（含 1 返修）误并入全班 -> 5/32
    assert_equal "5/32", detail.counts_for(full_inclusive_end).to_s
  end

  def test_separate_procurement_costs_five_shared_costs_three
    separate = PlanComparison.separate(@baseline)
    shared = PlanComparison.shared(@baseline)

    assert_equal 5, separate.total_cost
    assert_equal 3, shared.total_cost

    separate_actions = separate.ledger.entries.map { |entry| [entry.source_id, entry.action, entry.units] }
    assert_includes separate_actions, ["day_shift_independent_summary", :read, 2]
    assert_includes separate_actions, ["repair_detail_archive", :open, 3]
    assert_equal 2 + 3, separate.ledger.total

    shared_entries = shared.ledger.entries
    open_entries = shared_entries.select { |entry| entry.action == :open }
    assert_equal 1, open_entries.length
    assert_equal "repair_detail_archive", open_entries.first.source_id
    assert_equal 3, open_entries.first.units
    reuse = shared_entries.select { |entry| entry.action == :reuse }
    assert_equal 1, reuse.length
    assert_equal 0, reuse.sum(&:units)
    assert_equal 3, shared.ledger.total

    # 两种取数路线的日班结果必须同为 3/20；共用计划全班为 4/30
    assert_equal "3/20", separate.day_pair.to_s
    assert_equal "3/20", shared.day_pair.to_s
    assert_equal "4/30", separate.full_pair.to_s
    assert_equal "4/30", shared.full_pair.to_s
  end

  def test_baseline_coverage_is_fully_verified_and_revision_gate_signs
    analyzer = CoverageAnalyzer.new(@baseline)
    day_analysis = analyzer.analyze(Scenario::DAY_WINDOW)
    full_analysis = analyzer.analyze(Scenario::FULL_WINDOW)

    assert day_analysis.verifiable
    assert full_analysis.verifiable
    assert_equal "3/20", day_analysis.pair.to_s
    assert_equal "4/30", full_analysis.pair.to_s
    assert_empty day_analysis.missing_segments
    assert_empty full_analysis.missing_segments
    assert_equal [REVISION_APPROVED_R1], day_analysis.revision_ids
    assert_equal [REVISION_APPROVED_R1], full_analysis.revision_ids

    decision = RevisionGate.evaluate([day_analysis, full_analysis],
                                     approved_revision: REVISION_APPROVED_R1)
    assert decision.publishable
    assert_equal :signed, decision.decision
  end

  def test_revision_marker_flip_blocks_joint_release_even_though_each_window_assembles
    analyzer = CoverageAnalyzer.new(@conflict)
    day_analysis = analyzer.analyze(Scenario::DAY_WINDOW)
    full_analysis = analyzer.analyze(Scenario::FULL_WINDOW)

    # 数字各自仍能拼出
    assert_equal "3/20", day_analysis.pair.to_s
    assert_equal "4/30", full_analysis.pair.to_s
    assert_equal [REVISION_ALT_R2], day_analysis.revision_ids
    assert_equal [REVISION_ALT_R2, REVISION_APPROVED_R1].sort, full_analysis.revision_ids.sort

    decision = RevisionGate.evaluate([day_analysis, full_analysis])
    refute decision.publishable
    assert_equal :blocked, decision.decision
    assert_includes decision.revisions, REVISION_ALT_R2
    assert_includes decision.revisions, REVISION_APPROVED_R1
    assert_includes decision.reason, "不能一起签"

    approved_only_r1 = RevisionGate.evaluate([day_analysis, full_analysis],
                                             approved_revision: REVISION_APPROVED_R1)
    refute approved_only_r1.publishable
  end

  def test_percent_only_late_bucket_flags_missing_denominator_and_half_open_gap
    analyzer = CoverageAnalyzer.new(@percent)
    day_analysis = analyzer.analyze(Scenario::DAY_WINDOW)
    full_analysis = analyzer.analyze(Scenario::FULL_WINDOW)

    assert day_analysis.verifiable
    assert_equal "3/20", day_analysis.pair.to_s
    assert_empty day_analysis.missing_segments

    refute full_analysis.verifiable
    assert_equal 1, full_analysis.missing_segments.length
    assert_equal "[11:00:00, 13:00:00)", full_analysis.missing_segments.first.notation
    # 全班整体不可核：只保留已核前缀 [9,11) 的 3/20，绝不拼出 4/30
    refute full_analysis.verifiable
    assert_equal "3/20", full_analysis.pair.to_s

    late_trace = full_analysis.traces.find { |trace| trace.segment == Scenario::LATE_WINDOW }
    assert_equal :percent_only, late_trace.status
    assert_nil late_trace.adopted_pair
    assert_includes late_trace.note, "缺实检数"
    assert_equal 10.0, late_trace.bucket.rate_percent

    day_trace = day_analysis.traces.first
    assert_equal :verified, day_trace.status
    assert_equal "3/20", day_trace.adopted_pair.to_s
    assert_equal "3/20", day_trace.detail_pair.to_s

    # 已核覆盖仍可分别追溯：日班覆盖 [9,11) 整段；全班已核前缀只有 [9,11)
    assert_equal ["[09:00:00, 11:00:00)"],
                 full_analysis.traces.select(&:verified?).map { |t| t.segment.notation }
  end

  def test_bucket_entry_classification_new_pairs_vs_old_percent
    paired = Scenario.paired_buckets
    legacy = Scenario.legacy_late_bucket

    assert paired.all?(&:paired?)
    assert_equal [3, 20], [paired.first.pair.repair, paired.first.pair.inspected]
    assert_equal [1, 10], [paired.last.pair.repair, paired.last.pair.inspected]
    assert_equal 120, paired.first.interval.to_s.sub("m", "").to_i

    assert legacy.percent_only?
    assert_nil legacy.pair
    assert_equal 10.0, legacy.rate_percent
    assert_raises(ArgumentError) do
      Bucket.new(id: "bad", start_at: Scenario::T11, end_at: Scenario::T13,
                 revision: "r", source_id: "s")
    end
  end
end

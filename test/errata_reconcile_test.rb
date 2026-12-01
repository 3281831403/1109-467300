# frozen_string_literal: true

# Self-contained minitest coverage for Rover::Errata (合卷勘误核回原分片).
# Does not require test_helper so it runs under the minimal .gsb bundle too:
#   ruby -Ilib test/errata_reconcile_test.rb
# or:
#   bundle exec ruby -Ilib test/errata_reconcile_test.rb

require "minitest/autorun"
require "json"
require_relative "../lib/rover-df"

class ErrataReconcileTest < Minitest::Test
  A = ["u64", "a", 0].freeze
  B = ["u64", "b", 0].freeze
  C = ["f64", "c", 0].freeze

  def canonical_shards
    u = Rover::DataFrame.new(
      {"a" => [2**63], "b" => [2**63 + 1]},
      types: {"a" => :uint64, "b" => :uint64}
    )
    f = Rover::DataFrame.new({"c" => [2**63]}, types: {"c" => :float64})
    [u, f]
  end

  def canonical_volume(u, f)
    Rover::Errata::ConsolidatedVolume.new(
      shards: {"u64" => u, "f64" => f},
      windows: [
        {id: "W1", entries: [{id: "l1", reading: B, baseline: A, delta: 1}]},
        {id: "W2", entries: [{id: "l1", reading: C, baseline: B, delta: -1}]}
      ]
    )
  end

  def order(delta_w2)
    Rover::Errata::WorkOrder.new(id: "WO").tap do |wo|
      wo.seal(A)
      wo.set_difference(B, A, 3, window: "W1", entry: "l1")
      wo.set_difference(C, B, delta_w2, window: "W2", entry: "l1")
    end
  end

  def test_float64_cannot_hold_2_pow_63_plus_2_whole_batch_rejected
    u, f = canonical_shards
    volume = canonical_volume(u, f)

    result = volume.reconcile(order(-1))

    assert_equal :rejected, result.status
    issue = result.issues.find { |i| i.code == :unrepresentable_value }
    refute_nil issue
    assert_equal ["W2"], issue.windows
    assert_equal ["f64:c[0]"], issue.cells.map(&:to_s)
    assert_equal "9223372036854775810/1", issue.details[:solved_exact]

    # Nothing was written: the original shard cells are untouched.
    assert_equal 2**63, u[:a][0]
    assert_equal 2**63 + 1, u[:b][0]
    assert_equal Rational(2**63), f[:c][0].to_r
    assert_raises(Rover::Errata::Error) { result.apply! }
  end

  def test_approved_minus_three_signs_and_writeback_reopens_real_cells
    u, f = canonical_shards
    volume = canonical_volume(u, f)

    result = volume.apply_errata(order(-3))

    assert_equal :accepted, result.status, result.issues.map(&:to_h).inspect
    assert result.applied?
    assert_equal :uint64, u[:b].type
    assert_equal 2**63 + 3, u[:b][0]
    assert_kind_of Integer, u[:b][0]
    assert_equal :float64, f[:c].type
    assert_equal Rational(2**63), f[:c][0].to_r
    assert_equal({"l1" => 3}, volume.recompute_window("W1"))
    assert_equal({"l1" => -3}, volume.recompute_window("W2"))
    assert_empty result.verify!
    assert_equal [B], result.plan.keys.map(&:to_a)
  end

  def test_same_cell_in_two_windows_is_one_writable_reading
    u, f = canonical_shards
    volume = canonical_volume(u, f)

    assert_equal [B], volume.overlapping_refs.map(&:to_a)
    assert_equal 2, volume.occurrences_of(B).size

    result = volume.reconcile(order(-3))
    assert_equal [B], result.writes.map { |w| w.ref.to_a }
  end

  def test_equal_display_values_in_different_cells_stay_separate
    u, f = canonical_shards
    volume = canonical_volume(u, f)

    assert_equal u[:a][0], f[:c][0]
    refs = volume.distinct_refs
    assert_equal 3, refs.size
    assert_includes refs, Rover::Errata::CellRef.coerce(A)
    assert_includes refs, Rover::Errata::CellRef.coerce(C)
  end

  def test_merge_order_does_not_change_outcome
    outcomes = []
    [["W1", "W2"], ["W2", "W1"]].each do |order_ids|
      u, f = canonical_shards
      windows =
        if order_ids == %w[W1 W2]
          [
            {id: "W1", entries: [{id: "l1", reading: B, baseline: A, delta: 1}]},
            {id: "W2", entries: [{id: "l1", reading: C, baseline: B, delta: -1}]}
          ]
        else
          [
            {id: "W2", entries: [{id: "l1", reading: C, baseline: B, delta: -1}]},
            {id: "W1", entries: [{id: "l1", reading: B, baseline: A, delta: 1}]}
          ]
        end
      volume = Rover::Errata::ConsolidatedVolume.new(shards: {"u64" => u, "f64" => f}, windows: windows)
      result = volume.apply_errata(order(-3))
      assert_equal :accepted, result.status, result.issues.map(&:to_h).inspect
      outcomes << [u[:b][0], volume.recompute_window("W1")["l1"], volume.recompute_window("W2")["l1"]]
    end
    assert_equal [[2**63 + 3, 3, -3], [2**63 + 3, 3, -3]], outcomes
  end

  def test_missing_column_has_traceable_rejection
    u = Rover::DataFrame.new({"b" => [1]}, types: {"b" => :uint64})
    ghost = ["u64", "missing", 0]
    volume = Rover::Errata::ConsolidatedVolume.new(
      shards: {"u64" => u},
      windows: [{id: "WM", entries: [{id: "l1", reading: ghost, baseline: B, delta: 1}]}]
    )
    wo = Rover::Errata::WorkOrder.new
    wo.set_difference(ghost, B, 1, window: "WM")

    result = volume.reconcile(wo)
    assert_equal :rejected, result.status
    issue = result.issues.find { |i| i.code == :missing_column }
    refute_nil issue
    assert_equal ["WM"], issue.windows
    assert_equal ["u64:missing[0]"], issue.cells.map(&:to_s)
  end

  def test_original_null_and_nan_are_rejected_for_difference_corrections
    n = Rover::DataFrame.new({"v" => [nil, 5]}, types: {"v" => :object})
    g = Rover::DataFrame.new({"x" => [Float::NAN]}, types: {"x" => :float64})
    u = Rover::DataFrame.new({"b" => [10]}, types: {"b" => :uint64})
    nref = ["n", "v", 0]
    gref = ["g", "x", 0]
    bref = ["u", "b", 0]
    volume = Rover::Errata::ConsolidatedVolume.new(
      shards: {"n" => n, "g" => g, "u" => u},
      windows: [
        {id: "WN", entries: [{id: "l1", reading: nref, baseline: bref, delta: 1}]},
        {id: "WG", entries: [{id: "l1", reading: gref, baseline: bref, delta: -1}]}
      ]
    )
    wo = Rover::Errata::WorkOrder.new(sealed: [bref])
    wo.set_difference(nref, bref, 1, window: "WN")
    wo.set_difference(gref, bref, -1, window: "WG")

    result = volume.reconcile(wo)
    assert_equal :rejected, result.status
    assert_includes result.issues.map(&:code), :original_null
    assert_includes result.issues.map(&:code), :nan_value
    assert_nil n[:v][0]
    assert g[:x][0].nan?
  end

  def test_absolute_repair_of_null_cell_is_accepted
    n = Rover::DataFrame.new({"v" => [nil]}, types: {"v" => :object})
    volume = Rover::Errata::ConsolidatedVolume.new(shards: {"n" => n})
    wo = Rover::Errata::WorkOrder.new
    wo.set_absolute(["n", "v", 0], 42)

    result = volume.apply_errata(wo)
    assert_equal :accepted, result.status, result.issues.map(&:to_h).inspect
    assert_equal 42, n[:v][0]
  end

  def test_under_anchored_segment_with_multiple_legal_values_is_pending
    p = Rover::DataFrame.new({"x" => [10, 20]}, types: {"x" => :int64})
    x = ["p", "x", 0]
    y = ["p", "x", 1]
    volume = Rover::Errata::ConsolidatedVolume.new(
      shards: {"p" => p},
      windows: [{id: "WP", entries: [{id: "l1", reading: x, baseline: y, delta: -10}]}]
    )
    wo = Rover::Errata::WorkOrder.new
    wo.set_difference(x, y, 5, window: "WP", entry: "l1")

    result = volume.reconcile(wo)
    assert_equal :pending, result.status
    assert_equal 1, result.segments.size
    segment = result.segments.first
    assert_equal :under_anchored, segment.reason
    assert_equal ["WP"], segment.windows
    assert segment.candidate_assignments.size >= 2
    assert_empty result.writes
    assert_equal [10, 20], p[:x].to_a
    assert_raises(Rover::Errata::Error) { result.apply! }

    anchored = Rover::Errata::WorkOrder.new(sealed: [y])
    anchored.set_difference(x, y, 5, window: "WP")
    applied = volume.apply_errata(anchored)
    assert_equal :accepted, applied.status, applied.issues.map(&:to_h).inspect
    assert_equal 25, p[:x][0]
    assert_equal 20, p[:x][1]
  end

  def test_contradictory_corrections_are_rejected_without_writes
    u, = canonical_shards
    volume = Rover::Errata::ConsolidatedVolume.new(
      shards: {"u64" => u},
      windows: [{id: "W1", entries: [{id: "l1", reading: B, baseline: A, delta: 1}]}]
    )
    wo = Rover::Errata::WorkOrder.new(sealed: [A])
    wo.set_difference(B, A, 3, window: "W1")
    wo.set_difference(B, A, 4, window: "W1")

    result = volume.reconcile(wo)
    assert_equal :rejected, result.status
    assert_includes result.issues.map(&:code), :contradictory_constraint
    assert_equal 2**63 + 1, u[:b][0]
  end

  def test_integer_type_ranges_are_enforced
    i64 = Rover::DataFrame.new({"i" => [-2**63]}, types: {"i" => :int64})
    u64 = Rover::DataFrame.new({"u" => [0]}, types: {"u" => :uint64})
    volume = Rover::Errata::ConsolidatedVolume.new(shards: {"i64" => i64, "u64" => u64})

    bad = Rover::Errata::WorkOrder.new
    bad.set_absolute(["i64", "i", 0], -(2**63) - 1)
    assert_includes volume.reconcile(bad).issues.map(&:code), :value_out_of_range

    good_u = Rover::Errata::WorkOrder.new
    good_u.set_absolute(["u64", "u", 0], 2**64 - 1)
    result = volume.apply_errata(good_u)
    assert_equal :accepted, result.status, result.issues.map(&:to_h).inspect
    assert_equal 2**64 - 1, u64[:u][0]
  end

  def test_hash_facade_and_line_references
    u, f = canonical_shards
    result = Rover::Errata.reconcile(
      shards: {"u64" => u, "f64" => f},
      windows: [
        {id: "W1", entries: [{id: "l1", reading: B, baseline: A, delta: 1}]},
        {id: "W2", entries: [{id: "l1", reading: C, baseline: B, delta: -1}]}
      ],
      order: {
        sealed: [A],
        corrections: [
          {window: "W1", entry: "l1", delta: 3},
          {window: "W2", entry: "l1", delta: -3}
        ]
      },
      apply: true
    )
    assert_equal :accepted, result.status, result.issues.map(&:to_h).inspect
    assert_equal 2**63 + 3, u[:b][0]
    assert_equal Rational(2**63), f[:c][0].to_r
  end

  def test_archive_is_sparse_and_records_provenance_and_types
    u, f = canonical_shards
    volume = canonical_volume(u, f)
    manifest = volume.archive.to_h

    assert_equal "rover-errata-archive/1", manifest[:format]
    assert_equal 4, manifest[:selections].size
    assert_equal :uint64, manifest[:selections].find { |s| s[:cell][:column] == "a" }[:type]
    assert_equal :float64, manifest[:selections].find { |s| s[:cell][:column] == "c" }[:type]
    assert JSON.parse(volume.archive.to_json)["selections"].size == 4
    assert_equal 4, volume.to_data_frame.size
  end
end

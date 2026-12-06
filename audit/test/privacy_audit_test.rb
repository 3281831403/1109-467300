# frozen_string_literal: true

require "minitest/autorun"
require_relative "../lib/privacy_audit"

class PrivacyAuditTest < Minitest::Test
  include PrivacyAudit

  def setup
    @result = XYZCase.run
  end

  def test_stage_one_two_sources_leave_x_minus_y_as_zero_or_minus_one
    stage = @result[:stage_two_sources]
    assert_equal 5, stage[:account_count]

    diff = stage[:items].find { |item| item[:name] == "diff_X_minus_Y" }
    assert_equal [-1, 0], diff[:feasible_values]
    assert diff[:ambiguous]

    accounts = stage[:accounts].map { |account| [account["X"], account["Y"], account["Z"]] }
    assert_includes accounts, [2, 2, 0]
    assert_includes accounts, [0, 0, 2]
  end

  def test_positive_count_column_collapses_the_combination
    collapsed = @result[:stage_collapsed]
    assert_equal 2, collapsed[:account_count]
    assert_equal(
      [{"X" => 0, "Y" => 0, "Z" => 2}, {"X" => 2, "Y" => 2, "Z" => 0}],
      collapsed[:accounts].sort_by { |account| [account["X"], account["Y"], account["Z"]] }
    )

    diff = collapsed[:items].find { |item| item[:name] == "diff_X_minus_Y" }
    sum_yz = collapsed[:items].find { |item| item[:name] == "sum_Y_plus_Z" }
    reading_x = collapsed[:items].find { |item| item[:name] == "reading_X" }

    assert_equal [0], diff[:feasible_values]
    assert_equal [2], sum_yz[:feasible_values]
    assert_equal [0, 2], reading_x[:feasible_values]
    refute diff[:ambiguous]
    refute sum_yz[:ambiguous]
    assert reading_x[:ambiguous]
    refute collapsed[:safe]
  end

  def test_weighted_selector_picks_safe_widened_yz_band
    selection = @result[:selection]
    assert selection[:safe_count] >= 1

    chosen = selection[:chosen]
    assert_equal ["yz-interval-1-3"], chosen[:actions].map(&:id)
    assert chosen[:safe]

    diff = chosen[:audit][:items].find { |item| item[:name] == "diff_X_minus_Y" }
    assert_equal [0, 1], diff[:feasible_values]
  end

  def test_joint_full_release_group_keeps_every_protected_item_ambiguous
    chosen = @result[:full_selection][:chosen]
    assert chosen[:safe]
    assert_equal(
      ["yz-interval-1-3", "xyz-interval-2-5", "xyz-positive-exact-2"],
      chosen[:actions].map(&:id)
    )

    chosen[:audit][:items].each do |item|
      assert item[:ambiguous],
             "protected item #{item[:name]} collapsed to #{item[:feasible_values].inspect}"
      witness = item[:witness]
      refute_nil witness
      refute_equal witness[:value_a], witness[:value_b]
      assert_equal true, witness[:indistinguishable]
    end
  end

  def test_each_witness_pair_satisfies_all_evidence
    chosen = @result[:full_selection][:chosen]
    facts = XYZCase.old_facts + chosen[:actions].filter_map(&:fact)
    chosen[:audit][:items].each do |item|
      witness = item[:witness]
      next unless witness

      assert facts.all? { |fact| fact.satisfied?(witness[:account_a]) }
      assert facts.all? { |fact| fact.satisfied?(witness[:account_b]) }
    end
  end
end

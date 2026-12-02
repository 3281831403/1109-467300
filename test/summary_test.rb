require_relative "test_helper"

class SummaryTest < Minitest::Test
  def setup
    super
    skip unless sqlite?
  end

  def test_duplicate_buckets_in_declaration_order
    create_samples

    result = daily_chain.summary(:count)
    assert_equal [["01", "N", "Tue"], ["01", "N", "Tue"]], result.map(&:values)
    assert_equal [2, 1], result.map(&:value)
    refute_equal result[0].raw_bucket(0), result[1].raw_bucket(0)
    assert_equal result[0].raw_bucket(2), result[0].raw_bucket(0)
    assert_equal Date.parse("2025-04-01"), result[0].bucket(0)
    assert_equal Date.parse("2025-04-01"), result[0].bucket(2)
    assert_nil result[0].bucket(1)
  end

  def test_same_display_from_different_physical_buckets
    create_samples

    result = daily_chain.group_by_day(:created_at, day_start: 6, series: false).summary(:count)
    april = result.select { |row| row.bucket(0).to_date.month == 4 }
    assert_equal 2, april.size
    assert_equal [Date.parse("2025-03-31"), Date.parse("2025-04-01")], april.map { |row| row.values[3] }
    assert_equal ["2025-03-31", "2025-04-01"], april.map { |row| row.raw_bucket(3) }
    assert_equal [utc.parse("2025-03-31 06:00:00"), utc.parse("2025-04-01 06:00:00")], april.map { |row| row.bucket(3) }
    assert_equal [1, 1], april.map(&:value)
  end

  def test_sum_after_split_does_not_double_count
    create_samples

    result = daily_chain.group_by_day(:created_at, day_start: 6, series: false).summary(:sum, :score)
    april = result.select { |row| row.bucket(0).to_date.month == 4 }
    assert_equal 2, april.size
    assert_equal 11, april.sum(&:value)

    ordinary = User.group_by_day(:created_at, day_start: 6, series: false).sum(:score)
    assert_equal ordinary.values.sum, result.sum(&:value)
  end

  def test_count_with_summary_option
    create_samples

    assert_equal [2, 1], daily_chain.count(summary: true).map(&:value)
    assert_equal [11, 100], daily_chain.sum(:score, summary: true).map(&:value)
  end

  def test_plain_group_before_groupdate
    create_samples

    result = User.group(:name).group_by_day(:created_at, format: "%d").group_by_day(:created_at, format: "%a").summary(:count)
    assert_equal [["N", "01", "Tue"], ["N", "01", "Tue"]], result.map(&:values)
    assert_equal [2, 1], result.map(&:value)
  end

  def test_single_query
    create_samples

    queries = []
    callback = lambda do |*, payload|
      queries << payload[:sql] if payload[:sql].match?(/\ASELECT/i) && !payload[:sql].match?(/sqlite_master/)
    end

    ActiveSupport::Notifications.subscribed(callback, "sql.active_record") do
      daily_chain.summary(:count)
    end

    assert_equal 1, queries.size
  end

  def test_ordinary_results_unchanged
    create_samples

    assert_equal ({"2025-04-01" => 2, "2025-07-01" => 1}), User.group_by_day(:created_at, format: "%Y-%m-%d", series: false).count
    assert_equal ({"N" => 3}), User.group(:name).count
  end

  private

  def create_samples
    create_user "2025-04-01 01:00:00 UTC", 1
    create_user "2025-04-01 07:00:00 UTC", 10
    create_user "2025-07-01 07:00:00 UTC", 100
    User.update_all(name: "N")
  end

  def daily_chain
    User.group_by_day(:created_at, format: "%d", series: false)
      .group(:name)
      .group_by_day(:created_at, format: "%a", series: false)
  end
end

class SummaryAccessTest < Minitest::Test
  def setup
    super
    skip unless sqlite?
    create_user "2025-04-01 01:00:00 UTC", 1
    create_user "2025-04-01 07:00:00 UTC", 10
    User.update_all(name: "N")
  end

  def test_row_can_be_looked_up_by_field
    row = User.group_by_day(:created_at, format: "%d", series: false).group(:name).group_by_day(:created_at, format: "%a", series: false).summary(:sum, :score).first
    assert_equal ["01", "Tue"], row[:created_at]
    assert_equal "N", row[:name]
    assert_equal [Date.parse("2025-04-01")] * 2, row.bucket(:created_at)
    assert_equal ["2025-04-01"] * 2, row.raw_bucket(:created_at)
    assert_equal 11, row[:value]
    assert_equal 11, row[:sum]
    assert_equal ["01", "N", "Tue"], row.display
  end

  def test_result_helpers
    result = User.group_by_day(:created_at, format: "%d", series: false).group(:name).group_by_day(:created_at, format: "%a", series: false).summary(:count)
    assert_equal [["01", "N", "Tue"]], result.values
    assert_equal [2], result.aggregate_values
    assert_equal [["01", "N", "Tue"]], result.to_h.keys
    assert_equal 2, result.to_h[["01", "N", "Tue"]]
  end
end

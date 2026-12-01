require_relative "test_helper"

class CovarianceTest < Minitest::Test
  def test_vector_covariance
    x = Rover::Vector.new([1, 2, 3, 4])
    y = Rover::Vector.new([2, 4, 6, 8])
    assert_in_delta 10.0 / 3, x.cov(y)
  end

  def test_weighted_covariance
    x = Rover::Vector.new([1, 3, 6, 10])
    y = Rover::Vector.new([2, 6, 12, 20])
    weights = Rover::Vector.new([1, 2, 3, 4])
    assert_in_delta 29.857142857142858, x.cov(y, weights)
  end

  def test_missing_pairs
    x = Rover::Vector.new([1, 7, nil])
    y = Rover::Vector.new([2, nil, 9])
    summary = x.cov_summary(y)
    assert_equal 1, summary.count
    assert_equal 1, summary.weight
    assert_nil summary.covariance
  end

  def test_station_handoff
    station_a = Rover::DataFrame.new({
      "x" => [1, 7, nil],
      "y" => [2, nil, 9],
      "weight" => [1, 1, 1]
    })
    station_b = Rover::DataFrame.new({
      "x" => [3],
      "y" => [6],
      "weight" => [1]
    })

    summary_a = station_a.cov_summary("x", "y", "weight")
    summary_b = station_b.cov_summary("x", "y", "weight")

    assert_equal 1, summary_a.count
    assert_equal 1, summary_b.count
    assert_nil summary_a.covariance
    assert_nil summary_b.covariance

    merged = Rover::PairwiseCovariance.combine(summary_a, summary_b)
    assert_equal 2, merged.count
    assert_equal 2, merged.weight
    assert_in_delta 4, merged.covariance

    combined = summary_a.merge(summary_b)
    assert_equal merged.to_h, combined.to_h
  end

  def test_merged_matches_direct_calculation
    rows = [
      {"station" => "a", "x" => 1, "y" => 2, "weight" => 1},
      {"station" => "a", "x" => 7, "y" => nil, "weight" => 1},
      {"station" => "a", "x" => nil, "y" => 9, "weight" => 1},
      {"station" => "b", "x" => 3, "y" => 6, "weight" => 1}
    ]
    df = Rover::DataFrame.new(rows)
    direct = df.cov("x", "y", "weight")
    merged = df.group("station").merged_cov_summary("x", "y", "weight")

    assert_in_delta direct, merged.covariance
    assert_equal 2, merged.count
    assert_equal 2, merged.weight
  end

  def test_calibration
    df = Rover::DataFrame.new({
      "x" => [1, 7, nil],
      "y" => [2, 9, nil],
      "weight" => [1, 1, 1]
    })
    summary = df.cov_summary("x", "y", "weight", x_scale: 10, x_offset: 5, y_scale: 2, y_offset: 1)
    expected = Rover::PairwiseCovariance.from_vectors([15, 75], [5, 19]).covariance
    assert_in_delta expected, summary.covariance
  end

  def test_large_baseline
    station_a = Rover::DataFrame.new({
      "x" => [1e12 + 1, 1e12 + 7, nil],
      "y" => [1e12 + 2, nil, 1e12 + 9],
      "weight" => [1, 1, 1]
    })
    station_b = Rover::DataFrame.new({
      "x" => [1e12 + 3],
      "y" => [1e12 + 6],
      "weight" => [1]
    })

    summary_a = station_a.cov_summary("x", "y", "weight", x_offset: 1e12, y_offset: 1e12)
    summary_b = station_b.cov_summary("x", "y", "weight", x_offset: 1e12, y_offset: 1e12)
    merged = Rover::PairwiseCovariance.combine(summary_a, summary_b)

    assert_equal 2, merged.count
    assert_equal 2, merged.weight
    assert_in_delta 4, merged.covariance
  end

  def test_different_local_offsets
    base = 1e12

    # Each station reports readings relative to its own local zero. Calibration
    # puts both stations on the same common scale before summaries are merged.
    station_a = Rover::DataFrame.new({
      "x" => [base + 1 - (base - 1000), base + 7 - (base - 1000), nil],
      "y" => [base + 2 - (base + 2000), nil, base + 9 - (base + 2000)],
      "weight" => [1, 1, 1]
    })
    station_b = Rover::DataFrame.new({
      "x" => [base + 3 - (base + 500)],
      "y" => [base + 6 - (base - 300)],
      "weight" => [1]
    })

    summary_a = station_a.cov_summary("x", "y", "weight", x_offset: base - 1000, y_offset: base + 2000)
    summary_b = station_b.cov_summary("x", "y", "weight", x_offset: base + 500, y_offset: base - 300)
    merged = Rover::PairwiseCovariance.combine([summary_a.to_h, summary_b.to_h])

    assert_equal 2, merged.count
    assert_equal 2, merged.weight
    assert_in_delta 4, merged.covariance
  end

  def test_empty
    df = Rover::DataFrame.new({"x" => [], "y" => []})
    summary = df.cov_summary("x", "y")
    assert_equal 0, summary.count
    assert_equal 0, summary.weight
    refute summary.sufficient?
    assert_nil summary.covariance
    assert_equal "no paired observations", summary.insufficient_reason
  end

  def test_single_instrument
    df = Rover::DataFrame.new({"x" => [1, 2, 3]})
    assert_raises(KeyError) do
      df.cov_summary("x", "y")
    end

    summary = df.cov_summary("x", "x")
    assert_equal 3, summary.count
    assert summary.sufficient?
  end

  def test_one_pair
    x = Rover::Vector.new([1])
    y = Rover::Vector.new([2])
    summary = x.cov_summary(y)
    assert_equal 1, summary.count
    assert_nil summary.covariance
    assert_equal "fewer than two paired observations", summary.insufficient_reason
  end

  def test_zero_denominator
    summary = Rover::PairwiseCovariance.from_h({
      "count" => 1,
      "weight" => 1,
      "sum_weight_sq" => 1,
      "mean_x" => 1,
      "mean_y" => 3,
      "co_moment" => 0
    })
    assert_equal 1, summary.count
    assert_equal 1, summary.weight
    assert_equal 0, summary.denominator
    assert_nil summary.covariance
    refute summary.sufficient?
  end

  def test_grouped_summaries
    df = Rover::DataFrame.new({
      "station" => ["a", "a", "b", "b"],
      "x" => [1, 2, 3, 4],
      "y" => [2, 4, 6, 8],
      "weight" => [1, 1, 1, 1]
    })
    summaries = df.group("station").cov_summary("x", "y", "weight")
    assert_equal ["a", "b"], summaries["station"].to_a
    assert_equal [2, 2], summaries["count"].to_a
    assert_in_delta 1, summaries["covariance"][0]
    assert_in_delta 1, summaries["covariance"][1]

    merged = df.group("station").merged_cov_summary("x", "y", "weight")
    assert_in_delta df.cov("x", "y", "weight"), merged.covariance
  end

  def test_from_h
    hash = {
      "count" => 2,
      "weight" => 2,
      "sum_weight_sq" => 2,
      "mean_x" => 2,
      "mean_y" => 4,
      "co_moment" => 4
    }
    summary = Rover::PairwiseCovariance.from_h(hash)
    assert_in_delta 4, summary.covariance

    merged = Rover::PairwiseCovariance.combine([hash])
    assert_equal 2, merged.count
    assert_equal 2, merged.weight
    assert_in_delta 4, merged.covariance
  end

  def test_summary_round_trip
    df = Rover::DataFrame.new({"x" => [1, 2, 3, 4], "y" => [2, 4, 6, 8]})
    summary = df.cov_summary("x", "y")
    restored = Rover::PairwiseCovariance.from_h(summary.to_h)
    assert_equal summary.to_h, restored.to_h
    assert_in_delta summary.covariance, restored.covariance
  end

  def test_cov_matrix
    df = Rover::DataFrame.new({
      "x" => [1, nil, 3],
      "y" => [2, 4, nil],
      "z" => [5, 6, 7]
    })
    matrix = df.cov_matrix
    assert_equal ["x", "y", "z"], matrix.keys
    assert_equal 1, matrix["x"]["y"].count
    assert_equal 2, matrix["x"]["z"].count
    assert_equal 2, matrix["y"]["z"].count
    assert_nil matrix["x"]["y"].covariance
  end

  def test_cov_matrix_columns
    df = Rover::DataFrame.new({"x" => [1, 2, 3], "y" => [2, 4, 6], "label" => ["a", "b", "c"]})
    matrix = df.cov_matrix(columns: ["x", "y"])
    assert_equal ["x", "y"], matrix.keys

    error = assert_raises(ArgumentError) do
      df.cov_matrix(columns: ["label"])
    end
    assert_equal "Column must be numeric: label", error.message
  end

  def test_grouped_cov_matrix
    df = Rover::DataFrame.new({
      "station" => ["a", "a", "b", "b"],
      "x" => [1, 2, 3, 4],
      "y" => [2, 4, 6, 8]
    })
    matrix = df.group("station").cov_matrix
    assert_equal ["x", "y"], matrix.keys
    assert_equal 2, matrix["x"]["y"].count

    merged = df.group("station").merged_cov_matrix
    assert_in_delta df.cov("x", "y"), merged["x"]["y"].covariance
  end

  def test_cov_error_missing_column
    df = Rover::DataFrame.new({"x" => [1, 2]})
    error = assert_raises(KeyError) do
      df.cov("x", "y")
    end
    assert_equal "Missing column: y", error.message
  end
end

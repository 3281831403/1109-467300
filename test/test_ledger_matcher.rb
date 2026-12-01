require_relative "helper"
require_relative "support/test_array_destination"
require_relative "support/test_enumerable_source"

class TestLedgerMatcher < Kiba::Test
  Ledger = Kiba::Ledger

  def correction(mode, target)
    Ledger::Correction.new(mode: mode, target: target)
  end

  def arrival(order, id:, vehicle: "V1")
    Ledger::Arrival.new(order, id: id, vehicle: vehicle)
  end

  def signature(order, id:, vehicle: "V1", correction: nil, allowed_orders: nil)
    Ledger::Signature.new(
      order,
      id: id,
      vehicle: vehicle,
      correction: correction,
      allowed_orders: allowed_orders
    )
  end

  def headline_arrivals
    [
      arrival(12, id: "A0"),
      arrival(14, id: "A1"),
      arrival(15, id: "A2")
    ]
  end

  def headline_signatures(with_s2: true)
    slips = [signature(12, id: "S0")]
    slips << signature(14, id: "S1", correction: correction(:extend, 15))
    slips << signature(15, id: "S2", correction: correction(:redirect, 14)) if with_s2
    slips
  end

  def pair_ids(results)
    results.map { |result| [result.arrival.id, result.signature&.id] }
  end

  def test_headline_range_must_deliver_a1_s2_and_a2_s1_after_range_collected
    report = Ledger.match(headline_arrivals, headline_signatures)

    assert_equal %w[A0 A1 A2], report.results.map { |result| result.arrival.id }
    assert_equal [["A0", "S0"], ["A1", "S2"], ["A2", "S1"]], pair_ids(report.results)
    assert report.results[1].original_pair? == false
    assert report.results[2].original_pair? == false
    assert report.pairs.size == 3
    assert report.missing.empty?
  end

  def test_exhausted_signature_book_without_s2_pairs_s1_to_a1_and_marks_a2_missing
    report = Ledger.match(headline_arrivals, headline_signatures(with_s2: false))

    assert_equal [["A0", "S0"], ["A1", "S1"], ["A2", nil]], pair_ids(report.results)
    assert report.results[1].original_pair?
    assert report.results[2].missing_signature?
    assert_equal ["A2"], report.missing.map { |result| result.arrival.id }
  end

  def test_string_work_order_numbers_behave_like_integers_and_keep_raw_value
    arrivals = [
      Ledger::Arrival.new("14", id: "A1"),
      Ledger::Arrival.new("15", id: "A2")
    ]
    signatures = [
      Ledger::Signature.new("14", id: "S1",
                            correction: Ledger::Correction.new(mode: "extend", target: "15")),
      Ledger::Signature.new("15", id: "S2",
                            correction: Ledger::Correction.new(mode: "redirect", target: "14"))
    ]

    report = Ledger.match(arrivals, signatures)
    assert_equal [["A1", "S2"], ["A2", "S1"]], pair_ids(report.results)
    assert_equal "14", report.results[0].work_order

    source = Ledger::MatchingSource.new(arrivals:, signatures:)
    emitted = []
    source.each { |result| emitted << [result.arrival.id, result.signature&.id] }
    assert_equal [["A1", "S2"], ["A2", "S1"]], emitted
  end

  def test_order_12_is_released_first_while_14_waits_for_adjacent_15
    matcher = Ledger::Matcher.new
    matcher.add_arrival(arrival(12, id: "A0"))
    matcher.add_signature(signature(12, id: "S0"))
    matcher.add_arrival(arrival(14, id: "A1"))
    matcher.add_arrival(arrival(15, id: "A2"))
    matcher.add_signature(signature(14, id: "S1", correction: correction(:extend, 15)))

    first_emission = matcher.pump
    assert_equal [["A0", "S0"]], pair_ids(first_emission)

    status = matcher.status_for(14, vehicle: "V1")
    assert status.pending?
    assert_equal [14, 15], status.group_work_orders
    assert_includes status.blocker_work_orders, 15
    assert_includes matcher.blocking_influences(14, vehicle: "V1").map(&:work_order), 15
    assert_includes matcher.explain(14, vehicle: "V1"), "15"

    # Even with S2 (registered 15, corrected back to 14) read, S1 must not be
    # handed to A1 while the influence range is not confirmed collected.
    matcher.add_signature(signature(15, id: "S2", correction: correction(:redirect, 14)))
    assert_equal [], matcher.pump.map { |result| result.arrival.id }
    assert matcher.status_for(14, vehicle: "V1").pending?

    # Later pages move both frontiers beyond the envelope and close the range.
    matcher.add_arrival(arrival(16, id: "A3"))
    matcher.add_signature(signature(17, id: "S3"))
    closing_emission = matcher.pump

    assert_includes pair_ids(closing_emission), ["A1", "S2"]
    assert_includes pair_ids(closing_emission), ["A2", "S1"]
    assert_equal %w[A0 A1 A2], matcher.results.map { |result| result.arrival.id }.first(3)

    matcher.finish
    assert_equal [["A3", nil]], matcher.results.last(1).map { |result| [result.arrival.id, result.signature&.id] }
    assert_includes matcher.unmatched_signatures.map(&:id), "S3"

    emitted_status = matcher.status_for(14, vehicle: "V1")
    assert emitted_status.emitted?
    assert_equal %w[S2 S1], emitted_status.results.map { |result| result.signature.id }
  end

  def test_push_matcher_finish_reproduces_exhausted_book_variant
    matcher = Ledger::Matcher.new
    headline_arrivals.each { |record| matcher.add_arrival(record) }
    headline_signatures(with_s2: false).each { |record| matcher.add_signature(record) }

    results = matcher.finish
    assert_equal [["A0", "S0"], ["A1", "S1"], ["A2", nil]], pair_ids(results)
  end

  def test_same_order_same_vehicle_aligns_by_original_occurrence_order
    arrivals = [arrival(14, id: "A1"), arrival(14, id: "A2"), arrival(14, id: "A3")]
    signatures = [signature(14, id: "S1"), signature(14, id: "S2")]

    report = Ledger.match(arrivals, signatures)

    assert_equal [["A1", "S1"], ["A2", "S2"], ["A3", nil]], pair_ids(report.results)
    assert report.results[0].original_pair?
    assert report.results[1].original_pair?
  end

  def test_lexicographic_tie_break_prefers_earliest_arrival_and_earliest_receipt
    # Two slips both registered at 14 and both explicitly extend to adjacent
    # 15; either permutation keeps two pairs and one original (the 14 arrival).
    # The arrival-order/earliest-receipt tie-break must align S1 with A14.
    arrivals = [arrival(14, id: "A14"), arrival(15, id: "A15")]
    signatures = [
      signature(14, id: "S1", correction: correction(:extend, 15)),
      signature(14, id: "S2", correction: correction(:extend, 15))
    ]

    report = Ledger.match(arrivals, signatures)
    assert_equal [["A14", "S1"], ["A15", "S2"]], pair_ids(report.results)

    # At the optimizer level an all-eligible scarce graph gives the earliest
    # arrival the only available receipt (validated exhaustively below too).
    scarce_arrivals = [
      Ledger::Arrival.new(14, id: "A1"),
      Ledger::Arrival.new(15, id: "A2"),
      Ledger::Arrival.new(16, id: "A3")
    ]
    scarce_signatures = [
      Ledger::Signature.new(99, id: "Sx", allowed_orders: [14, 15, 16])
    ]
    solution = Ledger::Optimizer.solve(scarce_arrivals, scarce_signatures)
    assert_equal [0, nil, nil], solution.arrival_for
  end

  def test_adjacent_claim_chain_links_multiple_consecutive_orders_and_names_far_blocker
    arrivals = [
      arrival(14, id: "A14"),
      arrival(15, id: "A15"),
      arrival(16, id: "A16")
    ]
    signatures = [
      signature(14, id: "S14", correction: correction(:extend, 15)),
      signature(15, id: "S15", correction: correction(:redirect, 16))
    ]

    matcher = Ledger::Matcher.new
    arrivals.each { |record| matcher.add_arrival(record) }
    signatures.each { |record| matcher.add_signature(record) }
    matcher.pump

    chain = matcher.chains.find { |group| group.orders == [14, 15, 16] }
    refute_nil chain

    status = matcher.status_for(14, vehicle: "V1")
    assert status.pending?
    assert_equal [14, 15, 16], status.group_work_orders
    blocker_orders = status.blockers.map(&:work_order)
    assert_includes blocker_orders, 15
    assert_includes blocker_orders, 16
    assert_match(/16/, matcher.explain(14, vehicle: "V1"))
    assert_equal 1, status.primary_blocker.distance_from_query

    results = matcher.finish
    assert_equal [["A14", "S14"], ["A15", nil], ["A16", "S15"]], pair_ids(results)
    assert results[0].original_pair?
    refute results[2].original_pair?
  end

  def test_vehicles_are_matched_independently
    arrivals = [
      arrival(14, id: "A-v1", vehicle: "G1"),
      arrival(14, id: "A-v2", vehicle: "G2")
    ]
    signatures = [
      signature(14, id: "S-v1", vehicle: "G1"),
      signature(14, id: "S-v2", vehicle: "G2")
    ]

    report = Ledger.match(arrivals, signatures)
    assert_equal [["A-v1", "S-v1"], ["A-v2", "S-v2"]], pair_ids(report.results)
  end

  def test_hash_rows_with_chinese_headers_drive_a_real_kiba_job
    arrival_rows = [
      { "到货编号" => "A0", "工单号" => 12, "车次" => "G1" },
      { "到货编号" => "A1", "工单号" => 14, "车次" => "G1" },
      { "到货编号" => "A2", "工单号" => 15, "车次" => "G1" }
    ]
    signature_rows = [
      { "签收编号" => "S0", "工单号" => 12, "车次" => "G1" },
      { "签收编号" => "S1", "工单号" => 14, "车次" => "G1",
        "更正方式" => "兼领", "更正目标" => 15 },
      { "签收编号" => "S2", "工单号" => 15, "车次" => "G1",
        "更正方式" => "只准", "更正目标" => 14 }
    ]

    output = []
    Kiba.run do
      source Ledger::MatchingSource,
             arrival_book: arrival_rows,
             signature_book: signature_rows
      destination TestArrayDestination, output
    end

    assert_equal [["A0", "S0"], ["A1", "S2"], ["A2", "S1"]], pair_ids(output)
    assert output.all? { |row| row.is_a?(Ledger::MatchResult) }
  end

  def test_matching_source_can_yield_plain_hashes_for_downstream_transforms
    rows = [
      { id: "A1", work_order: 14 },
      { id: "A2", work_order: 15 }
    ]
    slips = [
      { id: "S1", work_order: 14, correction: { mode: :extend, target: 15 } }
    ]

    hashes = []
    source = Ledger::MatchingSource.new(
      arrival_book: rows,
      signature_book: slips,
      row_mode: :hash
    )
    source.each { |row| hashes << row }

    assert_equal %w[A1 A2], hashes.map { |row| row["arrival_id"] || row[:arrival_id] }
    assert_equal :missing_signature, hashes[1][:status]
    assert_equal "S1", hashes[0][:signature_id]
  end

  def test_pairing_transform_handles_tagged_single_stream_and_close_flush
    transform = Ledger::PairingTransform.new(row_mode: :hash)
    output = []
    tagged_rows = [
      { book: :arrival, "到货编号" => "A0", "工单号" => 12 },
      { book: :signature, "签收编号" => "S0", "工单号" => 12 },
      { book: :arrival, "到货编号" => "A1", "工单号" => 14 },
      { book: :arrival, "到货编号" => "A2", "工单号" => 15 },
      { book: :signature, "签收编号" => "S1", "工单号" => 14,
        "更正方式" => "扩展", "更正目标" => 15 },
      { book: :signature, "签收编号" => "S2", "工单号" => 15,
        "更正方式" => "更正", "更正目标" => 14 },
      { book: :arrival, "到货编号" => "A3", "工单号" => 16 },
      { book: :signature, "签收编号" => "S3", "工单号" => 17 }
    ]

    tagged_rows.each do |row|
      transform.process(row) { |result| output << result }
    end
    transform.close { |result| output << result }

    assert_equal [
      ["A0", "S0"],
      ["A1", "S2"],
      ["A2", "S1"],
      ["A3", nil]
    ], output.map { |row| [row[:arrival_id], row[:signature_id]] }
  end

  def test_pairing_transform_runs_inside_real_kiba_runner
    tagged_rows = [
      { book: :arrival, "到货编号" => "A0", "工单号" => 12 },
      { book: :signature, "签收编号" => "S0", "工单号" => 12 },
      { book: :arrival, "到货编号" => "A1", "工单号" => 14 },
      { book: :arrival, "到货编号" => "A2", "工单号" => 15 },
      { book: :signature, "签收编号" => "S1", "工单号" => 14,
        "更正方式" => "兼领", "更正目标" => 15 },
      { book: :signature, "签收编号" => "S2", "工单号" => 15,
        "更正方式" => "只准", "更正目标" => 14 },
      { book: :arrival, "到货编号" => "A3", "工单号" => 16 },
      { book: :signature, "签收编号" => "S3", "工单号" => 17 }
    ]
    sink = []

    Kiba.run do
      source TestEnumerableSource, tagged_rows
      transform Ledger::PairingTransform, row_mode: :hash
      destination TestArrayDestination, sink
    end

    assert_equal [
      ["A0", "S0"],
      ["A1", "S2"],
      ["A2", "S1"],
      ["A3", nil]
    ], sink.map { |row| [row[:arrival_id], row[:signature_id]] }
  end

  def test_optimizer_matches_brute_force_oracle_on_random_small_graphs
    rng = Random.new(2_026_120_2)
    orders = [12, 14, 15, 16]

    200.times do |case_index|
      m = rng.rand(0..4)
      n = rng.rand(0..4)
      arrivals = m.times.map do |index|
        Ledger::Arrival.new(orders[rng.rand(orders.size)], id: "a#{case_index}-#{index}")
      end
      signatures = n.times.map do |index|
        registered = orders[rng.rand(orders.size)]
        allowed = orders.select { |_| rng.rand(2).zero? }
        allowed = [registered] if allowed.empty? && rng.rand(2).zero?
        Ledger::Signature.new(
          registered,
          id: "s#{case_index}-#{index}",
          allowed_orders: allowed
        )
      end

      solution = Ledger::Optimizer.solve(arrivals, signatures)
      oracle = brute_force_best(arrivals, signatures)
      assert_equal oracle, solution.arrival_for,
                   "mismatch on case #{case_index}: " \
                   "arrivals=#{arrivals.map(&:order_key).inspect} " \
                   "signatures=#{signatures.map { |s| [s.order_key, s.allowed_work_orders] }.inspect}"
    end
  end

  def test_empty_books_produce_empty_report
    report = Ledger.match([], [])
    assert_equal [], report.results
    assert_equal [], report.pairs
  end

  private

  # Exhaustive oracle encoding the same priority rules as the optimizer:
  # maximize pair count, then original pairs, then lexicographic earliest
  # receipt alignment in arrival order.
  def brute_force_best(arrivals, signatures)
    m = arrivals.size
    n = signatures.size
    limit = 1
    eligible = Array.new(m) do |i|
      Array.new(n) { |j| Ledger::Optimizer.eligible?(arrivals[i], signatures[j], limit) }
    end
    base = n + 2

    objective = lambda do |assignment|
      lex = 0
      m.times do |i|
        digit = assignment[i].nil? ? n + 1 : assignment[i] + 1
        lex += digit * base**(m - 1 - i)
      end
      pair_count = assignment.compact.size
      original_count = assignment.each_with_index.count do |signature_index, arrival_index|
        signature_index && signatures[signature_index].original_pair_for?(arrivals[arrival_index])
      end
      [-pair_count, -original_count, lex]
    end

    best_key = nil
    best_assignment = nil
    search = nil
    search = lambda do |arrival_index, assignment, used|
      if arrival_index == m
        key = objective.call(assignment)
        if best_key.nil? || (key <=> best_key) < 0
          best_key = key
          best_assignment = assignment.dup
        end
        return
      end

      assignment[arrival_index] = nil
      search.call(arrival_index + 1, assignment, used)

      n.times do |signature_index|
        next unless eligible[arrival_index][signature_index] && !used[signature_index]

        used[signature_index] = true
        assignment[arrival_index] = signature_index
        search.call(arrival_index + 1, assignment, used)
        used[signature_index] = false
        assignment[arrival_index] = nil
      end
    end

    search.call(0, Array.new(m), Array.new(n, false))
    best_assignment
  end
end

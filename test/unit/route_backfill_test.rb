# encoding: utf-8
require 'test_helper'
require 'geocoder/backfill_cli'
require 'tmpdir'

class RouteBackfillTest < GeocoderTestCase
  SMALL_STOPS = [
    {:stop_id => "1", :workstation_id => "WS-DEPOT", :name => "Depot",
     :candidates => [[0.0, 0.0]]},
    {:stop_id => "2", :workstation_id => "WS-R", :name => "R",
     :candidates => [[0.0, 0.0], [0.0, 10.0]]},
    {:stop_id => "3", :workstation_id => "WS-TRANSFER", :name => "Transfer",
     :candidates => [[0.0, 5.0]]},
    {:stop_id => "4", :workstation_id => "WS-R", :name => "R",
     :candidates => [[0.0, 0.0], [0.0, 10.0]]},
    {:stop_id => "5", :workstation_id => "WS-END", :name => "Endpoint",
     :candidates => [[0.0, 10.0]]}
  ]

  SMALL_SEGMENTS = [
    {:from => "1", :to => "2", :max_km => 300},
    {:from => "2", :to => "3", :max_km => 700},
    {:from => "3", :to => "4", :max_km => 700},
    {:from => "4", :to => "5", :max_km => 300}
  ]

  def stops_with_endpoint(longitude)
    stops = Marshal.load(Marshal.dump(SMALL_STOPS))
    stops.last[:candidates] = [[0.0, longitude]]
    stops
  end

  # --- prompt examples ---

  def test_small_example_has_no_daily_plan_with_one_r_coordinate
    result = Geocoder::RouteBackfill.solve(
      :stops => SMALL_STOPS, :segments => SMALL_SEGMENTS)

    assert !result.feasible?
    assert_equal [], result.backfill
    assert_equal [], result.itineraries
    assert_equal "no_feasible_itinerary", result.conflict["reason"]
    assert_equal [["1", "2"], ["4", "5"]],
      result.conflict["segments"].map { |s| [s["from"], s["to"]] }
    assert_equal ["WS-R"], result.conflict["repeated_workstations"]
  end

  def test_small_example_with_endpoint_at_zero_confirms_r_at_zero
    result = Geocoder::RouteBackfill.solve(
      :stops => stops_with_endpoint(0.0), :segments => SMALL_SEGMENTS)

    assert result.feasible?
    r_stops = result.backfill.select { |row| row["workstation_id"] == "WS-R" }
    assert_equal ["2", "4"], r_stops.map { |row| row["stop_id"] }
    assert_equal [[0.0, 0.0]],
      r_stops.map { |row| [row["latitude"], row["longitude"]] }.uniq
    assert_equal [], result.unresolved
  end

  def test_same_name_but_other_workstation_is_not_bound
    stops = stops_with_endpoint(0.0)
    stops << {:stop_id => "6", :workstation_id => "WS-R-OTHER",
              :name => "R", :candidates => [[0.0, 3.0]]}
    segments = SMALL_SEGMENTS + [
      {:from => "5", :to => "6", :max_km => 900}
    ]

    result = Geocoder::RouteBackfill.solve(
      :stops => stops, :segments => segments)

    assert result.feasible?
    other = result.itineraries.first["stops"].find { |s| s["stop_id"] == "6" }
    assert_equal "WS-R-OTHER", other["workstation_id"]
    assert_equal 3.0, other["longitude"]
    r_stops = result.backfill.select { |row| row["workstation_id"] == "WS-R" }
    assert_equal ["2", "4"], r_stops.map { |row| row["stop_id"] }
  end

  # --- ambiguous review itineraries ---

  def ambiguous_result
    stops = stops_with_endpoint(0.0)
    stops[4][:candidates] = [[0.0, 0.0]]
    segments = [
      {:from => "1", :to => "2", :max_km => 1200},
      {:from => "2", :to => "3", :max_km => 700},
      {:from => "3", :to => "4", :max_km => 700},
      {:from => "4", :to => "5", :max_km => 1200}
    ]
    Geocoder::RouteBackfill.solve(:stops => stops, :segments => segments)
  end

  def test_ambiguous_workstation_is_not_backfilled
    result = ambiguous_result

    assert result.feasible?
    refute(result.backfill.any? { |row| row["workstation_id"] == "WS-R" })
    unresolved = result.unresolved.select { |row| row["workstation_id"] == "WS-R" }
    assert_equal ["2", "4"], unresolved.map { |row| row["stop_id"] }
  end

  def test_ambiguous_workstation_yields_two_review_itineraries
    result = ambiguous_result

    assert_equal 2, result.itineraries.size
    assert_equal [0.0, 10.0],
      result.itineraries.map { |it|
        it["stops"].find { |s| s["stop_id"] == "2" }["longitude"]
      }.sort
    result.itineraries.each do |itinerary|
      used = itinerary["stops"].select { |s| s["workstation_id"] == "WS-R" }
      assert_equal 1, used.map { |s| [s["latitude"], s["longitude"]] }.uniq.size
    end
  end

  def test_review_itineraries_differ_on_an_ambiguous_workstation
    result = ambiguous_result

    assert_equal 2, result.itineraries.size
    signatures = result.itineraries.map do |itinerary|
      itinerary["stops"].map { |s| [s["workstation_id"], s["latitude"], s["longitude"]] }
    end
    refute_equal signatures[0], signatures[1]
  end

  def test_review_itineraries_satisfy_every_segment_limit
    result = ambiguous_result

    result.itineraries.each do |itinerary|
      itinerary["segments"].each do |segment|
        assert segment["distance_km"] <= segment["max_km"] + 1e-9,
          "distance #{segment["distance_km"]} exceeds #{segment["max_km"]}"
      end
    end
  end

  def test_unique_coordinates_are_backfilled_even_when_other_stops_ambiguous
    result = ambiguous_result
    ids = result.backfill.map { |row| row["stop_id"] }

    assert_equal ["1", "3", "5"], ids
  end

  # --- same workstation, per-stop candidate lists ---

  def test_candidates_for_same_workstation_are_intersected
    stops = [
      {:stop_id => "1", :workstation_id => "WS-A", :name => "A",
       :candidates => [[0.0, 0.0], [0.0, 10.0]]},
      {:stop_id => "2", :workstation_id => "WS-A", :name => "A",
       :candidates => [[0.0, 10.0], [0.0, 20.0]]}
    ]
    segments = [{:from => "1", :to => "2", :max_km => 5000}]

    result = Geocoder::RouteBackfill.solve(
      :stops => stops, :segments => segments)

    assert result.feasible?
    assert_equal [[0.0, 10.0]],
      result.backfill.map { |row| [row["latitude"], row["longitude"]] }.uniq
  end

  def test_no_common_candidate_for_same_workstation_is_reported
    stops = [
      {:stop_id => "1", :workstation_id => "WS-A", :name => "A",
       :candidates => [[0.0, 0.0]]},
      {:stop_id => "2", :workstation_id => "WS-A", :name => "A",
       :candidates => [[0.0, 10.0]]}
    ]
    segments = [{:from => "1", :to => "2", :max_km => 5000}]

    result = Geocoder::RouteBackfill.solve(
      :stops => stops, :segments => segments)

    refute result.feasible?
    assert_equal "no_common_candidate_for_workstation",
      result.conflict["reason"]
    assert_equal ["WS-A"], result.conflict["workstations"]
  end

  # --- boundary and distance semantics ---

  def test_segment_limit_uses_kilometres
    equator_ten_degrees = Geocoder::Calculations.distance_between(
      [0.0, 0.0], [0.0, 10.0], :units => :km)

    stops = [
      {:stop_id => "1", :workstation_id => "A", :name => "A",
       :candidates => [[0.0, 0.0]]},
      {:stop_id => "2", :workstation_id => "B", :name => "B",
       :candidates => [[0.0, 10.0]]}
    ]

    within = Geocoder::RouteBackfill.solve(
      :stops => stops,
      :segments => [{:from => "1", :to => "2", :max_km => equator_ten_degrees}])
    assert within.feasible?

    beyond = Geocoder::RouteBackfill.solve(
      :stops => stops,
      :segments => [{:from => "1", :to => "2",
                     :max_km => equator_ten_degrees - 1}])
    refute beyond.feasible?
  end

  def test_single_candidate_stop_is_confirmed
    stops = [
      {:stop_id => "1", :workstation_id => "A", :name => "A",
       :candidates => [[1.0, 2.0]]}
    ]
    segments = [{:from => "1", :to => "1", :max_km => 0}]

    result = Geocoder::RouteBackfill.solve(
      :stops => stops, :segments => segments)

    assert result.feasible?
    assert_equal 1, result.backfill.size
    assert_equal 1.0, result.backfill.first["latitude"]
  end

  # --- input validation ---

  def test_rejects_duplicate_stop_ids
    stops = [
      {:stop_id => "1", :workstation_id => "A", :candidates => [[0, 0]]},
      {:stop_id => "1", :workstation_id => "B", :candidates => [[0, 1]]}
    ]
    assert_raises(Geocoder::RouteBackfill::InvalidInput) do
      Geocoder::RouteBackfill.solve(
        :stops => stops,
        :segments => [{:from => "1", :to => "1", :max_km => 1}])
    end
  end

  def test_rejects_missing_workstation_id
    stops = [{:stop_id => "1", :name => "A", :candidates => [[0, 0]]}]
    assert_raises(Geocoder::RouteBackfill::InvalidInput) do
      Geocoder::RouteBackfill.solve(
        :stops => stops,
        :segments => [{:from => "1", :to => "1", :max_km => 1}])
    end
  end

  def test_rejects_unknown_segment_stop
    stops = [{:stop_id => "1", :workstation_id => "A", :candidates => [[0, 0]]}]
    assert_raises(Geocoder::RouteBackfill::InvalidInput) do
      Geocoder::RouteBackfill.solve(
        :stops => stops,
        :segments => [{:from => "1", :to => "9", :max_km => 1}])
    end
  end

  # --- offline and CLI ---

  def test_solver_does_not_call_geocoder_search
    original = Geocoder.method(:search)
    Geocoder.define_singleton_method(:search) do |*_args|
      raise "network lookup attempted"
    end
    begin
      result = Geocoder::RouteBackfill.solve(
        :stops => stops_with_endpoint(0.0), :segments => SMALL_SEGMENTS)
      assert result.feasible?
    ensure
      Geocoder.define_singleton_method(:search, original)
    end
  end

  def test_cli_exit_codes_and_csv_output
    path = File.expand_path("../../examples/route_backfill/small_confirmed.json",
                            __dir__)
    out = StringIO.new
    err = StringIO.new
    code = Geocoder::BackfillCli.run([path], out, err)

    assert_equal 0, code
    assert_equal "", err.string
    assert_match(/^stop_id,workstation_id,name,latitude,longitude$/, out.string)
    assert_match(/^2,WS-R,R,0.0,0.0$/, out.string)
  end

  def test_cli_infeasible_exits_three_and_lists_conflict
    path = File.expand_path("../../examples/route_backfill/small_conflict.json",
                            __dir__)
    out = StringIO.new
    err = StringIO.new
    code = Geocoder::BackfillCli.run(["--json", path], out, err)

    assert_equal 3, code
    payload = JSON.parse(out.string)
    assert_equal false, payload["feasible"]
    assert_equal "no_feasible_itinerary", payload["conflict"]["reason"]
  end

  def test_cli_writes_conflict_report
    path = File.expand_path("../../examples/route_backfill/small_conflict.json",
                            __dir__)
    Dir.mktmpdir do |dir|
      out = StringIO.new
      err = StringIO.new
      code = Geocoder::BackfillCli.run(["-o", dir, path], out, err)

      assert_equal 3, code
      conflict = File.read(File.join(dir, "conflict.txt"))
      assert_match(/segment 1 -> 2/, conflict)
      assert_match(/segment 4 -> 5/, conflict)
      assert_match(/WS-R/, conflict)
    end
  end

  def test_cli_writes_backfill_review_and_source_json
    path = File.expand_path("../../examples/route_backfill/ambiguous.json",
                            __dir__)
    Dir.mktmpdir do |dir|
      out = StringIO.new
      err = StringIO.new
      code = Geocoder::BackfillCli.run(["-o", dir, path], out, err)

      assert_equal 0, code
      backfill = File.read(File.join(dir, "backfill.csv"))
      review = File.read(File.join(dir, "review.csv"))
      payload = JSON.parse(File.read(File.join(dir, "result.json")))

      refute_match(/WS-R,/, backfill)
      assert_match(/^1,1,WS-DEPOT,Depot,0.0,0.0$/, review)
      assert_equal 5, payload["source"]["stops"].size
      assert_equal 4, payload["source"]["segments"].size
      assert_equal 2, payload["itineraries"].size
    end
  end
end

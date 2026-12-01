# encoding: utf-8
require 'test_helper'

##
# Compares the solver against exhaustive enumeration on small random tables.
# These cases are small enough that enumerating every candidate combination
# is a reliable oracle for feasibility, surviving candidates and conflict
# minimality.
#
class RouteBackfillOracleTest < GeocoderTestCase
  COORDINATES = [
    [0.0, 0.0], [0.0, 10.0], [0.0, 5.0],
    [0.0, 2.0], [0.0, 7.0], [1.0, 0.0], [1.0, 10.0]
  ]

  def enumerate(stops, segments)
    stations = stops.map { |stop| stop[:workstation_id] }.uniq
    domains = {}
    stations.each do |ws|
      lists = stops.select { |stop| stop[:workstation_id] == ws }
                   .map { |stop| stop[:candidates] }
      domains[ws] = lists.reduce { |a, b| a & b } || []
    end
    return [] if domains.values.any?(&:empty?)

    stop_to_ws = {}
    stops.each { |stop| stop_to_ws[stop[:stop_id]] = stop[:workstation_id] }

    results = []
    recurse = lambda do |index, assignment|
      if index == stations.size
        ok = segments.all? do |segment|
          distance = Geocoder::Calculations.distance_between(
            assignment[stop_to_ws[segment[:from]]],
            assignment[stop_to_ws[segment[:to]]],
            :units => :km)
          distance <= segment[:max_km] + 1e-9
        end
        results << assignment.dup if ok
        next
      end

      ws = stations[index]
      domains[ws].each do |coordinates|
        assignment[ws] = coordinates
        recurse.call(index + 1, assignment)
      end
      assignment.delete(ws)
    end
    recurse.call(0, {})
    results
  end

  def random_case(rng)
    size = 2 + rng.rand(5)
    stations = Array.new(size) { |i| "W#{rng.rand(3)}" }
    stations[0] = "W0"
    stations[-1] = "W1"

    stops = size.times.map do |i|
      {
        :stop_id => (i + 1).to_s,
        :workstation_id => stations[i],
        :name => stations[i],
        :candidates => COORDINATES.sample(1 + rng.rand(3), :random => rng)
      }
    end
    segments = (0...size - 1).map do |i|
      {
        :from => (i + 1).to_s,
        :to => (i + 2).to_s,
        :max_km => [300, 700, 1200].sample(:random => rng)
      }
    end
    [stops, segments]
  end

  def test_feasibility_and_surviving_candidates_match_enumeration
    rng = Random.new(42)
    150.times do
      stops, segments = random_case(rng)
      exhaustive = enumerate(stops, segments)
      result = Geocoder::RouteBackfill.solve(
        :stops => stops, :segments => segments)

      assert_equal !exhaustive.empty?, result.feasible?,
        "feasibility mismatch for #{stops.inspect} #{segments.inspect}"

      next if exhaustive.empty?

      expected = {}
      stops.map { |stop| stop[:workstation_id] }.uniq.each do |ws|
        expected[ws] = exhaustive.map { |assignment| assignment[ws] }.uniq
      end
      actual = result.possible_values

      assert_equal expected.keys.sort, actual.keys.sort
      expected.each do |ws, values|
        assert_equal values.sort, actual[ws].sort,
          "candidate mismatch for #{ws.inspect}"
      end

      result.backfill.each do |row|
        assert_equal 1, expected[row["workstation_id"]].size,
          "backfilled an ambiguous workstation #{row["workstation_id"].inspect}"
      end
      assert_equal [2, exhaustive.size].min, result.itineraries.size
    end
  end

  def test_conflict_core_is_irreducible_and_matches_enumeration
    rng = Random.new(7)
    40.times do
      stops, segments = random_case(rng)
      next if !enumerate(stops, segments).empty?

      result = Geocoder::RouteBackfill.solve(
        :stops => stops, :segments => segments)
      core_pairs = result.conflict["segments"].map { |s| [s["from"], s["to"]] }
      core = segments.select { |s| core_pairs.include?([s[:from], s[:to]]) }

      assert enumerate(stops, core).empty?,
        "reported core is solvable for #{stops.inspect}"

      core.each_with_index do |_segment, i|
        trial = core[0...i] + core[(i + 1)..-1]
        refute enumerate(stops, trial).empty?,
          "reported core is reducible for #{stops.inspect}"
      end

      result.conflict["common_segments"].each do |segment|
        trial = segments.reject do |s|
          [s[:from], s[:to]] == [segment["from"], segment["to"]]
        end
        refute enumerate(stops, trial).empty?,
          "segment #{segment.inspect} is not a common conflict"
      end

      result.conflict["repeated_workstations"].each do |ws|
        assert_operator stops.count { |s| s[:workstation_id] == ws }, :>, 1
      end
    end
  end
end

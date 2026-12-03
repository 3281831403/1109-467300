# frozen_string_literal: true

require "minitest/autorun"
require "rgeo/shapefile"

class CalibrationVerifierTest < Minitest::Test
  # Calibration one: translate along X by 10.
  SHIFT_X = RGeo::Shapefile::Calibration.new("shift_x_plus_10") { |x, y| [x + 10, y] }

  # Calibration two: swap X and Y, then translate along X by 10.
  SWAP = RGeo::Shapefile::Calibration.new("swap_then_shift_x") { |x, y| [y + 10, x] }

  def setup
    @factory = RGeo::Cartesian.preferred_factory
  end

  # Integer-grid samples, two clusters (groups) in one calibration batch.
  def test_batch_resolves_to_shared_swap_calibration
    groups = {
      jia: {
        sources: _occurrences([[0, 0], [0, 0], [1, 1]], [1, 2, 3]),
        controls: _occurrences([[10, 0], [10, 0], [11, 1]], [11, 12, 13]),
        tolerance: 0
      },
      yi: {
        sources: _occurrences([[2, 0], [0, 2]], [4, 5]),
        controls: _occurrences([[12, 0], [10, 2]], [14, 15]),
        tolerance: 0
      }
    }

    # Already verified: yi's first source origin corresponds to control (10,2).
    known = [
      RGeo::Shapefile::Pairing.new(
        group: :yi,
        source: RGeo::Shapefile::Occurrence.new(record: 4, position: 0, x: 2, y: 0),
        control: RGeo::Shapefile::Occurrence.new(record: 15, position: 1, x: 10, y: 2)
      )
    ]

    report = RGeo::Shapefile::CalibrationVerifier.new(
      groups, [SHIFT_X, SWAP], known_relations: known
    ).verify

    assert(report.solvable?)
    assert_equal(["swap_then_shift_x"], report.common_calibration_names)
    assert_empty(report.blockers)

    # Two complete correspondences survive: jia's two coincident origins stay
    # two separate pairings and are never collapsed into one sampling.
    assert_equal(2, report.solutions.length)
    report.solutions.each do |solution|
      assert_equal("swap_then_shift_x", solution.calibration_name)
      jia_pairings = solution.pairings[:jia]
      assert_equal(3, jia_pairings.length)
      source_records = jia_pairings.map { |pairing| pairing.source.record }.sort
      assert_equal([1, 2, 3], source_records)
      control_records = jia_pairings.map { |pairing| pairing.control.record }.sort
      assert_equal([11, 12, 13], control_records)
    end

    jia_control_sets = report.solutions.map do |solution|
      solution.pairings[:jia].map { |pairing| [pairing.source.record, pairing.control.record] }.sort
    end
    refute_equal(jia_control_sets.first, jia_control_sets.last)

    # Certain origin relations: yi is fully determined, as is jia's (1,1).
    confirmed = report.confirmed_pairings.map do |pairing|
      [pairing.group, pairing.source.record, pairing.control.record]
    end
    assert_includes(confirmed, [:yi, 4, 15])
    assert_includes(confirmed, [:yi, 5, 14])
    assert_includes(confirmed, [:jia, 3, 13])

    # jia's coincident (0,0) origins are not certain and stay ambiguous.
    jia_origin_records = report.confirmed_pairings.select { |p| p.group == :jia }.map { |p| p.source.record }
    refute_includes(jia_origin_records, 1)
    refute_includes(jia_origin_records, 2)
  end

  def test_jia_alone_admits_both_calibrations
    groups = {
      jia: {
        sources: _occurrences([[0, 0], [0, 0], [1, 1]], [1, 2, 3]),
        controls: _occurrences([[10, 0], [10, 0], [11, 1]], [11, 12, 13]),
        tolerance: 0
      }
    }

    report = RGeo::Shapefile::CalibrationVerifier.new(groups, [SHIFT_X, SWAP]).verify

    assert(report.solvable?)
    assert_equal(%w(shift_x_plus_10 swap_then_shift_x), report.common_calibration_names)
  end

  def test_shared_control_record_number_with_known_relation_is_unsolvable
    # yi's two control points are forced onto the same control record number.
    groups = {
      yi: {
        sources: _occurrences([[2, 0], [0, 2]], [4, 5]),
        controls: _occurrences([[12, 0], [10, 2]], [10, 10]),
        tolerance: 0
      }
    }

    known = [
      RGeo::Shapefile::Pairing.new(
        group: :yi,
        source: RGeo::Shapefile::Occurrence.new(record: 4, position: 0, x: 2, y: 0),
        control: RGeo::Shapefile::Occurrence.new(record: 10, position: 1, x: 10, y: 2)
      )
    ]

    report = RGeo::Shapefile::CalibrationVerifier.new(
      groups, [SHIFT_X, SWAP], known_relations: known
    ).verify

    refute(report.solvable?)
    assert_empty(report.common_calibration_names)
    assert_equal(2, report.blockers.length)

    swap_blocker = report.blockers.find { |blocker| blocker.calibration_name == "swap_then_shift_x" }
    refute_nil(swap_blocker)
    assert_equal(:yi, swap_blocker.group)
    assert_equal(5, swap_blocker.source.record)
    assert_equal(10, swap_blocker.known_pairing.control.record)
    assert_includes(swap_blocker.detail, "10")
    assert_includes(swap_blocker.detail, "5")
  end

  def test_reads_multipoint_in_original_order_with_record_numbers
    multipoint = @factory.multi_point(
      [
        @factory.point(0, 0),
        @factory.point(0, 0),
        @factory.point(1, 1)
      ]
    )

    occurrences = RGeo::Shapefile::CalibrationVerifier.occurrences_from_multipoint(
      multipoint, record_numbers: [1, 2, 3]
    )

    assert_equal([[1, 0, 0, 0], [2, 1, 0, 0], [3, 2, 1, 1]],
                 occurrences.map { |occ| [occ.record, occ.position, occ.x, occ.y] })
  end

  def test_reads_real_shapefile_multipoint_beside_the_reader
    path = File.expand_path("shapelib_testcases/test4", __dir__)
    RGeo::Shapefile::Reader.open(path) do |file|
      record = file.next
      geometry = record.geometry
      assert_equal(RGeo::Feature::MultiPoint, geometry.geometry_type)

      occurrences = RGeo::Shapefile::CalibrationVerifier.occurrences_from_multipoint(
        geometry, record_numbers: record.index
      )

      assert_equal(geometry.num_geometries, occurrences.length)
      occurrences.each_with_index do |occurrence, index|
        assert_equal(record.index, occurrence.record)
        assert_equal(index, occurrence.position)
        assert_equal(geometry[index].x, occurrence.x)
        assert_equal(geometry[index].y, occurrence.y)
      end
    end
  end

  def test_normal_geometry_reading_is_unchanged
    # Ordinary point geometry still builds through the standard factory path.
    point = @factory.point(7, 8)
    assert_equal(7, point.x)
    assert_equal(8, point.y)
    assert_equal(RGeo::Feature::Point, point.geometry_type)
  end

  private

  def _occurrences(coordinates, record_numbers)
    coordinates.each_with_index.map do |(x, y), index|
      RGeo::Shapefile::Occurrence.new(
        record: record_numbers[index],
        position: index,
        x: x,
        y: y
      )
    end
  end
end

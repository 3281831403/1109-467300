require File.join(File.dirname(__FILE__), 'helper')

class LongitudeIntervalTest < Test::Unit::TestCase #:nodoc: all
  def setup
    @dateline = Geokit::LongitudeInterval.arc(170, -170)
    @wide = Geokit::LongitudeInterval.arc(150, 30)
    @point = Geokit::LongitudeInterval.point(90)
    @full = Geokit::LongitudeInterval.full
  end

  def test_eastward_width_crosses_dateline
    assert_in_delta 20, @dateline.width, 1e-9
  end

  def test_wide_arc_walks_eastward
    assert_in_delta 240, @wide.width, 1e-9
    assert @wide.contains_longitude?(30)
    assert @wide.contains_longitude?(-60)
    assert @wide.contains_longitude?(-90)
    assert !@wide.contains_longitude?(120)
  end

  def test_dateline_arc_contains_both_sides
    assert @dateline.contains_longitude?(175)
    assert @dateline.contains_longitude?(-175)
    assert !@dateline.contains_longitude?(0)
  end

  def test_arc_covers_contained_arc_and_point
    assert @wide.cover?(Geokit::LongitudeInterval.arc(160, -20))
    assert !@wide.cover?(Geokit::LongitudeInterval.arc(120, -60))
    assert @wide.cover?(@dateline)
    assert Geokit::LongitudeInterval.arc(150, -150).cover?(@dateline)
    assert @wide.cover?(Geokit::LongitudeInterval.point(-60))
    assert !@wide.cover?(Geokit::LongitudeInterval.point(120))
  end

  def test_point_is_not_full_and_does_not_cover_arc
    assert !@point.full?
    assert @point.meridian?
    assert !@point.cover?(@dateline)
    assert !@point.cover?(@wide)
  end

  def test_full_covers_everything_but_is_not_a_meridian
    assert @full.cover?(@dateline)
    assert @full.cover?(@point)
    assert @full.contains_longitude?(0)
    assert !@full.meridian?
    assert @full.width == 360
  end

  def test_intersection_is_closed_and_touching_counts
    band = Geokit::LongitudeInterval.arc(60, 80)
    assert !@wide.intersect?(band)
    assert !@dateline.intersect?(band)
    assert Geokit::LongitudeInterval.arc(60, 90).intersect?(band)
    assert Geokit::LongitudeInterval.arc(30, 60).intersect?(band)
    assert Geokit::LongitudeInterval.point(60).intersect?(band)
    assert @full.intersect?(band)
  end

  def test_from_reads_explicit_markers
    assert_equal @point, Geokit::LongitudeInterval.from(point: 90)
    assert_equal @full, Geokit::LongitudeInterval.from(full: true)
    assert_equal @dateline, Geokit::LongitudeInterval.from(west: 170, east: -170)
    assert_equal @point, Geokit::LongitudeInterval.from(90)
  end

  def test_longitudes_are_normalized
    interval = Geokit::LongitudeInterval.arc(180, -150)
    assert_equal(-180.0, interval.west)
    assert_in_delta 30, interval.width, 1e-9
  end
end

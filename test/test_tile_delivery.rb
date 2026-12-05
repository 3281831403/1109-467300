require File.join(File.dirname(__FILE__), 'helper')

class TileDeliveryTest < Test::Unit::TestCase #:nodoc: all
  GRID = (-180..150).step(30).to_a

  def test_single_box_when_only_one_forbidden_band
    receipt = Geokit::TileDelivery.plan(
      items: [
        {id: 'U', west: 170, east: -170},
        {id: 'V', west: -20, east: 20}
      ],
      grid: GRID,
      forbidden: [[60, 80]],
      quota: 240,
      max_boxes: 1
    )

    assert receipt.feasible?
    assert_equal 1, receipt.box_count
    assert_equal [[150.0, 30.0]], receipt.boxes.map(&:to_a)
    assert_in_delta 240, receipt.total_width, 1e-9
    assert_equal %w[U V], receipt.transport.first.item_ids
  end

  def test_two_forbidden_bands_rule_out_a_single_box
    receipt = Geokit::TileDelivery.plan(
      items: [
        {id: 'U', west: 170, east: -170},
        {id: 'V', west: -20, east: 20}
      ],
      grid: GRID,
      forbidden: [[60, 80], [-80, -60]],
      quota: 240,
      max_boxes: 1
    )

    assert !receipt.feasible?
    assert_match(/no legal set of boxes/, receipt.failures.first)
  end

  def test_two_boxes_fit_quota_120
    receipt = Geokit::TileDelivery.plan(
      items: [
        {id: 'U', west: 170, east: -170},
        {id: 'V', west: -20, east: 20}
      ],
      grid: GRID,
      forbidden: [[60, 80], [-80, -60]],
      quota: 120,
      max_boxes: 2
    )

    assert receipt.feasible?
    assert_equal 2, receipt.box_count
    assert_equal [[150.0, -150.0], [-30.0, 30.0]], receipt.boxes.map(&:to_a)
    assert_in_delta 120, receipt.total_width, 1e-9
    assert_equal({receiver: 120.0}, receipt.quota_used)
  end

  def test_two_boxes_still_exceed_quota_100
    receipt = Geokit::TileDelivery.plan(
      items: [
        {id: 'U', west: 170, east: -170},
        {id: 'V', west: -20, east: 20}
      ],
      grid: GRID,
      forbidden: [[60, 80], [-80, -60]],
      quota: 100,
      max_boxes: 2
    )

    assert !receipt.feasible?
    assert_match(/needs width 120/, receipt.failures.first)
  end

  def test_forbidden_band_is_checked_even_without_an_item_there
    receipt = Geokit::TileDelivery.plan(
      items: [{id: 'V', west: -20, east: 20}],
      grid: GRID,
      forbidden: [[30, 45]],
      quota: 60,
      max_boxes: 1
    )

    # -30 to 30 would fit V but touches the forbidden band at 30, and every
    # larger box that fits V also touches the band.
    assert !receipt.feasible?
  end

  def test_least_boxes_beats_least_width
    receipt = Geokit::TileDelivery.plan(
      items: [
        {id: 'U', west: 170, east: -170},
        {id: 'V', west: -20, east: 20}
      ],
      grid: GRID,
      forbidden: [[60, 80]],
      quota: 240,
      max_boxes: 2
    )

    assert_equal 1, receipt.box_count
    assert_equal [[150.0, 30.0]], receipt.boxes.map(&:to_a)
  end

  def test_least_width_at_same_box_count
    receipt = Geokit::TileDelivery.plan(
      items: [
        {id: 'U', west: 170, east: -170},
        {id: 'V', west: -20, east: 20}
      ],
      grid: GRID,
      forbidden: [[60, 80], [-80, -60]],
      quota: 240,
      max_boxes: 2
    )

    assert_equal 2, receipt.box_count
    assert_in_delta 120, receipt.total_width, 1e-9
  end

  def test_approved_grid_order_breaks_ties
    receipt = Geokit::TileDelivery.plan(
      items: [{id: 'U', west: 170, east: -170}],
      grid: GRID,
      forbidden: [],
      quota: 60,
      max_boxes: 1,
      box_order: [-150, 150, 90, 30, -30]
    )

    assert receipt.feasible?
    # Both 150 east to -150 and -150 east to 150 are legal 60-degree boxes;
    # the approved order puts 150 first.
    assert_equal [[150.0, -150.0]], receipt.boxes.map(&:to_a)
  end

  def test_full_and_point_markers_are_distinct
    full = Geokit::TileDelivery.plan(
      items: [{id: 'G', full: true}],
      grid: [-150, -30, 30, 90, 150],
      forbidden: []
    )
    assert full.feasible?
    assert full.boxes.first.full?
    assert_in_delta 360, full.total_width, 1e-9

    point = Geokit::TileDelivery.plan(
      items: [{id: 'P', point: 90}],
      grid: [-150, -30, 30, 90, 150],
      forbidden: []
    )
    assert point.feasible?
    assert point.boxes.first.point?
    assert_in_delta 0, point.total_width, 1e-9
    assert_equal [90.0], point.boxes.first.to_a
  end

  def test_a_meridian_does_not_cover_a_wide_arc
    receipt = Geokit::TileDelivery.plan(
      items: [{id: 'U', west: 170, east: -170}],
      grid: [-150, -30, 30, 90, 150],
      forbidden: [],
      quota: 0,
      max_boxes: 1
    )
    assert !receipt.feasible?
  end

  def test_bounds_input_keeps_date_line_direction
    bounds = Geokit::Bounds.new(
      Geokit::LatLng.new(30, 170),
      Geokit::LatLng.new(40, -170)
    )
    receipt = Geokit::TileDelivery.plan(
      items: [bounds],
      grid: GRID,
      forbidden: [],
      quota: 60
    )
    assert receipt.feasible?
    assert_equal [[150.0, -150.0]], receipt.boxes.map(&:to_a)
  end

  def test_duplicate_items_from_different_sources_are_independent
    shared = {id: 'U', west: 170, east: -170, shared: true}
    other = {id: 'X', west: 170, east: -170, shared: true, source: 'other'}
    one = {id: :a, grid: [-150, -30, 30, 90, 150], forbidden: [[-80, -60]],
           quota: 120, max_boxes: 2}
    two = {id: :b, grid: [-150, -30, 30, 90, 120, 150], forbidden: [[45, 55]],
           quota: 120, max_boxes: 2}

    receipt = Geokit::TileDelivery.plan(receivers: [one, two], items: [shared, other])
    assert receipt.feasible?
    assert_equal 1, receipt.box_count
    assert_equal %w[U X], receipt.transport.first.item_ids
    assert_equal 60, receipt.total_width
  end

  def test_shared_item_uses_one_physical_box_for_both
    one = {id: :a, grid: [-150, -30, 30, 90, 150], forbidden: [[-80, -60]],
           quota: 120, max_boxes: 2}
    two = {id: :b, grid: [-150, -30, 30, 90, 120, 150], forbidden: [[45, 55]],
           quota: 120, max_boxes: 2}

    receipt = Geokit::TileDelivery.plan(
      receivers: [one, two],
      items: [
        {id: 'U', west: 170, east: -170, shared: true},
        {id: 'V', west: -20, east: 20, receiver: :a},
        {id: 'W', west: 95, east: 105, receiver: :b}
      ],
      total_quota: 240
    )

    assert receipt.feasible?
    assert_equal 3, receipt.box_count
    assert_equal 150, receipt.total_width

    shared = receipt.transport.find { |entry| entry.item_ids.include?('U') }
    assert_equal [[150.0, -150.0]], [shared.box.to_a]
    assert_equal [:a, :b], shared.policies
    assert shared.shared
    assert_equal [], receipt.reused_boxes

    assert_equal [[150.0, -150.0]], [receipt.box_for(:a, 'U').to_a]
    assert_equal [[150.0, -150.0]], [receipt.box_for(:b, 'U').to_a]
    assert_equal 120.0, receipt.quota_used[:a]
    assert_equal 90.0, receipt.quota_used[:b]
  end

  def test_common_item_cannot_borrow_the_other_receivers_box
    one = {id: :a, grid: [-150, -30, 30, 90, 150], forbidden: [[-80, -60]],
           quota: 240, max_boxes: 2}
    two = {id: :b, grid: [-30, 30, 90, 120, 150], forbidden: [[45, 55]],
           quota: 240, max_boxes: 2}

    receipt = Geokit::TileDelivery.plan(
      receivers: [one, two],
      items: [{id: 'U', west: 170, east: -170, shared: true}]
    )

    assert !receipt.feasible?
    assert_match(/no common box/, receipt.failures.first)
  end

  def test_item_addressed_to_both_receivers_uses_one_signed_box
    one = {id: :a, grid: [-150, -30, 30, 90, 150], forbidden: [[-80, -60]],
           quota: 240, max_boxes: 2}
    two = {id: :b, grid: [-30, 30, 90, 120, 150], forbidden: [[45, 55]],
           quota: 240, max_boxes: 2}

    receipt = Geokit::TileDelivery.plan(
      receivers: [one, two],
      items: [{id: 'U', west: 170, east: -170, receiver: [:a, :b]}]
    )

    # Even without :shared, an item addressed to both parties is common and
    # may not be re-interpreted per receiver, so b cannot borrow a's box.
    assert !receipt.feasible?
    assert_match(/no common box/, receipt.failures.first)
  end

  def test_shared_box_is_not_charged_once_when_both_receivers_pay
    one = {id: :a, grid: [-150, -30, 30, 90, 150], forbidden: [[-80, -60]],
           quota: 120, max_boxes: 2}
    two = {id: :b, grid: [-150, -30, 30, 90, 120, 150], forbidden: [[45, 55]],
           quota: 120, max_boxes: 2}

    receipt = Geokit::TileDelivery.plan(
      receivers: [one, two],
      items: [
        {id: 'U', west: 170, east: -170, shared: true},
        {id: 'V', west: -20, east: 20, receiver: :a},
        {id: 'W', west: 95, east: 105, receiver: :b}
      ]
    )

    assert receipt.feasible?
    assert_equal 150, receipt.total_width
    # Each party still signs the shared 60-degree box against its own quota.
    assert_equal 120.0, receipt.quota_used[:a]
    assert_equal 90.0, receipt.quota_used[:b]
  end

  def test_total_quota_uses_actual_physical_width
    one = {id: :a, grid: [-150, -30, 30, 90, 150], forbidden: [[-80, -60]],
           quota: 240, max_boxes: 2}
    items = [
      {id: 'U', west: 170, east: -170},
      {id: 'V', west: -20, east: 20}
    ]

    receipt = Geokit::TileDelivery.plan(receivers: [one], items: items,
                                        total_quota: 120, max_boxes: 2)
    assert receipt.feasible?
    assert_equal [[150.0, -150.0], [-30.0, 30.0]], receipt.boxes.map(&:to_a)

    receipt = Geokit::TileDelivery.plan(receivers: [one], items: items,
                                        total_quota: 100, max_boxes: 2)
    assert !receipt.feasible?
    assert_match(/total quota is 100/, receipt.failures.first)
  end

  def test_receipt_can_be_reverified_with_its_original_terms
    one = {id: :a, grid: [-150, -30, 30, 90, 150], forbidden: [[-80, -60]],
           quota: 120, max_boxes: 2}
    two = {id: :b, grid: [-150, -30, 30, 90, 120, 150], forbidden: [[45, 55]],
           quota: 120, max_boxes: 2}
    receipt = Geokit::TileDelivery.plan(
      receivers: [one, two],
      items: [
        {id: 'U', west: 170, east: -170, shared: true},
        {id: 'V', west: -20, east: 20, receiver: :a},
        {id: 'W', west: 95, east: 105, receiver: :b}
      ]
    )

    verified = receipt.reverify
    assert verified.feasible?
    assert_equal receipt.boxes.map(&:to_a), verified.boxes.map(&:to_a)
    assert_equal receipt.quota_used, verified.quota_used
  end

  def test_supplemental_order_reuses_signed_boxes
    one = {id: :a, grid: [-150, -30, 30, 90, 150], forbidden: [[-80, -60]],
           quota: 120, max_boxes: 2}
    two = {id: :b, grid: [-150, -30, 30, 90, 120, 150], forbidden: [[45, 55]],
           quota: 120, max_boxes: 2}
    receipt = Geokit::TileDelivery.plan(
      receivers: [one, two],
      items: [
        {id: 'U', west: 170, east: -170, shared: true},
        {id: 'V', west: -20, east: 20, receiver: :a},
        {id: 'W', west: 95, east: 105, receiver: :b}
      ]
    )

    supplemented = receipt.replan(
      items: [
        {id: 'X', west: 170, east: -170, shared: true, source: 'other'},
        {id: 'Y', west: 100, east: 104, receiver: :b}
      ]
    )

    assert supplemented.feasible?
    assert_equal receipt.boxes.map(&:to_a), supplemented.boxes.map(&:to_a)
    assert_equal %w[U X], supplemented.transport.first.item_ids
    assert_equal %w[W Y], supplemented.transport.last.item_ids

    reuse = supplemented.reused_boxes
    assert_equal 3, reuse.size
    assert_equal receipt.boxes.map(&:to_a), reuse.map { |entry| entry[:box].to_a }
    assert reuse.any? { |entry| entry[:item_ids] == ['X'] }
    assert reuse.any? { |entry| entry[:item_ids] == ['Y'] }
  end

  def test_transport_reports_which_receiver_signed_which_items
    one = {id: :a, grid: [-150, -30, 30, 90, 150], forbidden: [[-80, -60]],
           quota: 240, max_boxes: 2}
    two = {id: :b, grid: [-150, -30, 30, 90, 120, 150], forbidden: [[45, 55]],
           quota: 240, max_boxes: 2}

    receipt = Geokit::TileDelivery.plan(
      receivers: [one, two],
      items: [
        {id: 'U', shared_group: 'g1', west: 170, east: -170},
        {id: 'Z', shared_group: 'g2', west: 100, east: 110},
        {id: 'V', west: -20, east: 20, receiver: :a},
        {id: 'W', west: 95, east: 105, receiver: :b}
      ]
    )

    assert receipt.feasible?
    shared = receipt.transport.first
    assert_equal %w[U Z W], shared.item_ids
    assert_equal %w[U Z], shared.items_for(:a)
    assert_equal %w[U Z W], shared.items_for(:b)
    assert shared.shared
  end

  def test_unknown_receiver_on_item_is_rejected
    one = {id: :a, grid: [-150, -30, 30, 90, 150], forbidden: [], quota: 120}
    two = {id: :b, grid: [-150, -30, 30, 90, 120, 150], forbidden: [], quota: 120}

    error = assert_raise(ArgumentError) do
      Geokit::TileDelivery.plan(
        receivers: [one, two],
        items: [{id: 'U', west: 170, east: -170, receiver: :c}]
      )
    end
    assert_match(/unknown receiver/, error.message)
  end

  def test_long_catalogue_is_processed_without_pair_scanning_explosion
    grid = (-180..150).step(30).to_a
    items = 40.times.map do |index|
      west = -180 + (index % 12) * 30
      east = west + 30
      {id: "I#{index}", west: west, east: east, receiver: :a}
    end
    one = {id: :a, grid: grid, forbidden: [], quota: 7200, max_boxes: 2}

    # Only the outermost two 30-degree windows need boxes; this checks that
    # the search stays bounded.
    receipt = Geokit::TileDelivery.plan(receivers: [one], items: items)
    assert receipt.feasible?
  end

  def test_box_starting_inside_a_dateline_arc_does_not_claim_it
    receipt = Geokit::TileDelivery.plan(
      items: [{id: 'U', west: 170, east: -170}],
      grid: [-180, -150, -90, -30, 30, 90, 150],
      forbidden: [],
      quota: 60,
      max_boxes: 1
    )

    assert receipt.feasible?
    assert_equal [[150.0, -150.0]], receipt.boxes.map(&:to_a)
    assert_equal 60, receipt.total_width
  end

  def test_arc_straddling_the_box_west_meridian_is_not_covered
    receipt = Geokit::TileDelivery.plan(
      items: [{id: 'U', west: 170, east: -120}],
      grid: [-180, -150, -120, -90, -30, 30, 90, 150],
      forbidden: [],
      quota: 60,
      max_boxes: 1
    )

    # U is 70 degrees wide; -120 east to -60 would only work if the box could
    # start before U's west endpoint, which no approved grid point allows.
    assert !receipt.feasible?
  end
end

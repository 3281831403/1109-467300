# frozen_string_literal: true

require 'bundler/setup'
require 'minitest/autorun'
require 'tempfile'
require 'combine_pdf'

class PageLabelsTest < Minitest::Test
  SMALL_SCROLL_SPEC = {
    page_count: 4,
    acceptable: [
      ['C-9'],
      ['C-10', 'C-X'],
      ['C-11'],
      ['C-1']
    ],
    permissions: [
      { id: 's1', order: 0, anchor: 0, kind: :numeric, prefix: 'C-', start_number: 9 },
      { id: 's2', order: 1, anchor: 1, kind: :constant, text: 'C-X' },
      { id: 's3', order: 2, anchor: 2, kind: :numeric, prefix: 'C-', start_number: 11 },
      { id: 's4', order: 3, anchor: 3, kind: :numeric, prefix: 'C-', start_number: 1, mandatory: true }
    ]
  }.freeze

  FULL_VOLUME_SPEC = {
    page_count: 6,
    acceptable: [['C-9'], ['C-10', 'C-X'], ['C-11'], ['C-1'], ['C-X'], ['C-X']],
    permissions: SMALL_SCROLL_SPEC[:permissions] + [
      { id: 's5', order: 4, anchor: 4, kind: :constant, text: 'C-X' }
    ]
  }.freeze

  def test_numeric_segment_increments_per_physical_page
    segment = CombinePDF::PageLabelSegment.new(start_index: 0, style: :D, prefix: 'C-', start_number: 9)
    assert_equal ['C-9', 'C-10', 'C-11'], (0..2).map { |offset| segment.label_at(offset) }
  end

  def test_constant_segment_applies_verbatim_until_next_start
    segment = CombinePDF::PageLabelSegment.new(start_index: 4, style: nil, prefix: 'C-X')
    assert_equal ['C-X', 'C-X', 'C-X'], (0..2).map { |offset| segment.label_at(offset) }
    assert_equal({ P: 'C-X' }, segment.to_pdf_dictionary)
  end

  def test_small_scroll_uses_exactly_two_starts_keeping_first_segment_to_page_three
    plan = CombinePDF::LabelPlanner.solve(SMALL_SCROLL_SPEC)

    assert plan.feasible
    assert_equal 2, plan.start_count
    assert_equal %w[C-9 C-10 C-11 C-1], plan.labels
    assert_equal [0, 3], plan.segments.map(&:start_index)
    assert_equal %w[s1 s4], plan.chosen_permissions.map(&:id)
    assert_equal [0, 3], plan.tie_break_order

    ranges = plan.start_ranges
    assert_equal [1, 3], [ranges[0][:start_page], ranges[0][:end_page]]
    assert_equal %w[C-9 C-10 C-11], ranges[0][:labels]
    assert_equal [4, 4], [ranges[1][:start_page], ranges[1][:end_page]]
    assert_equal ['C-1'], ranges[1][:labels]
    assert ranges[1][:mandatory]
  end

  def test_withdrawing_c10_forces_four_starts
    spec = Marshal.load(Marshal.dump(SMALL_SCROLL_SPEC))
    spec[:acceptable][1] = ['C-X']

    plan = CombinePDF::LabelPlanner.solve(spec)

    assert plan.feasible
    assert_equal 4, plan.start_count
    assert_equal %w[C-9 C-X C-11 C-1], plan.labels
    assert_equal [0, 1, 2, 3], plan.segments.map(&:start_index)
    assert_equal %w[s1 s2 s3 s4], plan.chosen_permissions.map(&:id)
  end

  def test_ties_follow_handover_permission_order
    spec = {
      page_count: 4,
      acceptable: [['O-1'], ['E1-2', 'E2-X'], ['R-3'], ['Q-1']],
      permissions: [
        { id: 'o', order: 0, anchor: 0, kind: :numeric, prefix: 'O-', start_number: 1 },
        { id: 'e1', order: 1, anchor: 1, kind: :numeric, prefix: 'E1-', start_number: 2 },
        { id: 'e2', order: 2, anchor: 1, kind: :constant, text: 'E2-X' },
        { id: 'r', order: 3, anchor: 2, kind: :numeric, prefix: 'R-', start_number: 3 },
        { id: 'q', order: 4, anchor: 3, kind: :numeric, prefix: 'Q-', start_number: 1, mandatory: true }
      ]
    }

    plan = CombinePDF::LabelPlanner.solve(spec)
    assert_equal %w[o e1 r q], plan.chosen_permissions.map(&:id)

    spec[:permissions][1][:order] = 2
    spec[:permissions][2][:order] = 1
    flipped = CombinePDF::LabelPlanner.solve(spec)
    assert_equal %w[o e2 r q], flipped.chosen_permissions.map(&:id)
  end

  def test_cap_violation_diagnostic_names_blocking_page_and_rule
    spec = SMALL_SCROLL_SPEC.merge(start_cap: 1)
    plan = CombinePDF::LabelPlanner.solve(spec)

    assert plan.feasible
    refute plan.within_cap
    diagnostic = plan.diagnostics.first
    assert_equal 'minimum_start_count_exceeds_old_endpoint_cap', diagnostic[:reason]
    assert_equal 2, diagnostic[:minimum_start_count]
    assert_equal 1, diagnostic[:start_cap]
    assert_equal 4, diagnostic[:blocking_page]
    assert_equal 'C-', diagnostic[:blocking_rule][:prefix]
    assert_equal 1, diagnostic[:blocking_rule][:start_number]
    cut = diagnostic[:forced_starts].find { |entry| entry[:permission_id] == 's4' }
    assert cut[:mandatory]
    assert_equal 'C-12', cut[:predecessor_continued_label_at_this_page]
    assert cut[:forced_by_page_acceptance]
  end

  def test_infeasible_plan_reports_specific_page_and_rules
    spec = {
      page_count: 2,
      acceptable: [['C-9'], ['ZZ-1']],
      permissions: [
        { id: 'p1', order: 0, anchor: 0, kind: :numeric, prefix: 'C-', start_number: 9 },
        { id: 'p2', order: 1, anchor: 1, kind: :numeric, prefix: 'C-', start_number: 1 }
      ]
    }

    plan = CombinePDF::LabelPlanner.solve(spec)
    refute plan.feasible
    diagnostic = plan.diagnostics.first
    assert_equal 'page_cannot_be_labeled_under_permissions', diagnostic[:reason]
    assert_equal 2, diagnostic[:blocking_physical_page]
    assert_equal ['ZZ-1'], diagnostic[:acceptable_labels]
    ids = diagnostic[:reachable_rules_that_fail_at_page].map { |entry| entry[:permission_id] }
    assert_includes ids, 'p1'
    assert_includes ids, 'p2'
  end

  def test_duplicate_labels_resolve_per_physical_page_after_pdf_round_trip
    plan = CombinePDF::LabelPlanner.solve(FULL_VOLUME_SPEC)
    pdf = CombinePDF.new
    FULL_VOLUME_SPEC[:page_count].times { pdf.new_page }
    pdf.page_labels = plan.segments

    data = pdf.to_pdf
    resolution = CombinePDF::PageLabels.read(data)

    assert_equal 6, resolution.page_count
    assert_equal %w[C-9 C-10 C-11 C-1 C-X C-X], resolution.labels
    assert_equal [0, 3, 4], resolution.segments.map(&:start_index)

    reopened = CombinePDF.parse(data)
    assert_equal 6, reopened.pages.size
    assert_equal 6, reopened.pages.map(&:object_id).uniq.size

    duplicate_pages = resolution.labels.each_with_index
                                 .group_by { |label, _index| label }
                                 .select { |_label, pairs| pairs.length > 1 }
                                 .map { |label, pairs| [label, pairs.map { |_l, index| index + 1 }] }
    assert_equal [['C-X', [5, 6]]], duplicate_pages
  end

  def test_page_labels_assignment_survives_save_and_reopen_from_file
    plan = CombinePDF::LabelPlanner.solve(SMALL_SCROLL_SPEC)
    pdf = CombinePDF.new
    4.times { pdf.new_page }
    pdf.page_labels = plan.segments

    Tempfile.open(['combine_pdf_page_labels', '.pdf']) do |tempfile|
      pdf.save(tempfile.path)
      reopened_resolution = CombinePDF::PageLabels.read_file(tempfile.path)
      assert_equal %w[C-9 C-10 C-11 C-1], reopened_resolution.labels

      reopened_pdf = CombinePDF.load(tempfile.path)
      assert_equal 4, reopened_pdf.pages.size
    end
  end
end

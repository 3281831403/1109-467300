#!/usr/bin/env ruby
# frozen_string_literal: true

# Independent receiving-end verifier for the GSB1109-PERSONAL-59362 deliverables.
#
# It reopens every delivered PDF with CombinePDF and reads the /PageLabels number
# tree (never the page body text), comparing the resolved per-physical-page
# labels and start indices against the delivered label_plan.json. It also checks
# that reopening preserves the physical page count and distinct page objects,
# including the pair of identical labels on the full volume.
#
# Run from the repository root:
#   ruby tools/verify_page_labels.rb

require 'json'
require 'fileutils'
require 'bundler/setup'

ROOT = File.expand_path('..', __dir__)
$LOAD_PATH.unshift(File.join(ROOT, 'lib'))
require 'combine_pdf'

OUTPUT_DIR = File.join(ROOT, 'output', 'inspection_scroll')
plan_document = JSON.parse(File.read(File.join(OUTPUT_DIR, 'label_plan.json')))

failures = []
checks = []

def check_pdf(output_dir, file_name, expected_labels, expected_starts, label_name)
  path = File.join(output_dir, file_name)
  unless File.file?(path)
    return { file: file_name, passed: false, errors: ["missing artifact #{path}"] }
  end

  data = File.binread(path)
  resolution = CombinePDF::PageLabels.read(data)
  reopened = CombinePDF.parse(data)

  errors = []
  errors << "page count #{resolution.page_count.inspect} != #{expected_labels.length}" unless resolution.page_count == expected_labels.length
  errors << "labels #{resolution.labels.inspect} != #{expected_labels.inspect}" unless resolution.labels == expected_labels
  errors << "reopened page count #{reopened.pages.size} != #{expected_labels.length}" unless reopened.pages.size == expected_labels.length
  unless reopened.pages.map(&:object_id).uniq.size == expected_labels.length
    errors << 'page objects are not distinct (possible page merge)'
  end

  read_starts = resolution.segments.map(&:start_index)
  errors << "start indices #{read_starts.inspect} != #{expected_starts.inspect}" unless read_starts == expected_starts

  duplicate_pairs = resolution.labels.each_with_index.group_by { |label, _index| label }
                                      .select { |_label, pairs| pairs.length > 1 }
                                      .map { |label, pairs| { label: label, physical_pages: pairs.map { |_l, index| index + 1 } } }

  {
    file: file_name,
    label_set: label_name,
    bytes: data.bytesize,
    page_count: resolution.page_count,
    reopened_page_count: reopened.pages.size,
    labels_from_pagelabels: resolution.labels,
    start_indices: read_starts,
    start_ranges: resolution.ranges.map { |range| range.slice(:start_page, :end_page, :labels) },
    duplicate_label_pairs: duplicate_pairs,
    passed: errors.empty?,
    errors: errors
  }
end

small = plan_document['small_scroll']
full = plan_document['full_volume']
variant = plan_document['variant_no_c10']

checks << check_pdf(
  OUTPUT_DIR, 'small_scroll.pdf',
  small['labels'], small['start_ranges'].map { |range| range['start_index'] }, 'small_scroll'
)
checks << check_pdf(
  OUTPUT_DIR, 'inspection_scroll.pdf',
  full['labels'], full['start_ranges'].map { |range| range['start_index'] }, 'full_volume'
)
checks << check_pdf(
  OUTPUT_DIR, 'variant_p2_without_c10.pdf',
  variant['labels'], variant['start_ranges'].map { |range| range['start_index'] }, 'variant_no_c10'
)

# Explicit task assertions on the main deliverable.
full_check = checks[1]
if full_check[:passed]
  expected_full_labels = %w[C-9 C-10 C-11 C-1 C-X C-X]
  if full_check[:labels_from_pagelabels] != expected_full_labels
    full_check[:passed] = false
    full_check[:errors] << "full volume labels mismatch with task statement: #{full_check[:labels_from_pagelabels].inspect}"
  end
  pair = full_check[:duplicate_label_pairs].find { |entry| entry[:label] == 'C-X' }
  unless pair && pair[:physical_pages] == [5, 6]
    full_check[:passed] = false
    full_check[:errors] << "duplicate C-X pair not resolved on physical pages 5 and 6: #{full_check[:duplicate_label_pairs].inspect}"
  end
end

small_check = checks[0]
if small_check[:passed]
  unless small_check[:labels_from_pagelabels] == %w[C-9 C-10 C-11 C-1]
    small_check[:passed] = false
    small_check[:errors] << 'small scroll labels mismatch the task statement'
  end
  unless small_check[:start_indices] == [0, 3]
    small_check[:passed] = false
    small_check[:errors] << "small scroll must use exactly two starts at indices [0, 3], got #{small_check[:start_indices].inspect}"
  end
end

variant_check = checks[2]
if variant_check[:passed]
  unless variant_check[:labels_from_pagelabels] == %w[C-9 C-X C-11 C-1]
    variant_check[:passed] = false
    variant_check[:errors] << 'variant labels mismatch expected four-start solution'
  end
  unless variant_check[:start_indices] == [0, 1, 2, 3]
    variant_check[:passed] = false
    variant_check[:errors] << "variant must use four starts [0,1,2,3], got #{variant_check[:start_indices].inspect}"
  end
end

verification = {
  verifier: 'tools/verify_page_labels.rb',
  verified_at: Time.now.utc.strftime('%Y-%m-%dT%H:%M:%SZ'),
  ruby: RUBY_VERSION,
  combine_pdf: CombinePDF::VERSION,
  checks: checks,
  all_passed: checks.all? { |check| check[:passed] }
}

File.write(File.join(OUTPUT_DIR, 'verification.json'), JSON.pretty_generate(verification))

checks.each do |check|
  status = check[:passed] ? 'PASS' : 'FAIL'
  puts "#{status} #{check[:file]} (#{check[:page_count]} pages): #{check[:labels_from_pagelabels]&.inspect}"
  check[:errors].each { |error| puts "       - #{error}" }
end

if verification[:all_passed]
  puts 'All PageLabels reopen checks passed.'
  exit 0
else
  warn 'PageLabels verification failed.'
  exit 1
end

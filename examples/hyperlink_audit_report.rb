#!/usr/bin/env ruby
# frozen_string_literal: true

# Acceptance report for the range-hyperlink inbound audit scenario.
#
#   bundle exec ruby examples/hyperlink_audit_report.rb
#   bundle exec ruby examples/hyperlink_audit_report.rb /path/to/book.xlsx Audit A1:D3
#
# It opens the scenario workbook shipped at test/files/hyperlink-audit.xlsx
# (or a workbook passed as the first argument), prints the declaration/window
# report and verifies the exact coverage numbers from the task:
#
#   A1:C3 -> A, B1:D2 -> B, B2:C3 -> A (same address, different origin)
#   window A1:D3: declarations cover 3 / 4 / 4 net cells; D3 unlinked
#   B2 effective declaration is #3; all three (then four) declarations pass
#   through B2; a fourth declaration with a missing rId is reported separately
#   and the cell still reads the previous valid link.
#   A >1000-column bulk range is counted by arithmetic, not coordinate Hash.

require 'pathname'

ROOT = Pathname.new(__dir__).join('..').expand_path
$LOAD_PATH.unshift(ROOT.join('lib').to_s)

require 'roo'

path = ARGV[0] || ROOT.join('test/files/hyperlink-audit.xlsx').to_s
sheet_name = ARGV[1] || 'Audit'
window_ref = ARGV[2] || 'A1:D3'

failures = []

def check(description, actual, expected, failures)
  if actual == expected
    puts "  PASS  #{description}: #{actual.inspect}"
  else
    failures << "#{description}: expected #{expected.inspect}, got #{actual.inspect}"
    puts "  FAIL  #{description}: expected #{expected.inspect}, got #{actual.inspect}"
  end
end

book = Roo::Excelx.new(path)
audit = book.hyperlink_audit(sheet_name)
window = audit.window(window_ref)

puts '=' * 78
puts "Hyperlink audit report: #{path} [#{sheet_name}] window #{window_ref}"
puts '=' * 78
puts window.to_text
puts

puts '--- B2 provenance ---'
trace = audit.trace('B2')
puts "effective at B2: declaration ##{trace[:effective].index} " \
     "(ref=#{trace[:effective].ref}, target=#{trace[:effective].target})"
trace[:declarations].each do |declaration|
  status = declaration.resolved? ? 'valid' : 'UNRESOLVED'
  puts "  passer ##{declaration.index} #{declaration.ref} rId=#{declaration.rid} " \
       "#{status} -> #{declaration.target.inspect}"
end
puts

puts '--- Roo original single-cell reads, window A1:D3 ---'
(1..3).each do |row|
  line = (1..4).map do |column|
    reference = "#{Roo::Utils.number_to_letter(column)}#{row}"
    "#{reference}=#{book.hyperlink(row, column, sheet_name).inspect}"
  end.join('  ')
  puts "  #{line}"
end
puts

if sheet_name == 'Audit' && window_ref == 'A1:D3'
  puts '--- acceptance assertions ---'
  counts = window.counts
  check('declaration #1 net covered cells', counts[1], 3, failures)
  check('declaration #2 net covered cells', counts[2], 4, failures)
  check('declaration #3 net covered cells', counts[3], 4, failures)
  check('declaration #4 (broken) net covered cells', counts[4], 0, failures)
  check('D3 has no link', book.hyperlink(3, 4, sheet_name), nil, failures)
  check('B2 effective declaration index', audit.at('B2').index, 3, failures)
  check('B2 effective target equals A address', audit.at('B2').target,
        'https://supply.example.test/instructions/supplier-A', failures)
  check('B2 passer indices (3 valid + 1 broken)',
        audit.declarations_at('B2').map(&:index), [1, 2, 3, 4], failures)
  check('broken declaration count', audit.broken_declarations.size, 1, failures)
  broken = audit.broken_declarations.first
  check('broken declaration original position', [broken.index, broken.ref, broken.rid],
        [4, 'B2', 'rId9'], failures)
  check('single-cell B2 keeps previous valid link', book.hyperlink(2, 2, sheet_name),
        'https://supply.example.test/instructions/supplier-A', failures)

  three = Roo::Excelx::HyperlinkAudit.new(audit.declarations.first(3), sheet_name: sheet_name)
  check('three-declaration window counts', three.window('A1:D3').counts,
        { 1 => 3, 2 => 4, 3 => 4 }, failures)
  check('three-declaration B2 passers', three.declarations_at('B2').map(&:index),
        [1, 2, 3], failures)

  other = book.hyperlink_audit('Other')
  check('rId1 isolated to Other sheet', other.at('A1').target,
        'https://other.example.test/rid1-on-other-sheet', failures)
  check('Audit rId1 keeps its own target', audit.declaration_at_position(1).target,
        'https://supply.example.test/instructions/supplier-A', failures)

  bulk = book.hyperlink_audit('Bulk')
  bulk_window = bulk.window('A1:BER200')
  check('bulk range column count spans >1000 columns', bulk_window.range.column_count, 1500, failures)
  check('bulk range total covered cells (arithmetic)', bulk_window.counts[1], 300_000, failures)
  check('bulk far corner BER200 resolves', bulk.at('BER200').target,
        'https://supply.example.test/instructions/bulk-empty-rows', failures)

  mismatches = 0
  book.sheet_for(sheet_name).each_row do |cells|
    cells.each do |cell|
      coordinate = cell.coordinate
      href = cell.value.is_a?(Roo::Link) ? cell.value.href : nil
      mismatches += 1 unless href == book.hyperlink(coordinate.row, coordinate.column, sheet_name)
    end
  end
  check('row-by-row vs single-cell address/href consistency mismatches', mismatches, 0, failures)
end

puts
if failures.empty?
  puts 'ACCEPTANCE OK: every scenario expectation holds.'
  exit 0
else
  puts "ACCEPTANCE FAILED (#{failures.size}):"
  failures.each { |failure| puts "  - #{failure}" }
  exit 1
end

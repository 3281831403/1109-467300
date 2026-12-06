#!/usr/bin/env ruby
# frozen_string_literal: true

# Generic Creek-based pressure-table audit entry point.
#
# Usage:
#   ruby pressure_audit/bin/audit.rb [PACKAGE_DIR] [--json OUT.json]
#
# PACKAGE_DIR defaults to pressure_audit/inputs when present (drop the real
# GSB1109-PERSONAL-62782 workbooks there), otherwise to the built-in small
# case pressure_audit/case/pressure_case.
#
# The script uses Creek to read every worksheet/cell and the OOXML layer to
# recover formula text and defined names (Creek does not expose those).  It
# recomputes every SUM/name formula with the bundled evaluator, lists local
# and global named ranges, and locates the task signatures:
#   * every header cell whose displayed text is exactly “实际” (with the
#     code/编号 cells beside it),
#   * rows explicitly marked 停用,
#   * blank cells in the contested columns,
#   * formula/name references into candidate old columns.
#
# It emits a machine-readable JSON report and a Markdown summary.  It does NOT
# guess column dispatches: the dispatch search needs the old signed-form
# anchors and the authorized corrections (see examples/run_demo.rb for the
# fully worked search pattern and REPORT.md for the real-package runbook).

$LOAD_PATH.unshift(File.expand_path("../../lib", __dir__))
require_relative "../lib/pressure_audit"

include PressureAudit

OPTIONS_HELP = <<~HELP
  Pressure audit for the GSB1109-PERSONAL-62782 pressure inventory tables.

  Usage: ruby pressure_audit/bin/audit.rb [PACKAGE_DIR] [--json OUT.json]

  PACKAGE_DIR defaults to pressure_audit/inputs when it contains xlsx files,
  otherwise to the built-in small case pressure_audit/case/pressure_case.
HELP

options = { dir: nil, json: nil }
args = ARGV.dup
while (arg = args.shift)
  case arg
  when "--json" then options[:json] = args.shift
  when "-h", "--help"
    puts OPTIONS_HELP
    exit 0
  else
    options[:dir] = arg
  end
end

root = File.expand_path("..", __dir__)
options[:dir] ||= begin
  inputs = File.join(root, "inputs")
  Dir.exist?(inputs) && !Dir.glob(File.join(inputs, "**", "*.xlsx")).empty? ? inputs : File.join(root, "case", "pressure_case")
end
options[:json] ||= File.join(root, "output", "audit-report.json")
FileUtils.mkdir_p(File.dirname(options[:json]))

abort "no xlsx found under #{options[:dir]}" if PressureAudit.find_xlsx(options[:dir]).empty?

puts "Pressure audit package: #{options[:dir]}"
books = PressureAudit.find_xlsx(options[:dir]).map { |path| PressureAudit::BookModel.new(path) }

report = { package_dir: options[:dir], generated_at: Time.now.utc.iso8601, books: [], signatures: {}, formula_checks: [], names: [] }

books.each do |book|
  book_info = { file: File.basename(book.path), path: book.path, creek_errors: book.creek_errors, sheets: [] }
  puts "\n=== #{File.basename(book.path)} ==="
  book.sheets.each do |sheet|
    sheet_info = { name: sheet.name, cell_count: sheet.cells.size, formulas: [] }
    puts "  sheet: #{sheet.name} (#{sheet.cells.size} cells)"

    # Signature: displayed header exactly “实际” (use Creek's resolved value
    # first, fall back to the OOXML shared-string/number model).
    actual_headers = []
    sheet.cells.each_value do |cell|
      displayed = sheet.creek_value(cell.coord) || cell.xml_value
      if displayed.to_s.strip == "实际"
        code_neighbors = %W[#{cell.col_letter}#{cell.row_num + 1} #{cell.col_letter}#{cell.row_num - 1}].map do |coord|
          neighbor = sheet.cell(coord)
          [coord, neighbor ? (sheet.creek_value(coord) || neighbor.xml_value) : nil]
        end.to_h
        actual_headers << { coord: cell.coord, row: cell.row_num, column: cell.col_letter,
                            code_neighbors: code_neighbors }
        puts "    『实际』表头 @ #{cell.coord}; 相邻编号格: #{code_neighbors.inspect}"
      end
    end
    sheet_info[:actual_headers] = actual_headers
    report[:signatures][File.basename(book.path)] ||= {}
    report[:signatures][File.basename(book.path)][sheet.name] = { actual_headers: actual_headers }

    # Deactivated rows (a status cell containing 停用 in any column).
    deactivated = sheet.cells.values.select { |c| c.xml_value.to_s.include?("停用") }
                       .map { |c| { coord: c.coord, row: c.row_num, column: c.col_letter, value: c.xml_value } }
    sheet_info[:deactivation_markers] = deactivated
    deactivated.each { |marker| puts "    停用标记 @ #{marker[:coord]} (=#{marker[:value]})" }

    # Formula recomputation.
    evaluator = Evaluator.new(book)
    sheet.cells.each_value do |cell|
      next unless cell.formula && !cell.formula.start_with?("__shared")

      entry = { sheet: sheet.name, coord: cell.coord, formula: cell.formula, cached: cell.cached_number }
      begin
        recomputed = evaluator.evaluate_formula(cell.formula, sheet.name)
        entry[:recomputed] = recomputed
        entry[:match] = recomputed.is_a?(Numeric) && cell.cached_number.is_a?(Numeric) ?
                        (recomputed - cell.cached_number).abs < 1e-9 : recomputed == cell.cached_number
        report[:formula_checks] << entry
        sheet_info[:formulas] << entry
        puts "    #{cell.coord} = #{cell.formula} | cached=#{cell.cached_number.inspect} recomputed=#{recomputed.inspect} #{entry[:match] ? "OK" : "MISMATCH"}"
      rescue UnsupportedFormula => e
        entry[:unsupported] = e.message
        report[:formula_checks] << entry
        sheet_info[:formulas] << entry
        puts "    #{cell.coord} = #{cell.formula} | UNSUPPORTED: #{e.message}"
      end
    end

    # Blank cells inside the used grid of data-looking columns are reported by
    # the caller's policy; here we list fully empty coordinates that are
    # referenced by formulas/ranges is not possible without the policy, so we
    # expose the used range for downstream rules.
    sheet_info[:used_max_row] = sheet.used_max_row
    sheet_info[:used_max_col] = sheet.used_max_col
    book_info[:sheets] << sheet_info
  end

  book.defined_names.each do |dn|
    entry = { book: File.basename(book.path), name: dn.name, local: dn.local?,
              local_sheet: dn.sheet_name, target: dn.target }
    report[:names] << entry
    puts "  defined name #{dn.name} (#{dn.local? ? "local:#{dn.sheet_name}" : "global"}) -> #{dn.target}"
  end
  report[:books] << book_info
end

# Reference graph hint for every column that hosts a 『实际』 header.
graph = ReferenceGraph.new(books)
column_hints = report[:signatures].flat_map do |book_file, sheets|
  sheets.flat_map do |sheet_name, info|
    info[:actual_headers].map { |h| [book_file, sheet_name, h[:column], h[:coord]] }
  end
end
report[:column_reference_hints] = column_hints.map do |book_file, sheet_name, col, coord|
  refs = graph.references_to(sheet_name, col)
  { book: book_file, sheet: sheet_name, column: col, header_coord: coord, references: refs }
end
books.each(&:close)

File.write(options[:json], JSON.pretty_generate(report))

summary = []
summary << "# Pressure audit summary"
summary << ""
summary << "- package: `#{options[:dir]}`"
summary << "- workbooks: #{books.size}"
summary << "- formula cells checked: #{report[:formula_checks].size}"
mismatches = report[:formula_checks].count { |c| c.key?(:match) && !c[:match] }
unsupported = report[:formula_checks].count { |c| c.key?(:unsupported) }
summary << "- formula/cached mismatches: #{mismatches}"
summary << "- unsupported formulas (outside SUM/names): #{unsupported}"
summary << "- defined names: #{report[:names].size} (local #{report[:names].count { |n| n[:local] }}, global #{report[:names].count { |n| !n[:local] }})"
summary << "- 『实际』 header occurrences: #{report[:signatures].values.sum { |s| s.values.sum { |i| i[:actual_headers].size } }}"
summary << ""
summary << "Full JSON: `#{options[:json]}`"
summary_path = options[:json].sub(/\.json\z/, ".md")
File.write(summary_path, summary.join("\n"))
puts "\n#{summary.join("\n")}"
puts "\nWrote #{options[:json]} and #{summary_path}"

exit((mismatches.positive? || unsupported.positive?) ? 2 : 0)

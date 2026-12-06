#!/usr/bin/env ruby
# frozen_string_literal: true

# Rules-driven column-dispatch resolver for the pressure inventory task.
#
# Given a package directory of xlsx workbooks and a JSON rules file derived
# from the old signed form (旧签单), this recomputes the contested columns for
# each signed month under every candidate original-column dispatch, both before
# and after the legally authorized cell corrections, and reports the unique
# surviving dispatch (or the two residual interpretations).  It also checks
# named-range relocation and proves whether candidate old columns feed any
# report output.
#
# Usage:
#   ruby pressure_audit/bin/resolve.rb PACKAGE_DIR RULES_JSON [--out report.json]
#
# See examples/rules.demo.json for a fully worked rules file for the small
# recomputable case.  For the real GSB1109-PERSONAL-62782 package, copy the
# task workbooks into pressure_audit/inputs (inside the agent workspace) and
# transcribe the old signed-form anchors / correction cells into a rules file.

$LOAD_PATH.unshift(File.expand_path("../../lib", __dir__))
require_relative "../lib/pressure_audit"
require "json"
require "fileutils"

include PressureAudit

package_dir = ARGV[0] || abort("usage: resolve.rb PACKAGE_DIR RULES_JSON [--out JSON]")
rules_path = ARGV[1] || abort("missing RULES_JSON")
out_path = nil
if (idx = ARGV.index("--out"))
  out_path = ARGV[idx + 1]
end

rules = JSON.parse(File.read(rules_path))
books = PressureAudit.find_xlsx(package_dir).map { |path| PressureAudit::BookModel.new(path) }
books_by_file = books.to_h { |book| [File.basename(book.path), book] }

source_book_file = rules["source_book"] || rules.dig("contested", 0, "book")
source_book = books_by_file.fetch(source_book_file) do
  abort("source book #{source_book_file} not found in #{package_dir}")
end

contested = rules.fetch("contested")
codes = rules.fetch("codes")
months = rules.fetch("months")
legal_edits = rules["legal_edits"] || {} # keys "Sheet!COORD" -> corrected value

# Candidate dispatches: explicit list or all bijections.
dispatches = if rules["dispatches"]
               rules["dispatches"]
             else
               columns = contested.map { |c| c["id"] }
               codes.permutation.to_a.map do |perm|
                 binding = codes.zip(perm).to_h
                 { "name" => "dispatch #{binding.inspect}", "binding" => binding }
               end
             end

def column_sum(evaluator, entry, rows)
  total = 0.0
  rows.each do |row|
    value = evaluator.value_at(entry["sheet"], RefParser.cell_coord(Ref.col_index(entry["column"]), row))
    total += value if value.is_a?(Numeric)
  end
  total.to_i
end

def ledger(source_book, contested, months, edits)
  evaluator = Evaluator.new(source_book, edits: edits)
  result = {}
  months.each do |month|
    rows = month["active_rows"]
    result[month["id"]] = {}
    contested.each do |column|
      result[month["id"]][column["id"]] = column_sum(evaluator, column, rows)
    end
  end
  result
end

before_ledger = ledger(source_book, contested, months, {})
after_ledger = ledger(source_book, contested, months, legal_edits)

# Anchors: explicit values in rules; optionally cross-read anchor_source cells.
months.each do |month|
  next unless month["anchor_source"]

  src = month["anchor_source"]
  book = books_by_file.fetch(src["book"])
  sheet = book.sheet_by_name(src["sheet"])
  month["anchors"] ||= {}
  src["cells"].each do |code, coord|
    cell = sheet.cell(coord)
    month["anchors"][code] = cell&.xml_value
  end
end

candidate_results = dispatches.map do |dispatch|
  evaluate = lambda do |phase_ledger|
    checks = []
    months.each do |month|
      codes.each do |code|
        column_id = dispatch["binding"][code]
        column = contested.find { |c| c["id"] == column_id }
        computed = phase_ledger[month["id"]][column_id]
        target = month["anchors"][code].to_i
        checks << { month: month["id"], code: code, bound_column: column_id,
                    source: "#{source_book_file}[#{column["sheet"]}]!#{column["column"]}",
                    computed: computed, signed: target, holds: computed == target }
      end
    end
    checks
  end
  before_checks = evaluate.call(before_ledger)
  after_checks = evaluate.call(after_ledger)
  { name: dispatch["name"], binding: dispatch["binding"],
    before: before_checks, after: after_checks,
    before_all_hold: before_checks.all? { |c| c[:holds] },
    after_all_hold: after_checks.all? { |c| c[:holds] } }
end

survivors = candidate_results.select { |c| c[:after_all_hold] }

# Named-range relocation report.
name_audit = source_book.defined_names.map do |dn|
  { name: dn.name, local: dn.local?, local_sheet: dn.sheet_name, target: dn.target,
    original_target_allowed: rules.dig("name_original_targets", dn.name) }
end

# Unused-column impact proof.
unused_proof = []
graph = ReferenceGraph.new(books)
Array(rules["unused_columns"]).each do |hint|
  refs = graph.references_to(hint["sheet"], hint["column"], book_path: source_book.path)
  report_sheet_names = Array(rules["report_sheets"])
  report_refs = refs.reject { |hit| report_sheet_names.include?(hit[:sheet]) && hit[:coord].to_s.start_with?(hint["column"]) }
  unused_proof << { column: hint, references: refs, non_report_references: report_refs }
end

result = { package_dir: package_dir, rules: rules_path, source_book: source_book_file,
           legal_edits: legal_edits, before_ledger: before_ledger, after_ledger: after_ledger,
           candidates: candidate_results, survivors_after_edits: survivors.map { |c| c[:name] },
           name_audit: name_audit, unused_column_proof: unused_proof }

if out_path
  FileUtils.mkdir_p(File.dirname(out_path))
  File.write(out_path, JSON.pretty_generate(result))
end

puts "Source book: #{source_book_file}"
puts "Before corrections ledger: #{JSON.generate(before_ledger)}"
puts "After  legal edits ledger: #{JSON.generate(after_ledger)}"
candidate_results.each do |candidate|
  puts "\nDispatch #{candidate[:name]}"
  puts "  before edits: #{candidate[:before].map { |c| "#{c[:month]}#{c[:code]} #{c[:computed]}/#{c[:signed]}#{c[:holds] ? "OK" : "X"}" }.join("  ")}"
  puts "  after  edits: #{candidate[:after].map { |c| "#{c[:month]}#{c[:code]} #{c[:computed]}/#{c[:signed]}#{c[:holds] ? "OK" : "X"}" }.join("  ")}"
end
puts "\nSurviving dispatch(es) after the legal cell changes: #{result[:survivors_after_edits].inspect}"
name_audit.each { |n| puts "Name #{n[:name]} #{n[:local] ? "local:#{n[:local_sheet]}" : "global"} -> #{n[:target]}; original allowed: #{n[:original_target_allowed].inspect}" }
unused_proof.each { |u| puts "Unused column #{u[:column]}: #{u[:references].size} formula/name reference(s)" }
puts "JSON report: #{out_path || "(not written)"}"

books.each(&:close)
exit(survivors.size == 1 ? 0 : (survivors.empty? ? 2 : 3))

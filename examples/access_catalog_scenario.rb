# frozen_string_literal: true

# End-to-end scenario for the identity-aware, license-controlled Dublin Core
# catalog. It builds a small marc-in-json corpus, licenses individual field
# occurrences, takes signed snapshots, applies a revocation and prints what
# each identity can actually read.
#
# Run with:
#   bundle exec ruby -Ilib examples/access_catalog_scenario.rb

require "fileutils"
require "json"
require "time"

require "marc"
require "marc/access_catalog"

AC = MARC::AccessCatalog
OUT = File.join(__dir__, "..", "tmp", "access_catalog")
FileUtils.mkdir_p(OUT)

T1 = Time.utc(2026, 1, 1, 9, 0, 0)
T2 = Time.utc(2026, 2, 1, 9, 0, 0)
T3 = Time.utc(2026, 3, 1, 9, 0, 0)
T4 = Time.utc(2026, 4, 1, 9, 0, 0)

def record(id, fields)
  MARC::Record.new.tap { |r| fields.each { |f| r << f } }
end

# --------------------------------------------------------------------------
# 1. Source corpus (the internal warehouse). b1 carries two 650 occurrences
#    whose subject keys normalize identically; b3 repeats b1's second 650
#    byte-for-byte at a different occurrence number.
# --------------------------------------------------------------------------
corpus_path = File.join(OUT, "corpus.jsonl")
MARC::JSONLWriter.new(corpus_path) do |writer|
  writer.write(record("b1", [
    MARC::ControlField.new("001", "b1"),
    MARC::DataField.new("245", "0", "0", ["a", "Oceans"]),
    MARC::DataField.new("650", " ", "0", ["a", "Oceans"]),
    MARC::DataField.new("650", " ", "0", ["a", " oceans "])
  ]))
  writer.write(record("b2", [
    MARC::ControlField.new("001", "b2"),
    MARC::DataField.new("245", "0", "0", ["a", "Currents"]),
    MARC::DataField.new("650", " ", "0", ["a", "OCEANS"])
  ]))
  writer.write(record("b3", [
    MARC::ControlField.new("001", "b3"),
    MARC::DataField.new("245", "0", "0", ["a", "Tides"]),
    MARC::DataField.new("650", " ", "0", ["a", " oceans "])
  ]))
end

catalog = AC::PublicCatalog.from_jsonl(corpus_path)
librarian = AC::Identity.librarian("lib-01")
public_reader = AC::Identity.public_reader("anon")

# A-001 b1 title, A-003 b1 second 650 (first 650 A-002 stays internal-only),
# A-004/A-006 the other titles.
%w[A-001 A-003 A-004 A-006].each { |acc| catalog.grant(acc, at: T1) }
catalog.grant("A-005", at: T2) # b2 subject approved later
catalog.grant("A-007", at: T4) # b3's identical 650 approved last

# --------------------------------------------------------------------------
# 2. Signed snapshots at each point of the license timeline.
# --------------------------------------------------------------------------
s1 = catalog.take_snapshot("S1", at: T1 + 1)
s2 = catalog.take_snapshot("S2", at: T2 + 1)
b1_link = catalog.publish_link("S2", "b1")
b2_link = catalog.publish_link("S2", "b2")

# 3. Correction: b1's second occurrence loses its public license.
receipt = catalog.revoke("A-003", at: T3, reason: "license corrected: internal use only")
s3 = catalog.take_snapshot("S3", at: T3 + 1)
s4 = catalog.take_snapshot("S4", at: T4 + 1)

# --------------------------------------------------------------------------
# 4. Internal catalog: whole JSONL lines round-trip, both b1 650s retained.
# --------------------------------------------------------------------------
internal = catalog.internal_catalog(librarian)
File.write(File.join(OUT, "internal_catalog.json"), JSON.pretty_generate(internal))
roundtrip_ids = MARC::JSONLReader.new(corpus_path).map { |r| r["001"].value }
raise "internal round-trip failed" unless roundtrip_ids == %w[b1 b2 b3]

# --------------------------------------------------------------------------
# 5. Public Dublin Core at each snapshot and the signed receipts.
# --------------------------------------------------------------------------
[T1 + 1, T2 + 1, T3 + 1, T4 + 1].each_with_index do |at, idx|
  File.write(File.join(OUT, "public_dublin_core_#{idx + 1}.json"),
    JSON.pretty_generate(catalog.public_dublin_core(at)))
end
[s1, s2, s3, s4].each do |snapshot|
  File.write(File.join(OUT, "#{snapshot.id}.json"), JSON.pretty_generate(snapshot.to_h))
end
File.write(File.join(OUT, "withdrawal_receipts.json"),
  JSON.pretty_generate(catalog.receipts.map(&:to_h)))
File.write(File.join(OUT, "publications.json"),
  JSON.pretty_generate(catalog.publications.all.map(&:to_h)))
File.write(File.join(OUT, "ledger.json"), JSON.pretty_generate(catalog.ledger.to_h))

# --------------------------------------------------------------------------
# 6. Audit pack for the public heading as signed in S2.
# --------------------------------------------------------------------------
audit = catalog.audit_heading("S2", "oceans")
File.write(File.join(OUT, "audit_oceans_s2.json"), JSON.pretty_generate(audit))

# --------------------------------------------------------------------------
# 7. Identity checks.
# --------------------------------------------------------------------------
begin
  catalog.read_publication(public_reader, b1_link.id)
  raise "expected withdrawal denial"
rescue AC::ArtifactWithdrawn => e
  denial = {
    "publication_id" => b1_link.id,
    "error" => e.message,
    "receipt" => e.receipt.to_h
  }
  File.write(File.join(OUT, "public_read_denial.json"), JSON.pretty_generate(denial))
end

librarian_old_bytes = catalog.read_publication(librarian, b1_link.id)
identical = [catalog.registry["A-003"], catalog.registry["A-007"]].map do |occ|
  {
    "accession" => occ.accession,
    "locator" => occ.provenance.locator,
    "digest" => occ.provenance.digest,
    "verified" => catalog.verify_provenance(occ)
  }
end

# Two independently accessible snapshots must agree on index position; the
# display and byte provenance differ exactly where the licenses changed.
cross_snapshot = {
  "index_in_S2" => s2.keys.index("oceans"),
  "index_in_S4" => s4.keys.index("oceans"),
  "display_S2" => s2.heading("oceans")["display"],
  "display_S4" => s4.heading("oceans")["display"],
  "based_on_S2" => s2.heading("oceans")["based_on_accession"],
  "based_on_S4" => s4.heading("oceans")["based_on_accession"],
  "links_S2" => s2.heading("oceans")["links"],
  "links_S4" => s4.heading("oceans")["links"],
  "identical_650_occurrences" => identical
}
File.write(File.join(OUT, "cross_snapshot_check.json"), JSON.pretty_generate(cross_snapshot))

puts "Artifacts written to #{File.expand_path(OUT)}"
puts
puts "== public headings by snapshot =="
[s1, s2, s3, s4].each do |s|
  h = s.heading("oceans")
  puts format("%s  display=%-10s via=%-5s links=%s", s.id, h["display"].inspect,
    h["based_on_accession"], h["links"].map { |l| l["record_id"] }.join(","))
end
puts
puts "== revocation receipt #{receipt.receipt_id} =="
puts "withdrawn: #{receipt.withdrawn_publication_ids.join(', ')}"
puts "reissue:   #{receipt.reissue_snapshot_ids.join(', ')}"
puts
puts "== identity behavior =="
puts "librarian reads withdrawn #{b1_link.id}: #{librarian_old_bytes.bytesize} bytes retained"
puts "public    reads withdrawn #{b1_link.id}: denied with #{receipt.receipt_id}"
puts "internal b1 650 occurrences: " \
  "#{catalog.internal_record(librarian, 'b1')['occurrences'].select { |o| o['tag'] == '650' }.map { |o| o['accession'] }.join(', ')}"
puts "A-002 leaked into any public snapshot: " \
  "#{[s1, s2, s3, s4].any? { |s| s.canonical_json.include?('A-002') }}"

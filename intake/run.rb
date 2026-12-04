#!/usr/bin/env ruby
# Generates the Gyoku XML deliveries and the queryable intake manifests for the
# GSB1109 scenario. Run with the task bundle:
#
#   BUNDLE_GEMFILE=.gsb/Gemfile BUNDLE_PATH=.gems bundle exec ruby intake/run.rb
require_relative "scenario"

results = IntakeDelivery.generate!

puts "Intake artifacts written to #{IntakeDelivery::OUT_DIR}"
puts
puts "XML deliveries (actual Gyoku output):"
%w[doc_one.xml doc_two_prefix.xml doc_conflict.xml doc_duplicate.xml].each do |name|
  path = File.join(IntakeDelivery::OUT_DIR, name)
  puts "  - #{path} (#{File.size(path)} bytes)"
end
puts
puts "Manifests (queryable by node path and source version):"
Dir[File.join(IntakeDelivery::OUT_DIR, "manifest*.json")].sort.each do |path|
  puts "  - #{path}"
end
puts
puts "Published rows per delivery:"
{
  "document-one (two contracts)" => results[:document_one_result],
  "document-two (prefix swap)" => results[:document_two_result],
  "conflict contract" => results[:conflict_result],
  "duplicate rejected" => results[:duplicate_rejected_result],
  "duplicate approved" => results[:duplicate_approved_result]
}.each do |label, result|
  puts "  #{label}: #{JSON.generate(result.records)}"
end

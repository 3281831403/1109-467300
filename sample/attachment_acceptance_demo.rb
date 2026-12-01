#!/usr/bin/env ruby
# frozen_string_literal: true

# Offline walkthrough of the single-attachment acceptance ledger.  It builds
# the ABCDEF / `QUJD` CRLF `REVG` FETCH batch as raw IMAP response text,
# parses every packet with Net::IMAP's own ResponseParser, and prints the
# decoded-offset coverage record, the C-vs-X conflict with both response
# positions, the storable fragments, and the UIDVALIDITY scope isolation.
#
# Run with:  bundle exec ruby sample/attachment_acceptance_demo.rb

require_relative "../lib/net/imap"

include Net::IMAP::AttachmentAcceptance

result = Scenario.run
ledger = result[:ledger]

puts TextReport.render_all(ledger)
puts

json_path = File.expand_path("../tmp/attachment_acceptance_coverage.json", __dir__)
require "fileutils"
FileUtils.mkdir_p(File.dirname(json_path))
File.write(json_path, JSON.pretty_generate(ledger.to_h))
puts "JSON coverage record written to #{json_path}"

stage = ->(name, report) do
  puts "\n=== stage: #{name} ==="
  report.offsets.each do |entry|
    detail =
      case entry.status
      when :verified then "#{entry.offset}: verified #{entry.value.chr} (0x#{entry.value.to_s(16)})"
      when :conflict then "#{entry.offset}: CONFLICT #{entry.candidates.map { |c| c.value.chr }.join(" vs ")}"
      else "#{entry.offset}: missing"
      end
    puts "  #{detail}"
  end
  puts "  fragments: #{report.fragments.map { |f| "#{f.start_offset}..#{f.end_offset}=#{f.data.inspect}" }.join(", ")}"
end

stage.call("after body QUJ + D\\r\\n (first quantum stitched)", result[:stages][1][:report])
stage.call("after BINARY CDE + BINARY.SIZE=6", result[:stages][2][:report])
stage.call("after overlapping BINARY XDE (conflict)", result[:stages][3][:report])

#!/usr/bin/env ruby
# encoding: utf-8
# frozen_string_literal: true

$LOAD_PATH.unshift(File.expand_path("../lib", __dir__))

require "csv"

root = ARGV[0]
unless root
  warn "usage: gsb_ledger_console.rb <ledger-root> [sealed-version]"
  exit 2
end

version = ARGV[1]&.to_i
console = CSV::Ledger::Console.new(root)

begin
  snapshot = console.open(version: version)
rescue CSV::Ledger::Error => error
  warn "console only reads sealed versions: #{error.message}"
  exit 1
end

warn "sealed version v#{snapshot.version} (#{snapshot.path})"

output = CSV.generate do |csv|
  csv << snapshot.header
  snapshot.rows.each { |row| csv << row }
end
print output

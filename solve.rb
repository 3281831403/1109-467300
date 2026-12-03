#!/usr/bin/env ruby
# frozen_string_literal: true

# Convenience entry point for the GSB1109 syndication fetch-schedule solver.
#
# Examples:
#   ruby solve.rb --selftest
#   ruby solve.rb --feeds /path/to/old-disk/feeds --workorder /path/to/workorder.json --out result.json
#   ruby solve.rb --feed site.rdf --query-at 2025-02-28T12:00:00Z \
#       --ban 2025-02-28T12:00:00Z,2025-03-16T00:00:00Z
#
# The implementation lives in lib/gsb/ and reads syndication declarations
# through the bundled Ruby RSS library (rss/syndication, sy: fields).

lib_dir = File.expand_path("lib", __dir__)
$LOAD_PATH.unshift(lib_dir) unless $LOAD_PATH.include?(lib_dir)

require "gsb/schedule_batch"

exit GSB::ScheduleBatch.cli(ARGV)

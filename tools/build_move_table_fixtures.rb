#!/usr/bin/env ruby
# frozen_string_literal: true

# Regenerates the checked-in canonical MoveTable scenario workbook.
# Usage: bundle exec ruby tools/build_move_table_fixtures.rb
require_relative '../spec/support/move_table_fixture_builder'

root = File.expand_path('..', __dir__)
output = File.join(root, 'spec', 'fixtures', 'move_table', 'transfer_batch.xlsx')
MoveTableCanonicalFixture.build(output)
puts "wrote #{output}"

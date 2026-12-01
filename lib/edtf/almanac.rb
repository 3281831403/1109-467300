require 'date'
require 'json'

require 'edtf'

require 'edtf/almanac/day_set'
require 'edtf/almanac/model'
require 'edtf/almanac/reader'
require 'edtf/almanac/solution'
require 'edtf/almanac/solver'
require 'edtf/almanac/result'

module EDTF

  # Settles the activation days recorded in EDTF almanac entries against a
  # set of overlapping counting windows.
  #
  # Bracketed EDTF sets ([...]) are choices: exactly one of their days
  # happened.  Braced EDTF lists ({...}) are inclusive: every day they list
  # happened.  Two bracketed records with the same order number are copies of
  # one original and must choose the same day.  Windows only count distinct
  # days; they never constrain where a choice may fall.
  #
  #   almanac = EDTF::Almanac::Settlement.new(
  #     records: [
  #       { order: 'A-17', edtf: '{2026-04-02,2026-04-03}' },
  #       { order: 'B-04', edtf: '[2026-04-01,2026-04-04,2026-04-05]' },
  #       { order: 'B-04', edtf: '[2026-04-01,2026-04-04]' }
  #     ],
  #     windows: [
  #       { name: 'first',  edtf: '2026-04-01/2026-04-03', expected: 3 },
  #       { name: 'second', edtf: '2026-04-03/2026-04-05', expected: 2 }
  #     ]
  #   )
  #
  #   almanac.settle.consistent?   #-> false
  #
  # See Settlement for the accepted input forms.
  module Almanac
    class << self

      # Convention wrapper around Settlement#settle:
      #
      #   records: [{ order: 'B-04', edtf: '[2026-04-01,2026-04-04]' }, ...]
      #   windows: [{ name: 'first', edtf: '2026-04-01/2026-04-03',
      #               expected: 3 }, ...]
      #
      # Bracketed records are choices, braced records are inclusive, and a
      # bare interval (2026-04-01/2026-04-05) is one choice over the range
      # read from the real EDTF.  Pass expected: [3, 2] to supply the counts
      # separately.
      def settle(records:, windows:, expected: nil)
        Settlement.new(records: records, windows: windows).settle(expected)
      end

      # Reads a settlement request from a JSON document:
      #
      #   {
      #     "records": [
      #       { "order": "B-04", "edtf": "[2026-04-01,2026-04-04]",
      #         "source": "book 2" }
      #     ],
      #     "windows": [
      #       { "name": "first", "edtf": "2026-04-01/2026-04-03",
      #         "expected": 3 }
      #     ]
      #   }
      #
      # "count" is accepted in place of "expected", and "expected" as a
      # top-level array in window order.
      def from_json(document)
        data = JSON.parse(document)
        windows = data.fetch('windows').each_with_index.map do |entry, index|
          {
            name: entry['name'] || "window #{index + 1}",
            edtf: entry['edtf'] || entry['range'],
            expected: entry.key?('expected') ? entry['expected'] : entry['count']
          }
        end

        Settlement.new(
          records: data.fetch('records'),
          windows: windows,
          expected: data['expected']
        )
      end
    end

    # A local settlement request.
    class Settlement
      attr_reader :records, :windows, :warnings

      # records: hashes with :edtf and optional :order, :source, or EDTF
      #          strings (orders can then still be passed as :orders).
      # windows: hashes with :edtf (or :range), :name and optional :expected,
      #          or [name, edtf, expected] arrays.
      def initialize(records:, windows:, counts: nil, expected: nil)
        @warnings = []

        unless records.is_a?(Array) && !records.empty?
          raise ArgumentError, 'records must be a non-empty array'
        end

        @records = build_records(records)
        @windows = build_windows(windows, counts || expected)
        check_order_copies
      end

      # Returns a Success or a Failure.  Counts may also be supplied here as
      # an array in the same order as the windows, or as one argument each.
      def settle(expected = nil, *rest)
        expected = [expected, *rest] unless rest.empty?
        windows = with_expected(expected)
        solver = Solver.new(@records, windows)

        Success.new(solver.solve, warnings: @warnings)
      rescue Inconsistent => error
        Failure.new(error.explanation)
      end

      # Same as settle, but raises Inconsistent instead of returning a
      # Failure.
      def settle!(expected = nil, *rest)
        expected = [expected, *rest] unless rest.empty?
        windows = with_expected(expected)
        Success.new(
          Solver.new(@records, windows).solve,
          warnings: @warnings
        )
      end

      def to_h(expected = nil)
        settle(expected).to_h
      end

      private

      def build_records(records)
        records.each_with_index.map do |entry, index|
          hash = entry.is_a?(Hash) ? entry.transform_keys(&:to_sym) : { edtf: entry }
          Reader.record(
            hash.fetch(:edtf),
            index: index + 1,
            order: hash[:order],
            source: hash[:source]
          )
        end
      end

      def build_windows(windows, counts)
        unless windows.is_a?(Array) && !windows.empty?
          raise ArgumentError, 'windows must be a non-empty array'
        end

        counts = Array(counts) if counts && !counts.is_a?(Array)
        if counts && counts.length != windows.length
          raise ArgumentError,
            "expected #{windows.length} counts, got #{counts.length}"
        end

        windows.each_with_index.map do |entry, index|
          hash =
            case entry
            when Array
              { name: entry[0], edtf: entry[1], expected: entry[2] }
            when Hash
              entry.transform_keys(&:to_sym)
            else
              { edtf: entry }
            end

          count = hash.key?(:expected) ? hash[:expected] : hash[:count]
          count = counts[index] if count.nil? && counts
          count = Integer(count) unless count.nil?
          check_count!(count)

          Reader.window(
            hash[:name] || "window #{index + 1}",
            hash[:edtf] || hash[:range],
            expected: count
          )
        end
      end

      def with_expected(expected)
        return @windows unless expected

        counts = expected.is_a?(Array) ? expected : Array(expected)
        unless counts.length == @windows.length
          raise ArgumentError,
            "expected #{@windows.length} counts, got #{counts.length}"
        end

        @windows.each_with_index.map do |window, index|
          count = Integer(counts[index])
          check_count!(count)
          window.dup.tap { |copy| copy.expected = count }
        end
      end

      def check_count!(count)
        return if count.nil? || count >= 0

        raise ArgumentError, "expected count must not be negative: #{count}"
      end

      # A repeated order number on bracketed records is one original.  A
      # repeated number on braced records is harmless (the days are fixed);
      # mixing the two is reported because the choice is still underdefined.
      def check_order_copies
        groups = @records.select(&:order).group_by(&:order)
        groups.each do |order, group|
          next if group.length < 2

          choices = group.select(&:choice?)
          next if choices.empty?

          if choices.length < group.length
            @warnings << "order #{order} has both bracketed and braced records;" \
              ' its bracketed records are one choice and its braced records ' \
              'stay fixed'
          end
        end
      end
    end

  end
end

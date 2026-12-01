# frozen_string_literal: true

require_relative "cell_ref"
require_relative "exact_value"

module Rover
  module Errata
    # One filled line on a sample sheet (样单/样窗).
    #
    # A difference line records that +reading+ minus +baseline+ was filled as
    # +reported+ (the value printed on the original sheet). The cell refs carry
    # the provenance back to the original shards. An absolute line records a
    # single selected reading.
    class Entry
      attr_reader :id, :window, :kind, :reading, :baseline, :reported, :sequence

      def initialize(id: nil, kind: :difference, reading: nil, baseline: nil, reported: nil,
                     delta: nil, value: nil, window: nil, sequence: nil)
        @id = id&.to_s
        @kind = kind.to_sym
        @window = window
        @sequence = sequence
        if @kind == :absolute
          @reading = CellRef.coerce(reading || value)
          @baseline = nil
          @reported = reported || value
        else
          @kind = :difference
          @reading = CellRef.coerce(reading)
          @baseline = CellRef.coerce(baseline)
          @reported = reported.nil? ? delta : reported
        end
        # Not frozen: SampleWindow#add wires the back-reference to the window.
      end

      def difference?
        @kind == :difference
      end

      def absolute?
        @kind == :absolute
      end

      # Exact rational form of the originally filled difference, when numeric.
      def reported_exact
        return nil if @reported.nil?
        Exact.rational(@reported)
      rescue Exact::NonFiniteValue, Exact::NullValue, ArgumentError
        nil
      end

      def tag
        {window: @window&.id, entry: @id}.compact
      end

      def to_h
        {
          id: @id,
          kind: @kind,
          reading: @reading&.to_h,
          baseline: @baseline&.to_h,
          reported: @reported
        }
      end
    end

    # A sample window (样窗) is one value sheet in the consolidated volume.
    # Windows keep their merge order; overlapping selection of the same
    # original cell across windows is resolved by {ConsolidatedVolume}.
    class SampleWindow
      attr_reader :id, :entries, :merge_order

      def initialize(id, entries: [], merge_order: nil)
        @id = id.to_s
        @entries = []
        @merge_order = merge_order
        entries.each { |entry| add(entry) }
      end

      def merge_order=(order)
        @merge_order = order
      end

      def add(entry)
        entry =
          case entry
          when Entry
            entry
          when Hash
            Entry.new(**hash_to_entry_args(entry, self))
          else
            raise ArgumentError, "Cannot add #{entry.class} to SampleWindow"
          end
        entry.instance_variable_set(:@window, self) unless entry.window
        @entries << entry
        entry
      end
      alias << add

      def entry(id)
        @entries.find { |e| e.id == id.to_s }
      end

      def difference_entries
        @entries.select(&:difference?)
      end

      def cell_refs
        @entries.flat_map { |e| [e.reading, e.baseline] }.compact
      end

      def to_h
        {id: @id, merge_order: @merge_order, entries: @entries.map(&:to_h)}
      end

      private

      def hash_to_entry_args(hash, window)
        h = hash.transform_keys(&:to_sym)
        args = {
          id: h[:id] || h[:entry_id] || h[:line],
          kind: h[:kind] || h[:type] || :difference,
          reading: h[:reading] || h[:cell] || h[:value_ref],
          baseline: h[:baseline] || h[:anchor] || h[:base],
          reported: h[:reported] || h[:filled],
          delta: h[:delta] || h[:difference] || h[:diff],
          value: h[:value],
          window: window
        }
        args.compact
      end
    end
  end
end

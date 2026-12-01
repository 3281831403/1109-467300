# frozen_string_literal: true

require "set"

require_relative "cell_ref"
require_relative "exact_value"
require_relative "shard"
require_relative "window"
require_relative "work_order"
require_relative "issue"
require_relative "result"
require_relative "solver"
require_relative "archive"

module Rover
  module Errata
    # A selection occurrence: one original cell chosen by one window line in
    # one role (+:reading+ or +:baseline+). The same {CellRef} can occur many
    # times; occurrences preserve every selection's provenance while the
    # reconciler treats the ref as a single writable cell.
    Occurrence = Struct.new(:ref, :window_id, :entry_id, :role, :merge_order, :sequence, keyword_init: true)

    # The consolidated volume (合卷): registered original shards plus the
    # ordered sample windows merged from several value sheets.
    class ConsolidatedVolume
      attr_reader :shards, :windows

      def initialize(shards: nil, windows: [])
        @shards = {}
        @windows = []
        @occurrences = nil
        add_shards(shards)
        Array(windows).each { |window| add_window(window) }
      end

      # Register one shard. Accepts a {Shard}, a +{id => Shard/DataFrame}+
      # hash, an array of shards, or a hash spec +{id:, frame:/table:, types:}+.
      def add_shards(spec)
        return if spec.nil?
        case spec
        when Shard
          register_shard(spec)
        when Hash
          spec.each do |id, value|
            if value.is_a?(Shard)
              register_shard(value)
            elsif value.is_a?(Rover::DataFrame)
              register_shard(Shard.new(id, value))
            elsif value.is_a?(Hash)
              register_shard(build_shard_from_spec(id, value))
            else
              raise ArgumentError, "Cannot register shard #{id.inspect} from #{value.class}"
            end
          end
        when Array
          spec.each { |shard| add_shards(shard) }
        else
          raise ArgumentError, "Cannot add shards from #{spec.class}"
        end
        self
      end

      def add_shard(shard)
        register_shard(Shard.coerce(shard))
        self
      end

      def shard(id)
        @shards[id.to_s]
      end

      def shard!(id)
        shard = shard(id)
        raise ErrataError, "Unknown shard #{id.inspect}; registered: #{@shards.keys.inspect}" unless shard
        shard
      end

      # Add a window, preserving merge order. Accepts a {SampleWindow} or a
      # hash +{id:, entries: [...]}+.
      def add_window(window)
        sample_window =
          case window
          when SampleWindow
            window
          when Hash
            SampleWindow.new(
              window[:id] || window["id"],
              entries: window[:entries] || window["entries"] || [],
              merge_order: window[:merge_order] || window["merge_order"]
            )
          else
            raise ArgumentError, "Cannot add #{window.class} as a window"
          end
        # Merge order is the append position inside this consolidated volume,
        # so merging volumes never leaves duplicate/stale order indices.
        sample_window.merge_order = @windows.size
        @windows << sample_window
        @occurrences = nil
        sample_window
      end
      alias << add_window

      # Merge another volume's windows (and any unknown shards) after this
      # volume's current windows. Merge order is preserved and recorded.
      def merge(other)
        other.shards.each_value do |shard|
          register_shard(shard) unless @shards.key?(shard.id)
        end
        other.windows.each { |window| add_window(window) }
        self
      end
      alias concat merge

      def window(id)
        @windows.find { |w| w.id == id.to_s }
      end

      def window!(id)
        window = window(id)
        raise ErrataError, "Unknown window #{id.inspect}" unless window
        window
      end

      def entry(window_id, entry_id)
        window!(window_id).entry(entry_id)
      end

      # All selection occurrences in merge/entry order.
      def occurrences
        return @occurrences if @occurrences
        list = []
        sequence = 0
        @windows.each do |window|
          window.entries.each do |entry|
            if entry.reading
              list << Occurrence.new(
                ref: entry.reading, window_id: window.id, entry_id: entry.id,
                role: :reading, merge_order: window.merge_order, sequence: sequence
              )
              sequence += 1
            end
            if entry.baseline
              list << Occurrence.new(
                ref: entry.baseline, window_id: window.id, entry_id: entry.id,
                role: :baseline, merge_order: window.merge_order, sequence: sequence
              )
              sequence += 1
            end
          end
        end
        @occurrences = list
      end

      # Occurrences of one original cell across the merged windows.
      def occurrences_of(ref)
        target = CellRef.coerce(ref)
        occurrences.select { |occurrence| occurrence.ref == target }
      end

      # Cell refs selected by more than one window/line (overlapping selection).
      def overlapping_refs
        occurrences.group_by(&:ref).select { |_ref, occs| occs.size > 1 }.keys
      end

      def distinct_refs
        occurrences.map(&:ref).uniq
      end

      # Sparse provenance archive (types + every selection source, no table copy).
      def archive
        ArchiveManifest.new(self)
      end

      # The merged selection as a Rover data frame whose row order is the merge
      # order. This is the Rover-side view of the combined sample; it never
      # replaces the original shard tables.
      def to_data_frame
        rows = occurrences.map do |occurrence|
          shard = @shards[occurrence.ref.shard]
          reading = shard&.read(occurrence.ref)
          {
            merge_order: occurrence.merge_order,
            sequence: occurrence.sequence,
            window_id: occurrence.window_id,
            entry_id: occurrence.entry_id,
            role: occurrence.role.to_s,
            shard_id: occurrence.ref.shard,
            column: occurrence.ref.column,
            row: occurrence.ref.row,
            declared_type: reading&.type&.to_s,
            value: reading&.raw
          }
        end
        Rover::DataFrame.new(rows, types: {"value" => :object})
      end

      # Reconcile a work order without mutating anything.
      def reconcile(order)
        Reconciler.new(self, order).run
      end
      alias reconcile_errata reconcile
      alias run_errata reconcile

      # Reconcile and, only when the whole order is signable, apply the plan to
      # the real shard frames. Returns the result either way.
      def apply_errata(order)
        result = reconcile(order)
        result.apply! if result.accepted?
        result
      end

      # Recompute the exact difference of every line in +window_id+ from the
      # current real shard cells. Returns a hash keyed by entry id (or
      # +entry_<index>+ for anonymous lines) with Integer/Rational deltas.
      def recompute_window(window_id)
        sample_window = window!(window_id)
        result = {}
        sample_window.difference_entries.each_with_index do |entry, index|
          key = entry.id || "entry_#{index}"
          result[key] = exact_difference(entry.reading, entry.baseline)
        end
        result
      end

      def recompute_all
        @windows.each_with_object({}) do |window, hash|
          hash[window.id] = recompute_window(window.id)
        end
      end

      # Verify every directive of +result+ against the reopened shard cells.
      # Returns an array of {Issue}-like mismatches (empty when all hold).
      def verify_result(result)
        mismatches = []
        result.order.corrections.each do |correction|
          correction = correction.resolved(self) if correction.is_a?(LineDifferenceCorrection)
          case correction
          when DifferenceCorrection
            actual = exact_difference(correction.left, correction.right)
            expected = normalize_exact(correction.exact_delta)
            if actual != expected
              mismatches << Issue.new(
                :verification_failed,
                "After write-back #{correction.left} - #{correction.right} = #{actual.inspect}, " \
                "expected approved #{expected.inspect}",
                windows: correction.window ? [correction.window] : [],
                cells: [correction.left, correction.right],
                details: {actual: actual.to_s, expected: expected.to_s}
              )
            end
          when AbsoluteCorrection
            actual = read_exact(correction.cell)
            expected = correction.exact_value
            if actual != expected
              mismatches << Issue.new(
                :verification_failed,
                "After write-back #{correction.cell} = #{actual.inspect}, expected #{expected.inspect}",
                windows: correction.window ? [correction.window] : [],
                cells: [correction.cell],
                details: {actual: actual&.to_s, expected: expected.to_s}
              )
            end
          end
        end
        mismatches
      end

      def read_exact(ref)
        shard!(ref.shard).read(ref).exact
      end

      def exact_difference(left_ref, right_ref)
        left = shard!(left_ref.shard).read(left_ref)
        right = shard!(right_ref.shard).read(right_ref)
        unless left.numeric? && right.numeric?
          raise ErrataError,
                "Cannot compute exact difference for #{left_ref} - #{right_ref}: " \
                "states #{left.state}/#{right.state}"
        end
        normalize_exact(left.exact - right.exact)
      end

      def normalize_exact(rational)
        rational.denominator == 1 ? rational.numerator : rational
      end

      private

      def register_shard(shard)
        @shards[shard.id] = shard
      end

      def build_shard_from_spec(id, spec)
        table = spec[:table] || spec["table"] || spec[:columns] || spec["columns"]
        frame = spec[:frame] || spec["frame"] || spec[:data_frame]
        types = spec[:types] || spec["types"]
        if frame
          Shard.new(id, frame, types: types)
        elsif table
          Shard.from_table(id, table, types: types)
        else
          raise ArgumentError, "Shard spec for #{id.inspect} needs :frame or :table"
        end
      end
    end
  end
end

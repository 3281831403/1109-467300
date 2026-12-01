# frozen_string_literal: true

require_relative "cell_ref"
require_relative "exact_value"

module Rover
  module Errata
    # One directive in a work order (工单): either an explicit absolute value
    # for one original cell, or an exact difference between two original cells
    # (+left - right = delta+). A directive may be tied to the sample window
    # line it amends or re-signs, which is used for traceable rejection reports.
    class Correction
      attr_reader :kind, :window, :entry_id, :index

      def initialize(kind:, window: nil, entry: nil, entry_id: nil, index: nil)
        @kind = kind.to_sym
        @window = window&.to_s
        @entry_id = (entry || entry_id)&.to_s
        @index = index
      end

      def absolute?
        @kind == :absolute
      end

      def difference?
        @kind == :difference
      end

      def tags
        {window: @window, entry: @entry_id}.compact
      end

      def self.coerce(spec, index: nil)
        return spec if spec.is_a?(Correction)

        hash =
          case spec
          when Hash
            spec.transform_keys { |k| k.to_sym }
          else
            raise ArgumentError, "Cannot coerce #{spec.class} into Correction"
          end

        kind = (hash[:kind] || hash[:type] ||
                (hash.key?(:delta) || hash.key?(:diff) || hash.key?(:difference) ? :difference : :absolute)).to_sym
        window = hash[:window] || hash[:window_id] || hash[:sheet]
        entry = hash[:entry] || hash[:entry_id] || hash[:line] || hash[:line_id]
        common = {window: window, entry: entry, index: index}

        case kind
        when :absolute, :abs, :set, :value
          cell = hash[:cell] || hash[:target] || hash[:reading]
          value = hash[:value] || hash[:absolute] || hash[:target_value]
          raise ArgumentError, "Absolute correction needs :cell and :value: #{hash.inspect}" if cell.nil? || value.nil?
          AbsoluteCorrection.new(cell: CellRef.coerce(cell), value: value, **common)
        when :difference, :diff, :delta
          left = hash[:left] || hash[:reading] || hash[:a] || hash[:cell_left]
          right = hash[:right] || hash[:baseline] || hash[:base] || hash[:b] || hash[:cell_right]
          delta = hash[:delta] || hash[:diff] || hash[:difference] || hash[:value]
          if left.nil? || right.nil?
            # Line-reference form: the volume resolves window/entry to cells.
            raise ArgumentError, "Difference correction needs window+entry or left+right: #{hash.inspect}" if window.nil? || entry.nil?
            LineDifferenceCorrection.new(delta: delta, **common)
          else
            raise ArgumentError, "Difference correction needs :delta: #{hash.inspect}" if delta.nil?
            DifferenceCorrection.new(
              left: CellRef.coerce(left), right: CellRef.coerce(right),
              delta: delta, **common
            )
          end
        else
          raise ArgumentError, "Unknown correction kind #{kind.inspect}"
        end
      end
    end

    # Explicit absolute target: +cell+ must hold +value+ exactly after reopen.
    class AbsoluteCorrection < Correction
      attr_reader :cell, :value

      def initialize(cell:, value:, **kwargs)
        super(kind: :absolute, **kwargs)
        @cell = cell
        @value = value
      end

      def exact_value
        Exact.rational(@value)
      rescue Exact::NonFiniteValue, Exact::NullValue, ArgumentError
        nil
      end

      def to_h
        {kind: :absolute, cell: @cell.to_h, value: @value, window: @window, entry: @entry_id}
      end
    end

    # Exact relation +left - right = delta+ between two original cells.
    class DifferenceCorrection < Correction
      attr_reader :left, :right, :delta

      def initialize(left:, right:, delta:, **kwargs)
        super(kind: :difference, **kwargs)
        @left = left
        @right = right
        @delta = delta
      end

      def exact_delta
        Exact.rational(@delta)
      rescue Exact::NonFiniteValue, Exact::NullValue, ArgumentError
        nil
      end

      def to_h
        {kind: :difference, left: @left.to_h, right: @right.to_h, delta: @delta,
         window: @window, entry: @entry_id}
      end
    end

    # A difference directive expressed only as "the line +entry+ of window
    # +window+ is approved/amended to +delta+"; endpoints are resolved from the
    # consolidated volume when reconciliation runs.
    class LineDifferenceCorrection < Correction
      attr_reader :delta

      def initialize(delta:, **kwargs)
        super(kind: :difference, **kwargs)
        @delta = delta
      end

      def exact_delta
        Exact.rational(@delta)
      rescue Exact::NonFiniteValue, Exact::NullValue, ArgumentError
        nil
      end

      def resolved(volume)
        window = volume.window(@window)
        raise ErrataError, "Unknown window #{@window.inspect}" unless window
        entry = window.entry(@entry_id)
        raise ErrataError, "Unknown entry #{@entry_id.inspect} in window #{@window}" unless entry
        DifferenceCorrection.new(
          left: entry.reading, right: entry.baseline, delta: @delta,
          window: @window, entry: @entry_id, index: @index
        )
      end

      def to_h
        {kind: :difference, window: @window, entry: @entry_id, delta: @delta}
      end
    end

    # The limited work order: selected cells, sealed (frozen) cells and the
    # corrections that must all hold inside one consolidated volume.
    class WorkOrder
      attr_reader :id, :selected, :sealed, :corrections, :metadata

      def initialize(id: nil, selected: [], sealed: [], corrections: [], metadata: {})
        @id = id&.to_s
        @selected = CellRef.coerce_list(selected)
        @sealed = CellRef.coerce_list(sealed)
        @corrections = corrections.each_with_index.map do |correction, index|
          Correction.coerce(correction, index: index)
        end
        @metadata = metadata || {}
        freeze
      end

      def self.coerce(spec)
        return spec if spec.is_a?(WorkOrder)
        return new if spec.nil?
        raise ArgumentError, "Cannot coerce #{spec.class} into WorkOrder" unless spec.is_a?(Hash)

        hash = spec.transform_keys { |k| k.to_sym }
        corrections =
          hash[:corrections] || hash[:errata] || hash[:directives] ||
          hash[:changes] || hash[:orders] || []
        sealed = hash[:sealed] || hash[:frozen] || hash[:locked] || []
        selected = hash[:selected] || hash[:cells] || hash[:selection] || []
        new(
          id: hash[:id] || hash[:work_order] || hash[:order_id],
          selected: selected,
          sealed: sealed,
          corrections: corrections,
          metadata: hash[:metadata] || {}
        )
      end

      # Fluent builders for programmatic use.
      def seal(*refs)
        @sealed.concat(CellRef.coerce_list(refs))
        self
      end

      def set_absolute(cell, value, window: nil, entry: nil)
        @corrections << AbsoluteCorrection.new(
          cell: CellRef.coerce(cell), value: value, window: window, entry: entry, index: @corrections.size
        )
        self
      end

      def set_difference(left, right, delta, window: nil, entry: nil)
        @corrections << DifferenceCorrection.new(
          left: CellRef.coerce(left), right: CellRef.coerce(right), delta: delta,
          window: window, entry: entry, index: @corrections.size
        )
        self
      end

      # Re-sign an existing sample-window line at an exact approved delta.
      def approve_line(window, entry, delta)
        @corrections << LineDifferenceCorrection.new(
          window: window, entry: entry, delta: delta, index: @corrections.size
        )
        self
      end
    end
  end
end

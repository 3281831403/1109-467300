# frozen_string_literal: true

module Rover
  module Errata
    class ErrataError < StandardError; end
    # Short alias used by the result/apply path.
    Error = ErrataError

    # Deep-convert exact Rational values to canonical strings so result hashes
    # serialize cleanly (e.g. JSON) without losing exactness.
    module SanitizesExact
      def sanitize(value)
        case value
        when Rational
          value.to_s
        when Hash
          value.each_with_object({}) { |(k, v), h| h[k] = sanitize(v) }
        when Array
          value.map { |v| sanitize(v) }
        else
          value
        end
      end
    end

    # A traceable reason why a correction cannot be signed in this volume.
    # Every issue names the involved sample windows and original cells so the
    # whole batch can be returned without touching any shard first.
    class Issue
      include SanitizesExact

      attr_reader :code, :message, :windows, :cells, :details

      def initialize(code, message, windows: [], cells: [], details: {})
        @code = code.to_sym
        @message = message
        @windows = Array(windows).map(&:to_s).uniq
        @cells = CellRef.coerce_list(cells)
        @details = details
        freeze
      end

      def to_h
        {
          code: @code,
          message: @message,
          windows: @windows,
          cells: @cells.map(&:to_h),
          details: sanitize(@details)
        }
      end

      def inspect
        "#<Rover::Errata::Issue #{@code} #{@message} windows=#{@windows.inspect} cells=#{@cells.map(&:to_s).inspect}>"
      end
    end

    # An under-anchored segment (connected part of the correction graph) for
    # which several legal original values satisfy every equation. Such a
    # segment is listed for verification instead of guessing a write-back.
    class PendingSegment
      include SanitizesExact

      attr_reader :id, :reason, :cells, :windows, :equations, :candidate_assignments, :details

      def initialize(id:, reason:, cells:, windows: [], equations: [], candidate_assignments: [], details: {})
        @id = id.to_s
        @reason = reason.to_sym
        @cells = CellRef.coerce_list(cells)
        @windows = Array(windows).map(&:to_s).uniq
        @equations = equations
        @candidate_assignments = candidate_assignments
        @details = details
        freeze
      end

      def to_h
        {
          id: @id,
          reason: @reason,
          cells: @cells.map(&:to_h),
          windows: @windows,
          equations: @equations,
          candidate_assignments: @candidate_assignments.map do |assignment|
            assignment.each_with_object({}) do |(ref, value), hash|
              key = ref.is_a?(CellRef) ? ref.to_s : ref.to_s
              hash[key] = value.is_a?(Rational) ? value.to_s : value
            end
          end,
          details: sanitize(@details)
        }
      end
    end

    # One validated write-back: a single original cell whose exact solved value
    # differs from its current value and is representable in its declared type.
    class Write
      attr_reader :ref, :value, :old_value, :type

      def initialize(ref:, value:, old_value:, type:)
        @ref = ref
        @value = value # Rational exact target
        @old_value = old_value # Rational exact current value (or nil)
        @type = type
        freeze
      end

      def changed?
        @old_value.nil? || @old_value != @value
      end

      def to_h
        {
          cell: @ref.to_h,
          type: @type,
          old_exact: @old_value&.to_s,
          new_exact: @value.to_s,
          new_value: Exact.encode(@type, @value)
        }
      end
    end
  end
end

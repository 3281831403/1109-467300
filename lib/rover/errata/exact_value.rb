# frozen_string_literal: true

module Rover
  module Errata
    # Exact value semantics for errata reconciliation.
    #
    # Differences are computed on the *true* values of the stored readings:
    # integers (uint64 / signed) stay exact integers and a float64 cell is
    # decoded to the exact rational represented by its IEEE bits. Ruby/Numo
    # floating point rounding is never used to decide whether a correction
    # holds.
    module Exact
      INTEGER_TYPE_RANGES = {
        uint8:  [0, (1 << 8) - 1].freeze,
        uint16: [0, (1 << 16) - 1].freeze,
        uint32: [0, (1 << 32) - 1].freeze,
        uint64: [0, (1 << 64) - 1].freeze,
        int8:   [-(1 << 7), (1 << 7) - 1].freeze,
        int16:  [-(1 << 15), (1 << 15) - 1].freeze,
        int32:  [-(1 << 31), (1 << 31) - 1].freeze,
        int64:  [-(1 << 63), (1 << 63) - 1].freeze
      }.freeze

      INTEGER_TYPES = INTEGER_TYPE_RANGES.keys.freeze

      class NonFiniteValue < ArgumentError; end
      class NullValue < ArgumentError; end

      module_function

      # Convert a numeric reading/directive to an exact +Rational+.
      def rational(value)
        case value
        when Rational
          value
        when Integer
          Rational(value)
        when Float
          raise NonFiniteValue, "NaN/Infinity has no exact true value" unless value.finite?
          value.to_r
        when Numeric
          Rational(value)
        when nil
          raise NullValue, "nil has no numeric value"
        else
          raise ArgumentError, "Cannot interpret #{value.class} as an exact numeric value"
        end
      end

      def finite_numeric?(value)
        case value
        when Integer, Rational
          true
        when Float
          value.finite?
        when Numeric
          true
        else
          false
        end
      end

      # True when +rational+ can be stored in a cell declared as +type+ without
      # changing its exact true value. This is the gate that prevents a float
      # shard from "accepting" a value such as 2**63 + 2 by silently rounding
      # it to 2**63.
      def representable?(type, rational)
        return true if type.nil?
        type = type.to_sym
        return true if type == :object || type == :string
        if INTEGER_TYPE_RANGES.key?(type)
          return false unless rational.denominator == 1
          low, high = INTEGER_TYPE_RANGES[type]
          integer = rational.numerator
          integer >= low && integer <= high
        elsif type == :float64 || type == :float
          float_exact?(rational, 64)
        elsif type == :float32
          float_exact?(rational, 32)
        elsif type == :bool
          rational.denominator == 1 && (rational.numerator == 0 || rational.numerator == 1)
        else
          # Unknown declared type: do not block on assumption; the write path
          # still re-reads the real cell and verifies the round trip.
          true
        end
      end

      # The Ruby value handed to a Rover/Numo vector assignment for a value
      # already known to be exactly representable in +type+.
      def encode(type, rational)
        type = type.to_sym
        if INTEGER_TYPE_RANGES.key?(type) || type == :bool
          rational.numerator
        elsif type == :float32
          [rational.to_f].pack("e").unpack1("e")
        elsif type == :float64 || type == :float
          rational.to_f
        elsif rational.denominator == 1
          rational.numerator
        else
          rational
        end
      end

      # Human readable description of the value a typed cell would actually
      # hold after encoding +rational+ (used in rejection details).
      def encoded_preview(type, rational)
        type = type.to_sym
        if type == :float64 || type == :float
          f = rational.to_f
          {encoded: f, exact_rational: f.finite? ? f.to_r : nil}
        elsif type == :float32
          f = [rational.to_f].pack("e").unpack1("e")
          {encoded: f, exact_rational: f.respond_to?(:to_r) ? f.to_r : nil}
        else
          {encoded: encode(type, rational)}
        end
      end

      def float_exact?(rational, bits)
        return false unless rational.is_a?(Rational)
        if bits == 64
          f = rational.to_f
          return false unless f.finite?
          f.to_r == rational
        else
          f = [rational.to_f].pack("e").unpack1("e")
          return false unless f.finite?
          f.to_r == rational
        end
      end
    end
  end
end

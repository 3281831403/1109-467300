# frozen_string_literal: true

module RDF
  module Reconciliation
    ##
    # Raised when a quantity term cannot be mapped to the exact common basis.
    class UnsupportedQuantityType < ArgumentError; end

    ##
    # Raised when a numeric lexical form is not a valid finite quantity.
    class InvalidQuantityLexical < ArgumentError; end

    ##
    # Exact common value key for quantity literals.
    #
    # Billing merges readings by quantity value, but `RDF::Literal`'s ordinary
    # numeric comparison is not an acceptable basis: `RDF::Literal::Decimal`
    # compares against doubles through `Float`, so a fixed-point value such as
    # `9007199254740993` can be collapsed with the double whose exact binary
    # value is `9007199254740992`.
    #
    # This key implements the mandated口径 (common basis):
    #
    # * `xsd:integer` and `xsd:decimal` (and XML Schema integer-derived types)
    #   are converted from their lexical representation to an exact `Rational`
    #   mathematical value.
    # * `xsd:double` / `xsd:float` are converted to the exact value of their
    #   binary floating-point representation (`Float#to_r`), never through the
    #   decimal text they were written with.
    # * `+0` and `-0` both normalize to `Rational(0, 1)` and therefore share
    #   one group.
    #
    # Finite values from any supported family that share one exact rational
    # key land in the same group. Non-finite doubles get deterministic special
    # keys (`:nan`, `:positive_infinity`, `:negative_infinity`).
    #
    # The original `RDF::Literal` term is never replaced by the key; callers
    # keep and display the original term alongside the key.
    class ValueKey
      NAN = :nan
      POSITIVE_INFINITY = :positive_infinity
      NEGATIVE_INFINITY = :negative_infinity

      EXACT_FAMILY_LOCAL_NAMES = %w[
        integer decimal long int short byte
        nonNegativeInteger positiveInteger
        nonPositiveInteger negativeInteger
        unsignedLong unsignedInt unsignedShort unsignedByte
      ].freeze

      BINARY_FAMILY_LOCAL_NAMES = %w[double float].freeze

      LEXICAL_DECIMAL = /\A[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?\z/.freeze

      ##
      # The normalized key: a `Rational` for finite values, or one of the
      # `NAN` / `POSITIVE_INFINITY` / `NEGATIVE_INFINITY` symbols.
      #
      # @return [Rational, Symbol]
      attr_reader :value

      def initialize(value)
        unless value.is_a?(Rational) ||
               [NAN, POSITIVE_INFINITY, NEGATIVE_INFINITY].include?(value)
          raise ArgumentError, "ValueKey requires a Rational or special symbol, got #{value.inspect}"
        end

        @value = value
        freeze
      end

      ##
      # Builds the exact key for an RDF literal.
      #
      # @param term [RDF::Literal]
      # @return [ValueKey]
      # @raise [UnsupportedQuantityType] if the datatype is not a quantity family
      # @raise [InvalidQuantityLexical] if the lexical form cannot be parsed
      def self.for_term(term)
        raise ArgumentError, "expected an RDF::Literal, got #{term.class}" unless term.is_a?(RDF::Literal)

        datatype = term.datatype
        local = datatype ? datatype.to_s.split(%r{[#/]}).last : nil

        if EXACT_FAMILY_LOCAL_NAMES.include?(local)
          new(exact_rational_from_lexical(term.value))
        elsif BINARY_FAMILY_LOCAL_NAMES.include?(local)
          new(binary_key(term, local))
        else
          raise UnsupportedQuantityType,
                "literal #{term.inspect} has unsupported quantity datatype #{datatype.inspect}"
        end
      end

      ##
      # Exact rational from an integer/decimal lexical representation. Exponent
      # notation is accepted because it denotes an exact decimal scale.
      #
      # @param lexical [String]
      # @return [Rational]
      def self.exact_rational_from_lexical(lexical)
        text = lexical.to_s.strip
        raise InvalidQuantityLexical, "invalid decimal lexical form #{lexical.inspect}" unless LEXICAL_DECIMAL.match?(text)

        negative = text.start_with?("-")
        text = text.sub(/\A[+-]/, "")

        mantissa, exponent_text = text.split(/[eE]/, 2)
        exponent = exponent_text ? exponent_text.to_i : 0

        integer_part, fractional_part = mantissa.split(".", 2)
        fractional_part ||= ""
        digits = (integer_part.to_s + fractional_part)
        digits = "0" if digits.empty?

        scale = fractional_part.length - exponent
        rational = if scale >= 0
                     Rational(digits.to_i, 10**scale)
                   else
                     Rational(digits.to_i * (10**(-scale)), 1)
                   end
        negative ? -rational : rational
      end

      def self.binary_key(term, local_name)
        float =
          if term.respond_to?(:to_f)
            term.to_f
          else
            Float(term.value)
          end

        float = round_to_binary32(float) if local_name == "float"

        return NAN if float.respond_to?(:nan?) && float.nan?
        return POSITIVE_INFINITY if float.infinite? == 1
        return NEGATIVE_INFINITY if float.infinite? == -1

        float.to_r
      rescue ArgumentError => e
        raise InvalidQuantityLexical, "invalid binary lexical form #{term.value.inspect}: #{e.message}"
      end

      def self.round_to_binary32(float)
        [float].pack("f").unpack1("f")
      rescue ArgumentError
        float
      end

      def finite?
        @value.is_a?(Rational)
      end

      def nan?
        @value == NAN
      end

      def infinite?
        [POSITIVE_INFINITY, NEGATIVE_INFINITY].include?(@value)
      end

      ##
      # Sorting rank so groups can be ordered deterministically.
      #
      # @return [Array]
      def sort_key
        case @value
        when NEGATIVE_INFINITY then [-2]
        when POSITIVE_INFINITY then [1]
        when NAN then [2]
        else [0, @value]
        end
      end

      def <=>(other)
        return nil unless other.is_a?(ValueKey)

        sort_key <=> other.sort_key
      end

      def ==(other)
        other.is_a?(ValueKey) && @value == other.value
      end
      alias eql? ==

      def hash
        @value.hash
      end

      ##
      # Human-readable exact label. Rational values that expand to a finite
      # decimal render in fixed-point form (bounded expansion); binary-exact
      # rationals that need a huge expansion render as their exact fraction.
      #
      # @return [String]
      def label
        return @value.to_s unless @value.is_a?(Rational)

        numerator = @value.numerator
        denominator = @value.denominator
        return numerator.to_s if denominator == 1

        digits_after_point = nil
        0.upto(24) do |scale|
          if (10**scale) % denominator == 0
            digits_after_point = scale
            break
          end
        end

        if digits_after_point
          scaled = numerator * (10**digits_after_point) / denominator
          sign = scaled.negative? ? "-" : ""
          digits = scaled.abs.to_s.rjust(digits_after_point + 1, "0")
          integer_part = digits[0...-digits_after_point]
          fraction_part = digits[-digits_after_point..].sub(/0+\z/, "")
          fraction_part.empty? ? "#{sign}#{integer_part}" : "#{sign}#{integer_part}.#{fraction_part}"
        else
          @value.to_s
        end
      end

      def to_s
        if @value.is_a?(Rational)
          label
        else
          @value.to_s
        end
      end

      def inspect
        "#<#{self.class} #{to_s}>"
      end
    end
  end
end

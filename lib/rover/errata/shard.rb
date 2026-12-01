# frozen_string_literal: true

require_relative "cell_ref"
require_relative "exact_value"

module Rover
  module Errata
    # The state of one original cell as read back from its shard.
    #
    # +state+ is one of:
    # * +:numeric+   - finite reading; {#exact} is its exact +Rational+
    # * +:null+      - original empty value (nil in an object column)
    # * +:nan+       - float NaN
    # * +:non_finite+- float +/-Infinity or other non-finite numeric
    # * +:non_numeric+ - a non-numeric stored value (e.g. string)
    CellReading = Struct.new(:ref, :state, :exact, :raw, :type, keyword_init: true) do
      def numeric?
        state == :numeric
      end

      def finite?
        numeric?
      end

      def null?
        state == :null
      end

      def nan?
        state == :nan
      end

      def problem_code
        case state
        when :null then :original_null
        when :nan then :nan_value
        when :non_finite then :non_finite_value
        when :non_numeric then :not_numeric_value
        end
      end
    end

    # One original shard: a real Rover data frame plus the declared column
    # types used when reopening cells. The frame is the single write-back
    # target; the errata archive never duplicates its tables.
    class Shard
      attr_reader :id, :frame, :declared_types

      def initialize(id, frame, types: nil)
        raise ArgumentError, "Shard requires a Rover::DataFrame, got #{frame.class}" unless frame.is_a?(Rover::DataFrame)
        @id = id.to_s
        @frame = frame
        @declared_types = normalize_types(types || frame.types)
        freeze
      end

      # Build a shard from a plain hash of columns (arrays) and optional types.
      def self.from_table(id, table, types: nil)
        frame = Rover::DataFrame.new(table.transform_keys(&:to_s), types: types&.transform_keys(&:to_s))
        new(id, frame, types: types)
      end

      def self.coerce(spec)
        return spec if spec.is_a?(Shard)
        if spec.is_a?(Rover::DataFrame)
          raise ArgumentError, "A Rover::DataFrame shard needs an id; use Shard.new(id, frame)"
        end
        raise ArgumentError, "Cannot coerce #{spec.class} into Shard"
      end

      def column?(column)
        @frame.include?(column.to_s)
      end

      def row_count
        @frame.size
      end

      def type_of(column)
        name = column.to_s
        (@declared_types[name] || @frame.types[name])&.to_sym
      end

      def cell(column, row)
        CellRef.new(@id, column, row)
      end

      # Read the real current value of +ref+ through the typed Rover vector.
      def read(ref)
        type = type_of(ref.column)
        vector = @frame[ref.column]
        raw = vector.to_a[ref.row]
        classify(ref, raw, type)
      end

      # Write an exact solved value back through the cell's declared type and
      # immediately reopen the real cell to prove the round trip preserves the
      # exact value. Raises {WritebackError} if the typed cell cannot hold it.
      def write_exact!(ref, rational)
        type = type_of(ref.column)
        unless Exact.representable?(type, rational)
          raise WritebackError, "#{ref} type #{type} cannot hold exact value #{rational.inspect}"
        end

        encoded = Exact.encode(type, rational)
        @frame[ref.column][ref.row] = encoded

        reread = read(ref)
        if reread.state != :numeric || reread.exact != rational
          raise WritebackError,
                "write-back verification failed for #{ref}: expected #{rational.inspect}, " \
                "reopened #{reread.state}=#{reread.raw.inspect} (#{reread.exact.inspect})"
        end
        reread
      end

      def to_h
        {id: @id, types: @declared_types.dup}
      end

      private

      def normalize_types(types)
        types.each_with_object({}) { |(k, v), h| h[k.to_s] = v.to_sym }
      end

      def classify(ref, raw, type)
        case raw
        when nil
          CellReading.new(ref: ref, state: :null, exact: nil, raw: nil, type: type)
        when Float
          state =
            if raw.nan? then :nan
            elsif raw.infinite? then :non_finite
            else :numeric
            end
          exact = state == :numeric ? raw.to_r : nil
          CellReading.new(ref: ref, state: state, exact: exact, raw: raw, type: type)
        when Integer, Rational
          CellReading.new(ref: ref, state: :numeric, exact: Exact.rational(raw), raw: raw, type: type)
        when true, false
          CellReading.new(ref: ref, state: :numeric, exact: Rational(raw ? 1 : 0), raw: raw, type: type)
        else
          CellReading.new(ref: ref, state: :non_numeric, exact: nil, raw: raw, type: type)
        end
      end
    end

    class WritebackError < StandardError; end
  end
end

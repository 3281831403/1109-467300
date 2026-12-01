# frozen_string_literal: true

module Rover
  module Errata
    # Identity of one real cell inside an original shard.
    #
    # A cell is identified by the triple +(shard id, column name, row index)+.
    # Two cells that happen to display the same value are still different
    # {CellRef}s whenever their coordinates differ. The same original cell may
    # be selected by many sample windows, but it stays one writable reading and
    # therefore produces at most one write-back.
    class CellRef
      attr_reader :shard, :column, :row

      def initialize(shard, column, row)
        @shard = normalize_name(shard, :shard)
        @column = normalize_name(column, :column)
        @row = Integer(row)
        raise ArgumentError, "cell row must be >= 0, got #{@row}" if @row.negative?
        freeze
      end

      def key
        [@shard, @column, @row].freeze
      end

      def ==(other)
        other.is_a?(CellRef) && key == other.key
      end
      alias eql? ==

      def hash
        key.hash
      end

      def to_a
        [@shard, @column, @row]
      end

      def to_h
        {shard: @shard, column: @column, row: @row}
      end

      def to_s
        "#{@shard}:#{@column}[#{@row}]"
      end

      def inspect
        "#<Rover::Errata::CellRef #{to_s}>"
      end

      # Coerce +value+ into a {CellRef}. Accepts a {CellRef}, a three element
      # array/string-like pair, or a hash with +shard/+shard_id+, +column/+col+
      # and +row/+index+ keys.
      def self.coerce(value)
        return value if value.is_a?(CellRef)

        case value
        when Array
          raise ArgumentError, "CellRef needs [shard, column, row], got #{value.inspect}" unless value.size == 3
          new(value[0], value[1], value[2])
        when Hash
          shard = value[:shard] || value["shard"] || value[:shard_id] || value["shard_id"]
          column = value[:column] || value["column"] || value[:col] || value["col"]
          row = value[:row] || value["row"] || value[:index] || value["index"]
          raise ArgumentError, "CellRef hash missing shard/column/row: #{value.inspect}" if shard.nil? || column.nil? || row.nil?
          new(shard, column, row)
        when String
          parse(value)
        else
          raise ArgumentError, "Cannot coerce #{value.class} into CellRef"
        end
      end

      def self.coerce_list(values)
        Array(values).map { |v| coerce(v) }
      end

      # Parses the canonical +shard:column[row]+ rendering produced by {#to_s}.
      def self.parse(string)
        match = /\A([^:]+):(.+)\[(\d+)\]\z/.match(string)
        raise ArgumentError, "Cannot parse CellRef: #{string.inspect}" unless match
        new(match[1], match[2], Integer(match[3]))
      end

      private

      def normalize_name(value, role)
        result = value.to_s
        raise ArgumentError, "#{role} must not be empty" if result.empty?
        result
      end
    end
  end
end

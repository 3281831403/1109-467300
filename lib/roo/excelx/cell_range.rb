# frozen_string_literal: true

require 'roo/utils'
require 'roo/excelx/coordinate'

module Roo
  class Excelx
    # Immutable rectangular range using 1-based row and column numbers.
    #
    # Geometry is arithmetic on the four bounds, so a range that spans thousands
    # of columns and rows never needs every coordinate materialized into a Hash.
    class CellRange
      attr_reader :first_row, :last_row, :first_column, :last_column

      def initialize(first_row, last_row, first_column, last_column)
        @first_row = [first_row, last_row].min
        @last_row = [first_row, last_row].max
        @first_column = [first_column, last_column].min
        @last_column = [first_column, last_column].max
        freeze
      end

      # Parses an A1-style reference such as "A1", "A1:C3" or "$B$2:$D$5".
      def self.parse(reference)
        normalized = reference.to_s.delete('$')
        ends = normalized.split(':', 2)
        start_coordinate = Roo::Utils.extract_coordinate(ends[0])
        if ends.size == 1
          new(start_coordinate.row, start_coordinate.row,
              start_coordinate.column, start_coordinate.column)
        else
          end_coordinate = Roo::Utils.extract_coordinate(ends[1])
          new(start_coordinate.row, end_coordinate.row,
              start_coordinate.column, end_coordinate.column)
        end
      end

      def single_cell?
        first_row == last_row && first_column == last_column
      end

      def row_count
        last_row - first_row + 1
      end

      def column_count
        last_column - first_column + 1
      end

      def cell_count
        row_count * column_count
      end

      def contains?(row, column)
        row.between?(first_row, last_row) &&
          column.between?(first_column, last_column)
      end

      def contains_coordinate?(coordinate)
        contains?(coordinate.row, coordinate.column)
      end

      # Returns the overlapping CellRange, or nil when the ranges are disjoint.
      def intersection(other)
        overlapping_first_row = [first_row, other.first_row].max
        overlapping_last_row = [last_row, other.last_row].min
        overlapping_first_column = [first_column, other.first_column].max
        overlapping_last_column = [last_column, other.last_column].min

        return nil if overlapping_first_row > overlapping_last_row ||
                      overlapping_first_column > overlapping_last_column

        CellRange.new(overlapping_first_row, overlapping_last_row,
                      overlapping_first_column, overlapping_last_column)
      end

      def intersection_count(other)
        intersection(other)&.cell_count || 0
      end

      # Half-open edges suitable for coordinate compression: rows are
      # [first_row, last_row + 1) and columns [first_column, last_column + 1).
      def row_edges
        [first_row, last_row + 1]
      end

      def column_edges
        [first_column, last_column + 1]
      end

      # Enumerates coordinates. Only call this for small windows; coverage
      # counts use the arithmetic/compression paths instead.
      def each_coordinate
        return enum_for(:each_coordinate) unless block_given?

        first_row.upto(last_row) do |row|
          first_column.upto(last_column) do |column|
            yield Roo::Excelx::Coordinate.new(row, column)
          end
        end
      end

      def to_reference
        "#{Roo::Utils.number_to_letter(first_column)}#{first_row}:" \
          "#{Roo::Utils.number_to_letter(last_column)}#{last_row}"
      end

      def to_h
        {
          ref: to_reference,
          first_row: first_row,
          last_row: last_row,
          first_column: first_column,
          last_column: last_column,
          row_count: row_count,
          column_count: column_count,
          cell_count: cell_count
        }
      end

      def ==(other)
        other.is_a?(CellRange) &&
          first_row == other.first_row &&
          last_row == other.last_row &&
          first_column == other.first_column &&
          last_column == other.last_column
      end

      alias eql? ==
    end
  end
end

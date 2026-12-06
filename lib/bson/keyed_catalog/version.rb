# frozen_string_literal: true

# Copyright (C) 2026-present MongoDB Inc.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#   http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

module BSON
  class KeyedCatalog
    # An immutable, fully sorted snapshot of the catalog at one version.
    #
    # Rows sort by the registered columns in registration order. Within one
    # column the order is MinKey, missing, explicit null, ordinary strings
    # (compared by UTF-8 bytes), MaxKey. Rows equal across every column keep
    # their original row number order.
    class Version
      # @return [ Object ] The version identifier.
      attr_reader :id

      # @return [ Array<String> ] The registered column field names.
      attr_reader :columns

      # @return [ Array<Row> ] The rows in sorted order.
      attr_reader :rows

      # @param id [ Object ] The version identifier.
      # @param columns [ Array<String> ] The registered column field names.
      # @param sources [ Array<Hash, String, ByteBuffer> ] The key
      #   sub-documents in original catalog order; the 1-based input index is
      #   the original row number.
      def initialize(id, columns, sources)
        @id = id
        @columns = columns.map(&:to_s).freeze
        @rows = build_rows(sources).freeze
      end

      # @param position [ Integer ] A 1-based ordered line number.
      #
      # @return [ Row, nil ] The row at that line, or nil past the end.
      def row_at(position)
        return nil if position < 1

        @rows[position - 1]
      end

      # @return [ Integer ] How many rows the version contains.
      def length
        @rows.length
      end

      private

      def build_rows(sources)
        unsorted = sources.each_with_index.map do |source, index|
          row_number = index + 1
          if source.is_a?(::Hash)
            document = source.is_a?(Document) ? source : Document.new(source)
            Row.new(document, row_number, @columns)
          else
            Row.from_bson(source, row_number, @columns)
          end
        end

        unsorted.sort do |left, right|
          comparison = compare_rows(left, right)
          comparison.zero? ? left.row_number <=> right.row_number : comparison
        end
      end

      def compare_rows(left, right)
        left.cells.zip(right.cells).each do |left_cell, right_cell|
          comparison = Ordering.compare(left_cell, right_cell)
          return comparison unless comparison.zero?
        end
        0
      end
    end
  end
end

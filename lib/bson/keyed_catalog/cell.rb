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
    # A single column cell of a catalog row.
    #
    # A cell knows whether the column was filled in at all. An explicit nil
    # (a real BSON null) is distinct from a column that is absent, and both
    # are distinct from a MinKey, a MaxKey or an ordinary string.
    class Cell
      # @return [ Object ] The semantic value: MinKey, MaxKey, nil or a
      #   String, or nil when the column is absent.
      attr_reader :value

      # Build a cell from a source key sub-document and a registered field.
      #
      # @param source [ Hash ] The BSON key sub-document of one row.
      # @param field [ String ] The registered column field name.
      #
      # @return [ Cell ] The cell for that column.
      def self.from_source(source, field)
        if source.key?(field)
          value = source[field]
          Ordering.validate!(value)
          new(value, true)
        else
          new(nil, false)
        end
      end

      # @param value [ Object ] The column value.
      # @param present [ true, false ] Whether the column was filled in.
      def initialize(value, present)
        @value = value
        @present = present
      end

      # @return [ true, false ] Whether the column was filled in.
      def present?
        @present
      end

      # @return [ true, false ] Whether the column holds an explicit null.
      def null?
        @present && @value.nil?
      end

      # Semantic equality, used for ordering and divergence checks.
      #
      # @param other [ Cell ] The cell to compare with.
      #
      # @return [ true, false ] Whether the two cells are semantically equal.
      def ==(other)
        return false unless other.is_a?(Cell)
        return false unless present? == other.present?

        Ordering.compare(self, other).zero?
      end
      alias eql? ==
    end
  end
end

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
    # Ordering rules for a single registered key column.
    #
    # Values sort in the following order, from lowest to highest:
    # MinKey, missing column, explicit nil, ordinary strings, MaxKey.
    # Strings are compared by their raw UTF-8 bytes.
    module Ordering
      MIN_KEY_RANK = 1
      MISSING_RANK = 2
      NULL_RANK = 3
      STRING_RANK = 4
      MAX_KEY_RANK = 5

      extend self

      # @param cell [ Cell ] The column cell to rank.
      #
      # @return [ Integer ] The sort rank of the cell.
      def rank(cell)
        return MISSING_RANK unless cell.present?

        case cell.value
        when MinKey then MIN_KEY_RANK
        when ::NilClass then NULL_RANK
        when ::String then STRING_RANK
        when MaxKey then MAX_KEY_RANK
        else
          raise ArgumentError,
                "unsupported value in key column: #{cell.value.inspect}"
        end
      end

      # Reject values that cannot be held in a key column.
      #
      # @param value [ Object ] The candidate value.
      def validate!(value)
        return if value.is_a?(MinKey) || value.is_a?(MaxKey)
        return if value.nil? || value.is_a?(::String)

        raise ArgumentError,
              "unsupported value in key column: #{value.inspect}"
      end

      # Compare two cells of the same column.
      #
      # @param left [ Cell ] The left cell.
      # @param right [ Cell ] The right cell.
      #
      # @return [ Integer ] -1, 0 or 1.
      def compare(left, right)
        left_rank = rank(left)
        right_rank = rank(right)
        comparison = left_rank <=> right_rank
        return comparison unless comparison.zero?

        if left_rank == STRING_RANK
          left.value.b <=> right.value.b
        else
          0
        end
      end
    end
  end
end

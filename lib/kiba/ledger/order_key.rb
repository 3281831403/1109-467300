module Kiba
  module Ledger
    # Work-order keys are normally plain numbers (12, 14, 15 ...).  The ledgers
    # are ordered by that key and a correction may only reach one number away
    # from the originally registered slip.  This helper keeps the numeric
    # reasoning independent from the raw values found in CSV rows.
    module OrderKey
      module_function

      def normalize(value)
        return nil if value.nil?

        case value
        when Integer
          value
        when String
          stripped = value.strip
          if /\A[+-]?\d+\z/.match?(stripped)
            stripped.to_i
          else
            stripped
          end
        else
          value.respond_to?(:to_i) && numeric_string?(value) ? value.to_i : value
        end
      end

      def numeric?(key)
        key.is_a?(Integer)
      end

      def numeric_string?(value)
        value.is_a?(String) && /\A[+-]?\d+\z/.match?(value.strip)
      end

      def distance(left, right)
        left_key = normalize(left)
        right_key = normalize(right)
        return nil unless left_key.is_a?(Integer) && right_key.is_a?(Integer)

        (left_key - right_key).abs
      end

      def adjacent?(left, right, limit: 1)
        gap = distance(left, right)
        !gap.nil? && gap <= limit
      end

      def next_key(key, step)
        normalized = normalize(key)
        return normalized + step if normalized.is_a?(Integer)

        nil
      end

      def compare(left, right)
        left_key = normalize(left)
        right_key = normalize(right)
        if left_key.is_a?(Integer) && right_key.is_a?(Integer)
          left_key <=> right_key
        else
          left_key.to_s <=> right_key.to_s
        end
      end

      def equal?(left, right)
        compare(left, right) == 0
      end
    end
  end
end

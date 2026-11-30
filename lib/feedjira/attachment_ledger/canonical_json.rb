# frozen_string_literal: true

require "json"

module Feedjira
  class AttachmentLedger
    # Deterministic JSON encoding used as the payload for HMAC signatures.
    module CanonicalJSON
      module_function

      def dump(value)
        JSON.generate(normalize(value))
      end

      def normalize(value)
        case value
        when Hash
          value.each_with_object({}) do |(key, entry), result|
            result[key.to_s] = normalize(entry)
          end.sort.to_h
        when Array
          value.map { |item| normalize(item) }
        else
          value
        end
      end
    end
  end
end

# frozen_string_literal: true

require "openssl"
require "securerandom"

module Feedjira
  class AttachmentLedger
    # HMAC-SHA256 signing and verification for local materials.
    module Signature
      HEX_KEY = /\A[0-9a-f]{64}\z/i
      private_constant :HEX_KEY

      module_function

      def generate_key
        SecureRandom.hex(32)
      end

      def sign(key, payload)
        OpenSSL::HMAC.hexdigest("SHA256", key_bytes(key), CanonicalJSON.dump(payload))
      end

      def verify(key, payload, signature)
        return false if signature.nil? || signature.empty?

        expected = sign(key, payload)
        return false unless expected.bytesize == signature.bytesize

        OpenSSL.fixed_length_secure_compare(expected, signature)
      end

      def key_bytes(key)
        raise MaterialError, "signing key is missing" if key.nil? || key.empty?

        key.match?(HEX_KEY) ? [key].pack("H*") : key
      end
      private_class_method :key_bytes
    end
  end
end

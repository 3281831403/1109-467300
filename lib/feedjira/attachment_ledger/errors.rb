# frozen_string_literal: true

module Feedjira
  class AttachmentLedger
    # Base class for all attachment ledger errors.
    class Error < StandardError; end

    # Raised when a material file is missing or malformed.
    class MaterialError < Error; end

    # Raised when an HMAC signature does not match its payload.
    class InvalidSignature < Error; end

    # Raised when the constraints cannot be satisfied.
    class Conflict < Error; end
  end
end

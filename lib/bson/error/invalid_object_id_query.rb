# frozen_string_literal: true
# rubocop:todo all

module BSON
  class Error

    # Raised when ObjectId query preflight input is inconsistent or malformed.
    class InvalidObjectIdQuery < Error; end
  end
end

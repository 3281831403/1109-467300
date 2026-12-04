# frozen_string_literal: true

module MARC
  module AccessCatalog
    # Raised when someone follows a public link whose backing publication was
    # withdrawn. Carries the signed withdrawal receipt so a denial can never
    # be confused with a missing resource.
    class ArtifactWithdrawn < StandardError
      attr_reader :receipt

      def initialize(receipt, publication_id)
        @receipt = receipt
        super("publication #{publication_id} withdrawn by #{receipt.receipt_id} " \
              "(accession #{receipt.accession}, #{receipt.revoked_at.iso8601})")
      end
    end
  end
end

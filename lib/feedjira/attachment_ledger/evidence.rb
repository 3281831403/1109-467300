# frozen_string_literal: true

module Feedjira
  class AttachmentLedger
    # A signed claim that a page observation is one specific release.
    #
    # Evidence is deliberately narrow: it pins one occurrence on one page to
    # one signed original. It does not carry feed fields, so it can never leak
    # a duration or language onto a different day's page.
    class Evidence
      attr_reader :id, :page_id, :key, :release_id, :note, :signature, :payload

      def self.from_material(material)
        material = material.transform_keys(&:to_s)
        new(material)
      end

      def initialize(material)
        @payload = material.reject { |field, _| field == "signature" }
        @id = @payload.fetch("id")
        @page_id = @payload.fetch("page_id")
        @key = @payload.fetch("key")
        @release_id = @payload.fetch("release_id")
        @note = @payload.fetch("note", nil)
        @signature = material.fetch("signature", nil)
      end
    end
  end
end

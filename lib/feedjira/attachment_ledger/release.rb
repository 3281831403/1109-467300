# frozen_string_literal: true

module Feedjira
  class AttachmentLedger
    # A signed original release of a media object, as recorded in the original
    # publication register (for example the RSS archive's signed /track links).
    class Release
      attr_reader :id, :length, :duration, :language, :mime_type, :url, :signature, :payload

      def self.from_material(material)
        material = material.transform_keys(&:to_s)
        new(material)
      end

      def initialize(material)
        @payload = material.reject { |field, _| field == "signature" }
        @id = @payload.fetch("id")
        @length = @payload.fetch("length", nil)
        @duration = @payload.fetch("duration", nil)
        @language = @payload.fetch("language", nil)
        @mime_type = @payload.fetch("mime_type", nil)
        @url = @payload.fetch("url", nil)
        @signature = material.fetch("signature", nil)
      end

      def attributes
        @payload
      end
    end
  end
end

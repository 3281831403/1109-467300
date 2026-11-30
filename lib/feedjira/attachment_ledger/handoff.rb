# frozen_string_literal: true

module Feedjira
  class AttachmentLedger
    # A signed handoff note stating that two page occurrences are in fact the
    # same original media (for example the same duplicated track number copied
    # onto two pages). They must be explained by one and the same release.
    class Handoff
      OccurrenceRef = Struct.new(:page_id, :key)

      attr_reader :id, :occurrences, :note, :signature, :payload

      def self.from_material(material)
        new(material.transform_keys(&:to_s))
      end

      def initialize(material)
        @payload = material.reject { |field, _| field == "signature" }
        @id = @payload.fetch("id")
        @occurrences = Array(@payload.fetch("occurrences")).map do |entry|
          entry = entry.transform_keys(&:to_s)
          OccurrenceRef.new(entry.fetch("page_id"), entry.fetch("key"))
        end
        @note = @payload.fetch("note", nil)
        @signature = material.fetch("signature", nil)
      end
    end
  end
end

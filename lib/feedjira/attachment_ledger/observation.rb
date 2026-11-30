# frozen_string_literal: true

module Feedjira
  class AttachmentLedger
    # One literal attachment occurrence on one page.
    #
    # +fields+ holds only the values the page actually declared. The ledger
    # never fills a missing field, so an absent duration stays absent while an
    # explicit zero stays zero.
    class Observation
      attr_reader :page_id, :key, :fields, :position

      def self.from_page_entry(page_id, entry, position: 0)
        new(
          page_id: page_id,
          key: entry.fetch("key"),
          fields: entry.fetch("fields", {}),
          position: position
        )
      end

      def self.from_attachment(page_id, key, attachment, position: 0)
        fields = {}
        fields["length"] = attachment.length unless attachment.length.nil?
        fields["duration"] = attachment.duration unless attachment.duration.nil?
        fields["language"] = attachment.language unless attachment.language.nil?
        fields["mime_type"] = attachment.mime_type unless attachment.mime_type.nil?
        fields["title"] = attachment.title unless attachment.title.nil?
        fields["url"] = attachment.url unless attachment.url.nil?

        new(page_id: page_id, key: key, fields: fields, position: position)
      end

      def initialize(page_id:, key:, fields: {}, position: 0)
        @page_id = page_id
        @key = key
        @fields = stringify(fields)
        @position = position
      end

      def [](field)
        @fields[field.to_s]
      end

      private

      def stringify(fields)
        fields.each_with_object({}) do |(field, value), result|
          result[field.to_s] = value
        end
      end
    end
  end
end

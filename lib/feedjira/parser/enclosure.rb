# frozen_string_literal: true

module Feedjira
  module Parser
    # RSS enclosure element. Attribute values are kept in their original
    # string form so that an explicit "0" is not confused with an omission.
    class Enclosure
      include SAXMachine

      attribute :url
      attribute :length
      attribute :type, as: :mime_type
      attribute :title

      def to_h
        { url: url, length: length, mime_type: mime_type, title: title }
      end
    end
  end
end

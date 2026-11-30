# frozen_string_literal: true

module Feedjira
  module Parser
    # A single media attachment as declared by an RSS item or JSON Feed item.
    #
    # Values are kept exactly as they appeared in the source: RSS attributes
    # stay strings, JSON Feed numbers stay numbers. A missing value is +nil+,
    # which is deliberately different from an explicit zero.
    class Attachment
      FIELDS = %w[url length duration language mime_type title].freeze

      attr_reader(*FIELDS)

      def initialize(url: nil, length: nil, duration: nil, language: nil,
                     mime_type: nil, title: nil)
        @url = url
        @length = length
        @duration = duration
        @language = language
        @mime_type = mime_type
        @title = title
      end

      def length?
        !@length.nil?
      end

      def duration?
        !@duration.nil?
      end

      def language?
        !@language.nil?
      end

      def to_h
        FIELDS.to_h { |field| [field, public_send(field)] }
      end

      def ==(other)
        other.is_a?(self.class) && to_h == other.to_h
      end
      alias eql? ==

      def hash
        to_h.hash
      end
    end
  end
end

# frozen_string_literal: true

module Feedjira
  module RSSEntryUtilities
    # rubocop:todo-next Metrics/MethodLength
    def self.included(mod) # rubocop:todo Metrics/AbcSize, Metrics/MethodLength
      mod.class_exec do
        element :title

        element :"content:encoded", as: :content
        element :"a10:content", as: :content
        element :description, as: :summary

        element :link, as: :url
        element :"a10:link", as: :url, value: :href

        element :author
        element :"dc:creator", as: :author
        element :"a10:name", as: :author

        element :pubDate, as: :published
        element :pubdate, as: :published
        element :issued, as: :published
        element :"dc:date", as: :published
        element :"dc:Date", as: :published
        element :"dcterms:created", as: :published

        element :"dcterms:modified", as: :updated
        element :"a10:updated", as: :updated

        element :guid, as: :entry_id, class: Feedjira::Parser::GloballyUniqueIdentifier
        element :"dc:identifier", as: :dc_identifier

        element :"media:thumbnail", as: :image, value: :url
        element :"media:content", as: :image, value: :url
        elements :enclosure, as: :raw_enclosures, class: Feedjira::Parser::Enclosure
        private :raw_enclosures

        element :comments

        elements :category, as: :categories
      end
    end

    def entry_id
      @entry_id&.guid
    end

    def url
      @url || @entry_id&.url
    end

    def id
      entry_id || @dc_identifier || @url
    end

    def image
      @image || enclosure_url
    end

    def attachments
      raw_enclosures.map do |enclosure|
        Feedjira::Parser::Attachment.new(
          url: enclosure.url,
          length: enclosure.length,
          mime_type: enclosure.mime_type,
          title: enclosure.title,
          duration: attachment_duration
        )
      end
    end

    def enclosure_url
      enclosure_fields[:url]
    end

    def enclosure_length
      enclosure_fields[:length]
    end

    def enclosure_type
      enclosure_fields[:mime_type]
    end

    private

    def enclosure_fields
      first_enclosure = raw_enclosures.first
      first_enclosure ? first_enclosure.to_h : {}
    end

    def attachment_duration
      respond_to?(:itunes_duration) ? itunes_duration : nil
    end
  end
end

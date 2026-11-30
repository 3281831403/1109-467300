# frozen_string_literal: true

module Feedjira
  # Exact, rational synthesis of a display chapter table from feed chapters.
  module ChapterTable
    # A chapter parsed from an original feed (for example a Podlove chapter).
    #
    # A chapter is effective on its own source timeline from start_time up to
    # the start of the following chapter of the same source. source_index and
    # chapter_index are preserved verbatim so every emitted row can be traced
    # back to the original feed and the original chapter, even when several
    # chapters share the same title.
    class SourceChapter
      attr_reader :source_index, :chapter_index, :start_time, :title,
                  :url, :image

      def initialize(source_index:, chapter_index:, start_time:, title:, # rubocop:todo Metrics/ParameterLists
                     url: nil, image: nil)
        @source_index = source_index
        @chapter_index = chapter_index
        @start_time = Rational(start_time)
        @title = title
        @url = url
        @image = image
      end

      # Chapters are identified by their provenance, never by title, so two
      # identically titled chapters from different feeds stay distinguishable.
      def identity
        [source_index, chapter_index]
      end

      def to_h
        {
          source_index: source_index,
          chapter_index: chapter_index,
          start_time: start_time,
          title: title,
          url: url,
          image: image
        }
      end
    end
  end
end

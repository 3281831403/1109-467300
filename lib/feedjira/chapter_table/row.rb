# frozen_string_literal: true

module Feedjira
  # Exact, rational synthesis of a display chapter table from feed chapters.
  module ChapterTable
    # One maximal continuous run during which a single original chapter is the
    # chapter that would be read.
    #
    # display_start_time / display_end_time are integer milliseconds and form
    # the half-open range that a display client can actually reopen: every
    # integer millisecond inside it reads this chapter. The effective_* bounds
    # record the exact range on the continuous axis, including whether each
    # endpoint is part of the run, which matters when the run has no integer
    # millisecond at all.
    class Row
      attr_reader :segment_no, :display_start_time, :display_end_time,
                  :effective_start_time, :effective_end_time,
                  :effective_start_inclusive, :effective_end_inclusive,
                  :source_index, :chapter_index, :source_start_time,
                  :title, :url, :image

      def initialize(segment_no:, effective_start_time:, effective_end_time:,
                     effective_start_inclusive:, effective_end_inclusive:,
                     display_start_time:, display_end_time:, chapter:) # rubocop:todo Metrics/ParameterLists
        @segment_no = segment_no
        @effective_start_time = effective_start_time
        @effective_end_time = effective_end_time
        @effective_start_inclusive = effective_start_inclusive
        @effective_end_inclusive = effective_end_inclusive
        @display_start_time = display_start_time
        @display_end_time = display_end_time
        @source_index = chapter.source_index
        @chapter_index = chapter.chapter_index
        @source_start_time = chapter.start_time
        @title = chapter.title
        @url = chapter.url
        @image = chapter.image
      end

      def visible?
        display_end_time > display_start_time
      end

      # Provenance pair, matching SourceChapter#identity so rows can be
      # compared against the original chapter they were generated from.
      def identity
        [source_index, chapter_index]
      end

      # Integer milliseconds at which this row is read, oldest first.
      def display_times
        return [].each unless visible?

        (display_start_time...display_end_time).each
      end

      def to_h
        {
          segment_no: segment_no,
          display_start_time: display_start_time,
          display_end_time: display_end_time,
          effective_start_time: effective_start_time,
          effective_end_time: effective_end_time,
          effective_start_inclusive: effective_start_inclusive,
          effective_end_inclusive: effective_end_inclusive,
          source_index: source_index,
          chapter_index: chapter_index,
          source_start_time: source_start_time,
          title: title,
          url: url,
          image: image
        }
      end
    end
  end
end

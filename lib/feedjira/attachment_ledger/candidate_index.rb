# frozen_string_literal: true

module Feedjira
  class AttachmentLedger
    # Per-occurrence candidate versions declared by the local manifest.
    #
    # A declared candidate list is a constraint, not a decision: candidates
    # still have to survive the whole-page and cross-page constraints.
    class CandidateIndex
      def initialize(entries)
        @entries = {}
        Array(entries).each do |entry|
          entry = entry.transform_keys(&:to_s)
          @entries[[entry.fetch("page_id").to_s, entry.fetch("key").to_s]] =
            Array(entry.fetch("release_ids")).map(&:to_s)
        end
      end

      def declared?(page_id, key)
        @entries.key?([page_id.to_s, key.to_s])
      end

      def release_ids(page_id, key)
        @entries.fetch([page_id.to_s, key.to_s], [])
      end
    end
  end
end

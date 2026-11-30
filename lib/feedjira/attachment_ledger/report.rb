# frozen_string_literal: true

module Feedjira
  class AttachmentLedger
    # Read-only view over a solved ledger.
    #
    # Each occurrence exposes the page it came from, the literal fields it
    # declared, the release every global solution agrees on (nil while
    # ambiguous), and the signed provenance supporting the conclusion.
    class Report
      def initialize(ledger)
        @ledger = ledger
      end

      def pages
        @ledger.pages.values
      end

      def observations
        @ledger.solver.observations
      end

      def observation(page_id, key)
        @ledger.page(page_id)&.observation(key)
      end

      def release_for(page_id, key)
        found = observation(page_id, key)
        found && @ledger.solver.agreed_release(found)
      end

      def candidates_for(page_id, key)
        found = observation(page_id, key)
        found ? @ledger.solver.candidates_for(found) : []
      end

      def fields(page_id, key)
        observation(page_id, key)&.fields || {}
      end

      # Evidence signatures were verified and stale claims dropped on load.
      def evidence_for(page_id, key)
        @ledger.solver.evidence.select do |entry|
          entry.page_id == page_id.to_s && entry.key == key.to_s
        end
      end

      def source_for(page_id, key)
        evidence_for(page_id, key).first&.id
      end

      def confirmed
        observations.select { |item| @ledger.solver.agreed_release(item) }
      end

      def pending
        observations.reject { |item| @ledger.solver.agreed_release(item) }
      end

      # Whole-page consistent readings: every occurrence on every selected
      # page is included, so two alternatives can never cherry-pick one
      # occurrence while leaving its copies unexplained.
      def alternatives(page_ids: nil, limit: 2)
        selected = if page_ids
                     pages.select { |page| Array(page_ids).map(&:to_s).include?(page.id) }
                   else
                     pages
                   end
        keys = selected.flat_map(&:observations).select { |item| @ledger.solver.solvable?(item) }

        @ledger.solver.assignments.first(limit).map do |assignment|
          keys.to_h do |item|
            ["#{item.page_id}##{item.key}", assignment.release_for(item).id]
          end
        end
      end

      # Every occurrence currently attributed to +release_id+, with the
      # original page, the literal occurrence fields and its signed evidence.
      def for_release(release_id)
        observations.filter_map do |item|
          release = @ledger.solver.agreed_release(item)
          next unless release && release.id == release_id.to_s

          {
            "page_id" => item.page_id,
            "key" => item.key,
            "fields" => item.fields,
            "evidence_ids" => evidence_for(item.page_id, item.key).map(&:id)
          }
        end
      end

      # Field-level provenance for one release: each literal value keeps the
      # page and occurrence it came from, plus the evidence that pins it.
      # +release_id+ may name a release that is still merely a candidate; it
      # does not have to be currently agreed, so an in-review occurrence can
      # be audited field by field as well.
      def trace(release_id)
        release = @ledger.release(release_id)
        raise MaterialError, "unknown release #{release_id}" unless release

        {
          "release" => release.attributes,
          "occurrences" => trace_occurrences(release_id)
        }
      end

      private

      def trace_occurrences(release_id)
        observations.filter_map do |item|
          next unless candidate?(item, release_id)

          trace_occurrence(
            "page_id" => item.page_id,
            "key" => item.key,
            "fields" => item.fields,
            "evidence_ids" => evidence_for(item.page_id, item.key).map(&:id)
          )
        end
      end

      def candidate?(item, release_id)
        @ledger.solver.candidates_for(item).any? do |release|
          release.id == release_id.to_s
        end
      end

      def trace_occurrence(entry)
        origin = {
          "page_id" => entry["page_id"],
          "key" => entry["key"],
          "evidence_ids" => entry["evidence_ids"]
        }

        origin.merge(
          "fields" => entry["fields"].to_h do |field, value|
            [field, origin.merge("value" => value)]
          end
        )
      end
    end
  end
end

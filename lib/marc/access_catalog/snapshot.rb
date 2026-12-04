# frozen_string_literal: true

module MARC
  module AccessCatalog
    # Immutable, content-addressed view of everything publicly readable at a
    # given time. Once taken, a snapshot never changes; license corrections
    # produce new snapshots and withdrawal receipts instead of mutating old
    # ones.
    class Snapshot
      attr_reader :id, :taken_at, :ledger_tip, :headings, :records, :digest, :canonical_json

      def self.build(id:, at:, ledger:, registry:)
        headings = Heading.build(registry.subjects)
          .select { |h| h.publicly_visible?(at, ledger) }
          .sort_by { |h| h.sort_key(at, ledger) }
          .map { |h| h.to_public_h(at, ledger) }

        titles_by_record = {}
        registry.titles.each do |occ|
          next unless ledger.public?(occ.accession, at)

          (titles_by_record[occ.record_id] ||= []) << {
            "value" => occ.value,
            "accession" => occ.accession,
            "digest" => occ.provenance.digest
          }
        end

        record_ids = registry.occurrences.values.map(&:record_id).uniq.sort
        records = record_ids.map do |record_id|
          subject_refs = headings.select do |h|
            h["links"].any? { |link| link["record_id"] == record_id }
          end.map { |h| {"key" => h["key"], "display" => h["display"]} }
          {
            "record_id" => record_id,
            "title" => titles_by_record[record_id]&.map { |t| t["value"] },
            "subjects" => subject_refs
          }
        end

        new(id: id, at: at, ledger_tip: ledger.events.last&.digest, headings: headings, records: records)
      end

      def initialize(id:, at:, ledger_tip:, headings:, records:)
        @id = id
        @taken_at = at
        @ledger_tip = ledger_tip
        @headings = headings
        @records = records
        @canonical_json = JSON.pretty_generate(
          "id" => id,
          "taken_at" => at.iso8601,
          "ledger_tip" => ledger_tip,
          "headings" => headings,
          "records" => records
        )
        @digest = "sha256:" + Digest::SHA256.hexdigest(@canonical_json)
        freeze
      end

      def keys
        headings.map { |h| h["key"] }
      end

      def heading(key)
        headings.find { |h| h["key"] == key }
      end

      def references_accession?(accession)
        headings.any? do |h|
          h["based_on_accession"] == accession ||
            h["links"].any? { |link| link["accession"] == accession }
        end
      end

      def to_h
        {
          "id" => id,
          "taken_at" => taken_at.iso8601,
          "ledger_tip" => ledger_tip,
          "digest" => digest,
          "headings" => headings,
          "records" => records
        }
      end
    end
  end
end

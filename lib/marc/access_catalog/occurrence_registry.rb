# frozen_string_literal: true

module MARC
  module AccessCatalog
    # Assigns stable accession numbers to candidates and stores the
    # resulting occurrences.
    class OccurrenceRegistry
      attr_reader :occurrences

      def initialize
        @occurrences = {}
      end

      def register(accession:, record_id:, tag:, field_index:, value:, provenance:)
        occurrence = Occurrence.new(
          accession: accession, record_id: record_id, tag: tag,
          field_index: field_index, value: value, provenance: provenance
        )
        @occurrences[accession] = occurrence
        occurrence
      end

      def [](accession)
        @occurrences.fetch(accession)
      end

      def for_record(record_id)
        @occurrences.values.select { |o| o.record_id == record_id }
      end

      def subjects
        @occurrences.values.select(&:subject?)
      end

      def titles
        @occurrences.values.select(&:title?)
      end
    end
  end
end

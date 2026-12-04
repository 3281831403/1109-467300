# frozen_string_literal: true

module MARC
  module AccessCatalog
    # A single occurrence of a field inside a record. The accession is the
    # signed-in ("签收") number that orders occurrences over time.
    class Occurrence
      attr_reader :accession, :record_id, :tag, :field_index, :value, :key, :provenance

      def initialize(accession:, record_id:, tag:, field_index:, value:, provenance:)
        @accession = accession
        @record_id = record_id
        @tag = tag
        @field_index = field_index
        @value = value
        @key = subject? ? AccessCatalog.normalize_subject(value) : value
        @provenance = provenance
        freeze
      end

      def subject?
        AccessCatalog::SUBJECT_TAGS.include?(tag)
      end

      def title?
        tag == AccessCatalog::TITLE_TAG
      end

      def id
        accession
      end

      def sortable_accession
        Integer(accession.to_s.sub(/\A[^0-9]*/, ""), 10)
      rescue ArgumentError
        accession.to_s
      end

      def to_h
        {
          "accession" => accession,
          "record_id" => record_id,
          "tag" => tag,
          "field_index" => field_index,
          "value" => value,
          "key" => key,
          "provenance" => provenance.to_h
        }
      end
    end
  end
end

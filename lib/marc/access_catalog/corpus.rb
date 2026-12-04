# frozen_string_literal: true

module MARC
  module AccessCatalog
    # Loads marc-in-json JSONL while retaining the original bytes of each
    # line and field, so every displayed string can cite a byte-level
    # provenance. The internal catalog reads whole records back verbatim.
    class Corpus
      Entry = Struct.new(:line_number, :record_id, :record, :raw_line, :line_digest, keyword_init: true)

      attr_reader :source_file, :entries

      def self.load(source_file, id_tag: "001")
        corpus = new(source_file)
        File.readlines(source_file, chomp: true).each_with_index do |line, idx|
          next if line.strip.empty?

          line_number = idx + 1
          hash = JSON.parse(line)
          record = MARC::Record.new_from_hash(hash)
          id_field = record.fields(id_tag).first
          record_id = id_field ? id_field.value : "record-#{line_number}"
          corpus.entries << Entry.new(
            line_number: line_number,
            record_id: record_id,
            record: record,
            raw_line: line,
            line_digest: "sha256:" + Digest::SHA256.hexdigest(line)
          )
        end
        corpus
      end

      def initialize(source_file)
        @source_file = source_file
        @entries = []
      end

      def record_ids
        entries.map(&:record_id)
      end

      def entry_for(record_id)
        entries.find { |e| e.record_id == record_id }
      end

      # Yields one candidate occurrence for every title/subject field in
      # field order. Accessions are assigned by the caller.
      def each_candidate
        return enum_for(:each_candidate) unless block_given?

        entries.each do |entry|
          entry.record.fields.each_with_index do |field, field_index|
            next unless AccessCatalog::SUBJECT_TAGS.include?(field.tag) || field.tag == AccessCatalog::TITLE_TAG

            hash = JSON.parse(entry.raw_line)
            field_hash = hash["fields"][field_index]
            raise "field index drift at #{entry.record_id}:#{field_index}" unless field_hash.key?(field.tag)

            provenance = Provenance.new(
              source_file: source_file,
              line_number: entry.line_number,
              field_index: field_index,
              tag: field.tag,
              fragment: JSON.generate(field_hash)
            )
            value = field["a"] || field.value
            yield(entry.record_id, field, field_index, value, provenance)
          end
        end
      end
    end
  end
end

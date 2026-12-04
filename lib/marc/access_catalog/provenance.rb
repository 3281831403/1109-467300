# frozen_string_literal: true

module MARC
  module AccessCatalog
    # Immutable pointer back to the exact field occurrence inside a source
    # JSONL line, including a digest of its serialized bytes.
    class Provenance
      attr_reader :source_file, :line_number, :field_index, :tag, :fragment, :digest

      def initialize(source_file:, line_number:, field_index:, tag:, fragment:)
        @source_file = source_file
        @line_number = line_number
        @field_index = field_index
        @tag = tag
        @fragment = fragment
        @digest = "sha256:" + Digest::SHA256.hexdigest(fragment)
        freeze
      end

      def locator
        "#{source_file}#L#{line_number}:f#{field_index}"
      end

      def to_h
        {
          "locator" => locator,
          "tag" => tag,
          "digest" => digest,
          "fragment" => fragment
        }
      end

      # Recompute the digest from a freshly serialized field and compare.
      def verify(field_hash)
        Digest::SHA256.hexdigest(JSON.generate(field_hash)) == digest.sub(/\Asha256:/, "")
      end
    end
  end
end

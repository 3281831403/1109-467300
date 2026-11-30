# frozen_string_literal: true

require "fileutils"
require "json"

module Feedjira
  class AttachmentLedger
    # Writes a signed local material set. Intended for seed and fixture
    # generation (and for re-opening a report), never for fetching media.
    class MaterialWriter
      def initialize(root, key: Signature.generate_key)
        @root = root.to_s
        @key = key
      end

      def write(releases: [], pages: [], candidates: [], evidence: [], handoffs: [])
        FileUtils.mkdir_p(@root)
        File.write(File.join(@root, "key"), @key)

        write_material("releases", releases)
        write_material("pages", pages)
        write_material("candidates", candidates)
        write_material("evidence", evidence)
        write_material("handoffs", handoffs)

        self
      end

      def sign(payload)
        payload.merge("signature" => Signature.sign(@key, payload))
      end

      private

      def write_material(name, entries)
        File.write(File.join(@root, "#{name}.json"), JSON.pretty_generate(entries))
      end
    end
  end
end

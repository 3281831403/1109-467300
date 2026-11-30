# frozen_string_literal: true

module Feedjira
  class AttachmentLedger
    # A page of feed material whose attachments participate in the ledger.
    #
    # +distinct+ is the page's own declaration that the listed occurrences
    # come from different original releases. An explicit +declares+ list makes
    # the page authoritative: occurrences not listed there belong to no
    # release and stay unassigned.
    class Page
      attr_reader :id, :distinct, :declared_keys, :observations, :source

      def self.from_material(material)
        material = material.transform_keys(&:to_s)
        page = new(
          id: material.fetch("id"),
          distinct: material.fetch("distinct", []),
          declares: material.fetch("declares", nil),
          source: material.fetch("source", nil)
        )

        material.fetch("attachments", []).each_with_index do |entry, index|
          page.add(Observation.from_page_entry(page.id, entry, position: index))
        end

        page
      end

      def initialize(id:, distinct: [], declares: nil, source: nil)
        @id = id
        @distinct = Array(distinct).map(&:to_s)
        @declared_keys = declares.nil? ? nil : Array(declares).map(&:to_s)
        @source = source
        @observations = []
      end

      def add(observation)
        @observations << observation
        self
      end

      def keys
        @observations.map(&:key)
      end

      def observation(key)
        @observations.find { |candidate| candidate.key == key.to_s }
      end

      def in_scope?(observation)
        @declared_keys.nil? || @declared_keys.include?(observation.key)
      end
    end
  end
end

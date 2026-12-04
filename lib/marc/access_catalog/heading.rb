# frozen_string_literal: true

module MARC
  module AccessCatalog
    # A navigational subject heading that merges every occurrence sharing the
    # whitespace-stripped, case-insensitive key. All public-facing choices
    # (display text, ordering, links) are computed from licensed occurrences
    # only; unlicensed ones never influence any public value.
    class Heading
      attr_reader :key, :occurrences

      def initialize(key, occurrences)
        @key = key
        @occurrences = occurrences
      end

      def self.build(subject_occurrences)
        groups = subject_occurrences.group_by(&:key)
        groups.map { |key, occs| new(key, occs.sort_by(&:accession)) }
      end

      def all_accessions
        occurrences.map(&:accession)
      end

      # Occurrences licensed for public reading at +at+.
      def public_occurrences(at, ledger)
        occurrences.select { |o| ledger.public?(o.accession, at) }
      end

      def publicly_visible?(at, ledger)
        !public_occurrences(at, ledger).empty?
      end

      # Display text comes from the publicly licensed occurrence with the
      # earliest accession. Raises if nothing is licensed, so callers cannot
      # silently fall back to an unlicensed spelling.
      def display_text(at, ledger)
        chosen = chosen_occurrence(at, ledger)
        chosen.value
      end

      def chosen_occurrence(at, ledger)
        licensed = public_occurrences(at, ledger)
        raise HeadingNotLicensed, key if licensed.empty?

        licensed.min_by(&:sortable_accession)
      end

      # Public links: one per record that still has at least one licensed
      # occurrence for this key. A record drops off entirely when its last
      # licensed occurrence for the key is revoked.
      def public_links(at, ledger)
        licensed = public_occurrences(at, ledger)
        licensed.group_by(&:record_id).map do |record_id, occs|
          occ = occs.min_by(&:sortable_accession)
          {"record_id" => record_id, "accession" => occ.accession, "digest" => occ.provenance.digest}
        end.sort_by { |link| [link["record_id"], link["accession"]] }
      end

      # Sort key used in public navigation; derived solely from the chosen
      # licensed display text. Never exposes raw unlicensed spellings.
      def sort_key(at, ledger)
        AccessCatalog.normalize_subject(display_text(at, ledger))
      end

      def to_public_h(at, ledger)
        {
          "key" => key,
          "display" => display_text(at, ledger),
          "based_on_accession" => chosen_occurrence(at, ledger).accession,
          "links" => public_links(at, ledger)
        }
      end
    end

    class HeadingNotLicensed < StandardError; end
  end
end

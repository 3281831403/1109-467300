# frozen_string_literal: true

module MARC
  module AccessCatalog
    class AccessDenied < StandardError; end

    # A published artifact: either a whole snapshot or a single public record
    # link derived from one. Withdrawal is permanent and annotated with the
    # receipt that caused it; historical bytes stay available to librarians.
    class Publication
      attr_reader :id, :kind, :snapshot_id, :record_id, :accessions,
        :published_at, :body, :body_digest, :withdrawn_receipt_id

      def initialize(id:, kind:, snapshot_id:, record_id:, accessions:, published_at:, body:)
        @id = id
        @kind = kind
        @snapshot_id = snapshot_id
        @record_id = record_id
        @accessions = accessions.dup.freeze
        @published_at = published_at
        @body = body
        @body_digest = "sha256:" + Digest::SHA256.hexdigest(body)
        @withdrawn_receipt_id = nil
      end

      def withdraw(receipt_id)
        @withdrawn_receipt_id = receipt_id
      end

      def withdrawn?
        !@withdrawn_receipt_id.nil?
      end

      def references?(accession)
        accessions.include?(accession)
      end

      def to_h
        {
          "id" => id,
          "kind" => kind.to_s,
          "snapshot_id" => snapshot_id,
          "record_id" => record_id,
          "accessions" => accessions,
          "published_at" => published_at.iso8601,
          "body_digest" => body_digest,
          "withdrawn_receipt_id" => withdrawn_receipt_id
        }
      end
    end

    # Tracks every artifact ever published and which receipts withdrew them.
    class PublicationStore
      def initialize
        @publications = {}
        @sequence = 0
      end

      def register_snapshot(snapshot)
        @sequence += 1
        pub = Publication.new(
          id: "PUB-S%03d" % @sequence,
          kind: :snapshot,
          snapshot_id: snapshot.id,
          record_id: nil,
          accessions: snapshot.headings.flat_map do |h|
            [h["based_on_accession"]] + h["links"].map { |l| l["accession"] }
          end.uniq,
          published_at: snapshot.taken_at,
          body: snapshot.canonical_json
        )
        @publications[pub.id] = pub
        pub
      end

      def register_link(snapshot, record_id)
        record_view = snapshot.records.find { |r| r["record_id"] == record_id }
        raise "record #{record_id} absent from snapshot #{snapshot.id}" unless record_view

        @sequence += 1
        accessions = snapshot.headings.flat_map do |h|
          h["links"].select { |l| l["record_id"] == record_id }.map { |l| l["accession"] }
        end
        Publication.new(
          id: "PUB-L%03d" % @sequence,
          kind: :record_link,
          snapshot_id: snapshot.id,
          record_id: record_id,
          accessions: accessions,
          published_at: snapshot.taken_at,
          body: JSON.pretty_generate(record_view)
        ).tap { |pub| @publications[pub.id] = pub }
      end

      def [](id)
        @publications.fetch(id)
      end

      def all
        @publications.values.dup
      end

      def active
        @publications.values.reject(&:withdrawn?)
      end

      def referencing(accession)
        @publications.values.select { |p| p.references?(accession) }
      end
    end
  end
end

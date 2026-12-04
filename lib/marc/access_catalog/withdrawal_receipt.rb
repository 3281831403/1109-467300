# frozen_string_literal: true

module MARC
  module AccessCatalog
    # Receipt issued when a license correction revokes a previously granted
    # occurrence. It enumerates the already-published artifacts that must be
    # withdrawn and the snapshots that have to be reissued.
    class WithdrawalReceipt
      attr_reader :receipt_id, :accession, :decision_id, :revoked_at, :reason,
        :withdrawn_publication_ids, :reissue_snapshot_ids, :digest

      def initialize(receipt_id:, accession:, decision_id:, revoked_at:, reason:,
        withdrawn_publication_ids:, reissue_snapshot_ids:)
        @receipt_id = receipt_id
        @accession = accession
        @decision_id = decision_id
        @revoked_at = revoked_at
        @reason = reason
        @withdrawn_publication_ids = withdrawn_publication_ids
        @reissue_snapshot_ids = reissue_snapshot_ids
        payload = [receipt_id, accession, decision_id, revoked_at.iso8601,
          withdrawn_publication_ids.join(","), reissue_snapshot_ids.join(",")].join("|")
        @digest = "sha256:" + Digest::SHA256.hexdigest(payload)
        freeze
      end

      def to_h
        {
          "receipt_id" => receipt_id,
          "accession" => accession,
          "decision_id" => decision_id,
          "revoked_at" => revoked_at.iso8601,
          "reason" => reason,
          "withdrawn_publication_ids" => withdrawn_publication_ids,
          "reissue_snapshot_ids" => reissue_snapshot_ids,
          "digest" => digest
        }
      end
    end
  end
end
